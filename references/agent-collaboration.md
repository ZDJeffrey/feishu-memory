# Agent 协作

本技能采用**逻辑角色层 + 运行器路由层**分离设计。日常飞书同步与局部读写均由主 Agent 直接调用 `mirror.py` 与 `lark-cli` 完成，主 Agent 100% 负责正文叙述、表格结构与 Mermaid 逻辑的定稿，不将文档正文撰写下放给轻量级子 Agent。完整选型原则见 Wiki 中的《模型能力与任务分配》。

## 三平台路由速查

| 逻辑角色 | Antigravity / Gemini 路由 | Codex / GPT 路由 | Claude Code 路由 |
| --- | --- | --- | --- |
| **主 Agent（规划/正文写作/重构/验收/日常 CLI）** | Gemini 4 Neon（日常主力） / Gemini 4 Carbon（高难深度攻关） | `gpt-6-astra` | `opus`（深度攻关与高质量写作） / `sonnet`（日常主力） |
| **执行者（常规编程/环境/大规模调研/L2 画板渲染/浏览器）** | `flash`（Gemini 4 Hydrogen）；浏览器用 `browser`（`flash`），只读调研用 `research` | `gpt-6.1-terra`（`medium`/`high`）；复杂升级 `gpt-6.1-sol` | `sonnet` |
| **批处理执行者（批量测试/命令监控/纯机械提取与搬运）** | `flash_lite`（Gemini 3.5 Flash-Lite）；需主模型推理深度时再显式用 `inherit` | `gpt-6.1-luna`（`low`/`medium`） | `haiku` |
| **异步等待机制** | 原生反应式唤醒（发起异步任务后结束回合等待通知，不轮询） | `wait_agent({timeout_ms: 60000})` 超时续接，不额外轮询 | 原生后台任务/Subagent 完成通知唤醒，不轮询 |

## 飞书文档分工与派发边界

1. **零质量折损写作红线**：主 Agent 独占所有文档正文措辞、信息提炼、表格列宽与结构设计以及 Mermaid 图结构定稿，优先用 `mirror.py write-section` 或 `mirror.py upsert-table-row` 单步写回；仅在复杂 L2 DSL/SVG 画板多轮布局渲染校验（`whiteboard-cli --check` 循环）或纯机械节点移动/批量照搬已定稿 XML 时才派发轻量执行者，且子 Agent 不得改写主 Agent 已定稿的正文文字。
2. **显式上下文传递**：派发子 Agent 时显式传递任务目标、修改范围、验收标准、`feishu-memory` 已启用状态及需要读取的规范路径；子 Agent 复用父会话已同步的本地缓存目录，不重复执行全库同步。
3. **并发与临时目录纪律**：不同页面支持多会话并发（`mirror.py` 内置非阻塞锁与 `manifest.json` 增量合并），但同一本地文件或同一飞书页面保持单一写入者；飞书草稿与中间资源统一放在系统临时目录。
