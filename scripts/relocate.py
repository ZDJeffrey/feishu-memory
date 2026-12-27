#!/usr/bin/env python3
"""Move this feishu-memory checkout and retarget its existing skill links and hooks."""

from __future__ import annotations

import argparse
import ctypes
import fcntl
import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from install import ALLOWED_SCRIPTS, HOOK_NAME, RULES_FILENAME, render_codex_rules

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

SKILL = "skills/feishu-memory"
HOOK = "scripts/compact_hook.py"
_LEGACY_RULES_MARKER = "mirror.py"
_MANAGED_RULES_HEADER = "# Managed by feishu-memory/scripts/install.py"


@dataclass
class _Edit:
    path: Path
    original: str | bytes
    replacement: str | bytes

    def stage(self, directory: Path) -> None:
        self.verify()
        backup = directory / "original"
        replacement = directory / "replacement"
        if isinstance(self.original, str):
            backup.symlink_to(self.original)
            replacement.symlink_to(self.replacement)
            return
        os.link(self.path, backup, follow_symlinks=False)
        # Create the replacement with the existing mode without changing either file's permissions.
        mask = os.umask(0)
        try:
            fd = os.open(replacement, os.O_WRONLY | os.O_CREAT | os.O_EXCL, stat.S_IMODE(backup.stat().st_mode))
        finally:
            os.umask(mask)
        with os.fdopen(fd, "wb") as stream:
            stream.write(self.replacement)

    def verify(self) -> None:
        if isinstance(self.original, str):
            unchanged = self.path.is_symlink() and os.readlink(self.path) == self.original
        else:
            unchanged = stat.S_ISREG(self.path.lstat().st_mode) and self.path.read_bytes() == self.original
        if not unchanged:
            raise RuntimeError(f"Changed during preflight: {self.path}")


def _present(path: Path) -> bool:
    return path.exists() or path.is_symlink()


@contextmanager
def _lock_checkout(source: Path) -> Iterator[None]:
    git_dir = source / ".git"
    if git_dir.is_symlink() or not git_dir.is_dir():
        raise RuntimeError(f"Expected a standalone Git checkout: {source}")
    fd = os.open(git_dir, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def _git(source: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "--no-optional-locks", "-C", str(source), *args], capture_output=True, text=True, check=False
    )
    if result.returncode:
        raise RuntimeError(f"Git {' '.join(args)} failed in {source}: {result.stderr.strip()}")
    return result.stdout


def _check_checkout(source: Path) -> None:
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE"):
        if name in os.environ:
            raise RuntimeError(f"Unset {name} before moving the checkout")
    if Path(_git(source, "rev-parse", "--show-toplevel").rstrip("\n")).resolve() != source:
        raise RuntimeError(f"Expected the repository's Git root: {source}")
    if Path(_git(source, "rev-parse", "--absolute-git-dir").rstrip("\n")).resolve() != source / ".git":
        raise RuntimeError(f"Git directory is outside the checkout: {source}")
    worktrees = _git(source, "worktree", "list", "--porcelain", "-z").split("\0")
    if [entry for entry in worktrees if entry.startswith("worktree ")] != [f"worktree {source}"]:
        raise RuntimeError(f"Expected a single worktree at {source}")
    if _git(source, "status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none"):
        raise RuntimeError(f"Commit or stash changes before moving the dirty checkout: {source}")


def _handlers(data: dict, platform: str) -> Iterator[dict]:
    if platform == "agy":
        hook = data.get(HOOK_NAME)
        if isinstance(hook, dict) and isinstance(hook.get("PreInvocation"), list):
            yield from (handler for handler in hook["PreInvocation"] if isinstance(handler, dict))
        return
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        return
    for event in ("PreCompact", "SessionStart"):
        groups = hooks.get(event)
        if isinstance(groups, list):
            for group in groups:
                if isinstance(group, dict) and isinstance(group.get("hooks"), list):
                    yield from (handler for handler in group["hooks"] if isinstance(handler, dict))


