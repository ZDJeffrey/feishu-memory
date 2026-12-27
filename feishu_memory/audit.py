"""L0/L1 quality diagnostics for DocxXML drafts and cached Markdown pages."""

import re
import sys
from pathlib import Path

from feishu_memory.docx_tx import HEADING, parse_xml_blocks, text_with_br

DISCLAIMER_RE = re.compile(
    r"不代表|不能据此|不等同于|不构成|不是最优值|不是最低|不能外推|不能单独归因|"
    r"仅用于筛选|尚不能断言|简化伪代码|省略了?错误处理|本轮未验证"
)
QUIZ_RE = re.compile(r"想一想为什么|先猜一猜|试着预测|不妨想一想")
FRAGMENT_COLON_RE = re.compile(r"^(?:可能有|主要有|原因有|包括)[^。]{0,8}[:：]$")
INDEX_HEADER_RE = re.compile(r"页面|子页|目录|按任务查找|内容摘要|当前状态|主题")
SKIP_PROSE_TAGS = frozenset({"pre", "code", "whiteboard", "latex"})
BLOCK_BREAK_TAGS = frozenset({"p", "li", "td", "th", "blockquote", "callout", *(f"h{i}" for i in range(1, 10))})
BLOAT_EXEMPT_SUFFIXES = ("部署配置快照.md", "技术写作学习指南.md")
ARCHIVE_DIR_MARKERS = ("历史归档/", "论文/每日导读/2026-11/")
MD_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
MD_TABLE_SEP_RE = re.compile(r"^\|(?:\s*:?-+:?\s*\|)+\s*$")
MD_NON_PARA_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)]|>|(?:---+|\*\*\*+|___+)\s*$)")
MD_HTML_BLOCK_RE = re.compile(r"^\s*</?(?:callout|whiteboard|pre|table|ul|ol|hr|title|latex)\b", re.IGNORECASE)
MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
MD_BOLD_RE = re.compile(r"\*\*.+?\*\*|<b>.+?</b>")
XML_INLINE_TAG_RE = re.compile(r"<[^>]+>")
XML_SKIP_OPEN_RE = re.compile(r"^\s*<(pre|whiteboard|latex)\b", re.IGNORECASE)
CALLOUT_OPEN_RE = re.compile(r"^\s*<callout\b", re.IGNORECASE)
CALLOUT_CLOSE_RE = re.compile(r"^\s*</callout>", re.IGNORECASE)
HTML_LINK_RE = re.compile(r"<a\b", re.IGNORECASE)
BR_TAG_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
INLINE_CODE_RE = re.compile(r"(`+)([^`]|[^`].*?[^`])\1")
XML_SKIP_BLOCK_RE = re.compile(r"<(pre|whiteboard|latex|code)\b[^>]*>[\s\S]*?</\1>", re.IGNORECASE)


def strip_header(text):
    """Strip YAML frontmatter header from cached Markdown documents."""
    return text.split("---\n\n", 1)[1] if text.startswith("---\n") and "---\n\n" in text else text


def block_logical_lines(block):
    """Count logical lines represented by a single top-level DocxXML block."""
    if block.tag == "table":
        return len(block.findall(".//tr"))
    if block.tag in ("ul", "ol"):
        return len(block.findall(".//li"))
    if block.tag == "pre":
        text = text_with_br(block).strip("\n")
        return max(1, len(text.splitlines()))
    if block.tag == "whiteboard":
        text = "".join(block.itertext()).strip("\n")
        return max(1, len(text.splitlines()))
    return 1


def _sentence_snippet(text, start, end):
    left = max((text.rfind(sep, 0, start) for sep in "。！？\n"), default=-1)
    right_candidates = [idx for sep in "。！？\n" if (idx := text.find(sep, end)) != -1]
    right = min(right_candidates) + 1 if right_candidates else len(text)
    snippet = " ".join(text[left + 1 : right].split())
    return snippet[:100] + ("…" if len(snippet) > 100 else "")


def _check_prose_rules(prose_text, page_path="", prefix=""):
    warnings = []
    if not page_path.endswith("写作规范.md"):
        for m in DISCLAIMER_RE.finditer(prose_text):
            snippet = _sentence_snippet(prose_text, m.start(), m.end())
            warnings.append(
                f"{prefix}[anti_disclaimer] 命中免责词「{m.group(0)}」（片段：{snippet}）"
                " — 若非反直觉边界辨析，建议改为正面陈述已验证条件或待验收范围"
            )
    if "交互学习" not in page_path and not page_path.endswith("写作规范.md"):
        for m in QUIZ_RE.finditer(prose_text):
            snippet = _sentence_snippet(prose_text, m.start(), m.end())
            warnings.append(
                f"{prefix}[anti_fragment_and_quiz] 命中课堂猜谜腔「{m.group(0)}」（片段：{snippet}）"
                " — 直接给出机制结论，仅在交互学习页保留引导提问"
            )
    return warnings


