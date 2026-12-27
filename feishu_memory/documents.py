"""Remote Feishu Docx operations returning structured receipts without touching local Markdown cache."""

import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

from feishu_memory import audit, docx_tx
from feishu_memory.storage import atomic_write_text


def _extract_new_revision(res):
    if not isinstance(res, dict):
        return None
    if isinstance(res.get("revision_id"), int):
        return res["revision_id"]
    doc = res.get("document")
    if isinstance(doc, dict) and isinstance(doc.get("revision_id"), int):
        return doc["revision_id"]
    return None


def check_revision(token, rev, expected_rev=None, cached_rev=None, force_latest=False):
    """Verify optimistic concurrency base revision before submitting a remote Docx update."""
    if expected_rev is not None:
        if rev != expected_rev:
            sys.exit(
                f"中止：远端 revision {rev} 与预期基准 {expected_rev} 不一致，请先运行 pull --doc {token} 合并最新内容。"
            )
    elif not force_latest and isinstance(cached_rev, int) and rev != cached_rev:
        sys.exit(
            f"中止：远端 revision {rev} 已偏离本地缓存基准 {cached_rev}，"
            f"请先运行 pull --doc {token} 合并或显式传 --force-latest。"
        )


def confirm_remote_revision(cli, entry):
    """Fetch only block-ID metadata to confirm the live remote revision_id."""
    doc = cli("docs", "+fetch", "--doc", entry["obj"], "--detail", "with-ids")["document"]
    return doc.get("revision_id")


def locate(cli, token, entry, text, cached_rev=None):
    """Print block IDs for a heading section or matching block text in a remote page."""
    doc = cli("docs", "+fetch", "--doc", entry["obj"], "--detail", "with-ids")["document"]
    if doc["revision_id"] != cached_rev:
        print(f"注意：远端 revision {doc['revision_id']} 与缓存 {cached_rev} 不同，建议运行 pull --doc {token}")
    blocks = list(ET.fromstring(f"<root>{doc['content']}</root>"))[1:]
    print(f"revision {doc['revision_id']}")
    for i, block in enumerate(blocks):
        level = docx_tx.HEADING.match(block.tag)
        if level and text in "".join(block.itertext()):
            end = docx_tx.find_section_end(blocks, i, int(level[1]))
            print(f"section {block.tag} {''.join(block.itertext())[:40]}")
            docx_tx.print_segments(blocks[i:end], end == len(blocks))
            return {"revision_id": doc["revision_id"], "mode": "section", "blocks": end - i}
    hits = [
        e
        for b in blocks
        for e in b.iter()
        if e.get("id")
        and text in "".join(e.itertext())
        and not any(c.get("id") and text in "".join(c.itertext()) for c in e.iter() if c is not e)
    ]
    if not hits:
        sys.exit(f"未找到：{text}")
    for element in hits[:10]:
        print(f"block {element.get('id')} <{element.tag}> {''.join(element.itertext())[:40]}")
    return {"revision_id": doc["revision_id"], "mode": "blocks", "hits": len(hits)}


def dump_section(cli, entry, out_file, heading=None, dump_all=False, keep_ids=False, wire_format=False, dry_run=False):
    """Export draft-ready multi-line DocxXML for a section (or full doc), or validate without writing in dry_run."""
    if not dump_all and not heading:
        sys.exit("dump-section 需要 heading 或 dump_all=True。")
    doc = cli("docs", "+fetch", "--doc", entry["obj"], "--detail", "full")["document"]
    rev = doc["revision_id"]
    root_children = list(ET.fromstring(f"<root>{doc['content']}</root>"))
    blocks = root_children[1:]

    if dump_all:
        target_blocks = root_children
    else:
        idx = docx_tx.find_heading_index(blocks, heading)
        end = docx_tx.find_section_end(blocks, idx, int(docx_tx.HEADING.match(blocks[idx].tag)[1]))
        target_blocks = blocks[idx:end]

    protected = docx_tx.find_protected_resources(target_blocks)
    meta_line = docx_tx.build_draft_meta_comment(entry["obj"], rev, "all" if dump_all else "section")
    body_xml = docx_tx.format_draft_xml(target_blocks, keep_ids=keep_ids, wire_format=wire_format)
    xml_text = f"{meta_line}\n{body_xml}\n"
    line_count = xml_text.count("\n")
    prot_note = f", 受保护资源={len(protected)}" if protected else ""

    if dry_run:
        print(
            f"[validated] dump-section {entry['path']} -> {out_file} "
            f"(rev={rev}, blocks={len(target_blocks)}, lines={line_count}{prot_note}) (not written in dry-run)"
        )
    else:
        atomic_write_text(Path(out_file), xml_text)
        print(
            f"已导出：{entry['path']} -> {out_file} "
            f"(rev={rev}, blocks={len(target_blocks)}, lines={line_count}{prot_note})"
        )
    return {
        "path": entry["path"],
        "out": str(out_file),
        "revision_id": rev,
        "blocks": len(target_blocks),
        "lines": line_count,
        "protected": protected,
        "written": not dry_run,
    }