def _hook_edit(path: Path, platform: str, source: Path, target: Path) -> _Edit | None:
    if not path.is_file():
        return None
    original = path.read_bytes()
    if not original.strip():
        return None
    try:
        data = json.loads(original)
    except ValueError as error:
        raise RuntimeError(f"Invalid hook JSON in {path}: {error}") from error
    if not isinstance(data, dict):
        raise RuntimeError(f"Expected a JSON object in {path}")
    old = str(source / HOOK)
    prefixes = (f"python3 {shlex.quote(old)}", f"python3 '{old}'", f'python3 "{old}"')
    replacement = f"python3 {shlex.quote(str(target / HOOK))}"
    changed = False
    for handler in _handlers(data, platform):
        command = handler.get("command")
        if handler.get("type") != "command" or not isinstance(command, str):
            continue
        for prefix in prefixes:
            if command.startswith(prefix) and (len(command) == len(prefix) or command[len(prefix)].isspace()):
                handler["command"] = replacement + command[len(prefix) :]
                changed = True
                break
    if not changed:
        return None
    if path.is_symlink():
        raise RuntimeError(f"Will not replace a symlinked hook config: {path}")
    updated = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    return _Edit(path, original, updated)


def _rules_edit(path: Path, source: Path, target: Path, codex_home: Path) -> _Edit | None:
    if path.is_symlink():
        raise RuntimeError(f"Will not replace a symlinked rules file: {path}")
    if not path.is_file():
        return None
    original = path.read_bytes()
    text = original.decode("utf-8")
    if _MANAGED_RULES_HEADER in text and _LEGACY_RULES_MARKER in text:
        text = render_codex_rules(target, codex_home)
    else:
        for name in ALLOWED_SCRIPTS:
            old_script = str(source / "scripts" / name)
            new_script = str(target / "scripts" / name)
            text = text.replace(json.dumps(old_script), json.dumps(new_script)).replace(old_script, new_script)
        legacy_old = str(source / "scripts" / _LEGACY_RULES_MARKER)
        legacy_new = str(target / "scripts/lark_mem.py")
        text = text.replace(json.dumps(legacy_old), json.dumps(legacy_new)).replace(legacy_old, legacy_new)
    updated = text.encode("utf-8")
    if updated == original:
        return None
    return _Edit(path, original, updated)


def _plan_edits(source: Path, target: Path) -> list[_Edit]:
    home = Path.home()
    codex = Path(os.environ.get("CODEX_HOME", home / ".codex")).expanduser()
    gemini = home / ".gemini/config"
    claude = home / ".claude"
    links = (codex / SKILL, gemini / SKILL, gemini / "plugins/migrated-settings" / SKILL, claude / SKILL)
    edits = {}
    for link in links:
        if link.is_symlink() and link.resolve() == source:
            link = link.parent.resolve() / link.name
            edits[link] = _Edit(link, os.readlink(link), str(target))
    config_candidates: list[tuple[Path, Callable[..., _Edit | None]]] = [
        (codex / "hooks.json", partial(_hook_edit, platform="codex")),
        (gemini / "hooks.json", partial(_hook_edit, platform="agy")),
        (claude / "settings.json", partial(_hook_edit, platform="claude")),
        (codex / "rules" / RULES_FILENAME, partial(_rules_edit, codex_home=codex)),
    ]
    for path, make_edit in config_candidates:
        resolved = path.parent.resolve() / path.name
        edit = make_edit(resolved, source=source, target=target)
        if edit is not None:
            if resolved in edits:
                raise RuntimeError(f"Multiple platform configs resolve to {resolved}")
            edits[resolved] = edit
    for path in edits:
        if source in path.parents:
            raise RuntimeError(f"Platform entry is inside the checkout: {path}")
    return list(edits.values())


def _move_checkout(source: Path, target: Path) -> None:
    # Use the native no-replace rename to close the race with a newly created destination.
    libc = ctypes.CDLL(None, use_errno=True)
    old, new = os.fsencode(source), os.fsencode(target)
    if sys.platform == "darwin" and hasattr(libc, "renamex_np"):
        result = libc.renamex_np(old, new, 4)  # RENAME_EXCL
    elif sys.platform == "linux" and hasattr(libc, "renameat2"):
        result = libc.renameat2(-100, old, -100, new, 1)  # AT_FDCWD, RENAME_NOREPLACE
    else:
        raise RuntimeError("This system does not supply an atomic no-replace rename")
    if result:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), f"{source} -> {target}")


