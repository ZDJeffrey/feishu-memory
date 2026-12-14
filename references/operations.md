# 读写操作

主 Agent 直接调用 `mirror.py`（优先）与 `lark-cli`。以下命令中 `PROFILE`、`SPACE_ID` 自动取自 `~/.config/feishu-memory/config.json`；常规 Docx/Wiki/表格/Mermaid 操作与离线 XML 预检已由本页 100% 覆盖，**主控与子 Agent 严禁读取 `scripts/mirror.py` 等源码文件查用法（非开发该脚本本身时零源码读取），亦禁止在主会话预读 `lark-doc`、`lark-drive`、`lark-wiki`、`lark-shared` 等底层技能手册**。在 Codex 受限沙箱（`workspace-write` / `read-only`）中首轮即传 `sandbox_permissions="require_escalated"`，且**严禁在提权命令末尾拼接 `>` 重定向或 `<<` Heredoc**（改用下方 `mirror.py dump-section`、`raw --out` 或 `batch` 纯参数命令，确保 100% 命中 `~/.codex/rules/feishu-memory.rules` 免审放行，零 Guardian Token 开销）。

## 本地工作目录

飞书草稿、下载资源、预览和临时 `.mmd`/`.xml` 文件统一放在系统临时目录（如 `/tmp`）。使用 `docs +script --command init-draft` 前，显式将命令工作目录设为系统临时目录，使生成的 `draft_*_folder` 落在项目目录之外；`--content @./file` 仅接受当前工作目录下的相对路径。

## 懒加载缓存与原子写回（`mirror.py`）

`scripts/mirror.py` 维护 `~/.cache/feishu-memory/<space_id>` 下的轻量 Markdown 缓存、实时目录树 `TREE.md` 与单步富 XML 写回封装，内置非阻塞文件锁与 `manifest.json` 增量合并以支持多 Agent 并发运行。

| 命令 | 作用 |
| --- | --- |
| `mirror.py sync [--check-update]` | 启动默认命令：并行同步目录树元数据，仅拉取有变化的核心规范页，刷新 `TREE.md`，并按 24h TTL 执行非阻塞 Git 快进更新与 `lark-cli` 版本检查（`--check-update` 强制立即检查） |
| `mirror.py status` | 对比远端变更，列出新增、修改、移动与删除页面，不拉取正文 |
| `mirror.py pull --scope 目录` | 懒加载指定目录/子树下未缓存或有变更的页面（6 线程并发） |
| `mirror.py pull --doc 页面` | 强制刷新指定页面（支持 token、URL、路径或标题，可重复） |
| `mirror.py pull --summary` | 拉取全库所有未缓存或变更页面并输出简报 |
| `mirror.py locate 页面 文字` | 定位标题对应章节可用于 `block_replace` 的 block 范围，标出无 ID 列表与原生画板 |
| `mirror.py dump-section --doc 页面 (--heading 标题 \| --all) --out /tmp/sec.xml [--keep-ids]` | **低 Output Token 增量改写起点**：将线上章节或整篇富格式 DocxXML 按块/表格行/列表项逐行排版导出至 `/tmp/sec.xml`（默认剥离只读 `id`/`seq-marker` 并还原内联 Mermaid，可直接通过 `edit_file` 局部打补丁后交回 `write-section`） |
| `mirror.py write-section --doc 页面 --heading 标题 --xml-file /tmp/sec.xml` | 单步原子替换目标章节（传 `--all` 整篇替换）：内置两级写前门禁（**L0 硬拦截**资源误毁、标题下 ≤4 字截断残句、>750 逻辑行极端膨胀与 >380 字撑爆索引格；**L1 软告警**以 `[lint-warn]` 提示免责套话、缺粗体文本墙与 >420 行拆页建议而不阻断写入），自动抽离 Mermaid 并刷新单页缓存 |
| `mirror.py upsert-table-row --doc 页面 [--heading 标题] --key 首列键 --cells-json '[...]'` | 按首列纯文本匹配更新或追加表格行，执行 L0/L1 分级单元格检查，完整保留原表 `<colgroup>` 列宽与现有样式属性并快速刷新单页缓存 |
| `mirror.py batch --spec-file /tmp/ops.json` | **多操作单回合批处理（高 ROI 首选）**：在单次进程调用内顺序执行多项 `dump-section`、`write-section`、`upsert-table-row`、`pull`、`raw`、`lint` 操作，合并刷新变更页缓存并输出紧凑回执，消除多轮串行前缀重扫与重复目录树扫描 |
| `mirror.py raw [--out /tmp/res.json] [--cwd /tmp] [--no-user] -- <lark-cli 参数...>` | **零重定向 `lark-cli` 透传**：自动补齐 `--profile`、身份与限流退避；传 `--out` 时直接原子落盘完整响应并仅打印单行摘要（`~20` Token），避免 Shell `>` 重定向破坏 Codex `prefix_rule` 匹配触发 Guardian 审批 |
| `mirror.py lint [--xml-file /tmp/sec.xml \| --doc 页面 \| --scope 目录 \| --all] [--strict]` | **离线 XML 草稿预检**（传 `--xml-file`，可配 `--doc` 指定豁免上下文，免联网免读 `mirror.py` 源码）或扫描本地缓存页面的分级质量门禁（默认仅 L0 硬错误返回非零退出码；传 `--strict` 时 L1 一并返回非零退出码） |
| `mirror.py archive-session [--transcript 路径] [--session-id ID] [--platform 平台] [--project 项目]` | 响应“收尾至飞书中”口令：确定性提取会话对话与工具摘要、正则脱敏凭据后，按 `<YYYY-MM-DD>__<platform>__<session_id>.md` 幂等上传/覆盖至私有云盘 `Agent Sessions` 文件夹 |
| `mirror.py list-sessions [--since YYYY-MM-DD] [--until YYYY-MM-DD] [--json]` | 按日期区间查询私有云盘 `Agent Sessions` 下的归档会话清单，供每周一自动维护确定性拉取跨机增量 |

