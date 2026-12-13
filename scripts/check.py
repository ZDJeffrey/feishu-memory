#!/usr/bin/env python3
"""Unit tests for symlink/hook installation, fail-open compaction wakeup, concurrency merge, and XML write helpers."""

import json
import os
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

MIRROR_CONFIG = {"wiki": {"space_id": "sp", "url": "https://feishu.cn/wiki/r"}, "profile": "p"}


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

    def test_write_section_aborts_before_replacing_protected_resources(self):
        m = mirror.Mirror(MIRROR_CONFIG, self.cache)
        m.manifest["nodes"] = {"tok1": _node("架构", obj="obj1")}
        m.pull = MagicMock()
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
        m.pull = MagicMock()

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
        m.pull = MagicMock()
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
        m.pull = MagicMock()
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
        m.pull = MagicMock()
        sec_file = self.root / "sec.xml"
        sec_file.write_text("<h1>第一部分</h1><p>更新后</p>", encoding="utf-8")
        m.write_section("协议", sec_file, heading="第一部分")
        update_call = next(c for c in captured if c[:2] == ("docs", "+update"))
        self.assertIn("--start-block-id", update_call)
        self.assertEqual(update_call[update_call.index("--start-block-id") + 1], "h1")
        self.assertEqual(update_call[update_call.index("--end-block-id") + 1], "li2")


if __name__ == "__main__":
    unittest.main(verbosity=2)
