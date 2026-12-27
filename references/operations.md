# 读写操作

主 Agent 直接调用 `lark_mem.py`（优先）与公开 `lark-cli`。`PROFILE` 与 `SPACE_ID` 自动取自 `~/.config/feishu-memory/config.json`，`lark_mem.py` 通过公开 `lark-cli` 入口执行（支持 `FEISHU_LARK_CLI` 环境变量覆盖）。常规操作优先通过本页、`python3 scripts/lark_mem.py schema`、`python3 scripts/lark_mem.py <command> --help` 与 `--dry-run` 闭环，未覆盖的边缘行为允许定向查阅对应源码函数。在 Codex 受限沙箱中调用 `lark_mem.py` 或 `lark-cli` 时，首轮直接传 `sandbox_permissions="require_escalated"`，并用 `dump-section`、`raw --out` 或 `batch` 纯参数命令替代 Shell `>` 重定向与 `<<` Heredoc，确保命中 `feishu-memory.rules`。

## 本地工作目录与缓存结构

飞书草稿、下载资源、预览和临时 `.mmd`/`.xml` 文件统一放在系统临时目录（如 `/tmp`）；调用 `docs +script --command init-draft` 前将工作目录设为 `/tmp`，`--content @./file` 仅接受当前工作目录下的相对路径。本地只读 Markdown 缓存位于 `~/.cache/feishu-memory/<space_id>/docs/`，目录索引与节点元数据分别位于 `~/.cache/feishu-memory/<space_id>/TREE.md` 与 `manifest.json`；缓存仅供 `rg` 与按行读取，写回始终基于远端富格式 DocxXML。

## 懒加载缓存与原子写回（`lark_mem.py`）

