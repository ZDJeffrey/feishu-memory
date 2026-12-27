#!/usr/bin/env python3
"""Fail-open post-compaction wakeup hook for feishu-memory across Antigravity, Codex, and Claude Code."""

import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import unquote


def default_state_dir(env=None):
    source = os.environ if env is None else env
    if source.get("FEISHU_MEMORY_STATE_DIR"):
        return Path(source["FEISHU_MEMORY_STATE_DIR"]).expanduser()
    if source.get("XDG_STATE_HOME"):
        return Path(source["XDG_STATE_HOME"]).expanduser() / "feishu-memory/sessions"
    return Path.home() / ".local/state/feishu-memory/sessions"


CONFIG = Path(os.environ.get("FEISHU_MEMORY_CONFIG", Path.home() / ".config/feishu-memory/config.json"))
STATE_DIR = default_state_dir()
HOST_INJECT_RE = re.compile(r"<(environment_context|INSTRUCTIONS)>[\s\S]*?</\1>", re.IGNORECASE)
ACTIVATION_RE = re.compile(
    r"(?P<disable>(?:停用|关闭|禁用|退出|不再使用|disable|deactivate|stop\s+using)\s*(?:\$|/|@)?feishu-memory(?![A-Za-z0-9_/-]))"
    r"|(?<![A-Za-z0-9_./~-])(?:\$|/|@)feishu-memory(?![A-Za-z0-9_/-])|<SKILL>[^<]*feishu-memory/SKILL\.md"
    r"|(?:启用|开启|使用|调用|加载|enable|use|activate)\s*(?:\$|/|@)?feishu-memory(?![A-Za-z0-9_/-])",
    re.IGNORECASE,
)
CACHE_DOC_RE = re.compile(r"\.cache/feishu-memory/([A-Za-z0-9_-]+)/docs/([^\"'`\\\r\n]+?\.md)")
CORE_REL = "知识与协作入口/核心协作准则 · 摘要.md"


def state_path(session_id):
    safe = hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:24]
    return STATE_DIR / f"{safe}.json"


def load_state(session_id):
    path = state_path(session_id)
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("v") == 2:
            return data
    return {"v": 2, "active": False, "offset": 0, "step": 0, "active_step": -1, "docs": {}, "space": "", "last_cp": ""}


def save_state(session_id, state):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    path = state_path(session_id)
    tmp = STATE_DIR / f"{path.stem}.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def resolve_space(state):
    sp = state.get("space", "")
    if sp and (Path.home() / ".cache/feishu-memory" / sp).is_dir():
        return sp
    if CONFIG.exists():
        cfg_sp = json.loads(CONFIG.read_text(encoding="utf-8")).get("wiki", {}).get("space_id", "")
        if cfg_sp:
            return cfg_sp
    return sp or "<space_id>"


def resolve_cache_root(state, env=None):
    source = os.environ if env is None else env
    mirror = (source.get("FEISHU_MEMORY_MIRROR") or "").strip()
    if mirror:
        return Path(mirror).expanduser()
    return Path.home() / ".cache/feishu-memory" / resolve_space(state)


def _is_skill_call(block):
    return (
        isinstance(block, dict)
        and block.get("type") == "tool_use"
        and block.get("name") == "Skill"
        and isinstance(block.get("input"), dict)
        and block["input"].get("skill") == "feishu-memory"
    )


def _activation_changes(record):
    kind = record.get("type")
    user = True
    if kind == "USER_INPUT":
        content = record.get("content", "")
    elif kind == "event_msg":
        payload = record.get("payload") or {}
        if payload.get("type") != "user_message":
            return
        content = payload.get("message", "")
    elif kind == "response_item":
        payload = record.get("payload") or {}
        if payload.get("type") != "message" or payload.get("role") != "user":
            return
        content = payload.get("content", [])
    elif kind == "tool_use":
        if _is_skill_call(record):
            yield True
        return
    else:
        role = record.get("role")
        user = kind == "user" or role == "user"
        if not user and kind != "assistant" and role != "assistant":
            return
        msg = record.get("message")
        content = (msg if isinstance(msg, dict) else record).get("content", [])

    if isinstance(content, list):
        if any(_is_skill_call(b) for b in content):
            yield True
        content = "\n".join(
            b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") in ("text", "input_text")
        )
    if user and isinstance(content, str):
        cleaned = HOST_INJECT_RE.sub(" ", content)
        for match in ACTIVATION_RE.finditer(cleaned):
            yield match.lastgroup != "disable"


