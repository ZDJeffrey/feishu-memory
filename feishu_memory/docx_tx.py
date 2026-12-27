"""DocxXML parsing, normalization, draft formatting, Mermaid styling, resource conservation, and table upserts."""

import copy
import re
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from html import escape as xml_escape
from html import unescape as xml_unescape
from pathlib import Path
from urllib.parse import quote, unquote

HEADING = re.compile(r"h([1-9])$")
MERMAID_WB_RE = re.compile(r'<whiteboard\b(?![^>]*\bpath=)[^>]*\btype="mermaid"[^>]*>([\s\S]*?)</whiteboard>')
MERMAID_RAW_RE = re.compile(r'<whiteboard\b((?:[^>"\']|"[^"]*"|\'[^\']*\')*?)(?<!/)>([\s\S]*?)</whiteboard>')
PRE_OR_WB_RE = re.compile(
    r'(<whiteboard\b(?:[^>"\']|"[^"]*"|\'[^\']*\')*(?:/>|>[\s\S]*?</whiteboard>))'
    r'|(<pre\b(?:[^>"\']|"[^"]*"|\'[^\']*\')*>[\s\S]*?</pre>)'
)
COMMENT_OR_PROTECTED_RE = re.compile(
    r'(<whiteboard\b(?:[^>"\']|"[^"]*"|\'[^\']*\')*(?:/>|>[\s\S]*?</whiteboard>))'
    r'|(<pre\b(?:[^>"\']|"[^"]*"|\'[^\']*\')*>[\s\S]*?</pre>)'
    r"|(<!--[\s\S]*?-->)"
)
NATIVE_RESOURCE_TAGS = {
    "sheet",
    "bitable",
    "base_ref",
    "html5-block",
    "synced_block",
    "synced_reference",
    "synced_source",
}
BARE_AMP_RE = re.compile(r"&(?!(?:amp|lt|gt|quot|apos|#\d+|#x[0-9a-fA-F]+);)")
FEISHU_COLOR_REVERSE_MAP = {
    "rgba(245,246,247,0.9)": "light-gray",
    "rgb(240,244,255)": "light-blue",
}
MERMAID_SUBGRAPH_PALETTE = (
    ("#6B81A6", "#4A6596"),
    ("#5A896E", "#3F6E54"),
    ("#8677AD", "#685794"),
    ("#7A828E", "#5C6470"),
)
MERMAID_SUBGRAPH_RE = re.compile(r"^\s*subgraph\s+([A-Za-z_][A-Za-z0-9_-]*)(?:\s*\[.*\]\s*$|\s*$)")
DRAFT_META_RE = re.compile(
    r"^\s*<!--\s*feishu-memory:v1\s+obj=(\S+)\s+rev=(\d+)\s+scope=(section|all)(?:\s+heading=(\S+))?\s*-->"
)


def text_with_br(el):
    """Extract plain text from an element while turning nested <br /> tags into newlines."""
    parts = ["\n" if el.tag == "br" else "", el.text or ""]
    for child in el:
        parts.append(text_with_br(child))
        parts.append(child.tail or "")
    return "".join(parts)


def strip_xml_comments(xml_content):
    """Strip XML comments outside <pre> and <whiteboard> blocks before wire submission."""

    def repl(match):
        if match.group(3) is not None:
            return ""
        return match.group(0)

    return COMMENT_OR_PROTECTED_RE.sub(repl, xml_content).strip()


def build_draft_meta_comment(obj_token, rev, scope, heading=None):
    """Build a safe single-line XML metadata header comment with optional encoded heading."""
    safe_obj = str(obj_token).replace("--", "_")
    safe_rev = str(rev).replace("--", "_")
    safe_scope = "all" if scope == "all" else "section"
    if safe_scope == "section" and heading is not None and str(heading).strip():
        encoded_heading = quote(str(heading).strip(), safe="").replace("-", "%2D")
        return f"<!-- feishu-memory:v1 obj={safe_obj} rev={safe_rev} scope=section heading={encoded_heading} -->"
    return f"<!-- feishu-memory:v1 obj={safe_obj} rev={safe_rev} scope={safe_scope} -->"


