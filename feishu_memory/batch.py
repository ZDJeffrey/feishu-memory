"""Batch execution engine: pre-execution static validation, table coalescing, revision chaining, and dirty flush."""

import json
import sys
from pathlib import Path

from feishu_memory import audit, documents, wiki
from feishu_memory.client import check_raw_command, run_raw
from feishu_memory.contracts import ContractError, validate_batch_spec


def load_and_validate_spec(spec_file):
    """Read a JSON batch spec file and validate all ops before any execution begins."""
    path = Path(spec_file)
    if not path.is_file():
        print(f"error: batch spec 文件不存在：{path}", file=sys.stderr)
        raise SystemExit(2)
    try:
        raw_spec = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"error: batch spec JSON 解析失败 ({path})：{exc}", file=sys.stderr)
        raise SystemExit(2) from None
    try:
        return validate_batch_spec(raw_spec)
    except ContractError as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(2) from None


def execute_batch(cache, cli, spec_file, dry_run=False):
    """Execute validated batch ops with revision chaining, same-table coalescing, and zero-write dry-run."""
    ops = load_and_validate_spec(spec_file)
    dirty_tokens = []
    known_revs = {}
    dry_run_dump_outputs = set()
    statuses = ["skipped"] * len(ops)
    step_labels = [f"{item['op']} {item.get('doc', '')}".strip() for item in ops]

    def flush_dirty():
        if dirty_tokens and not dry_run:
            ok = cache.refresh_tokens(list(dirty_tokens))
            if ok:
                dirty_tokens.clear()
            return ok
        return True

    def resolve_write_target(item):
        token, entry = cache.resolve_single_page(item["doc"])
        expected_rev = item.get("revision_id")
        force_latest = item.get("force_latest", False)
        if expected_rev is None and not force_latest and token in known_revs:
            expected_rev = known_revs[token]
        return token, entry, expected_rev, force_latest

    def record_write_result(token, entry, new_rev, next_idx):
        if token not in dirty_tokens:
            dirty_tokens.append(token)
        if isinstance(new_rev, int):
            known_revs[token] = new_rev
        elif not dry_run:
            has_later = any(
                later["op"] in ("write-section", "upsert-table-row") and later.get("doc") for later in ops[next_idx:]
            )
            if has_later:
                confirmed = documents.confirm_remote_revision(cli, entry)
                if isinstance(confirmed, int):
                    known_revs[token] = confirmed

    idx = 0
    active_span = (0, 1)
    try:
        while idx < len(ops):
            active_span = (idx, idx + 1)
            item = ops[idx]
            op = item["op"]

            if op == "write-section":
                token, entry, expected_rev, force_latest = resolve_write_target(item)
                xml_path = Path(item["xml_file"])
                if dry_run and xml_path.resolve() in dry_run_dump_outputs and not xml_path.exists():
                    print(f"[planned: depends on dry-run dump output] write-section {entry['path']} <- {xml_path}")
                    statuses[idx] = "planned"
                else:
                    receipt = documents.write_section(
                        cli,
                        token,
                        entry,
                        xml_path,
                        heading=item.get("heading"),
                        replace_all=item.get("all", False),
                        allow_resource_drop=item.get("allow_resource_drop", False),
                        expected_rev=expected_rev,
                        cached_rev=cache.cached_revision(token, entry),
                        force_latest=force_latest,
                        dry_run=dry_run,
                    )
                    statuses[idx] = "validated" if dry_run else "committed"
                    if not dry_run:
                        record_write_result(token, entry, receipt["revision_id"], idx + 1)
                idx += 1

            elif op == "dump-section":
                _, entry = cache.resolve_single_page(item["doc"])
                documents.dump_section(
                    cli,
                    entry,
                    item["out"],
                    heading=item.get("heading"),
                    dump_all=item.get("all", False),
                    keep_ids=item.get("keep_ids", False),
                    wire_format=item.get("wire_format", False),
                    dry_run=dry_run,
                )
                if dry_run:
                    dry_run_dump_outputs.add(Path(item["out"]).resolve())
                    statuses[idx] = "validated"
                else:
                    statuses[idx] = "committed"
                idx += 1

            elif op == "upsert-table-row":
                token, entry, expected_rev, force_latest = resolve_write_target(item)
                heading = item.get("heading")
                table_index = item.get("table_index", 0)
                row_specs = [(item["key"], item["cells"])]
                end_idx = idx + 1

                # Coalesce consecutive upsert-table-row ops targeting the exact same (token, heading, table_index)
                # in both live and --dry-run modes.
                while end_idx < len(ops):
                    nxt = ops[end_idx]
                    if nxt["op"] != "upsert-table-row" or nxt.get("revision_id") is not None:
                        break
                    if bool(nxt.get("force_latest", False)) != bool(force_latest):
                        break
                    nxt_matches = wiki.find(cache.manifest["nodes"], wiki.doc_query(nxt["doc"]))
                    if len(nxt_matches) != 1 or nxt_matches[0][0] != token:
                        break
                    if (nxt.get("heading") or "") != (heading or "") or nxt.get("table_index", 0) != table_index:
                        break
                    row_specs.append((nxt["key"], nxt["cells"]))
                    end_idx += 1

                active_span = (idx, end_idx)
                receipt = documents.upsert_table_rows(
                    cli,
                    token,
                    entry,
                    row_specs,
                    heading=heading,
                    table_index=table_index,
                    expected_rev=expected_rev,
                    cached_rev=cache.cached_revision(token, entry),
                    force_latest=force_latest,
                    dry_run=dry_run,
                )
                step_status = "validated" if dry_run else "committed"
                for k in range(idx, end_idx):
                    statuses[k] = step_status
                if not dry_run:
                    record_write_result(token, entry, receipt["revision_id"], end_idx)
                idx = end_idx

            elif op == "pull":
                if dry_run:
                    print(f"[planned] pull docs={item.get('docs') or []} scopes={item.get('scopes') or []}")
                    statuses[idx] = "planned"
                else:
                    only = [wiki.doc_query(d) for d in (item.get("docs") or ())]
                    scopes = item.get("scopes") or ()
                    ok = cache.pull(
                        only=only,
                        scopes=scopes,
                        diff_lines=item.get("diff_lines", 40),
                        summary=item.get("summary", True),
                    )
                    if not ok:
                        sys.exit("中止：pull 刷新本地缓存失败（未取得缓存锁）。")
                    if not only and not scopes:
                        dirty_tokens.clear()
                    statuses[idx] = "committed"
                idx += 1

            elif op == "raw":
                raw_args = item["args"]
                check_raw_command(raw_args)
                if dry_run:
                    out_suffix = f" -> {item['out']} (not written in dry-run)" if item.get("out") else ""
                    print(f"[planned] raw {' '.join(raw_args)}{out_suffix}")
                    statuses[idx] = "planned"
                else:
                    run_raw(
                        cli,
                        raw_args,
                        out_path=item.get("out"),
                        cwd=item.get("cwd"),
                        no_user=item.get("no_user", False),
                    )
                    statuses[idx] = "committed"
                idx += 1

            elif op == "lint":
                if "xml_files" in item:
                    xml_files = item["xml_files"]
                    doc_hint = item.get("doc") or ""
                    if doc_hint:
                        matches = wiki.find(cache.manifest["nodes"], wiki.doc_query(doc_hint))
                        if len(matches) == 1:
                            doc_hint = matches[0][1]["path"]
                    if dry_run:
                        pending = [
                            xf
                            for xf in xml_files
                            if Path(xf).resolve() in dry_run_dump_outputs and not Path(xf).exists()
                        ]
                        existing = [xf for xf in xml_files if xf not in pending]
                        if existing:
                            audit.lint_xml_files(existing, page_hint=doc_hint, strict=item.get("strict", False))
                        if pending:
                            print(f"[planned: depends on dry-run dump output] lint {', '.join(pending)}")
                        statuses[idx] = "planned" if pending else "validated"
                    else:
                        audit.lint_xml_files(xml_files, page_hint=doc_hint, strict=item.get("strict", False))
                        statuses[idx] = "committed"
                else:
                    if not dry_run and not flush_dirty():
                        sys.exit("中止：lint 前刷新脏页缓存失败（未取得缓存锁），拒绝基于陈旧缓存执行 lint。")
                    cache.lint(
                        only=[wiki.doc_query(d) for d in (item.get("docs") or ())],
                        scopes=item.get("scopes") or (),
                        include_archive=item.get("include_archive", False),
                        strict=item.get("strict", False),
                    )
                    statuses[idx] = "validated" if dry_run else "committed"
                idx += 1
    except (SystemExit, Exception) as exc:
        for k in range(active_span[0], active_span[1]):
            if k < len(statuses) and statuses[k] not in ("committed", "validated", "planned"):
                statuses[k] = "failed"
        flush_note = ""
        if dirty_tokens and not dry_run:
            pending = list(dirty_tokens)
            try:
                if flush_dirty():
                    flush_note = f"\n已刷新已提交脏页缓存：{', '.join(pending)}"
                else:
                    flush_note = f"\n警告：未取得缓存锁，已提交脏页缓存未刷新：{', '.join(pending)}"
            except (SystemExit, Exception) as flush_exc:
                flush_note = f"\n警告：脏页刷新失败（{flush_exc}）"
        report_lines = [f"  step {i + 1} [{statuses[i]}] {step_labels[i]}" for i in range(len(ops))]
        summary = f"batch 中止（第 {active_span[0] + 1} 步失败）：{exc}{flush_note}\n" + "\n".join(report_lines)
        sys.exit(summary)

    flushed_ok = flush_dirty()
    if not flushed_ok:
        pending_str = " --doc ".join(dirty_tokens)
        print(
            f"警告：本地缓存未刷新（未取得缓存锁），请手动运行 python3 scripts/lark_mem.py pull --doc {pending_str}",
            file=sys.stderr,
        )
    print(f"batch {'dry-run ' if dry_run else ''}complete: {len(ops)} ops")
