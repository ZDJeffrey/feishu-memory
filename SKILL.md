---
name: feishu-memory
description: 通过飞书 CLI 为具有本地工具的 Agent 提供远程记忆。首次调用按需安装、配置并连接记忆空间，随后按需同步上下文并在收尾时更新。仅在用户于当前会话显式引入 feishu-memory 时使用；任务类型本身不触发。
---

# Feishu Memory

飞书 Wiki 保存远程记忆与项目知识，本机配置只保存 CLI profile 与 Wiki 入口，认证凭据由 `lark-cli` 管理。主 Agent 直接调用 `mirror.py` 与 `lark-cli` 完成同步、按需检索与原子富 XML 写回，100% 掌控正文措辞、表格结构与 Mermaid 逻辑（轻量级子 Agent 仅承接复杂 L2 DSL/SVG 画板多轮布局校验或纯机械节点搬运，不代写正文）；工程编码与广度检索按强制下放阈值自动派发子 Agent（主控直改代码限 `≤2 文件且 ≤100 行`，超出或 `≥5 文件` 检索默认派同平台原生 subagent，显式声明跨平台时经 `agent-bridge` 混用）。

仅当用户在当前会话显式引入本技能（点选、@ 引用、`$feishu-memory`、`/feishu-memory` 或明确要求）时启用，并持续至用户停用；子 Agent 仅继承父任务显式传递的启用状态。`install.py` 默认通过符号链接共享单份 Git 仓库，注册 Fail-Open 上下文压缩唤醒 Hook，并在 `~/.codex/rules/feishu-memory.rules` 写入 `lark-cli` 与 `mirror.py` 的 `execpolicy` 免审放行规则（消除沙箱提权触发的 `codex-auto-review` Guardian 模型税），不修改 `AGENTS.md`、`CLAUDE.md` 或 `codex.md`。

所有飞书草稿、下载资源和中间文件统一落在系统临时目录（如 `/tmp`），绝不写入项目目录；调用 `docs +script --command init-draft` 前显式将命令工作目录设为系统临时目录。

**Token 与回合瘦身硬纪律**：① **零重定向免审调用**——在 Codex 受限沙箱（`workspace-write` / `read-only`）中调用 `mirror.py` 或 `lark-cli` 时，首轮直接传 `sandbox_permissions="require_escalated"`，且**严禁在提权命令中拼接 `>` 重定向或 `<<` Heredoc**（需落盘原始响应时使用 `mirror.py raw --out /tmp/res.json -- <args>`，保证 100% 命中 `feishu-memory.rules` 免触发 Guardian）；② **批量归并单回合**——涉及 ≥3 处章节/表格写回或多条 `lark-cli` 操作时，将操作清单写入 `/tmp/ops.json` 后单步调用 `python3 scripts/mirror.py batch --spec-file /tmp/ops.json`，禁止一页一回合串行刷大上下文前缀；③ **严禁读取 `scripts/*.py` 源码与底层 `lark-*` 手册**——常规读写与离线 XML 预检已由本技能及 [读写操作](references/operations.md) 100% 覆盖（含 `dump-section` 与 `lint --xml-file`），主控及文档重构子 Agent **一律禁读两千行 `scripts/mirror.py` 源码**，亦禁在主窗口预读 `lark-doc`、`lark-drive`、`lark-wiki`、`lark-shared` 全文；④ **草稿增量修补，严禁整篇重写回显**——改写已有章节优先 `mirror.py dump-section --out /tmp/sec.xml` 导出线上逐行富 XML 后用宿主原生 `edit_file` 局部替换变更块，且落盘 `/tmp/*.xml` 后的一切 Linter 修错或措辞微调**必须使用 `edit_file` 局部打补丁，严禁用 `write_file(Overwrite=True)` 或 Shell `cat << 'EOF'` 重新完整输出整篇 XML**。

## 首次调用

1. 检查 `lark-cli` 与本机配置 `~/.config/feishu-memory/config.json`（支持 `FEISHU_MEMORY_CONFIG` 覆盖）。缺失时读取 [首次配置](references/setup.md)。
2. 应用未绑定时请用户提供 App ID，给出终端配置命令（隐藏输入 App Secret）并引导浏览器授权。
3. 按标题“知识与协作入口”连接已有空间或按 [Wiki 分层入口](references/wiki-navigation.md) 新建，写入本机配置后验证。令牌过期时按 `lark-shared` 重新授权。