def parse_draft_meta_comment(xml_content):
    """Parse base obj_token, revision, scope, and optional heading from a feishu-memory draft header comment."""
    match = DRAFT_META_RE.match(xml_content or "")
    if not match:
        return None
    meta = {"obj": match.group(1), "rev": int(match.group(2)), "scope": match.group(3)}
    if match.group(4) is not None:
        meta["heading"] = unquote(match.group(4))
    return meta


def _newlines_to_br(el):
    if el.text:
        text = el.text.replace("\r\n", "\n").replace("\r", "\n")
        if "\n" in text:
            parts = text.split("\n")
            el.text = parts[0]
            for idx, part in enumerate(parts[1:]):
                br = ET.Element("br")
                br.tail = part
                el.insert(idx, br)
        else:
            el.text = text
    i = 0
    while i < len(el):
        child = el[i]
        if child.tag != "br":
            _newlines_to_br(child)
        if child.tail:
            tail = child.tail.replace("\r\n", "\n").replace("\r", "\n")
            if "\n" in tail:
                parts = tail.split("\n")
                child.tail = parts[0]
                for offset, part in enumerate(parts[1:], 1):
                    br = ET.Element("br")
                    br.tail = part
                    el.insert(i + offset, br)
                i += len(parts)
                continue
            child.tail = tail
        i += 1


def normalize_pre_blocks(xml_content):
    """Wrap bare <pre> bodies in <code> and convert raw newlines into <br /> tags for Feishu DocxXML."""

    def repl(match):
        if match.group(1):
            return match.group(1)
        raw_pre = match.group(2)
        try:
            pre = ET.fromstring(raw_pre)
        except ET.ParseError:
            return raw_pre
        if "language" in pre.attrib:
            lang = pre.attrib.pop("language")
            pre.attrib.setdefault("lang", lang)
        if (
            len(pre) == 1
            and pre[0].tag == "code"
            and not (pre.text and pre.text.strip())
            and not (pre[0].tail and pre[0].tail.strip())
        ):
            code = pre[0]
            pre.text = None
            code.tail = None
        else:
            code = ET.Element("code")
            code.text = pre.text
            code[:] = list(pre)
            pre.text = None
            pre[:] = [code]
        if code.text:
            first = code.text.replace("\r\n", "\n").replace("\r", "\n")
            if first.startswith("\n"):
                first = first[1:]
            if not len(code) and first.endswith("\n"):
                first = first[:-1]
            code.text = first
        if len(code) and code[-1].tail:
            last = code[-1].tail.replace("\r\n", "\n").replace("\r", "\n")
            if last.endswith("\n"):
                last = last[:-1]
            code[-1].tail = last
        _newlines_to_br(code)
        return ET.tostring(pre, encoding="unicode").replace("<code />", "<code></code>")

    return PRE_OR_WB_RE.sub(repl, xml_content)


