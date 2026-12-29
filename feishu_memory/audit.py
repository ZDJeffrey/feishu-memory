"""L0/L1 quality diagnostics for DocxXML drafts and cached Markdown pages."""

import re
import sys
from pathlib import Path

from feishu_memory.docx_tx import parse_xml_blocks, text_with_br

SKIP_PROSE_TAGS = frozenset({"pre", "code", "whiteboard", "latex"})
BLOCK_BREAK_TAGS = frozenset({"p", "li", "td", "th", "blockquote", "callout", *(f"h{i}" for i in range(1, 10))})
ARCHIVE_DIR_MARKERS = ("历史归档/", "论文/每日导读/2026-11/")
MD_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
XML_INLINE_TAG_RE = re.compile(r"<[^>]+>")
XML_SKIP_OPEN_RE = re.compile(r"^\s*<(pre|whiteboard|latex)\b", re.IGNORECASE)
INLINE_CODE_RE = re.compile(r"(`+)([^`]|[^`].*?[^`])\1")
XML_SKIP_BLOCK_RE = re.compile(r"<(pre|whiteboard|latex|code)\b[^>]*>[\s\S]*?</\1>", re.IGNORECASE)
RAW_DOLLAR_MATH_RE = re.compile(
    r"\$\$(?=\S)([^$\n]{1,200}?)(?<=\S)\$\$"
    r"|(?<!\\)\$(?!\$)(?=\S)([^$\n]{1,160}?)(?<=\S)\$(?!\$)"
)
ESCAPED_MD_MATH_RE = re.compile(r"\\\$(?=\S)([^$\n]{1,160}?)(?<=\S)\\\$")
BARE_LATEX_CMD_RE = re.compile(
    r"\\\([\s\S]{1,160}?\\\)|\\\[[\s\S]{1,200}?\\\]"
    r"|\\(?:frac|sum|prod|lfloor|rfloor|lceil|rceil|operatorname|mathrm|mathcal|mathbf"
    r"|approx|leq|geq|times|cdot|infty|alpha|beta|gamma|delta|lambda|pi|sigma|mu|nu|ell"
    r"|tau|omega|widehat|tilde|bmod|pmod)\b"
)
LATEX_NON_ASCII_PUNCT_RE = re.compile(r"[\u2013\u2014\u2212\uff01-\uff5e\u3000-\u303f]")
CJK_RE = re.compile(r"[\u4e00-\u9fff]")
INLINE_CODE_EXEMPT_SUFFIXES = ("写作规范.md", "写作总则.md")
_UNIT_PAT = (
    r"(?:%|×|x|pp|B|KB|KiB|MB|MiB|GB|GiB|TB|TiB|K|M|G|ms|s|us|μs|ns|min|h"
    r"|Hz|MHz|GHz|RPM|RPS|QPS|FPS|dB|tok/s|tokens?|字节|帧|层|卡|步)"
    r"(?:/(?:s|tok|token|卡|块|层|步|peer|rank))?"
)
INLINE_CODE_NUM_UNIT_RE = re.compile(
    rf"^[+\-−]?\d+(?:[.,]\d+)?(?:\s*{_UNIT_PAT})?"
    rf"(?:\s*(?:[~～\-–—]|->|→|/)\s*[+\-−]?\d+(?:[.,]\d+)?(?:\s*{_UNIT_PAT})?)*$"
)
INLINE_CODE_SPEC_VER_RE = re.compile(
    r"^(?:\d+(?:\.\d+)?MP|\d+p(?:\d+f)?|\d+\s*[×x]\s*\d+(?:\s*[×x]\s*\d+)?"
    r"|\d+p[、,\s]+\d+\s*帧|v\d+(?:\.\d+){1,3}"
    r"|(?:SP|TP|PP|DP|EP|CP|FSDP|HSDP)\d*"
    r"|[TBE]\d+(?:[–\-~][TBE]?\d+)?|LB\d+[a-z]?"
    r"|[KDNP]\s*=\s*\d+(?:[–\-~]\d+)?)$"
)
INLINE_CODE_PROSE_TERM_RE = re.compile(
    r"^(?:A100|H20|H100|H800|B200|L20|L4|L40S?|V100|(?:RTX\s*)?(?:5090|4090|3090|PRO\s*5000)"
    r"|NVLink|NVSwitch|PCIe|RDMA|RoCE|InfiniBand|SHM|NV12|NV18"
    r"|FP8|FP16|BF16|FP32|TF32|INT8|INT4|int4|int8|fp8|fp16|bf16"
    r"|cubin|PTX|SASS|ELF"
    r"|AllGather|AllToAll|All-to-All|ReduceScatter|AllReduce|Broadcast|allgather|H2D|D2H|D2D|P2P|VMM|NUMA|DMA|OOM"
    r"|CUDA\s+Graph|Eager|Wan|H3|MiniMax-H3|Wan2\.2(?:-I2V|\s+I2V)?|MiniMax[\s-]H3[\s-]Image|ElasticFusers|ElaSim|TridentServe|SageAttention"
    r"|PAA|DLO|TMS|SAR|MSAR|FSAR|RPM|SLO|PSNR|IQR|pp|Encoder|Decoder|DiT|encoder|decoder|dit|dit_high|dit_low|DiT_high|DiT_low|all_stages|All\s+Stages|On-Demand|rank-local"
    r"|Mono\.?|Elastic\.?|Disagg\.?|Disagg(?:regated)?|Monolithic"
    r"|(?:Mono|Disagg|Elastic|Fixed)\.?(?:\s*\([^)]+\)|@[A-Za-z0-9_]+|_[A-Za-z0-9_]+|\s+K=\d+)"
    r"|EF_[A-Za-z0-9_+\s]+|(?:M0|LB\d+[a-z]?)_[A-Za-z0-9_]+"
    r"|(?:h3|wan)_0\d(?:\s+[A-Za-z0-9_@]+)?|(?:disagg|mono)_p\d+|static_mono_[A-Za-z0-9_@]+|four_tier_\w+|three_tier_\w+"
    r"|pooled_(?:fluid_dual_v\d+|edf|fcfs|mono)|profiles_\w+|Single_\w+|Multi_\w+|H3_(?:4MP|16MP|Mix)"
    r"|niah_[A-Za-z0-9_]+)$"
)
INLINE_CODE_MATH_OP_RE = re.compile(r"[≥≤≠≈±×÷Δ∑∏∞−]|\\\|Δ")
MD_BOLD_CODE_RE = re.compile(
    r"\*\*`[^`\n]+`\*\*|<b\b[^>]*>\s*<code>[\s\S]*?</code>\s*</b>|<code>\s*<b\b[^>]*>[\s\S]*?</b>\s*</code>",
    re.IGNORECASE,
)
MD_LINK_CODE_RE = re.compile(
    r"\[`([^`\n]+)`\]\([^)\n]+\)|<a\b[^>]*>\s*<code>([\s\S]*?)</code>\s*</a>",
    re.IGNORECASE,
)
COMMIT_HASH_RE = re.compile(r"^[0-9a-f]{7,40}$")


