# Agent 协作

本技能采用**强制派发硬阈值 + 原子协作行为（`B1`–`B6`）与思考强度 + 三模式分发绑定**设计。多 Agent 分工**默认自动启用**：用户未点名模型时派宿主同平台原生 subagent，显式声明跨平台协作（如“用 GPT 开发/审”）时经 `agent-bridge` 调度。完整画像与升档判据见 Wiki《模型能力与任务分配》及《agent-bridge》。

## 强制派发硬阈值（主控留白与下放边界）

- **代码与调测下放红线（`≤2 文件且 ≤100 行`）**：主 Agent 仅亲自执行 `≤2` 个文件、预估改动 `≤100` 行且免多轮编译/测试试错的手术式直修；凡涉及 `≥3` 个文件、`>100` 行代码、新建模块/项目初始化或“编码 + Ruff/单测修错”闭环，主控锁定 `B1`（定接口契约、验收命令与暗卷），实现与调测强制下放 `B3`/`B4`。
- **广度检索与批处理红线（`≥5 文件`）**：1–4 个已知目标文件由主控直读；预计连续检索/读取 `≥5` 个文件、跨目录摸排、批量跑测或长耗时监控强制下放 `B6`，仅回传结构化结论与关键路径行号。
- **大改动消肿红线（`>120 行 diff`）**：写任务 `git diff > 120` 行时，强制派宿主原生 `B5` 子 Agent 去防御性消肿、运行 `ruff` 并独立复跑明暗双卷（`≤120` 行由主控直审）。
- **按产物载体精细路由（散文叙事 vs 结构化富工具载体）**：
  - **散文叙事与科学图谱主权（`B1` 主控独占）**：对外用户沟通、飞书 Docx 技术博客/系统长文/实验正文/周报/导读定稿、学术论文措辞及复杂科研论文图表/实验曲线判读（VIALS-AA 优势区），在跨平台混用中由 **AGY 主会话（默认 Gemini 4 Carbon，可选 Neon）100% 独占**。
  - **结构化富工具产物专项下放（`B3` / `B3-Artifact`）**：当任务涉及重度工具闭环与严格 Schema/DOM 构建——包括**复杂飞书 Sheets 多表公式建模与原生统计图、离线单文件 HTML5 状态机交互组件（含 UI 草图转前端）、飞书 Slides 元素级复杂 XML 排版、L2 DSL/SVG 原生画板**以及底层 CUDA/系统核心编码时，跨平台模式支持经 `agent-bridge` 派发 `gpt-6.3-astra` 闭环构建。
  - **防幻觉双护栏（输入真值冻结 + 输出确定性验真）**：针对 `gpt-6.3-astra` 存在 5%–6% 引用编造与过度确信脑补倾向，派活时必须在 `/tmp/task-*.md` **冻结传入已核实的原始 CSV/JSON/实验真值与页面核心结论**（严禁让其凭记忆填补实验数字或文献 DOI）；交付后 Sheets 必跑 `sheets +formula-verify` 校验零公式错误，Docx 配套正文仍由 Carbon / Neon 定稿合入。

## 原子行为与多平台路由速查