def ensure_mermaid_subgraph_styles(code):
    """Append dual-theme mid-luminance styles for unstyled Mermaid subgraphs (auto-naming anonymous quoted subgraphs)."""
    anon_re = re.compile(r'^(\s*subgraph)\s+"([^"]+)"\s*$')
    raw_lines = code.splitlines()
    used_ids = {m.group(1) for ln in raw_lines if (m := MERMAID_SUBGRAPH_RE.match(re.sub(r"%%.*$", "", ln)))}
    norm_lines = []
    anon_idx = 1
    for ln in raw_lines:
        am = anon_re.match(ln)
        if am:
            while f"SG{anon_idx}" in used_ids:
                anon_idx += 1
            sg_name = f"SG{anon_idx}"
            used_ids.add(sg_name)
            norm_lines.append(f'{am.group(1)} {sg_name}["{am.group(2)}"]')
            anon_idx += 1
        else:
            norm_lines.append(ln)
    code = "\n".join(norm_lines)
    uncommented_lines = [re.sub(r"%%.*$", "", line) for line in norm_lines]
    uncommented = "\n".join(uncommented_lines)
    seen = []
    for line in uncommented_lines:
        m = MERMAID_SUBGRAPH_RE.match(line)
        if m:
            sg_id = m.group(1)
            if sg_id not in seen:
                seen.append(sg_id)
    if not seen:
        return code

    additions = []
    for sg_id in seen:
        esc = re.escape(sg_id)
        has_style = re.search(rf"(?m)^\s*style\s+{esc}(?=\s|$)", uncommented)
        has_class = re.search(rf"(?m)^\s*class\s+(?:[^\s,]+,)*{esc}(?:,[^\s,]+)*\s+\S+", uncommented)
        has_inline_class = re.search(rf"(?<![A-Za-z0-9_-]){esc}:::", uncommented)
        if has_style or has_class or has_inline_class:
            continue
        fill, stroke = MERMAID_SUBGRAPH_PALETTE[len(additions) % len(MERMAID_SUBGRAPH_PALETTE)]
        additions.append(f"  style {sg_id} fill:{fill},stroke:{stroke}")
    if not additions:
        return code
    return code.rstrip("\n") + "\n" + "\n".join(additions)


def prepare_mermaid_files(xml_content, work_dir):
    """Extract inline <whiteboard type="mermaid"> blocks into temp .mmd files with subgraph dark-mode styles."""
    counter = 0

    def repl(match):
        nonlocal counter
        raw = match.group(1).strip()
        if "--&gt;" in raw or "&lt;" in raw or "&amp;" in raw:
            raw = xml_unescape(raw)
        styled = ensure_mermaid_subgraph_styles(raw)
        fname = f"_mmd_{counter}.mmd"
        counter += 1
        (Path(work_dir) / fname).write_text(styled + "\n", encoding="utf-8")
        return f'<whiteboard type="mermaid" path="@./{fname}"></whiteboard>'

    return MERMAID_WB_RE.sub(repl, xml_content)


def _sanitize_xml_for_parse(xml_text):
    def repl(match):
        attrs, body = match.group(1), match.group(2)
        if "mermaid" not in attrs:
            return match.group(0)
        if "--&gt;" in body or "&lt;" in body or "&gt;" in body or "&amp;" in body:
            body = xml_unescape(body)
        return f"<whiteboard{attrs}>{xml_escape(body, quote=False)}</whiteboard>"

    return MERMAID_RAW_RE.sub(repl, xml_text)


def parse_xml_blocks(xml_text):
    """Parse DocxXML fragment into top-level Element nodes with line-adjusted ParseError diagnostics."""
    safe = _sanitize_xml_for_parse(xml_text)
    try:
        return list(ET.fromstring(f"<root>\n{safe}</root>"))
    except ET.ParseError as exc:
        lineno, col = exc.position if getattr(exc, "position", None) else (2, 0)
        orig_lines = xml_text.splitlines()
        real_line = max(1, lineno - 1)
        if orig_lines and real_line > len(orig_lines):
            real_line = len(orig_lines)
        msg = re.sub(r"line \d+, column \d+", f"line {real_line}, column {col}", str(exc))
        snippet = ""
        if orig_lines:
            lo = max(1, real_line - 1)
            hi = min(len(orig_lines), real_line + 1)
            ctx = [f"  {'>' if ln == real_line else ' '} {ln}: {orig_lines[ln - 1]}" for ln in range(lo, hi + 1)]
            snippet = "\n" + "\n".join(ctx)
        sys.exit(f"DocxXML 解析失败 ({msg}){snippet}")


def _tostring_stripped(el):
    return ET.tostring(el, encoding="unicode").strip()


def _open_tag(el):
    empty = ET.tostring(ET.Element(el.tag, el.attrib), encoding="unicode", short_empty_elements=False)
    return empty[: -len(el.tag) - 3]


