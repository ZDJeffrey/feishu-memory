"""Single declarative contract registry: CLI help, schema rendering, and strict batch spec validation."""

import json


class ContractError(ValueError):
    """Raised when a batch JSON spec or CLI contract input violates strict schema rules (exit code 2)."""


EXIT_CODES_LINE = "退出码：0 成功 | 1 运行/远端/门禁失败 | 2 参数或 JSON 契约错误"

BATCH_OPS = {
    "write-section": {
        "summary": "原子替换章节或整篇 DocxXML（自动剥离头部、归一化 <pre> 与 Mermaid subgraph 着色）",
        "fields": {
            "doc": {"type": "string", "required": True},
            "xml_file": {"type": "string", "required": True},
            "heading": {"type": "string", "required": False},
            "all": {"type": "boolean", "required": False, "default": False},
            "revision_id": {"type": "integer", "required": False},
            "force_latest": {"type": "boolean", "required": False, "default": False},
            "allow_resource_drop": {"type": "boolean", "required": False, "default": False},
        },
        "target_xor": ("heading", "all"),
    },
    "dump-section": {
        "summary": "导出可编辑多行 DocxXML（含 feishu-memory:v1 头、多行 <pre>、命名色逆映射）",
        "fields": {
            "doc": {"type": "string", "required": True},
            "out": {"type": "string", "required": True},
            "heading": {"type": "string", "required": False},
            "all": {"type": "boolean", "required": False, "default": False},
            "keep_ids": {"type": "boolean", "required": False, "default": False},
            "wire_format": {"type": "boolean", "required": False, "default": False},
        },
        "target_xor": ("heading", "all"),
    },
    "upsert-table-row": {
        "summary": "按首列纯文本更新或追加表格行（连续同表操作合并为 1 次拉取 + 1 次提交）",
        "fields": {
            "doc": {"type": "string", "required": True},
            "key": {"type": "string", "required": True},
            "cells": {"type": "string_list", "required": True, "non_empty": True, "non_empty_items": False},
            "heading": {"type": "string", "required": False},
            "table_index": {"type": "integer", "required": False, "default": 0, "min": 0},
            "revision_id": {"type": "integer", "required": False},
            "force_latest": {"type": "boolean", "required": False, "default": False},
        },
    },
    "pull": {
        "summary": "定向或范围刷新本地 Markdown 缓存（唯一命中的 docs 跳过全树 scan）",
        "fields": {
            "docs": {"type": "string_list", "required": False, "non_empty": False, "non_empty_items": True},
            "scopes": {"type": "string_list", "required": False, "non_empty": False, "non_empty_items": True},
            "diff_lines": {"type": "integer", "required": False, "default": 40, "min": 0},
            "summary": {"type": "boolean", "required": False, "default": True},
        },
    },
    "raw": {
        "summary": "透传公开 lark-cli 命令并可选 --out 原子落盘（替代 Shell 重定向）",
        "fields": {
            "args": {"type": "string_list", "required": True, "non_empty": True, "non_empty_items": False},
            "out": {"type": "string", "required": False},
            "cwd": {"type": "string", "required": False},
            "no_user": {"type": "boolean", "required": False, "default": False},
        },
    },
    "lint": {
        "summary": "离线校验草稿 xml_files 或检查本地缓存 Markdown 页面（L0 硬拦截 / L1 软告警）",
        "fields": {
            "xml_files": {"type": "string_list", "required": False, "non_empty": True, "non_empty_items": True},
            "docs": {"type": "string_list", "required": False, "non_empty": False, "non_empty_items": True},
            "scopes": {"type": "string_list", "required": False, "non_empty": False, "non_empty_items": True},
            "doc": {"type": "string", "required": False},
            "include_archive": {"type": "boolean", "required": False, "default": False},
            "strict": {"type": "boolean", "required": False, "default": False},
        },
    },
}

