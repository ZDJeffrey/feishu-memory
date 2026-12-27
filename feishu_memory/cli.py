"""CLI parser construction and lazy-dispatched entrypoint for lark_mem.py."""

import argparse
import json
import sys
from pathlib import Path

from feishu_memory import audit, batch, contracts, documents, sessions, storage, wiki
from feishu_memory.cache import WikiCache
from feishu_memory.client import Cli, run_raw, self_update


def _add_subparser(sub, name):
    meta = contracts.COMMANDS[name]
    return sub.add_parser(
        name,
        description=meta["summary"],
        epilog=contracts.render_epilog(name),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )


def build_parser():
    """Build the Agent-First ArgumentParser from the declarative contracts registry."""
    parser = argparse.ArgumentParser(
        prog="lark_mem.py",
        description=contracts.render_root_description(),
        epilog=contracts.render_root_epilog(),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--mirror", type=Path, help="本地缓存目录（默认 ~/.cache/feishu-memory/<space_id>）。")
    sub = parser.add_subparsers(dest="command", metavar="<command>", required=True)

    sync_p = _add_subparser(sub, "sync")
    sync_p.add_argument(
        "--check-update",
        action="store_true",
        help="立即检查并提示 lark-cli 可用新版（不执行仓库 git pull；更新仓库请用 self-update）。",
    )

    _add_subparser(sub, "self-update")

    _add_subparser(sub, "status")

    res_p = _add_subparser(sub, "resolve")
    res_p.add_argument("queries", nargs="+", help="页面 token、URL、相对路径或标题。")
    res_p.add_argument("--json", action="store_true", help="输出结构化 JSON 数组。")

    schema_p = _add_subparser(sub, "schema")
    schema_p.add_argument(
        "topic", nargs="?", choices=("batch", "xml", "all"), default="all", help="契约主题（默认 all）。"
    )
    schema_p.add_argument("--json", action="store_true", help="输出结构化 JSON 契约。")

    pull_p = _add_subparser(sub, "pull")
    pull_p.add_argument("--scope", action="append", default=[], help="仅拉取匹配目录或路径前缀的页面。")
    pull_p.add_argument("--doc", action="append", default=[], help="定向强制刷新指定页面（token/URL/路径/标题）。")
    pull_p.add_argument("--diff-lines", type=int, default=40, help="每页展示的 diff 行数上限（默认 40）。")
    pull_p.add_argument("--summary", action="store_true", help="仅打印变更计数简报（不跳过定向快路径）。")

    loc_p = _add_subparser(sub, "locate")
    loc_p.add_argument("page", help="页面 token、URL、相对路径或标题。")
    loc_p.add_argument("text", help="要定位的标题文本或块内关键字。")

    ds_p = _add_subparser(sub, "dump-section")
    ds_p.add_argument("--doc", required=True, help="目标页面（token/URL/路径/标题）。")
    ds_group = ds_p.add_mutually_exclusive_group(required=True)
    ds_group.add_argument("--heading", help="导出指定标题章节。")
    ds_group.add_argument("--all", action="store_true", help="导出整篇文档。")
    ds_p.add_argument("--out", required=True, type=Path, help="输出草稿路径（如 /tmp/sec.xml）。")
    ds_p.add_argument("--keep-ids", action="store_true", help="保留 block id 与画板 token 属性。")
    ds_p.add_argument("--wire-format", action="store_true", help="保留单行 <pre><code>...<br /></code></pre>。")

    ws_p = _add_subparser(sub, "write-section")
    ws_p.add_argument("--doc", required=True, help="目标页面（token/URL/路径/标题）。")
    ws_p.add_argument("--xml-file", required=True, type=Path, help="DocxXML 草稿文件路径（建议放 /tmp）。")
    ws_group = ws_p.add_mutually_exclusive_group(required=True)
    ws_group.add_argument("--heading", help="替换指定标题章节。")
    ws_group.add_argument("--all", action="store_true", help="替换整篇文档（须以 <title> 开头）。")
    ws_p.add_argument("--allow-resource-drop", action="store_true", help="显式放行含受保护资源的替换。")
    ws_p.add_argument("--dry-run", action="store_true", help="仅校验范围、资源与门禁，不写入远端。")

    ut_p = _add_subparser(sub, "upsert-table-row")
    ut_p.add_argument("--doc", required=True, help="目标页面（token/URL/路径/标题）。")
    ut_p.add_argument("--heading", help="可选：限定目标表格所在章节标题。")
    ut_p.add_argument("--table-index", type=int, default=0, help="目标范围内 0-based 表格序号（默认 0）。")
    ut_p.add_argument("--key", required=True, help="首列纯文本匹配键。")
    ut_p.add_argument("--cells-json", required=True, help="非空 JSON 字符串数组（支持行内 DocxXML）。")
    ut_p.add_argument("--dry-run", action="store_true", help="仅校验表格变换与门禁，不写入远端。")

    for cmd_p in (ws_p, ut_p):
        cmd_p.add_argument("--revision-id", type=int, default=None, help="显式指定远端预期基准 revision_id。")
        cmd_p.add_argument("--force-latest", action="store_true", help="跳过本地缓存基准校验。")

    batch_p = _add_subparser(sub, "batch")
    batch_p.add_argument("--spec-file", required=True, type=Path, help="JSON 批处理契约文件路径。")
    batch_p.add_argument("--dry-run", action="store_true", help="静态与远端预检，零远端写且零写盘副作用。")

    raw_p = _add_subparser(sub, "raw")
    raw_p.add_argument("--out", type=Path, help="原子落盘完整响应，stdout 仅输出单行摘要。")
    raw_p.add_argument("--cwd", type=Path, help="执行 lark-cli 时的工作目录。")
    raw_p.add_argument("--no-user", action="store_true", help="禁止自动追加 --as user。")
    raw_p.add_argument("raw_args", nargs=argparse.REMAINDER, help="透传给公开 lark-cli 的参数列表。")

    lint_p = _add_subparser(sub, "lint")
    lint_scope = lint_p.add_mutually_exclusive_group()
    lint_scope.add_argument(
        "--doc", action="append", default=[], help="检查指定页面（或为 --xml-file 提供路径上下文）。"
    )
    lint_scope.add_argument("--scope", action="append", default=[], help="检查匹配目录或前缀的已缓存页面。")
    lint_scope.add_argument("--all", action="store_true", help="检查全部已缓存非归档 docx 页面（默认）。")
    lint_p.add_argument("--xml-file", action="append", default=[], type=Path, help="离线检查本地 DocxXML 草稿文件。")
    lint_p.add_argument("--include-archive", action="store_true", help="纳入历史归档目录。")
    lint_p.add_argument("--strict", action="store_true", help="将 L1 软告警一并视为失败（退出码 1）。")

    arch_p = _add_subparser(sub, "archive-session")
    arch_p.add_argument("--transcript", type=Path, help="显式指定会话 .jsonl 文件路径。")
    arch_p.add_argument("--session-id", help="按 session_id 在本机三平台日志目录查找。")
    arch_p.add_argument(
        "--platform",
        choices=("auto", "antigravity", "codex", "claude"),
        default="auto",
        help="会话日志平台（默认 auto）。",
    )
    arch_p.add_argument("--project", help="覆盖 frontmatter 中的项目名。")
    arch_p.add_argument("--dry-run", action="store_true", help="完全离线渲染，不调用 lark-cli。")
    arch_p.add_argument("--output", type=Path, help="将脱敏后的 Markdown 写入指定本地路径。")

    ls_p = _add_subparser(sub, "list-sessions")
    ls_p.add_argument("--since", help="起始日期 YYYY-MM-DD（含）。")
    ls_p.add_argument("--until", help="截止日期 YYYY-MM-DD（含）。")
    ls_p.add_argument("--json", action="store_true", help="输出 JSON 数组。")

    return parser


def main(argv=None):
    """Parse CLI arguments and dispatch lazily to feishu_memory modules."""
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    args = parser.parse_args(raw_argv)

    # Zero-config, offline fast paths.
    if args.command == "schema":
        print(contracts.render_schema(args.topic, as_json=args.json))
        return 0
    if args.command == "self-update":
        if not raw_argv or raw_argv[0] != "self-update":
            parser.error("self-update 禁止前置全局参数，请直接运行：python3 scripts/lark_mem.py self-update")
        self_update()
        return 0
    if args.command == "archive-session" and args.dry_run:
        _, _, meta = sessions.render_session_local(
            transcript=args.transcript,
            session_id=args.session_id,
            platform=args.platform,
            project=args.project,
            output=args.output,
        )
        sessions.print_archive_dry_run(meta)
        return 0
    if args.command == "lint" and args.xml_file:
        audit.lint_xml_files(
            args.xml_file,
            page_hint=args.doc[0] if args.doc else "",
            strict=args.strict,
        )
        return 0
    if args.command == "batch":
        # Validate batch JSON statically before even reading Feishu config.
        batch.load_and_validate_spec(args.spec_file)

    config_path = storage.get_config_path()
    config = storage.load_config(config_path)

    # Lightweight Cli-only commands (never construct WikiCache).
    if args.command == "archive-session":
        cli = Cli(config["profile"])
        sessions.archive_session(
            cli,
            config,
            config_path=config_path,
            transcript=args.transcript,
            session_id=args.session_id,
            platform=args.platform,
            project=args.project,
            dry_run=args.dry_run,
            output=args.output,
        )
        return 0
    if args.command == "list-sessions":
        cli = Cli(config["profile"])
        sessions.list_sessions(
            cli,
            config,
            config_path=config_path,
            since=args.since,
            until=args.until,
            as_json=args.json,
        )
        return 0
    if args.command == "raw":
        cli = Cli(config["profile"])
        run_raw(cli, args.raw_args, out_path=args.out, cwd=args.cwd, no_user=args.no_user)
        return 0

    cli = Cli(config["profile"])
    cache = WikiCache(config, cli=cli, root=args.mirror)

    if args.command == "sync":
        cache.sync(check_update=args.check_update)
    elif args.command == "status":
        cache.status()
    elif args.command == "resolve":
        cache.resolve(args.queries, as_json=args.json)
    elif args.command == "pull":
        cache.pull([wiki.doc_query(d) for d in args.doc], args.scope, args.diff_lines, args.summary)
    elif args.command == "locate":
        token, entry = cache.resolve_single_page(args.page)
        documents.locate(cli, token, entry, args.text, cached_rev=cache.cached_revision(token, entry))
    elif args.command == "dump-section":
        _, entry = cache.resolve_single_page(args.doc)
        documents.dump_section(
            cli,
            entry,
            args.out,
            heading=args.heading,
            dump_all=args.all,
            keep_ids=args.keep_ids,
            wire_format=args.wire_format,
        )
    elif args.command == "write-section":
        token, entry = cache.resolve_single_page(args.doc)
        documents.write_section(
            cli,
            token,
            entry,
            args.xml_file,
            heading=args.heading,
            replace_all=args.all,
            allow_resource_drop=args.allow_resource_drop,
            expected_rev=args.revision_id,
            cached_rev=cache.cached_revision(token, entry),
            force_latest=args.force_latest,
            dry_run=args.dry_run,
        )
        if not args.dry_run:
            cache.refresh_tokens([token])
    elif args.command == "upsert-table-row":
        try:
            cells = json.loads(args.cells_json)
        except json.JSONDecodeError as exc:
            parser.error(f"--cells-json JSON 解析失败：{exc}")
        if not isinstance(cells, list) or not cells or not all(isinstance(c, str) for c in cells):
            parser.error("--cells-json 必须是非空 JSON 字符串数组。")
        token, entry = cache.resolve_single_page(args.doc)
        documents.upsert_table_rows(
            cli,
            token,
            entry,
            [(args.key, cells)],
            heading=args.heading,
            table_index=args.table_index,
            expected_rev=args.revision_id,
            cached_rev=cache.cached_revision(token, entry),
            force_latest=args.force_latest,
            dry_run=args.dry_run,
        )
        if not args.dry_run:
            cache.refresh_tokens([token])
    elif args.command == "lint":
        cache.lint(
            only=[wiki.doc_query(d) for d in args.doc],
            scopes=args.scope,
            include_archive=args.include_archive,
            strict=args.strict,
        )
    elif args.command == "batch":
        batch.execute_batch(cache, cli, args.spec_file, dry_run=args.dry_run)
    return 0