`write-section` 与 `upsert-table-row` 默认校验本地已缓存的基准 `revision_id`（远端偏离时中止并提示先 `pull --doc`），支持传 `--revision-id REV` 指定预期远端基准，或传 `--force-latest` 直接基于远端最新版本写入。`batch --spec-file /tmp/ops.json` 接受顶层数组或 `{"ops": [...]}`，标准字段示例如下（无需查阅 `mirror.py` 源码）：

```json
[
  {"op": "dump-section", "doc": "项目/实验.md", "heading": "实测结论", "out": "/tmp/sec.xml"},
  {"op": "lint", "xml_files": ["/tmp/sec.xml"], "doc": "项目/实验.md", "strict": true},
  {"op": "write-section", "doc": "项目/实验.md", "heading": "实测结论", "xml_file": "/tmp/sec.xml"},
  {"op": "upsert-table-row", "doc": "项目.md", "heading": "子页索引", "key": "实验", "cells": ["<a href=\"...\">实验</a>", "已验证"]},
  {"op": "raw", "out": "/tmp/raw.json", "cwd": "/tmp", "args": ["docs", "+fetch", "--doc", "TOKEN", "--detail", "full"]},
  {"op": "pull", "docs": ["项目.md"], "summary": true},
  {"op": "lint", "docs": ["项目/实验.md", "项目.md"], "strict": true}
]
```

**草稿编写与修补反膨胀纪律（严控 Output Token）**：
- **增量导出打补丁优先**：修改已有页面（保留大部分表格/Mermaid/链接、仅局部合并或改写 <70% 内容）时，一律先 `dump-section --out /tmp/sec.xml` 再用 `edit_file` 局部替换变更行，禁止从零手写回显整章无变动的富 XML。
- **直用 `write_file` + `edit_file`，禁用 Heredoc 与整篇重吐**：新建 `/tmp/*.xml` 直接调宿主 `write_file` 工具（**严禁在终端命令中写 `cat << 'EOF'` 或拼几百行 Python 字符串生成脚本**）；一旦 `/tmp/*.xml` 已落盘，修复 `lint --xml-file` 报错、收敛 `[lint-warn]` 或微调数字时，**必须调用 `edit_file` 仅替换目标行，严禁调用 `write_file(Overwrite=True)` 把整份草稿重新输出一遍**。

本地缓存仅供只读检索（`rg` 与按行读取）。Markdown 导出不保留文字颜色、高亮块颜色与下划线，写回时必须基于远端富格式 DocxXML 操作。

## 细粒度远端读取与局部写回