def _is_math_dollar_inner(inner):
    s = inner.strip()
    if not s or re.match(r"^\d+(?:[.,]\d+)?\s*[-~～]\s*$", s):
        return False
    if "\\" in s:
        return True
    if CJK_RE.search(s):
        return False
    return bool(re.search(r"[A-Za-z^_{}=<>]", s))


def _check_unrendered_latex_prose(prose_text, prefix=""):
    errors = []
    for m in RAW_DOLLAR_MATH_RE.finditer(prose_text):
        inner = m.group(1) if m.group(1) is not None else m.group(2)
        if _is_math_dollar_inner(inner):
            errors.append(
                f"{prefix}[unrendered_latex] 正文出现未渲染的裸美元公式「{m.group(0)[:60]}」"
                " — 飞书 DocxXML 须改用 <latex>…</latex>，简单单参数或数值直接写纯文本"
            )
    scrubbed = RAW_DOLLAR_MATH_RE.sub(" ", prose_text)
    for m in BARE_LATEX_CMD_RE.finditer(scrubbed):
        errors.append(
            f"{prefix}[unrendered_latex] 正文出现裸露 LaTeX 命令「{m.group(0)[:60]}」"
            " — 请包裹在 <latex>…</latex> 内或改用纯文本 Unicode 符号"
        )
    return errors


