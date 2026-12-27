---
name: feishu-memory
description: 通过飞书 CLI 为具有本地工具的 Agent 提供远程记忆。首次调用按需安装、配置并连接记忆空间，随后按需同步上下文并在收尾时更新。仅在用户于当前会话显式引入 feishu-memory 时使用；任务类型本身不触发。
---

# Feishu Memory

飞书 Wiki 保存远程记忆与项目知识，本机配置只保存 CLI profile 与 Wiki 入口，认证凭据由 `lark-cli` 管理。主 Agent 直接调用 `lark_mem.py` 与 `lark-cli` 完成同步、按需检索与原子富 XML 写回，100% 掌控正文措辞、表格结构与 Mermaid 逻辑（轻量级子 Agent 仅承接复杂 L2 DSL/SVG 画板多轮布局校验或纯机械节点搬运，不代写正文）；工程编码与广度检索按强制下放阈值自动派发子 Agent（主控直改代码限 `≤2 文件且 ≤100 行`，超出或 `≥5 文件` 检索默认派同平台原生 subagent，显式声明跨平台时经 `agent-bridge` 混用）。

仅当用户在当前会话显式引入本技能（点选、@ 引用、`$feishu-memory`、`/feishu-memory` 或明确要求）时启用，并持续至用户停用；子 Agent 仅继承父任务显式传递的启用状态。`install.py` 默认通过符号链接共享单份 Git 仓库，注册 Fail-Open 上下文压缩唤醒 Hook，并在 `~/.codex/rules/feishu-memory.rules` 写入 `lark-cli`、`lark_mem.py`、`html5_check.py` 与 `wb_check.py` 的 `execpolicy` 免审放行规则，不修改 `AGENTS.md`、`CLAUDE.md` 或 `codex.md`。

所有飞书草稿、下载资源和中间文件统一落在系统临时目录（如 `/tmp`），绝不写入项目目录；调用 `docs +script --command init-draft` 前显式将命令工作目录设为系统临时目录。

**执行与契约纪律**：① **零重定向免审调用**——在 Codex 受限沙箱（`workspace-write` / `read-only`）中调用 `lark_mem.py` 或 `lark-cli` 时，首轮直接传 `sandbox_permissions="require_escalated"`，用 `lark_mem.py raw --out /tmp/res.json -- <args>` 替代 Shell `>` 重定向与 `<<` Heredoc，确保稳定命中 `feishu-memory.rules`；② **批量归并单回合**——涉及 ≥3 处写回或多条 CLI 操作时，写入 `/tmp/ops.json` 后单步调用 `python3 scripts/lark_mem.py batch --spec-file /tmp/ops.json`（前置全量静态校验、自动合并同表连续 `upsert-table-row`、串联真实 `revision_id` 并在中途失败时刷盘已提交脏页）；③ **契约优先自闭环**——常规操作优先通过 [读写操作](references/operations.md)、`python3 scripts/lark_mem.py schema`、`python3 scripts/lark_mem.py <command> --help` 与 `--dry-run` 闭环，未覆盖的底层边缘行为允许定向查阅对应参考章节或目标函数；④ **增量打补丁**——修改已有章节优先 `lark_mem.py dump-section --out /tmp/sec.xml` 导出后用 `edit_file` 局部修改，新建 `/tmp/*.xml` 或 `/tmp/*.html` 后的一切修错与样式微调使用 `edit_file` 局部修补（HTML5 单文件 `<100 KB` 直接放行）。

## 首次调用

1. 检查 `lark-cli` 与本机配置 `~/.config/feishu-memory/config.json`（支持 `FEISHU_MEMORY_CONFIG` 覆盖）。缺失时读取 [首次配置](references/setup.md)。
2. 应用未绑定时请用户提供 App ID，给出终端配置命令（隐藏输入 App Secret）并引导浏览器授权。
3. 按标题“知识与协作入口”连接已有空间或按 [Wiki 分层入口](references/wiki-navigation.md) 新建，写入本机配置后验证。令牌过期时按 `lark-shared` 重新授权。

## 启动与按需读取

