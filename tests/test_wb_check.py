"""Unit tests for feishu_memory.wb_check zero-vision-token whiteboard checker."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import MagicMock, patch

from feishu_memory import wb_check


class WhiteboardCheckTests(unittest.TestCase):
    def test_mermaid_opaque_light_subgraph_fails_in_dark_mode(self):
        payload = {
            "nodes": [
                {
                    "id": "sg_1",
                    "type": "composite_shape",
                    "x": 0,
                    "y": 0,
                    "width": 300,
                    "height": 180,
                    "z_index": 1,
                    "style": {"fill_color": "#ffffde", "fill_color_type": 1, "fill_opacity": 100},
                    "text": {"text": "Subgraph Title", "text_color_type": 0, "font_size": 16, "vertical_align": "top"},
                }
            ]
        }
        report = wb_check.analyze_whiteboard(payload, label="mermaid_bad")
        self.assertEqual(report["status"], "WARN")
        self.assertEqual(report["failures"], [])
        self.assertEqual(len(report["warnings"]), 1)
        warn = report["warnings"][0]
        self.assertEqual(warn["node_id"], "sg_1")
        self.assertEqual(warn["severity"], "high")
        self.assertEqual(warn["reason"], "opaque_light_fill_with_adaptive_text")
        self.assertLess(warn["dark_cr"], 1.2)
        self.assertGreater(warn["light_cr"], 10.0)

    def test_mid_luminance_subgraph_passes_for_large_title_and_warns_for_small_text(self):
        large_title = {
            "nodes": [
                {
                    "id": "sg_ok",
                    "type": "composite_shape",
                    "x": 0,
                    "y": 0,
                    "width": 300,
                    "height": 180,
                    "z_index": 1,
                    "style": {"fill_color": "#6B81A6", "fill_color_type": 1, "fill_opacity": 100},
                    "text": {"text": "Group Heading", "text_color_type": 0, "font_size": 16, "vertical_align": "top"},
                }
            ]
        }
        rep_ok = wb_check.analyze_whiteboard(large_title, label="mid_lum")
        self.assertEqual(rep_ok["status"], "PASS")
        self.assertEqual(rep_ok["failures"], [])
        self.assertEqual(rep_ok["warnings"], [])
        self.assertGreaterEqual(rep_ok["min_contrast"]["light"], 3.5)
        self.assertGreaterEqual(rep_ok["min_contrast"]["dark"], 3.5)

        small_body = json.loads(json.dumps(large_title))
        small_body["nodes"][0]["text"]["font_size"] = 12
        rep_warn = wb_check.analyze_whiteboard(small_body, label="mid_lum_small")
        self.assertEqual(rep_warn["status"], "WARN")
        self.assertEqual(len(rep_warn["warnings"]), 1)

    def test_translucent_native_node_passes_with_high_dual_contrast(self):
        payload = {
            "nodes": [
                {
                    "id": "n1",
                    "type": "composite_shape",
                    "x": 10,
                    "y": 10,
                    "width": 200,
                    "height": 80,
                    "z_index": 2,
                    "style": {"fill_color": "#5178C6", "fill_color_type": 1, "fill_opacity": 15},
                    "text": {"text": "Async H2D Queue", "text_color_type": 0, "font_size": 14},
                }
            ]
        }
        report = wb_check.analyze_whiteboard(payload, label="native_translucent")
        self.assertEqual(report["status"], "PASS")
        self.assertGreater(report["min_contrast"]["light"], 12.0)
        self.assertGreater(report["min_contrast"]["dark"], 12.0)
        line = wb_check.format_report_line(report)
        self.assertIn("OK native_translucent [PASS nodes=1 texts=1 min_contrast(", line)

    def test_section_relative_offset_vs_group_global_coordinates(self):
        # Section at (200, 100) holds an opaque light box at local (10, 10) and a text child at local (20, 20).
        # Group at (500, 500) holds a text child already at global (520, 520) on canvas (no double offset).
        payload = {
            "nodes": [
                {
                    "id": "sec1",
                    "type": "section",
                    "x": 200,
                    "y": 100,
                    "width": 300,
                    "height": 200,
                    "z_index": 1,
                    "style": {"fill_color_type": 0, "fill_opacity": 100},
                },
                {
                    "id": "box_in_sec",
                    "parent_id": "sec1",
                    "type": "composite_shape",
                    "x": 10,
                    "y": 10,
                    "width": 160,
                    "height": 60,
                    "z_index": 2,
                    "style": {"fill_color": "#fff8d6", "fill_color_type": 1, "fill_opacity": 100},
                },
                {
                    "id": "txt_in_sec",
                    "parent_id": "sec1",
                    "type": "text_shape",
                    "x": 20,
                    "y": 20,
                    "width": 120,
                    "height": 30,
                    "z_index": 3,
                    "text": {"text": "Bad Inside Section", "text_color_type": 0, "font_size": 14},
                },
                {
                    "id": "grp1",
                    "type": "group",
                    "x": 500,
                    "y": 500,
                    "width": 200,
                    "height": 100,
                    "z_index": 1,
                },
                {
                    "id": "txt_in_grp",
                    "parent_id": "grp1",
                    "type": "text_shape",
                    "x": 520,
                    "y": 520,
                    "width": 120,
                    "height": 30,
                    "z_index": 2,
                    "text": {"text": "Good In Group", "text_color_type": 0, "font_size": 14},
                },
            ]
        }
        report = wb_check.analyze_whiteboard(payload, label="section_group")
        self.assertEqual(report["status"], "WARN")
        self.assertEqual(report["failures"], [])
        self.assertEqual(len(report["warnings"]), 1)
        self.assertEqual(report["warnings"][0]["node_id"], "txt_in_sec")
        self.assertEqual(report["warnings"][0]["severity"], "high")
        self.assertEqual(report["warnings"][0]["reason"], "opaque_light_fill_with_adaptive_text")

    def test_svg_embedded_dark_text_and_dangling_connector(self):
        bad_svg_and_conn = {
            "nodes": [
                {
                    "id": "svg_bad",
                    "type": "svg",
                    "x": 0,
                    "y": 0,
                    "width": 200,
                    "height": 80,
                    "z_index": 1,
                    "svg": {
                        "svg_code": (
                            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 80">'
                            '<text x="20" y="40" fill="#1f2329" font-size="14">Hardcoded Dark Text</text>'
                            "</svg>"
                        )
                    },
                },
                {
                    "id": "conn_1",
                    "type": "connector",
                    "start_object": {"id": "svg_bad"},
                    "end_object": {"id": "missing_node_99"},
                },
            ]
        }
        report = wb_check.analyze_whiteboard(bad_svg_and_conn, label="svg_and_conn")
        self.assertEqual(report["status"], "FAIL")
        fail_reasons = {f["reason"] for f in report["failures"]}
        warn_reasons = {w["reason"] for w in report["warnings"]}
        self.assertIn("dangling_connector", fail_reasons)
        self.assertIn("svg_dark_text_on_dark_canvas", warn_reasons)
        self.assertEqual(report["warnings"][0]["severity"], "high")

        # Adding a light backing rect inside SVG + valid connector target resolves both failures.
        good_svg_and_conn = {
            "nodes": [
                {
                    "id": "svg_ok",
                    "type": "svg",
                    "x": 0,
                    "y": 0,
                    "width": 200,
                    "height": 80,
                    "z_index": 1,
                    "svg": {
                        "svg_code": (
                            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 80">'
                            '<rect x="0" y="0" width="200" height="80" fill="#ffffff"/>'
                            '<text x="20" y="40" fill="#1f2329" font-size="14">Backed Dark Text</text>'
                            "</svg>"
                        )
                    },
                },
                {
                    "id": "target_node",
                    "type": "composite_shape",
                    "x": 260,
                    "y": 0,
                    "width": 120,
                    "height": 60,
                    "style": {"fill_color_type": 0, "fill_opacity": 100},
                },
                {
                    "id": "conn_ok",
                    "type": "connector",
                    "start_object": {"id": "svg_ok"},
                    "end_object": {"id": "target_node"},
                },
            ]
        }
        rep_ok = wb_check.analyze_whiteboard(good_svg_and_conn, label="svg_ok")
        self.assertEqual(rep_ok["status"], "PASS")

    def test_cli_offline_raw_file_and_strict_mode(self):
        script = Path(__file__).resolve().parents[1] / "scripts" / "wb_check.py"
        with tempfile.TemporaryDirectory() as tmp:
            warn_file = Path(tmp) / "warn.json"
            warn_file.write_text(
                json.dumps(
                    {
                        "nodes": [
                            {
                                "id": "w1",
                                "type": "composite_shape",
                                "x": 0,
                                "y": 0,
                                "width": 200,
                                "height": 60,
                                "style": {"fill_color": "#6B81A6", "fill_color_type": 1, "fill_opacity": 100},
                                "text": {"text": "Small Note", "text_color_type": 0, "font_size": 12},
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            env = {**os.environ, "FEISHU_MEMORY_CONFIG": str(Path(tmp) / "missing.json")}
            p0 = subprocess.run(
                [sys.executable, str(script), "--raw-file", str(warn_file), "--json"],
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(p0.returncode, 0, p0.stderr)
            parsed = json.loads(p0.stdout)
            self.assertEqual(parsed[0]["status"], "WARN")

            p1 = subprocess.run(
                [sys.executable, str(script), "--raw-file", str(warn_file), "--strict"],
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(p1.returncode, 1)
            self.assertIn("WARN", p1.stdout)

            # High-priority contrast (<3.0) warns with exit 0 by default and exits 1 with --strict.
            low_cr_file = Path(tmp) / "low_cr.json"
            low_cr_file.write_text(
                json.dumps(
                    {
                        "nodes": [
                            {
                                "id": "sg_low",
                                "type": "composite_shape",
                                "x": 0,
                                "y": 0,
                                "width": 200,
                                "height": 80,
                                "style": {"fill_color": "#ffffde", "fill_color_type": 1, "fill_opacity": 100},
                                "text": {"text": "Low Dark CR", "text_color_type": 0, "font_size": 16},
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            p_low0 = subprocess.run(
                [sys.executable, str(script), "--raw-file", str(low_cr_file)],
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(p_low0.returncode, 0, p_low0.stderr)
            self.assertIn("[WARN:high] node=sg_low", p_low0.stdout)

            p_low1 = subprocess.run(
                [sys.executable, str(script), "--raw-file", str(low_cr_file), "--strict"],
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(p_low1.returncode, 1)

            # Invalid JSON stays FAIL (L0) with exit code 1 even without --strict.
            bad_json = Path(tmp) / "broken.json"
            bad_json.write_text("{invalid json", encoding="utf-8")
            p_bad = subprocess.run(
                [sys.executable, str(script), "--raw-file", str(bad_json)],
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(p_bad.returncode, 1)
            self.assertIn("invalid_json", p_bad.stdout)

    def test_online_doc_and_token_dedup_without_network(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = {"wiki": {"space_id": "sp1", "url": "https://feishu.cn/wiki/r"}, "profile": "p"}
            cfg_path = root / "config.json"
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
            mirror = root / "mirror"
            mirror.mkdir()
            (mirror / "manifest.json").write_text(
                json.dumps(
                    {
                        "space_id": "sp1",
                        "gen": 1,
                        "nodes": {
                            "nt1": {"title": "架构", "path": "架构.md", "obj": "doc_1", "type": "docx", "modified": "1"}
                        },
                    }
                ),
                encoding="utf-8",
            )

            exported: list[str] = []

            def fake_cli_call(*args, cwd=None):
                if args[:2] == ("docs", "+fetch"):
                    return {
                        "document": {
                            "content": '<whiteboard token="wb_a"/><whiteboard token="wb_b"/><whiteboard token="wb_a"/>'
                        }
                    }
                if args[:2] == ("whiteboard", "+export"):
                    tok = args[args.index("--whiteboard-token") + 1]
                    out_p = Path(args[args.index("--output") + 1])
                    self.assertIsNotNone(cwd)
                    self.assertEqual(out_p.parent, Path(cwd))
                    if Path("/tmp").is_dir():
                        self.assertTrue(str(out_p).startswith("/tmp/"))
                    exported.append(tok)
                    out_p.write_text(json.dumps({"nodes": []}), encoding="utf-8")
                    return {"ok": True}
                raise AssertionError(f"unexpected cli call: {args}")

            fake_cli = MagicMock(side_effect=fake_cli_call)
            with (
                patch.dict(os.environ, {"FEISHU_MEMORY_CONFIG": str(cfg_path)}),
                patch.object(wb_check, "Cli", return_value=fake_cli),
                redirect_stdout(StringIO()) as out,
            ):
                rc = wb_check.main(["--doc", "架构.md", "--token", "wb_b", "--mirror", str(mirror), "--json"])
            self.assertEqual(rc, 0)
            self.assertEqual(sorted(exported), ["wb_a", "wb_b"])
            items = json.loads(out.getvalue())
            self.assertEqual(len(items), 2)
            self.assertTrue(all(it["status"] == "PASS" for it in items))


if __name__ == "__main__":
    unittest.main()