XML_CONTRACT = {
    "blocks": (
        '<title>, <h1..h6 seq="auto">, <p>, <ul|ol><li>, <callout icon="bulb" background-color="light-gray">, '
        '<blockquote>, <pre lang="python"><code>...</code></pre>, <table><colgroup><thead|tbody><tr><th|td>, '
        '<whiteboard type="mermaid">...</whiteboard>, <latex>...</latex>, <img token="..."/>, <source token="..."/>'
    ),
    "inline": '<b>, <em>, <code>, <a href="...">, <span text-color="green" background-color="light-yellow">, <br />',
    "colors": "named colors only (light-gray, light-blue, light-yellow, green, red, ...); dump-section reverse-maps Feishu rgba/rgb.",
    "auto_fix": [
        "Leading <!-- feishu-memory:v1 ... --> comments are ignored on lint and stripped before wire submission.",
        'Multi-line <pre lang="...">...</pre> is auto-wrapped in <code> with \\n converted to <br />.',
        'Inline <whiteboard type="mermaid"> is extracted to @./_mmd_N.mmd and unstyled subgraph IDs get dual-theme fills.',
    ],
    "gates": {
        "L0_hard": (
            "XML syntax error, revision mismatch, native embeds (sheet/bitable/html5-block/synced/native whiteboard), "
            "dropped <img>/<source> tokens (Counter multiset check), >750 logical lines (monotonic non-regression), "
            "bloated table cell (>380 index / >650 tech chars or >8 index links; monotonic non-regression)."
        ),
        "L1_soft": "disclaimers, text walls (4+ consecutive >110-char paragraphs without <b>), short heading fragments, >420 lines.",
    },
}

COMMAND_GROUPS = (
    (
        "读取与同步",
        (
            ("sync", "同步目录树元数据、刷新核心规范页与 TREE.md"),
            ("status", "对比远端增删改移，不拉取正文"),
            ("resolve", "零网络查询本地 manifest.json 输出缓存路径与 token"),
            ("pull", "定向拉取页面（已知 --doc 免全树扫描）或懒加载子树"),
            ("locate", "定位章节/文本对应的 block ID 与原生画板分布"),
        ),
    ),
    (
        "文档事务编辑",
        (
            ("dump-section", "导出多行 DocxXML 草稿（带版本头、多行 <pre>、命名色逆映射）"),
            ("write-section", "原子替换章节/整篇（自动归一化、资源守恒与 L0/L1 门禁）"),
            ("upsert-table-row", "按首列更新或追加表格行（保留 colgroup 与样式）"),
        ),
    ),
    (
        "批处理与诊断归档",
        (
            ("batch", "单进程顺序执行多步 JSON 契约（同表合并、revision 串联、脏页刷盘）"),
            ("raw", "透传公开 lark-cli 命令并可选 --out 原子落盘"),
            ("lint", "离线检查 DocxXML 草稿或本地缓存 Markdown（L0/L1 分级）"),
            ("schema", "离线输出 batch JSON 与 DocxXML 紧凑契约（支持 --json）"),
            ("archive-session", "跨平台提取并脱敏会话，上传至云盘 Agent Sessions"),
            ("list-sessions", "列出云盘 Agent Sessions 已归档会话"),
            ("self-update", "显式执行当前仓库 git pull --ff-only 自更新"),
        ),
    ),
)

