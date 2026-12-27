"""Cross-platform agent session transcript parsing, redaction, and Drive archiving (independent of WikiCache)."""

import hashlib
import json
import platform as py_platform
import re
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from feishu_memory.storage import atomic_write_text, get_config_path

TZ_UTC8 = timezone(timedelta(hours=8))
SECRET_PATTERNS = (
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"), "[REDACTED]"),
    (
        re.compile(
            r'(?i)("(?:app[_-]?secret|api[_-]?key|access[_-]?token|refresh[_-]?token|'
            r"tenant[_-]?access[_-]?token|user[_-]?access[_-]?token|client[_-]?secret|"
            r'password|authorization|token|secret)"\s*:\s*")((?:\\.|[^"\\\r\n])+)(")'
        ),
        r"\1[REDACTED]\3",
    ),
    (re.compile(r"sk-[A-Za-z0-9_-]{16,}"), "[REDACTED]"),
    (re.compile(r"cli_[a-z0-9]{12,}"), "[REDACTED]"),
    (re.compile(r"ghp_[A-Za-z0-9]{20,}"), "[REDACTED]"),
    (re.compile(r"github_pat_[A-Za-z0-9_]{20,}"), "[REDACTED]"),
    (re.compile(r"AKIA[0-9A-Z]{16}"), "[REDACTED]"),
    (re.compile(r"(?<![A-Za-z0-9_-])(?:u|t)-(?=[A-Za-z0-9_]*\d)[A-Za-z0-9_]{16,}(?![A-Za-z0-9_-])"), "[REDACTED]"),
    (re.compile(r"Bearer\s+[A-Za-z0-9._~+/=-]{12,}"), "[REDACTED]"),
    (
        re.compile(
            r"(?i)(?:app[_-]?secret|api[_-]?key|access[_-]?token|refresh[_-]?token|"
            r"tenant[_-]?access[_-]?token|user[_-]?access[_-]?token|client[_-]?secret|"
            r"secret|token|password|authorization)"
            r"\s*[:=]\s*['\"]?[A-Za-z0-9._~+/=-]{12,}['\"]?"
        ),
        "[REDACTED]",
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


def redact_secrets(text):
    """Deterministically mask API keys, app secrets, bearer tokens, private keys, and auth credentials."""
    for pattern, repl in SECRET_PATTERNS:
        text = pattern.sub(repl, text)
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


def render_session_local(
    transcript=None,
    session_id=None,
    platform="auto",
    project=None,
    output=None,
):
    """Locate, parse, redact, and optionally save a rendered session Markdown file locally."""
    path, plat = locate_transcript(transcript_path=transcript, session_id=session_id, platform=platform)
    session = parse_transcript(path, plat, session_id_override=session_id)
    filename, content, meta = render_session_markdown(session, project=project)
    if output is not None:
        out_path = Path(output)
        atomic_write_text(out_path, content)
        meta["output"] = str(out_path)
    return filename, content, meta


def print_archive_dry_run(meta):
    """Print a compact one-line dry-run summary for archive-session."""
    loc = f" -> {meta['output']}" if "output" in meta else ""
    print(
        f"dry-run: {meta['filename']}{loc} "
        f"(platform={meta['platform']}, turns={meta['user_turns']}, sha256_12={meta['sha256_12']})"
    )


def ensure_sessions_folder(cli, config, config_path=None, create=True):
    """Resolve or create the Drive 'Agent Sessions' folder and persist its token in config."""
    cfg_path = get_config_path(config_path)
    cfg = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.exists() else dict(config)
    folder_token = (cfg.get("sessions") or {}).get("folder_token")
    if folder_token:
        return folder_token
    root_files = list_folder_files(cli, folder_token=None)
    matches = [f for f in root_files if f.get("name") == "Agent Sessions" and f.get("type") == "folder"]
    if len(matches) > 1:
        tokens = ", ".join(str(f.get("token")) for f in matches)
        sys.exit(
            f"中止：云盘根目录存在 {len(matches)} 个同名文件夹「Agent Sessions」（tokens: {tokens}），"
            "请在 config.json 的 sessions.folder_token 中显式指定目标文件夹。"
        )
    if len(matches) == 1:
        folder_token = matches[0]["token"]
    elif create:
        created = cli("drive", "+create-folder", "--name", "Agent Sessions")
        folder_token = created.get("token") or created["folder_token"]
    else:
        return None
    cfg["sessions"] = {"folder_token": folder_token}
    config["sessions"] = {"folder_token": folder_token}
    atomic_write_text(cfg_path, json.dumps(cfg, ensure_ascii=False, indent=2) + "\n")
    return folder_token


def list_folder_files(cli, folder_token=None):
    """List all files inside a Feishu Drive folder (or Drive root when folder_token is None) across pages."""
    files = []
    page_token = None
    while True:
        params = {"page_size": 200}
        if folder_token:
            params["folder_token"] = folder_token
        if page_token:
            params["page_token"] = page_token
        data = cli("drive", "files", "list", "--params", json.dumps(params))
        files.extend(data.get("files") or [])
        page_token = data.get("next_page_token") or data.get("page_token")
        if not data.get("has_more") or not page_token:
            return files


def archive_session(
    cli,
    config,
    config_path=None,
    transcript=None,
    session_id=None,
    platform="auto",
    project=None,
    dry_run=False,
    output=None,
):
    """Sanitize a local transcript and upload or overwrite it in Drive 'Agent Sessions'."""
    filename, content, meta = render_session_local(
        transcript=transcript,
        session_id=session_id,
        platform=platform,
        project=project,
        output=output,
    )
    if dry_run:
        print_archive_dry_run(meta)
        return meta

    folder_token = ensure_sessions_folder(cli, config, config_path=config_path, create=True)
    target_suffix = f"__{meta['platform']}__{meta['session_id']}.md"
    matches = [f for f in list_folder_files(cli, folder_token) if (f.get("name") or "").endswith(target_suffix)]
    if len(matches) > 1:
        detail = "\n".join(f"  - {f.get('name')} [{f.get('token')}]" for f in matches)
        sys.exit(f"中止：云盘 Agent Sessions 存在 {len(matches)} 个匹配 {target_suffix} 的重复归档：\n{detail}")
    existing = matches[0] if matches else None
    with tempfile.TemporaryDirectory(prefix="feishu-sess-") as td:
        tmp_file = Path(td) / filename
        tmp_file.write_text(content, encoding="utf-8")
        target_args = ("--file-token", existing["token"]) if existing else ("--folder-token", folder_token)
        res = cli("drive", "+upload", "--file", str(tmp_file), *target_args, "--name", filename)
        mode = "覆盖上传" if existing else "新建上传"
    print(f"会话归档{mode}完成：{filename} (turns={meta['user_turns']}, sha256_12={meta['sha256_12']})")
    return {**meta, "upload": res}


def list_sessions(cli, config, config_path=None, since=None, until=None, as_json=False):
    """List archived sessions in Drive 'Agent Sessions', optionally filtered by YYYY-MM-DD dates."""
    for flag, val in (("--since", since), ("--until", until)):
        if val:
            try:
                datetime.strptime(val, "%Y-%m-%d")
            except ValueError:
                sys.exit(f"{flag} 日期格式无效（需 YYYY-MM-DD）：{val}")

    folder_token = ensure_sessions_folder(cli, config, config_path=config_path, create=False)
    files = list_folder_files(cli, folder_token) if folder_token else []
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
