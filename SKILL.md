---
name: feishu-memory
description: 通过飞书 CLI 为具有本地工具的 Agent 提供远程记忆。首次调用按需安装、配置并连接记忆空间，随后按需同步上下文并在收尾时更新。仅在用户于当前会话显式引入 feishu-memory 时使用；任务类型本身不触发。
---

# Feishu Memory

飞书 Wiki 保存远程记忆与项目知识，本机配置只保存 CLI profile 与 Wiki 入口，认证凭据由 `lark-cli` 管理。主 Agent 直接调用 `mirror.py` 与 `lark-cli` 完成同步、按需检索与原子富 XML 写回，100% 掌控正文措辞、表格结构与 Mermaid 逻辑（轻量级子 Agent 仅承接复杂 L2 DSL/SVG 画板多轮布局校验或纯机械节点搬运，不代写正文）；工程编码与广度检索按强制下放阈值自动派发子 Agent（主控直改代码限 `≤2 文件且 ≤100 行`，超出或 `≥5 文件` 检索默认派同平台原生 subagent，显式声明跨平台时经 `agent-bridge` 混用）。

仅当用户在当前会话显式引入本技能（点选、@ 引用、`$feishu-memory`、`/feishu-memory` 或明确要求）时启用，并持续至用户停用；子 Agent 仅继承父任务显式传递的启用状态。`install.py` 默认通过符号链接共享单份 Git 仓库并注册 Fail-Open 上下文压缩唤醒 Hook，不修改 `AGENTS.md`、`CLAUDE.md` 或 `codex.md`。

所有飞书草稿、下载资源和中间文件统一落在系统临时目录（如 `/tmp`），绝不写入项目目录；调用 `docs +script --command init-draft` 前显式将命令工作目录设为系统临时目录。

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
| 知识学习、论文共读、收尾与 Agent 摘要 | 读[学习与知识归纳](references/learning.md)。普通学习按问题推进，精读一篇一会话，按原文章节读图，明确说“收尾”后才写回精读进展。 |
| 机制讲解、执行推演、自测 | 主动用可编辑画板呈现状态、数据流与依赖，多轨时间线解释等待。改变执行过程才能看清差异时用 [HTML5](references/html5.md) 逐步重放。数值比较、查阈值和排序用表格或统计图。 |
| 实验对比、图表、看板、文档内预览 | 先读 [图表绘制与交互表达](references/visualization.md)，再按需读 Wiki《图表绘制与交互表达规范》及项目指标定义。共享计算优先 Sheets，静态关系图优先 Mermaid，正文注明联动、快照或教学模型。 |
| 多 Agent 分工与跨平台桥接 | `Agent 记忆/模型能力与任务分配.md` 与 [Agent 协作](references/agent-collaboration.md)；显式跨平台点名时配合 `agent-bridge`（知识库 `agent-bridge.md`） |
| 模型评测、定时任务选型与换代 | 读 Wiki《模型评测与升级规范》与《模型能力与任务分配》。区分原生与桥接调用，仅变更指定角色，按[Agent 协作](references/agent-collaboration.md#模型升级与定时任务)核对正式执行和对照运行。 |
| 迁移已安装的技能源码 | 读 [迁移说明](README.md#迁移已安装的-git-源目录)，先预检已有软链和 Hook，核验目标目录的实际写权限。 |
| 维护 feishu-memory 技能 | `记忆系统/建设指南.md` 的技能维护与发布章节 |
| 项目接续、排障及汇报 | 项目首页 → 当前证据与约束。跨项目经验查 `开发经验/`，具体故障查 `开发经验/Debug 记录/`。按周查 `组会周报/`，运行日志留在任务回执。 |

启动摘要与入口合计控制在 4000 字符以内，常规单次展开控制在 12000 字符以内；拿到足够决策依据即停止展开，禁止全库扫描读入。

## 写入与维护

完整任务结束或用户要求整理时写入飞书，精读按“收尾”指令执行，探索过程留在本地。知识正文保留能独立重建理解的推理与示例，Agent 记忆记录当前约束、依据和续接点，共享事实按稳定标识维护一处。普通主题用索引定位，按[摘要判据](references/learning.md#agent-知识摘要)维护少数复杂专题。正文直接呈现当前有效事实与结论，不写入完整 32/64 位哈希、字节数或操作过程流水账，代码溯源使用 7 位短 commit 链接。

1. **单步富 XML 写回（推荐）**：主 Agent 编写完整富格式 DocxXML 后，优先调用 `python3 scripts/mirror.py write-section --doc <页面> --heading <标题> --xml-file /tmp/sec.xml`（自动完成基准 `revision_id` 校验、`<whiteboard type="mermaid">` 临时 `.mmd` 抽离、原生资源保护与单页缓存刷新）；更新索引表或状态表行时直接调用 `python3 scripts/mirror.py upsert-table-row`，完整保留原表 `<colgroup>` 列宽与单元格属性。两命令默认比对本地缓存基准版本，支持 `--revision-id REV` 指定预期远端基准或 `--force-latest` 直接基于远端最新版本写入。
2. **细粒度块操作**：需要插入锚点、行内替换或处理无 ID 列表分段时，按 [读写操作](references/operations.md) 使用 `mirror.py locate` 与 `lark-cli docs +update` 局部写回。有索引表或状态表的页面必须直接增改表格行，禁止表外追加；日常更新允许直接重写、合并同主题章节并清理过期内容。流程图、依赖图、时序图与简明架构图默认优先使用 `<whiteboard type="mermaid">`。
3. **回读与索引联动**：写入后检查 `warnings` 并回读核对内容、表格与图示（使用原生 `docs +update` 时手动执行 `mirror.py pull --doc <页面>` 刷新单页缓存）；同步更新所属目录的二级索引页（仅当目录树增减时更新一级索引页）。改坏时用 `+history-list` 与 `+history-revert` 回滚。
4. **表达与交互**。用户正文保留推导与反例，Agent 续接只提取可检索的条件、证据和待核问题。讲机制时追踪一次具体执行，交互应让读者定位状态变化的原因。注明假设、结论与来源，区分本地测试、飞书回读与客户端验证。共享数据与[跨表引用](references/visualization.md#文档内预览)单独维护，原生资源按块保护。

## 写入范围与确认红线

写入严格限定在记忆 Wiki 空间内；外部资料默认只读（见 [外部资源接入](references/external-resources.md)）。以下操作必须先向用户说明目标与影响并取得确认：

- 删除或移动文档、文件夹、Wiki 节点；
- 修改分享、成员与权限设置；
- 整篇 `overwrite` 或跨多章大幅推倒重建；
- 写入知识库之外的位置或扩大外部资料读写范围。
