#!/usr/bin/env python3
"""Unit tests for symlink/hook installation, fail-open compaction wakeup, concurrency merge, and XML write helpers."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).parent))
import compact_hook  # noqa: E402
import mirror  # noqa: E402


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

        subprocess.run([sys.executable, script, "--codex-home", str(codex), "--gemini-config", str(agy), "--claude-home", str(claude), "--uninstall-hooks"], check=True, capture_output=True)
        agy_after = json.loads((agy / "hooks.json").read_text(encoding="utf-8"))
        self.assertIn("user-custom-hook", agy_after)
        self.assertNotIn("feishu-memory-compact", agy_after)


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
            json.dumps({"step_index": 1, "type": "USER_INPUT", "content": "hello world"}) + "\n"
            + json.dumps({"step_index": 2, "type": "CHECKPOINT", "content": "compacted"}) + "\n",
            encoding="utf-8",
        )
        out = self.run_hook("agy", {"conversationId": "conv-normal", "transcriptPath": str(transcript)})
        self.assertEqual(out, "{}")

    def test_active_session_injects_once_per_checkpoint_on_agy_codex_and_claude(self):
        transcript = self.path / "active.jsonl"
        lines = [
            json.dumps({"step_index": 1, "type": "USER_INPUT", "content": "/feishu-memory 启动任务"}),
            json.dumps({"step_index": 2, "type": "PLANNER_RESPONSE", "content": "reading ~/.cache/feishu-memory/7696424/docs/知识与协作入口/Agent 记忆/论文写作规范.md"}),
            json.dumps({"step_index": 3, "type": "PLANNER_RESPONSE", "content": "reading ~/.cache/feishu-memory/7696424/docs/知识与协作入口/Agent 记忆/模型能力与任务分配.md"}, ensure_ascii=False),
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
        self.assertEqual(self.run_hook("codex", {"session_id": "conv-codex-1", "transcript_path": str(transcript)}, "PreCompact"), "{}")
        codex_out = json.loads(self.run_hook("codex", {"session_id": "conv-codex-1", "transcript_path": str(transcript), "source": "compact", "turn_id": "t1"}, "SessionStart"))
        self.assertIn("论文写作规范.md", codex_out["hookSpecificOutput"]["additionalContext"])

        # Claude PreCompact -> SessionStart(compact)
        self.assertEqual(self.run_hook("claude", {"session_id": "conv-claude-1", "transcript_path": str(transcript)}, "PreCompact"), "")
        claude_out = self.run_hook("claude", {"session_id": "conv-claude-1", "transcript_path": str(transcript), "source": "compact", "turn_id": "t1"}, "SessionStart")
        self.assertIn("核心协作准则 · 摘要.md", claude_out)


class MirrorAndWriteHelpersChecks(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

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

    def test_protected_resource_fuse_aborts_before_overwriting_native_whiteboard(self):
        m = mirror.Mirror({"wiki": {"space_id": "sp", "url": "https://feishu.cn/wiki/r"}, "profile": "p"}, self.root / "cache")
        m.manifest["nodes"] = {"tok1": {"title": "架构", "path": "架构.md", "obj": "obj1", "type": "docx"}}
        m.cli = MagicMock(
            return_value={
                "document": {
                    "revision_id": 5,
                    "content": '<title id="t">架构</title><h1 id="h1">设计</h1><whiteboard id="w1" token="native123"></whiteboard>',
                }
            }
        )
        payload = self.root / "sec.xml"
        payload.write_text("<h1>设计</h1><p>新内容</p>", encoding="utf-8")
        with self.assertRaises(SystemExit) as ctx:
            m.write_section("架构", payload, heading="设计")
        self.assertIn("原生画板", str(ctx.exception))
        # Ensure docs +update was NEVER called
        self.assertEqual(m.cli.call_count, 1)

    def test_concurrent_manifest_save_preserves_other_process_cache_state(self):
        cache = self.root / "cache"
        m = mirror.Mirror({"wiki": {"space_id": "sp", "url": "https://feishu.cn/wiki/r"}, "profile": "p"}, cache)
        # Simulate another process having already updated tok_b on disk
        disk_entries = {
            "tok_a": {"title": "A", "path": "A.md", "obj": "oa", "type": "docx", "modified": "10", "cached_modified": "", "revision": None},
            "tok_b": {"title": "B", "path": "B.md", "obj": "ob", "type": "docx", "modified": "20", "cached_modified": "20", "revision": 9},
        }
        mirror.atomic_write_text(cache / "manifest.json", json.dumps({"nodes": disk_entries}))
        # Current process only touched tok_a with stale memory of tok_b
        mem_entries = {
            "tok_a": {"title": "A", "path": "A.md", "obj": "oa", "type": "docx", "modified": "10", "cached_modified": "10", "revision": 2},
            "tok_b": {"title": "B", "path": "B.md", "obj": "ob", "type": "docx", "modified": "20", "cached_modified": "", "revision": None},
        }
        m._save(mem_entries, touched_tokens=["tok_a"])
        merged = json.loads((cache / "manifest.json").read_text(encoding="utf-8"))["nodes"]
        self.assertEqual(merged["tok_a"]["revision"], 2)
        self.assertEqual(merged["tok_b"]["cached_modified"], "20")
        self.assertEqual(merged["tok_b"]["revision"], 9)

    def test_upsert_table_row_updates_and_appends_preserving_colgroup(self):
        cache = self.root / "cache"
        m = mirror.Mirror({"wiki": {"space_id": "sp", "url": "https://feishu.cn/wiki/r"}, "profile": "p"}, cache)
        m.manifest["nodes"] = {"tok1": {"title": "索引", "path": "索引.md", "obj": "obj1", "type": "docx"}}
        sample_xml = (
            '<title id="t">索引</title>'
            '<table id="tbl1"><colgroup><col width="180"/><col width="400"/></colgroup>'
            '<thead><tr><th background-color="light-gray"><p id="p0">项目</p></th><th background-color="light-gray"><p id="p1">状态</p></th></tr></thead>'
            '<tbody><tr><td vertical-align="top"><p id="p2">TorchOmni</p></td><td vertical-align="top"><p id="p3">旧状态</p></td></tr></tbody></table>'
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
        m.upsert_table_row("索引", "TorchOmni", ['<a href="https://feishu.cn/wiki/x">TorchOmni</a>', "<b>已更新</b> & 正常"])
        written_xml = dict(c for c in calls if c[0] == "WRITTEN_XML")["WRITTEN_XML"]
        self.assertIn('<col width="180"', written_xml)
        self.assertIn('vertical-align="top"', written_xml)
        self.assertIn("<b>已更新</b>", written_xml)

    def test_write_section_resolves_trailing_list_item_sibling_id(self):
        cache = self.root / "cache"
        m = mirror.Mirror({"wiki": {"space_id": "sp", "url": "https://feishu.cn/wiki/r"}, "profile": "p"}, cache)
        m.manifest["nodes"] = {"tok1": {"title": "协议", "path": "协议.md", "obj": "obj1", "type": "docx"}}
        doc_xml = (
            '<title id="t">协议</title>'
            '<h1 id="h1">第一部分</h1><ol><li id="li1">条目一</li><li id="li2">条目二</li></ol>'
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
