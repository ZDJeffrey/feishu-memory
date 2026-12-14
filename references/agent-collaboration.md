# Agent 协作

本技能采用**强制派发硬阈值 + 原子协作行为（`B1`–`B6`）与思考强度 + 三模式分发绑定**设计。多 Agent 分工**默认自动启用**：用户未点名模型时派宿主同平台原生 subagent，显式声明跨平台协作（如“用 GPT 开发/审”）时经 `agent-bridge` 调度。完整画像与升档判据见 Wiki《模型能力与任务分配》及《agent-bridge》。

## 强制派发硬阈值（主控留白与下放边界）

- **代码与调测下放红线（`≤2 文件且 ≤100 行`）**：主 Agent 仅亲自执行 `≤2` 个文件、预估改动 `≤100` 行且免多轮编译/测试试错的手术式直修；凡涉及 `≥3` 个文件、`>100` 行代码、新建模块/项目初始化或“编码 + Ruff/单测修错”闭环，主控锁定 `B1`（定接口契约、验收命令与暗卷），实现与调测强制下放 `B3`/`B4`。
- **广度检索与批处理红线（`≥5 文件`）**：1–4 个已知目标文件由主控直读；预计连续检索/读取 `≥5` 个文件、跨目录摸排、批量跑测或长耗时监控强制下放 `B6`，仅回传结构化结论与关键路径行号。
- **大改动消肿红线（`>120 行 diff`）**：写任务 `git diff > 120` 行时，强制派宿主原生 `B5` 子 Agent 去防御性消肿、运行 `ruff` 并独立复跑明暗双卷（`≤120` 行由主控直审）。
- **正文主权例外（严禁下放）**：飞书文档正文、学术论文措辞、表格结构与 Mermaid 图逻辑由主控 `B1` 100% 独占定稿与写回，不受上述文件数与行数阈值约束；轻量执行者仅限承接复杂 L2 DSL/SVG 画板多轮布局校验（`whiteboard-cli --check` 循环）或纯机械节点搬运，不得改写已定稿正文。

## 原子行为与多平台路由速查

| 原子行为 | 默认 Effort（`+1` 升档） | Antigravity 纯原生 | Codex 纯原生 | 跨平台混用（AGY 显式点名 GPT） | Claude Code |
| --- | --- | --- | --- | --- | --- |
| **`B1` 规划与可读定稿** | 主会话档位（高代价不可逆决策按需升档） | 主会话 Gemini 4 Carbon / Neon | 主会话 `gpt-6.3-astra`（定时任务默认 `high`，交互沿用用户档位） | **AGY 主会话 Carbon / Neon**（独占对外表达、终审合入与飞书写回） | `opus` / `sonnet` |
| **`B2` 盲出方案 / 漏洞挑刺** | `high`（命中高复杂度信号升 `xhigh`；≤2 轮） | 原生 `self` (`pro` / `inherit`) | 原生 subagent `gpt-6.3-astra` (`fork_turns=none`) | `agent-bridge` -> Codex `gpt-6.3-astra` (`-s read-only`) | `opus` |
| **`B3` 核心模块攻坚** | `high`（仅首轮未过且收敛至 1–2 函数 `resume` 升 `xhigh`） | 原生 `self` (`pro` / `inherit`) | 原生 subagent `gpt-6.3-astra` (`high`) | `agent-bridge` (`--new-worktree`) -> Codex `gpt-6.3-astra`（内部可调 `terra`/`luna`） | `opus` |
| **`B4` 常规编码 / 画板** | `medium`（多状态联动/跨进程清理升 `high`） | 原生 `self` / `browser` (`flash`) | 原生 subagent `gpt-6.1-terra` (`medium`) | worktree 内由 B3 的 Astra 派 `terra`；独立周边/浏览器/L2 画板派 AGY 原生 `flash` | `sonnet` |
| **`B5` 代码消肿与独立验收** | `medium`（不升档；契约冲突交回主控） | 原生 `self` (`inherit`[Neon] / `pro`) | 原生 subagent `gpt-6.1-terra` (`medium`) | **AGY 原生 `self`** (`inherit`[Neon] / `pro` / `flash`) 进 worktree 消肿复跑 | `sonnet` |
| **`B6` 批处理与大检索** | 锁死 `low`（永不升档） | 原生 `research` (`flash`) / `flash_lite` | 原生 subagent `gpt-6-luna` (`low`) | 大检索派 AGY 原生 `research` (`flash`)；跑测调 `luna` 或 `agent-bridge batch-run` | `haiku` |

