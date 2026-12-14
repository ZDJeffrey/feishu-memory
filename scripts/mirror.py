#!/usr/bin/env python3
"""Maintain a lazy-loaded Markdown cache and atomic XML write helpers for the memory Wiki."""

import argparse
import copy
import difflib
import hashlib
import json
import os
import platform as py_platform
import re
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from html import escape as xml_escape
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
MERMAID_WB_RE = re.compile(r'<whiteboard\b(?![^>]*\bpath=)[^>]*\btype="mermaid"[^>]*>([\s\S]*?)</whiteboard>')
NATIVE_RESOURCE_TAGS = {"sheet", "bitable", "base_ref", "html5-block", "synced_reference", "synced_source"}
VER_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")
MIN_LARK_CLI = (1, 0, 100)
GIT_CHECK_TTL = 86400
CLI_NOTICE_TTL = 7 * 86400
CORE_PREFIXES = ("知识与协作入口.md", "知识与协作入口/核心协作准则", "知识与协作入口/Agent 记忆/")
TZ_UTC8 = timezone(timedelta(hours=8))
DISCLAIMER_RE = re.compile(
    r"不代表|不能据此|不等同于|不构成|不是最优值|不是最低|不能外推|不能单独归因|"
    r"仅用于筛选|尚不能断言|简化伪代码|省略了?错误处理|本轮未验证"
)
QUIZ_RE = re.compile(r"想一想为什么|先猜一猜|试着预测|不妨想一想")
FRAGMENT_COLON_RE = re.compile(r"^(?:可能有|主要有|原因有|包括)[^。]{0,8}[:：]$")
INDEX_HEADER_RE = re.compile(r"页面|子页|目录|按任务查找|内容摘要|当前状态|主题")
SKIP_PROSE_TAGS = frozenset({"pre", "code", "whiteboard", "latex"})
BLOCK_BREAK_TAGS = frozenset({"p", "li", "td", "th", "blockquote", "callout", *(f"h{i}" for i in range(1, 10))})
BLOAT_EXEMPT_SUFFIXES = ("部署配置快照.md", "技术写作学习指南.md")
ARCHIVE_DIR_MARKERS = ("历史归档/", "论文/每日导读/2026-11/")
MERMAID_RAW_RE = re.compile(r'<whiteboard\b((?:[^>"\']|"[^"]*"|\'[^\']*\')*?)(?<!/)>([\s\S]*?)</whiteboard>')
MD_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
MD_TABLE_SEP_RE = re.compile(r"^\|(?:\s*:?-+:?\s*\|)+\s*$")
MD_NON_PARA_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)]|>|(?:---+|\*\*\*+|___+)\s*$)")
MD_HTML_BLOCK_RE = re.compile(r"^\s*</?(?:callout|whiteboard|pre|table|ul|ol|hr|title|latex)\b", re.IGNORECASE)
MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
MD_BOLD_RE = re.compile(r"\*\*.+?\*\*|<b>.+?</b>")
XML_INLINE_TAG_RE = re.compile(r"<[^>]+>")
XML_SKIP_OPEN_RE = re.compile(r"^\s*<(pre|whiteboard|latex)\b", re.IGNORECASE)
CALLOUT_OPEN_RE = re.compile(r"^\s*<callout\b", re.IGNORECASE)
CALLOUT_CLOSE_RE = re.compile(r"^\s*</callout>", re.IGNORECASE)
HTML_LINK_RE = re.compile(r"<a\b", re.IGNORECASE)
BR_TAG_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
INLINE_CODE_RE = re.compile(r"(`+)([^`]|[^`].*?[^`])\1")
XML_SKIP_BLOCK_RE = re.compile(r"<(pre|whiteboard|latex|code)\b[^>]*>[\s\S]*?</\1>", re.IGNORECASE)
SECRET_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"cli_[a-z0-9]{12,}"),
    re.compile(r"Bearer\s+[A-Za-z0-9._~+/=-]{12,}"),
    re.compile(
        r"(?i)(api[_-]?key|app[_-]?secret|secret|token|password|authorization)"
        r"\s*[:=]\s*['\"]?[A-Za-z0-9._~+/=-]{12,}['\"]?"
    ),
)
AGY_NOISE_RE = re.compile(
    r"<(ADDITIONAL_METADATA|USER_SETTINGS_CHANGE|SYSTEM_MESSAGE)>[\s\S]*?</\1>",
    re.IGNORECASE,
)
AGY_REQUEST_RE = re.compile(r"<USER_REQUEST>([\s\S]*?)</USER_REQUEST>", re.IGNORECASE)
CODEX_INJECT_RE = re.compile(
    r"(?:^|\n)# AGENTS\.md instructions\s*<INSTRUCTIONS>[\s\S]*?</INSTRUCTIONS>"
    r"|<(environment_context|INSTRUCTIONS|skill|user_instructions|permissions instructions|turn_aborted)>"
    r"[\s\S]*?</\1>",
    re.IGNORECASE,
)
SESSION_FILE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})__([A-Za-z0-9_-]+)__(.+)\.md$")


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


def _cli_error_message(data):
    err_obj = data.get("error")
    return str(err_obj.get("message", data) if isinstance(err_obj, dict) else (err_obj or data))


class Cli:
    def __init__(self, profile):
        self.profile = profile
        self.update_notice = None

    def _run(self, cmd, cwd=None):
        for attempt in range(5):
            proc = subprocess.run(cmd, capture_output=True, text=True, cwd=cwd)
            text = proc.stdout or proc.stderr
            data = None
            try:
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    data = parsed
            except json.JSONDecodeError:
                pass
            if data is not None:
                notice = data.get("_notice", {}).get("update")
                if isinstance(notice, dict):
                    self.update_notice = notice
                if not data.get("ok"):
                    message = _cli_error_message(data)
                    if "frequency limit" in message and attempt < 4:
                        time.sleep(2**attempt)
                        continue
            return proc, data

    def __call__(self, *args, cwd=None):
        cmd = ["lark-cli", "--profile", self.profile, *args, "--as", "user"]
        proc, data = self._run(cmd, cwd=cwd)
        if data is None:
            sys.exit(f"lark-cli {' '.join(args[:2])}: {proc.stderr.strip() or proc.stdout.strip()}")
        if data.get("ok"):
            return data["data"]
        sys.exit(f"lark-cli {' '.join(args[:2])}: {_cli_error_message(data)}")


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


def _tostring_stripped(el):
    return ET.tostring(el, encoding="unicode").strip()


def _open_tag(el):
    empty = ET.tostring(ET.Element(el.tag, el.attrib), encoding="unicode", short_empty_elements=False)
    return empty[: -len(el.tag) - 3]


def _serialize_draft_block(block):
    children = list(block)
    if block.tag in ("ul", "ol", "callout", "blockquote"):
        if (
            not (block.text and block.text.strip())
            and children
            and all(not (c.tail and c.tail.strip()) for c in children)
        ):
            inner = "\n".join(_serialize_draft_block(child) for child in children)
            return f"{_open_tag(block)}\n{inner}\n</{block.tag}>"
        return _tostring_stripped(block)
    if block.tag == "table":
        if (
            not (block.text and block.text.strip())
            and children
            and all(not (c.tail and c.tail.strip()) for c in children)
        ):
            lines = [_open_tag(block)]
            for child in children:
                grand = list(child)
                if (
                    child.tag in ("thead", "tbody")
                    and not (child.text and child.text.strip())
                    and grand
                    and all(not (g.tail and g.tail.strip()) for g in grand)
                ):
                    lines.append(_open_tag(child))
                    lines.extend(_tostring_stripped(row) for row in grand)
                    lines.append(f"</{child.tag}>")
                else:
                    lines.append(_tostring_stripped(child))
            lines.append(f"</{block.tag}>")
            return "\n".join(lines)
        return _tostring_stripped(block)
    if block.tag == "whiteboard" and block.get("type") == "mermaid":
        code = "".join(block.itertext()).strip()
        if code:
            return f"{_open_tag(block)}\n{code}\n</whiteboard>"
        return f"{_open_tag(block)}</whiteboard>"
    return _tostring_stripped(block)


