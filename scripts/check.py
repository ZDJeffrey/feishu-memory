#!/usr/bin/env python3
"""Unit tests for symlink/hook installation, fail-open compaction wakeup, concurrency merge, and XML write helpers."""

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

sys.path.insert(0, str(Path(__file__).parent))
import compact_hook  # noqa: E402
import install  # noqa: E402
import mirror  # noqa: E402
import relocate  # noqa: E402

MIRROR_CONFIG = {"wiki": {"space_id": "sp", "url": "https://feishu.cn/wiki/r"}, "profile": "p"}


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

        script = str(Path(__file__).with_name("install.py"))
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

        # Explicit --codex-home --uninstall-hooks must not touch existing AGY hooks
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

    def test_copy_includes_html_assets(self):
        source = Path(install.__file__).resolve().parents[1]
        target = install.install_skill_dir(source, self.path / "copy", use_copy=True)
        for name in ("learning.html", "pipeline.html", "pool-lifetime.html", "sparse-kv.html"):
            with self.subTest(asset=name):
                asset = Path("assets") / name
                self.assertEqual((target / asset).read_bytes(), (source / asset).read_bytes())

    def test_codex_rules_generation_idempotency_no_rules_and_uninstall(self):
        script = str(Path(__file__).with_name("install.py"))
        source = Path(install.__file__).resolve().parents[1]

        # --no-rules skips creating feishu-memory.rules
        codex_no_rules = self.path / "codex_no_rules"
        codex_no_rules.mkdir()
        subprocess.run(
            [sys.executable, script, "--codex-home", str(codex_no_rules), "--no-rules"],
            check=True,
            capture_output=True,
        )
        rules_skip = codex_no_rules / "rules" / install.RULES_FILENAME
        self.assertFalse(rules_skip.exists())

        # Normal install generates rules idempotently and removes them on --uninstall-hooks
        codex = self.path / "codex_rules"
        codex.mkdir()
        cmd = [sys.executable, script, "--codex-home", str(codex)]
        subprocess.run(cmd, check=True, capture_output=True)
        rules_path = codex / "rules" / install.RULES_FILENAME
        self.assertTrue(rules_path.is_file())
        first_text = rules_path.read_text(encoding="utf-8")
        self.assertIn("# Managed by feishu-memory/scripts/install.py", first_text)
        self.assertIn(str(source / "scripts/mirror.py"), first_text)

        subprocess.run(cmd, check=True, capture_output=True)
        self.assertEqual(rules_path.read_text(encoding="utf-8"), first_text)

        codex_bin = _find_codex_bin()
        if codex_bin:
            for check_cmd in (
                ["lark-cli", "--profile", "agent-memory", "wiki", "+node-list"],
                ["python3", "scripts/mirror.py", "sync"],
            ):
                res = subprocess.run(
                    [codex_bin, "execpolicy", "check", "--rules", str(rules_path), *check_cmd],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(json.loads(res.stdout).get("decision"), "allow")

        subprocess.run([*cmd, "--uninstall-hooks"], check=True, capture_output=True)
        self.assertFalse(rules_path.exists())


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

    def test_relocates_and_rolls_back_codex_rules(self):
        rules_path = self.codex / "rules" / install.RULES_FILENAME
        install.update_codex_rules(rules_path, self.source, self.codex)
        original_rules = rules_path.read_bytes()

        # Preflight reports rules update without mutating it
        preflight_out = self.run_relocation()
        self.assertIn(str(rules_path), preflight_out)
        self.assertEqual(rules_path.read_bytes(), original_rules)

        # Late failure after rules replacement rolls back feishu-memory.rules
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

        # Successful relocation updates mirror.py path in feishu-memory.rules
        self.run_relocation("--apply")
        updated_text = rules_path.read_text(encoding="utf-8")
        self.assertNotIn(str(self.source / "scripts/mirror.py"), updated_text)
        self.assertIn(str(self.target / "scripts/mirror.py"), updated_text)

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
                    str(self.target / "scripts/mirror.py"),
                    "lint",
                    "--all",
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertEqual(json.loads(res.stdout).get("decision"), "allow")

        # Also verify relocating FROM a checkout path containing an apostrophe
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
        self.assertNotIn(str(self.target / "scripts/mirror.py"), third_text)
        self.assertIn(str(third / "scripts/mirror.py"), third_text)
        if codex_bin:
            res = subprocess.run(
                [
                    codex_bin,
                    "execpolicy",
                    "check",
                    "--rules",
                    str(rules_path),
                    "python3",
                    str(third / "scripts/mirror.py"),
                    "lint",
                    "--all",
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertEqual(json.loads(res.stdout).get("decision"), "allow")


class FailOpenCompactHookChecks(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        self.hook_script = str(Path(__file__).with_name("compact_hook.py"))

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

    def test_active_session_injects_once_per_checkpoint_on_agy_codex_and_claude(self):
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

        # First post-compaction call on Antigravity -> injects wakeup
        out1 = json.loads(self.run_hook("agy", {"conversationId": "conv-agy-1", "transcriptPath": str(transcript)}))
        self.assertIn("injectSteps", out1)
        msg = out1["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("核心协作准则 · 摘要.md", msg)
        self.assertIn("论文写作规范.md", msg)
        self.assertIn("模型能力与任务分配.md", msg)

        # Second call on the same checkpoint -> one-shot fuse returns {}
        out2 = json.loads(self.run_hook("agy", {"conversationId": "conv-agy-1", "transcriptPath": str(transcript)}))
        self.assertEqual(out2, {})

        # Codex PreCompact -> SessionStart(compact)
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

        # Claude PreCompact -> SessionStart(compact)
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

        # Repeated /feishu-memory must not swallow preceding checkpoint; partial trailing line waits for newline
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


class MirrorAndWriteHelpersChecks(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cache = self.root / "cache"

    def test_mermaid_extraction_handles_raw_and_escaped_arrows(self):
        xml_in = (
            '<h1 seq="auto">流程</h1>'
            '<whiteboard type="mermaid">flowchart LR\n  A["输入"] --> B["输出 & 校验"]</whiteboard>'
            '<whiteboard type="mermaid">graph TD\n  X --&gt; Y</whiteboard>'
        )
        out = mirror.prepare_mermaid_files(xml_in, self.root)
        self.assertIn('path="@./_mmd_0.mmd"', out)
        self.assertIn('path="@./_mmd_1.mmd"', out)
        # Validate resulting XML parses cleanly without escaping errors
        ET.fromstring(f"<root>{out}</root>")
        self.assertIn('A["输入"] --> B["输出 & 校验"]', (self.root / "_mmd_0.mmd").read_text(encoding="utf-8"))
        self.assertIn("X --> Y", (self.root / "_mmd_1.mmd").read_text(encoding="utf-8"))

    def test_dump_section_formats_draft_xml_and_roundtrips_write_section(self):
        m = mirror.Mirror(MIRROR_CONFIG, self.cache)
        m.manifest["nodes"] = {"tok1": _node("架构", path="架构.md", obj="obj1", rev=5)}
        m._refresh_tokens = MagicMock()
        doc_xml = (
            '<title id="t0">架构</title>'
            '<h1 id="h1" seq="auto" seq-marker="1.">设计</h1>'
            '<callout id="c1" icon="bulb"><p id="p1"><b>核心</b>：流水线调度。</p></callout>'
            '<table id="tbl1"><colgroup><col width="120"/><col width="240"/></colgroup>'
            '<thead><tr id="tr0"><th><p>项</p></th><th><p>值</p></th></tr></thead>'
            '<tbody><tr id="tr1"><td><p>A</p></td><td><p>1</p></td></tr>'
            '<tr id="tr2"><td><p>B</p></td><td><p>2</p></td></tr></tbody></table>'
            '<ul id="u1"><li id="l1">条目一</li><li id="l2">条目二</li></ul>'
            '<whiteboard id="w1" token="t1" type="mermaid">flowchart LR\n  A --&gt; B</whiteboard>'
            '<h1 id="h2">其他</h1><p id="p2">末尾<whiteboard id="w2" token="native9"/></p>'
        )
        mmd_contents = []

        def fake_cli(*args, cwd=None):
            if args[:2] == ("docs", "+fetch"):
                return {"document": {"revision_id": 5, "content": doc_xml}}
            if args[:2] == ("docs", "+update"):
                mmd_contents.append((Path(cwd) / "_mmd_0.mmd").read_text(encoding="utf-8"))
                return {"revision_id": 6, "warnings": []}
            return {}

        m.cli = fake_cli
        out_sec = self.root / "sec.xml"
        with redirect_stdout(StringIO()) as out:
            m.dump_section("架构", out_sec, heading="设计")
        summary = out.getvalue()
        self.assertIn("已导出：架构.md ->", summary)
        self.assertIn("rev=5, blocks=5, lines=", summary)
        self.assertNotIn("受保护资源", summary)

        dumped = out_sec.read_text(encoding="utf-8")
        self.assertNotIn("id=", dumped)
        self.assertNotIn("seq-marker", dumped)
        self.assertNotIn("token=", dumped)
        self.assertIn('<h1 seq="auto">设计</h1>', dumped)
        self.assertIn('<whiteboard type="mermaid">\nflowchart LR\n  A --> B\n</whiteboard>', dumped)
        lines = dumped.splitlines()
        self.assertEqual(sum(1 for ln in lines if ln.startswith("<tr>")), 3)
        self.assertEqual(sum(1 for ln in lines if ln.startswith("<li>")), 2)
        self.assertEqual(sum(1 for ln in lines if ln.startswith("<colgroup>")), 1)
        self.assertIn('<callout icon="bulb">', lines)

        with redirect_stdout(StringIO()) as wr_out:
            m.write_section("架构", out_sec, heading="设计")
        self.assertIn("写入完成：架构.md (base rev 5, warnings=[])", wr_out.getvalue())
        self.assertNotIn("[lint-warn]", wr_out.getvalue())
        self.assertEqual(mmd_contents, ["flowchart LR\n  A --> B\n"])

        out_full = self.root / "full.xml"
        with redirect_stdout(StringIO()) as full_out:
            m.dump_section("架构", out_full, dump_all=True, keep_ids=True)
        self.assertIn("受保护资源=1", full_out.getvalue())
        full_text = out_full.read_text(encoding="utf-8")
        self.assertIn('<title id="t0">架构</title>', full_text)
        self.assertIn('<h1 id="h1" seq="auto">设计</h1>', full_text)
        self.assertIn('token="t1"', full_text)
        extracted = mirror.prepare_mermaid_files(full_text, self.root)
        self.assertIn('path="@./_mmd_0.mmd"', extracted)

    def test_write_section_aborts_before_replacing_protected_resources(self):
        m = mirror.Mirror(MIRROR_CONFIG, self.cache)
        m.manifest["nodes"] = {"tok1": _node("架构", obj="obj1")}
        m._refresh_tokens = MagicMock()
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
                m.cli = MagicMock(return_value={"document": {"revision_id": 5, "content": doc_xml}})
                with self.assertRaisesRegex(SystemExit, f"{label}.*精确局部编辑"):
                    m.write_section("架构", payload, heading="设计")
                self.assertEqual(m.cli.call_count, 1)

    def test_concurrent_manifest_save_and_partial_pull_consistency(self):
        m = mirror.Mirror(MIRROR_CONFIG, self.cache)
        disk_entries = {
            "tok_a": _node("A", obj="oa", mod="10"),
            "tok_b": _node("B", obj="ob", mod="20", cmod="20", rev=9),
        }
        mirror.atomic_write_text(m.manifest_path, json.dumps({"nodes": disk_entries}))
        mem_entries = {
            "tok_a": _node("A", obj="oa", mod="10", cmod="10", rev=2),
            "tok_b": _node("B", obj="ob", mod="20"),
        }
        m._save(mem_entries, touched_tokens=["tok_a"])
        merged = json.loads(m.manifest_path.read_text(encoding="utf-8"))["nodes"]
        self.assertEqual((merged["tok_a"]["revision"], merged["tok_b"]["revision"]), (2, 9))

        # Stale worker must not regress newer disk revision/body, and lock timeout must abort save
        mirror.atomic_write_text(self.cache / "docs/A.md", "---\ntitle: A\nrevision: 12\n---\n\nNEW R12\n")
        merged["tok_a"].update({"modified": "30", "cached_modified": "30", "revision": 12})
        mirror.atomic_write_text(m.manifest_path, json.dumps({"nodes": merged}))
        stale = {"tok_a": _node("A", obj="oa", mod="10")}
        m.fetch = MagicMock(return_value=(10, "STALE R10\n"))
        m._fetch_and_write(stale, ["tok_a"])
        m._save(stale, touched_tokens=["tok_a"])
        self.assertIn("NEW R12", (self.cache / "docs/A.md").read_text(encoding="utf-8"))
        self.assertEqual(json.loads(m.manifest_path.read_text(encoding="utf-8"))["nodes"]["tok_a"]["revision"], 12)

        orig_lock = mirror.nonblocking_lock
        with (
            orig_lock(self.cache / ".manifest.lock", max_wait=0) as locked,
            patch.object(mirror, "nonblocking_lock", lambda p, max_wait=0.02: orig_lock(p, max_wait=max_wait)),
        ):
            self.assertTrue(locked)
            with redirect_stderr(StringIO()) as err:
                self.assertIsNone(m._save({"only": stale["tok_a"]}))
        self.assertIn("未取得缓存锁", err.getvalue())
        self.assertIn("tok_a", json.loads(m.manifest_path.read_text(encoding="utf-8"))["nodes"])
        self.assertNotIn("only", json.loads(m.manifest_path.read_text(encoding="utf-8"))["nodes"])

        # Scoped pull cleans deleted pages and moves renamed pages outside pull scope
        p_cache = self.root / "scoped"
        pm = mirror.Mirror(MIRROR_CONFIG, p_cache)
        init = {
            "keep": _node("Keep", obj="keep", cmod="1", rev=1),
            "move": _node("Old", obj="move", cmod="1", rev=1),
            "gone": _node("Next", obj="gone", cmod="1", rev=1),
        }
        for tok, ent in init.items():
            mirror.atomic_write_text(p_cache / "docs" / ent["path"], f"{tok} body\n")
        mirror.atomic_write_text(pm.manifest_path, json.dumps({"nodes": init}))
        pm.manifest["nodes"] = init
        scanned = {
            "keep": {**init["keep"], "modified": "2"},
            "move": {**init["move"], "title": "Next", "path": "Next.md"},
        }
        pm.scan = MagicMock(return_value=(scanned, [("changed", "keep"), ("moved", "move")], ["gone"]))
        pm.fetch = MagicMock(return_value=(2, "updated keep\n"))
        pm.pull(only=["keep"], summary=True)
        self.assertFalse((p_cache / "docs/Old.md").exists())
        self.assertIn("move body", (p_cache / "docs/Next.md").read_text(encoding="utf-8"))
        self.assertNotIn("gone", json.loads(pm.manifest_path.read_text(encoding="utf-8"))["nodes"])

        # pull --doc on a deleted remote page cleans local residue before exiting
        pm.scan = MagicMock(return_value=({"keep": scanned["keep"]}, [], ["move"]))
        with self.assertRaisesRegex(SystemExit, "未找到页面：Next"):
            pm.pull(only=["Next"])
        self.assertFalse((p_cache / "docs/Next.md").exists())
        self.assertNotIn("move", json.loads(pm.manifest_path.read_text(encoding="utf-8"))["nodes"])

        # Stale directory generation must not drop newly added sibling nodes or revert renames
        g_cache = self.root / "gen"
        w1 = mirror.Mirror(MIRROR_CONFIG, g_cache)
        w1._commit({"a": _node("A", obj="oa", cmod="1", rev=1)}, fetched={"a": (1, "a1\n")})
        stale_w = mirror.Mirror(MIRROR_CONFIG, g_cache)
        w2 = mirror.Mirror(MIRROR_CONFIG, g_cache)
        w2._commit(
            {"a": _node("RenamedA", obj="oa", cmod="1", rev=1), "b": _node("B", obj="ob", cmod="1", rev=1)},
            fetched={"b": (1, "b1\n")},
        )
        stale_w._commit({"a": _node("A", obj="oa", mod="2")}, fetched={"a": (2, "a2\n")})
        g_nodes = json.loads((g_cache / "manifest.json").read_text(encoding="utf-8"))["nodes"]
        self.assertIn("b", g_nodes)
        self.assertEqual((g_nodes["a"]["path"], g_nodes["a"]["revision"]), ("RenamedA.md", 2))
        self.assertIn("a2", (g_cache / "docs/RenamedA.md").read_text(encoding="utf-8"))

    def test_write_commands_validate_draft_base_before_update(self):
        m = mirror.Mirror(MIRROR_CONFIG, self.cache)
        m.manifest["nodes"] = {"tok": _node("Page", obj="obj", rev=3)}
        mirror.atomic_write_text(self.cache / "docs/Page.md", "cached\n")
        doc_xml = (
            '<title>Page</title><h1 id="h1">Section</h1>'
            '<table id="tbl"><tbody><tr><td><p id="p1">k</p></td></tr></tbody></table>'
        )
        payload = self.root / "sec.xml"
        payload.write_text("<h1>Section</h1><p>ok</p>", encoding="utf-8")
        m._refresh_tokens = MagicMock()

        for fn, args, kw in (
            (m.write_section, ("tok", payload), {"heading": "Section"}),
            (m.upsert_table_row, ("tok", "k", ["k2"]), {}),
        ):
            m.cli = MagicMock(return_value={"document": {"revision_id": 5, "content": doc_xml}})
            with self.assertRaisesRegex(SystemExit, "本地缓存基准 3"):
                fn(*args, **kw)
            with self.assertRaisesRegex(SystemExit, "预期基准 4"):
                fn(*args, **kw, expected_rev=4, force_latest=True)
            self.assertEqual(m.cli.call_count, 2)
            m.cli = MagicMock(side_effect=[{"document": {"revision_id": 5, "content": doc_xml}}, {}])
            fn(*args, **kw, expected_rev=5)
            self.assertEqual(m.cli.call_count, 2)
            m.cli = MagicMock(side_effect=[{"document": {"revision_id": 5, "content": doc_xml}}, {}])
            fn(*args, **kw, force_latest=True)
            self.assertEqual(m.cli.call_count, 2)

    def test_upsert_table_row_aborts_before_rebuilding_table_with_resources(self):
        m = mirror.Mirror(MIRROR_CONFIG, self.cache)
        m.manifest["nodes"] = {"tok1": _node("索引", obj="obj1")}
        m._refresh_tokens = MagicMock()
        doc_xml = (
            '<title id="t">索引</title><table id="tbl1"><tbody><tr><td><p>现有行</p></td>'
            '<td><sheet id="sheet1" token="book1" sheet-id="s1"/></td></tr></tbody></table>'
        )
        m.cli = MagicMock(return_value={"document": {"revision_id": 7, "content": doc_xml}})
        with self.assertRaisesRegex(SystemExit, "<sheet>.*精确局部编辑"):
            m.upsert_table_row("索引", "新行", ["新行", "内容"])
        self.assertEqual(m.cli.call_count, 1)

    def test_upsert_table_row_updates_and_appends_preserving_colgroup(self):
        m = mirror.Mirror(MIRROR_CONFIG, self.cache)
        m.manifest["nodes"] = {"tok1": {"title": "索引", "path": "索引.md", "obj": "obj1", "type": "docx"}}
        sample_xml = (
            '<title id="t">索引</title>'
            '<table id="tbl1"><colgroup><col width="180"/><col width="400"/></colgroup>'
            '<thead><tr><th background-color="light-gray"><p id="p0">项目</p></th>'
            '<th background-color="light-gray"><p id="p1">状态</p></th></tr></thead>'
            '<tbody><tr><td vertical-align="top"><p id="p2">TorchOmni</p></td>'
            '<td vertical-align="top"><p id="p3">旧状态</p></td></tr>'
            '<tr><td><p id="p4"><a href="https://feishu.cn/sheets/x">参考表格</a></p></td>'
            '<td><whiteboard type="mermaid">graph TD\n  X --&gt; Y</whiteboard></td></tr></tbody></table>'
        )
        calls = []

        def fake_cli(*args, cwd=None):
            calls.append((args, cwd))
            if args[:2] == ("docs", "+fetch"):
                return {"document": {"revision_id": 7, "content": sample_xml}}
            if args[:2] == ("docs", "+update"):
                written = (Path(cwd) / "_table.xml").read_text(encoding="utf-8")
                calls.append(("WRITTEN_XML", written))
                return {"revision_id": 8, "warnings": []}
            return {}

        m.cli = fake_cli
        m._refresh_tokens = MagicMock()
        m.upsert_table_row(
            "索引", "TorchOmni", ['<a href="https://feishu.cn/wiki/x">TorchOmni</a>', "<b>已更新</b> & 正常"]
        )
        written_xml = dict(c for c in calls if c[0] == "WRITTEN_XML")["WRITTEN_XML"]
        self.assertIn('<col width="180"', written_xml)
        self.assertIn('vertical-align="top"', written_xml)
        self.assertIn("<b>已更新</b>", written_xml)
        self.assertIn('<a href="https://feishu.cn/sheets/x">参考表格</a>', written_xml)
        self.assertIn('<whiteboard type="mermaid">graph TD\n  X --&gt; Y</whiteboard>', written_xml)

    def test_write_section_resolves_trailing_list_item_sibling_id(self):
        m = mirror.Mirror(MIRROR_CONFIG, self.cache)
        m.manifest["nodes"] = {"tok1": {"title": "协议", "path": "协议.md", "obj": "obj1", "type": "docx"}}
        doc_xml = (
            '<title id="t">协议</title>'
            '<h1 id="h1">第一部分</h1><whiteboard type="mermaid" id="w1">graph TD\n  X --&gt; Y</whiteboard>'
            '<ol><li id="li1">条目一</li><li id="li2">条目二</li></ol>'
            '<h1 id="h2">第二部分</h1><p id="p2">末尾</p>'
        )
        captured = []

        def fake_cli(*args, cwd=None):
            captured.append(args)
            if args[:2] == ("docs", "+fetch"):
                return {"document": {"revision_id": 3, "content": doc_xml}}
            return {"revision_id": 4, "warnings": []}

        m.cli = fake_cli
        m._refresh_tokens = MagicMock()
        sec_file = self.root / "sec.xml"
        sec_file.write_text("<h1>第一部分</h1><p>更新后</p>", encoding="utf-8")
        m.write_section("协议", sec_file, heading="第一部分")
        update_call = next(c for c in captured if c[:2] == ("docs", "+update"))
        self.assertIn("--start-block-id", update_call)
        self.assertEqual(update_call[update_call.index("--start-block-id") + 1], "h1")
        self.assertEqual(update_call[update_call.index("--end-block-id") + 1], "li2")

    def test_refresh_tokens_avoids_wiki_scan(self):
        m = mirror.Mirror(MIRROR_CONFIG, self.cache)
        m.manifest["nodes"] = {
            "tok1": _node("Alpha", path="Alpha.md", obj="obj1", mod="10", cmod="10", rev=3),
            "tok2": _node("Beta", path="Beta.md", obj="obj2", mod="20", cmod="20", rev=5),
        }
        m.scan = MagicMock(side_effect=AssertionError("scan() must not be called"))

        def fake_cli(*args, cwd=None):
            if args[:3] == ("drive", "metas", "batch_query"):
                return {"metas": [{"doc_token": "obj1", "latest_modify_time": "99"}]}
            if args[:2] == ("docs", "+fetch"):
                return {"document": {"revision_id": 4, "content": "# Alpha\n\nUpdated body"}}
            return {}

        m.cli = fake_cli
        with redirect_stdout(StringIO()) as out:
            m._refresh_tokens(["tok1"])
        self.assertIn("更新 1 页，移除 0 页", out.getvalue())
        self.assertFalse(m.scan.called)
        self.assertIn("Updated body", (self.cache / "docs/Alpha.md").read_text(encoding="utf-8"))
        saved = json.loads(m.manifest_path.read_text(encoding="utf-8"))["nodes"]
        self.assertEqual(
            (saved["tok1"]["revision"], saved["tok1"]["modified"], saved["tok1"]["cached_modified"]), (4, "99", "99")
        )
        self.assertEqual(saved["tok2"]["revision"], 5)

        # Subsequent status() sees matching modified/cached_modified and reports up to date
        m.scan = lambda: mirror.plan(
            m.manifest["nodes"],
            [
                {
                    "node_token": "tok1",
                    "obj_token": "obj1",
                    "obj_type": "docx",
                    "title": "Alpha",
                    "parent_node_token": "",
                },
                {
                    "node_token": "tok2",
                    "obj_token": "obj2",
                    "obj_type": "docx",
                    "title": "Beta",
                    "parent_node_token": "",
                },
            ],
            {"tok1": "Alpha.md", "tok2": "Beta.md"},
            {"obj1": "99", "obj2": "20"},
        )
        with redirect_stdout(StringIO()) as status_out:
            m.status()
        self.assertIn("up to date (2 pages)", status_out.getvalue())

        # Unindexed token falls back safely to pull(only=..., summary=True)
        m.pull = MagicMock()
        m._refresh_tokens(["tok_new"])
        m.pull.assert_called_once_with(only=["tok_new"], summary=True)

    def test_raw_subcommand_writes_output_and_handles_auth(self):
        m = mirror.Mirror(MIRROR_CONFIG, self.cache)
        recorded = []
        large_body = "x" * 400
        ok_payload = json.dumps({"ok": True, "data": {"document": {"revision_id": 48, "content": large_body}}})

        def fake_run(cmd, capture_output=True, text=True, cwd=None):
            recorded.append((cmd, cwd))
            return subprocess.CompletedProcess(cmd, 0, stdout=ok_payload, stderr="")

        out_file = self.root / "raw/p1.json"
        with patch.object(mirror.subprocess, "run", fake_run), redirect_stdout(StringIO()) as out:
            m.raw(["--", "docs", "+fetch", "--doc", "obj1", "--detail", "full"], out_path=out_file)
        summary = out.getvalue().strip()
        self.assertLessEqual(len(summary), 120)
        self.assertIn("saved ", summary)
        self.assertIn("ok=true", summary)
        self.assertIn("rev=48", summary)
        self.assertNotIn(large_body, summary)
        self.assertEqual(out_file.read_text(encoding="utf-8"), ok_payload)
        self.assertEqual(
            recorded[0][0],
            ["lark-cli", "--profile", "p", "docs", "+fetch", "--doc", "obj1", "--detail", "full", "--as", "user"],
        )

        # auth and --no-user do not append --as user
        recorded.clear()

        def fake_auth(cmd, capture_output=True, text=True, cwd=None):
            recorded.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout='{"ok": true, "data": {"authed": true}}', stderr="")

        with patch.object(mirror.subprocess, "run", fake_auth), redirect_stdout(StringIO()) as out:
            m.raw(["auth", "status"])
            m.raw(["docs", "+search", "--query", "abc"], no_user=True)
        self.assertEqual(recorded[0], ["lark-cli", "--profile", "p", "auth", "status"])
        self.assertEqual(recorded[1], ["lark-cli", "--profile", "p", "docs", "+search", "--query", "abc"])

        # Error JSON writes file when --out is given and exits non-zero
        err_file = self.root / "raw/err.json"

        def fake_err(cmd, capture_output=True, text=True, cwd=None):
            return subprocess.CompletedProcess(
                cmd, 1, stdout='{"ok": false, "error": {"message": "forbidden"}}', stderr=""
            )

        with patch.object(mirror.subprocess, "run", fake_err), self.assertRaisesRegex(SystemExit, "forbidden"):
            m.raw(["docs", "+fetch", "--doc", "bad"], out_path=err_file)
        self.assertIn("forbidden", err_file.read_text(encoding="utf-8"))

        # End-to-end subprocess CLI test for raw --out ... -- <flags>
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
        sub_res = subprocess.run(
            [
                sys.executable,
                str(Path(__file__).with_name("mirror.py")),
                "--mirror",
                str(self.cache),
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

    def test_batch_spec_file_executes_mixed_ops_with_dedup_refresh(self):
        m = mirror.Mirror(MIRROR_CONFIG, self.cache)
        m.manifest["nodes"] = {
            "tokA": _node("PageA", path="PageA.md", obj="objA", mod="10", cmod="10", rev=2),
            "tokB": _node("PageB", path="PageB.md", obj="objB", mod="20", cmod="20", rev=7),
        }
        m.scan = MagicMock(side_effect=AssertionError("scan() must not be called during batch"))

        state = {
            "objA": {"rev": 2, "xml": '<title id="tA">PageA</title><h1 id="hA">S1</h1><p id="pA">old</p>'},
            "objB": {
                "rev": 7,
                "xml": (
                    '<title id="tB">PageB</title>'
                    '<table id="tblB"><tbody>'
                    '<tr><td><p id="k0">init</p></td><td><p id="v0">0</p></td></tr>'
                    "</tbody></table>"
                ),
            },
        }
        table_writes = []

        def fake_cli(*args, cwd=None):
            if args[:2] == ("docs", "+fetch"):
                doc_id = args[args.index("--doc") + 1]
                return {"document": {"revision_id": state[doc_id]["rev"], "content": state[doc_id]["xml"]}}
            if args[:2] == ("docs", "+update"):
                doc_id = args[args.index("--doc") + 1]
                content_arg = args[args.index("--content") + 1]
                written = (Path(cwd) / content_arg.lstrip("@./")).read_text(encoding="utf-8")
                state[doc_id]["rev"] += 1
                if doc_id == "objB":
                    table_writes.append(written)
                    updated_tbl = written.replace("<table>", '<table id="tblB">', 1)
                    state[doc_id]["xml"] = f'<title id="tB">PageB</title>{updated_tbl}'
                return {"revision_id": state[doc_id]["rev"], "warnings": []}
            return {}

        m.cli = fake_cli
        m._refresh_tokens = MagicMock()

        sec_xml = self.root / "sec_a.xml"
        sec_xml.write_text("<h1>S1</h1><p>new body</p>", encoding="utf-8")
        raw_out = self.root / "batch_raw.json"
        spec_file = self.root / "ops.json"
        spec_file.write_text(
            json.dumps(
                {
                    "ops": [
                        {"op": "write-section", "doc": "PageA", "heading": "S1", "xml_file": str(sec_xml)},
                        {"op": "upsert-table-row", "doc": "PageB", "key": "r1", "cells": ["r1", "v1"]},
                        {"op": "upsert-table-row", "doc": "PageB", "key": "r2", "cells": ["r2", "v2"]},
                        {"op": "raw", "args": ["docs", "+fetch", "--doc", "objA"], "out": str(raw_out)},
                    ]
                }
            ),
            encoding="utf-8",
        )

        def fake_raw_run(cmd, capture_output=True, text=True, cwd=None):
            return subprocess.CompletedProcess(
                cmd, 0, stdout=json.dumps({"ok": True, "data": {"document": {"revision_id": 3}}}), stderr=""
            )

        cfg = self.root / "cfg.json"
        cfg.write_text(json.dumps(MIRROR_CONFIG), encoding="utf-8")
        with (
            patch.object(mirror.subprocess, "run", fake_raw_run),
            redirect_stdout(StringIO()) as out,
        ):
            m.batch(spec_file)

        batch_out = out.getvalue()
        self.assertIn("batch complete: 4 ops", batch_out)
        self.assertFalse(m.scan.called)
        self.assertEqual(len(table_writes), 2)
        self.assertIn("r1", table_writes[1])
        self.assertIn("r2", table_writes[1])
        m._refresh_tokens.assert_called_once_with(["tokA", "tokB"])
        self.assertTrue(raw_out.is_file())

        # Also verify CLI main() dispatches batch and raw subcommands
        with (
            patch.object(mirror, "CONFIG", cfg),
            patch.object(mirror.subprocess, "run", fake_raw_run),
            patch.object(
                sys,
                "argv",
                [
                    "mirror.py",
                    "--mirror",
                    str(self.cache),
                    "raw",
                    "--out",
                    str(raw_out),
                    "--",
                    "docs",
                    "+fetch",
                    "--doc",
                    "objA",
                ],
            ),
            redirect_stdout(StringIO()) as cli_out,
        ):
            mirror.main()
        self.assertIn("saved ", cli_out.getvalue())

        cli_batch_spec = self.root / "cli_ops.json"
        cli_batch_spec.write_text(
            json.dumps([{"op": "raw", "args": ["docs", "+fetch", "--doc", "objA"], "out": str(raw_out)}]),
            encoding="utf-8",
        )
        with (
            patch.object(mirror, "CONFIG", cfg),
            patch.object(mirror.subprocess, "run", fake_raw_run),
            patch.object(
                sys, "argv", ["mirror.py", "--mirror", str(self.cache), "batch", "--spec-file", str(cli_batch_spec)]
            ),
            redirect_stdout(StringIO()) as batch_cli_out,
        ):
            mirror.main()
        self.assertIn("batch complete: 1 ops", batch_cli_out.getvalue())

        # Validation errors for unknown op and missing required keys
        bad_specs = [
            ([{"op": "unknown-op"}], "不支持的 batch op"),
            ([{"op": "write-section", "heading": "S1", "xml_file": str(sec_xml)}], "缺少必填字段：doc"),
            ([{"op": "write-section", "doc": "PageA", "heading": "S1"}], "缺少必填字段：xml_file"),
            ([{"op": "write-section", "doc": "PageA", "xml_file": str(sec_xml)}], "需要 heading 或 all=true"),
            ([{"op": "upsert-table-row", "key": "r1", "cells": ["a"]}], "缺少必填字段：doc"),
            ([{"op": "upsert-table-row", "doc": "PageB", "cells": ["a"]}], "缺少必填字段：key"),
            ([{"op": "upsert-table-row", "doc": "PageB", "key": "r1", "cells": []}], "cells 必须是非空数组"),
            ([{"op": "raw", "args": []}], "args 必须是非空数组"),
        ]
        bad_spec_file = self.root / "bad_ops.json"
        for ops_list, expected_msg in bad_specs:
            bad_spec_file.write_text(json.dumps({"ops": ops_list}), encoding="utf-8")
            with self.subTest(ops=ops_list), self.assertRaisesRegex(SystemExit, expected_msg):
                m.batch(bad_spec_file)

    def test_batch_dump_section_and_lint_xml_files(self):
        m = mirror.Mirror(MIRROR_CONFIG, self.cache)
        m.manifest["nodes"] = {"tokA": _node("PageA", path="PageA.md", obj="objA", rev=3)}
        m.cli = MagicMock(
            return_value={
                "document": {
                    "revision_id": 3,
                    "content": '<title id="t">PageA</title><h1 id="h1">S1</h1><p id="p1"><b>结论</b>：双缓冲流水线将搬运延迟隐藏到计算窗口内。</p>',
                }
            }
        )
        dumped_xml = self.root / "dumped.xml"
        spec = self.root / "dump_lint_ops.json"
        spec.write_text(
            json.dumps(
                {
                    "ops": [
                        {"op": "dump-section", "doc": "PageA", "heading": "S1", "out": str(dumped_xml)},
                        {"op": "lint", "xml_files": [str(dumped_xml)], "doc": "PageA", "strict": True},
                    ]
                }
            ),
            encoding="utf-8",
        )
        with redirect_stdout(StringIO()) as out:
            m.batch(spec)
        text = out.getvalue()
        self.assertIn("已导出：PageA.md ->", text)
        self.assertIn("xml lint clean: 1 files (2 logical lines)", text)
        self.assertIn("batch complete: 2 ops", text)

        for bad_op, msg in (
            ([{"op": "dump_section", "doc": "PageA", "out": str(dumped_xml)}], "需要 heading 或 all=true"),
            ([{"op": "lint", "xml_files": []}], "xml_files 必须是非空数组"),
        ):
            spec.write_text(json.dumps({"ops": bad_op}), encoding="utf-8")
            with self.subTest(op=bad_op), self.assertRaisesRegex(SystemExit, msg):
                m.batch(spec)


class XmlAndMarkdownLintChecks(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cache = self.root / "cache"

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
        self.assertEqual(mirror.lint_xml_payload(clean_xml, page_path="ElasticFusers/实验.md"), [])

        exempt_xml = "<p>测试通过，不代表上线可用；想一想为什么？</p>"
        self.assertEqual(mirror.lint_xml_payload(exempt_xml, page_path="知识与协作入口/Agent 记忆/写作规范.md"), [])
        quiz_xml = "<p>先猜一猜下一阶段显存会如何变化？</p>"
        self.assertEqual(mirror.lint_xml_payload(quiz_xml, page_path="记忆系统/交互学习｜双缓冲.md"), [])

    def test_lint_xml_payload_l1_soft_warnings_return_without_abort(self):
        warns = mirror.lint_xml_payload("<p>回归通过，不能外推至全部并发场景。</p>", page_path="项目.md")
        self.assertEqual(len(warns), 1)
        self.assertIn("anti_disclaimer", warns[0])
        self.assertIn("不能外推", warns[0])

        # 245 chars is below the 260 single-paragraph threshold; 270 chars triggers L1 soft warning
        self.assertEqual(mirror.lint_xml_payload(f"<p>{'字' * 245}</p>"), [])
        wall_warns = mirror.lint_xml_payload(f"<p>{'字' * 270}</p>")
        self.assertTrue(any("anti_text_wall" in w for w in wall_warns))

        # Nested <b> satisfies bold requirement
        self.assertEqual(mirror.lint_xml_payload(f'<p><a href="https://x"><b>结论</b></a>：{"字" * 270}</p>'), [])

        # 4 consecutive > 110 chars without <b> triggers L1 soft warning; heading breaks run
        four_paras = "".join(f"<p>{'段' * 115}</p>" for _ in range(4))
        self.assertTrue(any("anti_text_wall" in w for w in mirror.lint_xml_payload(four_paras)))
        broken_run = f"<p>{'段' * 115}</p><p>{'段' * 115}</p><h2>小节</h2><p>{'段' * 115}</p><p>{'段' * 115}</p>"
        self.assertEqual(mirror.lint_xml_payload(broken_run), [])

        # Soft fragment (5-6 chars / dangling colon) & quiz phrase return L1 warnings
        for soft_xml in (
            "<h2>是否兼容？</h2><p>完全可以。</p>",
            "<h2>失败原因</h2><p>可能有三个原因：</p>",
            "<p>不妨想一想为什么这里会阻塞。</p>",
        ):
            with self.subTest(soft_xml=soft_xml):
                frag_warns = mirror.lint_xml_payload(soft_xml, page_path="普通页.md")
                self.assertTrue(any("anti_fragment_and_quiz" in w for w in frag_warns))

        # Soft cell thresholds: index (190 chars, 2 <br>, 4 <a>) and tech (320 chars, 4 <br>)
        index_soft_chars = (
            "<table><thead><tr><th>页面</th><th>内容摘要</th></tr></thead>"
            f"<tbody><tr><td><p>首页</p></td><td><p>{'摘' * 195}</p></td></tr></tbody></table>"
        )
        self.assertTrue(any("anti_fat_cell" in w for w in mirror.lint_xml_payload(index_soft_chars)))

        index_soft_links = (
            "<table><thead><tr><th>主题</th><th>按任务查找</th></tr></thead>"
            "<tbody><tr><td><p>模块</p></td><td><p>"
            + "".join(f'<a href="https://x/{i}">L{i}</a>' for i in range(5))
            + "</p></td></tr></tbody></table>"
        )
        self.assertTrue(any("anti_fat_cell" in w for w in mirror.lint_xml_payload(index_soft_links)))

        tech_over_br = (
            "<table><thead><tr><th>配置</th><th>结果</th></tr></thead>"
            "<tbody><tr><td><p>A</p></td><td><p>1<br/>2<br/>3<br/>4<br/>5<br/>6</p></td></tr></tbody></table>"
        )
        self.assertTrue(any("anti_fat_cell" in w for w in mirror.lint_xml_payload(tech_over_br)))

        tech_soft_chars = (
            "<table><thead><tr><th>配置</th><th>结果</th></tr></thead>"
            f"<tbody><tr><td><p>A</p></td><td><p>{'数' * 330}</p></td></tr></tbody></table>"
        )
        self.assertTrue(any("anti_fat_cell" in w for w in mirror.lint_xml_payload(tech_soft_chars)))

        # Regular bloat (> 420, <= 750) returns L1 warning without abort
        med_items = "<ul>" + "".join(f"<li>条目 {i}</li>" for i in range(421)) + "</ul>"
        self.assertTrue(
            any("anti_append_bloat" in w for w in mirror.lint_xml_payload(med_items, page_path="普通页面.md"))
        )

    def test_lint_xml_payload_l0_hard_blocks_and_exemptions(self):
        for orphan_xml in (
            "<h2>是否兼容？</h2><p>不是。</p>",
            "<h1>确认？</h1><p>是的。</p>",
            "<h3>结论</h3><p>不可行。</p>",
        ):
            with self.subTest(orphan_xml=orphan_xml), self.assertRaises(SystemExit) as ctx:
                mirror.lint_xml_payload(orphan_xml, page_path="普通页.md")
            self.assertIn("hard_orphan_fragment", str(ctx.exception))

        many_items = "<ul>" + "".join(f"<li>条目 {i}</li>" for i in range(751)) + "</ul>"
        with self.assertRaises(SystemExit) as ctx:
            mirror.lint_xml_payload(many_items, page_path="普通页面.md")
        self.assertIn("hard_extreme_bloat", str(ctx.exception))

        # Exempt pages pass both soft and hard bloat checks
        for exempt_path in (
            "ElasticFusers/历史归档/早期记录.md",
            "模型推理优化实践/Hy-image3.5/部署配置快照.md",
            "写作与表达/技术写作学习指南.md",
        ):
            self.assertEqual(mirror.lint_xml_payload(many_items, page_path=exempt_path), [])

        index_hard_chars = (
            "<table><thead><tr><th>页面</th><th>内容摘要</th></tr></thead>"
            f"<tbody><tr><td><p>首页</p></td><td><p>{'摘' * 385}</p></td></tr></tbody></table>"
        )
        with self.assertRaises(SystemExit) as ctx:
            mirror.lint_xml_payload(index_hard_chars)
        self.assertIn("hard_extreme_bloat", str(ctx.exception))

        index_hard_links = (
            "<table><thead><tr><th>主题</th><th>按任务查找</th></tr></thead>"
            "<tbody><tr><td><p>模块</p></td><td><p>"
            + "".join(f'<a href="https://x/{i}">L{i}</a>' for i in range(9))
            + "</p></td></tr></tbody></table>"
        )
        with self.assertRaises(SystemExit) as ctx:
            mirror.lint_xml_payload(index_hard_links)
        self.assertIn("hard_extreme_bloat", str(ctx.exception))

        tech_hard_chars = (
            "<table><thead><tr><th>配置</th><th>结果</th></tr></thead>"
            f"<tbody><tr><td><p>A</p></td><td><p>{'数' * 655}</p></td></tr></tbody></table>"
        )
        with self.assertRaises(SystemExit) as ctx:
            mirror.lint_xml_payload(tech_hard_chars)
        self.assertIn("hard_extreme_bloat", str(ctx.exception))

    def test_write_section_and_upsert_table_row_tiered_gate(self):
        m = mirror.Mirror(MIRROR_CONFIG, self.cache)
        m.manifest["nodes"] = {"tok1": _node("目标页", path="目标页.md", obj="obj1")}
        m._refresh_tokens = MagicMock()

        long_existing = "".join(f'<p id="p{i}">已有 {i}</p>' for i in range(745))
        doc_xml = (
            '<title id="t">目标页</title><h1 id="h1">章节</h1><p id="p0">旧</p>'
            f'<h1 id="h2">其余</h1>{long_existing}'
            '<table id="tbl1"><thead><tr><th>配置</th><th>指标</th></tr></thead>'
            "<tbody><tr><td><p>k1</p></td><td><p>v1</p></td></tr></tbody></table>"
        )
        sec_file = self.root / "sec.xml"
        sec_file.write_text("<h1>章节</h1>" + "".join(f"<p>新增 {i}</p>" for i in range(10)), encoding="utf-8")
        m.cli = MagicMock(return_value={"document": {"revision_id": 2, "content": doc_xml}})
        with self.assertRaises(SystemExit) as ctx:
            m.write_section("目标页", sec_file, heading="章节")
        self.assertIn("hard_extreme_bloat", str(ctx.exception))
        self.assertEqual(m.cli.call_count, 1)

        # L0 orphan fragment aborts write_section before docs +update
        sec_file.write_text("<h1>章节</h1><p>不是。</p>", encoding="utf-8")
        m.cli = MagicMock(return_value={"document": {"revision_id": 2, "content": doc_xml}})
        with self.assertRaises(SystemExit) as ctx:
            m.write_section("目标页", sec_file, heading="章节")
        self.assertIn("hard_orphan_fragment", str(ctx.exception))
        self.assertEqual(m.cli.call_count, 1)

        # L0 table cell bloat aborts upsert_table_row before docs +update
        m.cli = MagicMock(return_value={"document": {"revision_id": 2, "content": doc_xml}})
        with self.assertRaises(SystemExit) as ctx:
            m.upsert_table_row("目标页", "k2", ["k2", "超" * 655])
        self.assertIn("hard_extreme_bloat", str(ctx.exception))
        self.assertEqual(m.cli.call_count, 1)

        # L1 soft warnings do not block write_section; docs +update executes and prints [lint-warn]
        short_doc_xml = (
            '<title id="t">目标页</title><h1 id="h1">章节</h1><p id="p0">旧</p>'
            '<table id="tbl1"><thead><tr><th>配置</th><th>指标</th></tr></thead>'
            "<tbody><tr><td><p>k1</p></td><td><p>v1</p></td></tr></tbody></table>"
        )
        sec_file.write_text(f"<h1>章节</h1><p>{'长' * 270}</p><p>结论成立，不能外推到未测平台。</p>", encoding="utf-8")
        calls = []

        def ok_cli(*args, cwd=None):
            calls.append(args)
            if args[:2] == ("docs", "+fetch"):
                return {"document": {"revision_id": 2, "content": short_doc_xml}}
            return {"revision_id": 3, "warnings": []}

        m.cli = ok_cli
        with redirect_stdout(StringIO()) as out:
            m.write_section("目标页", sec_file, heading="章节")
        ws_out = out.getvalue()
        self.assertTrue(any(c[:2] == ("docs", "+update") for c in calls))
        self.assertIn("写入完成：目标页.md", ws_out)
        self.assertIn("[lint-warn] [anti_disclaimer]", ws_out)
        self.assertIn("[lint-warn] [anti_text_wall]", ws_out)
        m._refresh_tokens.assert_called_with(["tok1"])

        # L1 soft warning in upsert_table_row proceeds and prints [lint-warn]
        calls.clear()
        with redirect_stdout(StringIO()) as out:
            m.upsert_table_row("目标页", "k2", ["k2", "v2，不能外推至全量流量。"])
        tbl_out = out.getvalue()
        self.assertTrue(any(c[:2] == ("docs", "+update") for c in calls))
        self.assertIn("表格追加行完成：目标页.md [k2]", tbl_out)
        self.assertIn("[lint-warn] [anti_disclaimer]", tbl_out)

    def test_mirror_lint_markdown_scanning(self):
        m = mirror.Mirror(MIRROR_CONFIG, self.cache)
        docs = self.cache / "docs"
        nodes = {
            "clean": _node("Clean", path="Clean.md"),
            "warn": _node("WarnOnly", path="WarnOnly.md"),
            "stub": {**_node("SheetStub", path="SheetStub.md"), "type": "sheet"},
            "arch": _node("Old", path="历史归档/Old.md"),
            "cold": _node("Nov", path="论文/每日导读/2026-11/2026-11-06.md"),
            "bad": _node("Bad", path="Bad.md"),
        }
        m.manifest["nodes"] = nodes
        mirror.atomic_write_text(m.manifest_path, json.dumps({"nodes": nodes}))

        mirror.atomic_write_text(
            docs / "Clean.md",
            "---\ntitle: Clean\n---\n\n<title>Clean</title>\n\n"
            "**核心结论**：功能正常。行内代码 `不能据此` 与代码块均豁免。\n\n"
            "```python\n# 不代表真实结果，简化伪代码\n```\n\n"
            "| 主题 | 按任务查找 |\n|-|-|\n"
            "| [入口](https://a) | [子页1](https://b) · [子页2](https://c) |\n",
        )
        mirror.atomic_write_text(
            docs / "WarnOnly.md",
            "---\ntitle: WarnOnly\n---\n\n# 原因分析\n\n可能有三个原因：\n\n"
            + f"{'长' * 270}\n\n"
            + "实验通过，不能外推到生产；先猜一猜结果。\n\n"
            + "| 页面 | 内容摘要 |\n|-|-|\n"
            + f"| 索引 | {'超' * 195} |\n",
        )
        mirror.atomic_write_text(docs / "SheetStub.md", "本轮未验证\n")
        mirror.atomic_write_text(docs / "历史归档/Old.md", "历史说明，不能外推。\n\n" + "- 内容行\n" * 860)
        mirror.atomic_write_text(docs / "论文/每日导读/2026-11/2026-11-06.md", "仅用于筛选。\n")
        mirror.atomic_write_text(
            docs / "Bad.md",
            "---\ntitle: Bad\n---\n\n# 为什么失败\n\n不是。\n\n"
            + "实验通过，不代表线上稳定。\n\n"
            + "| 页面 | 内容摘要 |\n|-|-|\n"
            + f"| 索引 | {'超' * 385} |\n",
        )

        with redirect_stdout(StringIO()) as out:
            m.lint(only=["Clean"])
        self.assertIn("lint clean (1 pages)", out.getvalue())

        # Default mode passes L1-only pages with exit 0; --strict exits 1
        with redirect_stdout(StringIO()) as out:
            m.lint(only=["WarnOnly"])
        warn_out = out.getvalue()
        self.assertIn("[L1-warn] WarnOnly.md: [anti_disclaimer]", warn_out)
        self.assertIn("[L1-warn] WarnOnly.md: [anti_text_wall]", warn_out)
        self.assertIn("[L1-warn] WarnOnly.md: [anti_fragment_and_quiz]", warn_out)
        self.assertIn("[L1-warn] WarnOnly.md: [anti_fat_cell]", warn_out)
        self.assertIn("lint passed with", warn_out)
        self.assertIn("(1 pages)", warn_out)

        with redirect_stdout(StringIO()) as out, self.assertRaises(SystemExit) as ctx:
            m.lint(only=["WarnOnly"], strict=True)
        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("lint failed (strict)", out.getvalue())

        # L0 errors fail even in default mode
        with redirect_stdout(StringIO()) as out, self.assertRaises(SystemExit) as ctx:
            m.lint()
        self.assertEqual(ctx.exception.code, 1)
        output = out.getvalue()
        self.assertIn("[L0-error] Bad.md: [hard_orphan_fragment]", output)
        self.assertIn("[L0-error] Bad.md: [hard_extreme_bloat]", output)
        self.assertIn("[L1-warn] Bad.md: [anti_disclaimer]", output)
        self.assertNotIn("SheetStub.md", output)
        self.assertNotIn("历史归档/Old.md", output)
        self.assertNotIn("2026-11-06.md", output)

        # Archive pages are exempt from both anti_append_bloat and hard_extreme_bloat
        with redirect_stdout(StringIO()) as out:
            m.lint(only=["Old", "Nov"], include_archive=True)
        arch_out = out.getvalue()
        self.assertIn("[L1-warn] 历史归档/Old.md: [anti_disclaimer]", arch_out)
        self.assertNotIn("anti_append_bloat", arch_out)
        self.assertNotIn("hard_extreme_bloat", arch_out)
        self.assertIn("[L1-warn] 论文/每日导读/2026-11/2026-11-06.md: [anti_disclaimer]", arch_out)
        self.assertIn("lint passed with 2 warnings (2 pages)", arch_out)

        # CLI main() lint default vs --strict exit codes
        cfg_path = self.root / "lint_cfg.json"
        cfg_path.write_text(json.dumps(MIRROR_CONFIG), encoding="utf-8")
        with (
            patch.object(mirror, "CONFIG", cfg_path),
            patch.object(sys, "argv", ["mirror.py", "--mirror", str(self.cache), "lint", "--doc", "WarnOnly"]),
            redirect_stdout(StringIO()) as out,
        ):
            mirror.main()
        self.assertIn("lint passed with", out.getvalue())

        with (
            patch.object(mirror, "CONFIG", cfg_path),
            patch.object(
                sys, "argv", ["mirror.py", "--mirror", str(self.cache), "lint", "--doc", "WarnOnly", "--strict"]
            ),
            redirect_stdout(StringIO()),
            self.assertRaises(SystemExit) as ctx,
        ):
            mirror.main()
        self.assertEqual(ctx.exception.code, 1)

    def test_lint_tiered_gate_exact_boundaries_and_md_bloat(self):
        with self.assertRaises(SystemExit) as ctx:
            mirror.lint_xml_payload("<p>unclosed")
        self.assertIn("DocxXML 解析失败", str(ctx.exception))

        self.assertRaises(SystemExit, mirror.lint_xml_payload, "<h2>结论</h2><p>  不 是 。 </p>", "普通页.md")
        self.assertTrue(
            any("anti_fragment_and_quiz" in w for w in mirror.lint_xml_payload("<h2>结论</h2><p>完全不可以。</p>"))
        )
        self.assertEqual(mirror.lint_xml_payload("<h2>结论</h2><p>完全没有问题呀。</p>"), [])

        self.assertEqual(mirror.lint_xml_payload(f"<p>{'字' * 260}</p>"), [])
        self.assertTrue(any("anti_text_wall" in w for w in mirror.lint_xml_payload(f"<p>{'字' * 261}</p>")))

        xml_420 = "<ul>" + "".join(f"<li>{i}</li>" for i in range(420)) + "</ul>"
        xml_750 = "<ul>" + "".join(f"<li>{i}</li>" for i in range(750)) + "</ul>"
        self.assertEqual(mirror.lint_xml_payload(xml_420, page_path="普通页.md"), [])
        self.assertTrue(any("anti_append_bloat" in w for w in mirror.lint_xml_payload(xml_750, page_path="普通页.md")))

        def tbl(h1, h2, body):
            return (
                f"<table><thead><tr><th>{h1}</th><th>{h2}</th></tr></thead>"
                f"<tbody><tr><td><p>A</p></td><td><p>{body}</p></td></tr></tbody></table>"
            )

        self.assertTrue(any("anti_fat_cell" in w for w in mirror.lint_xml_payload(tbl("页面", "摘要", "摘" * 380))))
        self.assertRaises(SystemExit, mirror.lint_xml_payload, tbl("页面", "摘要", "摘" * 381))
        links_8 = "".join(f'<a href="https://x/{i}">{i}</a>' for i in range(8))
        self.assertTrue(any("anti_fat_cell" in w for w in mirror.lint_xml_payload(tbl("页面", "摘要", links_8))))

        self.assertTrue(any("anti_fat_cell" in w for w in mirror.lint_xml_payload(tbl("配置", "指标", "数" * 650))))
        self.assertRaises(SystemExit, mirror.lint_xml_payload, tbl("配置", "指标", "数" * 651))

        self.assertEqual(mirror.find_markdown_lint_issues("- 行\n" * 480, page_path="普通页.md"), ([], []))
        md_hard_850, md_soft_850 = mirror.find_markdown_lint_issues("- 行\n" * 850, page_path="普通页.md")
        self.assertEqual(md_hard_850, [])
        self.assertTrue(any("anti_append_bloat" in w for w in md_soft_850))
        md_hard_851, md_soft_851 = mirror.find_markdown_lint_issues("- 行\n" * 851, page_path="普通页.md")
        self.assertTrue(any("hard_extreme_bloat" in e for e in md_hard_851))
        self.assertEqual(md_soft_851, [])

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
        bad_xf.write_text("<h2>原因</h2>\n<p>不是。</p>\n", encoding="utf-8")
        broken_xf.write_text("<p>unclosed", encoding="utf-8")

        with (
            patch.object(mirror, "CONFIG", missing_cfg),
            patch.object(sys, "argv", ["mirror.py", "lint", "--xml-file", str(clean_xf)]),
            redirect_stdout(StringIO()) as out,
        ):
            mirror.main()
        self.assertIn("xml lint clean: 1 files (4 logical lines)", out.getvalue())

        with (
            patch.object(mirror, "CONFIG", missing_cfg),
            patch.object(sys, "argv", ["mirror.py", "lint", "--xml-file", str(warn_xf)]),
            redirect_stdout(StringIO()) as out,
        ):
            mirror.main()
        self.assertIn("[L1-warn] [anti_disclaimer]", out.getvalue())
        self.assertIn("xml lint passed with 1 warnings (1 files, 1 logical lines)", out.getvalue())

        with (
            patch.object(mirror, "CONFIG", missing_cfg),
            patch.object(sys, "argv", ["mirror.py", "lint", "--xml-file", str(warn_xf), "--strict"]),
            redirect_stdout(StringIO()) as out,
            self.assertRaises(SystemExit) as ctx,
        ):
            mirror.main()
        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("xml lint failed (strict)", out.getvalue())

        with (
            patch.object(mirror, "CONFIG", missing_cfg),
            patch.object(
                sys,
                "argv",
                ["mirror.py", "lint", "--xml-file", str(warn_xf), "--doc", "知识与协作入口/Agent 记忆/写作规范.md"],
            ),
            redirect_stdout(StringIO()) as out,
        ):
            mirror.main()
        self.assertIn("xml lint clean: 1 files (1 logical lines)", out.getvalue())

        with (
            patch.object(mirror, "CONFIG", missing_cfg),
            patch.object(sys, "argv", ["mirror.py", "lint", "--xml-file", str(bad_xf), "--xml-file", str(warn_xf)]),
            redirect_stdout(StringIO()) as out,
            self.assertRaises(SystemExit) as ctx,
        ):
            mirror.main()
        self.assertEqual(ctx.exception.code, 1)
        multi_out = out.getvalue()
        self.assertIn("[L0-error] bad.xml: [hard_orphan_fragment]", multi_out)
        self.assertIn("[L1-warn] warn.xml: [anti_disclaimer]", multi_out)
        self.assertIn("xml lint failed: 1 L0 errors, 1 L1 warnings in 2/2 files (3 logical lines)", multi_out)

        with (
            patch.object(mirror, "CONFIG", missing_cfg),
            patch.object(sys, "argv", ["mirror.py", "lint", "--xml-file", str(broken_xf)]),
            self.assertRaises(SystemExit) as ctx,
        ):
            mirror.main()
        self.assertIn("DocxXML 解析失败", str(ctx.exception))


class SessionArchiveChecks(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cache = self.root / "cache"
        self.config_path = self.root / "config.json"
        self.config_path.write_text(json.dumps(MIRROR_CONFIG), encoding="utf-8")

    def test_redact_secrets_masks_known_patterns(self):
        raw = (
            "key1=sk-proj1234567890abcdef "
            "app=cli_a1b2c3d4e5f6g7 "
            "hdr='Bearer abcdef1234567890._~+/=' "
            "api_key=my_secret_key_987654 "
            'password: "topSecretPass1234" '
            "normal=short_val"
        )
        redacted = mirror.redact_secrets(raw)
        for leak in ("sk-proj", "cli_a1b2", "abcdef1234567890", "my_secret_key_987654", "topSecretPass1234"):
            self.assertNotIn(leak, redacted)
        self.assertIn("[REDACTED]", redacted)
        self.assertIn("normal=short_val", redacted)

    def test_archive_session_parses_antigravity_codex_and_claude_dry_run(self):
        # Antigravity JSONL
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

        # Codex JSONL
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

        # Claude JSONL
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

        m = mirror.Mirror(dict(MIRROR_CONFIG), self.cache)
        m.cli = MagicMock()
        agy_out = self.root / "agy.md"
        with (
            patch.object(Path, "home", return_value=self.root / "home"),
            patch.object(mirror.py_platform, "node", return_value="macbook.local"),
            redirect_stdout(StringIO()) as stdout,
        ):
            meta = m.archive_session(session_id="conv-agy-99", dry_run=True, output=agy_out)
        m.cli.assert_not_called()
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
        with (
            patch.object(Path, "home", return_value=self.root / "home"),
            redirect_stdout(StringIO()),
        ):
            c_meta = m.archive_session(session_id="codex-sid-7", dry_run=True, output=codex_out)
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
            cl_meta = m.archive_session(transcript=claude_log, dry_run=True, output=claude_out)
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

        # 1) Folder missing -> creates "Agent Sessions", writes folder_token to CONFIG, uploads new file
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

        m = mirror.Mirror(dict(MIRROR_CONFIG), self.cache)
        m.cli = cli_create_then_upload
        with patch.object(mirror, "CONFIG", self.config_path), redirect_stdout(StringIO()):
            m.archive_session(transcript=log)

        saved_cfg = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.assertEqual(saved_cfg["sessions"]["folder_token"], "fld_sessions_1")
        upload_1 = next(c for c in calls if c[:2] == ("drive", "+upload"))
        self.assertIn("--folder-token", upload_1)
        self.assertEqual(upload_1[upload_1.index("--folder-token") + 1], "fld_sessions_1")
        self.assertNotIn("--file-token", upload_1)

        # 2) Folder configured and file __sid-42.md already exists -> overwrites via --file-token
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

        m2 = mirror.Mirror(json.loads(self.config_path.read_text(encoding="utf-8")), self.cache)
        m2.cli = cli_overwrite
        with patch.object(mirror, "CONFIG", self.config_path), redirect_stdout(StringIO()):
            m2.archive_session(transcript=log)
        upload_2 = next(c for c in calls if c[:2] == ("drive", "+upload"))
        self.assertIn("--file-token", upload_2)
        self.assertEqual(upload_2[upload_2.index("--file-token") + 1], "file_existing_42")
        self.assertNotIn("--folder-token", upload_2)
        self.assertFalse(any(c[:2] == ("drive", "+create-folder") for c in calls))

        # 3) list-sessions parses filenames and filters by --since / --until
        with (
            patch.object(mirror, "CONFIG", self.config_path),
            redirect_stdout(StringIO()) as out,
        ):
            items = m2.list_sessions(since="2026-12-09", until="2026-12-12", as_json=True)
        parsed = json.loads(out.getvalue())
        self.assertEqual(len(items), 1)
        self.assertEqual(parsed[0]["session_id"], "sid-42")
        self.assertEqual(parsed[0]["platform"], "codex")
        self.assertEqual(parsed[0]["file_token"], "file_existing_42")

        # 4) Existing "Agent Sessions" folder in Drive root is discovered without +create-folder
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

        m3 = mirror.Mirror(dict(MIRROR_CONFIG), self.cache)
        m3.cli = cli_discover
        with patch.object(mirror, "CONFIG", cfg_no_sess), redirect_stdout(StringIO()):
            m3.archive_session(transcript=log)
        self.assertEqual(json.loads(cfg_no_sess.read_text(encoding="utf-8"))["sessions"]["folder_token"], "fld_found")
        self.assertFalse(any(c[:2] == ("drive", "+create-folder") for c in calls))

        # 5) CLI main() handles archive-session --dry-run without CONFIG and rejects --skip-lint
        missing_cfg = self.root / "missing_config.json"
        with (
            patch.object(mirror, "CONFIG", missing_cfg),
            patch.object(sys, "argv", ["mirror.py", "archive-session", "--transcript", str(log), "--dry-run"]),
            redirect_stdout(StringIO()) as out,
        ):
            mirror.main()
        self.assertIn("2026-12-14__codex__sid-42.md", out.getvalue())

        with (
            patch.object(
                sys, "argv", ["mirror.py", "write-section", "--doc", "x", "--xml-file", "y", "--all", "--skip-lint"]
            ),
            redirect_stderr(StringIO()),
            self.assertRaises(SystemExit) as ctx,
        ):
            mirror.main()
        self.assertEqual(ctx.exception.code, 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