def _check_collapsed_code_block(code_text, lang="", prefix=""):
    non_empty = [ln.strip() for ln in code_text.splitlines() if ln.strip()]
    if len(non_empty) != 1:
        return []
    line = non_empty[0]
    lang_low = (lang or "").strip().lower()
    is_collapsed = (
        bool(re.search(r"\\\s+(?:--?[A-Za-z]|[A-Za-z_][A-Za-z0-9_]*=)", line))
        or (lang_low in ("yaml", "yml") and len(re.findall(r"(?:^|\s)[A-Za-z0-9_.-]+\s*:", line)) >= 3)
        or (
            lang_low in ("python", "py")
            and bool(re.search(r":\s{2,}\S|\b(?:import|from)\s+\S+\s+(?:import|from|def|class)\b", line))
        )
        or (
            lang_low in ("bash", "sh", "zsh", "shell")
            and len(re.findall(r"(?:^|\s{2,})(?:export|source|cd|mkdir|python3?|pytest|git|curl|docker)\b", line)) >= 3
        )
    )
    if not is_collapsed:
        return []
    return [
        f"{prefix}[collapsed_code_block] 代码块疑似丢失换行被压成单行（{len(line)} 字：{line[:55]}…）"
        " — 经 write-section 提交可自动转为 <br />，直接调 docs +update 须显式保留 <br />"
    ]


def _classify_inline_code_abuse(token):
    s = " ".join(token.split())
    if not s:
        return None
    if INLINE_CODE_NUM_UNIT_RE.match(s):
        return "数值/百分比/带单位物理量应直接写纯文本"
    if INLINE_CODE_SPEC_VER_RE.match(s):
        return "分辨率规格/并行简称/版本号/实验批次应直接写纯文本"
    if INLINE_CODE_PROSE_TERM_RE.match(s):
        return "硬件/精度/通用格式/机制名/对比方案与场景代号应直接写纯文本"
    if INLINE_CODE_MATH_OP_RE.search(s):
        return "算式/不等式/指标差值应写纯文本 Unicode 或 <latex>，禁塞入 <code>"
    if " / " in s and "--" not in s and "=" not in s:
        return "含空格斜杠的并列概念不是合法代码标识符，应改为纯文本"
    return None


def _format_inline_code_warnings(bad_pairs, stacked_tokens, prefix=""):
    warnings = []
    if stacked_tokens:
        samples = "、".join(f"「{t[:32]}」" for t in dict.fromkeys(stacked_tokens))
        warnings.append(
            f"{prefix}[inline_code_abuse] 链接或粗体与行内代码叠加（{samples}）"
            " — 提交哈希直接写纯文本超链接，重点结论仅保留单一粗体样式"
        )
    if bad_pairs:
        seen = {}
        for tok, reason in bad_pairs:
            seen.setdefault(tok, reason)
        sample_items = list(seen.items())[:8]
        detail = "；".join(f"「{tok[:36]}」（{reason}）" for tok, reason in sample_items)
        more = (
            f" 等共 {len(bad_pairs)} 处（{len(seen)} 类词条）"
            if len(seen) > 8 or len(bad_pairs) > len(sample_items)
            else ""
        )
        warnings.append(f"{prefix}[inline_code_abuse] 非代码字面量误用行内代码：{detail}{more}")
    return warnings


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


