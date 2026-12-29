---
name: feishu-memory
description: 通过飞书 CLI 为具有本地工具的 Agent 提供远程记忆。首次调用按需安装、配置并连接记忆空间，随后按需同步上下文并在收尾时更新。仅在用户于当前会话显式引入 feishu-memory 时使用；任务类型本身不触发。
---

# Feishu Memory

飞书 Wiki 保存远程记忆与项目知识，本机仅存 CLI profile 与 Wiki 入口，认证凭据由 `lark-cli` 管理。主 Agent 经 `lark_mem.py` 与公开 `lark-cli` 完成同步、按需检索与富 XML 写回；编码、检索与跨平台分工按上下文收益自主裁决，遵循 `Agent 记忆/模型能力与任务分配.md` 与 [Agent 协作](references/agent-collaboration.md)。

仅在用户于当前会话显式引入本技能时启用，子 Agent 仅继承父任务显式传递的启用状态。`install.py` 默认软链共享单份 Git 仓库，注册 Fail-Open 压缩唤醒 Hook 及 `~/.codex/rules/feishu-memory.rules`（`self-update` 设为确认），不修改 `AGENTS.md`、`CLAUDE.md` 或 `codex.md`。

**执行与契约纪律**：
1. 飞书草稿、下载资源与中间文件一律落系统临时目录（如 `/tmp`）；`docs +script --command init-draft` 先切至 `/tmp`。
2. 契约优先自闭环：优先查 [读写操作](references/operations.md)、`lark_mem.py schema`、`<cmd> --help` 与 `--dry-run`，未覆盖的边缘行为允许定向查阅源码（详细 CLI/XML/Codex 免重定向技巧见 [读写操作](references/operations.md)）。
3. 多处写回用 `lark_mem.py batch` 归并；仓库自更新用独立子命令 `lark_mem.py self-update`（已从日常 `sync` 剥离）。

## 首次调用

1. 检查 `lark-cli` 与 `~/.config/feishu-memory/config.json`（`FEISHU_MEMORY_CONFIG` 可覆盖）；缺失时读 [首次配置](references/setup.md)。
2. 未绑定应用时向用户获取 App ID，提供隐藏输入 App Secret 的终端命令并引导浏览器授权。
3. 按“知识与协作入口”连接或按 [Wiki 分层入口](references/wiki-navigation.md) 新建并验证；令牌过期按 `lark-shared` 重授权。

## 启动与按需读取

1. **同步与寻址**：运行 `python3 scripts/lark_mem.py sync` 同步目录元数据、核心规范页与 `TREE.md` 并提示 CLI 版本；离线定位 `docs/` 缓存路径用 `lark_mem.py resolve <查询...>`。
2. **最小启动**：读核心摘要（`docs/知识与协作入口/核心协作准则 · 摘要.md`）与一级入口（`docs/知识与协作入口.md`）；查全库用 `TREE.md`。
3. **按需展开**：已知页用 `pull --doc <页面>`（命中 `manifest.json` 免全树扫描），整子树用 `pull --scope <目录>`，再以 `rg` 检索。
4. **压缩重装**：收到 `[feishu-memory 压缩恢复]` 提示时，仅重读《核心协作准则 · 摘要.md》与当前阶段仍需遵循的规范文档（已结束阶段的旧规范不再重读）。

| 任务或动作 | 按需读取范围 |
| --- | --- |
| 编码、重构、项目初始化 | `docs/知识与协作入口/Agent 记忆/代码规范.md`（已含核心机制验收与防作弊） |
| git commit / 协作偏好 | `docs/知识与协作入口/Agent 记忆/个人偏好档案.md` |
| 环境或 GPU 工作 | `docs/知识与协作入口/Agent 记忆/个人偏好档案.md` + `开发机与运行环境/` 对应档案 |
| 文档、Guide 与论文写作 | 先按 `Agent 记忆/写作总则.md` 文风矩阵分流：**面向其他用户的 Guide 单读 `Agent 记忆/Guide 写作规范.md`**；对内目录与存储边界查 `Agent 记忆/文档组织.md`；系统论文读 `Agent 记忆/论文写作规范.md` |
| 知识学习、论文共读、收尾与会话归档 | [学习与知识归纳](references/learning.md) 与 `Agent 记忆/会话记忆读写协议.md` |
| 实验对比、图表、画板、HTML5 交互 | [图表绘制与交互表达](references/visualization.md)、[HTML5](references/html5.md) 与 `Agent 记忆/图表绘制与交互表达规范.md` |
| 多 Agent 分工、模型评测与跨平台桥接 | `Agent 记忆/模型能力与任务分配.md`、`Agent 记忆/模型评测与升级规范.md`、[Agent 协作](references/agent-collaboration.md)；跨平台点名配合 `agent-bridge` |
| 周期任务与记忆库审查 | `Agent 记忆/定时任务.md` 与 `记忆系统/记忆库定期审查.md` |
| 维护或迁移 feishu-memory 技能 | `记忆系统/建设指南.md` 与 [迁移说明](README.md#迁移已安装的-git-源目录) |
| 项目接续、排障及汇报 | 项目首页顶部状态表；跨项目排障查 `开发经验/Debug 记录/`，周报查 `组会周报/` |

启动仅读取核心摘要与一级入口，随后按当前任务相关性定向拉取规范页与目标子树，拿到足够决策与事实依据即停止展开，不跨无关项目读取。

## 写入与维护

完整任务结束或用户要求整理时写回，精读按“收尾”触发，“收尾至飞书中”调 `lark_mem.py archive-session` 脱敏归档至私有云盘 `Agent Sessions`，探索过程留本地。文体分流、破坏性合并与收敛规则见 `Agent 记忆/写作总则.md` 与 `Agent 记忆/会话记忆读写协议.md`。

1. **写回与门禁**：`dump-section`、`write-section`、`upsert-table-row`、`batch`、细粒度 `locate`/`docs +update` 及 L0/L1 分级门禁见 [读写操作](references/operations.md) 与 `lark_mem.py schema`。
2. **回读与索引**：写入后核查 `warnings` 并回读正文、表格与图示，同步更新所属目录二级索引（仅顶级目录增减时更新一级索引）；回读异常立即停止后续写入并按 [读写操作](references/operations.md) 核对历史版本恢复。
3. **图表与交互**：共享计算用 Sheets，关系图用 Mermaid，动态状态分叉与验收见 [图表绘制与交互表达](references/visualization.md) 与 [HTML5](references/html5.md)。

## 写入范围与确认红线

日常与周期维护在记忆 Wiki 内完成收敛、状态同步与过时材料归档；授权会话归档限定私有云盘 `Agent Sessions`；外部资料默认只读（见 [外部资源接入](references/external-resources.md)）。`lark_mem.py raw` 已内置物理删除与权限变更黑名单拦截，确需执行以下高危操作时须先说明目标与影响、取得用户确认后直调 `lark-cli`：

- 永久物理删除无归档备份的文档、文件夹或 Wiki 节点，或跨一级项目移动目录树；
- 修改分享、成员与对外权限设置；
- 交互会话中未经讨论的整篇 `overwrite` 推倒重建；
- 写入知识库与 `Agent Sessions` 之外的位置或扩大外部资料读写范围。