def _check_block_rules(block_items, prefix=""):
    hard_errors = []
    soft_warnings = []
    run = []

    def flush_run():
        if len(run) >= 4:
            soft_warnings.append(
                f"{prefix}[anti_text_wall] 连续 {len(run)} 段超过 110 字且均无粗体"
                f"（首段：{run[0][:45]}…）— 请在段首直给结论并用 <b>…</b> 标出关键结论或核心指标"
            )
        run.clear()

    for idx, (is_heading, is_para, text, has_bold) in enumerate(block_items):
        if is_para and len(text) > 260 and not has_bold:
            soft_warnings.append(
                f"{prefix}[anti_text_wall] 单段 {len(text)} 字超过 260 字且无粗体"
                f"（段首：{text[:45]}…）— 请在段首直给结论并用 <b>…</b> 标出关键结论或核心指标"
            )
        if is_para and len(text) > 110 and not has_bold:
            run.append(text)
        else:
            flush_run()
        if is_heading and idx + 1 < len(block_items) and block_items[idx + 1][1]:
            compact = re.sub(r"\s+", "", block_items[idx + 1][2])
            if (len(compact) <= 6 and compact.endswith("。")) or FRAGMENT_COLON_RE.match(compact):
                soft_warnings.append(
                    f"{prefix}[anti_fragment_and_quiz] 标题后紧跟断头短句或悬空冒号「{compact}」"
                    " — 请用完整主谓宾结论句直接承接标题"
                )
    flush_run()
    return hard_errors, soft_warnings


def _check_table_cells(header_cells, body_rows, table_idx, prefix="", old_row_baselines=None):
    hard_errors = []
    soft_warnings = []
    col_count = len(header_cells)
    header_text = " ".join(header_cells)
    is_index = 0 < col_count <= 3 and bool(INDEX_HEADER_RE.search(header_text))
    hard_char_limit = 380 if is_index else 650
    soft_char_limit = 190 if is_index else 320
    br_limit = 2 if is_index else 4
    kind = "索引表" if is_index else "技术表"
    for r_idx, row in enumerate(body_rows, 1):
        row_key = row[0][0] if row else ""
        old_cells = old_row_baselines.get(row_key) if old_row_baselines else None
        for c_idx, (cell_text, br_count, a_count) in enumerate(row, 1):
            old_len, old_links = old_cells[c_idx - 1] if old_cells and c_idx - 1 < len(old_cells) else (None, None)
            if len(cell_text) > hard_char_limit:
                if old_len is not None and old_len > hard_char_limit and len(cell_text) <= old_len:
                    soft_warnings.append(
                        f"{prefix}[anti_fat_cell] 第 {table_idx} 个{kind}第 {r_idx} 行第 {c_idx} 列"
                        f"文本 {len(cell_text)} 字仍超过上限 {hard_char_limit}（较原 {old_len} 字未恶化，已降级放行）"
                    )
                else:
                    hard_errors.append(
                        f"{prefix}[hard_extreme_bloat] 第 {table_idx} 个{kind}第 {r_idx} 行第 {c_idx} 列"
                        f"文本 {len(cell_text)} 字超过硬上限 {hard_char_limit}（{cell_text[:35]}…）"
                    )
            elif len(cell_text) > soft_char_limit:
                soft_warnings.append(
                    f"{prefix}[anti_fat_cell] 第 {table_idx} 个{kind}第 {r_idx} 行第 {c_idx} 列"
                    f"文本 {len(cell_text)} 字超过推荐上限 {soft_char_limit}（{cell_text[:35]}…）"
                )
            if br_count > br_limit:
                soft_warnings.append(
                    f"{prefix}[anti_fat_cell] 第 {table_idx} 个{kind}第 {r_idx} 行第 {c_idx} 列"
                    f"含 {br_count} 个 <br> 超过上限 {br_limit}"
                )
            if is_index and a_count > 8:
                if old_links is not None and old_links > 8 and a_count <= old_links:
                    soft_warnings.append(
                        f"{prefix}[anti_fat_cell] 第 {table_idx} 个{kind}第 {r_idx} 行第 {c_idx} 列"
                        f"含 {a_count} 个链接仍超过上限 8（较原 {old_links} 个未恶化，已降级放行）"
                    )
                else:
                    hard_errors.append(
                        f"{prefix}[hard_extreme_bloat] 第 {table_idx} 个{kind}第 {r_idx} 行第 {c_idx} 列"
                        f"含 {a_count} 个链接超过硬上限 8"
                    )
            elif is_index and a_count > 4:
                soft_warnings.append(
                    f"{prefix}[anti_fat_cell] 第 {table_idx} 个{kind}第 {r_idx} 行第 {c_idx} 列"
                    f"含 {a_count} 个链接超过上限 4"
                )
    return hard_errors, soft_warnings