def format_draft_xml(blocks, keep_ids=False):
    """Format parsed DocxXML blocks into edit_file-friendly multi-line draft XML."""
    parts = []
    for block in blocks:
        clone = copy.deepcopy(block)
        clone.tail = None
        for el in clone.iter():
            if HEADING.match(el.tag):
                el.attrib.pop("seq-marker", None)
            if not keep_ids:
                el.attrib.pop("id", None)
                if el.tag == "whiteboard" and el.get("type") == "mermaid":
                    el.attrib.pop("token", None)
        parts.append(_serialize_draft_block(clone))
    return "\n".join(parts)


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


def _sentence_snippet(text, start, end):
    left = max((text.rfind(sep, 0, start) for sep in "。！？\n"), default=-1)
    right_candidates = [idx for sep in "。！？\n" if (idx := text.find(sep, end)) != -1]
    right = min(right_candidates) + 1 if right_candidates else len(text)
    snippet = " ".join(text[left + 1 : right].split())
    return snippet[:100] + ("…" if len(snippet) > 100 else "")


def _check_prose_rules(prose_text, page_path="", prefix=""):
    warnings = []
    if not page_path.endswith("写作规范.md"):
        for m in DISCLAIMER_RE.finditer(prose_text):
            snippet = _sentence_snippet(prose_text, m.start(), m.end())
            warnings.append(
                f"{prefix}[anti_disclaimer] 命中免责词「{m.group(0)}」（片段：{snippet}）"
                " — 若非反直觉边界辨析，建议改为正面陈述已验证条件或待验收范围"
            )
    if "交互学习" not in page_path and not page_path.endswith("写作规范.md"):
        for m in QUIZ_RE.finditer(prose_text):
            snippet = _sentence_snippet(prose_text, m.start(), m.end())
            warnings.append(
                f"{prefix}[anti_fragment_and_quiz] 命中课堂猜谜腔「{m.group(0)}」（片段：{snippet}）"
                " — 直接给出机制结论，仅在交互学习页保留引导提问"
            )
    return warnings


def _check_block_rules(block_items, prefix=""):
    hard_errors = []
    soft_warnings = []
    run = []

    def flush_run():
        if len(run) >= 4:
            soft_warnings.append(
                f"{prefix}[anti_text_wall] 连续 {len(run)} 段超过 110 字且均无粗体"
                f"（首段：{run[0][:45]}…）— 请在段首直给结论并用 <b>…</b> 标出关键结论或核心指标"
            )
        run.clear()

    for idx, (is_heading, is_para, text, has_bold) in enumerate(block_items):
        if is_para and len(text) > 260 and not has_bold:
            soft_warnings.append(
                f"{prefix}[anti_text_wall] 单段 {len(text)} 字超过 260 字且无粗体"
                f"（段首：{text[:45]}…）— 请在段首直给结论并用 <b>…</b> 标出关键结论或核心指标"
            )
        if is_para and len(text) > 110 and not has_bold:
            run.append(text)
        else:
            flush_run()
        if is_heading and idx + 1 < len(block_items) and block_items[idx + 1][1]:
            compact = re.sub(r"\s+", "", block_items[idx + 1][2])
            if len(compact) <= 4 and compact.endswith("。"):
                hard_errors.append(
                    f"{prefix}[hard_orphan_fragment] 标题后紧跟截断残句「{compact}」 — 请用完整主谓宾结论句直接承接标题"
                )
            elif (len(compact) <= 6 and compact.endswith("。")) or FRAGMENT_COLON_RE.match(compact):
                soft_warnings.append(
                    f"{prefix}[anti_fragment_and_quiz] 标题后紧跟断头短句或悬空冒号「{compact}」"
                    " — 请用完整主谓宾结论句直接承接标题"
                )
    flush_run()
    return hard_errors, soft_warnings


def _check_table_cells(header_cells, body_rows, table_idx, prefix=""):
    hard_errors = []
    soft_warnings = []
    col_count = len(header_cells)
    header_text = " ".join(header_cells)
    is_index = 0 < col_count <= 3 and bool(INDEX_HEADER_RE.search(header_text))
    hard_char_limit = 380 if is_index else 650
    soft_char_limit = 190 if is_index else 320
    br_limit = 2 if is_index else 4
    kind = "索引表" if is_index else "技术表"
    for r_idx, row in enumerate(body_rows, 1):
        for c_idx, (cell_text, br_count, a_count) in enumerate(row, 1):
            if len(cell_text) > hard_char_limit:
                hard_errors.append(
                    f"{prefix}[hard_extreme_bloat] 第 {table_idx} 个{kind}第 {r_idx} 行第 {c_idx} 列"
                    f"文本 {len(cell_text)} 字超过硬上限 {hard_char_limit}（{cell_text[:35]}…）"
                )
            elif len(cell_text) > soft_char_limit:
                soft_warnings.append(
                    f"{prefix}[anti_fat_cell] 第 {table_idx} 个{kind}第 {r_idx} 行第 {c_idx} 列"
                    f"文本 {len(cell_text)} 字超过推荐上限 {soft_char_limit}（{cell_text[:35]}…）"
                )
            if br_count > br_limit:
                soft_warnings.append(
                    f"{prefix}[anti_fat_cell] 第 {table_idx} 个{kind}第 {r_idx} 行第 {c_idx} 列"
                    f"含 {br_count} 个 <br> 超过上限 {br_limit}"
                )
            if is_index and a_count > 8:
                hard_errors.append(
                    f"{prefix}[hard_extreme_bloat] 第 {table_idx} 个{kind}第 {r_idx} 行第 {c_idx} 列"
                    f"含 {a_count} 个链接超过硬上限 8"
                )
            elif is_index and a_count > 4:
                soft_warnings.append(
                    f"{prefix}[anti_fat_cell] 第 {table_idx} 个{kind}第 {r_idx} 行第 {c_idx} 列"
                    f"含 {a_count} 个链接超过上限 4"
                )
    return hard_errors, soft_warnings


def _sanitize_xml_for_parse(xml_text):
    def repl(match):
        attrs, body = match.group(1), match.group(2)
        if "mermaid" not in attrs:
            return match.group(0)
        if "--&gt;" in body or "&lt;" in body or "&gt;" in body or "&amp;" in body:
            body = xml_unescape(body)
        return f"<whiteboard{attrs}>{xml_escape(body, quote=False)}</whiteboard>"

    return MERMAID_RAW_RE.sub(repl, xml_text)


def _parse_xml_blocks(xml_text):
    safe = _sanitize_xml_for_parse(xml_text)
    try:
        return list(ET.fromstring(f"<root>{safe}</root>"))
    except ET.ParseError as exc:
        sys.exit(f"DocxXML 解析失败 ({exc})")


def _extract_xml_prose(el):
    if el.tag in SKIP_PROSE_TAGS:
        return ""
    parts = [el.text or ""]
    for child in el:
        parts.append(_extract_xml_prose(child))
        parts.append(child.tail or "")
    if el.tag in BLOCK_BREAK_TAGS:
        parts.append("\n")
    return "".join(parts)