| 原子行为 | 默认 Effort（`+1` 升档） | Antigravity 纯原生（显式枚举） | Codex 纯原生 | 跨平台混用（AGY 显式点名 GPT） | Claude Code |
| --- | --- | --- | --- | --- | --- |
| **`B1` 规划与可读定稿** | 主会话档位（高代价不可逆决策按需升档） | **默认主会话 `Gemini Carbon`**（日常 `Medium` / 重度推导 `High`；高速轻规划可选 `Neon`） | 主会话 `gpt-6.3-astra`（定时任务默认 `high`，交互沿用用户档位） | **AGY 主会话 Carbon（默认）/ Neon**（独占对外表达、终审合入与飞书写回） | `opus` / `sonnet` |
| **`B2` 盲出方案 / 漏洞挑刺** | `high`（命中高复杂度信号升 `xhigh`；≤2 轮） | 原生 `self` **`Gemini Neon (High)`**（异构盲审，升档 `Gemini Neon (XHigh)`；主控为 Neon 时互派 `Gemini Carbon (High)`） | 原生 subagent `gpt-6.3-astra` (`fork_turns=none`) | `agent-bridge` -> Codex `gpt-6.3-astra` (`-s read-only`) | `opus` |
| **`B3` 核心攻坚与富工具产物** | `high`（仅首轮未过且收敛至 1–2 函数 `resume` 升 `xhigh`） | 原生 `self` **`Gemini Neon (High)`**（升档 `Gemini Neon (XHigh)`；跨论文理论建模派 `Gemini Carbon (High)`；常规单文件 HTML5 定制组件走 `widget-shell.html` 快路径派 **`Gemini Helium (High)`**） | 原生 subagent `gpt-6.3-astra` (`high`) | `agent-bridge` (`--new-worktree`) -> Codex `gpt-6.3-astra`（核心代码 + 冻结真值下的复杂 Sheets/HTML5/Slides XML 构建） | `opus` |
| **`B4` 常规编码 / 画板** | `medium`（多状态联动/跨进程清理升 `high`） | 原生 `self` / `browser` **`Gemini Helium (Medium)`**（L1 数据注入 `trace-waterfall.html` 直派 `Helium (Medium)`；L2 定制交互/联动升 `Gemini Helium (High)`） | 原生 subagent `gpt-6.1-terra` (`medium`) | worktree 内由 B3 的 Astra 派 `terra`；独立周边/浏览器/L2 画板及常规 HTML5 快路径派 AGY 原生 **`Gemini Helium (Medium/High)`** | `sonnet` |
| **`B5` 代码消肿与独立验收** | `medium`（不升档；契约冲突交回主控） | 原生 `self` **`Gemini Helium (Medium)`**（121–400 行常规）/ **`Gemini Neon (Medium)`**（>400 行或跨模块契约敏感） | 原生 subagent `gpt-6.1-terra` (`medium`) | **AGY 原生 `self`** **`Gemini Helium (Medium)`**（常规）/ **`Gemini Neon (Medium)`**（>400 行或跨模块契约敏感）进 worktree 消肿复跑 | `sonnet` |
| **`B6` 批处理与大检索** | 锁死 `low`（永不升档） | 原生 `research` / `self` **`Gemini Helium (Low)`**（512K 窗口）；极简确定性监控可选 `flash_lite` | 原生 subagent `gpt-6-luna` (`low`) | 大检索派 AGY 原生 `research` **`Gemini Helium (Low)`**；跑测调 `luna` 或 `agent-bridge batch-run` | `haiku` |

- **控制接口、平台例外与封顶红线**：Antigravity `invoke_subagent` 强制显式传入 `Model: "Gemini Carbon (Low|Medium|High)" | "Gemini Neon (Low|Medium|High|XHigh)" | "Gemini Helium (Low|Medium|High|XHigh)"`（Carbon 无 `XHigh` 档），禁用模糊 `inherit | pro | flash`（防同源盲审与 `flash` 滞后路由旧 Hydrogen）；仅在宿主不支持显式枚举的 4 类边界保留原接口——① 极简确定性 `B6` 的 `flash_lite`、② `run_workflow` 脚本 `agent(model=...)` 与自定义 `.md` Agent 静态 YAML `model:` 字段（仅支持 `inherit | pro | flash | flash_lite`）、③ 固定绑定 Nano Banana 2 的 `image-generator`、④ Enterprise 账号硬锁定的 `Orchestrator`。Codex 与 Claude CLI 按上表显式指定思考强度；**`max` 与 `ultra` 严禁自动调用**，须经用户显式授权（桥接需传 `--user-approved-max`）。
- **三项 `+1` 升档信号**：① 多线程/多进程锁序、分布式死锁或 CUDA Stream/Event/Graph 同步生命周期；② LP/调度最优性、显存对齐指针算术或 FP8/NVFP4 量化误差传播不变量；③ 基线档首轮实测未过且已排除语法/环境问题。

