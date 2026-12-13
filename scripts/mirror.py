#!/usr/bin/env python3
"""Maintain a lazy-loaded Markdown cache and atomic XML write helpers for the memory Wiki."""

import argparse
import difflib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from html import unescape as xml_unescape
from pathlib import Path
from urllib.parse import urlparse

try:
    import fcntl
except ImportError:
    fcntl = None

CONFIG = Path(os.environ.get("FEISHU_MEMORY_CONFIG", Path.home() / ".config/feishu-memory/config.json"))
REPO_ROOT = Path(__file__).resolve().parents[1]
HEADING = re.compile(r"h([1-9])$")
MERMAID_WB_RE = re.compile(r'<whiteboard\s+type="mermaid"\s*>([\s\S]*?)</whiteboard>')
NATIVE_RESOURCE_TAGS = {"sheet", "bitable", "base_ref", "html5-block", "synced_reference", "synced_source"}
VER_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")
MIN_LARK_CLI = (1, 0, 100)
GIT_CHECK_TTL = 86400
CLI_NOTICE_TTL = 7 * 86400
CORE_PREFIXES = ("知识与协作入口.md", "知识与协作入口/核心协作准则", "知识与协作入口/Agent 记忆/")


def parse_ver(text):
    m = VER_RE.search(str(text or ""))
    return tuple(int(x) for x in m.groups()) if m else None


@contextmanager
def nonblocking_lock(lock_path, max_wait=5.0):
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+", encoding="utf-8") as fh:
        locked = fcntl is None
        if fcntl is not None:
            deadline = time.monotonic() + max_wait
            while True:
                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    locked = True
                    break
                except BlockingIOError:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    time.sleep(min(0.05, remaining))
        try:
            yield locked
        finally:
            if locked and fcntl is not None:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def atomic_write_text(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f"{path.name}.{os.getpid()}.tmp"
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, path)


class Cli:
    def __init__(self, profile):
        self.profile = profile
        self.update_notice = None

    def __call__(self, *args, cwd=None):
        cmd = ["lark-cli", "--profile", self.profile, *args, "--as", "user"]
        for attempt in range(5):
            proc = subprocess.run(cmd, capture_output=True, text=True, cwd=cwd)
            try:
                data = json.loads(proc.stdout or proc.stderr)
            except json.JSONDecodeError:
                sys.exit(f"lark-cli {' '.join(args[:2])}: {proc.stderr.strip() or proc.stdout.strip()}")
            notice = data.get("_notice", {}).get("update")
            if isinstance(notice, dict):
                self.update_notice = notice
            if data.get("ok"):
                return data["data"]
            message = str(data.get("error", {}).get("message", data))
            if "frequency limit" not in message:
                break
            time.sleep(2**attempt)
        sys.exit(f"lark-cli {' '.join(args[:2])}: {message}")