def _apply(source: Path, target: Path, edits: list[_Edit]) -> None:
    staged: list[Path] = []
    undo: list[Callable[[], None]] = []
    rollback_errors: list[str] = []
    try:
        for edit in edits:
            directory = Path(tempfile.mkdtemp(prefix=".feishu-memory-relocate-", dir=edit.path.parent))
            staged.append(directory)
            edit.stage(directory)
        _move_checkout(source, target)
        undo.append(partial(_move_checkout, target, source))
        source.symlink_to(target, target_is_directory=True)
        undo.append(source.unlink)
        for edit, directory in zip(edits, staged):
            edit.verify()
            os.replace(directory / "replacement", edit.path)
            undo.append(partial(os.replace, directory / "original", edit.path))
    except (OSError, RuntimeError, KeyboardInterrupt) as error:
        for restore in reversed(undo):
            try:
                restore()
            except (OSError, RuntimeError) as rollback_error:
                rollback_errors.append(str(rollback_error))
        if rollback_errors:
            backups = ", ".join(str(directory) for directory in staged)
            raise RuntimeError(f"{error}. Rollback incomplete: {rollback_errors}. Backups: {backups}") from error
        raise
    finally:
        if not rollback_errors:
            for directory in staged:
                try:
                    shutil.rmtree(directory)
                except OSError as cleanup_error:
                    print(f"Could not remove staging directory {directory}: {cleanup_error}", file=sys.stderr)


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="relocate.py",
        description="原子迁移当前 feishu-memory Git 源目录，并同步重指各宿主技能软链接、Hook 与 Codex 放行规则。",
        epilog="""\
副作用边界与前置条件：
  - 默认为只读预检（打印拟变更清单，不改任何文件或目录）；仅传 --apply 时执行原子迁移。
  - 要求单工作树、Git 工作区干净、源与目标位于同一文件系统、目标父目录存在且目标路径未被占用。
  - 迁移成功后在原路径保留指向新位置的软链接，并将旧版 feishu-memory.rules 平滑升级为 lark_mem.py + html5_check.py + wb_check.py。
  - 任一替换阶段失败自动回滚仓库目录与所有已修改配置文件。
退出码：0 成功或已在目标路径 | 1 前置检查或迁移失败 | 2 参数错误
示例：
  python3 -B scripts/relocate.py "$HOME/Documents/feishu-memory"
  python3 -B scripts/relocate.py "$HOME/Documents/feishu-memory" --apply""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("target", type=Path, help="迁移目标目录路径（其父目录必须已存在且目标未占用）。")
    parser.add_argument("--apply", action="store_true", help="真正执行迁移；未传时仅运行只读预检。")
    args = parser.parse_args()
    source = Path(__file__).resolve().parents[1]
    requested = args.target.expanduser()
    try:
        target = requested.parent.resolve(strict=True) / requested.name
        with _lock_checkout(source):
            if source == target:
                print(f"Checkout already at {target}")
                return
            if _present(target):
                raise RuntimeError(f"Destination already exists: {target}")
            if source in target.parents:
                raise RuntimeError(f"Destination is inside the source checkout: {target}")
            if source.stat().st_dev != target.parent.stat().st_dev:
                raise RuntimeError(f"Source and destination must be on the same filesystem: {source} -> {target}")
            _check_checkout(source)
            edits = _plan_edits(source, target)
            print(f"Move checkout: {source} -> {target}")
            print(f"Keep alias: {source} -> {target}")
            for edit in edits:
                print(f"Update: {edit.path}")
            if not args.apply:
                print("Preflight complete. Re-run with --apply to relocate.")
                return
            _apply(source, target, edits)
            print(f"Relocated checkout to {target}")
    except (OSError, RuntimeError, ValueError, KeyboardInterrupt) as error:
        parser.exit(1, f"Relocation failed: {error or 'interrupted'}\n")


if __name__ == "__main__":
    main()