def _extract_xml_prose(el):
    if el.tag in SKIP_PROSE_TAGS:
        return ""
    parts = [el.text or ""]
    for child in el:
        parts.append(_extract_xml_prose(child))
        parts.append(child.tail or "")
    if el.tag in BLOCK_BREAK_TAGS:
        parts.append("\n")
    return "".join(parts)


def _check_page_bloat(logical_lines, page_path, soft_limit, hard_limit, label, prefix="", old_logical_lines=None):
    if "历史归档/" in page_path or page_path.endswith(BLOAT_EXEMPT_SUFFIXES):
        return [], []
    if logical_lines > hard_limit:
        if old_logical_lines is not None and old_logical_lines > hard_limit and logical_lines <= old_logical_lines:
            return [], [
                f"{prefix}[anti_append_bloat] {label} {logical_lines} 仍超过硬上限 {hard_limit}"
                f"（较原 {old_logical_lines} 行未恶化，已降级放行）— 建议继续合并过时轮次或拆分归档"
            ]
        delta = f"（较原 {old_logical_lines} 行继续膨胀）" if old_logical_lines is not None else ""
        return [
            f"{prefix}[hard_extreme_bloat] {label} {logical_lines} 超过硬上限 {hard_limit}{delta}"
            " — 极端膨胀：请破坏性合并过时轮次、将旧阶段移入 历史归档/ 或拆分为均衡子页"
        ], []
    if logical_lines > soft_limit:
        return [], [
            f"{prefix}[anti_append_bloat] {label} {logical_lines} 超过推荐上限 {soft_limit}"
            " — 建议评估合并过时轮次、将旧阶段移入 历史归档/ 或拆分为均衡子页"
        ]
    return [], []


def find_xml_lint_issues(
    xml_text,
    page_path="",
    full_blocks_after=None,
    old_logical_lines=None,
    old_table_baselines=None,
):
    """Collect (hard_errors, soft_warnings) for a DocxXML payload with monotonic non-regression support."""
    parsed = parse_xml_blocks(xml_text)
    top_blocks = [b for b in parsed if b.tag != "title"]
    prose = "\n".join(_extract_xml_prose(b) for b in top_blocks)
    hard_errors = []
    soft_warnings = _check_prose_rules(prose, page_path=page_path)

    block_items = [
        (bool(HEADING.match(b.tag)), b.tag == "p", "".join(b.itertext()).strip(), b.find(".//b") is not None)
        for b in top_blocks
    ]
    block_hard, block_soft = _check_block_rules(block_items)
    hard_errors.extend(block_hard)
    soft_warnings.extend(block_soft)

    table_idx = 0
    for block in top_blocks:
        for table in block.iter("table"):
            table_idx += 1
            head_tr = table.find("./thead/tr")
            if head_tr is None:
                head_tr = next((tr for tr in table.findall(".//tr") if tr.find("th") is not None), None)
            header_cells = (
                ["".join(c.itertext()).strip() for c in head_tr if c.tag in ("th", "td")] if head_tr is not None else []
            )
            body_rows = []
            for tr in table.findall("./tbody/tr"):
                row = [
                    ("".join(td.itertext()).strip(), sum(1 for _ in td.iter("br")), sum(1 for _ in td.iter("a")))
                    for td in tr.findall("td")
                ]
                if row:
                    body_rows.append(row)
            row_base = old_table_baselines.get(table_idx) if isinstance(old_table_baselines, dict) else None
            tbl_hard, tbl_soft = _check_table_cells(header_cells, body_rows, table_idx, old_row_baselines=row_base)
            hard_errors.extend(tbl_hard)
            soft_warnings.extend(tbl_soft)

    blocks_for_size = top_blocks if full_blocks_after is None else [b for b in full_blocks_after if b.tag != "title"]
    logical_lines = sum(block_logical_lines(b) for b in blocks_for_size)
    bloat_hard, bloat_soft = _check_page_bloat(
        logical_lines,
        page_path,
        420,
        750,
        "文档逻辑行数",
        old_logical_lines=old_logical_lines,
    )
    hard_errors.extend(bloat_hard)
    soft_warnings.extend(bloat_soft)
    return hard_errors, soft_warnings