1. **目录同步与离线路径解析**：运行 `python3 scripts/lark_mem.py sync` 同步目录树元数据、刷新核心规范页、生成 `~/.cache/feishu-memory/<space_id>/TREE.md` 并输出被动 CLI 版本提示（仅显式传 `--check-update` 时执行远端 Git 快进更新）；离线定位任意页面本地缓存路径（统一位于 `~/.cache/feishu-memory/<space_id>/docs/`）使用 `python3 scripts/lark_mem.py resolve <查询...>`。
2. **最小上下文启动**：读取核心摘要（`docs/知识与协作入口/核心协作准则 · 摘要.md`）与一级入口（`docs/知识与协作入口.md`）；需要定位全库页面时查看 `TREE.md`。
3. **定向刷新与按需展开**：已知节点单页刷新直接运行 `python3 scripts/lark_mem.py pull --doc <页面>`（命中本地 `manifest.json` 时跳过全库树扫描并返回 `docs/...` 缓存路径，加 `--summary` 同样走定向快路径），需要整棵子树时再用 `pull --scope <目录>`。借助索引或已有 Agent 摘要定位章节，用 `rg` 按需展开。
4. **压缩后按需重装**：长会话触发上下文压缩并收到 `[feishu-memory 压缩恢复]` 提示时，结合压缩摘要中的后续任务重新读取《核心协作准则 · 摘要.md》及当前阶段仍需遵循的 1–3 篇飞书文档，已结束阶段的旧规范不再重读。

