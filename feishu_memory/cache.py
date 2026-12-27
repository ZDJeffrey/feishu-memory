"""Local Wiki Markdown cache manager: manifest generational merge, sync, status, resolve, pull, and cache lint."""

import difflib
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from feishu_memory import audit, wiki
from feishu_memory.client import Cli, check_updates_fail_open
from feishu_memory.storage import atomic_write_text, default_cache_root, nonblocking_lock


def print_report(report, removed, total, docs, diff_lines):
    """Print pull diff summary including relative local cache paths."""
    for kind, path, old, new in report:
        if kind == "new":
            print(f"new\t{path} ({len(new)} chars) [docs/{path}]")
            continue
        if old == new:
            print(f"{kind}\t{path} [docs/{path}]")
            continue
        lines = [
            line
            for line in difflib.unified_diff(old.splitlines(), new.splitlines(), n=1, lineterm="")
            if not line.startswith(("---", "+++"))
        ]
        print(f"{kind}\t{path} [docs/{path}]")
        if diff_lines > 0:
            print("\n".join(lines[:diff_lines]))
        if len(lines) > diff_lines:
            print(f"… 还有 {len(lines) - diff_lines} 行改动，见 {docs / path}")
    for path in removed:
        print(f"removed\t{path}")
    if not report and not removed:
        print(f"up to date ({total} pages)")


def _check_codex_rules_hint():
    rules_path = Path.home() / ".codex/rules/feishu-memory.rules"
    if not rules_path.is_file():
        return
    try:
        if "lark_mem.py" not in rules_path.read_text(encoding="utf-8"):
            print(
                "[提示] ~/.codex/rules/feishu-memory.rules 尚未放行 lark_mem.py，"
                "请运行 python3 scripts/install.py 刷新规则。"
            )
    except OSError:
        pass


