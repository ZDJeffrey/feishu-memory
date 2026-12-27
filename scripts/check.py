#!/usr/bin/env python3
"""Unit tests for feishu_memory package, CLI contracts, install/relocate, compact hook, and XML/Markdown lint."""

import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import MagicMock, patch

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = Path(__file__).resolve().parent
for _p in (str(REPO_ROOT), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import compact_hook  # noqa: E402
import install  # noqa: E402
import relocate  # noqa: E402

from feishu_memory import (  # noqa: E402
    audit,
    batch,
    cache,
    cli,
    client,
    contracts,
    documents,
    docx_tx,
    sessions,
    storage,
)

MIRROR_CONFIG = {"wiki": {"space_id": "sp", "url": "https://feishu.cn/wiki/r"}, "profile": "p"}
ALL_SUBCOMMANDS = (
    "sync",
    "self-update",
    "status",
    "resolve",
    "schema",
    "pull",
    "locate",
    "dump-section",
    "write-section",
    "upsert-table-row",
    "batch",
    "raw",
    "lint",
    "archive-session",
    "list-sessions",
)


def _find_codex_bin():
    return next(
        (
            p
            for p in (
                "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex",
                shutil.which("codex"),
            )
            if p and Path(p).exists()
        ),
        None,
    )


def _node(title, path=None, obj=None, mod="1", cmod="", rev=None):
    return {
        "title": title,
        "path": path or f"{title}.md",
        "obj": obj or title.lower(),
        "type": "docx",
        "modified": mod,
        "cached_modified": cmod,
        "revision": rev,
    }


def _make_cache(cache_dir, cli_obj=None, config=None):
    cfg = dict(config or MIRROR_CONFIG)
    return cache.WikiCache(cfg, cli=cli_obj, root=cache_dir)


class InstallAndHooksChecks(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)

    def test_install_preserves_guidance_symlinks_and_merges_hooks(self):
        codex = self.path / "codex"
        agy = self.path / "gemini_config"
        claude = self.path / "claude"
        for d in (codex, agy, claude):
            d.mkdir()
        guidance = codex / "AGENTS.md"
        original = b"Existing user guidance.\r\n"
        guidance.write_bytes(original)
        (agy / "hooks.json").write_text(json.dumps({"user-custom-hook": {"Stop": []}}), encoding="utf-8")

        script = str(SCRIPTS_DIR / "install.py")
        cmd = [
            sys.executable,
            script,
            "--codex-home",
            str(codex),
            "--gemini-config",
            str(agy),
            "--claude-home",
            str(claude),
        ]
        for _ in range(2):
            subprocess.run(cmd, check=True, capture_output=True)
            self.assertEqual(guidance.read_bytes(), original)

        self.assertTrue((codex / "skills/feishu-memory").is_symlink())
        self.assertTrue((codex / "skills/feishu-memory/SKILL.md").exists())
        self.assertTrue((agy / "skills/feishu-memory").is_symlink())
        self.assertTrue((claude / "skills/feishu-memory").is_symlink())

        agy_hooks = json.loads((agy / "hooks.json").read_text(encoding="utf-8"))
        self.assertIn("user-custom-hook", agy_hooks)
        self.assertIn("feishu-memory-compact", agy_hooks)

        codex_hooks = json.loads((codex / "hooks.json").read_text(encoding="utf-8"))
        self.assertEqual(len(codex_hooks["hooks"]["SessionStart"]), 1)

        subprocess.run(
            [
                sys.executable,
                script,
                "--codex-home",
                str(codex),
                "--gemini-config",
                str(agy),
                "--claude-home",
                str(claude),
                "--uninstall-hooks",
            ],
            check=True,
            capture_output=True,
        )
        agy_after = json.loads((agy / "hooks.json").read_text(encoding="utf-8"))
        self.assertIn("user-custom-hook", agy_after)
        self.assertNotIn("feishu-memory-compact", agy_after)

    def test_default_install_scopes_skills_and_hooks_to_existing_hosts(self):
        for existing, cli_args, expected in (
            (("agy",), [], {"agy"}),
            (("claude",), [], {"claude"}),
            ((), [], {"codex"}),
            (("agy",), ["--codex-home", "{codex}"], {"codex"}),
            ((), ["--gemini-config", "{agy}"], {"agy"}),
        ):
            root = self.path / f"case-{'-'.join(existing) or 'empty'}-{len(cli_args)}"
            hosts = {"agy": root / ".gemini/config", "claude": root / ".claude", "codex": root / ".codex"}
            for name in existing:
                hosts[name].mkdir(parents=True)
            argv = ["install.py", *(a.format(**{k: str(v) for k, v in hosts.items()}) for a in cli_args)]
            with (
                patch.dict(os.environ, {}, clear=True),
                patch.object(Path, "home", return_value=root),
                patch.object(sys, "argv", argv),
                redirect_stdout(StringIO()),
            ):
                install.main()
            for host, path in hosts.items():
                self.assertEqual((path / "skills/feishu-memory/SKILL.md").exists(), host in expected, host)
                cfg = "settings.json" if host == "claude" else "hooks.json"
                self.assertEqual((path / cfg).exists(), host in expected, host)

        iso = self.path / "iso"
        for sub in (".gemini/config", ".codex"):
            (iso / sub).mkdir(parents=True)
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(Path, "home", return_value=iso),
            redirect_stdout(StringIO()),
        ):
            with patch.object(sys, "argv", ["install.py"]):
                install.main()
            with patch.object(sys, "argv", ["install.py", "--codex-home", str(iso / ".codex"), "--uninstall-hooks"]):
                install.main()
        self.assertIn("feishu-memory-compact", json.loads((iso / ".gemini/config/hooks.json").read_text("utf-8")))
        self.assertEqual(json.loads((iso / ".codex/hooks.json").read_text("utf-8")), {})

    def test_copy_install_survives_source_deletion_and_runs_standalone(self):
        # Stage a temporary source copy of the repository, install --copy from it, delete the temp source,
        # and verify installed lark_mem.py schema & --help run cleanly in an isolated subprocess.
        staged_src = self.path / "staged_src"
        staged_src.mkdir()
        for fname in ("SKILL.md", "README.md"):
            shutil.copy2(REPO_ROOT / fname, staged_src / fname)
        for dname in install.INSTALL_DIRS:
            shutil.copytree(
                REPO_ROOT / dname,
                staged_src / dname,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
            )

        codex_copy = self.path / "codex_standalone"
        codex_copy.mkdir()
        subprocess.run(
            [sys.executable, str(staged_src / "scripts/install.py"), "--copy", "--codex-home", str(codex_copy)],
            check=True,
            capture_output=True,
        )
        installed_dir = codex_copy / "skills/feishu-memory"
        self.assertTrue((installed_dir / "feishu_memory/cli.py").is_file())
        self.assertTrue((installed_dir / install.MANAGED_MARKER).is_file())
        self.assertFalse(list(installed_dir.rglob("__pycache__")))
        for name in ("learning.html", "pipeline.html", "pool-lifetime.html", "sparse-kv.html"):
            self.assertEqual(
                (installed_dir / "assets" / name).read_bytes(), (staged_src / "assets" / name).read_bytes()
            )

        # Delete the source checkout entirely before launching the installed copy.
        shutil.rmtree(staged_src)
        clean_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        for sub_args in (["schema"], ["--help"]):
            res = subprocess.run(
                [sys.executable, str(installed_dir / "scripts/lark_mem.py"), *sub_args],
                cwd=str(self.path),
                env=clean_env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertTrue(res.stdout.strip())

    def test_codex_rules_generation_idempotency_no_rules_and_uninstall(self):
        script = str(SCRIPTS_DIR / "install.py")

        codex_no_rules = self.path / "codex_no_rules"
        codex_no_rules.mkdir()
        subprocess.run(
            [sys.executable, script, "--codex-home", str(codex_no_rules), "--no-rules"],
            check=True,
            capture_output=True,
        )
        rules_skip = codex_no_rules / "rules" / install.RULES_FILENAME
        self.assertFalse(rules_skip.exists())

        codex = self.path / "codex_rules"
        codex.mkdir()
        cmd = [sys.executable, script, "--codex-home", str(codex)]
        subprocess.run(cmd, check=True, capture_output=True)
        rules_path = codex / "rules" / install.RULES_FILENAME
        self.assertTrue(rules_path.is_file())
        first_text = rules_path.read_text(encoding="utf-8")
        self.assertIn("# Managed by feishu-memory/scripts/install.py", first_text)
        self.assertIn(str(REPO_ROOT / "scripts/lark_mem.py"), first_text)
        self.assertIn(str(REPO_ROOT / "scripts/html5_check.py"), first_text)
        self.assertIn(str(REPO_ROOT / "scripts/wb_check.py"), first_text)
        self.assertEqual(install.ALLOWED_SCRIPTS, ("lark_mem.py", "html5_check.py", "wb_check.py"))
        self.assertNotIn(relocate._LEGACY_RULES_MARKER, first_text)
        self.assertNotIn("sessions.py", first_text)
        self.assertNotIn("audit.py", first_text)

        subprocess.run(cmd, check=True, capture_output=True)
        self.assertEqual(rules_path.read_text(encoding="utf-8"), first_text)

        codex_bin = _find_codex_bin()
        if codex_bin:
            for check_cmd in (
                ["lark-cli", "--profile", "agent-memory", "wiki", "+node-list"],
                ["python3", "scripts/lark_mem.py", "sync"],
                ["python3", "scripts/html5_check.py", "/tmp/block.html"],
                ["python3", "scripts/wb_check.py", "--raw-file", "/tmp/wb_raw.json"],
            ):
                res = subprocess.run(
                    [codex_bin, "execpolicy", "check", "--rules", str(rules_path), *check_cmd],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(json.loads(res.stdout).get("decision"), "allow")
            res_upd = subprocess.run(
                [
                    codex_bin,
                    "execpolicy",
                    "check",
                    "--rules",
                    str(rules_path),
                    "python3",
                    "scripts/lark_mem.py",
                    "self-update",
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertEqual(json.loads(res_upd.stdout).get("decision"), "prompt")

        subprocess.run([*cmd, "--uninstall-hooks"], check=True, capture_output=True)
        self.assertFalse(rules_path.exists())

    def test_install_refuses_unmanaged_directory_without_force(self):
        unmanaged = self.path / "codex_unmanaged/skills/feishu-memory"
        unmanaged.mkdir(parents=True)
        sentinel = unmanaged / "user_important.txt"
        sentinel.write_text("do not delete", encoding="utf-8")

        with self.assertRaisesRegex(SystemExit, "非受管目录"):
            install.install_skill_dir(REPO_ROOT, unmanaged, use_copy=False, force=False)
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "do not delete")

        with self.assertRaisesRegex(SystemExit, "非受管目录"):
            install.install_skill_dir(REPO_ROOT, unmanaged, use_copy=True, force=False)
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "do not delete")

        # --force overrides unmanaged directory in --copy mode and writes managed marker.
        install.install_skill_dir(REPO_ROOT, unmanaged, use_copy=True, force=True)
        self.assertTrue((unmanaged / install.MANAGED_MARKER).is_file())
        # Once managed, subsequent switch to symlink succeeds without --force.
        install.install_skill_dir(REPO_ROOT, unmanaged, use_copy=False, force=False)
        self.assertTrue(unmanaged.is_symlink())


class RelocationChecks(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.source = self.home / "old checkout"
        self.target = self.home / "new checkout's path"
        self.script = self.source / "scripts/relocate.py"
        self.script.parent.mkdir(parents=True)
        shutil.copyfile(relocate.__file__, self.script)
        (self.source / "SKILL.md").write_text("feishu-memory\n", encoding="utf-8")
        (self.source / ".gitignore").write_text("config.local.json\n", encoding="utf-8")
        (self.source / "config.local.json").write_text("{}\n", encoding="utf-8")
        self.git("init", "--quiet")
        self.git("add", ".")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "--quiet", "-m", "setup")
        self.codex = self.home / "coding home"
        self.agy = self.home / ".gemini/config"
        self.codex_link = self.codex / "skills/feishu-memory"
        self.agy_link = self.agy / "plugins/migrated-settings/skills/feishu-memory"
        self.codex_link.parent.mkdir(parents=True)
        self.agy_link.parent.mkdir(parents=True)
        self.codex_link.symlink_to("../../old checkout")
        self.agy_link.symlink_to(self.source)
        self.codex_hooks = self.codex / "hooks.json"
        self.agy_hooks = self.agy / "hooks.json"
        install.update_codex_or_claude_hooks(self.codex_hooks, self.source / relocate.HOOK, "codex")
        install.update_agy_hooks(self.agy_hooks, self.source / relocate.HOOK)
        self.unrelated = self.agy / "skills/feishu-memory"
        self.unrelated.parent.mkdir()
        self.unrelated.symlink_to(self.home / "another skill checkout")
        data = json.loads(self.codex_hooks.read_bytes())
        data["hooks"]["PreCompact"][0]["hooks"].append({"type": "command", "command": "echo unchanged"})
        data["example"] = str(self.source / relocate.HOOK)
        self.codex_hooks.write_text(json.dumps(data), encoding="utf-8")

    def git(self, *args, cwd=None):
        return subprocess.run(["git", *args], cwd=cwd or self.source, check=True, capture_output=True, text=True).stdout

    def run_relocation(self, *args):
        with (
            patch.object(Path, "home", return_value=self.home),
            patch.dict(os.environ, {"CODEX_HOME": str(self.codex)}),
            patch.object(relocate, "__file__", str(self.script)),
            patch.object(sys, "argv", [str(self.script), str(self.target), *args]),
            redirect_stdout(StringIO()) as output,
        ):
            relocate.main()
        return output.getvalue()

    def test_preflight_move_and_rerun(self):
        original_head = self.git("rev-parse", "HEAD")
        original_hooks = self.codex_hooks.read_bytes()
        self.assertIn("Preflight complete", self.run_relocation())
        self.assertEqual(self.codex_hooks.read_bytes(), original_hooks)
        self.assertFalse(self.target.exists())
        self.assertIn("Relocated checkout", self.run_relocation("--apply"))
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=self.target), original_head)
        self.assertEqual((self.target / "config.local.json").read_bytes(), b"{}\n")
        for link in (self.source, self.codex_link, self.agy_link):
            self.assertEqual(link.readlink(), self.target)
        self.assertEqual(self.unrelated.readlink(), self.home / "another skill checkout")
        self.assertFalse((self.home / ".claude").exists())
        before = json.loads(original_hooks)
        after = json.loads(self.codex_hooks.read_bytes())
        for event in ("PreCompact", "SessionStart"):
            original = before["hooks"][event][0]["hooks"][0]["command"]
            actual = after["hooks"][event][0]["hooks"][0]["command"]
            expected = shlex.split(original)
            expected[1] = str(self.target / relocate.HOOK)
            self.assertEqual(shlex.split(actual), expected)
            before["hooks"][event][0]["hooks"][0]["command"] = actual
        self.assertEqual(after, before)
        agy = json.loads(self.agy_hooks.read_bytes())[install.HOOK_NAME]["PreInvocation"][0]
        self.assertEqual(shlex.split(agy["command"])[1], str(self.target / relocate.HOOK))
        self.assertIn("already at", self.run_relocation("--apply"))

    def test_conflicts_and_dirty_checkout_abort(self):
        self.target.symlink_to(self.home / "missing")
        with redirect_stderr(StringIO()) as error, self.assertRaises(SystemExit):
            self.run_relocation("--apply")
        self.assertIn("Destination already exists", error.getvalue())
        self.assertTrue(self.target.is_symlink())
        self.target.unlink()
        self.target.mkdir()
        with self.assertRaises(FileExistsError):
            relocate._move_checkout(self.source, self.target)
        self.assertTrue(self.target.is_dir())
        self.target.rmdir()
        (self.source / "untracked").touch()
        with redirect_stderr(StringIO()) as error, self.assertRaises(SystemExit):
            self.run_relocation("--apply")
        self.assertIn("dirty checkout", error.getvalue())
        self.assertFalse(self.target.exists())

    def test_linked_worktree_aborts(self):
        self.git("worktree", "add", "--quiet", "--detach", str(self.home / "linked"))
        with redirect_stderr(StringIO()) as error, self.assertRaises(SystemExit):
            self.run_relocation("--apply")
        self.assertIn("Expected a single worktree", error.getvalue())
        self.assertFalse(self.target.exists())

    def test_existing_claude_installation(self):
        claude = self.home / ".claude"
        skill = claude / "skills/feishu-memory"
        skill.parent.mkdir(parents=True)
        skill.symlink_to(self.source)
        settings = claude / "settings.json"
        install.update_codex_or_claude_hooks(settings, self.source / relocate.HOOK, "claude")
        self.run_relocation("--apply")
        self.assertEqual(skill.readlink(), self.target)
        handler = json.loads(settings.read_bytes())["hooks"]["SessionStart"][0]["hooks"][0]
        self.assertEqual(shlex.split(handler["command"])[1], str(self.target / relocate.HOOK))

    def test_late_failure_rolls_back_original_files_and_checkout(self):
        original_codex = self.codex_hooks.read_bytes()
        original_agy = self.agy_hooks.read_bytes()
        original_replace = os.replace

        def replace(source, target):
            if target == self.agy_hooks and source.name == "replacement":
                raise OSError("injected late failure")
            original_replace(source, target)

        with (
            patch.object(relocate.os, "replace", replace),
            redirect_stderr(StringIO()) as error,
            self.assertRaises(SystemExit),
        ):
            self.run_relocation("--apply")
        self.assertIn("injected late failure", error.getvalue())
        self.assertFalse(self.source.is_symlink())
        self.assertFalse(self.target.exists())
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertEqual(self.codex_link.readlink(), Path("../../old checkout"))
        self.assertEqual(self.agy_link.readlink(), self.source)
        self.assertEqual(self.codex_hooks.read_bytes(), original_codex)
        self.assertEqual(self.agy_hooks.read_bytes(), original_agy)
        self.assertIn("Relocated checkout", self.run_relocation("--apply"))

    def test_relocates_rolls_back_and_upgrades_legacy_codex_rules(self):
        rules_path = self.codex / "rules" / install.RULES_FILENAME
        rules_path.parent.mkdir(parents=True, exist_ok=True)
        # Seed a legacy managed rules file containing old script names.
        legacy_name = relocate._LEGACY_RULES_MARKER
        legacy_rules = (
            f"{relocate._MANAGED_RULES_HEADER}\n"
            f'prefix_rule(pattern=["python3", [{json.dumps(str(self.source / "scripts" / legacy_name))}, '
            f'"scripts/{legacy_name}", "scripts/sessions.py", "scripts/audit.py"]], decision="allow")\n'
        )
        rules_path.write_text(legacy_rules, encoding="utf-8")
        original_rules = rules_path.read_bytes()

        # Preflight reports rules update without mutating it.
        preflight_out = self.run_relocation()
        self.assertIn(str(rules_path), preflight_out)
        self.assertEqual(rules_path.read_bytes(), original_rules)

        # Late failure after rules replacement rolls back feishu-memory.rules.
        original_replace = os.replace

        def fail_on_agy(src, dst):
            if dst == self.agy_hooks and src.name == "replacement":
                raise OSError("injected late rules rollback")
            original_replace(src, dst)

        with (
            patch.object(relocate.os, "replace", fail_on_agy),
            redirect_stderr(StringIO()),
            self.assertRaises(SystemExit),
        ):
            self.run_relocation("--apply")
        self.assertEqual(rules_path.read_bytes(), original_rules)

        # Successful relocation upgrades legacy rules cleanly to lark_mem.py + html5_check.py at target.
        self.run_relocation("--apply")
        updated_text = rules_path.read_text(encoding="utf-8")
        self.assertNotIn(legacy_name, updated_text)
        self.assertNotIn("sessions.py", updated_text)
        self.assertNotIn("audit.py", updated_text)
        self.assertIn(str(self.target / "scripts/lark_mem.py"), updated_text)
        self.assertIn(str(self.target / "scripts/html5_check.py"), updated_text)
        self.assertIn(str(self.target / "scripts/wb_check.py"), updated_text)

        codex_bin = _find_codex_bin()
        if codex_bin:
            res = subprocess.run(
                [
                    codex_bin,
                    "execpolicy",
                    "check",
                    "--rules",
                    str(rules_path),
                    "python3",
                    str(self.target / "scripts/lark_mem.py"),
                    "lint",
                    "--all",
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertEqual(json.loads(res.stdout).get("decision"), "allow")

        # Relocating FROM a checkout path containing an apostrophe preserves updated lark_mem.py path.
        third = self.home / "third checkout"
        self.source.unlink()
        third_script = self.target / "scripts/relocate.py"
        with (
            patch.object(Path, "home", return_value=self.home),
            patch.dict(os.environ, {"CODEX_HOME": str(self.codex)}),
            patch.object(relocate, "__file__", str(third_script)),
            patch.object(sys, "argv", [str(third_script), str(third), "--apply"]),
            redirect_stdout(StringIO()),
        ):
            relocate.main()
        third_text = rules_path.read_text(encoding="utf-8")
        self.assertNotIn(str(self.target / "scripts/lark_mem.py"), third_text)
        self.assertIn(str(third / "scripts/lark_mem.py"), third_text)


class FailOpenCompactHookChecks(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        self.hook_script = str(SCRIPTS_DIR / "compact_hook.py")
        state_patch = patch.object(compact_hook, "STATE_DIR", self.path / "state")
        state_patch.start()
        self.addCleanup(state_patch.stop)

    def test_default_state_dir_prefers_persistent_xdg_location(self):
        self.assertEqual(compact_hook.default_state_dir({}), Path.home() / ".local/state/feishu-memory/sessions")
        self.assertEqual(
            compact_hook.default_state_dir({"XDG_STATE_HOME": "/var/tmp/xdg"}),
            Path("/var/tmp/xdg/feishu-memory/sessions"),
        )
        self.assertEqual(
            compact_hook.default_state_dir(
                {"XDG_STATE_HOME": "/var/tmp/xdg", "FEISHU_MEMORY_STATE_DIR": "/var/tmp/custom"}
            ),
            Path("/var/tmp/custom"),
        )

    def run_hook(self, platform, payload, event=""):
        cmd = [sys.executable, self.hook_script, "--platform", platform]
        if event:
            cmd += ["--event", event]
        raw = payload if isinstance(payload, str) else json.dumps(payload)
        env = {**os.environ, "FEISHU_MEMORY_STATE_DIR": str(self.path / "state")}
        proc = subprocess.run(cmd, input=raw, capture_output=True, text=True, env=env)
        self.assertEqual(proc.returncode, 0)
        return proc.stdout.strip()

    def test_malformed_input_and_inactive_session_fail_open_silently(self):
        self.assertEqual(self.run_hook("agy", "NOT_VALID_JSON{{{"), "{}")
        transcript = self.path / "normal.jsonl"
        transcript.write_text(
            json.dumps({"step_index": 1, "type": "USER_INPUT", "content": "hello world"})
            + "\n"
            + json.dumps({"step_index": 2, "type": "CHECKPOINT", "content": "compacted"})
            + "\n",
            encoding="utf-8",
        )
        out = self.run_hook("agy", {"conversationId": "conv-normal", "transcriptPath": str(transcript)})
        self.assertEqual(out, "{}")

    def test_active_session_injects_once_per_checkpoint_and_mentions_lark_mem(self):
        transcript = self.path / "active.jsonl"
        lines = [
            json.dumps({"step_index": 1, "type": "USER_INPUT", "content": "/feishu-memory 启动任务"}),
            json.dumps(
                {
                    "step_index": 2,
                    "type": "PLANNER_RESPONSE",
                    "content": "reading ~/.cache/feishu-memory/7696424/docs/知识与协作入口/Agent 记忆/论文写作规范.md",
                }
            ),
            json.dumps(
                {
                    "step_index": 3,
                    "type": "PLANNER_RESPONSE",
                    "content": (
                        "reading ~/.cache/feishu-memory/7696424/docs/知识与协作入口/Agent 记忆/模型能力与任务分配.md"
                    ),
                },
                ensure_ascii=False,
            ),
            json.dumps({"step_index": 10, "type": "CHECKPOINT", "content": "# Resuming from a compaction"}),
        ]
        transcript.write_text("\n".join(lines) + "\n", encoding="utf-8")

        out1 = json.loads(self.run_hook("agy", {"conversationId": "conv-agy-1", "transcriptPath": str(transcript)}))
        self.assertIn("injectSteps", out1)
        msg = out1["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("核心协作准则 · 摘要.md", msg)
        self.assertIn("论文写作规范.md", msg)
        self.assertIn("模型能力与任务分配.md", msg)
        self.assertIn("lark_mem.py sync", msg)

        out2 = json.loads(self.run_hook("agy", {"conversationId": "conv-agy-1", "transcriptPath": str(transcript)}))
        self.assertEqual(out2, {})

        self.assertEqual(
            self.run_hook("codex", {"session_id": "conv-codex-1", "transcript_path": str(transcript)}, "PreCompact"),
            "{}",
        )
        codex_out = json.loads(
            self.run_hook(
                "codex",
                {
                    "session_id": "conv-codex-1",
                    "transcript_path": str(transcript),
                    "source": "compact",
                    "turn_id": "t1",
                },
                "SessionStart",
            )
        )
        self.assertIn("论文写作规范.md", codex_out["hookSpecificOutput"]["additionalContext"])

        self.assertEqual(
            self.run_hook("claude", {"session_id": "conv-claude-1", "transcript_path": str(transcript)}, "PreCompact"),
            "",
        )
        claude_out = self.run_hook(
            "claude",
            {"session_id": "conv-claude-1", "transcript_path": str(transcript), "source": "compact", "turn_id": "t1"},
            "SessionStart",
        )
        self.assertIn("核心协作准则 · 摘要.md", claude_out)

    def test_only_user_text_and_host_skill_calls_activate_and_can_deactivate(self):
        transcript = self.path / "sources.jsonl"
        marker = "skills/feishu-memory/SKILL.md"
        skill_call = {"type": "tool_use", "name": "Skill", "input": {"skill": "feishu-memory"}}
        noise = [
            {"type": "GENERIC", "content": f"{marker} /feishu-memory"},
            {"type": "response_item", "payload": {"type": "message", "role": "developer", "content": marker}},
            {"type": "response_item", "payload": {"type": "function_call_output", "output": marker}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "content": [skill_call, marker]}]}},
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "$feishu-memory"}]}},
            {"type": "USER_INPUT", "content": "check /path/to/feishu-memory-wt and ~/feishu-memory/SKILL.md"},
            {
                "type": "USER_INPUT",
                "content": (
                    "<environment_context><cwd>/tmp/feishu-memory-wt</cwd></environment_context>"
                    "<INSTRUCTIONS>/feishu-memory</INSTRUCTIONS>hello"
                ),
            },
        ]
        cp = json.dumps({"type": "CHECKPOINT", "step_index": 50}) + "\n"
        prefix = "/feishu-memory\n" + "".join(json.dumps(r) + "\n" for r in noise)
        transcript.write_text(prefix + cp, encoding="utf-8")
        state = compact_hook.load_state("s0")
        self.assertIsNone(compact_hook.scan_transcript(transcript, state))
        self.assertFalse(state["active"])

        for idx, rec in enumerate(
            (
                {"type": "USER_INPUT", "content": f"<SKILL>{marker}</SKILL>"},
                {"type": "event_msg", "payload": {"type": "user_message", "message": "启用 feishu-memory"}},
                {
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "user",
                        "content": [{"type": "input_text", "text": "@Feishu-Memory"}],
                    },
                },
                {"type": "user", "message": {"content": [{"type": "text", "text": "$feishu-memory"}]}},
                {"type": "assistant", "message": {"content": [skill_call]}},
            )
        ):
            transcript.write_text(prefix + json.dumps(rec, ensure_ascii=False) + "\n" + cp, encoding="utf-8")
            st = compact_hook.load_state(f"s-{idx}")
            self.assertEqual(compact_hook.scan_transcript(transcript, st), "50")
            self.assertTrue(st["active"])

        toggle = self.path / "toggle.jsonl"
        payload = {"session_id": "toggle", "transcript_path": str(toggle)}
        toggle.write_text(
            json.dumps({"type": "USER_INPUT", "content": "$feishu-memory"})
            + "\n"
            + json.dumps({"type": "GENERIC", "content": "cat ~/.cache/feishu-memory/sp/docs/Old.md"})
            + "\n",
            encoding="utf-8",
        )
        self.run_hook("codex", payload, "PreCompact")
        with toggle.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"type": "USER_INPUT", "content": "stop using /feishu-memory"}) + "\n")
        self.assertEqual(self.run_hook("codex", {**payload, "source": "compact"}, "SessionStart"), "{}")
        with toggle.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"type": "USER_INPUT", "content": "启用 feishu-memory"}, ensure_ascii=False) + "\n")
            fh.write(json.dumps({"type": "GENERIC", "content": "cat ~/.cache/feishu-memory/sp/docs/New.md"}) + "\n")
        out = self.run_hook("codex", {**payload, "source": "compact"}, "SessionStart")
        self.assertIn("New.md", out)
        self.assertNotIn("Old.md", out)

        rep = self.path / "repeat.jsonl"
        rep.write_text(
            json.dumps({"type": "USER_INPUT", "content": "/feishu-memory start"})
            + "\n"
            + json.dumps({"type": "CHECKPOINT", "step_index": 8})
            + "\n"
            + json.dumps({"type": "USER_INPUT", "content": "/feishu-memory again"})
            + "\n"
            + '{"type": "CHECKPOINT", "step_index": 99',
            encoding="utf-8",
        )
        st = compact_hook.load_state("rep")
        self.assertEqual(compact_hook.scan_transcript(rep, st), "8")
        with rep.open("a", encoding="utf-8") as fh:
            fh.write("}\n")
        self.assertEqual(compact_hook.scan_transcript(rep, st), "99")

    def test_compact_hook_streams_multi_mib_log_activation_and_midlog_deactivation(self):
        padding_line = json.dumps({"type": "PLANNER_RESPONSE", "content": "x" * 4096}) + "\n"
        filler_3mib = padding_line * 850
        self.assertGreater(len(filler_3mib.encode("utf-8")), 3 * 1024 * 1024)

        active_log = self.path / "big_active.jsonl"
        active_log.write_text(
            json.dumps({"step_index": 1, "type": "USER_INPUT", "content": "/feishu-memory 启动"})
            + "\n"
            + json.dumps(
                {
                    "step_index": 2,
                    "type": "PLANNER_RESPONSE",
                    "content": "read ~/.cache/feishu-memory/sp9/docs/知识与协作入口/目标.md",
                }
            )
            + "\n"
            + filler_3mib
            + json.dumps({"step_index": 900, "type": "CHECKPOINT", "content": "compacted"})
            + "\n",
            encoding="utf-8",
        )
        env = {**os.environ, "FEISHU_MEMORY_STATE_DIR": str(self.path / "hook_state")}
        proc = subprocess.run(
            [sys.executable, self.hook_script, "--platform", "agy"],
            input=json.dumps({"conversationId": "big-act", "transcriptPath": str(active_log)}),
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        out = json.loads(proc.stdout)
        self.assertIn("injectSteps", out)
        self.assertIn("目标.md", out["injectSteps"][0]["systemMessage"]["systemMessage"])

        deact_log = self.path / "big_deact.jsonl"
        half = padding_line * 430
        deact_log.write_text(
            json.dumps({"step_index": 1, "type": "USER_INPUT", "content": "/feishu-memory 启动"})
            + "\n"
            + half
            + json.dumps({"step_index": 450, "type": "USER_INPUT", "content": "停用 feishu-memory"})
            + "\n"
            + half
            + json.dumps({"step_index": 900, "type": "CHECKPOINT", "content": "compacted"})
            + "\n",
            encoding="utf-8",
        )
        proc2 = subprocess.run(
            [sys.executable, self.hook_script, "--platform", "agy"],
            input=json.dumps({"conversationId": "big-deact", "transcriptPath": str(deact_log)}),
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        self.assertEqual(json.loads(proc2.stdout), {})

    def test_compact_hook_respects_feishu_memory_mirror_env(self):
        custom_mirror = self.path / "custom_mirror"
        transcript = self.path / "mirror_hook.jsonl"
        transcript.write_text(
            json.dumps({"step_index": 1, "type": "USER_INPUT", "content": "/feishu-memory start"})
            + "\n"
            + json.dumps(
                {
                    "step_index": 2,
                    "type": "PLANNER_RESPONSE",
                    "content": f"reading {custom_mirror}/docs/专题/架构设计.md",
                },
                ensure_ascii=False,
            )
            + "\n"
            + json.dumps({"step_index": 5, "type": "CHECKPOINT", "content": "compacted"})
            + "\n",
            encoding="utf-8",
        )
        env = {
            **os.environ,
            "FEISHU_MEMORY_STATE_DIR": str(self.path / "mirror_state"),
            "FEISHU_MEMORY_MIRROR": str(custom_mirror),
        }
        proc = subprocess.run(
            [sys.executable, self.hook_script, "--platform", "agy"],
            input=json.dumps({"conversationId": "conv-mirror", "transcriptPath": str(transcript)}),
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        out = json.loads(proc.stdout)
        msg = out["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn(str(custom_mirror / "docs" / compact_hook.CORE_REL), msg)
        self.assertIn(str(custom_mirror / "docs/专题/架构设计.md"), msg)

        # Without FEISHU_MEMORY_MIRROR, resolve_cache_root falls back to ~/.cache/feishu-memory/<space>.
        with patch.object(compact_hook, "CONFIG", self.path / "missing_config.json"):
            self.assertEqual(
                compact_hook.resolve_cache_root({"space": "sp_xyz"}, env={}),
                Path.home() / ".cache/feishu-memory/sp_xyz",
            )

    def test_cache_doc_re_ignores_backtick_wrapped_fragments(self):
        self.assertEqual(
            compact_hook.CACHE_DOC_RE.findall("`~/.cache/feishu-memory/7696/docs/` (especially `a/b.md`)"),
            [],
        )
        self.assertEqual(
            compact_hook.CACHE_DOC_RE.findall("cat ~/.cache/feishu-memory/7696/docs/x/y.md"),
            [("7696", "x/y.md")],
        )


class ClientCacheAndDocumentsChecks(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cache_dir = self.root / "cache"

    def test_public_lark_cli_resolution_priority_and_no_private_probe(self):
        # Even if a node_modules/@larksuite/cli/scripts/run.js + ../bin/lark-cli layout exists,
        # public resolution strictly returns the PATH executable (no private layout traversal).
        pkg = self.root / "node_modules/@larksuite/cli"
        (pkg / "scripts").mkdir(parents=True)
        (pkg / "bin").mkdir(parents=True)
        run_js = pkg / "scripts/run.js"
        run_js.write_text("#!/usr/bin/env node\n", encoding="utf-8")
        run_js.chmod(0o755)
        native_bin = pkg / "bin/lark-cli"
        native_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        native_bin.chmod(0o755)

        shim_dir = self.root / "shim_bin"
        shim_dir.mkdir()
        shim_path = shim_dir / "lark-cli"
        shim_path.symlink_to(run_js)

        with patch.dict(os.environ, {"PATH": str(shim_dir)}, clear=False):
            os.environ.pop("FEISHU_LARK_CLI", None)
            c_path = client.Cli("p")
            self.assertEqual(c_path.executable, str(shim_path))

        # FEISHU_LARK_CLI overrides PATH.
        with patch.dict(os.environ, {"FEISHU_LARK_CLI": "/env/lark-cli", "PATH": str(shim_dir)}, clear=False):
            c_env = client.Cli("p")
            self.assertEqual(c_env.executable, "/env/lark-cli")
            # Constructor executable overrides FEISHU_LARK_CLI.
            c_explicit = client.Cli("p", executable="/explicit/lark-cli")
            self.assertEqual(c_explicit.executable, "/explicit/lark-cli")

        # Missing from PATH falls back to literal "lark-cli".
        with patch.dict(os.environ, {"PATH": str(self.root / "empty_path")}, clear=False):
            os.environ.pop("FEISHU_LARK_CLI", None)
            self.assertEqual(client.Cli("p").executable, "lark-cli")

    def test_mermaid_extraction_and_pre_normalization(self):
        xml_in = (
            '<h1 seq="auto">流程</h1>'
            '<whiteboard type="mermaid">flowchart LR\n  A["输入"] --> B["输出 & 校验"]</whiteboard>'
            '<whiteboard type="mermaid">graph TD\n  X --&gt; Y</whiteboard>'
        )
        out = docx_tx.prepare_mermaid_files(xml_in, self.root)
        self.assertIn('path="@./_mmd_0.mmd"', out)
        self.assertIn('path="@./_mmd_1.mmd"', out)
        ET.fromstring(f"<root>{out}</root>")
        self.assertIn('A["输入"] --> B["输出 & 校验"]', (self.root / "_mmd_0.mmd").read_text(encoding="utf-8"))
        self.assertIn("X --> Y", (self.root / "_mmd_1.mmd").read_text(encoding="utf-8"))

        pre_in = (
            '<h1 seq="auto">安装</h1>'
            '<pre language="python">\n    def f():\n        return 1 &amp; 2\n</pre>'
            '<pre lang="bash"># step 1\nmkdir -p /tmp/pkg &amp;&amp; cd /tmp/pkg\n\n# step 2\npython -m cli --help</pre>'
            '<pre caption="&#10;" lang="bash" wrap="false"><code>line1<br />line2\nline3</code></pre>'
            '<pre lang="text"></pre>'
            '<whiteboard type="mermaid">flowchart LR\n  A["<pre> tag"] --> B</whiteboard>'
        )
        normalized = docx_tx.normalize_pre_blocks(pre_in)
        self.assertIn('<pre lang="python"><code>    def f():<br />        return 1 &amp; 2</code></pre>', normalized)
        self.assertIn(
            '<pre lang="bash"><code># step 1<br />mkdir -p /tmp/pkg &amp;&amp; cd /tmp/pkg'
            "<br /><br /># step 2<br />python -m cli --help</code></pre>",
            normalized,
        )
        self.assertIn(
            '<pre caption="&#10;" lang="bash" wrap="false"><code>line1<br />line2<br />line3</code></pre>',
            normalized,
        )
        self.assertIn('<pre lang="text"><code></code></pre>', normalized)
        self.assertEqual(docx_tx.normalize_pre_blocks(normalized), normalized)

        doc_xml = '<title id="t0">指南</title><h1 id="h1">安装</h1><p id="p1">旧</p>'
        sent_payloads = []

        def fake_cli(*args, cwd=None):
            if args[:2] == ("docs", "+fetch"):
                return {"document": {"revision_id": 2, "content": doc_xml}}
            if args[:2] == ("docs", "+update"):
                sent_payloads.append((Path(cwd) / "_payload.xml").read_text(encoding="utf-8"))
                return {"revision_id": 3, "warnings": []}
            return {}

        entry = _node("指南", path="指南.md", obj="obj1", rev=2)
        sec = self.root / "guide_sec.xml"
        sec.write_text('<h1>安装</h1><pre lang="bash">mkdir -p /tmp/a\nsource /tmp/a/env.sh</pre>', encoding="utf-8")
        with redirect_stdout(StringIO()):
            receipt = documents.write_section(fake_cli, "tok1", entry, sec, heading="安装", cached_rev=2)
        self.assertEqual(receipt["revision_id"], 3)
        self.assertEqual(
            sent_payloads,
            ['<h1>安装</h1><pre lang="bash"><code>mkdir -p /tmp/a<br />source /tmp/a/env.sh</code></pre>'],
        )
        pre_block = docx_tx.parse_xml_blocks(sent_payloads[0])[1]
        self.assertEqual(audit.block_logical_lines(pre_block), 2)

    def test_dump_section_roundtrips_and_styles_mermaid_subgraphs(self):
        entry = _node("规范", path="规范.md", obj="obj1", rev=9)
        doc_xml = (
            '<title id="t0">规范 -- 不应进注释</title>'
            '<h1 id="h1" seq="auto" seq-marker="1.">代码与配色</h1>'
            '<callout id="c1" background-color="rgba(245, 246, 247, 0.9)"><p id="p1">'
            '<span background-color="rgb(240,244,255)">提示</span></p></callout>'
            '<pre id="pre1" lang="bash"><code>echo a<br />echo b</code></pre>'
            '<whiteboard id="w1" token="t1" type="mermaid">flowchart LR\n'
            '  subgraph S1["入口"]\n    A --> B\n  end\n'
            "  subgraph S2[处理]\n    B --> C\n  end\n"
            "  subgraph S3\n    C --> D\n  end\n"
            '  subgraph S4["缓存"]\n    D --> E\n  end\n'
            '  subgraph S5["持久化"]\n    E --> F\n  end\n'
            '  subgraph "无ID标题"\n    X --> Y\n  end\n'
            "  subgraph Custom\n    Z --> W\n  end\n"
            "  style Custom fill:#123456,stroke:#654321\n"
            "</whiteboard>"
            '<h1 id="h2">其他</h1><p id="p2"><whiteboard id="w2" token="native9"/></p>'
        )
        sent_xml = []
        sent_mmd = []

        def fake_cli(*args, cwd=None):
            if args[:2] == ("docs", "+fetch"):
                return {"document": {"revision_id": 9, "content": doc_xml}}
            if args[:2] == ("docs", "+update"):
                sent_xml.append((Path(cwd) / "_payload.xml").read_text(encoding="utf-8"))
                sent_mmd.append((Path(cwd) / "_mmd_0.mmd").read_text(encoding="utf-8"))
                return {"revision_id": 10, "warnings": []}
            return {}

        out_sec = self.root / "dump_pretty.xml"
        with redirect_stdout(StringIO()) as out:
            receipt = documents.dump_section(fake_cli, entry, out_sec, heading="代码与配色")
        self.assertTrue(receipt["written"])
        self.assertIn("已导出：规范.md ->", out.getvalue())

        pretty = out_sec.read_text(encoding="utf-8")
        self.assertTrue(pretty.startswith("<!-- feishu-memory:v1 obj=obj1 rev=9 scope=section heading="))
        parsed_meta = docx_tx.parse_draft_meta_comment(pretty)
        self.assertEqual(parsed_meta, {"obj": "obj1", "rev": 9, "scope": "section", "heading": "代码与配色"})
        self.assertNotIn("不应进注释", pretty)
        self.assertIn('background-color="light-gray"', pretty)
        self.assertIn('background-color="light-blue"', pretty)
        self.assertIn('<pre lang="bash"><code>\necho a\necho b\n</code></pre>', pretty)

        out_wire = self.root / "dump_wire.xml"
        with redirect_stdout(StringIO()):
            documents.dump_section(fake_cli, entry, out_wire, heading="代码与配色", wire_format=True)
        self.assertIn('<pre lang="bash"><code>echo a<br />echo b</code></pre>', out_wire.read_text(encoding="utf-8"))

        with redirect_stdout(StringIO()) as lint_out:
            audit.lint_xml_files([out_sec])
        self.assertIn("xml lint clean", lint_out.getvalue())

        with redirect_stdout(StringIO()):
            documents.write_section(fake_cli, "tok1", entry, out_sec, heading="代码与配色", cached_rev=9)
        self.assertNotIn("<!-- feishu-memory:v1", sent_xml[0])
        self.assertIn('<pre lang="bash"><code>echo a<br />echo b</code></pre>', sent_xml[0])
        mmd = sent_mmd[0]
        self.assertIn("  style S1 fill:#6B81A6,stroke:#4A6596", mmd)
        self.assertIn("  style S2 fill:#5A896E,stroke:#3F6E54", mmd)
        self.assertIn("  style S3 fill:#8677AD,stroke:#685794", mmd)
        self.assertIn("  style S4 fill:#7A828E,stroke:#5C6470", mmd)
        self.assertIn("  style S5 fill:#6B81A6,stroke:#4A6596", mmd)
        self.assertEqual(mmd.count("style Custom "), 1)
        self.assertNotIn('style "无ID标题"', mmd)

        out_full = self.root / "full.xml"
        with redirect_stdout(StringIO()) as full_out:
            documents.dump_section(fake_cli, entry, out_full, dump_all=True, keep_ids=True)
        self.assertIn("受保护资源=1", full_out.getvalue())

    def test_protected_resources_and_media_counter_conservation(self):
        entry = _node("架构", path="架构.md", obj="obj1", rev=5)
        payload = self.root / "sec.xml"
        payload.write_text("<h1>设计</h1><p>新内容</p>", encoding="utf-8")
        for resource, label in (
            ('<whiteboard id="w1" token="native123"/>', "原生画板"),
            ('<p id="p1"><source token="attachment" name="doc.pdf"/></p>', "附件"),
            ('<sheet id="s1" sheet-id="sheet1" token="book1"/>', "<sheet>"),
            ('<bitable id="b1" token="base1"/>', "<bitable>"),
            ('<base_ref id="b2" token="base1"/>', "<base_ref>"),
            ('<html5-block data-ref="html5_1"/>', r"<html5-block>\(html5_1\)"),
            ('<synced_reference id="r1" src-token="doc1" src-block-id="block1"/>', "<synced_reference>"),
            ('<synced_source id="s2"><p id="p2">同步内容</p></synced_source>', "<synced_source>"),
        ):
            with self.subTest(resource=label):
                doc_xml = '<title id="t">架构</title><h1 id="h1">设计</h1>' + resource + '<h1 id="h2">其他</h1>'
                fake = MagicMock(return_value={"document": {"revision_id": 5, "content": doc_xml}})
                with self.assertRaisesRegex(SystemExit, f"{label}.*精确局部编辑"):
                    documents.write_section(fake, "tok1", entry, payload, heading="设计", cached_rev=5)
                self.assertEqual(fake.call_count, 1)

        # Duplicate media conservation & monotonic >750 line gate
        media_doc = (
            '<title id="t">截图页</title><h1 id="h1">实测截图</h1><p id="p1">旧</p>'
            '<p id="p2"><img token="img_a"/><img token="img_a"/><source token="att_1"/></p>'
        )
        updates = []

        def fake_media(*args, cwd=None):
            if args[:2] == ("docs", "+fetch"):
                return {"document": {"revision_id": 4, "content": media_doc}}
            updates.append(args)
            return {"revision_id": 5, "warnings": []}

        keep_xml = self.root / "keep_media.xml"
        keep_xml.write_text(
            '<h1>实测截图</h1><p><b>新结论</b>：已修订。</p><p><img token="img_a"/><img token="img_a"/><source token="att_1"/></p>',
            encoding="utf-8",
        )
        with redirect_stdout(StringIO()):
            documents.write_section(fake_media, "tok1", entry, keep_xml, heading="实测截图", cached_rev=4)
        self.assertEqual(len(updates), 1)

        drop_xml = self.root / "drop_media.xml"
        drop_xml.write_text(
            '<h1>实测截图</h1><p>少图</p><p><img token="img_a"/><source token="att_1"/></p>', encoding="utf-8"
        )
        updates.clear()
        with self.assertRaisesRegex(SystemExit, r"图片\(token=img_a\)"):
            documents.write_section(fake_media, "tok1", entry, drop_xml, heading="实测截图", cached_rev=4)
        self.assertEqual(len(updates), 0)

        existing_800 = (
            '<title id="t">截图页</title><h1 id="h1">长节</h1>'
            + "".join(f'<p id="a{i}">旧段 {i}</p>' for i in range(59))
            + '<h1 id="h2">尾节</h1>'
            + "".join(f'<p id="b{i}">存量 {i}</p>' for i in range(739))
        )

        def bloat_cli(*args, cwd=None):
            if args[:2] == ("docs", "+fetch"):
                return {"document": {"revision_id": 4, "content": existing_800}}
            updates.append(args)
            return {"revision_id": 5, "warnings": []}

        shrink_xml = self.root / "shrink.xml"
        shrink_xml.write_text("<h1>长节</h1>" + "".join(f"<p>瘦身 {i}</p>" for i in range(19)), encoding="utf-8")
        with redirect_stdout(StringIO()) as shrink_out:
            documents.write_section(bloat_cli, "tok1", entry, shrink_xml, heading="长节", cached_rev=4)
        self.assertEqual(len(updates), 1)
        self.assertIn("未恶化，已降级放行", shrink_out.getvalue())

        grow_xml = self.root / "grow.xml"
        grow_xml.write_text("<h1>长节</h1>" + "".join(f"<p>膨胀 {i}</p>" for i in range(79)), encoding="utf-8")
        updates.clear()
        with self.assertRaisesRegex(SystemExit, "hard_extreme_bloat"):
            documents.write_section(bloat_cli, "tok1", entry, grow_xml, heading="长节", cached_rev=4)
        self.assertEqual(len(updates), 0)

    def test_concurrent_manifest_merge_and_lock_failure(self):
        m = _make_cache(self.cache_dir)
        disk_entries = {
            "tok_a": _node("A", obj="oa", mod="10"),
            "tok_b": _node("B", obj="ob", mod="20", cmod="20", rev=9),
        }
        storage.atomic_write_text(m.manifest_path, json.dumps({"space_id": "sp", "nodes": disk_entries}))
        mem_entries = {
            "tok_a": _node("A", obj="oa", mod="10", cmod="10", rev=2),
            "tok_b": _node("B", obj="ob", mod="20"),
        }
        m._commit(mem_entries, touched_tokens=["tok_a"])
        merged = json.loads(m.manifest_path.read_text(encoding="utf-8"))["nodes"]
        self.assertEqual((merged["tok_a"]["revision"], merged["tok_b"]["revision"]), (2, 9))

        storage.atomic_write_text(self.cache_dir / "docs/A.md", "---\ntitle: A\nrevision: 12\n---\n\nNEW R12\n")
        merged["tok_a"].update({"modified": "30", "cached_modified": "30", "revision": 12})
        storage.atomic_write_text(m.manifest_path, json.dumps({"space_id": "sp", "nodes": merged}))
        stale = {"tok_a": _node("A", obj="oa", mod="10")}
        m.fetch = MagicMock(return_value=(10, "STALE R10\n"))
        m._commit(stale, fetched=m._fetch_bodies(stale, ["tok_a"]), touched_tokens=["tok_a"])
        self.assertIn("NEW R12", (self.cache_dir / "docs/A.md").read_text(encoding="utf-8"))
        self.assertEqual(json.loads(m.manifest_path.read_text(encoding="utf-8"))["nodes"]["tok_a"]["revision"], 12)

        # Lock timeout returns None from _commit and False from refresh_tokens.
        orig_lock = storage.nonblocking_lock
        with (
            orig_lock(self.cache_dir / ".manifest.lock", max_wait=0) as locked,
            patch.object(cache, "nonblocking_lock", lambda p, max_wait=0.02: orig_lock(p, max_wait=max_wait)),
        ):
            self.assertTrue(locked)
            with redirect_stderr(StringIO()) as err:
                self.assertIsNone(m._commit({"only": stale["tok_a"]}))
            m.cli = MagicMock(
                side_effect=lambda *args, **kw: (
                    {"metas": [{"doc_token": "oa", "latest_modify_time": "31"}]}
                    if args[:3] == ("drive", "metas", "batch_query")
                    else {"document": {"revision_id": 13, "content": "# A\n\nnew"}}
                )
            )
            with redirect_stderr(StringIO()):
                self.assertFalse(m.refresh_tokens(["tok_a"]))
        self.assertIn("未取得缓存锁", err.getvalue())

        # Scoped pull cleans deleted pages and moves renamed pages outside pull scope.
        p_cache = self.root / "scoped"
        pm = _make_cache(p_cache)
        init = {
            "keep": _node("Keep", obj="keep", cmod="1", rev=1),
            "move": _node("Old", obj="move", cmod="1", rev=1),
            "gone": _node("Next", obj="gone", cmod="1", rev=1),
        }
        for tok, ent in init.items():
            storage.atomic_write_text(p_cache / "docs" / ent["path"], f"{tok} body\n")
        storage.atomic_write_text(pm.manifest_path, json.dumps({"space_id": "sp", "nodes": init}))
        pm.manifest["nodes"] = init
        scanned = {
            "keep": {**init["keep"], "modified": "2"},
            "move": {**init["move"], "title": "Next", "path": "Next.md"},
        }
        pm.scan = MagicMock(return_value=(scanned, [("changed", "keep"), ("moved", "move")], ["gone"]))
        pm.fetch = MagicMock(return_value=(2, "updated keep\n"))
        with redirect_stdout(StringIO()):
            pm.pull(scopes=["Keep"], summary=True)
        self.assertFalse((p_cache / "docs/Old.md").exists())
        self.assertIn("move body", (p_cache / "docs/Next.md").read_text(encoding="utf-8"))
        self.assertNotIn("gone", json.loads(pm.manifest_path.read_text(encoding="utf-8"))["nodes"])

        # Stale directory generation must not drop newly added sibling nodes or revert renames.
        g_cache = self.root / "gen"
        w1 = _make_cache(g_cache)
        w1._commit({"a": _node("A", obj="oa", cmod="1", rev=1)}, fetched={"a": (1, "a1\n")})
        stale_w = _make_cache(g_cache)
        w2 = _make_cache(g_cache)
        w2._commit(
            {"a": _node("RenamedA", obj="oa", cmod="1", rev=1), "b": _node("B", obj="ob", cmod="1", rev=1)},
            fetched={"b": (1, "b1\n")},
        )
        stale_w._commit({"a": _node("A", obj="oa", mod="2")}, fetched={"a": (2, "a2\n")})
        g_nodes = json.loads((g_cache / "manifest.json").read_text(encoding="utf-8"))["nodes"]
        self.assertIn("b", g_nodes)
        self.assertEqual((g_nodes["a"]["path"], g_nodes["a"]["revision"]), ("RenamedA.md", 2))

    def test_pull_doc_with_summary_skips_scan_and_sync_checks_codex_rules_hint(self):
        m = _make_cache(self.cache_dir)
        nodes = {
            "tok1": _node("项目状态", path="记忆系统/项目状态.md", obj="obj1", mod="10", cmod="10", rev=3),
            "tok2": _node("项目状态归档", path="历史归档/项目状态.md", obj="obj2", mod="20", cmod="20", rev=5),
        }
        m.manifest["nodes"] = nodes
        storage.atomic_write_text(m.manifest_path, json.dumps({"space_id": "sp", "nodes": nodes, "gen": 1}))
        m.scan = MagicMock(side_effect=AssertionError("scan() must not be called for known --doc --summary"))

        def fake_cli(*args, cwd=None):
            if args[:3] == ("drive", "metas", "batch_query"):
                return {"metas": [{"doc_token": "obj1", "latest_modify_time": "15"}]}
            if args[:2] == ("docs", "+fetch"):
                return {"document": {"revision_id": 4, "content": "# 项目状态\n\n最新内容"}}
            return {}

        m.cli = fake_cli
        # Bug fix #3: pull --doc X --summary MUST still use direct pull without calling scan()!
        with redirect_stdout(StringIO()) as out:
            ok = m.pull(only=["记忆系统/项目状态.md"], summary=True)
        self.assertTrue(ok)
        self.assertFalse(m.scan.called)
        self.assertIn("更新 1 页，移除 0 页", out.getvalue())
        self.assertIn("最新内容", (self.cache_dir / "docs/记忆系统/项目状态.md").read_text(encoding="utf-8"))

        # resolve works offline and rejects ambiguous queries with candidate listing.
        m.cli = MagicMock(side_effect=AssertionError("resolve must not call cli"))
        with redirect_stdout(StringIO()) as res_out:
            items = m.resolve(["记忆系统/项目状态.md"], as_json=True)
        parsed = json.loads(res_out.getvalue())
        self.assertEqual(len(items), 1)
        self.assertEqual(parsed[0]["doc_path"], "docs/记忆系统/项目状态.md")
        self.assertEqual(parsed[0]["revision"], 4)

        with self.assertRaises(SystemExit) as ctx:
            m.resolve(["状态"])
        self.assertIn("记忆系统/项目状态.md [tok1]", str(ctx.exception))
        self.assertIn("历史归档/项目状态.md [tok2]", str(ctx.exception))

        # sync() prints Codex rules upgrade hint when feishu-memory.rules lacks lark_mem.py, silent once upgraded.
        fake_home = self.root / "fake_home"
        rules_file = fake_home / ".codex/rules/feishu-memory.rules"
        rules_file.parent.mkdir(parents=True)
        rules_file.write_text("# legacy rules without new cli\n", encoding="utf-8")
        m_sync = _make_cache(self.root / "sync_cache")
        m_sync.scan = MagicMock(return_value=({"tok1": _node("首页", path="其他.md")}, [], []))
        with patch.object(Path, "home", return_value=fake_home), redirect_stdout(StringIO()) as sync_out:
            m_sync.sync()
        self.assertIn("尚未放行 lark_mem.py", sync_out.getvalue())

        rules_file.write_text('prefix_rule(pattern=["python3", "scripts/lark_mem.py"])\n', encoding="utf-8")
        with patch.object(Path, "home", return_value=fake_home), redirect_stdout(StringIO()) as sync_out2:
            m_sync.sync()
        self.assertNotIn("尚未放行 lark_mem.py", sync_out2.getvalue())

    def test_raw_and_upsert_table_row_and_update_check(self):
        c = client.Cli("p", executable="/usr/local/bin/lark-cli")
        recorded = []
        large_body = "x" * 400
        ok_payload = json.dumps({"ok": True, "data": {"document": {"revision_id": 48, "content": large_body}}})

        def fake_run(cmd, capture_output=True, text=True, cwd=None):
            recorded.append((cmd, cwd))
            return subprocess.CompletedProcess(cmd, 0, stdout=ok_payload, stderr="")

        out_file = self.root / "raw/p1.json"
        with patch.object(client.subprocess, "run", fake_run), redirect_stdout(StringIO()) as out:
            client.run_raw(c, ["--", "docs", "+fetch", "--doc", "obj1", "--detail", "full"], out_path=out_file)
        summary = out.getvalue().strip()
        self.assertIn("saved ", summary)
        self.assertIn("rev=48", summary)
        self.assertEqual(
            recorded[0][0],
            [
                "/usr/local/bin/lark-cli",
                "--profile",
                "p",
                "docs",
                "+fetch",
                "--doc",
                "obj1",
                "--detail",
                "full",
                "--as",
                "user",
            ],
        )

        # check_updates_fail_open never runs git pull (even with force=True); self_update owns git pull.
        fake_repo = self.root / "repo"
        (fake_repo / ".git").mkdir(parents=True)
        git_cmds = []

        def fake_git(cmd, **kwargs):
            git_cmds.append(cmd)
            if "rev-parse" in cmd:
                stdout = "aaa111" if len([c for c in git_cmds if "rev-parse" in c]) == 1 else "bbb222"
                return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with patch.object(client.subprocess, "run", fake_git):
            msgs = client.check_updates_fail_open(
                self.cache_dir, {"current": "1.0.100", "latest": "1.0.105"}, force=True
            )
            self.assertEqual(git_cmds, [])
            self.assertTrue(any("1.0.105" in m for m in msgs))

            with redirect_stdout(StringIO()) as upd_out:
                res = client.self_update(repo_root=fake_repo)
            self.assertTrue(any("pull" in cmd and "--ff-only" in cmd for cmd in git_cmds))
            self.assertEqual(res, {"updated": True, "old_head": "aaa111", "new_head": "bbb222"})
            self.assertIn("aaa111 -> bbb222", upd_out.getvalue())

        # self_update rejects dirty working tree and non-git directories.
        with self.assertRaisesRegex(SystemExit, "不是 Git 仓库"):
            client.self_update(repo_root=self.root / "not_a_repo")
        with (
            patch.object(
                client.subprocess,
                "run",
                return_value=subprocess.CompletedProcess(["git"], 0, stdout=" M README.md\n", stderr=""),
            ),
            self.assertRaisesRegex(SystemExit, "未提交改动"),
        ):
            client.self_update(repo_root=fake_repo)

        # upsert_table_rows preserves colgroup, styles, and existing links.
        sample_xml = (
            '<title id="t">索引</title>'
            '<table id="tbl1"><colgroup><col width="180"/><col width="400"/></colgroup>'
            '<thead><tr><th background-color="light-gray"><p id="p0">项目</p></th>'
            '<th background-color="light-gray"><p id="p1">状态</p></th></tr></thead>'
            '<tbody><tr><td vertical-align="top"><p id="p2">TorchOmni</p></td>'
            '<td vertical-align="top"><p id="p3">旧状态</p></td></tr></tbody></table>'
        )
        written = []

        def tbl_cli(*args, cwd=None):
            if args[:2] == ("docs", "+fetch"):
                return {"document": {"revision_id": 7, "content": sample_xml}}
            written.append((Path(cwd) / "_table.xml").read_text(encoding="utf-8"))
            return {"revision_id": 8, "warnings": []}

        entry = _node("索引", path="索引.md", obj="obj1", rev=7)
        with redirect_stdout(StringIO()):
            documents.upsert_table_rows(
                tbl_cli,
                "tok1",
                entry,
                [("TorchOmni", ['<a href="https://feishu.cn/wiki/x">TorchOmni</a>', "<b>已更新</b> & 正常"])],
                cached_rev=7,
            )
        self.assertIn('<col width="180"', written[0])
        self.assertIn('vertical-align="top"', written[0])
        self.assertIn("<b>已更新</b>", written[0])

    def test_p0_heading_exact_match_draft_binding_empty_payload_table_guard_and_raw_blacklist(self):
        # P0.1: Exact match beats substring; duplicate exact & ambiguous substring abort cleanly.
        blocks = docx_tx.parse_xml_blocks(
            "<h1>实验结果</h1><p>a</p><h2>实验结果分析</h2><p>b</p><h2>性能对比 A</h2><h2>性能对比 B</h2>"
        )
        self.assertEqual(docx_tx.find_heading_index(blocks, "实验结果"), 0)
        self.assertEqual(docx_tx.find_heading_index(blocks, "结果分析"), 2)
        with self.assertRaisesRegex(SystemExit, r"(?s)存在歧义.*性能对比 A.*性能对比 B"):
            docx_tx.find_heading_index(blocks, "性能对比")

        dup_blocks = docx_tx.parse_xml_blocks("<h1>状态</h1><p>1</p><h2>状态</h2><p>2</p>")
        with self.assertRaisesRegex(SystemExit, r"(?s)精确匹配到 2 个同名标题.*\[1\] h1: 状态.*\[2\] h2: 状态"):
            docx_tx.find_heading_index(dup_blocks, "状态")

        # P0.2: Draft header encodes heading safely (including --) and preserves legacy compatibility.
        hdr_dash = docx_tx.build_draft_meta_comment("obj1", 5, "section", heading="阶段 -- 汇总")
        self.assertNotIn("--", hdr_dash[4:-3])
        self.assertEqual(
            docx_tx.parse_draft_meta_comment(hdr_dash),
            {"obj": "obj1", "rev": 5, "scope": "section", "heading": "阶段 -- 汇总"},
        )
        self.assertEqual(
            docx_tx.parse_draft_meta_comment("<!-- feishu-memory:v1 obj=obj1 rev=5 scope=section -->\n"),
            {"obj": "obj1", "rev": 5, "scope": "section"},
        )

        entry = _node("文档", path="文档.md", obj="obj1", rev=5)
        spy_cli = MagicMock(side_effect=AssertionError("must fail before remote fetch"))

        # Cross-document draft rejected even with force_latest=True.
        cross_doc = self.root / "cross_doc.xml"
        cross_doc.write_text(
            "<!-- feishu-memory:v1 obj=obj_OTHER rev=5 scope=section -->\n<h1>节</h1><p>x</p>\n", encoding="utf-8"
        )
        with self.assertRaisesRegex(SystemExit, "拒绝跨文档串写"):
            documents.write_section(spy_cli, "tok1", entry, cross_doc, heading="节", force_latest=True)

        # Scope mismatch: scope=section with --all, and scope=all with --heading.
        sec_hdr = self.root / "sec_hdr.xml"
        sec_hdr.write_text(
            "<!-- feishu-memory:v1 obj=obj1 rev=5 scope=section -->\n<title>文档</title><p>x</p>\n", encoding="utf-8"
        )
        with self.assertRaisesRegex(SystemExit, "拒绝作用域错配"):
            documents.write_section(spy_cli, "tok1", entry, sec_hdr, replace_all=True)

        all_hdr = self.root / "all_hdr.xml"
        all_hdr.write_text(
            "<!-- feishu-memory:v1 obj=obj1 rev=5 scope=all -->\n<h1>节</h1><p>x</p>\n", encoding="utf-8"
        )
        with self.assertRaisesRegex(SystemExit, "拒绝作用域错配"):
            documents.write_section(spy_cli, "tok1", entry, all_hdr, heading="节")

        # Empty payload / title-only / --all without non-empty <title> rejected before fetch.
        for bad_name, content, kw, err_pat in (
            ("empty.xml", "<!-- feishu-memory:v1 obj=obj1 rev=5 scope=section -->\n", {"heading": "节"}, "拒绝清空"),
            ("title_only.xml", "<title>仅标题</title>\n", {"replace_all": True}, "拒绝清空"),
            ("all_no_title.xml", "<h1>节</h1><p>正文</p>\n", {"replace_all": True}, "非空 <title>"),
            ("all_blank_title.xml", "<title>   </title><p>正文</p>\n", {"replace_all": True}, "非空 <title>"),
        ):
            p = self.root / bad_name
            p.write_text(content, encoding="utf-8")
            with self.subTest(case=bad_name), self.assertRaisesRegex(SystemExit, err_pat):
                documents.write_section(spy_cli, "tok1", entry, p, **kw)

        # Cross-section heading mismatch rejected after resolving remote heading.
        cross_sec = self.root / "cross_sec.xml"
        cross_sec.write_text(
            docx_tx.build_draft_meta_comment("obj1", 5, "section", heading="章节甲") + "\n<h1>章节乙</h1><p>x</p>\n",
            encoding="utf-8",
        )
        doc_two = (
            '<title id="t">文档</title><h1 id="h1">章节甲</h1><p id="p1">a</p><h1 id="h2">章节乙</h1><p id="p2">b</p>'
        )
        cli_two = MagicMock(return_value={"document": {"revision_id": 5, "content": doc_two}})
        with self.assertRaisesRegex(SystemExit, "拒绝跨章节串写"):
            documents.write_section(cli_two, "tok1", entry, cross_sec, heading="章节乙", cached_rev=5)
        self.assertEqual(cli_two.call_count, 1)

        # P0.3: upsert_table_rows column width & duplicate key validation.
        tbl_doc = (
            '<title id="t">表页</title><table id="tbl1"><thead><tr><th>键</th><th>值</th></tr></thead>'
            "<tbody><tr><td><p>k0</p></td><td><p>v0</p></td></tr></tbody></table>"
        )
        cli_tbl = MagicMock(return_value={"document": {"revision_id": 5, "content": tbl_doc}})
        with self.assertRaisesRegex(SystemExit, "期望 2 列，实际传入 3 列"):
            documents.upsert_table_rows(cli_tbl, "tok1", entry, [("k1", ["k1", "v1", "extra"])], cached_rev=5)
        with self.assertRaisesRegex(SystemExit, "重复行键「k1」"):
            documents.upsert_table_rows(
                cli_tbl, "tok1", entry, [("k1", ["k1", "v1"]), (" k1 ", ["k1", "v2"])], cached_rev=5
            )
        self.assertEqual(cli_tbl.call_count, 2)

        # P0.7: raw minimal high-risk blacklist blocks deletes & permission writes, allows routine writes & reads.
        for blocked in (
            ["drive", "files", "delete", "--file-token", "f1"],
            ["drive", "+delete", "--token", "f1"],
            ["drive", "remove", "--token", "f1"],
            ["wiki", "nodes", "delete", "--node-token", "n1"],
            ["wiki", "+node-delete", "--node-token", "n1"],
            ["docs", "delete", "--doc", "d1"],
            ["--as", "user", "drive", "files", "delete", "--file-token", "f1"],
            ["--verbose", "drive", "files", "delete", "--file-token", "f1"],
            ["drive", "permissions", "create", "--token", "f1"],
            ["drive", "permission", "member", "add", "--token", "f1"],
            ["drive", "permissions", "public", "patch", "--token", "f1"],
            ["drive", "+permission", "update", "--token", "f1"],
            ["drive", "+permission-update", "--token", "f1"],
            ["drive", "permission", "member", "transfer", "--token", "f1"],
            ["wiki", "space", "member", "delete", "--space-id", "sp"],
            ["drive", "share", "update", "--token", "f1"],
        ):
            with self.subTest(blocked=blocked), self.assertRaisesRegex(SystemExit, "直接调用 lark-cli"):
                client.check_raw_command(blocked)

        for allowed in (
            ["docs", "+update", "--doc", "d1", "--content", "delete permission member"],
            ["docs", "+media-insert", "--doc", "d1"],
            ["whiteboard", "+update", "--whiteboard-token", "wb1", "--dsl", "delete permission"],
            ["wiki", "+node-create", "--space-id", "sp", "--title", "delete guide"],
            ["wiki", "+move", "--node-token", "n1"],
            ["drive", "+update-title", "--token", "f1", "--title", "share permission notes"],
            ["drive", "+upload", "--file", "/tmp/a.md"],
            ["sheets", "+update", "--spreadsheet-token", "s1"],
            ["base", "records", "create", "--app-token", "b1"],
            ["bitable", "records", "delete", "--app-token", "b1"],
            ["slides", "+update", "--presentation-id", "sl1"],
            ["drive", "permissions", "get", "--token", "f1"],
            ["drive", "permissions", "list", "--token", "f1"],
            ["wiki", "space", "member", "list", "--space-id", "sp"],
            ["docs", "+fetch", "--doc", "d1"],
        ):
            with self.subTest(allowed=allowed):
                self.assertEqual(client.check_raw_command(allowed), allowed)

        # P1.4: manifest.json space_id stamped on _commit and mismatched space_id rejected.
        sp_cache = self.root / "space_guard"
        c1 = _make_cache(
            sp_cache, config={"wiki": {"space_id": "space_A", "url": "https://feishu.cn/wiki/r"}, "profile": "p"}
        )
        c1._commit({"tok1": _node("A", obj="oa", cmod="1", rev=1)}, fetched={"tok1": (1, "body\n")})
        saved_manifest = json.loads((sp_cache / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(saved_manifest["space_id"], "space_A")
        with self.assertRaisesRegex(SystemExit, "拒绝跨空间混用同一缓存目录"):
            _make_cache(
                sp_cache, config={"wiki": {"space_id": "space_B", "url": "https://feishu.cn/wiki/r"}, "profile": "p"}
            )

    def test_stage3_boundary_fixes_substantive_heading_raw_self_update_locate_and_legacy_manifest(self):
        entry = _node("报告", path="报告.md", obj="obj1", rev=5)
        spy_cli = MagicMock(side_effect=AssertionError("must fail before remote fetch"))

        # 1) Empty / whitespace-only / heading-only payloads cannot wipe document or section body.
        for bad_name, content, kw in (
            ("all_empty_p.xml", "<title>源</title><p/>\n", {"replace_all": True}),
            ("all_blank_p.xml", "<title>源</title><p>   </p>\n", {"replace_all": True}),
            ("all_heading_only.xml", "<title>源</title><h1>仅标题</h1>\n", {"replace_all": True}),
            ("sec_blank_only.xml", "<p>   </p>\n", {"heading": "结论"}),
            ("sec_blank_h1.xml", "<h1>   </h1>\n", {"heading": "结论"}),
        ):
            p = self.root / bad_name
            p.write_text(content, encoding="utf-8")
            with self.subTest(pre_fetch=bad_name), self.assertRaisesRegex(SystemExit, "拒绝清空"):
                documents.write_section(spy_cli, "tok1", entry, p, **kw)

        rich_doc = (
            '<title id="t">报告</title>'
            '<h1 id="h1">初步结论</h1><p id="p1">草稿</p>'
            '<h1 id="h2">结论</h1><p id="p2">定稿</p><p id="p3">补充</p>'
            '<h1 id="h3">空节</h1>'
        )
        updates = []

        def section_cli(*args, cwd=None):
            if args[:2] == ("docs", "+fetch"):
                return {"document": {"revision_id": 5, "content": rich_doc}}
            updates.append(args)
            return {"revision_id": 6, "warnings": []}

        # Section with body (len > 1) rejects heading-only / heading+blank / heading+subheading payloads.
        for bad_name, content in (
            ("wipe_h1_only.xml", "<h1>结论</h1>\n"),
            ("wipe_h1_blank.xml", "<h1>结论</h1><p>   </p>\n"),
            ("wipe_h1_h2_only.xml", "<h1>结论</h1><h2>空子节</h2>\n"),
        ):
            p = self.root / bad_name
            p.write_text(content, encoding="utf-8")
            updates.clear()
            with self.subTest(wipe=bad_name), self.assertRaisesRegex(SystemExit, "拒绝清空章节正文"):
                documents.write_section(section_cli, "tok1", entry, p, heading="结论", cached_rev=5)
            self.assertEqual(len(updates), 0)

        # Substantive non-text structures (hr/img/table/mermaid) and heading-only rename on empty section succeed.
        for ok_name, content, kw in (
            ("ok_hr.xml", "<h1>结论</h1><hr/>\n", {"heading": "结论"}),
            ("ok_img.xml", '<h1>结论</h1><img token="img1"/>\n', {"heading": "结论"}),
            (
                "ok_table.xml",
                "<h1>结论</h1><table><tbody><tr><td><p></p></td></tr></tbody></table>\n",
                {"heading": "结论"},
            ),
            (
                "ok_mermaid.xml",
                '<h1>结论</h1><whiteboard type="mermaid">graph TD; A-->B</whiteboard>\n',
                {"heading": "结论"},
            ),
            ("ok_all_img.xml", '<title>报告</title><img token="img1"/>\n', {"replace_all": True}),
            ("ok_empty_sec_rename.xml", "<h1>改名空节</h1>\n", {"heading": "空节"}),
        ):
            p = self.root / ok_name
            p.write_text(content, encoding="utf-8")
            updates.clear()
            with self.subTest(ok=ok_name), redirect_stdout(StringIO()):
                documents.write_section(section_cli, "tok1", entry, p, cached_rev=5, **kw)
            self.assertEqual(len(updates), 1)

        # 2) Draft header meta_heading must strictly equal resolved full heading (reject substring fallback mismatch).
        only_prelim_doc = '<title id="t">报告</title><h1 id="h1">初步结论</h1><p id="p1">旧草稿</p>'
        prelim_updates = []

        def prelim_cli(*args, cwd=None):
            if args[:2] == ("docs", "+fetch"):
                return {"document": {"revision_id": 5, "content": only_prelim_doc}}
            prelim_updates.append(args)
            return {"revision_id": 6, "warnings": []}

        stale_draft = self.root / "stale_concl.xml"
        stale_draft.write_text(
            docx_tx.build_draft_meta_comment("obj1", 5, "section", heading="结论") + "\n<h1>结论</h1><p>误写</p>\n",
            encoding="utf-8",
        )
        with self.assertRaisesRegex(SystemExit, "拒绝跨章节串写"):
            documents.write_section(prelim_cli, "tok1", entry, stale_draft, heading="结论", cached_rev=5)
        self.assertEqual(len(prelim_updates), 0)

        matched_draft = self.root / "matched_prelim.xml"
        matched_draft.write_text(
            docx_tx.build_draft_meta_comment("obj1", 5, "section", heading="初步结论")
            + "\n<h1>初步结论</h1><p>正常更新</p>\n",
            encoding="utf-8",
        )
        with redirect_stdout(StringIO()):
            documents.write_section(prelim_cli, "tok1", entry, matched_draft, heading="结论", cached_rev=5)
        self.assertEqual(len(prelim_updates), 1)

        # 3) raw blacklist blocks --delete-remote, api DELETE, and non-GET api permission/member/public writes.
        for blocked in (
            ["drive", "+push", "--local", "/tmp/dir", "--delete-remote"],
            ["drive", "+push", "--delete-remote=true"],
            ["--as", "user", "drive", "+push", "--delete-remote"],
            ["api", "DELETE", "/open-apis/drive/v1/files/f1"],
            ["api", "delete", "/open-apis/drive/v1/files/f1"],
            ["--verbose", "api", "DELETE", "/open-apis/drive/v1/files/f1"],
            ["api", "-X", "DELETE", "/open-apis/drive/v1/files/f1"],
            ["api", "--method", "DELETE", "/open-apis/drive/v1/files/f1"],
            ["api", "--method=delete", "/open-apis/drive/v1/files/f1"],
            ["api", "/open-apis/drive/v1/files/f1", "-XDELETE"],
            ["api", "POST", "/open-apis/drive/v1/permissions/f1/members", "--data", "{}"],
            ["api", "PATCH", "/open-apis/drive/v1/permissions/f1/public"],
            ["api", "PUT", "/open-apis/wiki/v2/spaces/sp/members/m1"],
            ["api", "-X", "POST", "/open-apis/drive/v1/permission/member/create"],
        ):
            with self.subTest(blocked_raw=blocked), self.assertRaisesRegex(SystemExit, "直接调用 lark-cli"):
                client.check_raw_command(blocked)

        # batch raw also enforces the same blacklist in dry-run.
        m_batch = _make_cache(self.root / "batch_raw_guard")
        for b_args in (
            ["drive", "+push", "--delete-remote"],
            ["api", "DELETE", "/open-apis/drive/v1/files/f1"],
            ["api", "PATCH", "/open-apis/drive/v1/permissions/f1/public"],
        ):
            spec_p = self.root / "bad_raw_batch.json"
            spec_p.write_text(json.dumps([{"op": "raw", "args": b_args}]), encoding="utf-8")
            with self.subTest(batch_blocked=b_args), self.assertRaisesRegex(SystemExit, "直接调用 lark-cli"):
                batch.execute_batch(m_batch, MagicMock(), spec_p, dry_run=True)

        for allowed in (
            ["drive", "+push", "--local", "/tmp/dir"],
            ["api", "GET", "/open-apis/drive/v1/permissions/f1/members"],
            ["api", "GET", "/open-apis/drive/v1/permissions/f1/public"],
            ["api", "--method", "GET", "/open-apis/drive/v1/files/f1"],
            ["api", "POST", "/open-apis/docx/v1/documents/d1/blocks", "--data", '{"text":"permissions"}'],
            ["docs", "+update", "--doc", "d1"],
            ["whiteboard", "+update", "--whiteboard-token", "wb1"],
        ):
            with self.subTest(allowed_raw=allowed):
                self.assertEqual(client.check_raw_command(allowed), allowed)

        # 4) self-update must be argv[0] (reject leading global options like --mirror with exit code 2).
        with (
            patch.object(cli, "self_update", side_effect=AssertionError("self_update must not run")),
            redirect_stderr(StringIO()) as err,
            self.assertRaises(SystemExit) as ctx,
        ):
            cli.main(["--mirror", "/tmp/m", "self-update"])
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn("python3 scripts/lark_mem.py self-update", err.getvalue())

        with (
            patch.object(cli, "self_update", side_effect=AssertionError("self_update must not run")),
            redirect_stderr(StringIO()),
            self.assertRaises(SystemExit) as ctx,
        ):
            cli.main(["--mirror=/tmp/m", "self-update"])
        self.assertEqual(ctx.exception.code, 2)

        with patch.object(cli, "self_update", return_value={"updated": False}) as mock_su:
            self.assertEqual(cli.main(["self-update"]), 0)
        mock_su.assert_called_once()

        # 5) locate prioritizes exact heading match over earlier substring heading, matching dump/write-section.
        with redirect_stdout(StringIO()) as loc_exact_out:
            loc_exact = documents.locate(section_cli, "tok1", entry, "结论", cached_rev=5)
        self.assertEqual(loc_exact, {"revision_id": 5, "mode": "section", "blocks": 3})
        self.assertIn("section h1 结论", loc_exact_out.getvalue())
        self.assertIn("range h2 … p3 (3 blocks)", loc_exact_out.getvalue())
        self.assertNotIn("section h1 初步结论", loc_exact_out.getvalue())

        with redirect_stdout(StringIO()) as loc_sub_out:
            loc_sub = documents.locate(section_cli, "tok1", entry, "初步", cached_rev=5)
        self.assertEqual(loc_sub, {"revision_id": 5, "mode": "section", "blocks": 2})
        self.assertIn("section h1 初步结论", loc_sub_out.getvalue())

        # Ambiguous substring or duplicate exact headings in locate must reject instead of returning first range.
        dup_doc_xml = '<title>测试</title><h1 id="h1">结论</h1><p id="p1">一</p><h1 id="h2">结论</h1><p id="p2">二</p>'
        dup_cli = lambda *a: {"document": {"revision_id": 5, "content": dup_doc_xml}}  # noqa: E731
        with redirect_stdout(StringIO()), self.assertRaises(SystemExit) as dup_loc_ctx:
            documents.locate(dup_cli, "tok1", entry, "结论", cached_rev=5)
        self.assertIn("目标标题不唯一", str(dup_loc_ctx.exception))

        ambig_doc_xml = (
            '<title>测试</title><h1 id="h1">初步结论</h1><p id="p1">一</p><h1 id="h2">最终结论</h1><p id="p2">二</p>'
        )
        ambig_cli = lambda *a: {"document": {"revision_id": 5, "content": ambig_doc_xml}}  # noqa: E731
        with redirect_stdout(StringIO()), self.assertRaises(SystemExit) as ambig_loc_ctx:
            documents.locate(ambig_cli, "tok1", entry, "结论", cached_rev=5)
        self.assertIn("目标标题存在歧义", str(ambig_loc_ctx.exception))

        # 6) Legacy manifest.json without space_id requires root_node or core.wiki_node match when nodes non-empty.
        legacy_dir = self.root / "legacy_manifest"
        legacy_dir.mkdir()
        legacy_nodes = {
            "root_A": _node("首页", path="首页.md", obj="o_root", rev=1),
            "core_A": _node("核心", path="核心.md", obj="o_core", rev=1),
        }
        storage.atomic_write_text(legacy_dir / "manifest.json", json.dumps({"nodes": legacy_nodes}))

        cfg_root_ok = {
            "wiki": {"space_id": "space_A", "root_node": "root_A", "url": "https://feishu.cn/wiki/root_A"},
            "profile": "p",
        }
        self.assertEqual(_make_cache(legacy_dir, config=cfg_root_ok).manifest["nodes"].keys(), legacy_nodes.keys())

        cfg_core_ok = {
            "wiki": {"space_id": "space_A", "url": "https://feishu.cn/wiki/root_A"},
            "core": {"wiki_node": "core_A"},
            "profile": "p",
        }
        self.assertEqual(_make_cache(legacy_dir, config=cfg_core_ok).manifest["nodes"].keys(), legacy_nodes.keys())

        cfg_other_space = {
            "wiki": {"space_id": "space_B", "root_node": "root_B", "url": "https://feishu.cn/wiki/root_B"},
            "core": {"wiki_node": "core_B"},
            "profile": "p",
        }
        with self.assertRaisesRegex(SystemExit, "拒绝跨空间复用未标记的旧镜像缓存"):
            _make_cache(legacy_dir, config=cfg_other_space)

        cfg_no_anchors = {
            "wiki": {"space_id": "space_B", "url": "https://feishu.cn/wiki/r"},
            "profile": "p",
        }
        with self.assertRaisesRegex(SystemExit, "拒绝跨空间复用未标记的旧镜像缓存"):
            _make_cache(legacy_dir, config=cfg_no_anchors)

        empty_legacy = self.root / "empty_legacy"
        empty_legacy.mkdir()
        storage.atomic_write_text(empty_legacy / "manifest.json", json.dumps({"nodes": {}}))
        self.assertEqual(_make_cache(empty_legacy, config=cfg_no_anchors).manifest["nodes"], {})

    def test_write_section_revision_check_trailing_list_id_locate_and_html5_fallback(self):
        # Trailing list item sibling ID & optimistic revision checks
        entry = _node("协议", path="协议.md", obj="obj1", rev=3)
        doc_xml = (
            '<title id="t">协议</title>'
            '<h1 id="h1">第一部分</h1><p id="p1">正文</p>'
            '<ol><li id="li1">条目一</li><li id="li2">条目二</li></ol>'
            '<h1 id="h2">第二部分</h1><p id="p2">末尾</p>'
        )
        captured = []

        def fake_cli(*args, cwd=None):
            captured.append(args)
            if args[:2] == ("docs", "+fetch"):
                return {"document": {"revision_id": 3, "content": doc_xml}}
            return {"revision_id": 4, "warnings": []}

        sec_file = self.root / "sec.xml"
        sec_file.write_text("<h1>第一部分</h1><p>更新后</p>", encoding="utf-8")
        with self.assertRaisesRegex(SystemExit, "本地缓存基准 2"):
            documents.write_section(fake_cli, "tok1", entry, sec_file, heading="第一部分", cached_rev=2)
        with self.assertRaisesRegex(SystemExit, "预期基准 9"):
            documents.write_section(fake_cli, "tok1", entry, sec_file, heading="第一部分", expected_rev=9)

        captured.clear()
        with redirect_stdout(StringIO()):
            documents.write_section(fake_cli, "tok1", entry, sec_file, heading="第一部分", cached_rev=3)
        update_call = next(c for c in captured if c[:2] == ("docs", "+update"))
        self.assertEqual(update_call[update_call.index("--start-block-id") + 1], "h1")
        self.assertEqual(update_call[update_call.index("--end-block-id") + 1], "li2")

        # locate prints revision & range
        with redirect_stdout(StringIO()) as loc_out:
            loc_res = documents.locate(fake_cli, "tok1", entry, "第一部分", cached_rev=3)
        self.assertEqual(loc_res["mode"], "section")
        self.assertIn("revision 3", loc_out.getvalue())

        # cache.fetch() falls back to XML when markdown fetch hits upstream html5-block reference_map error
        m = _make_cache(self.cache_dir)

        def html5_fallback_cli(*args, cwd=None):
            if "--doc-format" in args:
                sys.exit("lark-cli docs +fetch: document.reference_map is required for fetched html5-block content")
            return {"document": {"revision_id": 8, "content": "<title>OK</title><p>fallback</p>"}}

        m.cli = html5_fallback_cli
        rev, body = m.fetch("obj_h5")
        self.assertEqual(rev, 8)
        self.assertIn("fallback", body)

    def test_write_section_draft_header_autobinds_revision_and_upsert_checks(self):
        # Draft meta comment rev=4 auto-binds expected_rev when cached_rev=3 and --revision-id is omitted.
        entry = _node("协议", path="协议.md", obj="obj1", rev=3)
        draft = self.root / "draft_rev4.xml"
        draft.write_text(
            "<!-- feishu-memory:v1 obj=obj1 rev=4 scope=all -->\n<title>协议</title><h1>节</h1><p>更新</p>\n",
            encoding="utf-8",
        )
        doc_xml = (
            '<title id="t">协议</title><h1 id="h1">节</h1><p id="p1">旧</p>'
            '<table id="tbl"><tbody><tr><td><p id="p2">k</p></td></tr></tbody></table>'
        )
        cli_r4 = MagicMock(side_effect=[{"document": {"revision_id": 4, "content": doc_xml}}, {"revision_id": 5}])
        with redirect_stdout(StringIO()):
            rec = documents.write_section(cli_r4, "tok1", entry, draft, replace_all=True, cached_rev=3)
        self.assertEqual((rec["base_revision"], rec["revision_id"]), (4, 5))

        cli_r5 = MagicMock(return_value={"document": {"revision_id": 5, "content": doc_xml}})
        with self.assertRaisesRegex(SystemExit, "预期基准 4"):
            documents.write_section(cli_r5, "tok1", entry, draft, replace_all=True, cached_rev=3)
        self.assertEqual(cli_r5.call_count, 1)

        # upsert_table_rows draft base validation (cached_rev, expected_rev, force_latest).
        cli_rev = MagicMock(return_value={"document": {"revision_id": 5, "content": doc_xml}})
        with self.assertRaisesRegex(SystemExit, "本地缓存基准 3"):
            documents.upsert_table_rows(cli_rev, "tok1", entry, [("k", ["k2"])], cached_rev=3)
        with self.assertRaisesRegex(SystemExit, "预期基准 4"):
            documents.upsert_table_rows(
                cli_rev, "tok1", entry, [("k", ["k2"])], expected_rev=4, cached_rev=3, force_latest=True
            )
        self.assertEqual(cli_rev.call_count, 2)
        cli_ok = MagicMock(side_effect=[{"document": {"revision_id": 5, "content": doc_xml}}, {"revision_id": 6}])
        with redirect_stdout(StringIO()):
            documents.upsert_table_rows(cli_ok, "tok1", entry, [("k", ["k2"])], expected_rev=5, cached_rev=3)
        self.assertEqual(cli_ok.call_count, 2)
        cli_force = MagicMock(side_effect=[{"document": {"revision_id": 5, "content": doc_xml}}, {"revision_id": 6}])
        with redirect_stdout(StringIO()):
            documents.upsert_table_rows(cli_force, "tok1", entry, [("k", ["k2"])], cached_rev=3, force_latest=True)
        self.assertEqual(cli_force.call_count, 2)

        # upsert_table_rows aborts before rebuilding a table containing protected <sheet> resources.
        sheet_xml = (
            '<title id="t">索引</title><table id="tbl1"><tbody><tr><td><p>现有行</p></td>'
            '<td><sheet id="sheet1" token="book1" sheet-id="s1"/></td></tr></tbody></table>'
        )
        cli_sheet = MagicMock(return_value={"document": {"revision_id": 7, "content": sheet_xml}})
        with self.assertRaisesRegex(SystemExit, "<sheet>.*精确局部编辑"):
            documents.upsert_table_rows(cli_sheet, "tok1", entry, [("新行", ["新行", "内容"])], cached_rev=7)
        self.assertEqual(cli_sheet.call_count, 1)

    def test_raw_subcommand_auth_error_and_subprocess_cli(self):
        c = client.Cli("p", executable="/usr/local/bin/lark-cli")
        recorded = []

        def fake_auth(cmd, capture_output=True, text=True, cwd=None):
            recorded.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout='{"ok": true, "data": {"authed": true}}', stderr="")

        with patch.object(client.subprocess, "run", fake_auth), redirect_stdout(StringIO()):
            client.run_raw(c, ["auth", "status"])
            client.run_raw(c, ["docs", "+search", "--query", "abc"], no_user=True)
        self.assertEqual(recorded[0], ["/usr/local/bin/lark-cli", "--profile", "p", "auth", "status"])
        self.assertEqual(
            recorded[1], ["/usr/local/bin/lark-cli", "--profile", "p", "docs", "+search", "--query", "abc"]
        )

        err_file = self.root / "raw/err.json"

        def fake_err(cmd, capture_output=True, text=True, cwd=None):
            return subprocess.CompletedProcess(
                cmd, 1, stdout='{"ok": false, "error": {"message": "forbidden"}}', stderr=""
            )

        with patch.object(client.subprocess, "run", fake_err), self.assertRaisesRegex(SystemExit, "forbidden"):
            client.run_raw(c, ["docs", "+fetch", "--doc", "bad"], out_path=err_file)
        self.assertIn("forbidden", err_file.read_text(encoding="utf-8"))

        stub_dir = self.root / "bin"
        stub_dir.mkdir()
        stub_cli = stub_dir / "lark-cli"
        stub_cli.write_text(
            f"#!{sys.executable}\n"
            "import json, sys\n"
            'print(json.dumps({"ok": True, "data": {"document": {"revision_id": 77}, "argv": sys.argv[1:]}}))\n',
            encoding="utf-8",
        )
        stub_cli.chmod(0o755)
        cfg_file = self.root / "cfg.json"
        cfg_file.write_text(json.dumps(MIRROR_CONFIG), encoding="utf-8")
        cli_out_file = self.root / "raw/subproc.json"
        env = dict(os.environ, PATH=f"{stub_dir}:{os.environ.get('PATH', '')}", FEISHU_MEMORY_CONFIG=str(cfg_file))
        env.pop("FEISHU_LARK_CLI", None)
        sub_res = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS_DIR / "lark_mem.py"),
                "--mirror",
                str(self.cache_dir),
                "raw",
                "--out",
                str(cli_out_file),
                "--",
                "docs",
                "+fetch",
                "--doc",
                "obj1",
                "--detail",
                "full",
                "--output-type",
                "json",
            ],
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertIn("rev=77", sub_res.stdout)
        parsed = json.loads(cli_out_file.read_text(encoding="utf-8"))
        self.assertEqual(
            parsed["data"]["argv"],
            [
                "--profile",
                "p",
                "docs",
                "+fetch",
                "--doc",
                "obj1",
                "--detail",
                "full",
                "--output-type",
                "json",
                "--as",
                "user",
            ],
        )


class BatchContractsAndDryRunChecks(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cache_dir = self.root / "cache"

    def test_strict_batch_validation_rejects_string_booleans_mutex_unknown_and_runs_before_step_1(self):
        m = _make_cache(self.cache_dir)
        m.manifest["nodes"] = {"tokA": _node("PageA", path="PageA.md", obj="objA", rev=2)}
        cli_spy = MagicMock(side_effect=AssertionError("CLI must never be called when static validation fails"))
        m.cli = cli_spy

        sec_xml = self.root / "sec.xml"
        sec_xml.write_text("<h1>S1</h1><p>ok</p>", encoding="utf-8")
        bad_spec = self.root / "bad_spec.json"

        cases = [
            # String booleans on every boolean field must exit code 2 and name field + boolean + value.
            (
                [{"op": "write-section", "doc": "PageA", "heading": "S1", "xml_file": str(sec_xml), "all": "false"}],
                ("all", "boolean", "'false'"),
            ),
            (
                [
                    {
                        "op": "write-section",
                        "doc": "PageA",
                        "heading": "S1",
                        "xml_file": str(sec_xml),
                        "allow_resource_drop": "true",
                    }
                ],
                ("allow_resource_drop", "boolean", "'true'"),
            ),
            (
                [{"op": "dump-section", "doc": "PageA", "heading": "S1", "out": "/tmp/a.xml", "keep_ids": "false"}],
                ("keep_ids", "boolean", "'false'"),
            ),
            (
                [{"op": "dump-section", "doc": "PageA", "heading": "S1", "out": "/tmp/a.xml", "wire_format": "true"}],
                ("wire_format", "boolean", "'true'"),
            ),
            ([{"op": "pull", "summary": "false"}], ("summary", "boolean", "'false'")),
            ([{"op": "raw", "args": ["auth", "status"], "no_user": "false"}], ("no_user", "boolean", "'false'")),
            ([{"op": "lint", "xml_files": [str(sec_xml)], "strict": "false"}], ("strict", "boolean", "'false'")),
            # heading + all=True mutual exclusion.
            (
                [{"op": "write-section", "doc": "PageA", "heading": "S1", "all": True, "xml_file": str(sec_xml)}],
                ("heading", "all=true", "互斥"),
            ),
            (
                [{"op": "dump-section", "doc": "PageA", "heading": "S1", "all": True, "out": "/tmp/a.xml"}],
                ("heading", "all=true", "互斥"),
            ),
            # Unknown field and pre-execution check (step 1 valid, step 2 invalid -> step 1 NEVER runs!).
            (
                [
                    {"op": "dump-section", "doc": "PageA", "heading": "S1", "out": "/tmp/a.xml"},
                    {"op": "raw", "args": ["auth", "status"], "bogus_field": 123},
                ],
                ("第 2 项", "未知字段", "bogus_field"),
            ),
            ([{"op": "unknown-op"}], ("不支持的 batch op",)),
            ([{"op": "upsert-table-row", "doc": "PageA", "key": "k", "cells": []}], ("cells", "非空数组")),
            ([{"op": "raw", "args": []}], ("args", "非空数组")),
            ([{"op": "lint", "xml_files": []}], ("xml_files", "非空数组")),
        ]
        for ops_list, expected_frags in cases:
            bad_spec.write_text(json.dumps({"ops": ops_list}), encoding="utf-8")
            with self.subTest(ops=ops_list), redirect_stderr(StringIO()) as err, self.assertRaises(SystemExit) as ctx:
                batch.execute_batch(m, cli_spy, bad_spec)
            self.assertEqual(ctx.exception.code, 2)
            for frag in expected_frags:
                self.assertIn(frag, err.getvalue())
            cli_spy.assert_not_called()

    def test_batch_dry_run_zero_disk_and_remote_side_effects_with_table_coalescing(self):
        m = _make_cache(self.cache_dir)
        m.manifest["nodes"] = {
            "tokA": _node("PageA", path="PageA.md", obj="objA", rev=5),
            "tokB": _node("PageB", path="PageB.md", obj="objB", rev=7),
        }
        fetch_counts = {"objA": 0, "objB": 0}
        doc_a = '<title id="tA">PageA</title><h1 id="h1">S1</h1><p id="p1">旧文</p>'
        doc_b = (
            '<title id="tB">PageB</title><h1 id="hb">表</h1>'
            '<table id="tblB"><tbody><tr><td><p>k0</p></td><td><p>v0</p></td></tr></tbody></table>'
        )

        def dry_cli(*args, cwd=None):
            if args[:2] == ("docs", "+fetch"):
                doc_id = args[args.index("--doc") + 1]
                fetch_counts[doc_id] += 1
                return {
                    "document": {
                        "revision_id": 5 if doc_id == "objA" else 7,
                        "content": doc_a if doc_id == "objA" else doc_b,
                    }
                }
            raise AssertionError(f"unexpected remote write in dry-run: {args}")

        m.cli = dry_cli
        m.refresh_tokens = MagicMock(side_effect=AssertionError("refresh_tokens must not run in dry-run"))

        dump_out = self.root / "never_created.xml"
        existing_dump_out = self.root / "keep_dump_sentinel.xml"
        existing_dump_out.write_text("SENTINEL_KEEP", encoding="utf-8")
        existing_raw_out = self.root / "keep_untouched.json"
        existing_raw_out.write_text("SENTINEL_KEEP", encoding="utf-8")

        spec = self.root / "dry_ops.json"
        spec.write_text(
            json.dumps(
                {
                    "ops": [
                        {"op": "dump-section", "doc": "PageA", "heading": "S1", "out": str(dump_out)},
                        {"op": "dump-section", "doc": "PageA", "heading": "S1", "out": str(existing_dump_out)},
                        {"op": "lint", "xml_files": [str(dump_out)], "doc": "PageA"},
                        {"op": "write-section", "doc": "PageA", "heading": "S1", "xml_file": str(dump_out)},
                        {"op": "upsert-table-row", "doc": "PageB", "heading": "表", "key": "k1", "cells": ["k1", "v1"]},
                        {"op": "upsert-table-row", "doc": "PageB", "heading": "表", "key": "k2", "cells": ["k2", "v2"]},
                        {"op": "pull", "docs": ["PageA"], "summary": True},
                        {"op": "raw", "args": ["docs", "+fetch", "--doc", "objA"], "out": str(existing_raw_out)},
                    ]
                }
            ),
            encoding="utf-8",
        )
        with redirect_stdout(StringIO()) as out:
            batch.execute_batch(m, dry_cli, spec, dry_run=True)

        text = out.getvalue()
        self.assertFalse(dump_out.exists(), "dump-section must not write disk in --dry-run")
        self.assertEqual(existing_dump_out.read_text(encoding="utf-8"), "SENTINEL_KEEP")
        self.assertEqual(existing_raw_out.read_text(encoding="utf-8"), "SENTINEL_KEEP")
        self.assertIn("[validated] dump-section PageA.md ->", text)
        self.assertIn("(not written in dry-run)", text)
        self.assertIn("[planned: depends on dry-run dump output] lint", text)
        self.assertIn("[planned: depends on dry-run dump output] write-section", text)
        self.assertIn("[planned] pull", text)
        self.assertIn("[planned] raw docs +fetch --doc objA", text)
        self.assertIn("ops=[追加行:k1, 追加行:k2]", text)
        # Coalescing in dry-run fetches PageB only once for both consecutive upserts!
        self.assertEqual(fetch_counts["objB"], 1)
        self.assertIn("batch dry-run complete: 8 ops", text)

    def test_batch_coalescing_revision_chaining_midfailure_and_lock_warning(self):
        m = _make_cache(self.cache_dir)
        m.manifest["nodes"] = {
            "tokA": _node("PageA", path="PageA.md", obj="objA", mod="10", cmod="10", rev=2),
            "tokB": _node("PageB", path="PageB.md", obj="objB", mod="20", cmod="20", rev=7),
        }
        state = {
            "objA": {
                "rev": 2,
                "xml": '<title id="tA">PageA</title><h1 id="h1">S1</h1><p id="p1">a</p><h1 id="h2">S2</h1><p id="p2">b</p>',
            },
            "objB": {
                "rev": 7,
                "xml": (
                    '<title id="tB">PageB</title><h1 id="hb">表</h1>'
                    '<table id="tblB"><tbody><tr><td><p>k0</p></td><td><p>v0</p></td></tr></tbody></table>'
                ),
            },
        }
        fetch_counts = {"objA": 0, "objB": 0}
        update_revs = []

        def fake_cli(*args, cwd=None):
            if args[:2] == ("docs", "+fetch"):
                doc_id = args[args.index("--doc") + 1]
                fetch_counts[doc_id] += 1
                return {"document": {"revision_id": state[doc_id]["rev"], "content": state[doc_id]["xml"]}}
            if args[:2] == ("docs", "+update"):
                doc_id = args[args.index("--doc") + 1]
                rev_arg = int(args[args.index("--revision-id") + 1])
                update_revs.append((doc_id, rev_arg))
                state[doc_id]["rev"] += 1
                return {"revision_id": state[doc_id]["rev"], "warnings": []}
            return {}

        m.cli = fake_cli
        m.refresh_tokens = MagicMock(return_value=True)

        s1 = self.root / "s1.xml"
        s2 = self.root / "s2.xml"
        s1.write_text("<h1>S1</h1><p>updated 1</p>", encoding="utf-8")
        s2.write_text("<h1>S2</h1><p>updated 2</p>", encoding="utf-8")

        spec = self.root / "coalesce_chain.json"
        spec.write_text(
            json.dumps(
                {
                    "ops": [
                        {"op": "write-section", "doc": "PageA", "heading": "S1", "xml_file": str(s1)},
                        {"op": "write-section", "doc": "PageA", "heading": "S2", "xml_file": str(s2)},
                        {"op": "upsert-table-row", "doc": "PageB", "heading": "表", "key": "k1", "cells": ["k1", "v1"]},
                        {"op": "upsert-table-row", "doc": "PageB", "heading": "表", "key": "k2", "cells": ["k2", "v2"]},
                        {"op": "upsert-table-row", "doc": "PageB", "heading": "表", "key": "k3", "cells": ["k3", "v3"]},
                    ]
                }
            ),
            encoding="utf-8",
        )
        with redirect_stdout(StringIO()) as out:
            batch.execute_batch(m, fake_cli, spec)
        self.assertIn("表格合并更新 3 行完成", out.getvalue())
        self.assertEqual(fetch_counts["objB"], 1)
        self.assertEqual([r for d, r in update_revs if d == "objB"], [7])
        self.assertEqual([r for d, r in update_revs if d == "objA"], [2, 3])
        m.refresh_tokens.assert_called_once_with(["tokA", "tokB"])

        # When refresh_tokens returns False (lock contention), batch warns explicitly instead of silently succeeding.
        state["objA"]["rev"] = 2
        m.refresh_tokens = MagicMock(return_value=False)
        one_spec = self.root / "one_write.json"
        one_spec.write_text(
            json.dumps([{"op": "write-section", "doc": "PageA", "heading": "S1", "xml_file": str(s1)}]),
            encoding="utf-8",
        )
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()) as err:
            batch.execute_batch(m, fake_cli, one_spec)
        self.assertIn("本地缓存未刷新（未取得缓存锁）", err.getvalue())
        self.assertIn("lark_mem.py pull --doc tokA", err.getvalue())

        # Mid-batch concurrent external write aborts and flushes committed tokA.
        state["objA"]["rev"] = 10
        m.manifest["nodes"]["tokA"]["revision"] = 10
        m.refresh_tokens = MagicMock(return_value=True)

        def drift_cli(*args, cwd=None):
            if args[:2] == ("docs", "+fetch"):
                return {"document": {"revision_id": state["objA"]["rev"], "content": state["objA"]["xml"]}}
            if args[:2] == ("docs", "+update"):
                state["objA"]["rev"] = 12
                return {"revision_id": 11, "warnings": []}
            return {}

        fail_spec = self.root / "fail_chain.json"
        fail_spec.write_text(
            json.dumps(
                {
                    "ops": [
                        {"op": "write-section", "doc": "PageA", "heading": "S1", "xml_file": str(s1)},
                        {"op": "write-section", "doc": "PageA", "heading": "S2", "xml_file": str(s2)},
                        {"op": "raw", "args": ["auth", "status"]},
                    ]
                }
            ),
            encoding="utf-8",
        )
        with redirect_stdout(StringIO()), self.assertRaises(SystemExit) as ctx:
            batch.execute_batch(m, drift_cli, fail_spec)
        err_msg = str(ctx.exception)
        self.assertIn("预期基准 11 不一致", err_msg)
        self.assertIn("step 1 [committed]", err_msg)
        self.assertIn("step 2 [failed]", err_msg)
        self.assertIn("step 3 [skipped]", err_msg)
        m.refresh_tokens.assert_called_once_with(["tokA"])

        # batch pull op with known docs also uses directed pull fast-path (no scan()).
        m_pull = _make_cache(self.root / "batch_pull_cache")
        m_pull.manifest["nodes"] = {
            "tokA": _node("PageA", path="PageA.md", obj="objA", mod="10", cmod="10", rev=2),
        }
        storage.atomic_write_text(
            m_pull.manifest_path, json.dumps({"space_id": "sp", "nodes": m_pull.manifest["nodes"], "gen": 1})
        )
        m_pull.scan = MagicMock(side_effect=AssertionError("scan() must not run for batch pull with known docs"))

        def pull_cli(*args, cwd=None):
            if args[:3] == ("drive", "metas", "batch_query"):
                return {"metas": [{"doc_token": "objA", "latest_modify_time": "11"}]}
            if args[:2] == ("docs", "+fetch"):
                return {"document": {"revision_id": 3, "content": "# PageA\n\nfresh"}}
            return {}

        m_pull.cli = pull_cli
        pull_spec = self.root / "pull_only.json"
        pull_spec.write_text(json.dumps({"ops": [{"op": "pull", "docs": ["PageA"]}]}), encoding="utf-8")
        with redirect_stdout(StringIO()) as pout:
            batch.execute_batch(m_pull, pull_cli, pull_spec)
        self.assertFalse(m_pull.scan.called)
        self.assertIn("更新 1 页，移除 0 页", pout.getvalue())
        self.assertIn("batch complete: 1 ops", pout.getvalue())

    def test_p1_batch_flush_pull_failure_and_force_latest_coalesce_split(self):
        m = _make_cache(self.cache_dir)
        m.manifest["nodes"] = {
            "tokA": _node("PageA", path="PageA.md", obj="objA", mod="10", cmod="10", rev=2),
            "tokB": _node("PageB", path="PageB.md", obj="objB", mod="20", cmod="20", rev=7),
        }
        state = {
            "objA": {"rev": 2, "xml": '<title id="tA">PageA</title><h1 id="h1">S1</h1><p id="p1">a</p>'},
            "objB": {
                "rev": 7,
                "xml": (
                    '<title id="tB">PageB</title><h1 id="hb">表</h1>'
                    '<table id="tblB"><tbody><tr><td><p>k0</p></td><td><p>v0</p></td></tr></tbody></table>'
                ),
            },
        }
        b_updates = []

        def fake_cli(*args, cwd=None):
            if args[:2] == ("docs", "+fetch"):
                doc_id = args[args.index("--doc") + 1]
                return {"document": {"revision_id": state[doc_id]["rev"], "content": state[doc_id]["xml"]}}
            if args[:2] == ("docs", "+update"):
                doc_id = args[args.index("--doc") + 1]
                state[doc_id]["rev"] += 1
                if doc_id == "objB":
                    b_updates.append(args)
                return {"revision_id": state[doc_id]["rev"], "warnings": []}
            return {}

        m.cli = fake_cli
        s1 = self.root / "s1.xml"
        s1.write_text("<h1>S1</h1><p>ok</p>", encoding="utf-8")

        # 1) lint after write aborts when flush_dirty() returns False (never calls cache.lint on stale cache).
        m.refresh_tokens = MagicMock(return_value=False)
        m.lint = MagicMock(side_effect=AssertionError("lint must not run on stale cache"))
        lint_spec = self.root / "flush_fail_lint.json"
        lint_spec.write_text(
            json.dumps(
                {
                    "ops": [
                        {"op": "write-section", "doc": "PageA", "heading": "S1", "xml_file": str(s1)},
                        {"op": "lint", "docs": ["PageA"]},
                    ]
                }
            ),
            encoding="utf-8",
        )
        with redirect_stdout(StringIO()), self.assertRaises(SystemExit) as ctx:
            batch.execute_batch(m, fake_cli, lint_spec)
        self.assertIn("拒绝基于陈旧缓存执行 lint", str(ctx.exception))
        self.assertIn("step 2 [failed]", str(ctx.exception))
        m.lint.assert_not_called()

        # 2) pull op marks failed when cache.pull returns False.
        m.pull = MagicMock(return_value=False)
        pull_fail_spec = self.root / "pull_fail.json"
        pull_fail_spec.write_text(json.dumps({"ops": [{"op": "pull", "docs": ["PageA"]}]}), encoding="utf-8")
        with redirect_stdout(StringIO()), self.assertRaises(SystemExit) as ctx:
            batch.execute_batch(m, fake_cli, pull_fail_spec)
        self.assertIn("pull 刷新本地缓存失败", str(ctx.exception))
        self.assertIn("step 1 [failed]", str(ctx.exception))

        # 3) Adjacent upsert-table-row with different force_latest splits into 2 updates instead of coalescing.
        m.refresh_tokens = MagicMock(return_value=True)
        split_spec = self.root / "split_force.json"
        split_spec.write_text(
            json.dumps(
                {
                    "ops": [
                        {
                            "op": "upsert-table-row",
                            "doc": "PageB",
                            "heading": "表",
                            "key": "k1",
                            "cells": ["k1", "v1"],
                            "force_latest": True,
                        },
                        {
                            "op": "upsert-table-row",
                            "doc": "PageB",
                            "heading": "表",
                            "key": "k2",
                            "cells": ["k2", "v2"],
                            "force_latest": False,
                        },
                    ]
                }
            ),
            encoding="utf-8",
        )
        with redirect_stdout(StringIO()):
            batch.execute_batch(m, fake_cli, split_spec)
        self.assertEqual(len(b_updates), 2)

        # 4) batch raw op enforces P0.7 high-risk blacklist in both dry-run and live mode.
        bad_raw_spec = self.root / "bad_raw.json"
        bad_raw_spec.write_text(
            json.dumps({"ops": [{"op": "raw", "args": ["drive", "files", "delete", "--file-token", "f1"]}]}),
            encoding="utf-8",
        )
        with redirect_stdout(StringIO()), self.assertRaisesRegex(SystemExit, "直接调用 lark-cli"):
            batch.execute_batch(m, fake_cli, bad_raw_spec, dry_run=True)


class XmlAndMarkdownLintChecks(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cache_dir = self.root / "cache"

    def test_lint_xml_payload_clean_l1_l0_and_parse_offset(self):
        clean_xml = (
            '<h1 seq="auto">机制说明</h1>'
            "<p><b>核心结论</b>：双缓冲流水线将搬运延迟隐藏到计算窗口内，吞吐提升 1.42 倍。</p>"
            "<p>代码示例包含忽略词：<code>不代表真实结果</code>。</p>"
            '<pre language="python">def f():\n    # 简化伪代码，省略错误处理\n    return 1</pre>'
            '<whiteboard type="mermaid">flowchart LR\n  A["不能据此"] --> B["本轮未验证 & 通过"]</whiteboard>'
        )
        self.assertEqual(audit.lint_xml_payload(clean_xml, page_path="ElasticFusers/实验.md"), [])

        warns = audit.lint_xml_payload("<p>回归通过，不能外推至全部并发场景。</p>", page_path="项目.md")
        self.assertEqual(len(warns), 1)
        self.assertIn("anti_disclaimer", warns[0])

        many_items = "<ul>" + "".join(f"<li>条目 {i}</li>" for i in range(751)) + "</ul>"
        with self.assertRaisesRegex(SystemExit, "hard_extreme_bloat"):
            audit.lint_xml_payload(many_items, page_path="普通页面.md")
        self.assertEqual(audit.lint_xml_payload(many_items, page_path="ElasticFusers/历史归档/旧.md"), [])

        for bad_xml, frag in (
            ("<h1>正常行</h1>\n<p>第二行</p>\n<p>第三行未闭合\n", "第三行未闭合"),
            ("<h1>正常行</h1>\n<p>第二行</p>\n<p>第三行 & 非法</p>\n", "第三行 & 非法"),
        ):
            with self.assertRaises(SystemExit) as ctx:
                docx_tx.parse_xml_blocks(bad_xml)
            self.assertIn("line 3", str(ctx.exception))
            self.assertIn(frag, str(ctx.exception))

    def test_lint_uncached_explicit_doc_exits_nonzero_with_pull_hint(self):
        m = _make_cache(self.cache_dir)
        docs = self.cache_dir / "docs"
        nodes = {
            "clean": _node("Clean", path="Clean.md"),
            "remote_only": _node("RemotePage", path="专题/RemotePage.md"),
            "warn": _node("WarnOnly", path="WarnOnly.md"),
            "bad": _node("Bad", path="Bad.md"),
        }
        m.manifest["nodes"] = nodes
        storage.atomic_write_text(m.manifest_path, json.dumps({"space_id": "sp", "nodes": nodes}))
        storage.atomic_write_text(docs / "Clean.md", "---\ntitle: Clean\n---\n\n**核心结论**：功能正常。\n")
        storage.atomic_write_text(docs / "WarnOnly.md", "---\ntitle: WarnOnly\n---\n\n实验通过，不能外推到生产。\n")
        storage.atomic_write_text(
            docs / "Bad.md",
            "---\ntitle: Bad\n---\n\n| 页面 | 内容摘要 |\n|-|-|\n" + f"| 索引 | {'超' * 385} |\n",
        )

        # Bug fix #4: lint --doc <uncached page> MUST NOT return 0 pages clean!
        with redirect_stdout(StringIO()) as out, self.assertRaises(SystemExit) as ctx:
            m.lint(only=["专题/RemotePage.md"])
        self.assertEqual(ctx.exception.code, 1)
        out_text = out.getvalue()
        self.assertIn("尚未缓存到本地：专题/RemotePage.md", out_text)
        self.assertIn("python3 scripts/lark_mem.py pull --doc 专题/RemotePage.md", out_text)
        self.assertNotIn("0 pages", out_text)

        # Cached clean page passes, WarnOnly passes default / fails --strict, Bad fails default.
        with redirect_stdout(StringIO()) as out:
            m.lint(only=["Clean"])
        self.assertIn("lint clean (1 pages)", out.getvalue())

        with redirect_stdout(StringIO()) as out:
            m.lint(only=["WarnOnly"])
        self.assertIn("lint passed with", out.getvalue())

        with redirect_stdout(StringIO()), self.assertRaises(SystemExit) as ctx:
            m.lint(only=["WarnOnly"], strict=True)
        self.assertEqual(ctx.exception.code, 1)

        with redirect_stdout(StringIO()) as out:
            m.lint()
        self.assertIn("[L1-warn] Bad.md: [hard_extreme_bloat]", out.getvalue())
        self.assertIn("lint passed with", out.getvalue())

        with redirect_stdout(StringIO()) as out, self.assertRaises(SystemExit) as ctx:
            m.lint(strict=True)
        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("[L1-warn] Bad.md: [hard_extreme_bloat]", out.getvalue())

        # Offline CLI lint --xml-file works without config.json.
        clean_xf = self.root / "clean_cli.xml"
        clean_xf.write_text("<h1>概述</h1><p><b>核心结论</b>：离线检查通过。</p>", encoding="utf-8")
        missing_cfg = self.root / "no_cfg.json"
        with patch.dict(os.environ, {"FEISHU_MEMORY_CONFIG": str(missing_cfg)}), redirect_stdout(StringIO()) as out:
            self.assertEqual(cli.main(["lint", "--xml-file", str(clean_xf)]), 0)
        self.assertIn("xml lint clean: 1 files (2 logical lines)", out.getvalue())

    def test_lint_xml_payload_allows_clean_doc_and_exemptions(self):
        clean_xml = (
            '<h1 seq="auto">机制说明</h1>'
            "<p><b>核心结论</b>：双缓冲流水线将搬运延迟隐藏到计算窗口内，吞吐提升 1.42 倍。</p>"
            "<p>代码示例包含忽略词：<code>不代表真实结果</code>。</p>"
            '<pre language="python">def f():\n    # 简化伪代码，省略错误处理\n    return 1</pre>'
            '<whiteboard type="mermaid">flowchart LR\n  A["不能据此"] --> B["本轮未验证 & 通过"]</whiteboard>'
            "<latex>x \\text{不代表}</latex>"
            f"<callout><p>{'说明' * 130}</p></callout>"
            "<table><thead><tr><th>实验配置</th><th>吞吐指标</th></tr></thead>"
            f"<tbody><tr><td><p>基线</p></td><td><p>{'测' * 250}<br/><br/><br/>"
            '<a href="https://a">1</a><a href="https://b">2</a><a href="https://c">3</a>'
            '<a href="https://d">4</a><a href="https://e">5</a></p></td></tr></tbody></table>'
        )
        self.assertEqual(audit.lint_xml_payload(clean_xml, page_path="ElasticFusers/实验.md"), [])

        exempt_xml = "<p>测试通过，不代表上线可用；想一想为什么？</p>"
        self.assertEqual(audit.lint_xml_payload(exempt_xml, page_path="知识与协作入口/Agent 记忆/写作规范.md"), [])
        quiz_xml = "<p>先猜一猜下一阶段显存会如何变化？</p>"
        self.assertEqual(audit.lint_xml_payload(quiz_xml, page_path="记忆系统/交互学习｜双缓冲.md"), [])

    def test_lint_xml_payload_l1_soft_warnings_return_without_abort(self):
        warns = audit.lint_xml_payload("<p>回归通过，不能外推至全部并发场景。</p>", page_path="项目.md")
        self.assertEqual(len(warns), 1)
        self.assertIn("anti_disclaimer", warns[0])
        self.assertIn("不能外推", warns[0])

        # W11: single >260-char paragraph without bold does not trigger anti_text_wall; 4x >110-char run still does.
        self.assertEqual(audit.lint_xml_payload(f"<p>{'字' * 245}</p>"), [])
        self.assertEqual(audit.lint_xml_payload(f"<p>{'字' * 270}</p>"), [])
        self.assertEqual(audit.lint_xml_payload(f'<p><a href="https://x"><b>结论</b></a>：{"字" * 270}</p>'), [])

        four_paras = "".join(f"<p>{'段' * 115}</p>" for _ in range(4))
        self.assertTrue(any("anti_text_wall" in w for w in audit.lint_xml_payload(four_paras)))
        broken_run = f"<p>{'段' * 115}</p><p>{'段' * 115}</p><h2>小节</h2><p>{'段' * 115}</p><p>{'段' * 115}</p>"
        self.assertEqual(audit.lint_xml_payload(broken_run), [])

        for soft_xml in (
            "<h2>是否兼容？</h2><p>完全可以。</p>",
            "<h2>失败原因</h2><p>可能有三个原因：</p>",
            "<p>不妨想一想为什么这里会阻塞。</p>",
        ):
            with self.subTest(soft_xml=soft_xml):
                self.assertTrue(
                    any("anti_fragment_and_quiz" in w for w in audit.lint_xml_payload(soft_xml, page_path="普通页.md"))
                )

        index_soft_chars = (
            "<table><thead><tr><th>页面</th><th>内容摘要</th></tr></thead>"
            f"<tbody><tr><td><p>首页</p></td><td><p>{'摘' * 195}</p></td></tr></tbody></table>"
        )
        self.assertTrue(any("anti_fat_cell" in w for w in audit.lint_xml_payload(index_soft_chars)))

        index_soft_links = (
            "<table><thead><tr><th>主题</th><th>按任务查找</th></tr></thead>"
            "<tbody><tr><td><p>模块</p></td><td><p>"
            + "".join(f'<a href="https://x/{i}">L{i}</a>' for i in range(5))
            + "</p></td></tr></tbody></table>"
        )
        self.assertTrue(any("anti_fat_cell" in w for w in audit.lint_xml_payload(index_soft_links)))

        tech_over_br = (
            "<table><thead><tr><th>配置</th><th>结果</th></tr></thead>"
            "<tbody><tr><td><p>A</p></td><td><p>1<br/>2<br/>3<br/>4<br/>5<br/>6</p></td></tr></tbody></table>"
        )
        self.assertTrue(any("anti_fat_cell" in w for w in audit.lint_xml_payload(tech_over_br)))

        tech_soft_chars = (
            "<table><thead><tr><th>配置</th><th>结果</th></tr></thead>"
            f"<tbody><tr><td><p>A</p></td><td><p>{'数' * 330}</p></td></tr></tbody></table>"
        )
        self.assertTrue(any("anti_fat_cell" in w for w in audit.lint_xml_payload(tech_soft_chars)))

        med_items = "<ul>" + "".join(f"<li>条目 {i}</li>" for i in range(421)) + "</ul>"
        self.assertTrue(
            any("anti_append_bloat" in w for w in audit.lint_xml_payload(med_items, page_path="普通页面.md"))
        )

    def test_lint_xml_payload_l0_hard_blocks_and_exemptions(self):
        # Short heading-followed fragments are unified into L1 soft warnings per SKILL.md L0/L1 spec.
        for short_xml in (
            "<h2>是否兼容？</h2><p>不是。</p>",
            "<h1>确认？</h1><p>是的。</p>",
            "<h3>结论</h3><p>不可行。</p>",
        ):
            with self.subTest(short_xml=short_xml):
                warns = audit.lint_xml_payload(short_xml, page_path="普通页.md")
                self.assertTrue(any("anti_fragment_and_quiz" in w for w in warns))

        many_items = "<ul>" + "".join(f"<li>条目 {i}</li>" for i in range(751)) + "</ul>"
        with self.assertRaises(SystemExit) as ctx:
            audit.lint_xml_payload(many_items, page_path="普通页面.md")
        self.assertIn("hard_extreme_bloat", str(ctx.exception))

        for exempt_path in (
            "ElasticFusers/历史归档/早期记录.md",
            "模型推理优化实践/Hy-image3.5/部署配置快照.md",
            "写作与表达/技术写作学习指南.md",
        ):
            self.assertEqual(audit.lint_xml_payload(many_items, page_path=exempt_path), [])

        index_hard_chars = (
            "<table><thead><tr><th>页面</th><th>内容摘要</th></tr></thead>"
            f"<tbody><tr><td><p>首页</p></td><td><p>{'摘' * 385}</p></td></tr></tbody></table>"
        )
        with self.assertRaises(SystemExit) as ctx:
            audit.lint_xml_payload(index_hard_chars)
        self.assertIn("hard_extreme_bloat", str(ctx.exception))

        index_hard_links = (
            "<table><thead><tr><th>主题</th><th>按任务查找</th></tr></thead>"
            "<tbody><tr><td><p>模块</p></td><td><p>"
            + "".join(f'<a href="https://x/{i}">L{i}</a>' for i in range(9))
            + "</p></td></tr></tbody></table>"
        )
        with self.assertRaises(SystemExit) as ctx:
            audit.lint_xml_payload(index_hard_links)
        self.assertIn("hard_extreme_bloat", str(ctx.exception))

        tech_hard_chars = (
            "<table><thead><tr><th>配置</th><th>结果</th></tr></thead>"
            f"<tbody><tr><td><p>A</p></td><td><p>{'数' * 655}</p></td></tr></tbody></table>"
        )
        with self.assertRaises(SystemExit) as ctx:
            audit.lint_xml_payload(tech_hard_chars)
        self.assertIn("hard_extreme_bloat", str(ctx.exception))

    def test_write_section_and_upsert_table_row_tiered_gate(self):
        entry = _node("目标页", path="目标页.md", obj="obj1", rev=2)
        long_existing = "".join(f'<p id="p{i}">已有 {i}</p>' for i in range(745))
        doc_xml = (
            '<title id="t">目标页</title><h1 id="h1">章节</h1><p id="p0">旧</p>'
            f'<h1 id="h2">其余</h1>{long_existing}'
            '<table id="tbl1"><thead><tr><th>配置</th><th>指标</th></tr></thead>'
            "<tbody><tr><td><p>k1</p></td><td><p>v1</p></td></tr></tbody></table>"
        )
        sec_file = self.root / "sec.xml"
        sec_file.write_text("<h1>章节</h1>" + "".join(f"<p>新增 {i}</p>" for i in range(10)), encoding="utf-8")
        fake_cli = MagicMock(return_value={"document": {"revision_id": 2, "content": doc_xml}})
        with self.assertRaises(SystemExit) as ctx:
            documents.write_section(fake_cli, "tok1", entry, sec_file, heading="章节", cached_rev=2)
        self.assertIn("hard_extreme_bloat", str(ctx.exception))
        self.assertEqual(fake_cli.call_count, 1)

        sec_file.write_text("<h1>章节</h1><p>不是。</p>", encoding="utf-8")
        calls_frag = []

        def frag_cli(*args, cwd=None):
            calls_frag.append(args)
            if args[:2] == ("docs", "+fetch"):
                return {"document": {"revision_id": 2, "content": doc_xml}}
            return {"revision_id": 3, "warnings": []}

        with redirect_stdout(StringIO()) as frag_out:
            documents.write_section(frag_cli, "tok1", entry, sec_file, heading="章节", cached_rev=2)
        self.assertTrue(any(c[:2] == ("docs", "+update") for c in calls_frag))
        self.assertIn("[lint-warn] [anti_fragment_and_quiz]", frag_out.getvalue())

        fake_cli = MagicMock(return_value={"document": {"revision_id": 2, "content": doc_xml}})
        with self.assertRaises(SystemExit) as ctx:
            documents.upsert_table_rows(fake_cli, "tok1", entry, [("k2", ["k2", "超" * 655])], cached_rev=2)
        self.assertIn("hard_extreme_bloat", str(ctx.exception))
        self.assertEqual(fake_cli.call_count, 1)

        short_doc_xml = (
            '<title id="t">目标页</title><h1 id="h1">章节</h1><p id="p0">旧</p>'
            '<table id="tbl1"><thead><tr><th>配置</th><th>指标</th></tr></thead>'
            "<tbody><tr><td><p>k1</p></td><td><p>v1</p></td></tr></tbody></table>"
        )
        four_wall = "".join(f"<p>{'长' * 120}</p>" for _ in range(4))
        sec_file.write_text(f"<h1>章节</h1>{four_wall}<p>结论成立，不能外推到未测平台。</p>", encoding="utf-8")
        calls = []

        def ok_cli(*args, cwd=None):
            calls.append(args)
            if args[:2] == ("docs", "+fetch"):
                return {"document": {"revision_id": 2, "content": short_doc_xml}}
            return {"revision_id": 3, "warnings": []}

        with redirect_stdout(StringIO()) as out:
            documents.write_section(ok_cli, "tok1", entry, sec_file, heading="章节", cached_rev=2)
        ws_out = out.getvalue()
        self.assertTrue(any(c[:2] == ("docs", "+update") for c in calls))
        self.assertIn("写入完成：目标页.md", ws_out)
        self.assertIn("[lint-warn] [anti_disclaimer]", ws_out)
        self.assertIn("[lint-warn] [anti_text_wall]", ws_out)

        # P1.2: write_section passes old_table_baselines so historical fat cells are downgraded when non-regressing.
        hist_doc = (
            '<title id="t">目标页</title><h1 id="h1">索引节</h1><p id="p0">旧说明</p>'
            '<table id="tbl1"><thead><tr><th>页面</th><th>内容摘要</th></tr></thead>'
            f"<tbody><tr><td><p>旧行</p></td><td><p>{'历' * 420}</p></td></tr></tbody></table>"
        )
        hist_calls = []

        def hist_cli(*args, cwd=None):
            hist_calls.append(args)
            if args[:2] == ("docs", "+fetch"):
                return {"document": {"revision_id": 2, "content": hist_doc}}
            return {"revision_id": 3, "warnings": []}

        keep_fat = self.root / "keep_fat.xml"
        keep_fat.write_text(
            "<h1>索引节</h1><p>更新说明</p>"
            "<table><thead><tr><th>页面</th><th>内容摘要</th></tr></thead>"
            f"<tbody><tr><td><p>旧行</p></td><td><p>{'历' * 420}</p></td></tr></tbody></table>",
            encoding="utf-8",
        )
        with redirect_stdout(StringIO()) as keep_out:
            documents.write_section(hist_cli, "tok1", entry, keep_fat, heading="索引节", cached_rev=2)
        self.assertTrue(any(c[:2] == ("docs", "+update") for c in hist_calls))
        self.assertIn("未恶化，已降级放行", keep_out.getvalue())

        worse_fat = self.root / "worse_fat.xml"
        worse_fat.write_text(
            "<h1>索引节</h1><p>更新说明</p>"
            "<table><thead><tr><th>页面</th><th>内容摘要</th></tr></thead>"
            f"<tbody><tr><td><p>旧行</p></td><td><p>{'历' * 450}</p></td></tr></tbody></table>",
            encoding="utf-8",
        )
        hist_calls.clear()
        with self.assertRaisesRegex(SystemExit, "hard_extreme_bloat"):
            documents.write_section(hist_cli, "tok1", entry, worse_fat, heading="索引节", cached_rev=2)
        self.assertFalse(any(c[:2] == ("docs", "+update") for c in hist_calls))

        calls.clear()
        with redirect_stdout(StringIO()) as out:
            documents.upsert_table_rows(
                ok_cli, "tok1", entry, [("k2", ["k2", "v2，不能外推至全量流量。"])], cached_rev=2
            )
        tbl_out = out.getvalue()
        self.assertTrue(any(c[:2] == ("docs", "+update") for c in calls))
        self.assertIn("表格追加行完成：目标页.md [k2]", tbl_out)
        self.assertIn("[lint-warn] [anti_disclaimer]", tbl_out)

    def test_mirror_lint_markdown_scanning(self):
        m = _make_cache(self.cache_dir)
        docs = self.cache_dir / "docs"
        nodes = {
            "clean": _node("Clean", path="Clean.md"),
            "warn": _node("WarnOnly", path="WarnOnly.md"),
            "stub": {**_node("SheetStub", path="SheetStub.md"), "type": "sheet"},
            "arch": _node("Old", path="历史归档/Old.md"),
            "cold": _node("Nov", path="论文/每日导读/2026-11/2026-11-06.md"),
            "bad": _node("Bad", path="Bad.md"),
        }
        m.manifest["nodes"] = nodes
        storage.atomic_write_text(m.manifest_path, json.dumps({"space_id": "sp", "nodes": nodes}))

        storage.atomic_write_text(
            docs / "Clean.md",
            "---\ntitle: Clean\n---\n\n<title>Clean</title>\n\n"
            "**核心结论**：功能正常。行内代码 `不能据此` 与代码块均豁免。\n\n"
            "```python\n# 不代表真实结果，简化伪代码\n```\n\n"
            "| 主题 | 按任务查找 |\n|-|-|\n"
            "| [入口](https://a) | [子页1](https://b) · [子页2](https://c) |\n",
        )
        storage.atomic_write_text(
            docs / "WarnOnly.md",
            "---\ntitle: WarnOnly\n---\n\n# 原因分析\n\n可能有三个原因：\n\n"
            + "".join(f"{'长' * 120}\n\n" for _ in range(4))
            + "实验通过，不能外推到生产；先猜一猜结果。\n\n"
            + "| 页面 | 内容摘要 |\n|-|-|\n"
            + f"| 索引 | {'超' * 195} |\n",
        )
        storage.atomic_write_text(docs / "SheetStub.md", "本轮未验证\n")
        storage.atomic_write_text(docs / "历史归档/Old.md", "历史说明，不能外推。\n\n" + "- 内容行\n" * 860)
        storage.atomic_write_text(docs / "论文/每日导读/2026-11/2026-11-06.md", "仅用于筛选。\n")
        storage.atomic_write_text(
            docs / "Bad.md",
            "---\ntitle: Bad\n---\n\n# 为什么失败\n\n不是。\n\n"
            + "实验通过，不代表线上稳定。\n\n"
            + "| 页面 | 内容摘要 |\n|-|-|\n"
            + f"| 索引 | {'超' * 385} |\n",
        )

        with redirect_stdout(StringIO()) as out:
            m.lint(only=["Clean"])
        self.assertIn("lint clean (1 pages)", out.getvalue())

        with redirect_stdout(StringIO()) as out:
            m.lint(only=["WarnOnly"])
        warn_out = out.getvalue()
        for rule in ("anti_disclaimer", "anti_text_wall", "anti_fragment_and_quiz", "anti_fat_cell"):
            self.assertIn(f"[L1-warn] WarnOnly.md: [{rule}]", warn_out)
        self.assertIn("lint passed with", warn_out)

        with redirect_stdout(StringIO()) as out, self.assertRaises(SystemExit) as ctx:
            m.lint(only=["WarnOnly"], strict=True)
        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("lint failed (strict)", out.getvalue())

        with redirect_stdout(StringIO()) as out:
            m.lint()
        output = out.getvalue()
        self.assertIn("[L1-warn] Bad.md: [hard_extreme_bloat]", output)
        self.assertIn("[L1-warn] Bad.md: [anti_fragment_and_quiz]", output)
        self.assertIn("[L1-warn] Bad.md: [anti_disclaimer]", output)
        self.assertIn("lint passed with", output)
        self.assertNotIn("SheetStub.md", output)
        self.assertNotIn("历史归档/Old.md", output)
        self.assertNotIn("2026-11-06.md", output)

        with redirect_stdout(StringIO()), self.assertRaises(SystemExit) as ctx:
            m.lint(strict=True)
        self.assertEqual(ctx.exception.code, 1)

        with redirect_stdout(StringIO()) as out:
            m.lint(only=["Old", "Nov"], include_archive=True)
        arch_out = out.getvalue()
        self.assertIn("[L1-warn] 历史归档/Old.md: [anti_disclaimer]", arch_out)
        self.assertNotIn("anti_append_bloat", arch_out)
        self.assertNotIn("hard_extreme_bloat", arch_out)
        self.assertIn("[L1-warn] 论文/每日导读/2026-11/2026-11-06.md: [anti_disclaimer]", arch_out)
        self.assertIn("lint passed with 2 warnings (2 pages)", arch_out)

        cfg_path = self.root / "lint_cfg.json"
        cfg_path.write_text(json.dumps(MIRROR_CONFIG), encoding="utf-8")
        with patch.dict(os.environ, {"FEISHU_MEMORY_CONFIG": str(cfg_path)}), redirect_stdout(StringIO()) as out:
            self.assertEqual(cli.main(["--mirror", str(self.cache_dir), "lint", "--doc", "WarnOnly"]), 0)
        self.assertIn("lint passed with", out.getvalue())

        with (
            patch.dict(os.environ, {"FEISHU_MEMORY_CONFIG": str(cfg_path)}),
            redirect_stdout(StringIO()),
            self.assertRaises(SystemExit) as ctx,
        ):
            cli.main(["--mirror", str(self.cache_dir), "lint", "--doc", "WarnOnly", "--strict"])
        self.assertEqual(ctx.exception.code, 1)

    def test_lint_tiered_gate_exact_boundaries_and_md_bloat(self):
        with self.assertRaises(SystemExit) as ctx:
            audit.lint_xml_payload("<p>unclosed")
        self.assertIn("DocxXML 解析失败", str(ctx.exception))

        self.assertTrue(
            any(
                "anti_fragment_and_quiz" in w
                for w in audit.lint_xml_payload("<h2>结论</h2><p>  不 是 。 </p>", "普通页.md")
            )
        )
        self.assertTrue(
            any("anti_fragment_and_quiz" in w for w in audit.lint_xml_payload("<h2>结论</h2><p>完全不可以。</p>"))
        )
        self.assertEqual(audit.lint_xml_payload("<h2>结论</h2><p>完全没有问题呀。</p>"), [])

        self.assertEqual(audit.lint_xml_payload(f"<p>{'字' * 260}</p>"), [])
        self.assertEqual(audit.lint_xml_payload(f"<p>{'字' * 261}</p>"), [])

        xml_420 = "<ul>" + "".join(f"<li>{i}</li>" for i in range(420)) + "</ul>"
        xml_750 = "<ul>" + "".join(f"<li>{i}</li>" for i in range(750)) + "</ul>"
        self.assertEqual(audit.lint_xml_payload(xml_420, page_path="普通页.md"), [])
        self.assertTrue(any("anti_append_bloat" in w for w in audit.lint_xml_payload(xml_750, page_path="普通页.md")))

        def tbl(h1, h2, body):
            return (
                f"<table><thead><tr><th>{h1}</th><th>{h2}</th></tr></thead>"
                f"<tbody><tr><td><p>A</p></td><td><p>{body}</p></td></tr></tbody></table>"
            )

        self.assertTrue(any("anti_fat_cell" in w for w in audit.lint_xml_payload(tbl("页面", "摘要", "摘" * 380))))
        self.assertRaises(SystemExit, audit.lint_xml_payload, tbl("页面", "摘要", "摘" * 381))
        links_8 = "".join(f'<a href="https://x/{i}">{i}</a>' for i in range(8))
        self.assertTrue(any("anti_fat_cell" in w for w in audit.lint_xml_payload(tbl("页面", "摘要", links_8))))

        self.assertTrue(any("anti_fat_cell" in w for w in audit.lint_xml_payload(tbl("配置", "指标", "数" * 650))))
        self.assertRaises(SystemExit, audit.lint_xml_payload, tbl("配置", "指标", "数" * 651))

        self.assertEqual(audit.find_markdown_lint_issues("- 行\n" * 480, page_path="普通页.md"), ([], []))
        md_hard_850, md_soft_850 = audit.find_markdown_lint_issues("- 行\n" * 850, page_path="普通页.md")
        self.assertEqual(md_hard_850, [])
        self.assertTrue(any("anti_append_bloat" in w for w in md_soft_850))
        md_hard_851, md_soft_851 = audit.find_markdown_lint_issues("- 行\n" * 851, page_path="普通页.md")
        self.assertEqual(md_hard_851, [])
        self.assertTrue(any("hard_extreme_bloat" in w for w in md_soft_851))

    def test_lint_xml_file_offline_cli_and_exemptions(self):
        missing_cfg = self.root / "missing_config.json"
        clean_xf = self.root / "clean.xml"
        warn_xf = self.root / "warn.xml"
        bad_xf = self.root / "bad.xml"
        broken_xf = self.root / "broken.xml"

        clean_xf.write_text(
            "<h1>概述</h1>\n<p><b>核心结论</b>：离线检查通过。</p>\n<ul>\n<li>条目 1</li>\n<li>条目 2</li>\n</ul>\n",
            encoding="utf-8",
        )
        warn_xf.write_text("<p>回归通过，不能外推至全部场景。</p>\n", encoding="utf-8")
        bad_xf.write_text(
            "<table><thead><tr><th>页面</th><th>内容摘要</th></tr></thead>"
            f"<tbody><tr><td><p>首页</p></td><td><p>{'摘' * 385}</p></td></tr></tbody></table>\n",
            encoding="utf-8",
        )
        broken_xf.write_text("<p>unclosed", encoding="utf-8")

        env = {"FEISHU_MEMORY_CONFIG": str(missing_cfg)}
        with patch.dict(os.environ, env), redirect_stdout(StringIO()) as out:
            self.assertEqual(cli.main(["lint", "--xml-file", str(clean_xf)]), 0)
        self.assertIn("xml lint clean: 1 files (4 logical lines)", out.getvalue())

        with patch.dict(os.environ, env), redirect_stdout(StringIO()) as out:
            self.assertEqual(cli.main(["lint", "--xml-file", str(warn_xf)]), 0)
        self.assertIn("[L1-warn] [anti_disclaimer]", out.getvalue())
        self.assertIn("xml lint passed with 1 warnings (1 files, 1 logical lines)", out.getvalue())

        with patch.dict(os.environ, env), redirect_stdout(StringIO()) as out, self.assertRaises(SystemExit) as ctx:
            cli.main(["lint", "--xml-file", str(warn_xf), "--strict"])
        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("xml lint failed (strict)", out.getvalue())

        with patch.dict(os.environ, env), redirect_stdout(StringIO()) as out:
            self.assertEqual(
                cli.main(["lint", "--xml-file", str(warn_xf), "--doc", "知识与协作入口/Agent 记忆/写作规范.md"]), 0
            )
        self.assertIn("xml lint clean: 1 files (1 logical lines)", out.getvalue())

        with patch.dict(os.environ, env), redirect_stdout(StringIO()) as out, self.assertRaises(SystemExit) as ctx:
            cli.main(["lint", "--xml-file", str(bad_xf), "--xml-file", str(warn_xf)])
        self.assertEqual(ctx.exception.code, 1)
        multi_out = out.getvalue()
        self.assertIn("[L0-error] bad.xml: [hard_extreme_bloat]", multi_out)
        self.assertIn("[L1-warn] warn.xml: [anti_disclaimer]", multi_out)
        self.assertIn("xml lint failed: 1 L0 errors, 1 L1 warnings in 2/2 files (3 logical lines)", multi_out)

        with patch.dict(os.environ, env), self.assertRaises(SystemExit) as ctx:
            cli.main(["lint", "--xml-file", str(broken_xf)])
        self.assertIn("DocxXML 解析失败", str(ctx.exception))


class SessionArchiveAndLazyCliChecks(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config_path = self.root / "config.json"
        self.config_path.write_text(json.dumps(MIRROR_CONFIG), encoding="utf-8")

    def test_redact_secrets_and_offline_archive_and_lazy_no_wikicache(self):
        raw = (
            "k=sk-proj1234567890abcdef app=cli_a1b2c3d4e5f6g7 hdr='Bearer abcdef1234567890._~+/=' normal=ok\n"
            '{"app_secret": "myAppSec123", "api_key": "kval99", "access_token": "acc123", '
            '"refresh_token": "ref123", "tenant_access_token": "t-abcdef1234567890", '
            '"user_access_token": "u-abcdef1234567890", "client_secret": "cs99", '
            '"password": "pw!", "authorization": "Bearer xyz999999999999", "token": "tk1", "secret": "sc1"}\n'
            "gh=ghp_1234567890abcdefghij1234 pat=github_pat_1234567890_abcdefghij1234 aws=AKIAIOSFODNN7EXAMPLE\n"
            "lark_u=u-1234567890abcdef lark_t=t-1234567890abcdef keep=default-configuration-value\n"
            "prose: u-turn-optimization-benchmark t-test-statistical-significance "
            "https://example.com/u-turn-optimization-benchmark t-test-2026-benchmark-report\n"
            "-----BEGIN RSA PRIVATE KEY-----\nMIIEpAIBAAKCAQEAsecretdata\n-----END RSA PRIVATE KEY-----\n"
        )
        redacted = sessions.redact_secrets(raw)
        for leak in (
            "sk-proj",
            "cli_a1b2",
            "abcdef1234567890",
            "myAppSec123",
            "kval99",
            "acc123",
            "ref123",
            "cs99",
            "pw!",
            "xyz999999999999",
            "tk1",
            "sc1",
            "ghp_123456",
            "github_pat_123456",
            "AKIAIOSFODNN7EXAMPLE",
            "u-1234567890abcdef",
            "t-1234567890abcdef",
            "MIIEpAIBAAKCAQEAsecretdata",
        ):
            self.assertNotIn(leak, redacted)
        self.assertIn('"app_secret": "[REDACTED]"', redacted)
        self.assertIn('"tenant_access_token": "[REDACTED]"', redacted)
        self.assertIn("normal=ok", redacted)
        self.assertIn("keep=default-configuration-value", redacted)
        self.assertIn("u-turn-optimization-benchmark", redacted)
        self.assertIn("t-test-statistical-significance", redacted)
        self.assertIn("https://example.com/u-turn-optimization-benchmark", redacted)
        self.assertIn("t-test-2026-benchmark-report", redacted)

        log = self.root / "sess.jsonl"
        log.write_text(
            json.dumps(
                {
                    "type": "session_meta",
                    "timestamp": "2026-12-14T04:00:00Z",
                    "payload": {"session_id": "sid-42", "cwd": "/tmp/demo"},
                }
            )
            + "\n"
            + json.dumps(
                {
                    "type": "response_item",
                    "timestamp": "2026-12-14T04:01:00Z",
                    "payload": {
                        "type": "message",
                        "role": "user",
                        "content": [{"type": "input_text", "text": "hello token=superSecretToken1234"}],
                    },
                }
            )
            + "\n",
            encoding="utf-8",
        )

        # archive-session --dry-run runs completely offline without config.json.
        missing_cfg = self.root / "missing_config.json"
        out_md = self.root / "out.md"
        with (
            patch.dict(os.environ, {"FEISHU_MEMORY_CONFIG": str(missing_cfg)}),
            redirect_stdout(StringIO()) as out,
        ):
            rc = cli.main(["archive-session", "--transcript", str(log), "--dry-run", "--output", str(out_md)])
        self.assertEqual(rc, 0)
        self.assertIn("2026-12-14__codex__sid-42.md", out.getvalue())
        self.assertNotIn("superSecretToken1234", out_md.read_text(encoding="utf-8"))

        # Online list-sessions / archive-session / raw MUST NOT construct WikiCache!
        fake_cli_instance = MagicMock(
            side_effect=lambda *args, **kw: (
                {"files": [{"name": "Agent Sessions", "type": "folder", "token": "fld_1"}]}
                if args[:3] == ("drive", "files", "list") and "folder_token" not in args[-1]
                else {"files": [], "has_more": False}
            )
        )
        with (
            patch.dict(os.environ, {"FEISHU_MEMORY_CONFIG": str(self.config_path)}),
            patch.object(cli, "Cli", return_value=fake_cli_instance),
            patch.object(cli, "WikiCache", side_effect=AssertionError("WikiCache must not be constructed")),
            redirect_stdout(StringIO()) as out,
        ):
            self.assertEqual(cli.main(["list-sessions"]), 0)
        self.assertIn("no archived sessions", out.getvalue())

    def test_archive_session_parses_antigravity_codex_and_claude_dry_run(self):
        agy_dir = self.root / "home/.gemini/antigravity/brain/conv-agy-99/.system_generated/logs"
        agy_dir.mkdir(parents=True)
        agy_log = agy_dir / "transcript.jsonl"
        agy_log.write_text(
            "\n".join(
                [
                    json.dumps(
                        {
                            "type": "USER_INPUT",
                            "created_at": "2026-12-14T15:00:00Z",
                            "content": (
                                "<USER_REQUEST>\n分析 token=superSecretToken1234\n</USER_REQUEST>\n"
                                "<ADDITIONAL_METADATA>ignored meta</ADDITIONAL_METADATA>"
                            ),
                        },
                        ensure_ascii=False,
                    ),
                    json.dumps(
                        {
                            "type": "PLANNER_RESPONSE",
                            "created_at": "2026-12-14T15:01:00Z",
                            "content": "完成检查，调用 sk-1234567890abcdef1234",
                            "tool_calls": [{"name": "run_command", "args": {"CommandLine": '"' + "x" * 140 + '"'}}],
                        },
                        ensure_ascii=False,
                    ),
                ]
            )
            + "\n",
            encoding="utf-8",
        )

        codex_dir = self.root / "home/.codex/sessions/2026/12/14"
        codex_dir.mkdir(parents=True)
        codex_log = codex_dir / "rollout-codex.jsonl"
        codex_log.write_text(
            "\n".join(
                [
                    json.dumps(
                        {
                            "type": "session_meta",
                            "timestamp": "2026-12-14T01:00:00Z",
                            "payload": {"session_id": "codex-sid-7", "cwd": "/work/ElasticFusers"},
                        }
                    ),
                    json.dumps(
                        {
                            "type": "response_item",
                            "timestamp": "2026-12-14T01:01:00Z",
                            "payload": {
                                "type": "message",
                                "role": "developer",
                                "content": [{"type": "input_text", "text": "developer prompt"}],
                            },
                        }
                    ),
                    json.dumps(
                        {
                            "type": "response_item",
                            "timestamp": "2026-12-14T01:02:00Z",
                            "payload": {
                                "type": "message",
                                "role": "user",
                                "content": [
                                    {
                                        "type": "input_text",
                                        "text": (
                                            "# AGENTS.md instructions\n<INSTRUCTIONS>rules</INSTRUCTIONS>\n"
                                            "<environment_context>env</environment_context>\n请排查编译失败"
                                        ),
                                    }
                                ],
                            },
                        },
                        ensure_ascii=False,
                    ),
                    json.dumps(
                        {
                            "type": "response_item",
                            "timestamp": "2026-12-14T01:03:00Z",
                            "payload": {
                                "type": "function_call",
                                "name": "exec_command",
                                "arguments": json.dumps({"cmd": "pytest -q"}),
                            },
                        }
                    ),
                    json.dumps(
                        {
                            "type": "response_item",
                            "timestamp": "2026-12-14T01:03:05Z",
                            "payload": {"type": "function_call_output", "output": "VERY_LONG_STDOUT_IGNORED"},
                        }
                    ),
                    json.dumps(
                        {
                            "type": "response_item",
                            "timestamp": "2026-12-14T01:04:00Z",
                            "payload": {
                                "type": "message",
                                "role": "assistant",
                                "content": [{"type": "output_text", "text": "已定位缺依赖。"}],
                            },
                        },
                        ensure_ascii=False,
                    ),
                ]
            )
            + "\n",
            encoding="utf-8",
        )

        claude_dir = self.root / "home/.claude/projects/demo"
        claude_dir.mkdir(parents=True)
        claude_log = claude_dir / "claude-sid-1.jsonl"
        claude_log.write_text(
            "\n".join(
                [
                    json.dumps(
                        {
                            "type": "user",
                            "sessionId": "claude-sid-1",
                            "cwd": "/work/TorchOmni",
                            "timestamp": "2026-12-14T02:00:00Z",
                            "message": {"content": "检查缓存"},
                        },
                        ensure_ascii=False,
                    ),
                    json.dumps(
                        {
                            "type": "assistant",
                            "timestamp": "2026-12-14T02:01:00Z",
                            "message": {
                                "content": [
                                    {"type": "text", "text": "开始读取配置"},
                                    {"type": "tool_use", "name": "Read", "input": {"file_path": "/etc/hosts"}},
                                ]
                            },
                        },
                        ensure_ascii=False,
                    ),
                ]
            )
            + "\n",
            encoding="utf-8",
        )

        fake_cli = MagicMock()
        agy_out = self.root / "agy.md"
        with (
            patch.object(Path, "home", return_value=self.root / "home"),
            patch.object(sessions.py_platform, "node", return_value="macbook.local"),
            redirect_stdout(StringIO()) as stdout,
        ):
            meta = sessions.archive_session(
                fake_cli, dict(MIRROR_CONFIG), session_id="conv-agy-99", dry_run=True, output=agy_out
            )
        fake_cli.assert_not_called()
        self.assertEqual(meta["filename"], "2026-12-14__antigravity__conv-agy-99.md")
        self.assertIn("dry-run:", stdout.getvalue())
        agy_text = agy_out.read_text(encoding="utf-8")
        self.assertIn("host: macbook\n", agy_text)
        self.assertIn("user_turns: 1\n", agy_text)
        self.assertIn("started_at: 2026-12-14T23:00:00+08:00", agy_text)
        self.assertNotIn("ignored meta", agy_text)
        self.assertNotIn("superSecretToken1234", agy_text)
        self.assertNotIn("sk-1234567890abcdef1234", agy_text)
        self.assertIn("[REDACTED]", agy_text)
        self.assertIn("...", agy_text)

        codex_out = self.root / "codex.md"
        with patch.object(Path, "home", return_value=self.root / "home"), redirect_stdout(StringIO()):
            c_meta = sessions.archive_session(
                fake_cli, dict(MIRROR_CONFIG), session_id="codex-sid-7", dry_run=True, output=codex_out
            )
        self.assertEqual(c_meta["filename"], "2026-12-14__codex__codex-sid-7.md")
        codex_text = codex_out.read_text(encoding="utf-8")
        self.assertIn("project: ElasticFusers", codex_text)
        self.assertIn("请排查编译失败", codex_text)
        self.assertIn("`exec_command`: pytest -q", codex_text)
        self.assertNotIn("developer prompt", codex_text)
        self.assertNotIn("AGENTS.md instructions", codex_text)
        self.assertNotIn("VERY_LONG_STDOUT_IGNORED", codex_text)

        claude_out = self.root / "claude.md"
        with redirect_stdout(StringIO()):
            cl_meta = sessions.archive_session(
                fake_cli, dict(MIRROR_CONFIG), transcript=claude_log, dry_run=True, output=claude_out
            )
        self.assertEqual(cl_meta["filename"], "2026-12-14__claude__claude-sid-1.md")
        claude_text = claude_out.read_text(encoding="utf-8")
        self.assertIn("project: TorchOmni", claude_text)
        self.assertIn("`Read`: /etc/hosts", claude_text)

    def test_archive_session_folder_creation_and_idempotent_overwrite_and_list(self):
        log = self.root / "sess.jsonl"
        log.write_text(
            json.dumps(
                {
                    "type": "session_meta",
                    "timestamp": "2026-12-14T04:00:00Z",
                    "payload": {"session_id": "sid-42", "cwd": "/tmp/demo"},
                }
            )
            + "\n"
            + json.dumps(
                {
                    "type": "response_item",
                    "timestamp": "2026-12-14T04:01:00Z",
                    "payload": {
                        "type": "message",
                        "role": "user",
                        "content": [{"type": "input_text", "text": "hello"}],
                    },
                }
            )
            + "\n",
            encoding="utf-8",
        )

        # 1) Folder missing -> creates "Agent Sessions", writes folder_token to config, uploads new file.
        calls = []

        def cli_create_then_upload(*args, cwd=None):
            calls.append(args)
            if args[:3] == ("drive", "files", "list"):
                params = json.loads(args[args.index("--params") + 1])
                if "folder_token" not in params:
                    return {"files": [{"name": "Other", "type": "folder", "token": "fld_other"}]}
                return {"files": [], "has_more": False}
            if args[:2] == ("drive", "+create-folder"):
                return {"token": "fld_sessions_1"}
            if args[:2] == ("drive", "+upload"):
                return {"file_token": "file_new_1"}
            return {}

        with redirect_stdout(StringIO()):
            sessions.archive_session(
                cli_create_then_upload, dict(MIRROR_CONFIG), config_path=self.config_path, transcript=log
            )
        saved_cfg = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.assertEqual(saved_cfg["sessions"]["folder_token"], "fld_sessions_1")
        upload_1 = next(c for c in calls if c[:2] == ("drive", "+upload"))
        self.assertIn("--folder-token", upload_1)
        self.assertEqual(upload_1[upload_1.index("--folder-token") + 1], "fld_sessions_1")
        self.assertNotIn("--file-token", upload_1)

        # 2) Folder configured and __sid-42.md already exists -> overwrites via --file-token.
        calls.clear()

        def cli_overwrite(*args, cwd=None):
            calls.append(args)
            if args[:3] == ("drive", "files", "list"):
                return {
                    "files": [
                        {"name": "2026-12-10__codex__sid-42.md", "token": "file_existing_42"},
                        {"name": "2026-12-08__claude__sid-10.md", "token": "file_10"},
                        {"name": "2026-12-14__antigravity__sid-99.md", "token": "file_99"},
                        {"name": "notes.txt", "token": "file_txt"},
                    ],
                    "has_more": False,
                }
            if args[:2] == ("drive", "+upload"):
                return {"file_token": "file_existing_42"}
            return {}

        cfg2 = json.loads(self.config_path.read_text(encoding="utf-8"))
        with redirect_stdout(StringIO()):
            sessions.archive_session(cli_overwrite, cfg2, config_path=self.config_path, transcript=log)
        upload_2 = next(c for c in calls if c[:2] == ("drive", "+upload"))
        self.assertIn("--file-token", upload_2)
        self.assertEqual(upload_2[upload_2.index("--file-token") + 1], "file_existing_42")
        self.assertNotIn("--folder-token", upload_2)
        self.assertFalse(any(c[:2] == ("drive", "+create-folder") for c in calls))

        # 3) list_sessions parses filenames and filters by --since / --until.
        with redirect_stdout(StringIO()) as out:
            items = sessions.list_sessions(
                cli_overwrite, cfg2, config_path=self.config_path, since="2026-12-09", until="2026-12-12", as_json=True
            )
        parsed = json.loads(out.getvalue())
        self.assertEqual(len(items), 1)
        self.assertEqual(parsed[0]["session_id"], "sid-42")
        self.assertEqual(parsed[0]["platform"], "codex")
        self.assertEqual(parsed[0]["file_token"], "file_existing_42")

        # 4) Existing "Agent Sessions" folder in Drive root is discovered without +create-folder.
        cfg_no_sess = self.root / "config_nosess.json"
        cfg_no_sess.write_text(json.dumps(MIRROR_CONFIG), encoding="utf-8")
        calls.clear()

        def cli_discover(*args, cwd=None):
            calls.append(args)
            if args[:3] == ("drive", "files", "list"):
                params = json.loads(args[args.index("--params") + 1])
                if "folder_token" not in params:
                    return {"files": [{"name": "Agent Sessions", "type": "folder", "token": "fld_found"}]}
                return {"files": [], "has_more": False}
            return {"file_token": "file_new_2"}

        with redirect_stdout(StringIO()):
            sessions.archive_session(cli_discover, dict(MIRROR_CONFIG), config_path=cfg_no_sess, transcript=log)
        self.assertEqual(json.loads(cfg_no_sess.read_text(encoding="utf-8"))["sessions"]["folder_token"], "fld_found")
        self.assertFalse(any(c[:2] == ("drive", "+create-folder") for c in calls))

        # 5) P0.5 pagination, duplicate Agent Sessions folder abort, cross-platform isolation & duplicate archive abort.
        cfg_page = self.root / "config_page.json"
        cfg_page.write_text(json.dumps(MIRROR_CONFIG), encoding="utf-8")

        def cli_paginated_root(*args, cwd=None):
            if args[:3] == ("drive", "files", "list"):
                params = json.loads(args[args.index("--params") + 1])
                if "folder_token" not in params:
                    if not params.get("page_token"):
                        return {
                            "files": [{"name": "Other", "type": "folder", "token": "fld_o"}],
                            "has_more": True,
                            "next_page_token": "pg2",
                        }
                    return {
                        "files": [{"name": "Agent Sessions", "type": "folder", "token": "fld_pg2"}],
                        "has_more": False,
                    }
                return {"files": [], "has_more": False}
            return {"file_token": "file_pg2"}

        self.assertEqual(
            sessions.ensure_sessions_folder(cli_paginated_root, dict(MIRROR_CONFIG), config_path=cfg_page),
            "fld_pg2",
        )

        cfg_dup = self.root / "config_dup.json"
        cfg_dup.write_text(json.dumps(MIRROR_CONFIG), encoding="utf-8")

        def cli_dup_folders(*args, cwd=None):
            return {
                "files": [
                    {"name": "Agent Sessions", "type": "folder", "token": "fld_1"},
                    {"name": "Agent Sessions", "type": "folder", "token": "fld_2"},
                ],
                "has_more": False,
            }

        with self.assertRaisesRegex(SystemExit, "fld_1.*fld_2"):
            sessions.ensure_sessions_folder(cli_dup_folders, dict(MIRROR_CONFIG), config_path=cfg_dup)

        # Cross-platform same session_id (claude archive exists, archiving codex) must NOT overwrite claude's file.
        calls.clear()

        def cli_other_platform(*args, cwd=None):
            calls.append(args)
            if args[:3] == ("drive", "files", "list"):
                return {
                    "files": [{"name": "2026-12-10__claude__sid-42.md", "token": "file_claude_42"}],
                    "has_more": False,
                }
            return {"file_token": "file_codex_new"}

        with redirect_stdout(StringIO()):
            sessions.archive_session(cli_other_platform, cfg2, config_path=self.config_path, transcript=log)
        upload_cross = next(c for c in calls if c[:2] == ("drive", "+upload"))
        self.assertIn("--folder-token", upload_cross)
        self.assertNotIn("--file-token", upload_cross)

        # Duplicate remote files matching __codex__sid-42.md abort listing candidates.
        def cli_dup_archives(*args, cwd=None):
            return {
                "files": [
                    {"name": "2026-12-10__codex__sid-42.md", "token": "dup_1"},
                    {"name": "2026-12-11__codex__sid-42.md", "token": "dup_2"},
                ],
                "has_more": False,
            }

        with self.assertRaisesRegex(SystemExit, "dup_1[\\s\\S]*dup_2"):
            sessions.archive_session(cli_dup_archives, cfg2, config_path=self.config_path, transcript=log)

        # 6) CLI rejects removed --skip-lint flag with exit code 2.
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as ctx:
            cli.main(["write-section", "--doc", "x", "--xml-file", "y", "--all", "--skip-lint"])
        self.assertEqual(ctx.exception.code, 2)

    def test_schema_offline_text_and_json_and_all_help_line_budget(self):
        # Offline schema text (<60 lines) and JSON.
        missing_cfg = self.root / "no_cfg.json"
        with patch.dict(os.environ, {"FEISHU_MEMORY_CONFIG": str(missing_cfg)}), redirect_stdout(StringIO()) as out:
            self.assertEqual(cli.main(["schema"]), 0)
        schema_text = out.getvalue()
        self.assertLess(len(schema_text.splitlines()), 60)
        for op_name in contracts.BATCH_OPS:
            self.assertIn(op_name, schema_text)

        with patch.dict(os.environ, {"FEISHU_MEMORY_CONFIG": str(missing_cfg)}), redirect_stdout(StringIO()) as jout:
            self.assertEqual(cli.main(["schema", "batch", "--json"]), 0)
        parsed = json.loads(jout.getvalue())
        self.assertEqual(set(parsed["batch"]["ops"].keys()), set(contracts.BATCH_OPS.keys()))

        # Help integrity & line budget guard across root + all 14 subcommands + 4 peripheral scripts.
        env = dict(os.environ, FEISHU_MEMORY_CONFIG=str(missing_cfg))
        targets = [
            (["scripts/lark_mem.py", "--help"], (25, 45)),
            *((["scripts/lark_mem.py", cmd, "--help"], (18, 58)) for cmd in ALL_SUBCOMMANDS),
            (["scripts/html5_check.py", "--help"], (20, 58)),
            (["scripts/wb_check.py", "--help"], (20, 50)),
            (["scripts/install.py", "--help"], (20, 58)),
            (["scripts/relocate.py", "--help"], (20, 58)),
        ]
        for argv, (min_lines, max_lines) in targets:
            with self.subTest(cmd=" ".join(argv)):
                proc = subprocess.run(
                    [sys.executable, str(REPO_ROOT / argv[0]), *argv[1:]],
                    env=env,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                lines = proc.stdout.splitlines()
                self.assertGreaterEqual(len(lines), min_lines, f"{argv}: {len(lines)} < {min_lines}")
                self.assertLessEqual(len(lines), max_lines, f"{argv}: {len(lines)} > {max_lines}")
                self.assertIn("退出码", proc.stdout)
                self.assertTrue("示例" in proc.stdout or "工作流" in proc.stdout, f"missing examples in {argv}")
                if argv[:2] == ["scripts/lark_mem.py", "batch"]:
                    for op_name in contracts.BATCH_OPS:
                        self.assertIn(op_name, proc.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