def _block_logical_lines(block):
    if block.tag == "table":
        return len(block.findall(".//tr"))
    if block.tag in ("ul", "ol"):
        return len(block.findall(".//li"))
    if block.tag in ("pre", "whiteboard"):
        text = "".join(block.itertext()).strip("\n")
        return max(1, len(text.splitlines()))
    return 1


def _check_page_bloat(logical_lines, page_path, soft_limit, hard_limit, label, prefix=""):
    if "历史归档/" in page_path or page_path.endswith(BLOAT_EXEMPT_SUFFIXES):
        return [], []
    if logical_lines > hard_limit:
        return [
            f"{prefix}[hard_extreme_bloat] {label} {logical_lines} 超过硬上限 {hard_limit}"
            " — 极端膨胀：请破坏性合并过时轮次、将旧阶段移入 历史归档/ 或拆分为均衡子页"
        ], []
    if logical_lines > soft_limit:
        return [], [
            f"{prefix}[anti_append_bloat] {label} {logical_lines} 超过推荐上限 {soft_limit}"
            " — 建议评估合并过时轮次、将旧阶段移入 历史归档/ 或拆分为均衡子页"
        ]
    return [], []


def find_xml_lint_issues(xml_text, page_path="", full_blocks_after=None):
    """Collect (hard_errors, soft_warnings) for a DocxXML payload."""
    parsed = _parse_xml_blocks(xml_text)
    top_blocks = [b for b in parsed if b.tag != "title"]
    prose = "\n".join(_extract_xml_prose(b) for b in top_blocks)
    hard_errors = []
    soft_warnings = _check_prose_rules(prose, page_path=page_path)

    block_items = [
        (bool(HEADING.match(b.tag)), b.tag == "p", "".join(b.itertext()).strip(), b.find(".//b") is not None)
        for b in top_blocks
    ]
    block_hard, block_soft = _check_block_rules(block_items)
    hard_errors.extend(block_hard)
    soft_warnings.extend(block_soft)

    table_idx = 0
    for block in top_blocks:
        for table in block.iter("table"):
            table_idx += 1
            head_tr = table.find("./thead/tr")
            if head_tr is None:
                head_tr = next((tr for tr in table.findall(".//tr") if tr.find("th") is not None), None)
            header_cells = (
                ["".join(c.itertext()).strip() for c in head_tr if c.tag in ("th", "td")] if head_tr is not None else []
            )
            body_rows = []
            for tr in table.findall("./tbody/tr"):
                row = [
                    ("".join(td.itertext()).strip(), sum(1 for _ in td.iter("br")), sum(1 for _ in td.iter("a")))
                    for td in tr.findall("td")
                ]
                if row:
                    body_rows.append(row)
            tbl_hard, tbl_soft = _check_table_cells(header_cells, body_rows, table_idx)
            hard_errors.extend(tbl_hard)
            soft_warnings.extend(tbl_soft)

    blocks_for_size = top_blocks if full_blocks_after is None else [b for b in full_blocks_after if b.tag != "title"]
    logical_lines = sum(_block_logical_lines(b) for b in blocks_for_size)
    bloat_hard, bloat_soft = _check_page_bloat(logical_lines, page_path, 420, 750, "文档逻辑行数")
    hard_errors.extend(bloat_hard)
    soft_warnings.extend(bloat_soft)
    return hard_errors, soft_warnings


def lint_xml_payload(xml_text, page_path="", full_blocks_after=None):
    """Tiered pre-write gate: abort with sys.exit on L0 hard errors and return L1 soft warnings."""
    hard_errors, soft_warnings = find_xml_lint_issues(
        xml_text, page_path=page_path, full_blocks_after=full_blocks_after
    )
    if hard_errors:
        sys.exit("DocxXML L0 安全门禁未通过，已中止写入：\n" + "\n".join(f"- {item}" for item in hard_errors))
    return soft_warnings


def lint_xml_files(xml_files, page_hint="", strict=False):
    """Lint local draft DocxXML file(s) offline and exit 1 on L0 errors (or L1 warnings with strict=True)."""
    paths = [Path(xf) for xf in xml_files]
    multi = len(paths) > 1
    all_hard = []
    all_soft = []
    bad_files = 0
    total_logical_lines = 0
    for xf in paths:
        if not xf.is_file():
            sys.exit(f"XML 文件不存在：{xf}")
        raw_xml = xf.read_text(encoding="utf-8")
        file_hard, file_soft = find_xml_lint_issues(raw_xml, page_path=page_hint)
        top_blocks = [b for b in _parse_xml_blocks(raw_xml) if b.tag != "title"]
        total_logical_lines += sum(_block_logical_lines(b) for b in top_blocks)
        if file_hard or file_soft:
            bad_files += 1
            prefix = f"{xf.name}: " if multi else ""
            all_hard.extend(f"{prefix}{line}" for line in file_hard)
            all_soft.extend(f"{prefix}{line}" for line in file_soft)
    for line in all_hard:
        print(f"[L0-error] {line}")
    for line in all_soft:
        print(f"[L1-warn] {line}")
    if all_hard:
        print(
            f"xml lint failed: {len(all_hard)} L0 errors, {len(all_soft)} L1 warnings"
            f" in {bad_files}/{len(paths)} files ({total_logical_lines} logical lines)"
        )
        sys.exit(1)
    if all_soft:
        if strict:
            print(
                f"xml lint failed (strict): {len(all_soft)} L1 warnings"
                f" in {bad_files}/{len(paths)} files ({total_logical_lines} logical lines)"
            )
            sys.exit(1)
        print(
            f"xml lint passed with {len(all_soft)} warnings ({len(paths)} files, {total_logical_lines} logical lines)"
        )
        return
    print(f"xml lint clean: {len(paths)} files ({total_logical_lines} logical lines)")


def _md_plain_text(raw):
    text = BR_TAG_RE.sub(" ", raw)
    text = MD_LINK_RE.sub(r"\1", text)
    text = XML_INLINE_TAG_RE.sub("", text)
    text = text.replace("**", "").replace("__", "").replace("`", "")
    return " ".join(text.split())


def _split_md_table_row(line):
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    return [cell.replace("\\|", "|").strip() for cell in re.split(r"(?<!\\)\|", s)]


def _strip_md_code(raw):
    return INLINE_CODE_RE.sub(" ", XML_SKIP_BLOCK_RE.sub(" ", raw))