COMMANDS = {
    "sync": {
        "summary": "同步飞书 Wiki 目录树元数据，仅更新有变化的核心规范页并重写 TREE.md。",
        "epilog": """\
行为契约：
  - 默认执行全树元数据扫描与核心页更新，输出被动 lark-cli 版本提示（不执行仓库 git pull）。
  - --check-update 立即检查并提示 lark-cli 可用新版；若需更新 feishu-memory 仓库请显式运行 self-update。
  - 若 ~/.codex/rules/feishu-memory.rules 存在但未放行 lark_mem.py，输出一行升级提示。
  - 本地缓存位置：~/.cache/feishu-memory/<space_id>/docs/（可用 --mirror 覆盖）。
输出：单行同步汇总（总页数、核心更新数、移除数、待刷新数与 TREE.md 路径）。
"""
        + EXIT_CODES_LINE
        + """
示例：
  python3 scripts/lark_mem.py sync
  python3 scripts/lark_mem.py sync --check-update""",
    },
    "self-update": {
        "summary": "显式执行当前 feishu-memory Git 仓库的 fast-forward 自更新（git pull --ff-only）。",
        "epilog": """\
行为契约：
  - 独立于 sync 的显式写仓库命令，须作为首参数直接运行（禁止前置全局参数），无需 config.json 或远端飞书认证，不被 Codex 免审规则静默放行。
  - 仅在当前目录为干净的 Git 仓库时执行 git pull --ff-only；工作区存在未提交改动时拒绝更新并报错退出。
  - 若目标目录不是 Git 仓库（例如通过 install.py --copy 独立复制安装），立即报错退出且不修改文件。
  - 更新完成后打印旧/新短提交哈希；若 SKILL.md 或 references/*.md 有变更请重新读取。
输出格式：
  - 存在新提交时输出 `[版本同步] feishu-memory 已更新 (<old> -> <new>)；若 SKILL.md 变更请重读。`
  - 无更新时输出 `feishu-memory 已是最新 (<head>)`。
"""
        + EXIT_CODES_LINE
        + """
示例：
  python3 scripts/lark_mem.py self-update""",
    },
    "status": {
        "summary": "对比远端 Wiki 变更，列出 new / changed / moved / removed 列表而不拉取正文。",
        "epilog": """\
行为契约：
  - 只读操作，扫描远端目录树与修改时间并对比本地 manifest.json，不下载正文、不改写缓存。
  - 若本地尚未初始化缓存目录，提示先运行 sync 并以状态 0 结束。
  - 发现变更后按需调用 pull --doc <页面> 或 pull --scope <目录> 刷新正文缓存。
输出格式：
  - 有变更时逐行输出 `<new|changed|moved|removed>\\t<相对路径>`。
  - 无变更时输出 `up to date (<N> pages)`。
"""
        + EXIT_CODES_LINE
        + """
示例：
  python3 scripts/lark_mem.py status
  python3 scripts/lark_mem.py --mirror /tmp/cache status""",
    },
    "resolve": {
        "summary": "零网络查询本地 manifest.json，将 token/URL/路径/标题解析为缓存路径与元数据。",
        "epilog": """\
行为契约：
  - 完全离线（不调用 lark-cli），按精确匹配优先、子串兜底查找节点。
  - 命中 0 个或多个候选时报错（退出码 1）并列出前 10 个候选 path [node_token]。
  - 默认输出制表符行；--json 输出结构化 JSON 数组（doc_path/abs_path/node_token/obj_token/revision）。
"""
        + EXIT_CODES_LINE
        + """
示例：
  python3 scripts/lark_mem.py resolve 记忆系统/项目状态.md
  python3 scripts/lark_mem.py resolve 知识与协作入口.md --json""",
    },
    "schema": {
        "summary": "离线输出 batch JSON 与 DocxXML 紧凑契约（无需 config.json 或网络）。",
        "epilog": """\
行为契约：
  - 零网络、零配置文件依赖，可在全新环境直接执行。
  - 文本模式默认 <60 行，适合快速核对 batch op 字段、布尔类型约束与 DocxXML 门禁。
  - 传 --json 输出机器可读的完整结构化 JSON 契约。
"""
        + EXIT_CODES_LINE
        + """
示例：
  python3 scripts/lark_mem.py schema
  python3 scripts/lark_mem.py schema batch --json""",
    },
    "pull": {
        "summary": "拉取远端变更页或指定页面/子树至本地 Markdown 缓存。",
        "epilog": """\
行为契约：
  - --doc 目标全部唯一命中本地 manifest.json 且未传 --scope 时，直接走免全树 scan() 定向拉取（含 --summary）。
  - 目标未命中或远端失效时自动回退全树 scan()，并清理远端已删除或移动页面的本地残留。
  - 遇到上游 html5-block reference_map 误判时自动回退 XML 拉取。
  - --summary 仅控制输出为单行统计简报，不改变定向拉取快路径。
"""
        + EXIT_CODES_LINE
        + """
示例：
  python3 scripts/lark_mem.py pull --doc 记忆系统/项目状态.md --summary
  python3 scripts/lark_mem.py pull --scope ElasticFusers --diff-lines 20""",
    },
    "locate": {
        "summary": "查看远端页面指定标题或文本块的 block ID 分段、无 ID 列表与原生画板位置。",
        "epilog": """\
行为契约：
  - 只读远端 docs +fetch --detail with-ids，不修改远端或本地缓存。
  - 若远端 revision_id 与本地缓存不一致，打印提醒建议先 pull。
  - 优先精确匹配标题章节（无精确命中再回退子串匹配）并输出分段 range/block；未命中标题时回退输出前 10 个包含文本的叶子块。
"""
        + EXIT_CODES_LINE
        + """
示例：
  python3 scripts/lark_mem.py locate 记忆系统/项目状态.md 实测结论""",
    },
    "dump-section": {
        "summary": "导出可编辑多行 DocxXML 草稿到指定文件，供 edit_file 局部修改后写回。",
        "epilog": """\
自动转换与契约：
  - --heading 与 --all 互斥且必须二选一；目标标题不存在时列出文档全部 h1..h3 标题。
  - 首行自动注入 <!-- feishu-memory:v1 obj=... rev=... scope=... --> 版本头，写回时自动绑定基准 revision。
  - 默认剥离 block id / seq-marker，将 <pre> 展开为多行并逆映射飞书 rgba/rgb 为 light-gray / light-blue。
  - --keep-ids 保留块 ID 与画板 token；--wire-format 保留单行 <pre><code>...<br /></code></pre>。
"""
        + EXIT_CODES_LINE
        + """
示例：
  python3 scripts/lark_mem.py dump-section --doc 项目/状态.md --heading 实测结论 --out /tmp/sec.xml
  python3 scripts/lark_mem.py dump-section --doc 项目/状态.md --all --out /tmp/full.xml --keep-ids""",
    },
    "write-section": {
        "summary": "原子替换章节或整篇文档的 DocxXML，内置格式归一化、媒体守恒与 L0/L1 门禁。",
        "epilog": """\
自动归一化与安全门禁：
  - --heading 与 --all 互斥且必须二选一；若草稿首行含匹配当前文档的 feishu-memory:v1 头，自动绑定基准 rev。
  - 自动剥离草稿注释、归一化多行 <pre> 为 <code>+<br />、抽离内联 Mermaid 并为未着色 subgraph 补双主题样式。
  - 严格拦截原生嵌入资源（sheet/bitable/html5-block/synced/原生画板）与 Counter 媒体 <img>/<source> 丢失。
  - L0 硬拦截（语法/版本/资源/>750 行恶化/胖单元格恶化）中止写入；L1 软告警打印 [lint-warn] 后放行。
  - --dry-run 仅校验远端范围、版本、资源与门禁，不发写请求且不修改本地文件。
"""
        + EXIT_CODES_LINE
        + """
示例：
  python3 scripts/lark_mem.py write-section --doc 项目/状态.md --heading 实测结论 --xml-file /tmp/sec.xml --dry-run
  python3 scripts/lark_mem.py write-section --doc 项目/状态.md --heading 实测结论 --xml-file /tmp/sec.xml""",
    },
    "upsert-table-row": {
        "summary": "按首列纯文本更新或追加 DocxXML 表格行，保留原表 colgroup、样式与单元格基线。",
        "epilog": """\
行为契约：
  - --cells-json 必须是非空 JSON 字符串数组，支持行内 DocxXML（<a>、<b>、<code>、<span>、<br />）。
  - 自动保护表内原生嵌入与既有 <img>/<source> 媒体，单元格超限按旧行基线做非恶化判定。
  - 写入前校验本地缓存基准 revision_id（可用 --revision-id 或 --force-latest 覆盖）；成功后刷新单页缓存。
  - --dry-run 仅校验目标表、资源守恒与 L0/L1 门禁，不发远端写请求。
"""
        + EXIT_CODES_LINE
        + """
示例：
  python3 scripts/lark_mem.py upsert-table-row --doc 项目.md --heading 索引 --key 状态 --cells-json '["状态","已验证"]' --dry-run
  python3 scripts/lark_mem.py upsert-table-row --doc 项目.md --key 状态 --cells-json '["状态","<b>已验证</b>"]'""",
    },
    "batch": {
        "summary": "单进程执行 JSON 批处理契约，前置全量静态校验，支持同表合并与脏页刷盘。",
        "epilog": """\
JSON 契约（顶层为数组或 {"ops": [...]}，字段名与类型严格校验，布尔字段禁止传 "true"/"false"）：
  write-section    必填: doc, xml_file, heading|all(互斥)  可选: revision_id(int), force_latest(bool), allow_resource_drop(bool)
  dump-section     必填: doc, out, heading|all(互斥)       可选: keep_ids(bool), wire_format(bool)
  upsert-table-row 必填: doc, key, cells(list[str])        可选: heading, table_index(int=0), revision_id(int), force_latest(bool)
  pull             必填: (无)                              可选: docs(list[str]), scopes(list[str]), diff_lines(int=40), summary(bool=true)
  raw              必填: args(list[str])                   可选: out(path), cwd(path), no_user(bool=false)
  lint             必填: (无)                              可选: xml_files(list[path]) | docs/scopes, doc(hint), include_archive(bool), strict(bool)
执行承诺：
  - 执行第 1 步前完成全量静态校验（未知字段/缺必填/字符串布尔/heading+all 互斥直接退出码 2）。
  - 同表连续 upsert-table-row 合并为 1 次拉取 + 1 次更新（--dry-run 同样合并）；同页串联真实 revision_id。
  - --dry-run 零远端写且零写盘：dump-section 仅远端校验不落盘，下游引用其 out 报 [planned: depends on dry-run dump output]，raw/pull 报 [planned]。
  - 实跑中途失败自动刷新已提交脏页缓存并输出 [committed/failed/skipped] 明细。
"""
        + EXIT_CODES_LINE
        + """
示例：
  python3 scripts/lark_mem.py batch --spec-file /tmp/ops.json --dry-run
  python3 scripts/lark_mem.py batch --spec-file /tmp/ops.json""",
    },
    "raw": {
        "summary": "透传公开 lark-cli 子命令，自动补齐 --profile/--as user 与限流退避，可选 --out 原子落盘。",
        "epilog": """\
行为契约：
  - 使用公开 lark-cli 入口（可用 FEISHU_LARK_CLI 覆盖），非 auth/config/version/help 自动补 --as user。
  - 内置极小高危黑名单：仅拦截物理删除（含 --delete-remote 与 api DELETE）及修改分享/成员/对外权限（含非 GET 写权限/成员 API），日常写操作与只读查询全部放行。
  - 传 --out 时将完整响应原子写入目标路径并仅打印单行字节/状态/revision 摘要，替代 Shell 重定向。
  - 透传参数前建议加 -- 分隔符，防止子命令参数被主解析器误吞。
"""
        + EXIT_CODES_LINE
        + """
示例：
  python3 scripts/lark_mem.py raw -- auth status
  python3 scripts/lark_mem.py raw --out /tmp/doc.json -- docs +fetch --doc TOKEN --detail full""",
    },
    "lint": {
        "summary": "离线检查本地 DocxXML 草稿或已缓存 Markdown 页面的 L0/L1 质量门禁。",
        "epilog": """\
行为契约：
  - --xml-file 模式完全离线（无需 config.json 或网络），自动忽略首行 feishu-memory:v1 注释并校验语法与门禁。
  - 缓存模式显式传 --doc 时，若目标 Docx 尚未下载到本地 docs/ 缓存，输出拉取恢复命令并返回退出码 1。
  - 默认仅 L0 硬错误返回退出码 1，L1 软告警放行；传 --strict 将 L1 告警一并视为失败（退出码 1）。
"""
        + EXIT_CODES_LINE
        + """
示例：
  python3 scripts/lark_mem.py lint --xml-file /tmp/sec.xml --doc 项目/状态.md
  python3 scripts/lark_mem.py lint --doc 项目/状态.md --strict""",
    },
    "archive-session": {
        "summary": "解析 Antigravity / Codex / Claude 会话日志，脱敏凭据并幂等上传至云盘 Agent Sessions。",
        "epilog": """\
行为契约：
  - --dry-run 模式完全离线（无需 config.json 或网络），仅本地渲染并可选 --output 写盘。
  - 自动定位最新或指定 --session-id 的 JSONL 日志，正则脱敏 API Key / Bearer / App Secret 等凭据。
  - 实跑仅构造轻量化 Cli（不加载 WikiCache），按 session_id 幂等覆盖或新建云盘 Agent Sessions 文件。
"""
        + EXIT_CODES_LINE
        + """
示例：
  python3 scripts/lark_mem.py archive-session --transcript /tmp/session.jsonl --dry-run --output /tmp/out.md
  python3 scripts/lark_mem.py archive-session --session-id conv-123""",
    },
    "list-sessions": {
        "summary": "按日期范围列出私有云盘 Agent Sessions 目录中的已归档会话清单。",
        "epilog": """\
行为契约：
  - 只读远端云盘目录（不加载本地 WikiCache），自动读取或发现 config.json 中的 sessions.folder_token。
  - --since 与 --until 接受 YYYY-MM-DD 格式闭区间过滤，格式非法时报错退出。
  - 默认输出制表符列（date / platform / session_id / file_token / name）；--json 输出结构化数组。
"""
        + EXIT_CODES_LINE
        + """
示例：
  python3 scripts/lark_mem.py list-sessions --since 2026-12-01
  python3 scripts/lark_mem.py list-sessions --since 2026-12-01 --until 2026-12-31 --json""",
    },
}