| 命令 | 作用与契约 |
| --- | --- |
| `lark_mem.py sync [--check-update]` | 同步目录树元数据，仅拉取有变化的核心规范页，刷新 `TREE.md` 并输出被动 `lark-cli` 版本提示（`--check-update` 立即检查 `lark-cli` 新版，不执行仓库 `git pull`） |
| `lark_mem.py self-update` | 独立执行技能仓库干净工作区的 `git pull --ff-only` 快进更新（须作为首参数直接调用，禁止前置全局参数；非 Git 仓库或工作区有未提交改动时报错退出；`feishu-memory.rules` 中设为 `prompt` 需确认） |
| `lark_mem.py status` | 对比远端变更，列出新增、修改、移动与删除页面，不拉取正文 |
| `lark_mem.py resolve 查询... [--json]` | 零网络开销查询本地 `manifest.json`，输出 `docs/...` 相对路径、绝对路径、`node_token`、`obj_token` 与 `revision`（多候选时列出前 10 个候选并报错） |
| `lark_mem.py schema [batch\|xml\|all] [--json]` | 离线输出 `<60` 行紧凑规范（或 `--json` 结构化契约），覆盖全部 `batch` op 字段、布尔类型约束与 DocxXML 自动归一化规则 |
| `lark_mem.py pull --doc 页面 [--summary]` | 定向刷新指定页面：全部唯一命中本地 `manifest.json` 时跳过全库树扫描直接拉取（含 `--summary` 简报），回执输出 `docs/...` 路径；未命中或远端失效时回退全树扫描 |
| `lark_mem.py pull --scope 目录` | 懒加载指定目录/子树下未缓存或有变更的页面（6 线程并发）；`pull --summary` 拉取全库变更页并输出简报 |
| `lark_mem.py locate 页面 文字` | 精确匹配优先、子串回退定位标题对应章节可用于 `block_replace` 的 block 范围，标出无 ID 列表与原生画板 |
| `lark_mem.py dump-section --doc 页面 (--heading 标题 \| --all) --out /tmp/sec.xml [--keep-ids] [--wire-format]` | 精确匹配优先 + 唯一子串定位标题（未命中时列出全部 `h1..h3`）；导出逐行富 DocxXML，首行注入 `<!-- feishu-memory:v1 obj=... rev=... scope=... heading=... -->` 强绑定元数据头，展开多行 `<pre>` 并逆映射飞书 `rgba`/`rgb` 为命名色（`--wire-format` 保留单行 `<br />`） |
| `lark_mem.py write-section --doc 页面 (--heading 标题 \| --all) --xml-file /tmp/sec.xml [--dry-run]` | 精确匹配优先 + 唯一子串定位标题；强校验草稿头 `obj/scope/heading` 与基准 `revision_id`，校验非空正文且 `--all` 必须以 `<title>` 开头；自动剥离头注释、归一化 `<pre>`、抽离 Mermaid 并为未设色 `subgraph` 补齐双主题中明度样式；按 `Counter` 守恒校验 `<img>`/`<source>` 并拦截原生嵌入；执行 L0/L1 分级门禁与旧表胖单元格单调不恶化对比；`--dry-run` 不写远端 |
| `lark_mem.py upsert-table-row --doc 页面 [--heading 标题] [--table-index N] --key 首列键 --cells-json '[...]' [--dry-run]` | 按首列纯文本更新或追加表格行，保留原表 `<colgroup>` 与样式属性；校验列宽一致与同批唯一行键，保护原生嵌入与既有媒体，对比旧行胖单元格非恶化，支持 `--dry-run` |
| `lark_mem.py batch --spec-file /tmp/ops.json [--dry-run]` | 单进程顺序执行多项 `dump-section`、`write-section`、`upsert-table-row`、`pull`、`raw`、`lint`：前置全量静态校验（退出码 `2`），自动合并同一 `(doc, heading, table_index)` 连续多条 `upsert-table-row`（含 `--dry-run`），串联真实 `revision_id`，`--dry-run` 零远端写且零写盘，中途失败刷盘已提交脏页并输出 `[committed/failed/skipped]` 诊断 |
| `lark_mem.py raw [--out /tmp/res.json] [--cwd /tmp] [--no-user] -- <lark-cli 参数...>` | 透传公开 `lark-cli` 并自动补齐 `--profile`、`--as user` 与限流退避；内置物理删除（`drive/wiki/docs` delete/remove、`--delete-remote` 与 `api DELETE`）与权限变更（`permission/share/member` 写操作及非 `GET` 权限/成员 API）极小黑名单拦截，命中时需取得用户确认后直调 `lark-cli`；传 `--out` 原子落盘完整响应并仅打印单行摘要 |
| `lark_mem.py lint [--xml-file /tmp/sec.xml \| --doc 页面 \| --scope 目录 \| --all] [--strict]` | 离线检查本地 DocxXML 草稿或已缓存 Markdown 页面；显式 `--doc` 未缓存时给出 `pull` 恢复命令并返回 `1`；本地缓存 Markdown 的篇幅与单元格启发式规则统一归为 L1 `[lint-warn]`（默认退出码 `0`，`--strict` 退出码 `1`）；L0 硬错误始终返回 `1` |
| `lark_mem.py archive-session [--transcript 路径] [--session-id ID] [--platform 平台] [--project 项目]` | 确定性提取跨平台会话并脱敏凭据，幂等上传/覆盖至私有云盘 `Agent Sessions` |
| `lark_mem.py list-sessions [--since YYYY-MM-DD] [--until YYYY-MM-DD] [--json]` | 按日期区间列出私有云盘 `Agent Sessions` 中的已归档会话清单 |

`write-section` 与 `upsert-table-row` 默认校验本地缓存基准 `revision_id`（偏离时中止），支持 `--revision-id REV` 显式指定或 `--force-latest` 跳过缓存校验。写前门禁分两级：**L0 硬拦截**阻断确定性损坏（XML 语法错误、`revision_id` 冲突、草稿头绑定不匹配、非空/整篇 `<title>` 缺失、误毁原生嵌入资源、丢失既有 `<img>`/`<source>` 媒体、超 750 逻辑行恶化、超限胖单元格较旧表恶化）；**L1 软告警**以 `[lint-warn]` 提示免责套话、连续 4 段以上超 110 字无 `<b>` 文本墙、标题后短句与 `>420` 逻辑行，默认放行（`lint --strict` 视为失败）。

`batch` 接受 JSON 数组或 `{"ops": [...]}`，完整字段运行 `lark_mem.py schema batch` 查看：