def write_section(
    cli,
    token,
    entry,
    xml_file,
    heading=None,
    replace_all=False,
    allow_resource_drop=False,
    expected_rev=None,
    cached_rev=None,
    force_latest=False,
    dry_run=False,
):
    """Atomically replace a section (or full doc) using rich DocxXML and return a structured receipt."""
    raw_input = Path(xml_file).read_text(encoding="utf-8")
    draft_meta = docx_tx.parse_draft_meta_comment(raw_input)
    if expected_rev is None and not force_latest and draft_meta and draft_meta["obj"] == entry["obj"]:
        expected_rev = draft_meta["rev"]
    # Validate original XML before stripping comments so ParseError reports exact draft line numbers.
    docx_tx.parse_xml_blocks(raw_input)
    wire_xml = docx_tx.normalize_pre_blocks(docx_tx.strip_xml_comments(raw_input))

    doc = cli("docs", "+fetch", "--doc", entry["obj"], "--detail", "full")["document"]
    rev = doc["revision_id"]
    check_revision(token, rev, expected_rev=expected_rev, cached_rev=cached_rev, force_latest=force_latest)
    root_children = list(ET.fromstring(f"<root>{doc['content']}</root>"))
    blocks = root_children[1:]

    if replace_all:
        target_blocks = root_children
    else:
        idx = docx_tx.find_heading_index(blocks, heading)
        level = int(docx_tx.HEADING.match(blocks[idx].tag)[1])
        end = docx_tx.find_section_end(blocks, idx, level)
        target_blocks = blocks[idx:end]

    payload_blocks = docx_tx.parse_xml_blocks(wire_xml)
    if not allow_resource_drop:
        docx_tx.ensure_resources_conserved(target_blocks, payload_blocks)

    if replace_all:
        range_args = ["--start-block-id", "0", "--end-block-id", "-1"]
    else:
        start_id = target_blocks[0].get("id")
        if len(target_blocks) == 1:
            range_args = ["--block-id", start_id]
        elif end == len(blocks):
            range_args = ["--start-block-id", start_id, "--end-block-id", "-1"]
        else:
            end_id = docx_tx.last_sibling_block_id(target_blocks[-1])
            if not end_id:
                docx_tx.print_segments(target_blocks, False)
                sys.exit("中止：目标章节末尾块缺少 block ID，请按上述分段 ID 调用 docs +update。")
            range_args = ["--start-block-id", start_id, "--end-block-id", end_id]

    payload_body = [b for b in payload_blocks if b.tag != "title"]
    old_logical_lines = sum(audit.block_logical_lines(b) for b in blocks)
    full_blocks_after = payload_body if replace_all else blocks[:idx] + payload_body + blocks[end:]
    new_logical_lines = sum(audit.block_logical_lines(b) for b in full_blocks_after)
    lint_warnings = audit.lint_xml_payload(
        wire_xml,
        page_path=entry["path"],
        full_blocks_after=full_blocks_after,
        old_logical_lines=old_logical_lines,
    )

    if dry_run:
        print(
            f"[dry-run] write-section {entry['path']} (base rev {rev}, range={' '.join(range_args)}, "
            f"lines {old_logical_lines} -> {new_logical_lines}) [docs/{entry['path']}]"
        )
        for item in lint_warnings:
            print(f"[lint-warn] {item}")
        return {
            "token": token,
            "path": entry["path"],
            "base_revision": rev,
            "revision_id": rev,
            "old_lines": old_logical_lines,
            "new_lines": new_logical_lines,
            "warnings": [],
            "lint_warnings": lint_warnings,
            "dry_run": True,
        }

    with tempfile.TemporaryDirectory(prefix="feishu-sec-") as td:
        prepared_xml = docx_tx.prepare_mermaid_files(wire_xml, td)
        (Path(td) / "_payload.xml").write_text(prepared_xml, encoding="utf-8")
        res = cli(
            "docs",
            "+update",
            "--doc",
            entry["obj"],
            "--command",
            "block_replace",
            *range_args,
            "--revision-id",
            str(rev),
            "--doc-format",
            "xml",
            "--content",
            "@./_payload.xml",
            cwd=td,
        )
    warnings = res.get("warnings") or []
    print(f"写入完成：{entry['path']} (base rev {rev}, warnings={warnings}) [docs/{entry['path']}]")
    for item in lint_warnings:
        print(f"[lint-warn] {item}")
    return {
        "token": token,
        "path": entry["path"],
        "base_revision": rev,
        "revision_id": _extract_new_revision(res),
        "old_lines": old_logical_lines,
        "new_lines": new_logical_lines,
        "warnings": warnings,
        "lint_warnings": lint_warnings,
        "dry_run": False,
    }