def find_markdown_lint_issues(md_text, page_path=""):
    """Collect equivalent writing and scale violations for a cached Markdown file."""
    body = strip_header(md_text)
    prefix = f"{page_path}: " if page_path else ""
    lines = body.splitlines()
    prose_lines = []
    top_blocks = []
    table_hard = []
    table_soft = []
    para_buf = []
    table_idx = 0
    logical_lines = 0

    fence_char = None
    fence_len = 0
    xml_skip_tag = None
    callout_depth = 0

    def flush_para():
        if not para_buf:
            return
        raw_para = " ".join(part.strip() for part in para_buf)
        para_buf.clear()
        has_bold = bool(MD_BOLD_RE.search(_strip_md_code(raw_para)))
        plain = _md_plain_text(raw_para)
        if plain:
            top_blocks.append((False, True, plain, has_bold))

    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if stripped.startswith("<title>") and stripped.endswith("</title>"):
            i += 1
            continue

        fence_m = MD_FENCE_RE.match(line)
        if fence_char is not None:
            if stripped:
                logical_lines += 1
            if fence_m and fence_m.group(1)[0] == fence_char and len(fence_m.group(1)) >= fence_len:
                if stripped == fence_m.group(1):
                    logical_lines -= 1
                fence_char = None
                fence_len = 0
            i += 1
            continue

        if fence_m:
            flush_para()
            top_blocks.append((False, False, "", False))
            fence_char = fence_m.group(1)[0]
            fence_len = len(fence_m.group(1))
            i += 1
            continue

        if xml_skip_tag is not None:
            if stripped:
                logical_lines += 1
            if f"</{xml_skip_tag}>" in stripped.lower():
                xml_skip_tag = None
            i += 1
            continue

        skip_open = XML_SKIP_OPEN_RE.match(line)
        if skip_open:
            flush_para()
            top_blocks.append((False, False, "", False))
            if stripped:
                logical_lines += 1
            tag = skip_open.group(1).lower()
            if f"</{tag}>" not in line.lower() and not stripped.endswith("/>"):
                xml_skip_tag = tag
            i += 1
            continue

        if CALLOUT_OPEN_RE.match(line):
            flush_para()
            top_blocks.append((False, False, "", False))
            callout_depth += 1
            if stripped:
                logical_lines += 1
            i += 1
            continue

        if CALLOUT_CLOSE_RE.match(line):
            callout_depth = max(0, callout_depth - 1)
            if stripped:
                logical_lines += 1
            i += 1
            continue

        if stripped and not MD_TABLE_SEP_RE.match(stripped):
            logical_lines += 1

        prose_lines.append(_strip_md_code(line))

        if callout_depth > 0:
            i += 1
            continue

        if not stripped:
            flush_para()
            i += 1
            continue

        if (
            stripped.startswith("|")
            and stripped.endswith("|")
            and i + 1 < len(lines)
            and MD_TABLE_SEP_RE.match(lines[i + 1].strip())
        ):
            flush_para()
            top_blocks.append((False, False, "", False))
            table_idx += 1
            header_cells = [_md_plain_text(c) for c in _split_md_table_row(line)]
            i += 2
            body_rows = []
            while i < len(lines):
                row_s = lines[i].strip()
                if not (row_s.startswith("|") and row_s.endswith("|")):
                    break
                logical_lines += 1
                prose_lines.append(_strip_md_code(lines[i]))
                raw_cells = _split_md_table_row(lines[i])
                row = [
                    (
                        _md_plain_text(cell),
                        len(BR_TAG_RE.findall(cell)),
                        len(MD_LINK_RE.findall(cell)) + len(HTML_LINK_RE.findall(cell)),
                    )
                    for cell in raw_cells
                ]
                if row:
                    body_rows.append(row)
                i += 1
            tbl_hard, tbl_soft = _check_table_cells(header_cells, body_rows, table_idx, prefix=prefix)
            table_hard.extend(tbl_hard)
            table_soft.extend(tbl_soft)
            continue

        heading_m = MD_HEADING_RE.match(stripped)
        if heading_m:
            flush_para()
            top_blocks.append((True, False, _md_plain_text(heading_m.group(2)), False))
            i += 1
            continue

        if MD_NON_PARA_RE.match(line) or MD_HTML_BLOCK_RE.match(line):
            flush_para()
            top_blocks.append((False, False, "", False))
            i += 1
            continue

        para_buf.append(line)
        i += 1

    flush_para()

    hard_errors = list(table_hard)
    soft_warnings = _check_prose_rules("\n".join(prose_lines), page_path=page_path, prefix=prefix)
    soft_warnings.extend(table_soft)
    block_hard, block_soft = _check_block_rules(top_blocks, prefix=prefix)
    hard_errors.extend(block_hard)
    soft_warnings.extend(block_soft)

    bloat_hard, bloat_soft = _check_page_bloat(logical_lines, page_path, 480, 850, "文档逻辑非空行数", prefix=prefix)
    hard_errors.extend(bloat_hard)
    soft_warnings.extend(bloat_soft)
    return hard_errors, soft_warnings


def redact_secrets(text):
    """Deterministically mask API keys, app secrets, bearer tokens, and auth credentials."""
    for pattern in SECRET_PATTERNS:
        text = pattern.sub("[REDACTED]", text)
    return text


def _parse_iso_to_utc8(raw_ts):
    if raw_ts is None or raw_ts == "":
        return None
    try:
        if isinstance(raw_ts, (int, float)):
            return datetime.fromtimestamp(raw_ts, tz=TZ_UTC8)
        s = str(raw_ts).strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(TZ_UTC8)
    except ValueError:
        return None


def _clip_summary(text, limit=100):
    compact = " ".join(str(text).split())
    return compact[: limit - 3] + "..." if len(compact) > limit else compact


def _summarize_tool_args(raw_args):
    if raw_args is None:
        return ""
    obj = raw_args
    if isinstance(raw_args, str):
        stripped = raw_args.strip()
        if stripped.startswith("{"):
            try:
                obj = json.loads(stripped)
            except json.JSONDecodeError:
                obj = stripped
        else:
            return _clip_summary(stripped)
    if isinstance(obj, dict):
        priority = (
            "CommandLine",
            "command",
            "cmd",
            "Path",
            "path",
            "TargetFile",
            "file_path",
            "query",
            "focus",
            "Description",
            "Prompt",
            "Recipient",
        )
        val = next((obj[k] for k in priority if k in obj and obj[k] not in (None, "")), None)
        if val is None and obj:
            val = next(iter(obj.values()))
        if isinstance(val, str):
            s = val.strip()
            if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
                try:
                    val = json.loads(s)
                except json.JSONDecodeError:
                    pass
        return _clip_summary(val if val is not None else "")
    return _clip_summary(obj)