def render_root_description():
    """Render concise root description with three-group subcommand index."""
    lines = ["飞书远程记忆 CLI：维护本地懒加载 Markdown 缓存，提供原子 DocxXML 事务编辑、批处理与会话归档。", ""]
    for group_title, entries in COMMAND_GROUPS:
        lines.append(f"{group_title}：")
        for name, summary in entries:
            lines.append(f"  {name:<18} {summary}")
    return "\n".join(lines)


def render_root_epilog():
    """Render root epilog with default paths, shortest workflows, and exit codes."""
    return (
        "默认路径：\n"
        "  配置  ~/.config/feishu-memory/config.json（环境变量 FEISHU_MEMORY_CONFIG 覆盖）\n"
        "  缓存  ~/.cache/feishu-memory/<space_id>/docs/（参数 --mirror 或 FEISHU_MEMORY_MIRROR 覆盖）\n"
        "常用最短工作流：\n"
        "  1. 同步与离线寻址：python3 scripts/lark_mem.py sync && python3 scripts/lark_mem.py resolve <页面>\n"
        "  2. 增量导出与写回：dump-section --out /tmp/sec.xml -> edit_file -> write-section --dry-run -> write-section\n"
        "  3. 多步批处理提交：python3 scripts/lark_mem.py schema batch && python3 scripts/lark_mem.py batch --spec-file /tmp/ops.json --dry-run\n"
        f"{EXIT_CODES_LINE}\n"
        "查看子命令完整契约与示例：python3 scripts/lark_mem.py <command> --help"
    )


