import struct
import tempfile
import unittest
import zlib
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from scripts.html5_check import (
    _decode_png,
    _downscale_png_max_dim,
    _find_chrome,
    _resolve_grid_out,
    build_receipt,
    check_browser,
    check_html,
    format_receipt,
    stitch_pngs_vertical,
)
from scripts.html5_check import main as html5_main

META = """<meta name="use-iframe" content="true">
<meta name="html-box-height-mode" content="auto">
<meta name="description" content="图例">"""
DARK = "@media (prefers-color-scheme: dark) {body {color:white}}"


def page(body="", css=DARK):
    return f"<!doctype html><html><head>{META}<style>{css}</style></head><body>{body}</body></html>"


class BlockChecks(unittest.TestCase):
    def assert_failure(self, source, fragment):
        errors, _ = check_html(source)
        self.assertIn(fragment, "\n".join(errors))

    def assert_warning(self, source, fragment):
        errors, warnings = check_html(source)
        self.assertEqual(errors, [])
        self.assertIn(fragment, "\n".join(warnings))

    def test_offline_sources_and_comments(self):
        source = page(
            """
            <!-- <img src="//invalid.example"> -->
            <p>https://invalid.example</p>
            <svg><use href="#glyph"/></svg>
            <script>
            // fetch("https://invalid.example")
            /* import "//invalid.example" */
            const msg = "https://invalid.example";
            const instructions = "import './example.js'; getElementById('example'); fetch('/x')";
            const path = import.meta.url;
            const items = Array.from("xyz");
            const shape = document.createElementNS("http://www.w3.org/2000/svg", "g");
            </script>
        """,
            "/* @import '//invalid.example'; */ :root {--p:color-mix(in srgb,var(--ink) 6%,var(--bg))}",
        )
        self.assertEqual(check_html(source), ([], []))

    def test_complete_shell(self):
        for token in ("<!doctype html>", "<head>", "</body>", "</html>"):
            with self.subTest(token=token):
                self.assert_failure(page().replace(token, ""), token)
        self.assert_failure(page().replace("</head><body>", "<body></head>"), "expected")

    def test_required_metadata_in_head(self):
        for line in META.splitlines():
            with self.subTest(line=line):
                self.assert_failure(page(line).replace(line, "", 1), line.split('"')[1])
        self.assert_failure(page().replace('"true"', '"false"'), "use-iframe")
        self.assert_failure(page().replace("图例", "   "), "description")

    def test_resource_sinks(self):
        for body in (
            '<script src="https://invalid.example/a"></script>',
            '<link href="//invalid.example/s.css" rel="stylesheet">',
            '<img srcset="local 1x, http://invalid.example/i 2x">',
            '<svg><image xlink:href="&#47;&#47;invalid.example/i"/></svg>',
            """<p style="background:url('//invalid.example/i')"></p>""",
            "<style>@font-face {src: url(https://invalid.example/f)}</style>",
            '<style>@import "//invalid.example/a";</style>',
            '<style>@import"//invalid.example/a";</style>',
            '<script type="module">import x from "//invalid.example/m";</script>',
            '<script>import(/*note*/"https://invalid.example/x")</script>',
            '<script>new Image().src = "//invalid.example/i"</script>',
            '<script>image["src"] = "//invalid.example/i"</script>',
            "<script>element.innerHTML = '<img src=\"//invalid.example/i\">'</script>",
            '<style>img{background:image-set("data:image/png;base64,A" 1x,"//invalid.example/b" 2x)}</style>',
            """<script>new FontFace('f','url("//invalid.example/f")')</script>""",
        ):
            with self.subTest(body=body):
                self.assert_failure(page(body), "invalid.example")

    def test_relative_files_still_require_a_loader(self):
        for body in (
            "<style>body{background:url(foo.png)}</style>",
            '<script>import("./foo.js")</script>',
            '<script src="foo.js"></script>',
            '<img srcset="foo.png 1x">',
        ):
            with self.subTest(body=body):
                self.assert_failure(page(body), "foo.")

    def test_programmatic_network_access(self):
        for code in (
            "fetch('/x')",
            "new XMLHttpRequest()",
            "new WebSocket(url)",
            "window['fetch']('/x')",
            "const s = `value ${fetch('/x')}`",
        ):
            with self.subTest(code=code):
                self.assert_failure(page(f"<script>{code}</script>"), "network API")
        self.assert_failure(page('<img onerror="fetch(url)">'), "network API")

    def test_dynamic_loaders_require_an_inline_source(self):
        for code in ("img.src = location", "import(path)", 'el.setAttribute("src", path)'):
            with self.subTest(code=code):
                self.assert_failure(page(f"<script>{code}</script>"), "dynamic resource")

    def test_isolation(self):
        for token in ("window.openai", "globalThis.openai", "document.currentScript", "visualize"):
            with self.subTest(token=token):
                self.assert_warning(page(f"<script>{token}</script>"), token)

    def test_theme_must_be_css(self):
        self.assert_warning(page(f"<p>{DARK}</p>", f"/* {DARK} */"), "prefers-color-scheme")

    def test_cli_l0_l1_exit_codes_and_strict(self):
        with tempfile.TemporaryDirectory() as tmp:
            warn_html = Path(tmp) / "warn.html"
            warn_html.write_text(page("<p>hello</p>", "body{color:#111}"), encoding="utf-8")
            with redirect_stdout(StringIO()) as out0:
                rc0 = html5_main([str(warn_html)])
            self.assertEqual(rc0, 0)
            self.assertIn("WARN ", out0.getvalue())
            self.assertIn("[L1-warn]", out0.getvalue())

            with redirect_stdout(StringIO()) as out1:
                rc1 = html5_main(["--strict", str(warn_html)])
            self.assertEqual(rc1, 1)
            self.assertIn("[L1-warn]", out1.getvalue())

            err_html = Path(tmp) / "err.html"
            err_html.write_text(page('<script>fetch("/x")</script>'), encoding="utf-8")
            with redirect_stdout(StringIO()) as out_e:
                rce = html5_main([str(err_html)])
            self.assertEqual(rce, 1)
            self.assertIn("FAIL ", out_e.getvalue())
            self.assertIn("[L0-error]", out_e.getvalue())

    def test_script_data_uses_html_boundaries_and_strict_json(self):
        def data(payload):
            return page(f'<script type="application/json">{payload}</script>')

        escaped = r'{"example":"\u003c/script> fetch(1)"}'
        self.assertEqual(check_html(data(escaped)), ([], []))
        self.assert_failure(data('{"a":}'), "invalid application/json")
        self.assert_failure(data("[NaN]"), "NaN")
        self.assert_failure(data('{"a":"</ScRiPt><script>alert(1)</script>"}'), "</script")
        self.assert_failure(data('["</scriptSuffix"]'), "</script")

    def test_id_resolution_after_parsing(self):
        code = """<script>
            document.getElementById('x');document.getElementById( "y" );
            // getElementById('unused')
            document.getElementById('prefix-' + key);
            document.getElementById(variable);
        </script>"""
        self.assertEqual(check_html(page(code + '<i id="x"></i><i id="y"></i>')), ([], []))
        self.assert_failure(page(code + '<i id="y"></i>'), "missing id 'x'")
        self.assert_failure(page(code + '<i id="x"></i>'), "missing id 'y'")

    def test_script_positions_survive_multiline_comments(self):
        source = page("""<script>
/* note
   fetch('a') */
document.getElementById("absent");
fetch(url);
</script>""")
        self.assert_failure(source, "line 6: getElementById")
        self.assert_failure(source, "line 7: network API")

    def test_byte_limit_is_exclusive(self):
        source = page("甲")
        boundary = source + " " * (1_000_000 - len(source.encode("utf-8")))
        self.assertEqual(check_html(boundary[:-1]), ([], []))
        self.assert_failure(boundary, "1000000 bytes")