def lint_xml_payload(
    xml_text,
    page_path="",
    full_blocks_after=None,
    old_logical_lines=None,
    old_table_baselines=None,
):
    """Tiered pre-write gate: abort with sys.exit on L0 hard errors and return L1 soft warnings."""
    hard_errors, soft_warnings = find_xml_lint_issues(
        xml_text,
        page_path=page_path,
        full_blocks_after=full_blocks_after,
        old_logical_lines=old_logical_lines,
        old_table_baselines=old_table_baselines,
    )
    if hard_errors:
        sys.exit("DocxXML L0 安全门禁未通过，已中止写入：\n" + "\n".join(f"- {item}" for item in hard_errors))
    return soft_warnings


def lint_xml_files(xml_files, page_hint="", strict=False):
    """Lint local draft DocxXML file(s) offline and exit 1 on L0 errors (or L1 warnings with strict=True)."""
    paths = [Path(xf) for xf in xml_files]
    multi = len(paths) > 1
    all_hard = []
    all_soft = []
    bad_files = 0
    total_logical_lines = 0
    for xf in paths:
        if not xf.is_file():
            sys.exit(f"XML 文件不存在：{xf}")
        raw_xml = xf.read_text(encoding="utf-8")
        file_hard, file_soft = find_xml_lint_issues(raw_xml, page_path=page_hint)
        top_blocks = [b for b in parse_xml_blocks(raw_xml) if b.tag != "title"]
        total_logical_lines += sum(block_logical_lines(b) for b in top_blocks)
        if file_hard or file_soft:
            bad_files += 1
            prefix = f"{xf.name}: " if multi else ""
            all_hard.extend(f"{prefix}{line}" for line in file_hard)
            all_soft.extend(f"{prefix}{line}" for line in file_soft)
    for line in all_hard:
        print(f"[L0-error] {line}")
    for line in all_soft:
        print(f"[L1-warn] {line}")
    if all_hard:
        print(
            f"xml lint failed: {len(all_hard)} L0 errors, {len(all_soft)} L1 warnings"
            f" in {bad_files}/{len(paths)} files ({total_logical_lines} logical lines)"
        )
        sys.exit(1)
    if all_soft:
        if strict:
            print(
                f"xml lint failed (strict): {len(all_soft)} L1 warnings"
                f" in {bad_files}/{len(paths)} files ({total_logical_lines} logical lines)"
            )
            sys.exit(1)
        print(
            f"xml lint passed with {len(all_soft)} warnings ({len(paths)} files, {total_logical_lines} logical lines)"
        )
        return
    print(f"xml lint clean: {len(paths)} files ({total_logical_lines} logical lines)")


def _md_plain_text(raw):
    text = BR_TAG_RE.sub(" ", raw)
    text = MD_LINK_RE.sub(r"\1", text)
    text = XML_INLINE_TAG_RE.sub("", text)
    text = text.replace("**", "").replace("__", "").replace("`", "")
    return " ".join(text.split())


def _split_md_table_row(line):
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    return [cell.replace("\\|", "|").strip() for cell in re.split(r"(?<!\\)\|", s)]


def _strip_md_code(raw):
    return INLINE_CODE_RE.sub(" ", XML_SKIP_BLOCK_RE.sub(" ", raw))


