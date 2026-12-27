"""Public lark-cli subprocess client with rate-limit backoff, raw pass-through, and update checks."""

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import unquote

from feishu_memory.storage import atomic_write_text

REPO_ROOT = Path(__file__).resolve().parents[1]
VER_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")
MIN_LARK_CLI = (1, 0, 100)
CLI_NOTICE_TTL = 7 * 86400
_RAW_DELETE_SERVICES = frozenset({"drive", "wiki", "docs"})
_RAW_SERVICES = _RAW_DELETE_SERVICES | frozenset({"api"})
_RAW_DELETE_VERBS = frozenset({"delete", "remove", "+delete", "+remove"})
_RAW_PERM_SCOPE_TOKENS = frozenset({"permission", "+permission", "permissions", "share", "+share", "member", "members"})
_RAW_PERM_WRITE_VERBS = frozenset({"create", "add", "update", "patch", "delete", "remove", "transfer"})
_RAW_HTTP_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})
_RAW_API_PERM_PATH_MARKERS = ("/permissions", "/permission", "/members", "/public")
_RAW_API_VALUE_FLAGS = frozenset(
    {
        "--as",
        "--data",
        "-d",
        "--file",
        "--format",
        "--header",
        "-H",
        "--jq",
        "-q",
        "--output",
        "-o",
        "--page-delay",
        "--page-limit",
        "--page-size",
        "--params",
        "--profile",
    }
)


def parse_ver(text):
    """Extract a (major, minor, patch) version tuple from CLI version text."""
    match = VER_RE.search(str(text or ""))
    return tuple(int(x) for x in match.groups()) if match else None


def resolve_lark_cli(executable=None):
    """Resolve the public lark-cli executable via explicit arg, FEISHU_LARK_CLI, or PATH."""
    if executable is not None:
        explicit = str(executable).strip()
        if explicit:
            return explicit
    env_bin = os.environ.get("FEISHU_LARK_CLI", "").strip()
    if env_bin:
        return env_bin
    return shutil.which("lark-cli") or "lark-cli"


def _cli_error_message(data):
    err_obj = data.get("error")
    return str(err_obj.get("message", data) if isinstance(err_obj, dict) else (err_obj or data))


class Cli:
    """Thin wrapper around the public lark-cli command with rate-limit backoff and update notice capture."""

    def __init__(self, profile, executable=None):
        self.profile = profile
        self.executable = resolve_lark_cli(executable)
        self.update_notice = None

    def build_cmd(self, args, no_user=False):
        cmd = [self.executable, "--profile", self.profile, *args]
        has_as = any(a == "--as" or a.startswith("--as=") for a in args)
        if (
            not no_user
            and not has_as
            and args
            and args[0] not in ("auth", "config", "version", "help")
            and not args[0].startswith("-")
        ):
            cmd.extend(["--as", "user"])
        return cmd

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
        cmd = self.build_cmd(list(args), no_user=False)
        proc, data = self._run(cmd, cwd=cwd)
        if data is None:
            sys.exit(f"lark-cli {' '.join(args[:2])}: {proc.stderr.strip() or proc.stdout.strip()}")
        if data.get("ok"):
            return data["data"]
        sys.exit(f"lark-cli {' '.join(args[:2])}: {_cli_error_message(data)}")


def _extract_raw_cmd_tokens(args):
    """Extract leading lark-cli service/subcommand tokens and the index of the service token."""
    tokens = []
    first_idx = None
    i = 0
    while i < len(args):
        tok = args[i]
        if tok.startswith("-"):
            if (
                not tokens
                and "=" not in tok
                and i + 1 < len(args)
                and not args[i + 1].startswith("-")
                and args[i + 1].lower() not in _RAW_SERVICES
            ):
                i += 2
                continue
            if not tokens:
                i += 1
                continue
            break
        if first_idx is None:
            first_idx = i
        tokens.append(tok.lower())
        i += 1
    return tokens, first_idx


def _parse_raw_api_call(api_args):
    """Parse HTTP method and path arguments from `lark-cli api ...` arguments."""
    method = None
    paths = []
    i = 0
    while i < len(api_args):
        tok = api_args[i]
        if tok in ("-X", "--method"):
            if i + 1 < len(api_args):
                method = api_args[i + 1].upper()
                i += 2
                continue
            i += 1
            continue
        if tok.startswith(("--method=", "-X=")):
            method = tok.split("=", 1)[1].upper()
            i += 1
            continue
        if tok.startswith("-X") and len(tok) > 2:
            method = tok[2:].upper()
            i += 1
            continue
        if tok.startswith("-"):
            if "=" not in tok and tok in _RAW_API_VALUE_FLAGS and i + 1 < len(api_args):
                i += 2
                continue
            i += 1
            continue
        upper = tok.upper()
        if method is None and upper in _RAW_HTTP_METHODS:
            method = upper
        else:
            paths.append(tok)
        i += 1
    return method, paths


