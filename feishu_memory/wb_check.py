"""Zero-vision-token geometry, topology, and dual-theme WCAG contrast checker for Feishu whiteboards."""

from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from feishu_memory import storage
from feishu_memory.cache import WikiCache
from feishu_memory.client import Cli

LIGHT_CANVAS = (255.0, 255.0, 255.0)
DARK_CANVAS = (25.0, 25.0, 25.0)
LIGHT_DEFAULT_FILL = (245.0, 246.0, 247.0)
DARK_DEFAULT_FILL = (38.0, 42.0, 51.0)
DARK_SECTION_FILL = (31.0, 35.0, 41.0)
LIGHT_ADAPTIVE_TEXT = (31.0, 35.0, 41.0)
DARK_ADAPTIVE_TEXT = (245.0, 246.0, 247.0)

_NAMED_COLORS: dict[str, tuple[float, float, float, float]] = {
    "black": (0.0, 0.0, 0.0, 1.0),
    "white": (255.0, 255.0, 255.0, 1.0),
    "red": (255.0, 0.0, 0.0, 1.0),
    "green": (0.0, 128.0, 0.0, 1.0),
    "blue": (0.0, 0.0, 255.0, 1.0),
    "gray": (128.0, 128.0, 128.0, 1.0),
    "grey": (128.0, 128.0, 128.0, 1.0),
}
_HEX_RE = re.compile(r"^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
_RGB_RE = re.compile(
    r"^rgba?\(\s*([\d.]+)\s*[,\s]\s*([\d.]+)\s*[,\s]\s*([\d.]+)(?:\s*[,/]\s*([\d.]+)(%)?)?\s*\)$",
    re.I,
)
_WB_TOKEN_RE = re.compile(r"""<whiteboard\b[^>]*\btoken=["']([^"']+)["']""", re.I)
_STYLE_PROP_RE = re.compile(r"([a-z-]+)\s*:\s*([^;]+)", re.I)


def parse_color(raw: Any) -> tuple[float, float, float, float] | None:
    """Parse a hex, rgb()/rgba(), or named color string into (r, g, b, a)."""
    if not isinstance(raw, str):
        return None
    s = raw.strip()
    if not s or s.lower() in ("none", "transparent"):
        return None
    low = s.lower()
    if low in _NAMED_COLORS:
        return _NAMED_COLORS[low]
    m = _HEX_RE.match(s)
    if m:
        h = m.group(1)
        if len(h) == 3:
            return (float(int(h[0] * 2, 16)), float(int(h[1] * 2, 16)), float(int(h[2] * 2, 16)), 1.0)
        if len(h) == 6:
            return (float(int(h[0:2], 16)), float(int(h[2:4], 16)), float(int(h[4:6], 16)), 1.0)
        return (
            float(int(h[0:2], 16)),
            float(int(h[2:4], 16)),
            float(int(h[4:6], 16)),
            int(h[6:8], 16) / 255.0,
        )
    m = _RGB_RE.match(s)
    if m:
        alpha = 1.0 if m.group(4) is None else float(m.group(4))
        if m.group(5) == "%":
            alpha /= 100.0
        return (
            max(0.0, min(255.0, float(m.group(1)))),
            max(0.0, min(255.0, float(m.group(2)))),
            max(0.0, min(255.0, float(m.group(3)))),
            max(0.0, min(1.0, alpha)),
        )
    return None


def blend(
    fg: tuple[float, float, float],
    alpha: float,
    bg: tuple[float, float, float],
) -> tuple[float, float, float]:
    """Alpha-composite foreground RGB over opaque background RGB in sRGB space."""
    a = max(0.0, min(1.0, alpha))
    return (
        fg[0] * a + bg[0] * (1.0 - a),
        fg[1] * a + bg[1] * (1.0 - a),
        fg[2] * a + bg[2] * (1.0 - a),
    )


def relative_luminance(rgb: tuple[float, float, float]) -> float:
    """Compute WCAG 2.2 relative luminance for an 8-bit sRGB triple."""

    def _lin(c: float) -> float:
        s = max(0.0, min(255.0, c)) / 255.0
        return s / 12.92 if s <= 0.04045 else ((s + 0.055) / 1.055) ** 2.4

    return 0.2126 * _lin(rgb[0]) + 0.7152 * _lin(rgb[1]) + 0.0722 * _lin(rgb[2])


def contrast_ratio(c1: tuple[float, float, float], c2: tuple[float, float, float]) -> float:
    """Compute WCAG 2.2 contrast ratio between two opaque sRGB triples."""
    l1 = relative_luminance(c1)
    l2 = relative_luminance(c2)
    return (max(l1, l2) + 0.05) / (min(l1, l2) + 0.05)


def rgb_to_hex(rgb: tuple[float, float, float]) -> str:
    """Format an RGB triple as lowercase #rrggbb."""
    return "#" + "".join(f"{int(round(max(0.0, min(255.0, c)))):02x}" for c in rgb)


def extract_nodes(payload: Any) -> list[dict[str, Any]]:
    """Extract the whiteboard node list from raw export JSON."""
    if isinstance(payload, list):
        return [n for n in payload if isinstance(n, dict)]
    if isinstance(payload, dict):
        if isinstance(payload.get("nodes"), list):
            return [n for n in payload["nodes"] if isinstance(n, dict)]
        data = payload.get("data")
        if isinstance(data, dict) and isinstance(data.get("nodes"), list):
            return [n for n in data["nodes"] if isinstance(n, dict)]
    raise ValueError("invalid whiteboard raw JSON: expected nodes list")


def _num(value: Any, default: float = 0.0) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        m = re.match(r"^\s*([-+]?\d+(?:\.\d+)?)", value)
        if m:
            return float(m.group(1))
    return default


def _parse_style_attr(style_str: str | None) -> dict[str, str]:
    if not style_str:
        return {}
    return {k.lower(): v.strip() for k, v in _STYLE_PROP_RE.findall(style_str)}


def _svg_attr(elem: ET.Element, name: str, inherited: dict[str, str] | None = None) -> str | None:
    styles = _parse_style_attr(elem.get("style"))
    if name in styles:
        return styles[name]
    val = elem.get(name)
    if val is not None:
        return val
    if inherited and name in inherited:
        return inherited[name]
    return None


def _svg_dims(root: ET.Element) -> tuple[float, float]:
    vb = root.get("viewBox")
    if vb:
        parts = re.split(r"[\s,]+", vb.strip())
        if len(parts) == 4:
            try:
                return float(parts[2]), float(parts[3])
            except ValueError:
                pass
    return _num(root.get("width"), 0.0), _num(root.get("height"), 0.0)


def _svg_background_fill(svg_code: str) -> tuple[tuple[float, float, float], float] | None:
    if not svg_code or not svg_code.strip():
        return None
    try:
        root = ET.fromstring(svg_code)
    except ET.ParseError:
        return None
    vb_w, vb_h = _svg_dims(root)
    vb_area = vb_w * vb_h
    for elem in root.iter():
        tag = elem.tag.rsplit("}", 1)[-1].lower()
        if tag != "rect":
            continue
        fill = parse_color(_svg_attr(elem, "fill"))
        if not fill:
            continue
        rw_raw = elem.get("width", "")
        rh_raw = elem.get("height", "")
        full_pct = rw_raw.strip() == "100%" and rh_raw.strip() == "100%"
        rw = vb_w if rw_raw.strip() == "100%" else _num(rw_raw, 0.0)
        rh = vb_h if rh_raw.strip() == "100%" else _num(rh_raw, 0.0)
        covers = full_pct or (vb_area > 0 and rw * rh >= 0.5 * vb_area) or (vb_area <= 0 and rw > 0 and rh > 0)
        if not covers:
            continue
        fop = _num(_svg_attr(elem, "fill-opacity"), 1.0)
        op = _num(_svg_attr(elem, "opacity"), 1.0)
        alpha = max(0.0, min(1.0, fill[3] * fop * op))
        if alpha > 0:
            return (fill[:3], alpha)
    return None


def _build_parent_map(nodes: list[dict[str, Any]]) -> dict[str, str]:
    parent_map: dict[str, str] = {}
    for node in nodes:
        nid = node.get("id")
        pid = node.get("parent_id")
        if isinstance(nid, str) and isinstance(pid, str) and pid:
            parent_map[nid] = pid
        for cid in node.get("children") or ():
            if isinstance(cid, str) and isinstance(nid, str) and cid not in parent_map:
                parent_map[cid] = nid
    return parent_map


def _global_geometry(
    nodes: list[dict[str, Any]],
    by_id: dict[str, dict[str, Any]],
    parent_map: dict[str, str],
) -> tuple[dict[str, tuple[float, float, float, float]], dict[str, set[str]]]:
    bboxes: dict[str, tuple[float, float, float, float]] = {}
    ancestors: dict[str, set[str]] = {}
    for node in nodes:
        nid = str(node.get("id") or "")
        gx = _num(node.get("x"), 0.0)
        gy = _num(node.get("y"), 0.0)
        gw = _num(node.get("width"), 0.0)
        gh = _num(node.get("height"), 0.0)
        anc: set[str] = set()
        cur = parent_map.get(nid)
        while cur and cur not in anc and cur in by_id:
            anc.add(cur)
            pnode = by_id[cur]
            # Section children use section-local coordinates; group children are already global.
            if pnode.get("type") == "section":
                gx += _num(pnode.get("x"), 0.0)
                gy += _num(pnode.get("y"), 0.0)
            cur = parent_map.get(cur)
        bboxes[nid] = (gx, gy, gw, gh)
        ancestors[nid] = anc
    return bboxes, ancestors


def _resolve_node_fill(
    node: dict[str, Any],
    theme: str,
) -> tuple[tuple[float, float, float], float, bool] | None:
    ntype = node.get("type")
    if ntype == "svg":
        svg_code = (node.get("svg") or {}).get("svg_code") or ""
        bg = _svg_background_fill(svg_code)
        return (bg[0], bg[1], True) if bg else None

    style = node.get("style") or {}
    raw_opacity = style.get("fill_opacity", node.get("fill_opacity"))
    if raw_opacity is not None and _num(raw_opacity, 100.0) <= 0:
        return None
    opacity = 1.0 if raw_opacity is None else max(0.0, min(1.0, _num(raw_opacity, 100.0) / 100.0))

    fill_color = style.get("fill_color", node.get("fill_color"))
    fill_type = style.get("fill_color_type", node.get("fill_color_type"))
    theme_code = style.get("theme_fill_color_code", node.get("theme_fill_color_code"))
    parsed = parse_color(fill_color)

    if fill_type == 1:
        if not parsed:
            return None
        return (parsed[:3], parsed[3] * opacity, True)

    has_fill = bool(parsed) or (
        fill_type == 0 and (theme_code not in (None, -1) or ntype in ("section", "composite_shape", "sticky_note"))
    )
    if ntype == "text_shape" and not parsed:
        has_fill = False
    if not has_fill:
        return None

    if theme == "light":
        if parsed and relative_luminance(parsed[:3]) > 0.5:
            return (parsed[:3], parsed[3] * opacity, False)
        return (LIGHT_DEFAULT_FILL, opacity, False)
    dark_rgb = DARK_SECTION_FILL if ntype == "section" else DARK_DEFAULT_FILL
    return (dark_rgb, opacity, False)


def _resolve_text_color(
    node: dict[str, Any],
    text_obj: dict[str, Any],
    theme: str,
) -> tuple[tuple[float, float, float], float, bool]:
    style = node.get("style") or {}
    tct = text_obj.get("text_color_type", style.get("text_color_type"))
    tc = text_obj.get("text_color", style.get("text_color"))
    if tct == 1:
        parsed = parse_color(tc)
        if parsed:
            return (parsed[:3], parsed[3], True)
    return (LIGHT_ADAPTIVE_TEXT if theme == "light" else DARK_ADAPTIVE_TEXT, 1.0, False)


def _point_in_box(px: float, py: float, box: tuple[float, float, float, float]) -> bool:
    x, y, w, h = box
    return w > 0 and h > 0 and x <= px <= x + w and y <= py <= y + h


def _classify_contrast_reason(
    light_cr: float,
    dark_cr: float,
    *,
    is_adaptive_text: bool,
    has_opaque_light_fixed_bg: bool,
    is_svg: bool = False,
) -> str:
    if dark_cr < 3.0 <= light_cr:
        if is_svg:
            return "svg_dark_text_on_dark_canvas"
        if is_adaptive_text and has_opaque_light_fixed_bg:
            return "opaque_light_fill_with_adaptive_text"
        return "dark_mode_low_contrast"
    if light_cr < 3.0 <= dark_cr:
        return "light_mode_low_contrast"
    return "dual_theme_low_contrast"


def _is_bold_text(text_obj: dict[str, Any]) -> bool:
    weight = text_obj.get("font_weight")
    if isinstance(weight, str) and weight.lower() == "bold":
        return True
    if isinstance(weight, (int, float)) and weight >= 700:
        return True
    return bool(text_obj.get("bold") or text_obj.get("font_weight") == "700")


def _scan_svg_texts(
    node_id: str,
    svg_code: str,
    ext_light_bg: tuple[float, float, float],
    ext_dark_bg: tuple[float, float, float],
) -> tuple[int, list[dict[str, Any]], list[dict[str, Any]], float | None, float | None]:
    if not svg_code or not svg_code.strip():
        return 0, [], [], None, None
    try:
        root = ET.fromstring(svg_code)
    except ET.ParseError:
        return 0, [], [], None, None

    vb_w, vb_h = _svg_dims(root)
    vb_area = vb_w * vb_h
    rects: list[tuple[float, float, float, float, bool, tuple[float, float, float], float]] = []
    failures: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    text_count = 0
    min_l: float | None = None
    min_d: float | None = None

    def walk(elem: ET.Element, inherited: dict[str, str]) -> None:
        nonlocal text_count, min_l, min_d
        cur_inh = dict(inherited)
        for key in ("fill", "fill-opacity", "opacity", "font-size", "font-weight"):
            val = _svg_attr(elem, key)
            if val is not None:
                cur_inh[key] = val
        tag = elem.tag.rsplit("}", 1)[-1].lower()
        if tag == "rect":
            fill = parse_color(cur_inh.get("fill"))
            if fill:
                rx = _num(elem.get("x"), 0.0)
                ry = _num(elem.get("y"), 0.0)
                rw_raw = (elem.get("width") or "").strip()
                rh_raw = (elem.get("height") or "").strip()
                full = rw_raw == "100%" and rh_raw == "100%"
                rw = vb_w if rw_raw == "100%" else _num(rw_raw, 0.0)
                rh = vb_h if rh_raw == "100%" else _num(rh_raw, 0.0)
                if not full and vb_area > 0 and rw * rh >= 0.8 * vb_area:
                    full = True
                fop = _num(cur_inh.get("fill-opacity"), 1.0)
                op = _num(cur_inh.get("opacity"), 1.0)
                alpha = max(0.0, min(1.0, fill[3] * fop * op))
                if alpha > 0 and (full or (rw > 0 and rh > 0)):
                    rects.append((rx, ry, rw, rh, full, fill[:3], alpha))
        elif tag == "text":
            snippet = " ".join("".join(elem.itertext()).split())
            if snippet:
                fill_raw = cur_inh.get("fill")
                fill = parse_color(fill_raw) if fill_raw is not None else (0.0, 0.0, 0.0, 1.0)
                if fill is not None:
                    text_count += 1
                    has_xy = elem.get("x") is not None and elem.get("y") is not None
                    tx = _num(elem.get("x"), vb_w / 2.0)
                    ty = _num(elem.get("y"), vb_h / 2.0)
                    bg_l = ext_light_bg
                    bg_d = ext_dark_bg
                    for rx, ry, rw, rh, full, rgb, alpha in rects:
                        covers = full or (has_xy and rx <= tx <= rx + rw and ry <= ty <= ry + rh)
                        if covers:
                            bg_l = blend(rgb, alpha, bg_l)
                            bg_d = blend(rgb, alpha, bg_d)
                    fop = _num(cur_inh.get("fill-opacity"), 1.0)
                    op = _num(cur_inh.get("opacity"), 1.0)
                    t_alpha = max(0.0, min(1.0, fill[3] * fop * op))
                    fg_l = blend(fill[:3], t_alpha, bg_l)
                    fg_d = blend(fill[:3], t_alpha, bg_d)
                    l_cr = contrast_ratio(fg_l, bg_l)
                    d_cr = contrast_ratio(fg_d, bg_d)
                    min_l = l_cr if min_l is None else min(min_l, l_cr)
                    min_d = d_cr if min_d is None else min(min_d, d_cr)
                    min_cr = min(l_cr, d_cr)
                    font_size = _num(cur_inh.get("font-size"), 14.0)
                    fw = cur_inh.get("font-weight", "")
                    bold = fw.lower() == "bold" or _num(fw, 400.0) >= 700.0
                    if min_cr < 3.0:
                        warnings.append(
                            {
                                "node_id": node_id,
                                "text": snippet[:40],
                                "light_cr": round(l_cr, 2),
                                "dark_cr": round(d_cr, 2),
                                "severity": "high",
                                "reason": _classify_contrast_reason(
                                    l_cr,
                                    d_cr,
                                    is_adaptive_text=False,
                                    has_opaque_light_fixed_bg=False,
                                    is_svg=True,
                                ),
                            }
                        )
                    elif min_cr < 4.5 and font_size < 15.0 and not bold:
                        warnings.append(
                            {
                                "node_id": node_id,
                                "text": snippet[:40],
                                "light_cr": round(l_cr, 2),
                                "dark_cr": round(d_cr, 2),
                                "severity": "moderate",
                                "reason": "moderate_contrast",
                            }
                        )
        for child in elem:
            walk(child, cur_inh)

    walk(root, {})
    return text_count, failures, warnings, min_l, min_d


def _connector_endpoints(node: dict[str, Any]) -> list[tuple[str, str]]:
    conn = node.get("connector") if isinstance(node.get("connector"), dict) else {}
    pairs: list[tuple[str, str]] = []
    for side in ("start", "end"):
        obj = node.get(f"{side}_object") or conn.get(f"{side}_object")
        if not isinstance(obj, dict):
            side_data = conn.get(side) or node.get(side)
            if isinstance(side_data, dict):
                obj = side_data.get("attached_object") or side_data.get("object")
        if isinstance(obj, dict):
            target = obj.get("id")
            if isinstance(target, str) and target:
                pairs.append((side, target))
    return pairs


def analyze_whiteboard(payload: Any, label: str = "<memory>") -> dict[str, Any]:
    """Analyze whiteboard raw JSON for dangling connectors and Light/Dark WCAG contrast."""
    nodes = extract_nodes(payload)
    by_id = {str(n["id"]): n for n in nodes if isinstance(n.get("id"), str) and n["id"]}
    parent_map = _build_parent_map(nodes)
    bboxes, ancestors = _global_geometry(nodes, by_id, parent_map)

    indexed = [(idx, str(n.get("id") or f"#{idx}"), n, int(_num(n.get("z_index"), 0.0))) for idx, n in enumerate(nodes)]
    fills_light = {nid: _resolve_node_fill(n, "light") for _, nid, n, _ in indexed}
    fills_dark = {nid: _resolve_node_fill(n, "dark") for _, nid, n, _ in indexed}

    def _composite_bg_at(
        self_id: str,
        self_z: int,
        self_idx: int,
        sx: float,
        sy: float,
        include_self: bool,
    ) -> tuple[tuple[float, float, float], tuple[float, float, float], bool]:
        self_anc = ancestors.get(self_id, set())
        layers: list[tuple[int, int, int, str]] = []
        for idx, oid, _, oz in indexed:
            if oid == self_id:
                continue
            if not _point_in_box(sx, sy, bboxes[oid]):
                continue
            is_anc = oid in self_anc
            if is_anc or (oz, idx) < (self_z, self_idx):
                layers.append((0 if is_anc else 1, oz, idx, oid))
        layers.sort()
        ordered_ids = [oid for _, _, _, oid in layers]
        if include_self:
            ordered_ids.append(self_id)

        bg_l = LIGHT_CANVAS
        bg_d = DARK_CANVAS
        opaque_light_fixed = False
        for lid in ordered_ids:
            fl = fills_light.get(lid)
            fd = fills_dark.get(lid)
            if fl is not None:
                bg_l = blend(fl[0], fl[1], bg_l)
            if fd is not None:
                bg_d = blend(fd[0], fd[1], bg_d)
                if fd[2] and fd[1] >= 0.7 and relative_luminance(fd[0]) > 0.5:
                    opaque_light_fixed = True
                elif fd[1] >= 0.7 and relative_luminance(fd[0]) <= 0.5:
                    opaque_light_fixed = False
        return bg_l, bg_d, opaque_light_fixed

    failures: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    text_count = 0
    min_l: float | None = None
    min_d: float | None = None

    for idx, nid, node, z_idx in indexed:
        ntype = node.get("type")
        if ntype == "connector":
            for side, target_id in _connector_endpoints(node):
                if target_id not in by_id:
                    failures.append(
                        {
                            "node_id": nid,
                            "reason": "dangling_connector",
                            "endpoint": side,
                            "target_id": target_id,
                        }
                    )

        if ntype == "svg":
            gx, gy, gw, gh = bboxes[nid]
            ext_l, ext_d, _ = _composite_bg_at(nid, z_idx, idx, gx + gw / 2.0, gy + gh / 2.0, include_self=False)
            svg_code = (node.get("svg") or {}).get("svg_code") or ""
            s_cnt, s_fail, s_warn, s_ml, s_md = _scan_svg_texts(nid, svg_code, ext_l, ext_d)
            text_count += s_cnt
            failures.extend(s_fail)
            warnings.extend(s_warn)
            if s_ml is not None:
                min_l = s_ml if min_l is None else min(min_l, s_ml)
            if s_md is not None:
                min_d = s_md if min_d is None else min(min_d, s_md)

        text_obj = node.get("text")
        if not isinstance(text_obj, dict):
            continue
        raw_text = text_obj.get("text")
        if not isinstance(raw_text, str) or not raw_text.strip():
            continue

        text_count += 1
        gx, gy, gw, gh = bboxes[nid]
        sx = gx + gw / 2.0
        sy = gy + min(16.0, gh / 2.0) if text_obj.get("vertical_align") == "top" else gy + gh / 2.0
        bg_l, bg_d, opaque_light_fixed = _composite_bg_at(nid, z_idx, idx, sx, sy, include_self=True)

        fg_l_raw, fg_l_a, fg_l_fixed = _resolve_text_color(node, text_obj, "light")
        fg_d_raw, fg_d_a, fg_d_fixed = _resolve_text_color(node, text_obj, "dark")
        fg_l = blend(fg_l_raw, fg_l_a, bg_l)
        fg_d = blend(fg_d_raw, fg_d_a, bg_d)
        l_cr = contrast_ratio(fg_l, bg_l)
        d_cr = contrast_ratio(fg_d, bg_d)
        min_l = l_cr if min_l is None else min(min_l, l_cr)
        min_d = d_cr if min_d is None else min(min_d, d_cr)
        min_cr = min(l_cr, d_cr)
        snippet = " ".join(raw_text.split())[:40]
        font_size = _num(text_obj.get("font_size"), 14.0)
        bold = _is_bold_text(text_obj)

        if min_cr < 3.0:
            warnings.append(
                {
                    "node_id": nid,
                    "text": snippet,
                    "light_cr": round(l_cr, 2),
                    "dark_cr": round(d_cr, 2),
                    "fg_light": rgb_to_hex(fg_l),
                    "bg_light": rgb_to_hex(bg_l),
                    "fg_dark": rgb_to_hex(fg_d),
                    "bg_dark": rgb_to_hex(bg_d),
                    "severity": "high",
                    "reason": _classify_contrast_reason(
                        l_cr,
                        d_cr,
                        is_adaptive_text=not (fg_l_fixed or fg_d_fixed),
                        has_opaque_light_fixed_bg=opaque_light_fixed,
                    ),
                }
            )
        elif min_cr < 4.5 and font_size < 15.0 and not bold:
            warnings.append(
                {
                    "node_id": nid,
                    "text": snippet,
                    "light_cr": round(l_cr, 2),
                    "dark_cr": round(d_cr, 2),
                    "severity": "moderate",
                    "reason": "moderate_contrast",
                }
            )

    status = "FAIL" if failures else ("WARN" if warnings else "PASS")
    return {
        "label": label,
        "status": status,
        "nodes": len(nodes),
        "texts": text_count,
        "min_contrast": {
            "light": round(min_l, 2) if min_l is not None else None,
            "dark": round(min_d, 2) if min_d is not None else None,
        },
        "failures": failures,
        "warnings": warnings,
    }


def extract_whiteboard_tokens(text: str, reference_map: dict[str, Any] | None = None) -> list[str]:
    """Extract deduplicated whiteboard tokens from DocxXML/Markdown and optional reference_map."""
    tokens: list[str] = []
    for tok in _WB_TOKEN_RE.findall(text or ""):
        if tok not in tokens:
            tokens.append(tok)
    if isinstance(reference_map, dict):
        wb_map = reference_map.get("whiteboard")
        if isinstance(wb_map, dict):
            for entry in wb_map.values():
                tok = entry.get("token") if isinstance(entry, dict) else (entry if isinstance(entry, str) else None)
                if isinstance(tok, str) and tok and tok not in tokens:
                    tokens.append(tok)
    return tokens


def export_whiteboard_raw(cli: Cli, token: str, out_dir: Path) -> Any:
    """Export raw whiteboard JSON via lark-cli into out_dir and return the parsed JSON payload."""
    out_file = out_dir / f"{token}.json"
    res = cli(
        "whiteboard",
        "+export",
        "--whiteboard-token",
        token,
        "--output-type",
        "raw",
        "--output",
        str(out_file),
        cwd=str(out_dir),
    )
    if out_file.is_file():
        return json.loads(out_file.read_text(encoding="utf-8"))
    return res


def collect_doc_whiteboard_tokens(
    cache: WikiCache,
    cli: Cli,
    *,
    docs: list[str] | None = None,
    all_wiki: bool = False,
) -> list[tuple[str, str]]:
    """Collect deduplicated (whiteboard_token, label) pairs from target docs or all cached/remote Wiki docs."""
    targets: list[tuple[str, dict[str, Any]]] = []
    if docs:
        for query in docs:
            targets.append(cache.resolve_single_page(query))
    elif all_wiki:
        nodes = cache.load_disk_nodes() or cache.manifest.get("nodes") or {}
        if not nodes:
            sys.exit(f"本地缓存尚未初始化（缺少节点索引 {cache.manifest_path}），请先运行 lark_mem.py sync。")
        targets = sorted(
            ((tok, ent) for tok, ent in nodes.items() if ent.get("type") == "docx"),
            key=lambda item: item[1]["path"],
        )

    docs_dir = cache.root / "docs"
    fetch_needed: list[dict[str, Any]] = []
    found: dict[str, str] = {}

    for _, entry in targets:
        local_md = docs_dir / entry["path"]
        if all_wiki and local_md.is_file():
            content = local_md.read_text(encoding="utf-8")
            local_tokens = extract_whiteboard_tokens(content)
            for tok in local_tokens:
                found.setdefault(tok, f"{entry['path']}:{tok}")
            has_mermaid = "```mermaid" in content.lower()
            if has_mermaid or (not local_tokens and "<whiteboard" in content.lower()):
                fetch_needed.append(entry)
        else:
            fetch_needed.append(entry)

    def _fetch_one(entry: dict[str, Any]) -> tuple[str, list[str]]:
        doc = cli("docs", "+fetch", "--doc", entry["obj"], "--detail", "full")["document"]
        toks = extract_whiteboard_tokens(doc.get("content", ""), doc.get("reference_map"))
        return entry["path"], toks

    if fetch_needed:
        with ThreadPoolExecutor(max_workers=6) as pool:
            for path_label, toks in pool.map(_fetch_one, fetch_needed):
                for tok in toks:
                    found.setdefault(tok, f"{path_label}:{tok}")

    return list(found.items())


def format_report_line(report: dict[str, Any]) -> str:
    """Format a compact single-line summary for a whiteboard analysis report."""
    mc = report["min_contrast"]
    l_s = f"{mc['light']:.2f}" if isinstance(mc.get("light"), (int, float)) else "n/a"
    d_s = f"{mc['dark']:.2f}" if isinstance(mc.get("dark"), (int, float)) else "n/a"
    status = report["status"]
    if status == "PASS":
        return (
            f"OK {report['label']} [PASS nodes={report['nodes']} texts={report['texts']} min_contrast(L={l_s},D={d_s})]"
        )
    if status == "WARN":
        return (
            f"WARN {report['label']} [WARN nodes={report['nodes']} texts={report['texts']} "
            f"warnings={len(report['warnings'])} min_contrast(L={l_s},D={d_s})]"
        )
    return (
        f"FAIL {report['label']} [FAIL nodes={report['nodes']} texts={report['texts']} "
        f"failures={len(report['failures'])} warnings={len(report['warnings'])} "
        f"min_contrast(L={l_s},D={d_s})]"
    )


def _format_issue(item: dict[str, Any], level: str) -> str:
    if item.get("reason") == "dangling_connector":
        return (
            f"  [{level}] node={item['node_id']} dangling_connector ({item['endpoint']} -> missing {item['target_id']})"
        )
    if item.get("reason") == "invalid_json":
        return f"  [{level}] invalid_json ({item.get('detail', '')})"
    tag = f"{level}:{item['severity']}" if level == "WARN" and item.get("severity") == "high" else level
    return (
        f'  [{tag}] node={item["node_id"]} "{item.get("text", "")}" '
        f"L={item.get('light_cr')} D={item.get('dark_cr')} ({item.get('reason')})"
    )


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI parser for wb_check.py."""
    parser = argparse.ArgumentParser(
        prog="wb_check.py",
        description="零视觉 Token 飞书画板原始节点几何、拓扑与浅/深双主题 WCAG 对比度检查器。",
        epilog="""\
输入模式与副作用边界：
  - --raw-file 纯离线只读解析本地 whiteboard +export --output-type raw JSON，零网络、零飞书配置依赖。
  - --token 通过 lark-cli 并发导出指定画板 raw JSON 到临时目录并分析，不修改远端画板。
  - --doc / --all-wiki 结合本地 WikiCache 与 docs +fetch --detail full 自动提取并去重画板 token 批量体检。
  - 判定门禁：悬空连线/缺失节点/JSON 解析错误报 FAIL（L0）；估算双主题对比度 <3.0 报高优先级 WARN，3.0~4.5 非大字报 WARN（L1）。
退出码：0 全部 PASS 或仅 WARN（默认） | 1 存在 FAIL（或 --strict 下存在 WARN） | 2 参数错误
示例：
  python3 scripts/wb_check.py --raw-file /tmp/wb_raw.json
  python3 scripts/wb_check.py --token WB_TOKEN_1 WB_TOKEN_2 --json
  python3 scripts/wb_check.py --doc 项目/架构设计.md --strict""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--raw-file", nargs="+", type=Path, help="离线检查一个或多个 raw 画板 JSON 文件。")
    parser.add_argument("--token", nargs="+", help="通过 lark-cli 并发导出并检查指定画板 token。")
    parser.add_argument("--doc", nargs="+", help="提取指定 Wiki 页面中的全部画板并批量检查。")
    parser.add_argument("--all-wiki", action="store_true", help="扫描全库所有含画板的 Docx 页面并批量体检。")
    parser.add_argument("--mirror", type=Path, help="可选：覆盖本地 Wiki 缓存目录路径。")
    parser.add_argument("--json", action="store_true", help="以 JSON 数组输出结构化检查结果。")
    parser.add_argument("--strict", action="store_true", help="将 WARN 告警一并视为退出码 1。")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run whiteboard geometry and dual-theme contrast checks and return exit status."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if not (args.raw_file or args.token or args.doc or args.all_wiki):
        parser.error("至少指定一种输入源：--raw-file、--token、--doc 或 --all-wiki。")

    reports: list[dict[str, Any]] = []

    if args.raw_file:
        for path in args.raw_file:
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                reports.append(analyze_whiteboard(payload, label=str(path)))
            except (OSError, json.JSONDecodeError, ValueError) as exc:
                reports.append(
                    {
                        "label": str(path),
                        "status": "FAIL",
                        "nodes": 0,
                        "texts": 0,
                        "min_contrast": {"light": None, "dark": None},
                        "failures": [{"node_id": "-", "reason": "invalid_json", "detail": str(exc)}],
                        "warnings": [],
                    }
                )

    online_tokens: list[tuple[str, str]] = []
    cli_obj: Cli | None = None
    if args.token or args.doc or args.all_wiki:
        config = storage.load_config()
        cli_obj = Cli(config["profile"])
        if args.token:
            for tok in args.token:
                online_tokens.append((tok, tok))
        if args.doc or args.all_wiki:
            cache = WikiCache(config, cli=cli_obj, root=args.mirror)
            online_tokens.extend(collect_doc_whiteboard_tokens(cache, cli_obj, docs=args.doc, all_wiki=args.all_wiki))

    if online_tokens and cli_obj is not None:
        deduped: list[tuple[str, str]] = []
        seen: set[str] = set()
        for tok, label in online_tokens:
            if tok not in seen:
                seen.add(tok)
                deduped.append((tok, label))
        tmp_parent = "/tmp" if Path("/tmp").is_dir() else None
        with tempfile.TemporaryDirectory(prefix="wb_check_", dir=tmp_parent) as tmp:
            tmp_dir = Path(tmp)

            def _check_one(item: tuple[str, str]) -> dict[str, Any]:
                tok, label = item
                payload = export_whiteboard_raw(cli_obj, tok, tmp_dir)
                return analyze_whiteboard(payload, label=label)

            with ThreadPoolExecutor(max_workers=6) as pool:
                reports.extend(pool.map(_check_one, deduped))

    if args.json:
        print(json.dumps(reports, ensure_ascii=False))
    else:
        for report in reports:
            print(format_report_line(report))
            for item in report["failures"]:
                print(_format_issue(item, "FAIL"))
            for item in report["warnings"]:
                print(_format_issue(item, "WARN"))

    has_fail = any(r["status"] == "FAIL" for r in reports)
    has_warn = any(r["status"] == "WARN" for r in reports)
    return 1 if (has_fail or (args.strict and has_warn)) else 0