def render_epilog(cmd_name):
    """Return Agent-First epilog text for a registered subcommand."""
    return COMMANDS[cmd_name]["epilog"]


def _format_batch_op_line(op_name, spec):
    req_parts = []
    opt_parts = []
    xor = spec.get("target_xor")
    for fname, meta in spec["fields"].items():
        if xor and fname in xor:
            continue
        tname = {"string": "str", "boolean": "bool", "integer": "int", "string_list": "list[str]"}[meta["type"]]
        if "default" in meta and not meta["required"]:
            val_s = str(meta["default"]).lower() if isinstance(meta["default"], bool) else str(meta["default"])
            label = f"{fname} ({tname}={val_s})"
        else:
            label = f"{fname}{'*' if meta['required'] else ''} ({tname})"
        (req_parts if meta["required"] else opt_parts).append(label)
    if xor:
        req_parts.append(f"{xor[0]}|{xor[1]}* (str|bool, 互斥)")
    all_parts = req_parts + opt_parts
    return f"  - {op_name:<17} {', '.join(all_parts)}"


def render_schema(topic="all", as_json=False):
    """Return compact (<60 lines) text or JSON specification derived from the single contract registry."""
    if as_json:
        payload = {}
        if topic in ("batch", "all"):
            payload["batch"] = {
                "ops": BATCH_OPS,
                "strict_types": "Boolean fields require JSON true/false; string 'true'/'false' exits with code 2.",
                "guarantees": [
                    "Full pre-execution static validation before step 1.",
                    "Consecutive upsert-table-row ops on same (doc, heading, table_index) coalesce in both live and --dry-run.",
                    "Sequential writes to the same doc chain real remote revision_id.",
                    "--dry-run performs zero remote writes and zero local disk writes.",
                    "Mid-batch failure flushes committed dirty_tokens and reports [committed/failed/skipped].",
                ],
            }
        if topic in ("xml", "all"):
            payload["xml"] = XML_CONTRACT
        return json.dumps(payload, ensure_ascii=False, indent=2)

    batch_lines = [
        '# lark_mem.py batch JSON schema (array of ops or {"ops": [...]})',
        "ops:",
        *(_format_batch_op_line(name, spec) for name, spec in BATCH_OPS.items()),
        "rules:",
        "  - Full static validation runs before step 1; unknown keys, string booleans, or heading+all=true exit with code 2.",
        "  - Consecutive same-table upsert-table-row ops coalesce into 1 fetch + 1 update (including --dry-run).",
        "  - Sequential writes to the same doc chain returned remote revision_id; --dry-run writes neither remote nor disk.",
        "  - Mid-batch failure flushes committed dirty_tokens to local cache & manifest and prints [committed/failed/skipped].",
        "example:",
        '  {"ops": [',
        '    {"op": "dump-section", "doc": "项目/状态.md", "heading": "实测结论", "out": "/tmp/sec.xml"},',
        '    {"op": "write-section", "doc": "项目/状态.md", "heading": "实测结论", "xml_file": "/tmp/sec.xml"},',
        '    {"op": "upsert-table-row", "doc": "项目.md", "heading": "索引", "key": "状态", "cells": ["状态", "已验证"]}',
        "  ]}",
    ]
    xml_lines = [
        "# Feishu DocxXML contract & auto-normalizations",
        f"blocks:   {XML_CONTRACT['blocks']}",
        f"inline:   {XML_CONTRACT['inline']}",
        f"colors:   {XML_CONTRACT['colors']}",
        "auto-fix:",
        *(f"  - {item}" for item in XML_CONTRACT["auto_fix"]),
        "gates:",
        f"  - L0 hard block: {XML_CONTRACT['gates']['L0_hard']}",
        f"  - L1 soft warn:  {XML_CONTRACT['gates']['L1_soft']}",
    ]
    if topic == "batch":
        return "\n".join(batch_lines)
    if topic == "xml":
        return "\n".join(xml_lines)
    return "\n".join(batch_lines) + "\n\n" + "\n".join(xml_lines)