```json
[
  {"op": "dump-section", "doc": "项目/实验.md", "heading": "实测结论", "out": "/tmp/sec.xml"},
  {"op": "lint", "xml_files": ["/tmp/sec.xml"], "doc": "项目/实验.md"},
  {"op": "write-section", "doc": "项目/实验.md", "heading": "实测结论", "xml_file": "/tmp/sec.xml"},
  {"op": "upsert-table-row", "doc": "项目.md", "heading": "子页索引", "key": "实验", "cells": ["<a href=\"...\">实验</a>", "已验证"]},
  {"op": "raw", "out": "/tmp/raw.json", "cwd": "/tmp", "args": ["docs", "+fetch", "--doc", "TOKEN", "--detail", "full"]},
  {"op": "pull", "docs": ["项目.md"], "summary": true},
  {"op": "lint", "docs": ["项目/实验.md", "项目.md"]}
]
```

**草稿修补与错误诊断**：修改既有章节先 `dump-section` 再用 `edit_file` 局部修改；新建 `/tmp/*.xml` 直接 `write_file`，后续修复门禁告警用 `edit_file` 局部打补丁。目标命中多页时列出前 10 个候选 `path [node_token]`，未找到 `--heading` 时列出全部 `h1..h3` 标题，XML 语法错扣除 `<root>` 偏移并回显出错行原文。

## DocxXML 常用富格式标签速查

| 标签 / 写法 | 用途与注意事项 |
| --- | --- |
| `<b>重点结论</b>` | 行内加粗锚点，用于标出核心结论与关键指标 |
| `<span text-color="green\|orange\|red\|grey">状态</span>` | 语义状态着色（通过/注意/失败/次要），使用命名色随浅深色主题切换，不写 RGB |
| `<span background-color="light-yellow">高亮</span>` | 行内浅底高亮，同样仅用命名色 |
| `<callout emoji="📌" background-color="light-blue"><p>...</p></callout>` | 首屏结论卡或关键提示块，支持 `emoji` 或 `icon` 属性 |
| `<th background-color="light-gray"><p><b>列头</b></p></th>` | 表头浅灰底色；`dump-section` 自动将飞书导出的 `rgba`/`rgb` 逆映射回命名色 |
| `<latex>E = mc^2</latex>` | 行内或独立公式块，直接写 LaTeX 源码 |
| `<pre lang="python"><code>line1<br />line2</code></pre>` | 代码块标准线格式；经 `write-section`/`batch` 写入时可直接写多行 `<pre lang="python">...</pre>` 自动归一 |
| `<h1 seq="auto">章节标题</h1>` | 自动编号标题（`h1..h6` 均支持），章节级写入时与正文块平级放置 |

## 细粒度远端读取与局部写回

当需要锚点后插入、行内短文本替换或跨无 ID 列表分段替换时，用 `lark_mem.py locate` 或 `docs +fetch --scope section --detail with-ids` 获取目标块最新 XML 与 `revision_id`；写入时传入 `--revision-id`，每次结构变更后旧 block ID 失效。

| 操作 | 命令 |
| --- | --- |
| 按节读取 XML | `docs +fetch --doc DOC --scope section --start-block-id ID --detail with-ids` |
| 按关键词读取 | `docs +fetch --doc DOC --scope keyword --keyword 'a\|b' --context-after 1 --detail with-ids` |
| 替换块/章节 | `docs +update --doc DOC --command block_replace --start-block-id A --end-block-id B --revision-id REV --content @./part.xml` |
| 删除块/章节 | `docs +update --doc DOC --command block_delete --start-block-id A --end-block-id B --revision-id REV` |
| 锚点后插入 | `docs +update --doc DOC --command block_insert_after --block-id ANCHOR --revision-id REV --content @./part.xml` |
| 行内短文本替换 | `docs +update --doc DOC --command str_replace --pattern '旧' --content '新' --revision-id REV` |
| 整篇替换（需确认） | `block_replace --start-block-id 0 --end-block-id -1`，内容以 `<title>` 开头 |
| 移动 Wiki 节点 | `wiki +move --node-token NODE --target-space-id SPACE_ID --target-parent-token PARENT` |
| 移入云盘文档 | `wiki +move --obj-type docx --obj-token TOKEN --target-space-id SPACE_ID --target-parent-token PARENT` |
| 重命名页面 | `drive +update-title --url WIKI_URL --title 新标题` |