def _serialize_draft_block(block, wire_format=False):
    children = list(block)
    if block.tag == "pre" and not wire_format:
        if len(children) == 1 and children[0].tag == "code" and all(c.tag == "br" for c in children[0]):
            raw_code = text_with_br(children[0])
            if raw_code:
                return f"{_open_tag(block)}<code>\n{xml_escape(raw_code, quote=False)}\n</code></pre>"
            return f"{_open_tag(block)}<code></code></pre>"
        if all(c.tag == "br" for c in children):
            raw_code = text_with_br(block)
            if raw_code:
                return f"{_open_tag(block)}<code>\n{xml_escape(raw_code, quote=False)}\n</code></pre>"
            return f"{_open_tag(block)}<code></code></pre>"
        return _tostring_stripped(block)
    if block.tag in ("ul", "ol", "callout", "blockquote"):
        if (
            not (block.text and block.text.strip())
            and children
            and all(not (c.tail and c.tail.strip()) for c in children)
        ):
            inner = "\n".join(_serialize_draft_block(child, wire_format=wire_format) for child in children)
            return f"{_open_tag(block)}\n{inner}\n</{block.tag}>"
        return _tostring_stripped(block)
    if block.tag == "table":
        if (
            not (block.text and block.text.strip())
            and children
            and all(not (c.tail and c.tail.strip()) for c in children)
        ):
            lines = [_open_tag(block)]
            for child in children:
                grand = list(child)
                if (
                    child.tag in ("thead", "tbody")
                    and not (child.text and child.text.strip())
                    and grand
                    and all(not (g.tail and g.tail.strip()) for g in grand)
                ):
                    lines.append(_open_tag(child))
                    lines.extend(_tostring_stripped(row) for row in grand)
                    lines.append(f"</{child.tag}>")
                else:
                    lines.append(_tostring_stripped(child))
            lines.append(f"</{block.tag}>")
            return "\n".join(lines)
        return _tostring_stripped(block)
    if block.tag == "whiteboard" and block.get("type") == "mermaid":
        code = "".join(block.itertext()).strip()
        if code:
            return f"{_open_tag(block)}\n{code}\n</whiteboard>"
        return f"{_open_tag(block)}</whiteboard>"
    return _tostring_stripped(block)


def format_draft_xml(blocks, keep_ids=False, wire_format=False):
    """Format parsed DocxXML blocks into editable multi-line draft XML with named color normalization."""
    parts = []
    for block in blocks:
        clone = copy.deepcopy(block)
        clone.tail = None
        for el in clone.iter():
            el.attrib.pop("seq-marker", None)
            if not keep_ids:
                el.attrib.pop("id", None)
                if el.tag == "whiteboard" and el.get("type") == "mermaid":
                    el.attrib.pop("token", None)
            for attr, val in list(el.attrib.items()):
                norm = re.sub(r"\s+", "", val).lower()
                if norm in FEISHU_COLOR_REVERSE_MAP:
                    el.attrib[attr] = FEISHU_COLOR_REVERSE_MAP[norm]
        parts.append(_serialize_draft_block(clone, wire_format=wire_format))
    return "\n".join(parts)


def find_section_end(blocks, start_idx, level):
    """Find the exclusive end index for a heading section at the given heading level."""
    return next(
        (
            j
            for j in range(start_idx + 1, len(blocks))
            if HEADING.match(blocks[j].tag) and int(HEADING.match(blocks[j].tag)[1]) <= level
        ),
        len(blocks),
    )


def match_headings(blocks, heading):
    """Return (kind, matches, all_headings) prioritizing exact heading text matches over substring matches."""
    target = str(heading).strip()
    heading_blocks = [(i, b, "".join(b.itertext()).strip()) for i, b in enumerate(blocks) if HEADING.match(b.tag)]
    exact = [(i, b, text) for i, b, text in heading_blocks if text == target]
    if exact:
        return "exact", exact, heading_blocks
    sub = [(i, b, text) for i, b, text in heading_blocks if target and target in text]
    if sub:
        return "substring", sub, heading_blocks
    return "none", [], heading_blocks