def upsert_table_rows(
    cli,
    token,
    entry,
    row_specs,
    heading=None,
    table_index=0,
    expected_rev=None,
    cached_rev=None,
    force_latest=False,
    dry_run=False,
):
    """Apply one or more (key, cells) upserts to a single table with 1 fetch and 1 block_replace."""
    doc = cli("docs", "+fetch", "--doc", entry["obj"], "--detail", "full")["document"]
    rev = doc["revision_id"]
    check_revision(token, rev, expected_rev=expected_rev, cached_rev=cached_rev, force_latest=force_latest)
    blocks = list(ET.fromstring(f"<root>{doc['content']}</root>"))[1:]

    search_slice = blocks
    if heading:
        idx = docx_tx.find_heading_index(blocks, heading)
        end = docx_tx.find_section_end(blocks, idx, int(docx_tx.HEADING.match(blocks[idx].tag)[1]))
        search_slice = blocks[idx:end]

    tables = [b for b in search_slice if b.tag == "table"]
    if table_index < 0 or table_index >= len(tables):
        if not tables:
            sys.exit("目标范围内未找到 <table>。")
        sys.exit(f"目标范围内共有 {len(tables)} 个 <table>，table_index={table_index} 越界。")
    table = tables[table_index]
    docx_tx.ensure_resources_conserved([table])
    table_id = table.get("id")
    if not table_id:
        sys.exit("目标 <table> 缺少 block ID。")

    old_rows = len(table.findall(".//tr"))
    old_baselines = {1: docx_tx.extract_table_row_baselines(table)}
    clone, actions = docx_tx.apply_table_upserts(table, row_specs)
    docx_tx.ensure_resources_conserved([table], [clone])
    new_rows = len(clone.findall(".//tr"))

    table_xml = ET.tostring(clone, encoding="unicode")
    lint_warnings = audit.lint_xml_payload(table_xml, page_path=entry["path"], old_table_baselines=old_baselines)

    if dry_run:
        summary = ", ".join(f"{act}:{k}" for k, act in actions)
        print(
            f"[dry-run] upsert-table-row {entry['path']} (base rev {rev}, table={table_id}, "
            f"ops=[{summary}], rows {old_rows} -> {new_rows}) [docs/{entry['path']}]"
        )
        for item in lint_warnings:
            print(f"[lint-warn] {item}")
        return {
            "token": token,
            "path": entry["path"],
            "base_revision": rev,
            "revision_id": rev,
            "actions": actions,
            "old_rows": old_rows,
            "new_rows": new_rows,
            "warnings": [],
            "lint_warnings": lint_warnings,
            "dry_run": True,
        }

    with tempfile.TemporaryDirectory(prefix="feishu-tbl-") as td:
        (Path(td) / "_table.xml").write_text(table_xml, encoding="utf-8")
        res = cli(
            "docs",
            "+update",
            "--doc",
            entry["obj"],
            "--command",
            "block_replace",
            "--block-id",
            table_id,
            "--revision-id",
            str(rev),
            "--doc-format",
            "xml",
            "--content",
            "@./_table.xml",
            cwd=td,
        )
    warnings = res.get("warnings") or []
    if len(actions) == 1:
        target_key, action = actions[0]
        print(
            f"表格{action}完成：{entry['path']} [{target_key}] "
            f"(base rev {rev}, warnings={warnings}) [docs/{entry['path']}]"
        )
    else:
        keys_str = ", ".join(f"{k}({act})" for k, act in actions)
        print(
            f"表格合并更新 {len(actions)} 行完成：{entry['path']} [{keys_str}] "
            f"(base rev {rev}, warnings={warnings}) [docs/{entry['path']}]"
        )
    for item in lint_warnings:
        print(f"[lint-warn] {item}")
    return {
        "token": token,
        "path": entry["path"],
        "base_revision": rev,
        "revision_id": _extract_new_revision(res),
        "actions": actions,
        "old_rows": old_rows,
        "new_rows": new_rows,
        "warnings": warnings,
        "lint_warnings": lint_warnings,
        "dry_run": False,
    }