- **控制接口与封顶红线**：Antigravity `invoke_subagent` 仅接受 `Model: inherit | pro | flash | flash_lite`；Codex 与 Claude CLI 按上表显式指定思考强度。**`max` 与 `ultra` 严禁自动调用**，须经用户显式授权（桥接需传 `--user-approved-max`）。
- **三项 `+1` 升档信号**：① 多线程/多进程锁序、分布式死锁或 CUDA Stream/Event/Graph 同步生命周期；② LP/调度最优性、显存对齐指针算术或 FP8/NVFP4 量化误差传播不变量；③ 基线档首轮实测未过且已排除语法/环境问题。

## 模型升级与定时任务

- 模型评测、任务迁移和回退前读取 Wiki《模型评测与升级规范》。以《模型能力与任务分配》为当前分工依据，换代时只调整目标平台与角色。在 Codex 原生模式中分别验证 B1、B2、B3，混用时检查桥接的 `blind-plan`、`review`、`core-implement` 及旧会话 `resume`。主控、验收和工具权限沿用宿主分工。
- 自动执行时用受版本管理的任务配置显式指定模型与思考强度，核对执行环境与改派记录。为论文推荐做对照时冻结候选集、截止时间、可读原文、偏好与反馈，候选模型仅在隔离区生成比较稿。正式写入和推送只由现役任务完成。
- 周度维护检查可用型号与档位。只在有明确候选或回归问题时组织对照，记录开销、质量、失败案例与适用角色。用户已指定的换代按其范围执行，其他替换提交用户确认。新任务和自动回退只用现役型号，存档中的旧型号仅用于追溯。

## 交付、并行与飞书写回

1. **定稿与验收**。主控对外定稿并核实来源、假设与适用条件。独立审查给出具体触发条件，编码按《代码规范》处理异常和兼容性。超过 120 行 diff 时由宿主原生 B5 独立复跑。跨平台执行者将结果交还主控，沿用原有写回边界。
2. **两层混合并行、零轮询与单窗口提权**：跨模块正交任务按 `1 任务 = 1 独立 git worktree = 1 桥接进程` 异步扇出（全局活跃 ≤3 路，失败冷却 300 s，`AGENT_BRIDGE_ACTIVE=1` 阻断跨平台回环）。Antigravity 与 Claude Code 发起后台任务后**直接推进独立工作或结束回合等待反应式唤醒**，Codex 使用 `wait_agent({timeout_ms: 60000})` 静默续等，严禁轮询。桥接调用禁 `--dangerously-bypass*`，锁死 `-s read-only | workspace-write`；确需越界操作时按契约输出 `[NEEDS_APPROVAL]` 退出并保留 `session_id`，由主控在唯一主窗口请示用户后 `resume` 续跑。
3. **显式上下文传递与并发纪律**：派发子 Agent 时显式传递目标、改动白名单、验收命令、`feishu-memory` 已启用状态及本地缓存文档路径（跨平台用 `/tmp/task-*.md` 指针传参，过程日志落盘 `/tmp`）；子 Agent 复用父会话本地缓存，不重复全库同步。不同飞书页面支持多会话并发，同一本地文件或同一飞书页面保持单一写入者；所有飞书草稿与中间资源统一放在系统临时目录。