## 启动与按需读取

1. **秒级同步与版本感知**：运行 `python3 scripts/mirror.py sync`，并行同步目录树元数据、拉取有变化的核心规范页、生成 `~/.cache/feishu-memory/<space_id>/TREE.md`，并在后台按 24 小时周期执行非阻塞 Git 快进更新与 `lark-cli` 被动版本提示（支持 `--check-update` 立即检查）。
2. **最小上下文启动**：读取核心摘要（`知识与协作入口/核心协作准则 · 摘要.md`）与一级入口（`知识与协作入口.md`）；需要定位全库页面时查看 `TREE.md`。
3. **子树懒加载**：先读所属二级索引，优先用 `python3 scripts/mirror.py pull --doc <页面>` 刷新目标页，需要子树时再用 `pull --scope <目录>`。借助索引或已有 Agent 摘要定位章节，用 `rg` 按需展开。引用证据、判断边界或发现版本变化时核对原文。
4. **压缩后按需重装**：长会话触发上下文压缩并收到 `[feishu-memory 压缩恢复]` 提示时，结合压缩摘要中的后续任务重新读取《核心协作准则 · 摘要.md》及当前阶段仍需遵循的 1–3 篇飞书文档，已结束阶段的旧规范不再重读。

| 任务或动作 | 按需读取范围 |
| --- | --- |
| 编码、重构、项目初始化 | `Agent 记忆/代码规范.md`；验收读 `任务交付与文档组织.md` 的核心机制验收 |
| git commit | `Agent 记忆/个人偏好档案.md` 的 Git 提交章节 |
| 环境或 GPU 工作 | `Agent 记忆/个人偏好档案.md` 环境章节 + `开发机与运行环境/` 对应档案 |
| 文档与论文写作 | 查 `Agent 记忆/写作规范.md` 和 `任务交付与文档组织.md`。系统论文再读 `Agent 记忆/论文写作规范.md`。方法与练习从 `写作与表达/` 选读，术语和实验条件回到具体项目。 |
| 知识学习、论文共读、收尾与会话归档 | 读[学习与知识归纳](references/learning.md)。普通学习按问题推进；精读一篇一会话，明确说“收尾”后才写回精读进展；明确说“收尾至飞书中”时调用 `mirror.py archive-session` 脱敏归档至私有云盘 `Agent Sessions`。 |
| 机制讲解与交互重放 | 工程与科研专题默认采用技术博客/系统设计文体（首屏结论 + 瓶颈→设计取舍→实测证据），用可编辑画板呈现数据流与依赖；改变执行顺序才能看清状态分叉时用 [HTML5](references/html5.md) 逐步重放（课堂问答与自测仅限显式命名的 `交互学习｜` 页面）。 |
| 实验对比、图表、看板、文档内预览 | 先读 [图表绘制与交互表达](references/visualization.md)，再按需读 Wiki《图表绘制与交互表达规范》及项目指标定义。共享计算优先 Sheets，静态关系图优先 Mermaid，正文注明联动、快照或教学模型。 |
| 多 Agent 分工与跨平台桥接 | `Agent 记忆/模型能力与任务分配.md` 与 [Agent 协作](references/agent-collaboration.md)；显式跨平台点名时配合 `agent-bridge`（知识库 `agent-bridge.md`） |
| 模型评测、定时任务选型与换代 | 读 Wiki《模型评测与升级规范》与《模型能力与任务分配》。区分原生与桥接调用，仅变更指定角色，按[Agent 协作](references/agent-collaboration.md#模型升级与定时任务)核对正式执行和对照运行。 |
| 迁移已安装的技能源码 | 读 [迁移说明](README.md#迁移已安装的-git-源目录)，先预检已有软链和 Hook，核验目标目录的实际写权限。 |
| 维护 feishu-memory 技能 | `记忆系统/建设指南.md` 的技能维护与发布章节 |
| 项目接续、排障及汇报 | 项目首页 → 当前证据与约束。跨项目经验查 `开发经验/`，具体故障查 `开发经验/Debug 记录/`。按周查 `组会周报/`，运行日志留在任务回执。 |

启动摘要与入口合计控制在 4000 字符以内，常规单次展开控制在 12000 字符以内；拿到足够决策依据即停止展开，禁止全库扫描读入。

## 写入与维护

完整任务结束或用户要求整理时写入飞书，精读按“收尾”指令执行，“收尾至飞书中”调用 `mirror.py archive-session` 脱敏归档会话至私有云盘，探索过程留在本地。内容按受众三分流组织：**人读正文**采用技术博客/系统设计结构（段首直给结论，保留句间因果/转折连接逻辑，每段 1–2 处 `<b>` 重点锚点，新实验破坏性合并取代过时基线，淘汰路线移入 `历史归档/`）；**共享事实**在 Base、Sheets 或项目首页原表单点维护；**Agent 续接记忆**记录当前有效约束与续接点，仅按[摘要判据](references/learning.md#agent-知识摘要)为极少数大型跨项目专题维护独立摘要。正文直接呈现当前有效事实与结论，严禁防御性免责套话、完整 32/64 位哈希、字节数或跨轮次末尾追加流水账，代码溯源使用 7 位短 commit 链接。

1. **增量/批量富 XML 写回与软硬分级门禁（默认通道）**：修订既有长章节或合并部分基线时，先运行 `python3 scripts/mirror.py dump-section --doc <页面> --heading <标题> --out /tmp/sec.xml` 导出逐行排版的线上富 XML，用 `edit_file` 仅修改变更段落/表格行（新建页或旧结构废弃 `>70%` 时才直接 `write_file` 新建草稿），按需用 `mirror.py lint --xml-file /tmp/sec.xml --doc <页面>` 离线预检，再调用 `write-section`、`upsert-table-row` 或 `batch --spec-file /tmp/ops.json` 写回。写前执行两级门禁：**L0 硬拦截**仅阻断确定性损坏与极端失控（XML 语法错误、基准 `revision_id` 冲突、误毁受保护原生资源、标题下 `≤4` 字截断残句、`>750` 逻辑行极端膨胀、索引格 `>380` 字/`>8` 链接）；**L1 软告警**对免责词、长段缺粗体、普通单元格偏长与 `>420` 逻辑行正常放行写入并输出 `[lint-warn]` 提示；若需针对告警修补 `/tmp/*.xml`，**必须用 `edit_file` 局部改句，严禁整篇重新生成**。
2. **细粒度块操作与巡检**：在含原生画板/嵌入资源的章节内做局部块修补或处理无 ID 列表分段时，按 [读写操作](references/operations.md) 使用 `mirror.py locate` 与 `lark-cli docs +update` 局部写回，刷新后运行 `python3 scripts/mirror.py lint --doc <页面>` 核验无 L0 硬错误（按需加 `--strict` 执行深度文风体检）。
3. **回读、索引联动与无人值守自愈**：写入后检查 `warnings` 并回读核对内容、表格与图示，同步更新所属目录的二级索引页（仅当顶级目录树增减时更新一级索引页）。周期性无人值守维护结合 `mirror.py list-sessions` 与 `mirror.py lint --all` 自动收敛重复轮次、归档旧稿并按 `[lint-warn]` 评估优化（单次自动治理上限 ≤10 页，改前记录基准 `revision_id`，回读异常自动 `+history-revert` 回滚）。
4. **表达与交互**：人读正文保留关键推导与有效反例，讲机制时追踪一次具体执行，交互组件用于定位状态分叉原因，静态表格与统计图用于同维数值比较。共享数据与[跨表引用](references/visualization.md#文档内预览)单处维护，原生资源按块保护。

## 写入范围与确认红线

日常与周期性自动维护在记忆 Wiki 空间内自动完成内容收敛、状态同步、过时材料移入所属 `历史归档/` 及可读性修复；授权会话归档限定写入私有云盘 `Agent Sessions` 目录；外部资料默认只读（见 [外部资源接入](references/external-resources.md)）。以下不可逆或越界操作必须先向用户说明目标与影响并取得确认：

- 永久物理删除无归档备份的文档、文件夹或 Wiki 节点，或跨一级项目移动目录树；
- 修改分享、成员与对外权限设置；
- 交互会话中未经讨论的整篇 `overwrite` 推倒重建；
- 写入知识库与 `Agent Sessions` 之外的位置或扩大外部资料读写范围。