def check_raw_command(raw_args):
    """Block physical doc/node/file deletion and permission/share/member write ops in raw pass-through."""
    args = list(raw_args)
    if args and args[0] == "--":
        args = args[1:]
    if not args:
        sys.exit("raw 需要至少一个 lark-cli 子命令参数。")
    if any(tok.lower() == "--delete-remote" or tok.lower().startswith("--delete-remote=") for tok in args):
        sys.exit(
            "中止：lark_mem.py raw 拒绝执行携带 --delete-remote 的高危远程删除操作。"
            "请先取得用户明确确认后，直接调用 lark-cli 执行。"
        )
    cmd_tokens, first_idx = _extract_raw_cmd_tokens(args)
    if not cmd_tokens:
        return args

    if cmd_tokens[0] == "api":
        method, paths = _parse_raw_api_call(args[first_idx + 1 :])
        if method == "DELETE":
            sys.exit(
                f"中止：lark_mem.py raw 拒绝执行高危 API DELETE 操作（{' '.join(args[first_idx : first_idx + 3])}）。"
                "请先取得用户明确确认后，直接调用 lark-cli 执行。"
            )
        if method and method != "GET":
            for raw_path in paths:
                norm_path = unquote(raw_path).split("?", 1)[0].lower()
                if any(marker in norm_path for marker in _RAW_API_PERM_PATH_MARKERS):
                    sys.exit(
                        f"中止：lark_mem.py raw 拒绝执行高危权限/成员 API 写操作（api {method} {raw_path}）。"
                        "请先取得用户明确确认后，直接调用 lark-cli 执行。"
                    )
        return args

    has_perm_scope = False
    has_perm_write = False
    for tok in cmd_tokens:
        clean = tok.lstrip("+")
        parts = [p for p in re.split(r"[-_]", clean) if p]
        if tok in _RAW_PERM_SCOPE_TOKENS or any(p in _RAW_PERM_SCOPE_TOKENS for p in parts):
            has_perm_scope = True
        if clean in _RAW_PERM_WRITE_VERBS or any(p in _RAW_PERM_WRITE_VERBS for p in parts):
            has_perm_write = True
    if has_perm_scope and has_perm_write:
        sys.exit(
            f"中止：lark_mem.py raw 拒绝执行高危权限/成员/分享写操作（{' '.join(cmd_tokens)}）。"
            "请先取得用户明确确认后，直接调用 lark-cli 执行。"
        )

    if cmd_tokens[0] in _RAW_DELETE_SERVICES:
        sub = cmd_tokens[1:]
        is_delete = any(
            tok in _RAW_DELETE_VERBS or (tok.startswith("+") and tok.endswith(("-delete", "-remove"))) for tok in sub
        )
        if is_delete:
            sys.exit(
                f"中止：lark_mem.py raw 拒绝执行高危物理删除操作（{' '.join(cmd_tokens)}）。"
                "请先取得用户明确确认后，直接调用 lark-cli 执行。"
            )
    return args


def run_raw(cli, raw_args, out_path=None, cwd=None, no_user=False):
    """Execute a lark-cli command and optionally write full output atomically without shell redirection."""
    args = check_raw_command(raw_args)
    cmd = cli.build_cmd(args, no_user=no_user)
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


def self_update(repo_root=REPO_ROOT):
    """Explicitly fast-forward the feishu-memory git repository via git pull --ff-only."""
    root = Path(repo_root)
    if not (root / ".git").exists():
        sys.exit(f"当前目录不是 Git 仓库，无法执行 self-update：{root}")
    status = subprocess.run(
        ["git", "-C", str(root), "status", "--porcelain"],
        capture_output=True,
        text=True,
        timeout=5,
    )
    if status.returncode != 0:
        sys.exit(f"self-update 检查仓库状态失败：{status.stderr.strip() or status.stdout.strip()}")
    if status.stdout.strip():
        sys.exit(f"中止：仓库存在未提交改动，拒绝执行 self-update（{root}）。")
    old_head = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
        capture_output=True,
        text=True,
        timeout=5,
    ).stdout.strip()
    pull = subprocess.run(
        ["git", "-C", str(root), "pull", "--ff-only", "--quiet"],
        capture_output=True,
        text=True,
        timeout=15,
    )
    if pull.returncode != 0:
        sys.exit(f"self-update 失败：{pull.stderr.strip() or pull.stdout.strip()}")
    new_head = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
        capture_output=True,
        text=True,
        timeout=5,
    ).stdout.strip()
    if old_head and new_head and old_head != new_head:
        print(f"[版本同步] feishu-memory 已更新 ({old_head} -> {new_head})；若 SKILL.md 变更请重读。")
        return {"updated": True, "old_head": old_head, "new_head": new_head}
    print(f"feishu-memory 已是最新 ({new_head or old_head})")
    return {"updated": False, "old_head": old_head, "new_head": new_head}


def check_updates_fail_open(cache_root, cli_notice, force=False):
    """Check passive lark-cli version notices without executing repository git pull."""
    messages = []
    try:
        state_file = Path(cache_root).parent / "update_state.json"
        state = json.loads(state_file.read_text(encoding="utf-8")) if state_file.exists() else {}
        now = time.time()
        dirty_state = False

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
    except (OSError, json.JSONDecodeError, ValueError):
        pass
    return messages