当需要锚点后插入、行内短文本替换或跨无 ID 列表分段替换时，用 `mirror.py locate` 或 `docs +fetch --scope section --detail with-ids` 获取目标块最新 XML 与 `revision_id`；写入时务必传入 `--revision-id`。版本冲突时重新读取合并，每次结构变更后旧 block ID 失效。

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
- **禁止表外追加**：含索引表或状态表的页面，新增或变更必须直接修改表格内部；日常同主题更新允许直接重写合并章节。
- **列表无 block ID**：替换范围两端均为具体 ID 时中间不能夹 `<ol>`/`<ul>`，需分段替换或以 `0`/`-1` 为端。
- **原生资源保护**：`write-section` 检查目标章节，`upsert-table-row` 因需重建表格而检查整张目标表。遇到非 Mermaid 原生画板、附件、电子表格、Base 引用、HTML 或同步块时，按块 ID 修改相邻文字或按对象 ID 更新内容。不要用强制覆盖跳过保护。数据图、嵌入与交互见 [图表绘制与交互表达](visualization.md)。
- **回读、分级门禁与刷新**：写入后检查 `warnings` 与 `[lint-warn]` 提示，用 `--detail full` 核对样式；局部 `docs +update` 写回后执行 `mirror.py pull --doc DOC` 与 `mirror.py lint --doc DOC` 确认无 L0 结构损坏。

## 关系图：Mermaid 优先与画板适配

### 1. 默认通道：Mermaid 画板（优先选用）

流程图、状态机、调用时序、模块依赖和简明架构图统一使用 `<whiteboard type="mermaid">`，原生使用主题色并自动适配浅/深色模式，`mirror.py` 导出时自动还原为 ` ```mermaid ` 源码。

- **简单图与多箭头图统一写法**：使用 `mirror.py write-section` 时，可直接在 XML 中写未转义或已转义的 `<whiteboard type="mermaid">...</whiteboard>`，脚本会自动抽离为临时 `.mmd` 文件并转为 `path="@./_mmd_N.mmd"` 提交；若直接调用原生 `docs +update`，则手动将 Mermaid 源码写入临时工作目录的 `diagram.mmd` 并在 XML 中写 `<whiteboard type="mermaid" path="@./diagram.mmd"></whiteboard>`。
- **更新已有画板**：`whiteboard +update --whiteboard-token TOKEN --input_format mermaid --source @./diagram.mmd --overwrite`。
- **注意**：将本地 Markdown 中的 ` ```mermaid ` 写回飞书时，必须转为 `<whiteboard type="mermaid">`，不要写成普通代码块 `<pre lang="mermaid">`。

### 2. 专业通道：DSL / SVG 原生画板（按需选用）

仅在需要水平多轨 Timeline、精确内存布局或复杂出版级架构总览图时使用。为保证深浅色模式可读，遵循以下适配流程：

1. 不画背景矩形；节点用中饱和色（蓝 `#5178C6`、绿 `#509863`、紫 `#8569CB`、红 `#D25D5A`）作边框和半透明填充（`opacity` 0.12–0.20）；不设置 `textColor`。
2. `npx -y @larksuite/whiteboard-cli@^0.2.13 -i diagram.json -o diagram.png --check` 校验溢出与重叠。
3. `--to openapi --format json` 转换后，将所有含 `text_color_type` 的对象改为 `text_color_type: 0`、`theme_text_color_code: -1`。
4. `mirror.py raw --cwd /tmp -- whiteboard +update --whiteboard-token TOKEN --input_format raw --source @./diagram.openapi.json --overwrite --idempotent-token ID` 写入，再用 `mirror.py raw -- whiteboard +export --whiteboard-token TOKEN --output-type preview --output /tmp/wb.png` 配合 `sips -Z 760 /tmp/wb.png` 与 `view_image` 检查渲染结果（严禁用 CUA 浏览器 `getState()` 抓飞书网页全量无障碍树）。

## 文字颜色与回滚

- 文字与背景色一律使用命名色（如 `<span text-color="green">`、`<span background-color="light-yellow">`），随浅/深色模式自动切换，不写 RGB。
- 回滚：先用 `docs +history-list --doc DOC --page-size 20` 查版本，再执行 `docs +history-revert --doc DOC --history-version-id ID`（若返回 `running`，用 `+history-revert-status` 确认 `done`）并回读核对。
