#!/usr/bin/env python3
"""Install feishu-memory via symlinks (or copies) and register fail-open compaction hooks."""

import argparse
import json
import os
import shutil
from pathlib import Path

HOOK_NAME = "feishu-memory-compact"
HOOK_MARKER = "compact_hook.py"


def atomic_write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.stat().st_size > 0:
        shutil.copy2(path, path.with_suffix(path.suffix + ".bak"))
    tmp = path.parent / f"{path.name}.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def install_skill_dir(source, target, use_copy=False):
    target = target.expanduser()
    if target.exists() and target.resolve() == source.resolve():
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    if not use_copy:
        try:
            if target.is_symlink() or target.is_file():
                target.unlink()
            elif target.is_dir():
                shutil.rmtree(target)
            target.symlink_to(source)
            return target
        except OSError:
            pass
    if target.is_symlink():
        target.unlink()
    target.mkdir(parents=True, exist_ok=True)
    for fname in ("SKILL.md", "README.md"):
        if (source / fname).exists():
            shutil.copy2(source / fname, target / fname)
    for name in ("agents", "scripts", "references", "assets"):
        shutil.copytree(
            source / name,
            target / name,
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.local.json"),
        )
    return target


def load_json_dict(path):
    if not path.exists() or path.stat().st_size == 0:
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def update_agy_hooks(hooks_path, script_path, remove=False):
    if not hooks_path.parent.exists():
        return False
    if remove and not hooks_path.exists():
        return False
    data = load_json_dict(hooks_path)
    if remove:
        if HOOK_NAME not in data:
            return False
        data.pop(HOOK_NAME, None)
    else:
        cmd = f"python3 '{script_path}' --platform agy 2>/dev/null || printf '{{}}'"
        data[HOOK_NAME] = {"PreInvocation": [{"type": "command", "command": cmd, "timeout": 3}]}
    atomic_write_json(hooks_path, data)
    return True


def _strip_hook_groups(groups):
    cleaned = []
    for group in groups:
        handlers = [h for h in group.get("hooks", []) if HOOK_MARKER not in h.get("command", "")]
        if handlers:
            cleaned.append(dict(group, hooks=handlers))
    return cleaned


def update_codex_or_claude_hooks(config_path, script_path, platform, remove=False):
    if not config_path.parent.exists():
        return False
    if remove and not config_path.exists():
        return False
    data = load_json_dict(config_path)
    hooks = data.setdefault("hooks", {})
    for ev in ("PreCompact", "SessionStart"):
        if ev in hooks:
            hooks[ev] = _strip_hook_groups(hooks[ev])
            if not hooks[ev]:
                hooks.pop(ev, None)
    if not remove:
        fallback = "printf '{}'" if platform == "codex" else "true"
        pre_cmd = f"python3 '{script_path}' --platform {platform} --event PreCompact 2>/dev/null || {fallback}"
        post_cmd = f"python3 '{script_path}' --platform {platform} --event SessionStart 2>/dev/null || {fallback}"
        hooks.setdefault("PreCompact", []).append({"hooks": [{"type": "command", "command": pre_cmd, "timeout": 3}]})
        hooks.setdefault("SessionStart", []).append(
            {"matcher": "compact", "hooks": [{"type": "command", "command": post_cmd, "timeout": 3}]}
        )
    if not hooks:
        data.pop("hooks", None)
    atomic_write_json(config_path, data)
    return True


def resolve_agy_skill_target(gemini_config):
    migrated = gemini_config / "plugins/migrated-settings/skills/feishu-memory"
    if migrated.exists() or migrated.is_symlink():
        return migrated
    return gemini_config / "skills/feishu-memory"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex-home", type=Path, help="Codex home directory (default ~/.codex).")
    parser.add_argument("--gemini-config", type=Path, help="Antigravity config root (default ~/.gemini/config).")
    parser.add_argument("--claude-home", type=Path, help="Claude Code home directory (default ~/.claude).")
    parser.add_argument("--copy", action="store_true", help="Copy files instead of symlinking to this repository.")
    parser.add_argument("--no-hooks", action="store_true", help="Skip registering post-compaction hooks.")
    parser.add_argument("--uninstall-hooks", action="store_true", help="Remove feishu-memory post-compaction hooks.")
    args = parser.parse_args()

    source = Path(__file__).resolve().parents[1]
    script_path = source / "scripts/compact_hook.py"

    codex_home = (args.codex_home or Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))).expanduser()
    gemini_config = (args.gemini_config or Path.home() / ".gemini/config").expanduser()
    claude_home = (args.claude_home or Path.home() / ".claude").expanduser()

    if args.codex_home or args.gemini_config or args.claude_home:
        install_codex = args.codex_home is not None
        install_agy = args.gemini_config is not None
        install_claude = args.claude_home is not None
    else:
        install_agy = gemini_config.exists()
        install_claude = claude_home.exists()
        install_codex = codex_home.exists() or (not args.uninstall_hooks and not (install_agy or install_claude))

    if args.uninstall_hooks:
        for enabled, fn, label in (
            (
                install_agy,
                lambda: update_agy_hooks(gemini_config / "hooks.json", script_path, remove=True),
                "Antigravity",
            ),
            (
                install_codex,
                lambda: update_codex_or_claude_hooks(codex_home / "hooks.json", script_path, "codex", remove=True),
                "Codex",
            ),
            (
                install_claude,
                lambda: update_codex_or_claude_hooks(claude_home / "settings.json", script_path, "claude", remove=True),
                "Claude",
            ),
        ):
            if enabled and fn():
                print(f"Removed hook: {label}")
        return

    installed = []
    if install_codex:
        installed.append(install_skill_dir(source, codex_home / "skills/feishu-memory", use_copy=args.copy))
    if install_agy:
        installed.append(install_skill_dir(source, resolve_agy_skill_target(gemini_config), use_copy=args.copy))
    if install_claude:
        installed.append(install_skill_dir(source, claude_home / "skills/feishu-memory", use_copy=args.copy))

    for p in installed:
        mode = "symlink" if p.is_symlink() else "copy"
        print(f"Installed ({mode}): {p}")

    if not args.no_hooks:
        if install_codex:
            update_codex_or_claude_hooks(codex_home / "hooks.json", script_path, "codex")
        if install_agy:
            update_agy_hooks(gemini_config / "hooks.json", script_path)
        if install_claude:
            update_codex_or_claude_hooks(claude_home / "settings.json", script_path, "claude")


if __name__ == "__main__":
    main()