def _validate_field_value(step_no, op_name, fname, val, meta):
    ftype = meta["type"]
    if ftype == "boolean":
        if not isinstance(val, bool):
            raise ContractError(
                f"batch 第 {step_no} 项 {op_name} 字段 {fname} 类型错误：期望 boolean，实际为 {type(val).__name__} ({val!r})。"
            )
    elif ftype == "integer":
        if not isinstance(val, int) or isinstance(val, bool):
            raise ContractError(
                f"batch 第 {step_no} 项 {op_name} 字段 {fname} 类型错误：期望 integer，实际为 {type(val).__name__} ({val!r})。"
            )
        if "min" in meta and val < meta["min"]:
            raise ContractError(
                f"batch 第 {step_no} 项 {op_name} 字段 {fname} 值无效：必须 >= {meta['min']}，实际为 {val}。"
            )
    elif ftype == "string":
        if not isinstance(val, str) or not val.strip():
            raise ContractError(
                f"batch 第 {step_no} 项 {op_name} 字段 {fname} 类型错误：期望非空 string，实际为 {val!r}。"
            )
    elif ftype == "string_list":
        if not isinstance(val, list):
            raise ContractError(
                f"batch 第 {step_no} 项 {op_name} 字段 {fname} 类型错误：期望 list[string]，实际为 {type(val).__name__} ({val!r})。"
            )
        if meta.get("non_empty") and not val:
            raise ContractError(f"batch 第 {step_no} 项 {op_name} 的 {fname} 必须是非空数组。")
        for elem_idx, elem in enumerate(val, 1):
            if not isinstance(elem, str) or (meta.get("non_empty_items") and not elem.strip()):
                raise ContractError(
                    f"batch 第 {step_no} 项 {op_name} 字段 {fname}[{elem_idx}] 类型错误：期望 string，实际为 {elem!r}。"
                )