def check_updates_fail_open(cache_root, cli_notice, force=False, repo_root=REPO_ROOT):
    """Fail-open 24h git fast-forward check and passive lark-cli version notice."""
    messages = []
    try:
        state_file = cache_root.parent / "update_state.json"
        state = json.loads(state_file.read_text(encoding="utf-8")) if state_file.exists() else {}
        now = time.time()
        dirty_state = False

        if (repo_root / ".git").exists() and (force or now - state.get("last_git_check", 0) >= GIT_CHECK_TTL):
            state["last_git_check"] = now
            dirty_state = True
            atomic_write_text(state_file, json.dumps(state, ensure_ascii=False))
            status = subprocess.run(
                ["git", "-C", str(repo_root), "status", "--porcelain"],
                capture_output=True,
                text=True,
                timeout=2,
            )
            if status.returncode == 0 and not status.stdout.strip():
                old_head = subprocess.run(
                    ["git", "-C", str(repo_root), "rev-parse", "--short", "HEAD"],
                    capture_output=True,
                    text=True,
                    timeout=2,
                ).stdout.strip()
                pull = subprocess.run(
                    ["git", "-C", str(repo_root), "pull", "--ff-only", "--quiet"],
                    capture_output=True,
                    text=True,
                    timeout=4,
                )
                if pull.returncode == 0:
                    new_head = subprocess.run(
                        ["git", "-C", str(repo_root), "rev-parse", "--short", "HEAD"],
                        capture_output=True,
                        text=True,
                        timeout=2,
                    ).stdout.strip()
                    if old_head and new_head and old_head != new_head:
                        messages.append(
                            f"[版本同步] feishu-memory 已自动更新 ({old_head} -> {new_head})；若 SKILL.md 变更请重读。"
                        )

        if isinstance(cli_notice, dict):
            cur = parse_ver(cli_notice.get("current"))
            lat = parse_ver(cli_notice.get("latest"))
            if cur and cur < MIN_LARK_CLI:
                min_s = ".".join(str(x) for x in MIN_LARK_CLI)
                messages.append(
                    f"[版本提示] lark-cli 当前 {cli_notice.get('current')} 低于推荐最低版本 {min_s}，"
                    "建议执行 lark-cli update。"
                )
            elif cur and lat and lat > cur and (force or now - state.get("last_cli_notice", 0) >= CLI_NOTICE_TTL):
                state["last_cli_notice"] = now
                dirty_state = True
                messages.append(
                    f"[版本提示] lark-cli 有可用新版 {cli_notice.get('current')} -> {cli_notice.get('latest')}"
                    "（按需执行 lark-cli update）。"
                )

        if dirty_state:
            atomic_write_text(state_file, json.dumps(state, ensure_ascii=False))
    except BaseException:
        pass
    return messages


def walk(cli, space):
    nodes = []

    def fetch_level(parent):
        level = []
        token = None
        while True:
            args = ["wiki", "+node-list", "--space-id", space, "--page-size", "50"]
            if parent:
                args += ["--parent-node-token", parent]
            if token:
                args += ["--page-token", token]
            data = cli(*args)
            level.extend(data["nodes"])
            if not data.get("has_more"):
                return level
            token = data["page_token"]

    frontier = [None]
    with ThreadPoolExecutor(6) as pool:
        while frontier:
            next_frontier = []
            for batch in pool.map(fetch_level, frontier):
                for node in batch:
                    nodes.append(node)
                    if node.get("has_child"):
                        next_frontier.append(node["node_token"])
            frontier = next_frontier
    return nodes


def layout(nodes):
    by_parent = {}
    for node in nodes:
        by_parent.setdefault(node.get("parent_node_token") or "", []).append(node)
    paths = {}

    def place(parent, prefix):
        used = set()
        for node in by_parent.get(parent, []):
            name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", node["title"]).strip(" .") or node["node_token"]
            if name in used:
                name = f"{name} ({node['node_token'][:6]})"
            used.add(name)
            paths[node["node_token"]] = prefix + name + ".md"
            place(node["node_token"], prefix + name + "/")

    place("", "")
    return paths


def modified_times(cli, nodes):
    times = {}
    for i in range(0, len(nodes), 100):
        docs = [{"doc_token": n["obj_token"], "doc_type": n["obj_type"]} for n in nodes[i : i + 100]]
        data = cli("drive", "metas", "batch_query", "--data", json.dumps({"request_docs": docs}))
        for meta in data.get("metas", []):
            times[meta["doc_token"]] = meta["latest_modify_time"]
    return times


def plan(old, nodes, paths, times):
    entries = {}
    for node in nodes:
        token = node["node_token"]
        prev = old.get(token) or {}
        entries[token] = {
            "title": node["title"],
            "path": paths[token],
            "obj": node["obj_token"],
            "type": node["obj_type"],
            "modified": times.get(node["obj_token"], ""),
            "cached_modified": prev.get("cached_modified", ""),
            "revision": prev.get("revision"),
        }
    changes = []
    for token, entry in entries.items():
        before = old.get(token)
        if before is None:
            changes.append(("new", token))
        elif before.get("modified") != entry["modified"]:
            changes.append(("changed", token))
        elif before.get("path") != entry["path"]:
            changes.append(("moved", token))
    removed = [token for token in old if token not in entries]
    return entries, changes, removed


