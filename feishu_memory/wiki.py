"""Pure Feishu Wiki node tree traversal, deterministic path layout, diffing, and matching."""

import json
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

CORE_PREFIXES = ("知识与协作入口.md", "知识与协作入口/核心协作准则", "知识与协作入口/Agent 记忆/")


def walk(cli, space):
    """Breadth-first walk of all nodes in a Feishu Wiki space."""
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
    """Assign deterministic relative Markdown paths for Wiki nodes."""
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
    """Batch-query latest_modify_time for Wiki documents in chunks of 100."""
    times = {}
    for i in range(0, len(nodes), 100):
        docs = [{"doc_token": n["obj_token"], "doc_type": n["obj_type"]} for n in nodes[i : i + 100]]
        data = cli("drive", "metas", "batch_query", "--data", json.dumps({"request_docs": docs}))
        for meta in data.get("metas", []):
            times[meta["doc_token"]] = meta["latest_modify_time"]
    return times


def plan(old, nodes, paths, times):
    """Diff scanned remote Wiki nodes against the previous manifest."""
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
    """Return True if a relative Wiki path belongs to the always-synced core guidance set."""
    return any(path == p or path.startswith(p) for p in CORE_PREFIXES)


def matches_scope(path, scopes):
    """Return True if a relative Wiki path matches any requested directory or prefix scope."""
    for raw in scopes:
        s = raw.strip("/")
        if s and (path == s or path == f"{s}.md" or path.startswith(f"{s}/") or s in path):
            return True
    return False


def render_tree(entries, docs_dir):
    """Render TREE.md summarizing cache status for all Wiki entries."""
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


def find(entries, query):
    """Find manifest entries matching exact token/obj/path/title first, falling back to substring."""
    exact = [
        (t, e)
        for t, e in entries.items()
        if query in (t, e["obj"], e["path"], e["title"]) or e["path"].endswith("/" + query)
    ]
    return exact or [(t, e) for t, e in entries.items() if query in e["title"] or query in e["path"]]


def doc_query(raw):
    """Extract the trailing token from a Feishu URL, or return the raw page query string."""
    return urlparse(raw).path.rstrip("/").split("/")[-1] if "://" in raw else raw


def format_candidates(matches, limit=10):
    """Format up to `limit` ambiguous page matches for diagnostics."""
    lines = [f"  - {e['path']} [{t}]" for t, e in matches[:limit]]
    if len(matches) > limit:
        lines.append(f"  … 共 {len(matches)} 个候选")
    return "\n".join(lines)


def header(entry, token, base):
    """Format YAML frontmatter for a cached Markdown page."""
    return (
        "---\n"
        f"title: {entry['title']}\n"
        f"url: {base}/wiki/{token}\n"
        f"obj: {entry['obj']}\n"
        f"type: {entry['type']}\n"
        f"revision: {entry.get('revision')}\n"
        "---\n\n"
    )