def find_markdown_lint_issues(md_text, page_path=""):
    """Collect equivalent writing and scale violations for a cached Markdown file."""
    body = strip_header(md_text)
    prefix = f"{page_path}: " if page_path else ""
    lines = body.splitlines()
    prose_lines = []
    top_blocks = []
    table_hard = []
    table_soft = []
    para_buf = []
    table_idx = 0
    logical_lines = 0

    fence_char = None
    fence_len = 0
    xml_skip_tag = None
    callout_depth = 0

    def flush_para():
        if not para_buf:
            return
        raw_para = " ".join(part.strip() for part in para_buf)
        para_buf.clear()
        has_bold = bool(MD_BOLD_RE.search(_strip_md_code(raw_para)))
        plain = _md_plain_text(raw_para)
        if plain:
            top_blocks.append((False, True, plain, has_bold))

    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if stripped.startswith("<title>") and stripped.endswith("</title>"):
            i += 1
            continue

        fence_m = MD_FENCE_RE.match(line)
        if fence_char is not None:
            if stripped:
                logical_lines += 1
            if fence_m and fence_m.group(1)[0] == fence_char and len(fence_m.group(1)) >= fence_len:
                if stripped == fence_m.group(1):
                    logical_lines -= 1
                fence_char = None
                fence_len = 0
            i += 1
            continue

        if fence_m:
            flush_para()
            top_blocks.append((False, False, "", False))
            fence_char = fence_m.group(1)[0]
            fence_len = len(fence_m.group(1))
            i += 1
            continue

        if xml_skip_tag is not None:
            if stripped:
                logical_lines += 1
            if f"</{xml_skip_tag}>" in stripped.lower():
                xml_skip_tag = None
            i += 1
            continue

        skip_open = XML_SKIP_OPEN_RE.match(line)
        if skip_open:
            flush_para()
            top_blocks.append((False, False, "", False))
            if stripped:
                logical_lines += 1
            tag = skip_open.group(1).lower()
            if f"</{tag}>" not in line.lower() and not stripped.endswith("/>"):
                xml_skip_tag = tag
            i += 1
            continue

        if CALLOUT_OPEN_RE.match(line):
            flush_para()
            top_blocks.append((False, False, "", False))
            callout_depth += 1
            if stripped:
                logical_lines += 1
            i += 1
            continue

        if CALLOUT_CLOSE_RE.match(line):
            callout_depth = max(0, callout_depth - 1)
            if stripped:
                logical_lines += 1
            i += 1
            continue

        if stripped and not MD_TABLE_SEP_RE.match(stripped):
            logical_lines += 1

        prose_lines.append(_strip_md_code(line))

        if callout_depth > 0:
            i += 1
            continue

        if not stripped:
            flush_para()
            i += 1
            continue

        if (
            stripped.startswith("|")
            and stripped.endswith("|")
            and i + 1 < len(lines)
            and MD_TABLE_SEP_RE.match(lines[i + 1].strip())
        ):
            flush_para()
            top_blocks.append((False, False, "", False))
            table_idx += 1
            header_cells = [_md_plain_text(c) for c in _split_md_table_row(line)]
            i += 2
            body_rows = []
            while i < len(lines):
                row_s = lines[i].strip()
                if not (row_s.startswith("|") and row_s.endswith("|")):
                    break
                logical_lines += 1
                prose_lines.append(_strip_md_code(lines[i]))
                raw_cells = _split_md_table_row(lines[i])
                row = [
                    (
                        _md_plain_text(cell),
                        len(BR_TAG_RE.findall(cell)),
                        len(MD_LINK_RE.findall(cell)) + len(HTML_LINK_RE.findall(cell)),
                    )
                    for cell in raw_cells
                ]
                if row:
                    body_rows.append(row)
                i += 1
            tbl_hard, tbl_soft = _check_table_cells(header_cells, body_rows, table_idx, prefix=prefix)
            table_hard.extend(tbl_hard)
            table_soft.extend(tbl_soft)
            continue

        heading_m = MD_HEADING_RE.match(stripped)
        if heading_m:
            flush_para()
            top_blocks.append((True, False, _md_plain_text(heading_m.group(2)), False))
            i += 1
            continue

        if MD_NON_PARA_RE.match(line) or MD_HTML_BLOCK_RE.match(line):
            flush_para()
            top_blocks.append((False, False, "", False))
            i += 1
            continue

        para_buf.append(line)
        i += 1

    flush_para()

    hard_errors = list(table_hard)
    soft_warnings = _check_prose_rules("\n".join(prose_lines), page_path=page_path, prefix=prefix)
    soft_warnings.extend(table_soft)
    block_hard, block_soft = _check_block_rules(top_blocks, prefix=prefix)
    hard_errors.extend(block_hard)
    soft_warnings.extend(block_soft)

    bloat_hard, bloat_soft = _check_page_bloat(logical_lines, page_path, 480, 850, "文档逻辑非空行数", prefix=prefix)
    hard_errors.extend(bloat_hard)
    soft_warnings.extend(bloat_soft)
    return hard_errors, soft_warnings