def is_core_path(path):
    return any(path == p or path.startswith(p) for p in CORE_PREFIXES)


def matches_scope(path, scopes):
    for raw in scopes:
        s = raw.strip("/")
        if s and (path == s or path == f"{s}.md" or path.startswith(f"{s}/") or s in path):
            return True
    return False


def render_tree(entries, docs_dir):
    lines = [
        "# Wiki 实时目录与缓存状态",
        "",
        "状态：`cached` 已是最新缓存，`stale` 远端有更新，`remote` 未下载（按需 `pull --scope` 拉取）。",
        "",
    ]
    for _, entry in sorted(entries.items(), key=lambda kv: kv[1]["path"]):
        path = entry["path"]
        file_path = docs_dir / path
        if entry["type"] != "docx":
            state = entry["type"]
        elif not file_path.exists():
            state = "remote"
        elif entry.get("cached_modified") == entry.get("modified"):
            state = "cached"
        else:
            state = "stale"
        lines.append(f"{'  ' * path.count('/')}- `{path}` [{state}]")
    return "\n".join(lines) + "\n"


def prepare_mermaid_files(xml_content, work_dir):
    """Extract inline <whiteboard type="mermaid">...</whiteboard> into temp .mmd files to avoid XML escaping errors."""
    counter = 0

    def repl(match):
        nonlocal counter
        raw = match.group(1).strip()
        if "--&gt;" in raw or "&lt;" in raw or "&amp;" in raw:
            raw = xml_unescape(raw)
        fname = f"_mmd_{counter}.mmd"
        counter += 1
        (Path(work_dir) / fname).write_text(raw + "\n", encoding="utf-8")
        return f'<whiteboard type="mermaid" path="@./{fname}"></whiteboard>'

    return MERMAID_WB_RE.sub(repl, xml_content)


def last_sibling_block_id(block):
    if block.get("id"):
        return block.get("id")
    if block.tag in ("ol", "ul"):
        for li in reversed(list(block)):
            if li.get("id"):
                return li.get("id")
    return None


def find_protected_resources(blocks):
    protected = []
    for block in blocks:
        for el in block.iter():
            if el.tag == "whiteboard" and el.get("type") != "mermaid":
                protected.append(f"原生画板(id={el.get('id')}, token={el.get('token')})")
            elif el.tag == "source":
                protected.append(f"附件(id={el.get('id')}, token={el.get('token') or el.get('name')})")
            elif el.tag in NATIVE_RESOURCE_TAGS:
                ref = el.get("id") or el.get("data-ref") or el.get("token") or el.get("src-block-id")
                protected.append(f"<{el.tag}>({ref})" if ref else f"<{el.tag}>")
    return protected


def _ensure_no_protected_resources(blocks):
    protected = find_protected_resources(blocks)
    if protected:
        sys.exit(
            f"中止：替换范围内包含受保护资源 {', '.join(protected)}。"
            "请用 docs +fetch --detail full 定位要改的块，按 block ID 使用 docs +update 精确局部编辑，避开受保护资源。"
        )


BARE_AMP_RE = re.compile(r"&(?!(?:amp|lt|gt|quot|apos|#\d+|#x[0-9a-fA-F]+);)")


def parse_cell_elements(cell_str):
    s = str(cell_str).strip()
    if any(tag in s for tag in ("<p", "<ul", "<ol", "<a ", "<b>", "<em>", "<code>", "<span", "<latex", "<br")):
        safe = BARE_AMP_RE.sub("&amp;", s)
        wrapped = safe if safe.startswith(("<p", "<ul", "<ol")) else f"<p>{safe}</p>"
        try:
            return list(ET.fromstring(f"<cell>{wrapped}</cell>"))
        except ET.ParseError as exc:
            sys.exit(f"单元格 XML 解析失败 ({exc})：{s}")
    p = ET.Element("p")
    p.text = s
    return [p]