def _text_values(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _text_values(item)
    elif isinstance(value, list):
        for item in value:
            yield from _text_values(item)


def scan_transcript(transcript_path, state):
    """Stream complete JSONL lines from the saved byte offset without truncating multi-MiB logs."""
    if not transcript_path:
        return None
    path = Path(transcript_path).expanduser()
    if not path.is_file():
        return None
    was_active = state["active"]
    size = path.stat().st_size
    offset = 0 if size < state["offset"] else state["offset"]
    new_offset = offset

    latest_cp = None
    latest_cp_step = -1
    mirror_env = os.environ.get("FEISHU_MEMORY_MIRROR", "").strip()
    mirror_markers = []
    mirror_doc_res = []
    if mirror_env:
        for raw_prefix in dict.fromkeys((mirror_env.rstrip("/"), str(Path(mirror_env).expanduser()).rstrip("/"))):
            if raw_prefix:
                mirror_markers.append(raw_prefix.lower().encode("utf-8"))
                mirror_doc_res.append(re.compile(re.escape(raw_prefix) + r"/docs/([^\"'`\\\r\n]+?\.md)"))

    with path.open("rb") as fh:
        fh.seek(offset)
        while True:
            raw_line = fh.readline()
            if not raw_line or not raw_line.endswith(b"\n"):
                break
            new_offset += len(raw_line)
            state["step"] += 1
            lower = raw_line.lower()
            if (
                b"feishu-memory" not in lower
                and b"checkpoint" not in lower
                and not any(m in lower for m in mirror_markers)
            ):
                continue
            try:
                record = json.loads(raw_line)
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue
            if not isinstance(record, dict):
                continue

            for active in _activation_changes(record):
                if active:
                    if not state["active"]:
                        state["active"] = True
                        state["active_step"] = state["step"]
                else:
                    state["active"] = False
                    state["precompact_ready"] = False
                    state["docs"] = {}
                    was_active = False
            if state["active"]:
                for text in _text_values(record):
                    for space, doc_rel in CACHE_DOC_RE.findall(text):
                        if not state["space"] or (Path.home() / ".cache/feishu-memory" / space).is_dir():
                            state["space"] = space
                        state["docs"][unquote(doc_rel)] = state["step"]
                    for mirror_re in mirror_doc_res:
                        for doc_rel in mirror_re.findall(text):
                            state["docs"][unquote(doc_rel)] = state["step"]
            if record.get("type") == "CHECKPOINT":
                latest_cp = str(record.get("step_index") or state["step"])
                latest_cp_step = state["step"]

    state["offset"] = new_offset
    if not state["active"] or not latest_cp:
        return None
    if latest_cp_step <= state["active_step"]:
        return None
    if not was_active and (state["step"] - latest_cp_step) > 3:
        state["last_cp"] = latest_cp
        return None
    return latest_cp


def build_prompt(state):
    docs_root = resolve_cache_root(state) / "docs"
    core_path = docs_root / CORE_REL
    cur_step = state["step"]
    recent = sorted(
        ((rel, step) for rel, step in state["docs"].items() if rel != CORE_REL),
        key=lambda kv: kv[1],
        reverse=True,
    )[:5]
    lines = [
        "[feishu-memory 压缩恢复] 上下文刚完成压缩，此前读入的飞书规范与项目文档原文已被摘要化。",
        f"1. 路由总入口：{core_path}",
    ]
    if recent:
        lines.append("2. 压缩前本会话最近读取的飞书文档：")
        for rel, step in recent:
            dist = max(1, cur_step - step)
            lines.append(f"   - [约 {dist} 步前] {docs_root / rel}")
    lines.append(
        "请结合压缩摘要中的当前任务（Next Steps），按需重新读取《核心协作准则 · 摘要.md》"
        "及当前阶段仍需遵循的 1–3 篇飞书文档（已结束阶段的旧规范无需重读）；"
        "若用户在长会话期间更新过飞书内容，可先运行 lark_mem.py sync。"
    )
    return "\n".join(lines)


def run():
    parser = argparse.ArgumentParser()
    parser.add_argument("--platform", choices=("agy", "codex", "claude"), required=True)
    parser.add_argument("--event", default="")
    args = parser.parse_args()

    raw_in = sys.stdin.read().strip()
    payload = json.loads(raw_in) if raw_in else {}
    session_id = (
        payload.get("conversationId")
        or payload.get("session_id")
        or payload.get("conversation_id")
        or payload.get("transcriptPath")
        or payload.get("transcript_path")
        or ""
    )
    transcript = payload.get("transcriptPath") or payload.get("transcript_path") or ""
    event = args.event or payload.get("hookEventName") or payload.get("hook_event_name") or ""

    if not session_id:
        if args.platform != "claude":
            sys.stdout.write("{}\n")
        return

    state = load_state(session_id)
    cp = scan_transcript(transcript, state)

    if args.platform == "agy":
        if state["active"] and cp and cp != state.get("last_cp"):
            state["last_cp"] = cp
            save_state(session_id, state)
            msg = build_prompt(state)
            sys.stdout.write(
                json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": msg}}]}, ensure_ascii=False) + "\n"
            )
            return
        save_state(session_id, state)
        sys.stdout.write("{}\n")
        return

    # Codex & Claude Code: PreCompact snapshots footprint; SessionStart(source=compact) injects once
    if event == "PreCompact":
        if state["active"]:
            state["precompact_ready"] = True
        save_state(session_id, state)
        if args.platform == "codex":
            sys.stdout.write("{}\n")
        return

    source = payload.get("source", "")
    should_inject = state["active"] and (source == "compact" or state.get("precompact_ready"))
    if should_inject:
        cp_key = f"compact-{state['step']}-{payload.get('turn_id', '')}"
        if cp_key != state.get("last_cp"):
            state["last_cp"] = cp_key
            state["precompact_ready"] = False
            save_state(session_id, state)
            msg = build_prompt(state)
            if args.platform == "codex":
                out = {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": msg}}
                sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
            else:
                sys.stdout.write(msg + "\n")
            return

    state["precompact_ready"] = False
    save_state(session_id, state)
    if args.platform == "codex":
        sys.stdout.write("{}\n")


if __name__ == "__main__":
    try:
        run()
    except BaseException:
        if "--platform" in sys.argv and "claude" not in sys.argv:
            sys.stdout.write("{}\n")
        sys.exit(0)
