#!/usr/bin/env python3
"""Fail-open post-compaction wakeup hook for feishu-memory across Antigravity, Codex, and Claude Code."""

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from urllib.parse import unquote

CONFIG = Path(os.environ.get("FEISHU_MEMORY_CONFIG", Path.home() / ".config/feishu-memory/config.json"))
STATE_DIR = Path(os.environ.get("FEISHU_MEMORY_STATE_DIR", Path(tempfile.gettempdir()) / "feishu-memory-sessions"))
MAX_SCAN_BYTES = 2 * 1024 * 1024
ACTIVATION_RE = re.compile(
    r"(?:\$|/)feishu-memory\b|skills/feishu-memory/SKILL\.md|feishu-memory/scripts/mirror\.py|\"name\"\s*:\s*\"feishu-memory\""
)
CACHE_DOC_RE = re.compile(r"\.cache/feishu-memory/([A-Za-z0-9_-]+)/docs/((?:\\u[0-9a-fA-F]{4}|[^\"'\\\r\n])+?\.md)")
UNICODE_ESC_RE = re.compile(r"\\u([0-9a-fA-F]{4})")
CORE_REL = "知识与协作入口/核心协作准则 · 摘要.md"


def state_path(session_id):
    safe = hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:24]
    return STATE_DIR / f"{safe}.json"


def load_state(session_id):
    path = state_path(session_id)
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"active": False, "offset": 0, "step": 0, "active_step": -1, "docs": {}, "space": "", "last_cp": ""}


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


def scan_transcript(transcript_path, state):
    if not transcript_path:
        return None
    path = Path(transcript_path).expanduser()
    if not path.is_file():
        return None
    was_active = state["active"]
    size = path.stat().st_size
    offset = 0 if size < state["offset"] else state["offset"]
    start = max(offset, size - MAX_SCAN_BYTES)
    with path.open("rb") as fh:
        fh.seek(start)
        if start > offset:
            fh.readline()
        raw_chunk = fh.read()
        new_offset = fh.tell()

    latest_cp = None
    latest_cp_step = -1
    for raw_line in raw_chunk.splitlines():
        state["step"] += 1
        text = raw_line.decode("utf-8", errors="ignore")
        if not state["active"] and ACTIVATION_RE.search(text):
            state["active"] = True
            state["active_step"] = state["step"]
        for space, doc_rel in CACHE_DOC_RE.findall(text):
            if not state["space"] or (Path.home() / ".cache/feishu-memory" / space).is_dir():
                state["space"] = space
            clean_rel = unquote(UNICODE_ESC_RE.sub(lambda m: chr(int(m.group(1), 16)), doc_rel))
            state["docs"][clean_rel] = state["step"]
        if '"CHECKPOINT"' in text:
            try:
                record = json.loads(text)
            except json.JSONDecodeError:
                continue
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
    space = resolve_space(state)
    docs_root = Path.home() / ".cache/feishu-memory" / space / "docs"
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
        "请结合压缩摘要中的当前任务（Next Steps），按需重新读取《核心协作准则 · 摘要.md》及当前阶段仍需遵循的 1–3 篇飞书文档（已结束阶段的旧规范无需重读）；若用户在长会话期间更新过飞书内容，可先运行 mirror.py sync。"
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
            sys.stdout.write(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": msg}}]}, ensure_ascii=False) + "\n")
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