def _png_chunk(ctype: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(ctype + payload) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + ctype + payload + struct.pack(">I", crc)


def _make_filtered_png(width: int, height: int, channels: int, pixels: list[bytearray], filters: list[int]) -> bytes:
    stride = width * channels
    raw = bytearray()
    prev = bytearray(stride)
    for y, row in enumerate(pixels):
        ft = filters[y]
        raw.append(ft)
        out = bytearray(stride)
        for i in range(stride):
            a = row[i - channels] if i >= channels else 0
            b = prev[i]
            c = prev[i - channels] if i >= channels else 0
            if ft == 0:
                pred = 0
            elif ft == 1:
                pred = a
            elif ft == 2:
                pred = b
            elif ft == 3:
                pred = (a + b) >> 1
            else:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pred = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
            out[i] = (row[i] - pred) & 0xFF
        raw.extend(out)
        prev = row
    color_type = 2 if channels == 3 else 6
    ihdr = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", zlib.compress(bytes(raw)))
        + _png_chunk(b"IEND", b"")
    )


class BrowserAndPngChecks(unittest.TestCase):
    def test_stitch_pngs_vertical_all_filters(self):
        top_rows = [
            bytearray([10, 20, 30, 40, 50, 60, 70, 80, 90]),
            bytearray([15, 25, 35, 100, 90, 80, 12, 22, 32]),
            bytearray([200, 100, 50, 199, 99, 49, 10, 20, 30]),
            bytearray([5, 15, 25, 35, 45, 55, 65, 75, 85]),
            bytearray([99, 88, 77, 66, 55, 44, 33, 22, 11]),
        ]
        bot_rows = [
            bytearray([255, 0, 0, 255, 0, 255, 0, 255]),
            bytearray([0, 0, 255, 128, 12, 34, 56, 200]),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            top = Path(tmp) / "top.png"
            bot = Path(tmp) / "bot.png"
            out = Path(tmp) / "out.png"
            top.write_bytes(_make_filtered_png(3, 5, 3, top_rows, [0, 1, 2, 3, 4]))
            bot.write_bytes(_make_filtered_png(2, 2, 4, bot_rows, [0, 4]))
            w, h = stitch_pngs_vertical(top, bot, out)
            self.assertEqual((w, h), (3, 7))
            dw, dh, ch, rows = _decode_png(out.read_bytes())
            self.assertEqual((dw, dh, ch), (3, 7, 4))
            self.assertEqual(bytes(rows[0][:4]), bytes([10, 20, 30, 255]))
            self.assertEqual(bytes(rows[4][8:12]), bytes([33, 22, 11, 255]))
            self.assertEqual(bytes(rows[5]), bytes([255, 0, 0, 255, 0, 255, 0, 255, 0, 0, 0, 255]))
            self.assertEqual(bytes(rows[6][:8]), bytes(bot_rows[1]))

    def test_resolve_grid_out(self):
        target = Path("/tmp/grid.png")
        self.assertIsNone(_resolve_grid_out(None, Path("a.html"), 1))
        self.assertEqual(_resolve_grid_out(target, Path("a.html"), 1), target)
        self.assertEqual(_resolve_grid_out(target, Path("a.html"), 2), Path("/tmp/grid_a.png"))

    def test_browser_catches_overflow_error_and_null_svg(self):
        chrome = _find_chrome(None)
        overflow_html = page('<div id="wide" style="width:1200px;height:20px">x</div>')
        self.assertEqual(check_html(overflow_html), ([], []))
        errors, warnings, _ = check_browser(overflow_html, chrome=chrome)
        self.assertEqual(errors, [])
        joined = "\n".join(warnings)
        self.assertIn("horizontal overflow", joined)
        self.assertIn("div#wide", joined)
        self.assertIn(":360]", joined)

        err_html = page('<script>throw new Error("boom");</script>')
        errors, _, _ = check_browser(err_html, chrome=chrome)
        self.assertIn("runtime_errors=1", "\n".join(errors))
        self.assertIn("boom", "\n".join(errors))

        svg_html = page('<svg viewBox="0 0 0 0" style="width:100px;height:100px"></svg>')
        errors, warnings, _ = check_browser(svg_html, chrome=chrome)
        self.assertEqual(errors, [])
        self.assertIn("null_svg_viewboxes=1", "\n".join(warnings))

    def test_browser_shell_and_theme_reports(self):
        chrome = _find_chrome(None)
        shell = (Path(__file__).resolve().parent.parent / "assets" / "widget-shell.html").read_text("utf-8")
        self.assertEqual(check_html(shell), ([], []))
        with tempfile.TemporaryDirectory() as tmp:
            grid = Path(tmp) / "shell_grid.png"
            errors, warnings, reports = check_browser(shell, chrome=chrome, grid_out=grid)
            self.assertEqual((errors, warnings), ([], []))
            self.assertFalse(reports["light"]["prefers_dark"])
            self.assertTrue(reports["dark"]["prefers_dark"])
            self.assertTrue(grid.is_file())
            dw, dh, _, _ = _decode_png(grid.read_bytes())
            self.assertLessEqual(max(dw, dh), 1280)

    def test_downscale_cross_platform_fallback_and_missing_scaler_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            png = Path(tmp) / "big.png"
            png.write_bytes(b"placeholder")
            # Missing all external scalers & Pillow raises explicit RuntimeError diagnostic
            with (
                patch("scripts.html5_check.shutil.which", return_value=None),
                patch.dict("sys.modules", {"PIL": None, "PIL.Image": None}),
                self.assertRaisesRegex(RuntimeError, "cannot downscale"),
            ):
                _downscale_png_max_dim(png, 1600, 1400, max_dim=1280)

            # Fallback to ImageMagick convert when sips/PIL/ffmpeg are unavailable
            calls = []

            def fake_which(name):
                return "/usr/bin/convert" if name == "convert" else None

            def fake_run(cmd, **kwargs):
                calls.append(cmd)

            with (
                patch("scripts.html5_check.shutil.which", side_effect=fake_which),
                patch.dict("sys.modules", {"PIL": None, "PIL.Image": None}),
                patch("scripts.html5_check.subprocess.run", side_effect=fake_run),
            ):
                _downscale_png_max_dim(png, 1600, 1400, max_dim=1280)
            self.assertEqual(calls, [["/usr/bin/convert", str(png), "-resize", "1280x1280>", str(png)]])

    def test_browser_catches_svg_text_overlap_and_oob_red_to_green(self):
        chrome = _find_chrome(None)
        css = (
            ":root{--bg:#fff;--ink:#172e43}"
            "@media(prefers-color-scheme:dark){:root{--bg:#121e29;--ink:#e6eff9}}"
            "body{margin:0;background:var(--bg);color:var(--ink)}"
            "svg{display:block;width:300px;height:60px;fill:var(--ink)}"
        )
        bad_overlap = page(
            '<svg viewBox="0 0 300 60">'
            '<text x="40" y="30" font-size="14">AlphaLabel</text>'
            '<text x="42" y="31" font-size="14">BetaLabel</text>'
            "</svg>",
            css,
        )
        errors, warnings, _ = check_browser(bad_overlap, chrome=chrome)
        self.assertEqual(errors, [])
        self.assertIn("svg_text_overlaps", "\n".join(warnings))

        bad_oob = page(
            '<svg viewBox="0 0 300 60"><text x="275" y="30" font-size="14">VeryLongOutOfBounds</text></svg>',
            css,
        )
        errors_oob, warnings_oob, _ = check_browser(bad_oob, chrome=chrome)
        self.assertEqual(errors_oob, [])
        self.assertIn("svg_out_of_bounds", "\n".join(warnings_oob))

        good_svg = page(
            '<svg viewBox="0 0 300 60">'
            '<text x="10" y="24" font-size="14">Alpha</text>'
            '<text x="150" y="48" font-size="14">Beta</text>'
            "</svg>",
            css,
        )
        errors_good, warnings_good, _ = check_browser(good_svg, chrome=chrome)
        self.assertEqual((errors_good, warnings_good), ([], []))

    def test_browser_catches_silent_clipping_and_allows_ellipsis(self):
        chrome = _find_chrome(None)
        css = (
            ":root{--bg:#fff;--ink:#172e43}"
            "@media(prefers-color-scheme:dark){:root{--bg:#121e29;--ink:#e6eff9}}"
            "body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.4 sans-serif}"
            ".box{width:80px;white-space:nowrap;overflow:hidden}"
            ".ell{width:80px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}"
        )
        bad = page('<div id="clip" class="box">This text is far too wide for eighty pixels</div>', css)
        errors, warnings, _ = check_browser(bad, chrome=chrome)
        self.assertEqual(errors, [])
        joined = "\n".join(warnings)
        self.assertIn("clipped_elements", joined)
        self.assertIn("div#clip", joined)

        good = page('<div id="ok" class="ell">This text is far too wide for eighty pixels</div>', css)
        errors_good, warnings_good, _ = check_browser(good, chrome=chrome)
        self.assertEqual((errors_good, warnings_good), ([], []))

    def test_browser_catches_dark_mode_low_contrast_red_to_green(self):
        chrome = _find_chrome(None)
        bad_css = (
            "body{margin:0;background:#fff;color:#111;font:14px/1.5 sans-serif}"
            "@media(prefers-color-scheme:dark){body{background:#121e29;color:#1e2f3d}}"
        )
        bad = page("<p>Dark mode unreadable prose</p>", bad_css)
        errors, warnings, _ = check_browser(bad, chrome=chrome)
        self.assertEqual(errors, [])
        joined = "\n".join(warnings)
        self.assertIn("browser[dark:", joined)
        self.assertIn("contrast_failures", joined)
        self.assertNotIn("browser[light:", joined)

        good_css = bad_css.replace("color:#1e2f3d", "color:#e6eff9")
        errors_good, warnings_good, _ = check_browser(page("<p>Dark mode readable prose</p>", good_css), chrome=chrome)
        self.assertEqual((errors_good, warnings_good), ([], []))

    def test_browser_traverses_tabs_and_catches_tab2_regression(self):
        chrome = _find_chrome(None)
        css = (
            ":root{--bg:#fff;--ink:#172e43;--panel:#f2f5f8}"
            "@media(prefers-color-scheme:dark){:root{--bg:#121e29;--ink:#e6eff9;--panel:#1c2d3d}}"
            "body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.5 sans-serif}"
            "button{color:var(--ink);background:var(--panel);border:1px solid var(--ink);padding:4px 8px}"
            "[hidden]{display:none}"
        )
        body_tpl = (
            '<div role="tablist">'
            '<button id="t1" role="tab" aria-selected="true">Tab 1</button>'
            '<button id="t2" role="tab" aria-selected="false">Tab 2</button>'
            "</div>"
            '<div id="p1">Clean tab one</div>'
            '<div id="p2" hidden>__P2__</div>'
            "<script>"
            "const p1=document.getElementById('p1'),p2=document.getElementById('p2');"
            "document.getElementById('t1').onclick=()=>{p1.hidden=false;p2.hidden=true;};"
            "document.getElementById('t2').onclick=()=>{p1.hidden=true;p2.hidden=false;};"
            "</script>"
        )
        bad = page(body_tpl.replace("__P2__", '<div id="wide2" style="width:900px">Overflow in tab 2</div>'), css)
        errors, warnings, reports = check_browser(bad, chrome=chrome)
        self.assertEqual(errors, [])
        joined = "\n".join(warnings)
        self.assertIn("horizontal overflow", joined)
        self.assertIn("div#wide2", joined)
        self.assertGreaterEqual(reports["light"]["viewports"]["360"]["states_checked"], 2)

        good = page(body_tpl.replace("__P2__", '<div id="ok2">Clean tab two</div>'), css)
        errors_good, warnings_good, reports_good = check_browser(good, chrome=chrome)
        self.assertEqual((errors_good, warnings_good), ([], []))
        self.assertGreaterEqual(reports_good["light"]["viewports"]["960"]["states_checked"], 2)

    def test_browser_all_official_assets_pass_with_sha256_receipt(self):
        chrome = _find_chrome(None)
        assets_dir = Path(__file__).resolve().parent.parent / "assets"
        asset_files = sorted(assets_dir.glob("*.html"))
        self.assertEqual(len(asset_files), 7)
        for path in asset_files:
            with self.subTest(asset=path.name):
                raw = path.read_bytes()
                source = raw.decode("utf-8")
                self.assertEqual(check_html(source), ([], []))
                errors, warnings, reports = check_browser(source, chrome=chrome)
                self.assertEqual((errors, warnings), ([], []), f"{path.name}: {errors} {warnings}")
                receipt = build_receipt(raw, reports, errors, warnings)
                self.assertEqual(receipt["status"], "PASS")
                self.assertEqual(len(receipt["sha256"]), 12)
                self.assertEqual(receipt["overflow"], 0)
                self.assertEqual(receipt["clip"], 0)
                self.assertEqual(receipt["svg_overlap"], 0)
                self.assertGreaterEqual(receipt["min_contrast"]["light"], 3.0)
                self.assertGreaterEqual(receipt["min_contrast"]["dark"], 3.0)
                line = format_receipt(receipt)
                self.assertRegex(line, r"^\[PASS sha256=[0-9a-f]{12} states=\d+ overflow=0 clip=0 svg_overlap=0 ")