class Mirror:
    def __init__(self, config, root=None):
        self.space = config["wiki"]["space_id"]
        self.base = "{0.scheme}://{0.netloc}".format(urlparse(config["wiki"]["url"]))
        self.cli = Cli(config["profile"])
        self.root = Path(
            root or os.environ.get("FEISHU_MEMORY_MIRROR") or Path.home() / ".cache/feishu-memory" / self.space
        )
        self.manifest_path = self.root / "manifest.json"
        self.manifest = self._load_disk_manifest()
        self.manifest_gen = self.manifest.get("gen", 0)

    def _load_disk_manifest(self):
        if not self.manifest_path.exists():
            return {"nodes": {}, "gen": 0}
        try:
            data = json.loads(self.manifest_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {"nodes": {}, "gen": 0}
        except (OSError, json.JSONDecodeError):
            return {"nodes": {}, "gen": 0}

    def _load_disk_nodes(self):
        return self._load_disk_manifest().get("nodes", {})

    def scan(self):
        if self.manifest_path.exists():
            self.manifest = self._load_disk_manifest()
            self.manifest_gen = self.manifest.get("gen", 0)
        nodes = walk(self.cli, self.space)
        return plan(self.manifest["nodes"], nodes, layout(nodes), modified_times(self.cli, nodes))

    def status(self):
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
            old_text = strip_header(target.read_text(encoding="utf-8")) if existed else ""
            entry["revision"] = rev
            entry["cached_modified"] = entry["modified"]
            atomic_write_text(target, header(entry, token, self.base) + body)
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
            self.manifest["gen"] = self.manifest_gen
            self.manifest["nodes"] = entries
            self.manifest["synced_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            atomic_write_text(self.manifest_path, json.dumps(self.manifest, ensure_ascii=False, indent=1))
            atomic_write_text(self.root / "TREE.md", render_tree(entries, self.root / "docs"))
            return report, removed_paths

    def _save(self, entries, touched_tokens=()):
        return self._commit(entries, touched_tokens=touched_tokens)

    def _needs_fetch(self, token, entry):
        docs_dir = self.root / "docs"
        before = self.manifest["nodes"].get(token, entry)
        cached = (docs_dir / entry["path"]).exists() or (docs_dir / before["path"]).exists()
        return entry["type"] == "docx" and (not cached or entry.get("cached_modified") != entry["modified"])

    def sync(self, check_update=False):
        entries, _, _ = self.scan()
        docs_dir = self.root / "docs"
        to_fetch = [t for t, e in entries.items() if is_core_path(e["path"]) and self._needs_fetch(t, e)]
        saved = self._commit(entries, fetched=self._fetch_bodies(entries, to_fetch))
        if saved is None:
            return
        report, removed_paths = saved
        for msg in check_updates_fail_open(self.root, self.cli.update_notice, force=check_update):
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

    def pull(self, only=(), scopes=(), diff_lines=40, summary=False):
        entries, changes, removed = self.scan()
        docs_dir = self.root / "docs"
        has_structural = bool(removed) or any(kind == "moved" for kind, _ in changes)
        if only:
            wanted = {t for s in only for t, _ in find(entries, s)}
            if not wanted:
                if has_structural:
                    self._commit(entries)
                sys.exit(f"未找到页面：{', '.join(only)}")
            to_fetch = [t for t in wanted if entries[t]["type"] == "docx"]
        elif scopes:
            wanted = [t for t, e in entries.items() if matches_scope(e["path"], scopes)]
            if not wanted:
                if has_structural:
                    self._commit(entries)
                sys.exit(f"未匹配范围：{', '.join(scopes)}")
            to_fetch = [t for t in wanted if self._needs_fetch(t, entries[t])]
        else:
            to_fetch = [t for t, e in entries.items() if self._needs_fetch(t, e)]
        saved = self._commit(entries, fetched=self._fetch_bodies(entries, to_fetch))
        if saved is None:
            return
        report, removed_paths = saved
        if summary:
            print(f"更新 {len(report)} 页，移除 {len(removed_paths)} 页；副本：{docs_dir}")
        else:
            print_report(report, removed_paths, len(entries), docs_dir, diff_lines)

    def _fetch_bodies(self, entries, tokens):
        if not tokens:
            return {}
        with ThreadPoolExecutor(6) as pool:
            return dict(zip(tokens, pool.map(self.fetch, (entries[t]["obj"] for t in tokens))))

    def _fetch_and_write(self, entries, tokens):
        fetched = self._fetch_bodies(entries, tokens)
        if not fetched:
            return []
        with nonblocking_lock(self.root / ".manifest.lock") as locked:
            if not locked:
                print(f"警告：未取得缓存锁，跳过更新 {self.root}", file=sys.stderr)
                return []
            return self._write_bodies(entries, fetched, self._load_disk_nodes())

    def fetch(self, obj):
        doc = self.cli("docs", "+fetch", "--doc", obj, "--doc-format", "markdown")["document"]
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

    def _resolve_single_page(self, page):
        query = urlparse(page).path.rstrip("/").split("/")[-1] if "://" in page else page
        matches = find(self.manifest["nodes"], query)
        if len(matches) != 1:
            sys.exit(f"页面匹配 {len(matches)} 个：{page}")
        return matches[0]

    def locate(self, page, text):
        token, entry = self._resolve_single_page(page)
        doc = self.cli("docs", "+fetch", "--doc", entry["obj"], "--detail", "with-ids")["document"]
        if doc["revision_id"] != entry.get("revision"):
            print(
                f"注意：远端 revision {doc['revision_id']} 与缓存 {entry.get('revision')} 不同，"
                f"建议运行 pull --doc {token}"
            )
        blocks = list(ET.fromstring(f"<root>{doc['content']}</root>"))[1:]
        print(f"revision {doc['revision_id']}")
        for i, block in enumerate(blocks):
            level = HEADING.match(block.tag)
            if level and text in "".join(block.itertext()):
                end = find_section_end(blocks, i, int(level[1]))
                print(f"section {block.tag} {''.join(block.itertext())[:40]}")
                print_segments(blocks[i:end], end == len(blocks))
                return
        hits = [
            e
            for b in blocks
            for e in b.iter()
            if e.get("id")
            and text in "".join(e.itertext())
            and not any(c.get("id") and text in "".join(c.itertext()) for c in e.iter() if c is not e)
        ]
        if not hits:
            sys.exit(f"未找到：{text}")
        for element in hits[:10]:
            print(f"block {element.get('id')} <{element.tag}> {''.join(element.itertext())[:40]}")

    def _check_revision(self, token, entry, rev, expected_rev, force_latest):
        if expected_rev is not None:
            if rev != expected_rev:
                sys.exit(
                    f"中止：远端 revision {rev} 与预期基准 {expected_rev} 不一致，"
                    f"请先运行 pull --doc {token} 合并最新内容。"
                )
        elif not force_latest:
            disk_ent = self._load_disk_nodes().get(token)
            cached_rev = disk_ent.get("revision") if disk_ent is not None else entry.get("revision")
            if isinstance(cached_rev, int) and rev != cached_rev:
                sys.exit(
                    f"中止：远端 revision {rev} 已偏离本地缓存基准 {cached_rev}，"
                    f"请先运行 pull --doc {token} 合并或显式传 --force-latest。"
                )

    def write_section(
        self,
        page,
        xml_file,
        heading=None,
        replace_all=False,
        allow_resource_drop=False,
        expected_rev=None,
        force_latest=False,
    ):
        """Atomically replace a section (or full doc) using rich DocxXML with auto-extracted Mermaid files."""
        token, entry = self._resolve_single_page(page)
        raw_xml = Path(xml_file).read_text(encoding="utf-8").strip()
        doc = self.cli("docs", "+fetch", "--doc", entry["obj"], "--detail", "full")["document"]
        rev = doc["revision_id"]
        self._check_revision(token, entry, rev, expected_rev, force_latest)
        root_children = list(ET.fromstring(f"<root>{doc['content']}</root>"))
        blocks = root_children[1:]

        if replace_all:
            target_blocks = root_children
        else:
            idx = next(
                (i for i, b in enumerate(blocks) if HEADING.match(b.tag) and heading in "".join(b.itertext())),
                None,
            )
            if idx is None:
                sys.exit(f"未找到目标标题：{heading}")
            level = int(HEADING.match(blocks[idx].tag)[1])
            end = find_section_end(blocks, idx, level)
            target_blocks = blocks[idx:end]

        if not allow_resource_drop:
            _ensure_no_protected_resources(target_blocks)

        if replace_all:
            range_args = ["--start-block-id", "0", "--end-block-id", "-1"]
        else:
            start_id = target_blocks[0].get("id")
            if len(target_blocks) == 1:
                range_args = ["--block-id", start_id]
            elif end == len(blocks):
                range_args = ["--start-block-id", start_id, "--end-block-id", "-1"]
            else:
                end_id = last_sibling_block_id(target_blocks[-1])
                if not end_id:
                    print_segments(target_blocks, False)
                    sys.exit("中止：目标章节末尾块缺少 block ID，请按上述分段 ID 调用 docs +update。")
                range_args = ["--start-block-id", start_id, "--end-block-id", end_id]

        with tempfile.TemporaryDirectory(prefix="feishu-sec-") as td:
            prepared_xml = prepare_mermaid_files(raw_xml, td)
            (Path(td) / "_payload.xml").write_text(prepared_xml, encoding="utf-8")
            res = self.cli(
                "docs",
                "+update",
                "--doc",
                entry["obj"],
                "--command",
                "block_replace",
                *range_args,
                "--revision-id",
                str(rev),
                "--doc-format",
                "xml",
                "--content",
                "@./_payload.xml",
                cwd=td,
            )
        warnings = res.get("warnings") or []
        print(f"写入完成：{entry['path']} (base rev {rev}, warnings={warnings})")
        self.pull(only=[token], summary=True)

    def upsert_table_row(self, page, key, cells, heading=None, expected_rev=None, force_latest=False):
        """Update a matching table row (by first column text) or append a row while preserving colgroup and styles."""
        token, entry = self._resolve_single_page(page)
        doc = self.cli("docs", "+fetch", "--doc", entry["obj"], "--detail", "full")["document"]
        rev = doc["revision_id"]
        self._check_revision(token, entry, rev, expected_rev, force_latest)
        blocks = list(ET.fromstring(f"<root>{doc['content']}</root>"))[1:]

        search_slice = blocks
        if heading:
            idx = next(
                (i for i, b in enumerate(blocks) if HEADING.match(b.tag) and heading in "".join(b.itertext())), None
            )
            if idx is None:
                sys.exit(f"未找到目标标题：{heading}")
            end = find_section_end(blocks, idx, int(HEADING.match(blocks[idx].tag)[1]))
            search_slice = blocks[idx:end]

        table = next((b for b in search_slice if b.tag == "table"), None)
        if table is None:
            sys.exit("目标范围内未找到 <table>。")
        _ensure_no_protected_resources([table])
        table_id = table.get("id")
        if not table_id:
            sys.exit("目标 <table> 缺少 block ID。")

        clone = ET.fromstring(ET.tostring(table, encoding="unicode"))
        for el in clone.iter():
            el.attrib.pop("id", None)

        tbody = clone.find("tbody")
        if tbody is None:
            tbody = ET.SubElement(clone, "tbody")

        new_tr = ET.Element("tr")
        for c in cells:
            td = ET.SubElement(new_tr, "td")
            for child in parse_cell_elements(c):
                td.append(child)

        replaced = False
        target_key = key.strip()
        for i, tr in enumerate(list(tbody.findall("tr"))):
            tds = tr.findall("td")
            if tds and "".join(tds[0].itertext()).strip() == target_key:
                # Preserve existing td attributes (e.g., vertical-align, background-color) when column counts match
                if len(tds) == len(cells):
                    for old_td, new_td in zip(tds, new_tr.findall("td")):
                        new_td.attrib.update(old_td.attrib)
                tbody.remove(tr)
                tbody.insert(i, new_tr)
                replaced = True
                break
        if not replaced:
            tbody.append(new_tr)

        table_xml = ET.tostring(clone, encoding="unicode")
        with tempfile.TemporaryDirectory(prefix="feishu-tbl-") as td:
            (Path(td) / "_table.xml").write_text(table_xml, encoding="utf-8")
            res = self.cli(
                "docs",
                "+update",
                "--doc",
                entry["obj"],
                "--command",
                "block_replace",
                "--block-id",
                table_id,
                "--revision-id",
                str(rev),
                "--doc-format",
                "xml",
                "--content",
                "@./_table.xml",
                cwd=td,
            )
        action = "更新行" if replaced else "追加行"
        print(
            f"表格{action}完成：{entry['path']} [{target_key}] (base rev {rev}, warnings={res.get('warnings') or []})"
        )
        self.pull(only=[token], summary=True)


def find_section_end(blocks, start_idx, level):
    return next(
        (
            j
            for j in range(start_idx + 1, len(blocks))
            if HEADING.match(blocks[j].tag) and int(HEADING.match(blocks[j].tag)[1]) <= level
        ),
        len(blocks),
    )


def find(entries, query):
    exact = [
        (t, e)
        for t, e in entries.items()
        if query in (t, e["obj"], e["path"], e["title"]) or e["path"].endswith("/" + query)
    ]
    return exact or [(t, e) for t, e in entries.items() if query in e["title"] or query in e["path"]]


def header(entry, token, base):
    return (
        "---\n"
        f"title: {entry['title']}\n"
        f"url: {base}/wiki/{token}\n"
        f"obj: {entry['obj']}\n"
        f"type: {entry['type']}\n"
        f"revision: {entry.get('revision')}\n"
        "---\n\n"
    )


def strip_header(text):
    return text.split("---\n\n", 1)[1] if text.startswith("---\n") and "---\n\n" in text else text


def print_segments(blocks, to_end):
    run = []

    def flush():
        if len(run) == 1:
            print(f"block {run[0].get('id')} <{run[0].tag}>")
        elif run:
            print(f"range {run[0].get('id')} … {run[-1].get('id')} ({len(run)} blocks)")
        run.clear()

    for block in blocks:
        if block.get("id"):
            run.append(block)
            if block.tag == "whiteboard" and block.get("type") != "mermaid":
                flush()
                print(f"native whiteboard {block.get('id')}：留在替换范围之外")
        else:
            flush()
            items = [li.get("id") for li in block if li.get("id")]
            print(f"{block.tag} without id ({len(items)} items): {' '.join(items)}")
    flush()
    if to_end:
        print("section reaches document end: --end-block-id -1 also works")


def print_report(report, removed, total, docs, diff_lines):
    for kind, path, old, new in report:
        if kind == "new":
            print(f"new\t{path} ({len(new)} chars)")
            continue
        if old == new:
            print(f"{kind}\t{path}")
            continue
        lines = [
            line
            for line in difflib.unified_diff(old.splitlines(), new.splitlines(), n=1, lineterm="")
            if not line.startswith(("---", "+++"))
        ]
        print(f"{kind}\t{path}")
        if diff_lines > 0:
            print("\n".join(lines[:diff_lines]))
        if len(lines) > diff_lines:
            print(f"… 还有 {len(lines) - diff_lines} 行改动，见 {docs / path}")
    for path in removed:
        print(f"removed\t{path}")
    if not report and not removed:
        print(f"up to date ({total} pages)")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mirror", type=Path, help="Cache directory (default ~/.cache/feishu-memory/<space>).")
    sub = parser.add_subparsers(dest="command", required=True)

    sync_p = sub.add_parser("sync", help="Sync Wiki tree metadata, update core pages, and write TREE.md.")
    sync_p.add_argument("--check-update", action="store_true", help="Force immediate git and lark-cli version check.")

    sub.add_parser("status", help="List pages changed on the remote since the last sync.")

    pull = sub.add_parser("pull", help="Fetch changed or uncached pages (optionally scoped).")
    pull.add_argument(
        "--scope", action="append", default=[], help="Only fetch pages matching this directory or path prefix."
    )
    pull.add_argument(
        "--doc", action="append", default=[], help="Force refetch specific pages (token, URL, path or title)."
    )
    pull.add_argument("--diff-lines", type=int, default=40)
    pull.add_argument("--summary", action="store_true", help="Print change counts without page diffs.")

    locate = sub.add_parser("locate", help="Print block IDs for a heading or text in a page.")
    locate.add_argument("page", help="Node/obj token, mirror path or title.")
    locate.add_argument("text")

    ws = sub.add_parser(
        "write-section", help="Replace a section (or full doc) from rich DocxXML with Mermaid auto-extraction."
    )
    ws.add_argument("--doc", required=True, help="Target page (token, URL, path or title).")
    ws.add_argument("--xml-file", required=True, type=Path, help="Path to DocxXML payload file (in /tmp).")
    group = ws.add_mutually_exclusive_group(required=True)
    group.add_argument("--heading", help="Target heading text to replace.")
    group.add_argument("--all", action="store_true", help="Replace entire document (must start with <title>).")
    ws.add_argument(
        "--allow-resource-drop", action="store_true", help="Allow replacing content containing protected resources."
    )

    ut = sub.add_parser("upsert-table-row", help="Update or append a row in a Feishu DocxXML table preserving styles.")
    ut.add_argument("--doc", required=True, help="Target page (token, URL, path or title).")
    ut.add_argument("--heading", help="Optional heading scoping which table to edit.")
    ut.add_argument("--key", required=True, help="Plain-text match key for the first column.")
    ut.add_argument(
        "--cells-json", required=True, help="JSON array of cell strings (supports inline XML like <a>, <b>, <code>)."
    )
    for command in (ws, ut):
        command.add_argument(
            "--revision-id", type=int, default=None, help="Require this remote revision as the draft base."
        )
        command.add_argument(
            "--force-latest", action="store_true", help="Ignore the cached base when no revision is specified."
        )

    args = parser.parse_args()
    mirror = Mirror(json.loads(CONFIG.read_text(encoding="utf-8")), args.mirror)
    if args.command == "sync":
        mirror.sync(check_update=args.check_update)
    elif args.command == "status":
        mirror.status()
    elif args.command == "pull":
        docs = [urlparse(d).path.rstrip("/").split("/")[-1] if "://" in d else d for d in args.doc]
        mirror.pull(docs, args.scope, args.diff_lines, args.summary)
    elif args.command == "locate":
        mirror.locate(args.page, args.text)
    elif args.command == "write-section":
        mirror.write_section(
            args.doc,
            args.xml_file,
            heading=args.heading,
            replace_all=args.all,
            allow_resource_drop=args.allow_resource_drop,
            expected_rev=args.revision_id,
            force_latest=args.force_latest,
        )
    else:
        cells = json.loads(args.cells_json)
        if not isinstance(cells, list) or not cells:
            sys.exit("--cells-json 必须是非空 JSON 数组。")
        mirror.upsert_table_row(
            args.doc,
            args.key,
            cells,
            heading=args.heading,
            expected_rev=args.revision_id,
            force_latest=args.force_latest,
        )


if __name__ == "__main__":
    main()