## 模型升级、定时任务与无人值守维护

- 模型评测、任务迁移和回退前读取 Wiki《模型评测与升级规范》，以《模型能力与任务分配》为当前分工依据，禁止 Agent 未经中文技术长文盲测验收自行修改规范放宽写库权限。
- **定时任务观察期与软硬分级门禁**：现行定时任务（工作日每日论文导读、每周一 00:00 组会周报与月度知识库自愈）暂维持既有调度器观察运行；所有飞书写回走 `lark_mem.py` 接受 **L0 安全硬拦截**（阻断资源误毁、语法/版本冲突与 >750 逻辑行或胖单元格恶化）与 **L1 文风软告警**（`[lint-warn]` 提示免责词、缺粗体长段与篇幅偏长而不中断正常交付）。
- **无人值守自动优化边界**：周期性维护通过 `lark_mem.py list-sessions`、Wiki `manifest.json` 变更与 Git 记录聚合自然周增量，自动完成周报成文、项目状态表与二级索引同步、过时实验轮次破坏性合并、旧稿归入 `历史归档/` 及月末 `lark_mem.py lint --all` 自动消肿（单次自动治理上限 ≤10 页，改前记录基准 `revision_id`，回读异常立即调用 `+history-revert` 回滚）。

## 交付、并行与飞书写回

1. **定稿与验收**。主控对外定稿并核实来源、假设与适用条件。独立审查给出具体触发条件，编码按《代码规范》处理异常和兼容性。超过 120 行 diff 时由宿主原生 B5 独立复跑。跨平台执行者将结果交还主控，沿用原有写回边界。
2. **两层混合并行、零轮询与单窗口提权**：跨模块正交任务按 `1 任务 = 1 独立 git worktree = 1 桥接进程` 异步扇出（全局活跃 ≤3 路，失败冷却 300 s，`AGENT_BRIDGE_ACTIVE=1` 阻断跨平台回环）。Antigravity 与 Claude Code 发起后台任务后**直接推进独立工作或结束回合等待反应式唤醒**，Codex 使用 `wait_agent({timeout_ms: 60000})` 静默续等，严禁轮询。桥接调用禁 `--dangerously-bypass*`，锁死 `-s read-only | workspace-write`；确需越界操作时按契约输出 `[NEEDS_APPROVAL]` 退出并保留 `session_id`，由主控在唯一主窗口请示用户后 `resume` 续跑。
3. **显式上下文传递、禁读工具源码与 XML/HTML5 增量修补纪律**：派发子 Agent 时显式传递目标、改动白名单、验收命令、`feishu-memory` 已启用状态、本地缓存文档路径及 `references/operations.md` 速查路径（跨平台用 `/tmp/task-*.md` 指针传参，过程日志落盘 `/tmp`）；**凡非研发 `feishu-memory` 仓库本身的子任务，必须在 Brief 中禁止读取 `feishu_memory/` 与 `scripts/lark_mem.py` 等源码文件**（XML 离线校验调 `lark_mem.py lint --xml-file`，契约查看调 `lark_mem.py <command> --help` 或 `lark_mem.py schema`，HTML5 四态验收统一调 `scripts/html5_check.py --browser --grid-out`，严禁子 Agent 手写临时浏览器探测脚本或把成批巡检图片塞入主会话）。所有 `/tmp/*.xml` 与 `/tmp/*.html` 草稿首次创建直调 `write_file`（禁用 Shell `cat << 'EOF'`，HTML5 `<100 KB` 免压体积），后续一切修错或微调**强制使用 `edit_file` 局部替换，严禁 `write_file(Overwrite=True)` 整篇重吐**。不同飞书页面支持多会话并发，同一本地文件或同一飞书页面保持单一写入者；所有飞书草稿与中间资源统一放在系统临时目录。