def validate_batch_spec(raw_spec):
    """Strictly validate an entire batch spec before step 1 executes, returning normalized op dicts."""
    if isinstance(raw_spec, dict):
        unknown_top = sorted(k for k in raw_spec if k != "ops")
        if unknown_top:
            raise ContractError(f"batch spec 顶层包含未知字段：{', '.join(unknown_top)}（仅支持 ops）。")
        ops = raw_spec.get("ops")
    else:
        ops = raw_spec
    if not isinstance(ops, list):
        raise ContractError("batch spec 必须是 JSON 数组或包含 ops 数组的对象。")

    normalized = []
    for idx, item in enumerate(ops):
        step_no = idx + 1
        if not isinstance(item, dict):
            raise ContractError(f"batch 第 {step_no} 项必须是 JSON 对象，实际为 {type(item).__name__}。")
        if "op" not in item:
            raise ContractError(f"batch 第 {step_no} 项缺少 op 字段。")
        raw_op = item["op"]
        if not isinstance(raw_op, str) or not raw_op.strip():
            raise ContractError(f"batch 第 {step_no} 项字段 op 类型错误：期望非空 string，实际为 {raw_op!r}。")
        op_name = raw_op.strip().replace("_", "-")
        if op_name not in BATCH_OPS:
            allowed_ops = ", ".join(BATCH_OPS)
            raise ContractError(f"batch 第 {step_no} 项不支持的 batch op：{raw_op}（支持：{allowed_ops}）。")

        spec = BATCH_OPS[op_name]
        fields = spec["fields"]
        unknown_keys = sorted(k for k in item if k != "op" and k not in fields)
        if unknown_keys:
            raise ContractError(f"batch 第 {step_no} 项 {op_name} 包含未知字段：{', '.join(unknown_keys)}。")

        missing = [fname for fname, meta in fields.items() if meta["required"] and fname not in item]
        if missing:
            raise ContractError(f"batch 第 {step_no} 项 {op_name} 缺少必填字段：{', '.join(missing)}。")

        for fname, meta in fields.items():
            if fname in item:
                _validate_field_value(step_no, op_name, fname, item[fname], meta)

        xor = spec.get("target_xor")
        if xor:
            has_heading = "heading" in item
            use_all = item.get("all", False)
            if has_heading and use_all:
                raise ContractError(f"batch 第 {step_no} 项 {op_name} 的 heading 与 all=true 互斥，不可同时指定。")
            if not has_heading and not use_all:
                raise ContractError(f"batch 第 {step_no} 项 {op_name} 需要 heading 或 all=true。")

        if op_name == "lint" and "xml_files" in item and ("docs" in item or "scopes" in item):
            raise ContractError(f"batch 第 {step_no} 项 lint 的 xml_files 与 docs/scopes 互斥。")

        norm_item = dict(item)
        norm_item["op"] = op_name
        normalized.append(norm_item)
    return normalized