def find_xml_lint_issues(xml_text, page_path=""):
    """Collect deterministic (hard_errors, soft_warnings) for a DocxXML payload."""
    parsed = parse_xml_blocks(xml_text)
    top_blocks = [b for b in parsed if b.tag != "title"]
    prose = "\n".join(_extract_xml_prose(b) for b in top_blocks)
    hard_errors = _check_unrendered_latex_prose(prose)
    soft_warnings = []

    for block in top_blocks:
        if block.tag == "pre":
            lang = block.attrib.get("lang") or block.attrib.get("language") or ""
            soft_warnings.extend(_check_collapsed_code_block(text_with_br(block), lang=lang))
        for lt in block.iter("latex"):
            lt_text = "".join(lt.itertext()).strip()
            if len(lt_text) >= 2 and lt_text.startswith("$") and lt_text.endswith("$"):
                hard_errors.append(
                    f"[unrendered_latex] <latex> 内部多套了美元符「{lt_text[:50]}」— 请直接写纯 LaTeX 源码"
                )
            elif LATEX_NON_ASCII_PUNCT_RE.search(lt_text):
                hard_errors.append(
                    f"[unrendered_latex] <latex> 内含非 ASCII 标点「{lt_text[:50]}」— 请改用纯 ASCII 符号或移出 <latex>"
                )

    if not any(m in page_path for m in ARCHIVE_DIR_MARKERS) and not page_path.endswith(INLINE_CODE_EXEMPT_SUFFIXES):
        bad_codes = []
        stacked_codes = []
        for block in top_blocks:
            parent_map = {child: parent for parent in block.iter() for child in parent}
            for el in block.iter():
                if el.tag == "b":
                    for sub in el.findall(".//code"):
                        txt = "".join(sub.itertext()).strip()
                        if txt:
                            stacked_codes.append(f"<b><code>{txt}</code></b>")
                elif el.tag == "a":
                    for sub in el.findall(".//code"):
                        txt = "".join(sub.itertext()).strip()
                        if txt and (COMMIT_HASH_RE.match(txt) or _classify_inline_code_abuse(txt)):
                            stacked_codes.append(f"<a><code>{txt}</code></a>")
                elif el.tag == "code":
                    if parent_map.get(el) is not None and parent_map[el].tag == "pre":
                        continue
                    for sub in el:
                        if sub.tag == "b":
                            txt = "".join(el.itertext()).strip()
                            if txt:
                                stacked_codes.append(f"<code><b>{txt}</b></code>")
                        elif sub.tag == "a":
                            txt = "".join(el.itertext()).strip()
                            if txt and (COMMIT_HASH_RE.match(txt) or _classify_inline_code_abuse(txt)):
                                stacked_codes.append(f"<code><a>{txt}</a></code>")
                    code_txt = "".join(el.itertext()).strip()
                    reason = _classify_inline_code_abuse(code_txt)
                    if reason:
                        bad_codes.append((code_txt, reason))
        soft_warnings.extend(_format_inline_code_warnings(bad_codes, stacked_codes))

    return hard_errors, soft_warnings


def lint_xml_payload(xml_text, page_path=""):
    """Tiered pre-write gate: abort with sys.exit on L0 hard errors and return L1 soft warnings."""
    hard_errors, soft_warnings = find_xml_lint_issues(xml_text, page_path=page_path)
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


def _strip_md_code(raw):
    return INLINE_CODE_RE.sub(" ", XML_SKIP_BLOCK_RE.sub(" ", raw))


