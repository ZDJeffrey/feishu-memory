# Agent 协作

本页记录各宿主原生子 Agent 的调用控制接口与通用协作纪律；角色分工策略、模型选型与跨平台桥接参数统一收敛至各自单一来源，避免多处漂移。

## 策略单一来源

- **分工与模型策略**：按上下文收益的自主分工判据、`B1`–`B6` 原子行为与思考强度、防幻觉输入真值冻结、模型评测换代与周期任务边界均以 Wiki `Agent 记忆/模型能力与任务分配.md` 与 `Agent 记忆/模型评测与升级规范.md` 为准。
- **跨平台桥接参数**：用户显式点名跨平台协作时，CLI 参数、默认原地工作区、按需 `--fork --worktree` 隔离及活跃写者自动分叉一律以 `agent-bridge` 技能 `SKILL.md` 为准。

## 宿主原生子 Agent 接口差异

- **Antigravity（Gemini 主会话）**：调用 `invoke_subagent` 时显式传 `Gemini Carbon (Low|Medium|High)`、`Gemini Neon (Low|Medium|High|XHigh)` 或 `Gemini Helium (Low|Medium|High|XHigh)`（Carbon 无 `XHigh` 档），避免使用模糊的 `pro`/`flash`。仅在以下边界保留原接口：`run_workflow` 脚本的 `agent(model=...)`、静态 `.md` Agent YAML 的 `model:` 字段、固定绑定模型的 `image-generator`、Enterprise 账号锁定的 `Orchestrator`，以及极简确定性 `B6` 监控的 `flash_lite`。
- **Antigravity（Claude 主会话回退）**：当主会话切至 Claude 时，`invoke_subagent` 仅暴露四档别名（实测 `inherit` → 当前 Claude、`pro` → `Gemini Helium (XHigh)`、`flash` → 旧 `Hydrogen (High)` 已停用、`flash_lite` → `3.5 Flash-Lite`）：`B2`/`B3` 用 `inherit`（需异构视角时用 `pro` 或经 `agent-bridge` 派 `astra`），`B4`/`B5` 用 `pro`，`B6` 简单监控用 `flash_lite`、大检索用 `pro`，不使用 `flash`。
- **Codex / Claude Code**：Codex 内后台等待使用 `wait_agent({timeout_ms: 60000})`；Claude Code 对应 `opus` / `sonnet` / `haiku` 档位。所有平台的 `max` 与 `ultra` 档须经用户显式授权后调用。

## 派发传递、零轮询与契约优先

1. **显式上下文传递**：派发子 Agent 时在任务说明中明确目标、修改范围、验收命令、`feishu-memory` 已启用状态与相关本地缓存路径；跨平台长指令与过程日志统一落在系统临时目录（如 `/tmp`）。
2. **异步推进与零轮询**：Antigravity 与 Claude Code 发起后台子任务后直接推进独立工作或结束回合等待反应式唤醒，Codex 用 `wait_agent({timeout_ms: 60000})` 静默续等，不轮询查询状态。
3. **契约优先与局部修补**：调用 `lark_mem.py` 与校验脚本优先查 [读写操作](operations.md)、`lark_mem.py schema`、`--help` 与 `--dry-run`，未覆盖的边缘行为允许定向查阅对应源码。草稿 `/tmp/*.xml` 与 `/tmp/*.html` 首稿写盘后使用 `edit_file` 局部修补；HTML5 与白板验收复用 `html5_check.py` / `wb_check.py` 定量回执，子 Agent 返回同 `sha256` `PASS` 回执时主控直接采信。
4. **单写入者与主控定稿**：同一本地文件或同一飞书页面保持单一写入者，不同飞书页面可并发处理；子 Agent 完成实现或检视后交由主控核验并执行最终对外定稿与飞书写回。