def find_heading_index(blocks, heading):
    """Locate a unique heading block (exact match first, then unique substring), or exit with diagnostics."""
    kind, matches, heading_blocks = match_headings(blocks, heading)
    if len(matches) == 1:
        return matches[0][0]
    if kind == "exact":
        detail = "\n".join(f"  - [{n}] {b.tag}: {text}" for n, (_, b, text) in enumerate(matches, 1))
        sys.exit(f"目标标题不唯一（精确匹配到 {len(matches)} 个同名标题）：{heading}\n同名标题列表：\n{detail}")
    if kind == "substring":
        detail = "\n".join(f"  - [{n}] {b.tag}: {text}" for n, (_, b, text) in enumerate(matches, 1))
        sys.exit(f"目标标题存在歧义（子串匹配到 {len(matches)} 个候选标题）：{heading}\n匹配候选：\n{detail}")
    outline = [f"  - {b.tag}: {text}" for _, b, text in heading_blocks if b.tag in ("h1", "h2", "h3")]
    detail = "\n".join(outline) if outline else "  （文档无 h1..h3 标题）"
    sys.exit(f"未找到目标标题：{heading}\n当前文档 h1..h3 标题：\n{detail}")


def last_sibling_block_id(block):
    """Return the block ID for a block or the last list item inside an un-IDed list container."""
    if block.get("id"):
        return block.get("id")
    if block.tag in ("ol", "ul"):
        for li in reversed(list(block)):
            if li.get("id"):
                return li.get("id")
    return None


def print_segments(blocks, to_end):
    """Print contiguous block ID ranges, highlighting native whiteboards and un-IDed list containers."""
    run = []

    def flush():
        if len(run) == 1:
            print(f"block {run[0].get('id')} <{run[0].tag}>")
        elif run:
            print(f"range {run[0].get('id')} … {run[-1].get('id')} ({len(run)} blocks)")
        run.clear()

    for block in blocks:
        if block.get("id"):
            run.append(block)
            if block.tag == "whiteboard" and block.get("type") != "mermaid":
                flush()
                print(f"native whiteboard {block.get('id')}：留在替换范围之外")
        else:
            flush()
            items = [li.get("id") for li in block if li.get("id")]
            print(f"{block.tag} without id ({len(items)} items): {' '.join(items)}")
    flush()
    if to_end:
        print("section reaches document end: --end-block-id -1 also works")


def find_protected_resources(blocks):
    """Find strictly protected native embeds (non-mermaid whiteboard, sheet, bitable, html5, synced blocks)."""
    protected = []
    for block in blocks:
        for el in block.iter():
            if el.tag == "whiteboard" and el.get("type") != "mermaid":
                protected.append(f"原生画板(id={el.get('id')}, token={el.get('token')})")
            elif el.tag in NATIVE_RESOURCE_TAGS:
                ref = el.get("id") or el.get("data-ref") or el.get("token") or el.get("src-block-id")
                protected.append(f"<{el.tag}>({ref})" if ref else f"<{el.tag}>")
    return protected


def collect_media_counter(blocks):
    """Count <img> and <source> media tokens as a multiset for conservation checks."""
    counts = Counter()
    for block in blocks:
        for el in block.iter():
            if el.tag == "img":
                key = el.get("token") or el.get("src") or el.get("file-token") or el.get("id") or "<unnamed>"
                counts[("img", key)] += 1
            elif el.tag == "source":
                key = el.get("token") or el.get("file-token") or el.get("name") or el.get("id") or "<unnamed>"
                counts[("source", key)] += 1
    return counts


def ensure_resources_conserved(old_blocks, new_blocks=None):
    """Block strict protected resource replacement and any dropped <img>/<source> media tokens."""
    protected = find_protected_resources(old_blocks)
    if protected:
        sys.exit(
            f"中止：替换范围内包含受保护资源 {', '.join(protected)}。"
            "请用 docs +fetch --detail full 定位要改的块，按 block ID 使用 docs +update 精确局部编辑，避开受保护资源。"
        )
    if new_blocks is None:
        return
    missing = collect_media_counter(old_blocks) - collect_media_counter(new_blocks)
    if missing:
        items = []
        for (tag, key), cnt in missing.items():
            label = "图片" if tag == "img" else "附件"
            suffix = f"×{cnt}" if cnt > 1 else ""
            items.append(f"{label}(token={key}){suffix}")
        sys.exit(
            f"中止：替换范围丢失受保护媒体资源 {', '.join(items)}。"
            "请在草稿中保留原有 <img>/<source> 标签，或用 docs +fetch --detail full 按 block ID 精确局部编辑。"
        )


