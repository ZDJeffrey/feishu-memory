#!/usr/bin/env python3
"""Install feishu-memory via symlinks (or copies) and register fail-open compaction hooks."""

import argparse
import json
import os
import shutil
import sys
from pathlib import Path

HOOK_NAME = "feishu-memory-compact"
HOOK_MARKER = "compact_hook.py"
RULES_FILENAME = "feishu-memory.rules"
MANAGED_MARKER = ".feishu-memory-managed"
ALLOWED_SCRIPTS = ("lark_mem.py", "html5_check.py", "wb_check.py")
INSTALL_DIRS = ("agents", "feishu_memory", "scripts", "references", "assets")


def atomic_write_text(path, content, backup=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    if backup and path.exists() and path.stat().st_size > 0:
        shutil.copy2(path, path.with_suffix(path.suffix + ".bak"))
    tmp = path.parent / f"{path.name}.{os.getpid()}.tmp"
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, path)


def atomic_write_json(path, data):
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n", backup=True)


def install_skill_dir(source, target, use_copy=False, force=False):
    target = target.expanduser()
    if target.exists() and target.resolve() == source.resolve():
        return target
    if not target.is_symlink() and target.is_dir():
        if not (target / MANAGED_MARKER).is_file() and not force:
            sys.exit(
                f"中止：目标路径 {target} 是已存在的非受管目录（缺少 {MANAGED_MARKER}），"
                "拒绝覆盖或删除；如确认替换请显式传 --force。"
            )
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
    for name in INSTALL_DIRS:
        shutil.copytree(
            source / name,
            target / name,
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.local.json"),
        )
    atomic_write_text(target / MANAGED_MARKER, "managed by feishu-memory/scripts/install.py\n")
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


def render_codex_rules(source, codex_home):
    """Render Codex execpolicy allowlist rules for lark-cli, lark_mem.py, html5_check.py, and wb_check.py."""
    lark_bins = ["lark-cli"]
    which_lark = shutil.which("lark-cli")
    if which_lark:
        lark_bins.append(which_lark)
    for candidate in sorted(Path.home().glob(".nvm/versions/node/*/bin/lark-cli"), reverse=True):
        if candidate.exists():
            lark_bins.append(str(candidate))
    lark_bins = list(dict.fromkeys(lark_bins))
    lark_pat = json.dumps(lark_bins[0] if len(lark_bins) == 1 else lark_bins)

    py_bins = ["python3", "python", "/usr/bin/python3"]
    if sys.executable:
        py_bins.append(sys.executable)
    py_bins = list(dict.fromkeys(py_bins))

    lark_mem_src = str(source / "scripts/lark_mem.py")
    lark_mem_paths = list(
        dict.fromkeys(
            [
                lark_mem_src,
                str(codex_home / "skills/feishu-memory/scripts/lark_mem.py"),
                "scripts/lark_mem.py",
                "./scripts/lark_mem.py",
            ]
        )
    )
    script_paths = []
    for name in ALLOWED_SCRIPTS:
        script_paths.extend(
            [
                str(source / "scripts" / name),
                str(codex_home / "skills/feishu-memory/scripts" / name),
                f"scripts/{name}",
                f"./scripts/{name}",
            ]
        )
    script_paths = list(dict.fromkeys(script_paths))

    return "\n".join(
        [
            "# Managed by feishu-memory/scripts/install.py",
            "prefix_rule(",
            f"    pattern=[{lark_pat}],",
            '    decision="allow",',
            '    justification="Allow lark-cli Feishu operations using local keychain auth",',
            "    match=[",
            '        "lark-cli auth status",',
            '        "lark-cli --profile agent-memory wiki +node-list",',
            "    ],",
            ")",
            "prefix_rule(",
            f"    pattern=[{json.dumps(py_bins)}, {json.dumps(script_paths)}],",
            '    decision="allow",',
            '    justification="Allow feishu-memory CLI, HTML5, and whiteboard check scripts",',
            "    match=[",
            '        "python3 scripts/lark_mem.py sync",',
            '        "python3 scripts/html5_check.py /tmp/block.html",',
            '        "python3 scripts/wb_check.py --raw-file /tmp/wb_raw.json",',
            f"        {json.dumps(['python3', lark_mem_src, 'lint', '--all'])},",
            "    ],",
            ")",
            "prefix_rule(",
            f'    pattern=[{json.dumps(py_bins)}, {json.dumps(lark_mem_paths)}, "self-update"],',
            '    decision="prompt",',
            '    justification="Require confirmation before git self-update of feishu-memory repo",',
            "    match=[",
            '        "python3 scripts/lark_mem.py self-update",',
            "    ],",
            ")",
            "",
        ]
    )