def find_markdown_lint_issues(md_text, page_path=""):
    """Collect deterministic syntax and literal markup diagnostics for a cached Markdown file."""
    body = strip_header(md_text)
    prefix = f"{page_path}: " if page_path else ""
    lines = body.splitlines()
    prose_lines = []

    fence_char = None
    fence_len = 0
    fence_lang = ""
    fence_lines = []
    fence_warnings = []
    xml_skip_tag = None

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("<title>") and stripped.endswith("</title>"):
            continue

        fence_m = MD_FENCE_RE.match(line)
        if fence_char is not None:
            if fence_m and fence_m.group(1)[0] == fence_char and len(fence_m.group(1)) >= fence_len:
                if fence_lang != "mermaid" and not any(m in page_path for m in ARCHIVE_DIR_MARKERS):
                    fence_warnings.extend(
                        _check_collapsed_code_block("\n".join(fence_lines), lang=fence_lang, prefix=prefix)
                    )
                fence_char = None
                fence_len = 0
                fence_lang = ""
                fence_lines.clear()
            else:
                fence_lines.append(line)
            continue

        if fence_m:
            fence_char = fence_m.group(1)[0]
            fence_len = len(fence_m.group(1))
            fence_lang = stripped[fence_len:].strip().lower()
            fence_lines.clear()
            continue

        if xml_skip_tag is not None:
            if f"</{xml_skip_tag}>" in stripped.lower():
                xml_skip_tag = None
            continue

        skip_open = XML_SKIP_OPEN_RE.match(line)
        if skip_open:
            tag = skip_open.group(1).lower()
            if f"</{tag}>" not in line.lower() and not stripped.endswith("/>"):
                xml_skip_tag = tag
            continue

        prose_lines.append(_strip_md_code(line))

    prose_joined = "\n".join(prose_lines)
    hard_errors = []
    soft_warnings = []
    if not any(m in page_path for m in ARCHIVE_DIR_MARKERS):
        for m in ESCAPED_MD_MATH_RE.finditer(prose_joined):
            if _is_math_dollar_inner(m.group(1)):
                soft_warnings.append(
                    f"{prefix}[unrendered_latex] 检测到飞书未渲染公式转义残留「{m.group(0)[:60]}」"
                    " — 远端文本被写成了裸 $…$，请用 <latex>…</latex> 重新写回"
                )
        no_valid_math = re.sub(
            r"\$\$[\s\S]{1,800}?\$\$|(?<!\\)\$(?!\$)[^$\n]{1,600}?(?<!\\)\$(?!\$)", " ", prose_joined
        )
        no_escaped_math = ESCAPED_MD_MATH_RE.sub(" ", no_valid_math)
        for m in BARE_LATEX_CMD_RE.finditer(no_escaped_math):
            soft_warnings.append(
                f"{prefix}[unrendered_latex] 正文出现裸露 LaTeX 命令「{m.group(0)[:60]}」"
                " — 请在 DocxXML 中包裹于 <latex>…</latex>"
            )
    if not any(m in page_path for m in ARCHIVE_DIR_MARKERS) and not page_path.endswith(INLINE_CODE_EXEMPT_SUFFIXES):
        md_no_fence = re.sub(r"(?m)^\s*(`{3,}|~{3,})[\s\S]*?^\s*\1\s*$", "", body)
        md_no_pre = re.sub(r"<(pre|whiteboard)\b[^>]*>[\s\S]*?</\1>", "", md_no_fence, flags=re.IGNORECASE)
        stacked_md = [m.group(0) for m in MD_BOLD_CODE_RE.finditer(md_no_pre)]
        for lm in MD_LINK_CODE_RE.finditer(md_no_pre):
            ltxt = XML_INLINE_TAG_RE.sub("", (lm.group(1) or lm.group(2) or "")).strip()
            if ltxt and (COMMIT_HASH_RE.match(ltxt) or _classify_inline_code_abuse(ltxt)):
                stacked_md.append(lm.group(0))
        bad_md_codes = []
        for m in INLINE_CODE_RE.finditer(md_no_pre):
            code_txt = m.group(2).strip()
            reason = _classify_inline_code_abuse(code_txt)
            if reason:
                bad_md_codes.append((code_txt, reason))
        for m in re.finditer(r"<code>([\s\S]*?)</code>", md_no_pre, flags=re.IGNORECASE):
            code_txt = XML_INLINE_TAG_RE.sub("", m.group(1)).strip()
            reason = _classify_inline_code_abuse(code_txt)
            if reason:
                bad_md_codes.append((code_txt, reason))
        soft_warnings.extend(_format_inline_code_warnings(bad_md_codes, stacked_md, prefix=prefix))
    soft_warnings.extend(fence_warnings)
    return hard_errors, soft_warnings