def _extract_text_parts(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") in ("text", "input_text", "output_text"):
                parts.append(item.get("text") or "")
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(p for p in parts if p)
    return ""


def _detect_platform(transcript_path):
    text = str(transcript_path)
    try:
        with transcript_path.open("r", encoding="utf-8", errors="replace") as fh:
            head_lines = [line for _, line in zip(range(40), fh)]
    except OSError as exc:
        sys.exit(f"无法读取会话日志 {transcript_path}: {exc}")
    for line in head_lines:
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(rec, dict):
            continue
        kind = rec.get("type")
        if kind in ("USER_INPUT", "PLANNER_RESPONSE", "SYSTEM_MESSAGE", "CHECKPOINT"):
            return "antigravity"
        if kind in ("session_meta", "response_item", "event_msg"):
            return "codex"
        if kind in ("user", "assistant") and "message" in rec:
            return "claude"
    if ".gemini/antigravity" in text:
        return "antigravity"
    if ".codex" in text:
        return "codex"
    if ".claude" in text:
        return "claude"
    sys.exit(f"无法识别会话日志平台格式：{transcript_path}，请通过 --platform 显式指定。")


def _codex_session_meta_id(path):
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for _ in range(10):
                line = fh.readline()
                if not line:
                    break
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(rec, dict) and rec.get("type") == "session_meta":
                    pl = rec.get("payload") or {}
                    return pl.get("session_id") or pl.get("id") or ""
    except OSError:
        return ""
    return ""


def locate_transcript(transcript_path=None, session_id=None, platform="auto"):
    """Locate a transcript JSONL file and resolve its platform."""
    if transcript_path is not None:
        path = Path(transcript_path).expanduser()
        if not path.is_file():
            sys.exit(f"未找到会话日志：{path}")
        plat = _detect_platform(path) if platform == "auto" else platform
        return path, plat

    home = Path.home()
    candidates = []
    if platform in ("auto", "antigravity"):
        agy_root = home / ".gemini/antigravity/brain"
        if agy_root.is_dir():
            candidates.extend(("antigravity", p) for p in agy_root.glob("*/.system_generated/logs/transcript.jsonl"))
    if platform in ("auto", "codex"):
        for sub in (".codex/sessions", ".codex/archived_sessions"):
            c_root = home / sub
            if c_root.is_dir():
                candidates.extend(("codex", p) for p in c_root.rglob("*.jsonl"))
    if platform in ("auto", "claude"):
        cl_root = home / ".claude/projects"
        if cl_root.is_dir():
            candidates.extend(("claude", p) for p in cl_root.rglob("*.jsonl"))

    if session_id:
        matched = []
        for plat, p in candidates:
            if plat == "antigravity":
                if p.parents[2].name == session_id:
                    matched.append((plat, p))
            elif session_id in p.stem or (plat == "codex" and _codex_session_meta_id(p) == session_id):
                matched.append((plat, p))
        candidates = matched
        if not candidates:
            sys.exit(f"未找到指定会话日志：session_id={session_id}")

    if not candidates:
        sys.exit("未找到可用的本地会话日志。")
    plat, chosen = max(candidates, key=lambda item: item[1].stat().st_mtime)
    return chosen, plat


def _clean_agy_user_text(raw):
    req_m = AGY_REQUEST_RE.search(raw)
    text = req_m.group(1) if req_m else raw
    return AGY_NOISE_RE.sub("", text).strip()


def _format_tool_call(name, raw_args):
    summary = _summarize_tool_args(raw_args)
    return f"`{name}`: {summary}" if summary else f"`{name}`"


def _parse_agy_record(rec, turns, timestamps):
    dt = _parse_iso_to_utc8(rec.get("created_at") or rec.get("timestamp"))
    if dt:
        timestamps.append(dt)
    kind = rec.get("type")
    if kind == "USER_INPUT":
        text = _clean_agy_user_text(_extract_text_parts(rec.get("content", "")))
        if text:
            turns.append({"role": "user", "text": text, "tools": [], "ts": dt})
    elif kind == "PLANNER_RESPONSE":
        text = _extract_text_parts(rec.get("content", "")).strip()
        tools = [
            _format_tool_call(tc["name"], tc.get("args"))
            for tc in rec.get("tool_calls") or []
            if isinstance(tc, dict) and tc.get("name")
        ]
        if text or tools:
            turns.append({"role": "assistant", "text": text, "tools": tools, "ts": dt})


def _parse_codex_record(rec, turns, timestamps, detected_sid, cwd):
    dt = _parse_iso_to_utc8(rec.get("timestamp"))
    if dt:
        timestamps.append(dt)
    kind = rec.get("type")
    pl = rec.get("payload") or {}
    if kind == "session_meta":
        detected_sid = detected_sid or pl.get("session_id") or pl.get("id") or ""
        cwd = cwd or pl.get("cwd") or ""
        meta_dt = _parse_iso_to_utc8(pl.get("timestamp"))
        if meta_dt:
            timestamps.append(meta_dt)
    elif kind == "response_item":
        ptype = pl.get("type")
        if ptype == "message" and pl.get("role") in ("user", "assistant"):
            role = pl["role"]
            text = _extract_text_parts(pl.get("content"))
            text = CODEX_INJECT_RE.sub("", text).strip() if role == "user" else text.strip()
            if text:
                turns.append({"role": role, "text": text, "tools": [], "ts": dt})
        elif ptype in ("function_call", "custom_tool_call") and pl.get("name"):
            raw_args = pl.get("arguments") if ptype == "function_call" else pl.get("input")
            tool_line = _format_tool_call(pl["name"], raw_args)
            if turns and turns[-1]["role"] == "assistant" and not turns[-1]["text"]:
                turns[-1]["tools"].append(tool_line)
            else:
                turns.append({"role": "assistant", "text": "", "tools": [tool_line], "ts": dt})
    return detected_sid, cwd


def _parse_claude_record(rec, turns, timestamps, detected_sid, cwd):
    dt = _parse_iso_to_utc8(rec.get("timestamp"))
    if dt:
        timestamps.append(dt)
    detected_sid = detected_sid or rec.get("sessionId") or ""
    cwd = cwd or rec.get("cwd") or ""
    kind = rec.get("type")
    if kind in ("user", "assistant"):
        content = (rec.get("message") or {}).get("content")
        text = _extract_text_parts(content).strip()
        tools = (
            [
                _format_tool_call(b["name"], b.get("input"))
                for b in content
                if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name")
            ]
            if isinstance(content, list)
            else []
        )
        if text or tools:
            turns.append({"role": kind, "text": text, "tools": tools, "ts": dt})
    return detected_sid, cwd


def parse_transcript(path, platform, session_id_override=None):
    """Parse Antigravity, Codex, or Claude JSONL logs into a normalized session summary."""
    turns = []
    timestamps = []
    cwd = ""
    detected_sid = ""
    if platform == "antigravity" and path.parent.name == "logs" and path.parents[1].name == ".system_generated":
        detected_sid = path.parents[2].name

    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        sys.exit(f"读取会话日志失败 {path}: {exc}")

    for line in lines:
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(rec, dict):
            continue
        if platform == "antigravity":
            _parse_agy_record(rec, turns, timestamps)
        elif platform == "codex":
            detected_sid, cwd = _parse_codex_record(rec, turns, timestamps, detected_sid, cwd)
        elif platform == "claude":
            detected_sid, cwd = _parse_claude_record(rec, turns, timestamps, detected_sid, cwd)

    fallback_dt = datetime.fromtimestamp(path.stat().st_mtime, tz=TZ_UTC8)
    started_dt = min(timestamps) if timestamps else fallback_dt
    ended_dt = max(timestamps) if timestamps else fallback_dt
    sid = session_id_override or detected_sid or path.stem
    safe_sid = re.sub(r'[\\/:*?"<>|\s]+', "_", sid).strip("._") or path.stem
    return {
        "session_id": safe_sid,
        "platform": platform,
        "cwd": cwd,
        "started_at": started_dt,
        "ended_at": ended_dt,
        "turns": turns,
    }


def render_session_markdown(session, project=None):
    """Redact credentials and render deterministic Markdown with YAML frontmatter."""
    proj = (project or (Path(session["cwd"]).name if session["cwd"] else "") or "unknown").replace("\n", " ")
    host = (py_platform.node().split(".")[0] or "unknown").replace("\n", " ")
    started_iso = session["started_at"].isoformat(timespec="seconds")
    ended_iso = session["ended_at"].isoformat(timespec="seconds")
    date_str = session["started_at"].strftime("%Y-%m-%d")

    body_lines = [f"# Session {session['session_id']}", ""]
    user_turns = 0
    for turn in session["turns"]:
        ts_suffix = f" ({turn['ts'].strftime('%H:%M:%S')})" if turn["ts"] else ""
        if turn["role"] == "user":
            user_turns += 1
            body_lines.append(f"## User{ts_suffix}")
        else:
            body_lines.append(f"## Assistant{ts_suffix}")
        if turn["text"]:
            body_lines.append("")
            body_lines.append(redact_secrets(turn["text"]))
        if turn["tools"]:
            body_lines.append("")
            for tool in turn["tools"]:
                body_lines.append(f"- {redact_secrets(tool)}")
        body_lines.append("")

    body = "\n".join(body_lines).rstrip() + "\n"
    sha256_12 = hashlib.sha256(body.encode("utf-8")).hexdigest()[:12]
    meta = {
        "session_id": session["session_id"],
        "platform": session["platform"],
        "project": proj,
        "host": host,
        "started_at": started_iso,
        "ended_at": ended_iso,
        "user_turns": user_turns,
        "sha256_12": sha256_12,
    }
    frontmatter = "\n".join(["---", *(f"{k}: {v}" for k, v in meta.items()), "---", ""])
    filename = f"{date_str}__{session['platform']}__{session['session_id']}.md"
    meta["filename"] = filename
    return filename, frontmatter + body, meta


def _render_session_local(transcript=None, session_id=None, platform="auto", project=None, output=None):
    path, plat = locate_transcript(transcript_path=transcript, session_id=session_id, platform=platform)
    session = parse_transcript(path, plat, session_id_override=session_id)
    filename, content, meta = render_session_markdown(session, project=project)
    if output is not None:
        out_path = Path(output)
        atomic_write_text(out_path, content)
        meta["output"] = str(out_path)
    return filename, content, meta


def _print_archive_dry_run(meta):
    loc = f" -> {meta['output']}" if "output" in meta else ""
    print(
        f"dry-run: {meta['filename']}{loc} "
        f"(platform={meta['platform']}, turns={meta['user_turns']}, sha256_12={meta['sha256_12']})"
    )


class Mirror:
    def __init__(self, config, root=None):
        self.config = config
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
            entry["cached_modified"] = entry.get("modified", "")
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

    def _refresh_tokens(self, tokens):
        """Refresh local Markdown cache and manifest for indexed docx tokens without walking the Wiki tree."""
        docx_tokens = list(dict.fromkeys(tokens))
        if not docx_tokens:
            return
        nodes = self.manifest["nodes"]
        if not all(t in nodes and nodes[t].get("type") == "docx" for t in docx_tokens):
            self.pull(only=docx_tokens, summary=True)
            return
        entries = {k: dict(v) for k, v in nodes.items()}
        times = modified_times(
            self.cli,
            [{"node_token": t, "obj_token": entries[t]["obj"], "obj_type": "docx"} for t in docx_tokens],
        )
        for t in docx_tokens:
            obj = entries[t]["obj"]
            entries[t]["modified"] = times.get(obj, entries[t].get("modified", ""))
        fetched = self._fetch_bodies(entries, docx_tokens)
        saved = self._commit(entries, fetched=fetched, touched_tokens=docx_tokens)
        if saved is None:
            return
        report, removed_paths = saved
        print(f"更新 {len(report)} 页，移除 {len(removed_paths)} 页；副本：{self.root / 'docs'}")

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
        matches = find(self.manifest["nodes"], _doc_query(page))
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
        _refresh=True,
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

        payload_blocks = _parse_xml_blocks(raw_xml)
        payload_body = [b for b in payload_blocks if b.tag != "title"]
        full_blocks_after = payload_body if replace_all else blocks[:idx] + payload_body + blocks[end:]
        lint_warnings = lint_xml_payload(raw_xml, page_path=entry["path"], full_blocks_after=full_blocks_after)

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
        for item in lint_warnings:
            print(f"[lint-warn] {item}")
        if _refresh:
            self._refresh_tokens([token])

    def dump_section(self, page, out_file, heading=None, dump_all=False, keep_ids=False):
        """Export draft-ready multi-line rich DocxXML for a section (or full doc) to a local file."""
        if not dump_all and not heading:
            sys.exit("dump-section 需要 heading 或 dump_all=True。")
        _, entry = self._resolve_single_page(page)
        doc = self.cli("docs", "+fetch", "--doc", entry["obj"], "--detail", "full")["document"]
        rev = doc["revision_id"]
        root_children = list(ET.fromstring(f"<root>{doc['content']}</root>"))
        blocks = root_children[1:]

        if dump_all:
            target_blocks = root_children
        else:
            idx = next(
                (i for i, b in enumerate(blocks) if HEADING.match(b.tag) and heading in "".join(b.itertext())),
                None,
            )
            if idx is None:
                sys.exit(f"未找到目标标题：{heading}")
            end = find_section_end(blocks, idx, int(HEADING.match(blocks[idx].tag)[1]))
            target_blocks = blocks[idx:end]

        protected = find_protected_resources(target_blocks)
        xml_text = format_draft_xml(target_blocks, keep_ids=keep_ids) + "\n"
        atomic_write_text(Path(out_file), xml_text)
        prot_note = f", 受保护资源={len(protected)}" if protected else ""
        print(
            f"已导出：{entry['path']} -> {out_file} "
            f"(rev={rev}, blocks={len(target_blocks)}, lines={xml_text.count(chr(10))}{prot_note})"
        )

    def upsert_table_row(self, page, key, cells, heading=None, expected_rev=None, force_latest=False, _refresh=True):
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
        lint_warnings = lint_xml_payload(table_xml, page_path=entry["path"])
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
        for item in lint_warnings:
            print(f"[lint-warn] {item}")
        if _refresh:
            self._refresh_tokens([token])

    def raw(self, raw_args, out_path=None, cwd=None, no_user=False):
        """Execute a lark-cli command and optionally write full output atomically without shell redirection."""
        args = list(raw_args)
        if args and args[0] == "--":
            args = args[1:]
        if not args:
            sys.exit("raw 需要至少一个 lark-cli 子命令参数。")
        cli = self.cli if isinstance(self.cli, Cli) else Cli(self.config["profile"])
        cmd = ["lark-cli", "--profile", cli.profile, *args]
        has_as = any(a == "--as" or a.startswith("--as=") for a in args)
        if (
            not no_user
            and not has_as
            and args[0] not in ("auth", "config", "version", "help")
            and not args[0].startswith("-")
        ):
            cmd.extend(["--as", "user"])
        proc, data = cli._run(cmd, cwd=cwd)
        payload = proc.stdout if proc.stdout else proc.stderr
        if out_path is not None:
            atomic_write_text(Path(out_path), payload)
        is_err = proc.returncode != 0 or (data is not None and data.get("ok") is False)
        if is_err:
            msg = (
                _cli_error_message(data)
                if data is not None
                else (proc.stderr.strip() or proc.stdout.strip() or f"exit {proc.returncode}")
            )
            sys.exit(f"lark-cli {' '.join(args[:2])}: {msg[:200]}")
        if out_path is not None:
            parts = [f"{len(payload.encode('utf-8'))}B"]
            if data is not None:
                if "ok" in data:
                    parts.append(f"ok={'true' if data.get('ok') else 'false'}")
                inner = data.get("data") if isinstance(data.get("data"), dict) else data
                doc_obj = inner.get("document")
                rev = doc_obj.get("revision_id") if isinstance(doc_obj, dict) else inner.get("revision_id")
                if rev is not None:
                    parts.append(f"rev={rev}")
            print(f"saved {out_path} ({', '.join(parts)})")
        elif proc.stdout:
            print(proc.stdout.rstrip())

    def batch(self, spec_file):
        """Execute multiple write, pull, lint, and raw operations from a JSON spec with deduplicated cache refresh."""
        spec = json.loads(Path(spec_file).read_text(encoding="utf-8"))
        ops = spec.get("ops") if isinstance(spec, dict) else spec
        if not isinstance(ops, list):
            sys.exit("batch spec 必须是 JSON 数组或包含 ops 数组的对象。")
        dirty_tokens = []

        def flush_dirty():
            if dirty_tokens:
                self._refresh_tokens(list(dirty_tokens))
                dirty_tokens.clear()

        def require_keys(idx, op, item, *keys):
            missing = [k for k in keys if item.get(k) is None or (isinstance(item.get(k), str) and not item[k].strip())]
            if missing:
                sys.exit(f"batch 第 {idx + 1} 项 {op} 缺少必填字段：{', '.join(missing)}")

        def resolve_write_target(item):
            token, _ = self._resolve_single_page(item["doc"])
            expected_rev = item.get("revision_id")
            force_latest = bool(item.get("force_latest", False)) or (expected_rev is None and token in dirty_tokens)
            return token, expected_rev, force_latest

        for idx, item in enumerate(ops):
            if not isinstance(item, dict) or "op" not in item:
                sys.exit(f"batch 第 {idx + 1} 项缺少 op 字段。")
            op = str(item["op"]).replace("_", "-")
            if op == "write-section":
                require_keys(idx, op, item, "doc", "xml_file")
                replace_all = bool(item.get("all", False))
                heading = item.get("heading")
                if not replace_all and not heading:
                    sys.exit(f"batch 第 {idx + 1} 项 write-section 需要 heading 或 all=true。")
                token, expected_rev, force_latest = resolve_write_target(item)
                self.write_section(
                    item["doc"],
                    item["xml_file"],
                    heading=heading,
                    replace_all=replace_all,
                    allow_resource_drop=bool(item.get("allow_resource_drop", False)),
                    expected_rev=expected_rev,
                    force_latest=force_latest,
                    _refresh=False,
                )
                if token not in dirty_tokens:
                    dirty_tokens.append(token)
            elif op == "dump-section":
                require_keys(idx, op, item, "doc", "out")
                dump_all = bool(item.get("all", False))
                heading = item.get("heading")
                if not dump_all and not heading:
                    sys.exit(f"batch 第 {idx + 1} 项 dump-section 需要 heading 或 all=true。")
                self.dump_section(
                    item["doc"],
                    item["out"],
                    heading=heading,
                    dump_all=dump_all,
                    keep_ids=bool(item.get("keep_ids", False)),
                )
            elif op == "upsert-table-row":
                require_keys(idx, op, item, "doc", "key")
                cells = item.get("cells")
                if not isinstance(cells, list) or not cells:
                    sys.exit(f"batch 第 {idx + 1} 项 upsert-table-row 的 cells 必须是非空数组。")
                token, expected_rev, force_latest = resolve_write_target(item)
                self.upsert_table_row(
                    item["doc"],
                    item["key"],
                    cells,
                    heading=item.get("heading"),
                    expected_rev=expected_rev,
                    force_latest=force_latest,
                    _refresh=False,
                )
                if token not in dirty_tokens:
                    dirty_tokens.append(token)
            elif op == "pull":
                only = [_doc_query(d) for d in (item.get("docs") or ())]
                scopes = item.get("scopes") or ()
                self.pull(
                    only=only,
                    scopes=scopes,
                    diff_lines=item.get("diff_lines", 40),
                    summary=item.get("summary", True),
                )
                if not only and not scopes:
                    dirty_tokens.clear()
            elif op == "raw":
                raw_args = item.get("args")
                if not isinstance(raw_args, list) or not raw_args:
                    sys.exit(f"batch 第 {idx + 1} 项 raw 的 args 必须是非空数组。")
                self.raw(
                    raw_args,
                    out_path=item.get("out"),
                    cwd=item.get("cwd"),
                    no_user=bool(item.get("no_user", False)),
                )
            elif op == "lint":
                if item.get("xml_files") is not None:
                    xml_files = item.get("xml_files")
                    if not isinstance(xml_files, list) or not xml_files:
                        sys.exit(f"batch 第 {idx + 1} 项 lint 的 xml_files 必须是非空数组。")
                    doc_hint = item.get("doc") or ""
                    if doc_hint:
                        matches = find(self.manifest["nodes"], _doc_query(doc_hint))
                        if len(matches) == 1:
                            doc_hint = matches[0][1]["path"]
                    lint_xml_files(xml_files, page_hint=doc_hint, strict=bool(item.get("strict", False)))
                else:
                    flush_dirty()
                    self.lint(
                        only=[_doc_query(d) for d in (item.get("docs") or ())],
                        scopes=item.get("scopes") or (),
                        include_archive=bool(item.get("include_archive", False)),
                        strict=bool(item.get("strict", False)),
                    )
            else:
                sys.exit(f"不支持的 batch op：{item['op']}")
        flush_dirty()
        print(f"batch complete: {len(ops)} ops")

    def lint(self, only=(), scopes=(), include_archive=False, strict=False):
        entries = self.manifest["nodes"]
        docs_dir = self.root / "docs"
        if only:
            wanted = {t for s in only for t, _ in find(entries, s)}
            if not wanted:
                sys.exit(f"未找到页面：{', '.join(only)}")
            targets = [entries[t] for t in wanted if entries[t].get("type") == "docx"]
        elif scopes:
            targets = [
                e
                for e in entries.values()
                if e.get("type") == "docx"
                and matches_scope(e["path"], scopes)
                and (include_archive or not any(marker in e["path"] for marker in ARCHIVE_DIR_MARKERS))
            ]
            if not targets:
                sys.exit(f"未匹配范围：{', '.join(scopes)}")
        else:
            targets = [
                e
                for e in entries.values()
                if e.get("type") == "docx"
                and (include_archive or not any(marker in e["path"] for marker in ARCHIVE_DIR_MARKERS))
            ]

        targets = sorted(
            (e for e in targets if (docs_dir / e["path"]).is_file()),
            key=lambda e: e["path"],
        )
        all_hard = []
        all_soft = []
        bad_pages = 0
        for entry in targets:
            text = (docs_dir / entry["path"]).read_text(encoding="utf-8")
            page_hard, page_soft = find_markdown_lint_issues(text, page_path=entry["path"])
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

    def _ensure_sessions_folder(self, create=True):
        cfg = json.loads(CONFIG.read_text(encoding="utf-8")) if CONFIG.exists() else dict(self.config)
        folder_token = (cfg.get("sessions") or {}).get("folder_token")
        if folder_token:
            return folder_token
        root_list = self.cli("drive", "files", "list", "--params", json.dumps({"page_size": 100}))
        match = next(
            (
                f
                for f in root_list.get("files") or []
                if f.get("name") == "Agent Sessions" and f.get("type") == "folder"
            ),
            None,
        )
        if match:
            folder_token = match["token"]
        elif create:
            created = self.cli("drive", "+create-folder", "--name", "Agent Sessions")
            folder_token = created.get("token") or created["folder_token"]
        else:
            return None
        cfg["sessions"] = {"folder_token": folder_token}
        self.config["sessions"] = {"folder_token": folder_token}
        atomic_write_text(CONFIG, json.dumps(cfg, ensure_ascii=False, indent=2) + "\n")
        return folder_token

    def _list_folder_files(self, folder_token):
        files = []
        page_token = None
        while True:
            params = {"folder_token": folder_token, "page_size": 200}
            if page_token:
                params["page_token"] = page_token
            data = self.cli("drive", "files", "list", "--params", json.dumps(params))
            files.extend(data.get("files") or [])
            page_token = data.get("next_page_token")
            if not data.get("has_more") or not page_token:
                return files

    def archive_session(
        self,
        transcript=None,
        session_id=None,
        platform="auto",
        project=None,
        dry_run=False,
        output=None,
    ):
        filename, content, meta = _render_session_local(
            transcript=transcript, session_id=session_id, platform=platform, project=project, output=output
        )
        if dry_run:
            _print_archive_dry_run(meta)
            return meta

        folder_token = self._ensure_sessions_folder(create=True)
        existing = next(
            (
                f
                for f in self._list_folder_files(folder_token)
                if (f.get("name") or "").endswith(f"__{meta['session_id']}.md")
            ),
            None,
        )
        with tempfile.TemporaryDirectory(prefix="feishu-sess-") as td:
            tmp_file = Path(td) / filename
            tmp_file.write_text(content, encoding="utf-8")
            target_args = ("--file-token", existing["token"]) if existing else ("--folder-token", folder_token)
            res = self.cli("drive", "+upload", "--file", str(tmp_file), *target_args, "--name", filename)
            mode = "覆盖上传" if existing else "新建上传"
        print(f"会话归档{mode}完成：{filename} (turns={meta['user_turns']}, sha256_12={meta['sha256_12']})")
        return {**meta, "upload": res}

    def list_sessions(self, since=None, until=None, as_json=False):
        for flag, val in (("--since", since), ("--until", until)):
            if val:
                try:
                    datetime.strptime(val, "%Y-%m-%d")
                except ValueError:
                    sys.exit(f"{flag} 日期格式无效（需 YYYY-MM-DD）：{val}")

        folder_token = self._ensure_sessions_folder(create=False)
        files = self._list_folder_files(folder_token) if folder_token else []
        items = []
        for f in files:
            name = f.get("name") or ""
            m = SESSION_FILE_RE.match(name)
            if not m:
                continue
            date_str, plat, sid = m.groups()
            if since and date_str < since:
                continue
            if until and date_str > until:
                continue
            items.append(
                {
                    "date": date_str,
                    "platform": plat,
                    "session_id": sid,
                    "file_token": f["token"],
                    "name": name,
                }
            )
        items.sort(key=lambda item: (item["date"], item["name"]))
        if as_json:
            print(json.dumps(items, ensure_ascii=False, indent=2))
        elif not items:
            print("no archived sessions")
        else:
            for item in items:
                print(f"{item['date']}\t{item['platform']}\t{item['session_id']}\t{item['file_token']}\t{item['name']}")
        return items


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


def _doc_query(raw):
    return urlparse(raw).path.rstrip("/").split("/")[-1] if "://" in raw else raw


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

    ds = sub.add_parser("dump-section", help="Export draft-ready multi-line rich DocxXML for a section (or full doc).")
    ds.add_argument("--doc", required=True, help="Target page (token, URL, path or title).")
    ds_group = ds.add_mutually_exclusive_group(required=True)
    ds_group.add_argument("--heading", help="Target heading text to dump.")
    ds_group.add_argument("--all", action="store_true", help="Dump entire document.")
    ds.add_argument("--out", required=True, type=Path, help="Output file path (e.g. /tmp/sec.xml).")
    ds.add_argument("--keep-ids", action="store_true", help="Keep block id and whiteboard token attributes.")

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

    lint_p = sub.add_parser("lint", help="Lint local cached Markdown pages or draft DocxXML files.")
    lint_scope = lint_p.add_mutually_exclusive_group()
    lint_scope.add_argument(
        "--doc", action="append", default=[], help="Lint specific pages (or provide page-path context for --xml-file)."
    )
    lint_scope.add_argument(
        "--scope", action="append", default=[], help="Lint pages matching this directory or path prefix."
    )
    lint_scope.add_argument("--all", action="store_true", help="Lint all cached non-archive docx pages (default).")
    lint_p.add_argument(
        "--xml-file",
        action="append",
        default=[],
        type=Path,
        help="Lint local draft DocxXML file(s) offline before writing (no network call).",
    )
    lint_p.add_argument(
        "--include-archive", action="store_true", help="Include 历史归档/ and 论文/每日导读/2026-11/ cold archives."
    )
    lint_p.add_argument("--strict", action="store_true", help="Treat L1 soft warnings as errors and exit with code 1.")

    arch_p = sub.add_parser("archive-session", help="Sanitize and upload an agent session transcript to Drive.")
    arch_p.add_argument("--transcript", type=Path, help="Explicit path to transcript .jsonl file.")
    arch_p.add_argument("--session-id", help="Session ID to locate across local transcript directories.")
    arch_p.add_argument(
        "--platform",
        choices=("auto", "antigravity", "codex", "claude"),
        default="auto",
        help="Transcript platform (default auto).",
    )
    arch_p.add_argument("--project", help="Override project name in frontmatter.")
    arch_p.add_argument("--dry-run", action="store_true", help="Render locally without calling lark-cli.")
    arch_p.add_argument("--output", type=Path, help="Write rendered Markdown to this path.")

    ls_p = sub.add_parser("list-sessions", help="List archived session files in Drive Agent Sessions folder.")
    ls_p.add_argument("--since", help="Filter sessions on or after YYYY-MM-DD.")
    ls_p.add_argument("--until", help="Filter sessions on or before YYYY-MM-DD.")
    ls_p.add_argument("--json", action="store_true", help="Output JSON array.")

    raw_p = sub.add_parser("raw", help="Run a lark-cli command and optionally write output to a file.")
    raw_p.add_argument("--out", type=Path, help="Write full output atomically to this path instead of stdout.")
    raw_p.add_argument("--cwd", type=Path, help="Working directory for lark-cli.")
    raw_p.add_argument("--no-user", action="store_true", help="Do not append --as user automatically.")
    raw_p.add_argument("raw_args", nargs=argparse.REMAINDER, help="Arguments passed through to lark-cli.")

    batch_p = sub.add_parser("batch", help="Execute multiple write, pull, lint, and raw ops from a JSON spec.")
    batch_p.add_argument("--spec-file", required=True, type=Path, help="Path to JSON batch specification.")

    args = parser.parse_args()
    if args.command == "archive-session" and args.dry_run:
        _, _, meta = _render_session_local(
            transcript=args.transcript,
            session_id=args.session_id,
            platform=args.platform,
            project=args.project,
            output=args.output,
        )
        _print_archive_dry_run(meta)
        return
    if args.command == "lint" and args.xml_file:
        lint_xml_files(
            args.xml_file,
            page_hint=args.doc[0] if args.doc else "",
            strict=args.strict,
        )
        return

    mirror = Mirror(json.loads(CONFIG.read_text(encoding="utf-8")), args.mirror)
    if args.command == "sync":
        mirror.sync(check_update=args.check_update)
    elif args.command == "status":
        mirror.status()
    elif args.command == "pull":
        mirror.pull([_doc_query(d) for d in args.doc], args.scope, args.diff_lines, args.summary)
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
    elif args.command == "dump-section":
        mirror.dump_section(
            args.doc,
            args.out,
            heading=args.heading,
            dump_all=args.all,
            keep_ids=args.keep_ids,
        )
    elif args.command == "upsert-table-row":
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
    elif args.command == "lint":
        mirror.lint(
            only=[_doc_query(d) for d in args.doc],
            scopes=args.scope,
            include_archive=args.include_archive,
            strict=args.strict,
        )
    elif args.command == "archive-session":
        mirror.archive_session(
            transcript=args.transcript,
            session_id=args.session_id,
            platform=args.platform,
            project=args.project,
            dry_run=args.dry_run,
            output=args.output,
        )
    elif args.command == "list-sessions":
        mirror.list_sessions(since=args.since, until=args.until, as_json=args.json)
    elif args.command == "raw":
        mirror.raw(args.raw_args, out_path=args.out, cwd=args.cwd, no_user=args.no_user)
    elif args.command == "batch":
        mirror.batch(args.spec_file)


if __name__ == "__main__":
    main()