def parse_cell_elements(cell_str):
    """Parse a table cell string (plain text or inline DocxXML) into child elements."""
    s = str(cell_str).strip()
    if any(tag in s for tag in ("<p", "<ul", "<ol", "<a ", "<b>", "<em>", "<code>", "<span", "<latex", "<br")):
        safe = BARE_AMP_RE.sub("&amp;", s)
        wrapped = safe if safe.startswith(("<p", "<ul", "<ol")) else f"<p>{safe}</p>"
        try:
            return list(ET.fromstring(f"<cell>{wrapped}</cell>"))
        except ET.ParseError as exc:
            sys.exit(f"单元格 XML 解析失败 ({exc})：{s}")
    p = ET.Element("p")
    p.text = s
    return [p]


def table_column_count(table):
    """Determine expected column count from the first row, falling back to <colgroup> or max existing row width."""
    first_tr = table.find("./thead/tr")
    if first_tr is None:
        first_tr = table.find(".//tr")
    if first_tr is not None:
        first_cells = [c for c in first_tr if c.tag in ("th", "td")]
        if first_cells:
            return len(first_cells)
    cols = table.findall("./colgroup/col")
    if cols:
        return len(cols)
    row_widths = [len([c for c in tr if c.tag in ("th", "td")]) for tr in table.findall(".//tr")]
    return max(row_widths, default=0)


def apply_table_upserts(table, row_specs):
    """Clone a <table> and sequentially apply (key, cells) upserts while validating column width and unique keys."""
    expected_cols = table_column_count(table)
    seen_keys = set()
    for key, cells in row_specs:
        target_key = key.strip()
        if target_key in seen_keys:
            sys.exit(f"中止：同批 upsert-table-row 存在重复行键「{target_key}」，请合并为单条操作后再提交。")
        seen_keys.add(target_key)
        if expected_cols > 0 and len(cells) != expected_cols:
            sys.exit(f"中止：表格行「{target_key}」列数不匹配（期望 {expected_cols} 列，实际传入 {len(cells)} 列）。")

    clone = ET.fromstring(ET.tostring(table, encoding="unicode"))
    for el in clone.iter():
        el.attrib.pop("id", None)

    tbody = clone.find("tbody")
    if tbody is None:
        tbody = ET.SubElement(clone, "tbody")

    actions = []
    for key, cells in row_specs:
        new_tr = ET.Element("tr")
        for c in cells:
            td = ET.SubElement(new_tr, "td")
            for child in parse_cell_elements(c):
                td.append(child)

        replaced = False
        target_key = key.strip()
        for i, tr in enumerate(list(tbody.findall("tr"))):
            tds = tr.findall("td")
            if tds and "".join(tds[0].itertext()).strip() == target_key:
                if len(tds) == len(cells):
                    for old_td, new_td in zip(tds, new_tr.findall("td")):
                        new_td.attrib.update(old_td.attrib)
                tbody.remove(tr)
                tbody.insert(i, new_tr)
                replaced = True
                break
        if not replaced:
            tbody.append(new_tr)
        actions.append((target_key, "更新行" if replaced else "追加行"))
    return clone, actions


def extract_table_row_baselines(table):
    """Capture per-row-key cell (char_len, link_count) baselines from an existing <table>."""
    baselines = {}
    for tr in table.findall("./tbody/tr"):
        tds = tr.findall("td")
        if not tds:
            continue
        row_key = "".join(tds[0].itertext()).strip()
        baselines[row_key] = [(len("".join(td.itertext()).strip()), sum(1 for _ in td.iter("a"))) for td in tds]
    return baselines