**写回约束**：
- **禁止表外追加**：含索引表或状态表的页面，新增或变更直接修改表格内部；日常同主题更新直接重写合并章节。
- **列表无 block ID**：替换范围两端均为具体 ID 时中间不能夹 `<ol>`/`<ul>`，需分段替换或以 `0`/`-1` 为端。
- **原生资源与媒体守恒**：`<sheet>`、`<bitable>`、`<base_ref>`、`<html5-block>`、`<synced_block>`/`<synced_reference>` 及非 Mermaid 原生 `<whiteboard>` 受保护，需避开并按 block ID 局部编辑；`<img>` 与 `<source>` 按 `Counter` 多重集检查守恒。数据图与交互见 [图表绘制与交互表达](visualization.md)。
- **回读与刷新**：写入后检查 `warnings` 与 `[lint-warn]`，局部 `docs +update` 后执行 `lark_mem.py pull --doc DOC` 与 `lark_mem.py lint --doc DOC`。

## 关系图：Mermaid 优先与画板适配

### 1. 默认通道：Mermaid 画板（优先选用）

流程图、状态机、调用时序、模块依赖和简明架构图统一使用 `<whiteboard type="mermaid">`，`lark_mem.py` 导出时自动还原为 ` ```mermaid ` 源码。

- **自动抽离与深色模式 `subgraph` 着色**：经 `lark_mem.py write-section` 提交时，内联 `<whiteboard type="mermaid">...</whiteboard>` 自动抽离为 `@./_mmd_N.mmd`，同时自动为未设色 `subgraph` 补齐双主题中明度样式，避免深色模式下白字融入默认浅底不可见。直接调用原生 `docs +update` 时需手动写入 `.mmd` 并传 `path="@./diagram.mmd"`。
- **更新已有画板**：`whiteboard +update --whiteboard-token TOKEN --input_format mermaid --source @./diagram.mmd --overwrite`。
- **注意**：将本地 Markdown 中的 ` ```mermaid ` 写回飞书时转为 `<whiteboard type="mermaid">`，不写 `<pre lang="mermaid">`。

### 2. 专业通道：DSL / SVG 原生画板（按需选用）

仅在需要水平多轨 Timeline、精确内存布局或复杂出版级架构总览图时使用。为保证深浅色模式可读，遵循以下流程：

1. 不画背景矩形；节点用中饱和色（蓝 `#5178C6`、绿 `#509863`、紫 `#8569CB`、红 `#D25D5A`）作边框和半透明填充（`opacity` 0.12–0.20）；不设置 `textColor`。
2. `npx -y @larksuite/whiteboard-cli@^0.2.13 -i diagram.json -o diagram.png --check` 校验溢出与重叠。
3. `--to openapi --format json` 转换后，将所有含 `text_color_type` 的对象改为 `text_color_type: 0`、`theme_text_color_code: -1`。
4. `lark_mem.py raw --cwd /tmp -- whiteboard +update --whiteboard-token TOKEN --input_format raw --source @./diagram.openapi.json --overwrite --idempotent-token ID` 写入，先运行 `python3 scripts/wb_check.py --token TOKEN` 完成零视觉 Token 校验；新建复杂原生画板在 `wb_check.py` 通过后最多看 1 张终态 `whiteboard +export --output-type preview` + `sips -Z 760` 预览图确认视觉语义，后续非布局微调复检通过不再重复截图。

### 3. 零视觉 Token 画板批量巡检（`scripts/wb_check.py`）

离线校验本地 `raw` JSON（`python3 scripts/wb_check.py --raw-file /tmp/wb_raw.json`）、并发验收指定画板（`--token WB1 WB2`），或按页面/全库自动提取并去重体检（`--doc 页面` / `--all-wiki`，支持 `--json` 与 `--strict`）。脚本还原 `section` 相对坐标偏移与浅/深双主题 Alpha 合成底色：悬空连线判为 `FAIL`（L0，退出码 `1`），估算对比度 `< 3.0` 与 SVG 内嵌深色无底框文本判为高优先级 `WARN`（L1，默认退出码 `0`，`--strict` 退出码 `1`）。子 Agent 已返回当前 `PASS` 回执时主控直接采信，不重复截图复审。

## 历史版本恢复

回读发现异常时立即停止后续写入，先用 `docs +history-list --doc DOC --page-size 20` 核对历史版本，再按需执行 `docs +history-revert --doc DOC --history-version-id ID`（若返回 `running`，用 `+history-revert-status` 确认 `done`）并回读核对。