def update_codex_rules(rules_path, source, codex_home, remove=False):
    if remove:
        if not rules_path.exists() and not rules_path.is_symlink():
            return False
        rules_path.unlink()
        return True
    atomic_write_text(rules_path, render_codex_rules(source, codex_home))
    return True


def resolve_agy_skill_target(gemini_config):
    migrated = gemini_config / "plugins/migrated-settings/skills/feishu-memory"
    if migrated.exists() or migrated.is_symlink():
        return migrated
    return gemini_config / "skills/feishu-memory"


def main():
    parser = argparse.ArgumentParser(
        prog="install.py",
        description=(
            "安装 feishu-memory 技能目录（默认软链，可选 --copy 独立复制）、注册压缩恢复 Hook 与 Codex 免审规则。"
        ),
        epilog="""\
副作用边界：
  - 仅操作已检测到或显式指定的宿主目录（Codex / Antigravity / Claude Code），不修改 AGENTS.md/CLAUDE.md/codex.md。
  - --copy 模式完整复制 agents/、feishu_memory/、scripts/、references/、assets/ 并跳过 __pycache__ 与 *.pyc。
  - 默认写入 ~/.codex/rules/feishu-memory.rules 放行 lark-cli、lark_mem.py、html5_check.py 与 wb_check.py（--no-rules 跳过）。
  - --uninstall-hooks 仅卸载受管 Hook 与 feishu-memory.rules，保留其他用户自定义 Hook。
退出码：0 成功 | 1 文件或权限错误 | 2 参数错误
示例：
  python3 scripts/install.py
  python3 scripts/install.py --copy --codex-home ~/.codex
  python3 scripts/install.py --uninstall-hooks""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--codex-home", type=Path, help="Codex 配置目录（默认 ~/.codex）。")
    parser.add_argument("--gemini-config", type=Path, help="Antigravity 配置根目录（默认 ~/.gemini/config）。")
    parser.add_argument("--claude-home", type=Path, help="Claude Code 配置目录（默认 ~/.claude）。")
    parser.add_argument("--copy", action="store_true", help="复制独立技能副本而非创建软链接。")
    parser.add_argument("--force", action="store_true", help="强制覆盖缺少受管标记的已存在目标目录。")
    parser.add_argument("--no-hooks", action="store_true", help="跳过注册上下文压缩恢复 Hook。")
    parser.add_argument("--no-rules", action="store_true", help="跳过生成 Codex execpolicy 放行规则。")
    parser.add_argument("--uninstall-hooks", action="store_true", help="卸载受管压缩恢复 Hook 与 Codex 规则。")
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
                install_codex,
                lambda: update_codex_rules(codex_home / "rules" / RULES_FILENAME, source, codex_home, remove=True),
                "Codex rules",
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

    installed = {}
    if install_codex:
        installed["codex"] = install_skill_dir(
            source, codex_home / "skills/feishu-memory", use_copy=args.copy, force=args.force
        )
    if install_agy:
        installed["agy"] = install_skill_dir(
            source, resolve_agy_skill_target(gemini_config), use_copy=args.copy, force=args.force
        )
    if install_claude:
        installed["claude"] = install_skill_dir(
            source, claude_home / "skills/feishu-memory", use_copy=args.copy, force=args.force
        )

    for p in installed.values():
        mode = "symlink" if p.is_symlink() else "copy"
        print(f"Installed ({mode}): {p}")

    def hook_script_for(platform_key):
        target = installed[platform_key]
        if args.copy or not target.is_symlink():
            return target / "scripts/compact_hook.py"
        return script_path

    if not args.no_hooks:
        if install_codex:
            update_codex_or_claude_hooks(codex_home / "hooks.json", hook_script_for("codex"), "codex")
        if install_agy:
            update_agy_hooks(gemini_config / "hooks.json", hook_script_for("agy"))
        if install_claude:
            update_codex_or_claude_hooks(claude_home / "settings.json", hook_script_for("claude"), "claude")

    if install_codex and not args.no_rules:
        update_codex_rules(codex_home / "rules" / RULES_FILENAME, source, codex_home)


if __name__ == "__main__":
    main()