class WikiCache:
    """Local lazy-loaded Wiki Markdown cache and manifest.json manager."""

    def __init__(self, config, cli=None, root=None):
        self.config = config
        self.space = config["wiki"]["space_id"]
        self.base = "{0.scheme}://{0.netloc}".format(urlparse(config["wiki"]["url"]))
        self.cli = cli if cli is not None else Cli(config["profile"])
        self.root = default_cache_root(self.space, root)
        self.manifest_path = self.root / "manifest.json"
        self.manifest = self._load_disk_manifest()
        self.manifest_gen = self.manifest.get("gen", 0)

    def _load_disk_manifest(self):
        if not self.manifest_path.exists():
            return {"space_id": str(self.space), "nodes": {}, "gen": 0}
        try:
            data = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"space_id": str(self.space), "nodes": {}, "gen": 0}
        if not isinstance(data, dict):
            return {"space_id": str(self.space), "nodes": {}, "gen": 0}
        disk_space = data.get("space_id")
        if disk_space:
            if str(disk_space) != str(self.space):
                sys.exit(
                    f"中止：缓存目录 {self.root} 的 manifest.json 属于空间 {disk_space}，"
                    f"与当前配置空间 {self.space} 不一致，拒绝跨空间混用同一缓存目录。"
                )
        else:
            disk_nodes = data.get("nodes")
            if isinstance(disk_nodes, dict) and disk_nodes:
                expected_nodes = [
                    tok
                    for tok in (
                        self.config["wiki"].get("root_node"),
                        (self.config.get("core") or {}).get("wiki_node"),
                    )
                    if tok
                ]
                if not any(tok in disk_nodes for tok in expected_nodes):
                    sys.exit(
                        f"中止：缓存目录 {self.root} 的旧版 manifest.json 缺少 space_id 且未包含当前空间配置的 "
                        "root_node / core.wiki_node，拒绝跨空间复用未标记的旧镜像缓存。"
                    )
        return data

    def load_disk_nodes(self):
        """Read the latest manifest nodes dict directly from disk."""
        return self._load_disk_manifest().get("nodes", {})

    def cached_revision(self, token, entry=None):
        """Return the cached integer revision for a token, preferring fresh disk state."""
        disk_ent = self.load_disk_nodes().get(token)
        if disk_ent is not None:
            return disk_ent.get("revision")
        if entry is not None:
            return entry.get("revision")
        mem_ent = self.manifest.get("nodes", {}).get(token)
        return mem_ent.get("revision") if mem_ent else None

    def resolve_single_page(self, page):
        """Resolve a query string to a unique (node_token, entry) pair or exit with candidates."""
        matches = wiki.find(self.manifest["nodes"], wiki.doc_query(page))
        if len(matches) == 0:
            sys.exit(f"页面匹配 0 个：{page}")
        if len(matches) > 1:
            sys.exit(f"页面匹配 {len(matches)} 个：{page}\n候选列表：\n{wiki.format_candidates(matches)}")
        return matches[0]

    def scan(self):
        """Walk the full remote Wiki tree and diff against the local manifest."""
        if self.manifest_path.exists():
            self.manifest = self._load_disk_manifest()
            self.manifest_gen = self.manifest.get("gen", 0)
        nodes = wiki.walk(self.cli, self.space)
        return wiki.plan(self.manifest["nodes"], nodes, wiki.layout(nodes), wiki.modified_times(self.cli, nodes))

    def status(self):
        """Report remote Wiki additions, edits, moves, and removals without downloading bodies."""
        if not self.manifest_path.exists():
            print(f"未建立缓存，运行 sync：{self.root}")
            return
        entries, changes, removed = self.scan()
        for kind, token in changes:
            print(f"{kind}\t{entries[token]['path']}")
        for token in removed:
            print(f"removed\t{self.manifest['nodes'][token]['path']}")
        if not changes and not removed:
            print(f"up to date ({len(entries)} pages)")

    def resolve(self, queries, as_json=False):
        """Resolve page query strings offline against local manifest.json with zero network calls."""
        if self.manifest_path.exists():
            self.manifest = self._load_disk_manifest()
        nodes = self.manifest.get("nodes") or {}
        if not nodes:
            sys.exit(f"本地缓存尚未初始化（缺少节点索引 {self.manifest_path}），请先运行 sync。")
        results = []
        docs_dir = self.root / "docs"
        for raw_q in queries:
            q = wiki.doc_query(raw_q)
            matches = wiki.find(nodes, q)
            if not matches:
                sys.exit(f"未找到页面：{raw_q}")
            if len(matches) > 1:
                sys.exit(
                    f"页面匹配 {len(matches)} 个（请改用更精确路径或 token）：{raw_q}\n{wiki.format_candidates(matches)}"
                )
            token, entry = matches[0]
            results.append(
                {
                    "query": raw_q,
                    "doc_path": f"docs/{entry['path']}",
                    "abs_path": str(docs_dir / entry["path"]),
                    "node_token": token,
                    "obj_token": entry["obj"],
                    "revision": entry.get("revision"),
                    "title": entry["title"],
                    "type": entry.get("type", "docx"),
                }
            )
        if as_json:
            print(json.dumps(results, ensure_ascii=False, indent=2))
        else:
            for r in results:
                print(f"{r['doc_path']}\t{r['abs_path']}\t{r['node_token']}\t{r['obj_token']}\trev={r['revision']}")
        return results

    def _apply_structural(self, entries, old_nodes):
        docs_dir = self.root / "docs"
        removed_paths = [entry["path"] for token, entry in old_nodes.items() if token not in entries]
        moves = {
            before["path"]: entries[token]["path"]
            for token, before in old_nodes.items()
            if token in entries and before["path"] != entries[token]["path"]
        }
        # Read all sources first because a move can reuse another node's old path.
        moved = {
            new_path: (docs_dir / old_path).read_text(encoding="utf-8")
            for old_path, new_path in moves.items()
            if (docs_dir / old_path).exists()
        }
        for path in (*removed_paths, *moves):
            self.remove(path)
        for path, body in moved.items():
            atomic_write_text(docs_dir / path, body)
        return removed_paths

    def _write_bodies(self, entries, fetched, disk_nodes):
        docs_dir = self.root / "docs"
        report = []
        for token, (rev, body) in fetched.items():
            d_ent = disk_nodes.get(token)
            disk_rev = d_ent.get("revision") if d_ent else None
            if isinstance(disk_rev, int) and (not isinstance(rev, int) or disk_rev > rev):
                entries[token] = dict(d_ent)
                continue
            entry = entries[token]
            target = docs_dir / entry["path"]
            existed = target.exists()
            old_text = audit.strip_header(target.read_text(encoding="utf-8")) if existed else ""
            entry["revision"] = rev
            entry["cached_modified"] = entry.get("modified", "")
            atomic_write_text(target, wiki.header(entry, token, self.base) + body)
            report.append(("changed" if existed else "new", entry["path"], old_text, body))
        return report

    def _commit(self, entries, fetched=None, touched_tokens=()):
        fetched = fetched or {}
        touched = set(touched_tokens) | set(fetched)
        with nonblocking_lock(self.root / ".manifest.lock") as locked:
            if not locked:
                print(f"警告：未取得缓存锁，跳过更新 {self.root}", file=sys.stderr)
                return None
            disk_manifest = self._load_disk_manifest()
            disk_nodes = disk_manifest.get("nodes", {})
            disk_gen = disk_manifest.get("gen", 0)
            if disk_gen and disk_gen != self.manifest_gen:
                merged = {k: dict(v) for k, v in disk_nodes.items()}
                valid_fetched = {}
                for tok in touched:
                    if tok not in merged or tok not in entries:
                        continue
                    d_ent, entry = merged[tok], entries[tok]
                    disk_rev = d_ent.get("revision")
                    entry_rev = fetched[tok][0] if tok in fetched else entry.get("revision")
                    if isinstance(entry_rev, int) and (not isinstance(disk_rev, int) or entry_rev > disk_rev):
                        if entry.get("modified"):
                            d_ent["modified"] = entry["modified"]
                        if tok in fetched:
                            valid_fetched[tok] = fetched[tok]
                        else:
                            d_ent["revision"] = entry_rev
                            d_ent["cached_modified"] = entry.get("cached_modified") or d_ent.get("modified", "")
                removed_paths = []
                report = self._write_bodies(merged, valid_fetched, disk_nodes)
                entries = merged
            else:
                old_nodes = disk_nodes or self.manifest["nodes"]
                for tok, entry in list(entries.items()):
                    d_ent = disk_nodes.get(tok)
                    if not d_ent:
                        continue
                    disk_rev = d_ent.get("revision")
                    entry_rev = fetched[tok][0] if tok in fetched else entry.get("revision")
                    if isinstance(disk_rev, int) and (
                        (isinstance(entry_rev, int) and disk_rev > entry_rev)
                        or (tok in touched and not isinstance(entry_rev, int))
                    ):
                        entries[tok] = dict(d_ent)
                    elif tok not in touched and (
                        d_ent.get("cached_modified") == entry.get("modified")
                        or (isinstance(disk_rev, int) and (not isinstance(entry_rev, int) or disk_rev >= entry_rev))
                    ):
                        entry["cached_modified"] = d_ent.get("cached_modified", "")
                        entry["revision"] = disk_rev
                removed_paths = self._apply_structural(entries, old_nodes)
                report = self._write_bodies(entries, fetched, disk_nodes)
            self.manifest_gen = max(self.manifest_gen, disk_gen) + 1
            self.manifest["space_id"] = str(self.space)
            self.manifest["gen"] = self.manifest_gen
            self.manifest["nodes"] = entries
            self.manifest["synced_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            atomic_write_text(self.manifest_path, json.dumps(self.manifest, ensure_ascii=False, indent=1))
            atomic_write_text(self.root / "TREE.md", wiki.render_tree(entries, self.root / "docs"))
            return report, removed_paths

    def _needs_fetch(self, token, entry):
        docs_dir = self.root / "docs"
        before = self.manifest["nodes"].get(token, entry)
        cached = (docs_dir / entry["path"]).exists() or (docs_dir / before["path"]).exists()
        return entry["type"] == "docx" and (not cached or entry.get("cached_modified") != entry["modified"])

    def sync(self, check_update=False):
        """Sync Wiki tree metadata, update changed core pages, and refresh TREE.md."""
        entries, _, _ = self.scan()
        docs_dir = self.root / "docs"
        to_fetch = [t for t, e in entries.items() if wiki.is_core_path(e["path"]) and self._needs_fetch(t, e)]
        saved = self._commit(entries, fetched=self._fetch_bodies(entries, to_fetch))
        if saved is None:
            return False
        report, removed_paths = saved
        notice = getattr(self.cli, "update_notice", None)
        for msg in check_updates_fail_open(self.root, notice, force=check_update):
            print(msg)
        stale = sum(
            1
            for e in entries.values()
            if e["type"] == "docx" and (docs_dir / e["path"]).exists() and e.get("cached_modified") != e["modified"]
        )
        print(
            f"目录已同步（共 {len(entries)} 页，核心更新 {len(report)} 页，移除 {len(removed_paths)} 页，"
            f"其余过期待刷新 {stale} 页）；索引：{self.root / 'TREE.md'}"
        )
        _check_codex_rules_hint()
        return True

    def _try_direct_pull(self, only, diff_lines, summary=False):
        """Attempt a scan-free directed pull when every target uniquely hits the local manifest."""
        if self.manifest_path.exists():
            self.manifest = self._load_disk_manifest()
            self.manifest_gen = self.manifest.get("gen", 0)
        nodes = self.manifest.get("nodes") or {}
        if not nodes:
            return None
        resolved_tokens = []
        for q in only:
            matches = wiki.find(nodes, q)
            if len(matches) != 1:
                return None
            tok = matches[0][0]
            if tok not in resolved_tokens:
                resolved_tokens.append(tok)
        docx_tokens = [t for t in resolved_tokens if nodes[t].get("type") == "docx"]
        entries = {k: dict(v) for k, v in nodes.items()}
        try:
            if docx_tokens:
                times = wiki.modified_times(
                    self.cli,
                    [{"node_token": t, "obj_token": entries[t]["obj"], "obj_type": "docx"} for t in docx_tokens],
                )
                for t in docx_tokens:
                    obj = entries[t]["obj"]
                    entries[t]["modified"] = times.get(obj, entries[t].get("modified", ""))
            fetched = self._fetch_bodies(entries, docx_tokens)
        except SystemExit:
            return None
        saved = self._commit(entries, fetched=fetched, touched_tokens=docx_tokens)
        if saved is None:
            return False
        report, removed_paths = saved
        if summary:
            print(f"更新 {len(report)} 页，移除 {len(removed_paths)} 页；副本：{self.root / 'docs'}")
        else:
            print_report(report, removed_paths, len(entries), self.root / "docs", diff_lines)
        return True

    def pull(self, only=(), scopes=(), diff_lines=40, summary=False):
        """Fetch changed or targeted pages, bypassing full tree scan for uniquely indexed --doc pulls."""
        if only and not scopes:
            direct = self._try_direct_pull(only, diff_lines, summary=summary)
            if direct is not None:
                return direct
        entries, changes, removed = self.scan()
        docs_dir = self.root / "docs"
        has_structural = bool(removed) or any(kind == "moved" for kind, _ in changes)
        if only:
            wanted = {t for s in only for t, _ in wiki.find(entries, s)}
            if not wanted:
                if has_structural:
                    self._commit(entries)
                sys.exit(f"未找到页面：{', '.join(only)}")
            to_fetch = [t for t in wanted if entries[t]["type"] == "docx"]
        elif scopes:
            wanted = [t for t, e in entries.items() if wiki.matches_scope(e["path"], scopes)]
            if not wanted:
                if has_structural:
                    self._commit(entries)
                sys.exit(f"未匹配范围：{', '.join(scopes)}")
            to_fetch = [t for t in wanted if self._needs_fetch(t, entries[t])]
        else:
            to_fetch = [t for t, e in entries.items() if self._needs_fetch(t, e)]
        saved = self._commit(entries, fetched=self._fetch_bodies(entries, to_fetch))
        if saved is None:
            return False
        report, removed_paths = saved
        if summary:
            print(f"更新 {len(report)} 页，移除 {len(removed_paths)} 页；副本：{docs_dir}")
        else:
            print_report(report, removed_paths, len(entries), docs_dir, diff_lines)
        return True

    def refresh_tokens(self, tokens):
        """Refresh local Markdown cache and manifest for indexed docx tokens without walking the Wiki tree."""
        docx_tokens = list(dict.fromkeys(tokens))
        if not docx_tokens:
            return True
        nodes = self.manifest["nodes"]
        if not all(t in nodes and nodes[t].get("type") == "docx" for t in docx_tokens):
            return self.pull(only=docx_tokens, summary=True)
        entries = {k: dict(v) for k, v in nodes.items()}
        times = wiki.modified_times(
            self.cli,
            [{"node_token": t, "obj_token": entries[t]["obj"], "obj_type": "docx"} for t in docx_tokens],
        )
        for t in docx_tokens:
            obj = entries[t]["obj"]
            entries[t]["modified"] = times.get(obj, entries[t].get("modified", ""))
        fetched = self._fetch_bodies(entries, docx_tokens)
        saved = self._commit(entries, fetched=fetched, touched_tokens=docx_tokens)
        if saved is None:
            return False
        report, removed_paths = saved
        print(f"更新 {len(report)} 页，移除 {len(removed_paths)} 页；副本：{self.root / 'docs'}")
        return True

    def _fetch_bodies(self, entries, tokens):
        if not tokens:
            return {}
        with ThreadPoolExecutor(6) as pool:
            return dict(zip(tokens, pool.map(self.fetch, (entries[t]["obj"] for t in tokens))))

    def fetch(self, obj):
        """Fetch a single document's Markdown content and revision_id, falling back to XML on html5-block bug."""
        try:
            doc = self.cli("docs", "+fetch", "--doc", obj, "--doc-format", "markdown")["document"]
        except SystemExit as exc:
            if "document.reference_map is required for fetched html5-block content" not in str(exc):
                raise
            doc = self.cli("docs", "+fetch", "--doc", obj)["document"]
        return doc["revision_id"], doc["content"].rstrip() + "\n"

    def remove(self, path):
        target = self.root / "docs" / path
        target.unlink(missing_ok=True)
        self._prune_empty(target.parent)

    def _prune_empty(self, directory):
        docs_dir = self.root / "docs"
        for parent in (directory, *directory.parents):
            if parent == docs_dir or not parent.exists() or any(parent.iterdir()):
                break
            parent.rmdir()

    def lint(self, only=(), scopes=(), include_archive=False, strict=False):
        """Lint cached Markdown pages with tiered L0/L1 quality checks."""
        entries = self.manifest["nodes"]
        docs_dir = self.root / "docs"
        if only:
            wanted = []
            for raw in only:
                hits = wiki.find(entries, raw)
                if not hits:
                    sys.exit(f"未找到页面：{raw}")
                for tok, _ in hits:
                    if tok not in wanted:
                        wanted.append(tok)
            docx_targets = [entries[t] for t in wanted if entries[t].get("type") == "docx"]
            if not docx_targets:
                print(f"[lint-error] 指定页面不包含可检查的 docx 文档：{', '.join(only)}")
                sys.exit(1)
            missing = [e for e in docx_targets if not (docs_dir / e["path"]).is_file()]
            if missing:
                for entry in sorted(missing, key=lambda e: e["path"]):
                    print(
                        f"[missing-cache] 页面尚未缓存到本地：{entry['path']} "
                        f"（请先运行 python3 scripts/lark_mem.py pull --doc {entry['path']}）"
                    )
                sys.exit(1)
            targets = sorted(docx_targets, key=lambda e: e["path"])
        elif scopes:
            targets = [
                e
                for e in entries.values()
                if e.get("type") == "docx"
                and wiki.matches_scope(e["path"], scopes)
                and (include_archive or not any(marker in e["path"] for marker in audit.ARCHIVE_DIR_MARKERS))
            ]
            if not targets:
                sys.exit(f"未匹配范围：{', '.join(scopes)}")
            targets = sorted((e for e in targets if (docs_dir / e["path"]).is_file()), key=lambda e: e["path"])
        else:
            targets = [
                e
                for e in entries.values()
                if e.get("type") == "docx"
                and (include_archive or not any(marker in e["path"] for marker in audit.ARCHIVE_DIR_MARKERS))
            ]
            targets = sorted((e for e in targets if (docs_dir / e["path"]).is_file()), key=lambda e: e["path"])

        all_hard = []
        all_soft = []
        bad_pages = 0
        for entry in targets:
            text = (docs_dir / entry["path"]).read_text(encoding="utf-8")
            page_hard, page_soft = audit.find_markdown_lint_issues(text, page_path=entry["path"])
            if page_hard or page_soft:
                bad_pages += 1
                all_hard.extend(page_hard)
                all_soft.extend(page_soft)
        for line in all_hard:
            print(f"[L0-error] {line}")
        for line in all_soft:
            print(f"[L1-warn] {line}")
        if all_hard:
            print(
                f"lint failed: {len(all_hard)} L0 errors, {len(all_soft)} L1 warnings in {bad_pages}/{len(targets)} pages"
            )
            sys.exit(1)
        if all_soft:
            if strict:
                print(f"lint failed (strict): {len(all_soft)} L1 warnings in {bad_pages}/{len(targets)} pages")
                sys.exit(1)
            print(f"lint passed with {len(all_soft)} warnings ({len(targets)} pages)")
            return
        print(f"lint clean ({len(targets)} pages)")