| 任务或动作 | 按需读取范围 |
| --- | --- |
| 编码、重构、项目初始化 | `docs/知识与协作入口/Agent 记忆/代码规范.md`；验收读 `任务交付与文档组织.md` 的核心机制验收 |
| git commit | `docs/知识与协作入口/Agent 记忆/个人偏好档案.md` 的 Git 提交章节 |
| 环境或 GPU 工作 | `docs/知识与协作入口/Agent 记忆/个人偏好档案.md` 环境章节 + `开发机与运行环境/` 对应档案 |
| 文档、Guide 与论文写作 | 按文体单路分流：**面向其他用户的使用指南（Guide）仅读 `Agent 记忆/Guide 写作规范.md`**；对内研发文档查 `Agent 记忆/写作规范.md` 和 `任务交付与文档组织.md`；系统论文读 `Agent 记忆/论文写作规范.md`（通用反免责与图表按需查 `写作规范.md`）。方法与练习从 `写作与表达/` 选读，术语和实验条件回到具体项目。 |
| 知识学习、论文共读、收尾与会话归档 | 读 [学习与知识归纳](references/learning.md)。普通学习按问题推进；精读一篇一会话，明确说“收尾”后才写回精读进展；明确说“收尾至飞书中”时调用 `lark_mem.py archive-session` 脱敏归档至私有云盘 `Agent Sessions`。 |
| 机制讲解与交互重放 | 工程与科研专题默认采用技术博客/系统设计文体（首屏结论 + 瓶颈→设计取舍→实测证据），用可编辑画板呈现数据流与依赖并经 `wb_check.py` 做零视觉 Token 验收；改变执行顺序才能看清状态分叉时按 [HTML5](references/html5.md) 走 L1 JSON 填板（回执全绿 0 截图交付）或 L2 `widget-shell.html` 快路径 + `--browser` 最多 1 张四宫格终态验收（子 Agent 已返回同 `sha256` `PASS` 回执时主控直接采信，课堂问答仅限 `交互学习｜` 页面）。 |
| 实验对比、图表、看板、文档内预览 | 先读 [图表绘制与交互表达](references/visualization.md)，再按需读 Wiki《图表绘制与交互表达规范》及项目指标定义。共享计算优先 Sheets，静态关系图优先 Mermaid，正文注明联动、快照或教学模型。 |
| 多 Agent 分工与跨平台桥接 | `Agent 记忆/模型能力与任务分配.md` 与 [Agent 协作](references/agent-collaboration.md)；显式跨平台点名时配合 `agent-bridge`（知识库 `agent-bridge.md`） |
| 模型评测、定时任务选型与换代 | 读 Wiki《模型评测与升级规范》与《模型能力与任务分配》。区分原生与桥接调用，仅变更指定角色，按 [Agent 协作](references/agent-collaboration.md#模型升级与定时任务) 核对正式执行和对照运行。 |
| 迁移已安装的技能源码 | 读 [迁移说明](README.md#迁移已安装的-git-源目录)，先预检已有软链和 Hook，核验目标目录的实际写权限。 |
| 维护 feishu-memory 技能 | `记忆系统/建设指南.md` 的技能维护与发布章节 |
| 项目接续、排障及汇报 | 项目首页 → 当前证据与约束。跨项目经验查 `开发经验/`，具体故障查 `开发经验/Debug 记录/`。按周查 `组会周报/`，运行日志留在任务回执。 |

启动摘要与入口合计控制在 4000 字符以内，常规单次展开控制在 12000 字符以内；拿到足够决策依据即停止展开。

## 写入与维护

完整任务结束或用户要求整理时写入飞书，精读按“收尾”指令执行，“收尾至飞书中”调用 `lark_mem.py archive-session` 脱敏归档会话至私有云盘，探索过程留在本地。内容按受众四分流组织：**对内研发正文**采用技术博客/系统设计结构（段首直给结论，保留句间因果/转折连接逻辑，每段 1–2 处 `<b>` 重点锚点，新实验破坏性合并取代过时基线，淘汰路线移入 `历史归档/`）；**面向其他用户的 Guide** 按操作闭环、自包含可复制命令与按需参数说明独立成篇（单读 `Guide 写作规范.md`）；**共享事实**在 Base、Sheets 或项目首页原表单点维护；**Agent 续接记忆**记录当前有效约束与续接点，仅按 [摘要判据](references/learning.md#agent-知识摘要) 为极少数大型跨项目专题维护独立摘要。正文直接呈现当前有效事实与结论，严禁防御性免责套话、完整 32/64 位哈希、字节数或跨轮次末尾追加流水账，代码溯源使用 7 位短 commit 链接。

1. **增量/批量富 XML 写回与分级门禁**：详见 [读写操作](references/operations.md) 与 `lark_mem.py schema`。修订既有章节优先 `dump-section` 导出（自动带版本注释头、多行 `<pre>` 还原与命名色逆映射），用 `edit_file` 局部修改后通过 `--dry-run` 或 `lint --xml-file` 预检，再执行 `write-section`、`upsert-table-row` 或 `batch`。写前门禁分两级：**L0 硬拦截**仅阻断确定性损坏（XML 语法错误、基准 `revision_id` 冲突、误毁原生嵌入资源、丢失既有 `<img>`/`<source>` 媒体、页面超过 750 逻辑行且较旧版恶化、超限表格单元格且较旧版恶化）；**L1 软告警**对免责词、文本墙、标题后短句、普通胖单元格与 `>420` 逻辑行放行写入并打印 `[lint-warn]`。
2. **细粒度块操作与巡检**：在含原生画板/嵌入资源的章节内做局部块修补或处理无 ID 列表分段时，按 [读写操作](references/operations.md) 使用 `lark_mem.py locate` 与 `lark-cli docs +update` 局部写回，刷新后运行 `python3 scripts/lark_mem.py lint --doc <页面>` 核验无 L0 错误。
3. **回读、索引联动与无人值守自愈**：写入后检查 `warnings` 并回读核对内容、表格与图示，同步更新所属目录的二级索引页（仅当顶级目录树增减时更新一级索引页）。周期性无人值守维护结合 `lark_mem.py list-sessions` 与 `lark_mem.py lint --all` 自动收敛重复轮次、归档旧稿并按 `[lint-warn]` 评估优化（单次自动治理上限 ≤10 页，改前记录基准 `revision_id`，回读异常自动 `+history-revert` 回滚）。
4. **表达与交互**：人读正文保留关键推导与有效反例，讲机制时追踪一次具体执行，交互组件用于定位状态分叉原因，静态表格与统计图用于同维数值比较。共享数据与 [跨表引用](references/visualization.md#文档内预览) 单处维护，原生资源按块保护。

## 写入范围与确认红线

日常与周期性自动维护在记忆 Wiki 空间内自动完成内容收敛、状态同步、过时材料移入所属 `历史归档/` 及可读性修复；授权会话归档限定写入私有云盘 `Agent Sessions` 目录；外部资料默认只读（见 [外部资源接入](references/external-resources.md)）。以下不可逆或越界操作必须先向用户说明目标与影响并取得确认：

- 永久物理删除无归档备份的文档、文件夹或 Wiki 节点，或跨一级项目移动目录树；
- 修改分享、成员与对外权限设置；
- 交互会话中未经讨论的整篇 `overwrite` 推倒重建；
- 写入知识库与 `Agent Sessions` 之外的位置或扩大外部资料读写范围。
