"""Public lark-cli subprocess client with rate-limit backoff, raw pass-through, and update checks."""

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from feishu_memory.storage import atomic_write_text

REPO_ROOT = Path(__file__).resolve().parents[1]
VER_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")
MIN_LARK_CLI = (1, 0, 100)
CLI_NOTICE_TTL = 7 * 86400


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


def run_raw(cli, raw_args, out_path=None, cwd=None, no_user=False):
    """Execute a lark-cli command and optionally write full output atomically without shell redirection."""
    args = list(raw_args)
    if args and args[0] == "--":
        args = args[1:]
    if not args:
        sys.exit("raw 需要至少一个 lark-cli 子命令参数。")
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


def check_updates_fail_open(cache_root, cli_notice, force=False, repo_root=REPO_ROOT):
    """Check passive lark-cli notices by default, and run git fast-forward only when force=True."""
    messages = []
    try:
        state_file = Path(cache_root).parent / "update_state.json"
        state = json.loads(state_file.read_text(encoding="utf-8")) if state_file.exists() else {}
        now = time.time()
        dirty_state = False

        if force and (repo_root / ".git").exists():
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
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError, ValueError):
        pass
    return messages
