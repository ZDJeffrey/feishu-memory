# HTML5 交互设计

先说明操作会改变哪一步，读者将看到哪个中间状态，为什么结果随之变化。优先画出依赖、布局与时间线。需要暂停、回退或对照执行路径时加入交互。查阅固定数值、应用阈值、切换消融列或排序用表格或统计图。长期保留按[学习与知识归纳](learning.md)判断。

## 选择交互

| 读者的疑问 | 交互与模板 | 交付时的判断依据 |
| --- | --- | --- |
| 此刻谁在等待，为什么不能提前？ | [双轨时间线](../assets/pipeline.html) 提供播放、逐事件前进、回退和拖动。标明当前资源、依赖条件和下一事件 | 同一时钟对齐基线与方案。拖到任意时刻与从头播放到那里应得到同一状态。区分测量时间、模型时间和播放速度 |
| 同一地址什么时候可以复用？ | [共享池的最后一次读取](../assets/pool-lifetime.html) 对照提前覆盖、先读再写、先保留副本 | 图执行顺序相同，逐事件检查地址里的值、谁仍需要它和消费者读到了什么。标明串行假设与并发风险。 |
| 切换模型会改变哪些地址的归属？ | [固定物理池与前缀滑动](../assets/paa-arena-sliding.html) 共用一条地址轴，可点选任一行或逐步切换 | 比较 T2、T3 的只读边界和 T4 收回的尾部，确认物理映射始终不变 |
| 搬运中有多少时间暴露给计算流？ | [多流瀑布图](../assets/trace-waterfall.html) 对齐各流，切换关键路径下划线，点选、悬停或从列表选取 Span | 以显式等待区间的并集计时，区分教学刻度与独立实测锚点 |
| 选中的 Token 一样多，为什么还在等待？ | [稀疏 KV 取页](../assets/sparse-kv.html) 对照位置分布与预取次序 | 跟踪 Token 到页的映射、在途页和最后一个缺页。解释错误预取如何占用链路，分开搬运量与等待时间。 |
| 我能把这个规律用到新情形吗？ | [自测卡](../assets/learning.html) 先预测，按需提示，提交后给出解释，再换条件验证。只重练错题 | 每个错误选项对应具体误解。解释指出遗漏了哪个依赖、分母或前提。成绩只属于本次打开的页面 |

### 流程演示

- 先列出事件的时间、资源、依赖与状态变化。每个步骤回答「发生了什么、为什么现在可以执行、还有谁在等」。只看拓扑时直接画 Mermaid。多阶段流程可用可暂停的状态图，资源竞争优先并排对齐时间线。
- 把输入、状态计算、绘制拆开。由同一组事件生成条形、游标、说明和结果；时间区间采用左闭右开，同刻先结束再开始。更改参数时停止播放并按新条件重算，重置能回到初始场景。默认静止，允许不播放直接读取结果。
- 双缓冲示例假设每层搬运 H、计算 C，单搬运流、单计算流、两块交替使用的缓冲区，无争用开销。第 i 层搬运必须等上一次搬运和第 i−2 层计算结束。第 i 层计算必须等自身搬运和上层计算结束。N 层总时长为 H+C+(N−1)×max(H,C)。仅在这些假设下使用该闭式公式；换成多路异构执行或不等长事件时重建依赖并独立核对。

### 数据展示

- 优先复用已有事实源。注明动态引用、数据快照或教学模型，保留版本、单位、控制条件和刷新方式。对比不同场景的容量或消融结果时，优先让各列同时可见。
- 选择能区分不同机制的输入，保持对照的时轴、排序和颜色语义一致。每次只改变一项条件，验证关键时刻之前、当下和之后的状态。若多项因素同时变化，明确可解释的范围。
- 共享编辑、公式溯源交给 Sheets，协作筛选和状态管理交给 Base。HTML 只装载已授权的最小字段集合。隐藏在浏览器中的答案或原始数据仍可被读者看到。

### 学习与精读

- 需要反复尝试并获得反馈时再设计自测。选择能暴露具体误解的预测问题，按需提供变式。演示与问题使用同一组定义，题目内固定条件，避免读者改动上方参数后产生歧义。
- 每次反馈先指出错在哪里，再给最短推导和回看位置。原文结论、教学简化、个人推断要分开。论文共读按用户的章节与收尾节奏进行，卡片不自动收集答案，也不替用户更新阅读状态。
- 每个互动块旁保留一段可搜索的等价摘要、关键数值和来源。客户端无法加载、读者不便操作或 Agent 只读取文本时，仍能理解核心结论。

## 复用模板

| 模板 | 可替换的 JSON | 约束和验收样例 |
| --- | --- | --- |
| widget-shell.html | `widget-data` 示例配置与标题/指标/SVG 骨架 | **L2 定制交互起点**：预置飞书 3 项 meta、亮暗 `color-mix()` 变量、斜纹与无竞态 `ResizeObserver`，复制后仅用 `edit_file` 填业务 DOM 与状态函数 |
| pipeline.html | pipeline-data 中的 layers、copy、compute 分别代表层数、单层搬运和计算时间 | 三项均为 1–8 的整数，时间为 ms。4 层、3 和 5 ms 时，串行 32 ms、双缓冲 23 ms。交换两阶段耗时后仍为 23 ms，但等待方改变 |
| pool-lifetime.html | pool-data 的 x、y 为不同的非负个位整数 | 设 x=7、y=9，提前覆盖读到 9，先读或另存后读都得到 7。重置后重新验证每条路径。 |
| paa-arena-sliding.html | 固定示意图，阶段的保护边界、区段右端点和所有权说明集中在 `stages` | 每行从 base 画到 base + C。T3 保持 A 热态，T4 斜纹区与右侧空闲区连续可用。各区段宽度采用示意比例 |
| trace-waterfall.html | `trace-data` 内每个场景分别提供泳道、方案和 Span，字段见下表 | 串行与分块重叠的教学总跨度分别为 15、12 格，暴露等待为 7、4 格。实测场景独立显示切换和稳态读数 |
| sparse-kv.html | 固定教学场景，8 个等大页，每页 4 个 Token，需求在 t=3 确定 | 单路传输，每页耗时 1。集中与分散两种布局中，按需等待 1 和 4，准确预取等待 0 和 1，末页误取等待 1 和 2。 |
| learning.html | lesson-data 包含 title 和 cards。每题有 prompt、hint、choices 和 answer。每个选项有 label 与 feedback | 每题三个选项，answer 从 0 开始。题目数据外的主题摘要也需按题材改写。测试一题错、其余对，再测试错题重练不覆盖首答成绩 |

### 自适应 SVG 解剖图

用统一的地址轴固定起点和终点，比较所有权时只移动逻辑边界。物理结构、逻辑用途和实测量分别编码，例如用等长内存条表示固定映射，三角标记表示保护边界，斜纹表示刚转入全局空闲的原权重尾部。主机与设备按相同次序画出对齐的字节块，DMA 箭头连到两端面之间的空隙，区分 256 B 布局对齐与 256 MiB 搬运分块。

在 `:root` 和 `@media (prefers-color-scheme: dark)` 中分别定义不透明的 `--bg`、`--ink` 与各用途色。侧面用 `color-mix(in srgb, var(--ink) 6%, var(--bg))`，内部线和轮廓把前景占比分别改成 20% 和 45%。每个面独立填色，遮住背面线条，正文与标记保留足够对比度。

用 `ResizeObserver` 读取容器的实际宽度，按投影后的四角、侧面厚度和箭头间距重算坐标与 `viewBox`。文字保留在屏幕坐标系，线条用 `vector-effect="non-scaling-stroke"`。在 360 px 宽度将阶段名移至条形上方，短标签配合图例与完整属性，避免整体等比缩小。深浅主题分别检查轮廓、首尾裁切、图例换行和逐步切换后的详情。

### 多流 Span 数据契约

把非空 `scenarios` 数组放入 `<script id="trace-data" type="application/json">` 的根对象。每个场景使用独立时间轴，序列化后将所有 `<` 替换为 `\u003c`。复用时同步修改页面标题、描述和无脚本摘要。

| 层级 | 字段 | 含义与约束 |
| --- | --- | --- |
| 场景 | `label`、`title`、`context`、`source`、`unit` | 前四项分别为按钮名、标题、条件与解释、出处及版本，均为非空字符串。单位用 `ms` 或教学用的 `格` |
| 场景 | `lanes[]`、`series[]`、`spans[]` | 泳道名、对照方案名均按显示顺序排列，每个方案至少有一个 Span。各方案共享零点和最晚结束刻度，同泳道重叠的 Span 自动分行 |
| Span | `id`、`parentId`、`name`、可选 `short` | 场景内唯一的非空字符串 ID，父级引用同方案 ID，根用 `null`，父链无环。窄条放不下全名时用短名，完整信息始终可从列表读取 |
| Span | `series`、`lane`、`startMs`、`durationMs` | 前两项是从 0 开始的数组下标。起点非负、历时为正，均为有限数值。教学场景沿用字段名，数值按格数计 |
| Span | `category`、`critical`、`attrs` | 类别取 `control`、`copy`、`gather`、`compute` 或 `stall`。布尔值标明已知的关键路径，属性对象记录依赖与口径，按文本显示 |

每个方案的总跨度为最晚结束减最早开始。暴露等待（Exposed Stall）只累计标成 `stall` 的左闭右开区间，按起点排序后只加超出已有覆盖范围的部分。未标等待时显示「—」。搬运、计算或父子 Span 的重叠时长不相加，关键路径开关只改变标记。教学图中计算流的等待与导致等待的工作同时发生，关键路径沿实际推进的操作标注。

实测示例取自《主显存编排与执行引擎》`c73bf16`。H3 Image 4MP SP8 在 8×H20、K=0 下从 Encoder 切至 DiT，全量重建和 PAA 在线图与分块恢复的中位暴露停顿分别为 2,137.5 ms 与 90.0 ms（23.8×）。稳态 DiT 的 eager 和图重放分别为 1,968.1 ms 与 1,220.6 ms，耗时下降 38.0%。这两组指标各自从零对齐，分开比较。

### 离线静态与高置信度浏览器预检

在仓库根目录用 Python 3.10+ 运行 [html5_check.py](../scripts/html5_check.py)（零第三方依赖），一次性完成静态门禁、无头 Chrome 深度四态运行时断言与 2×2 四宫格合图导出，**严禁子 Agent 自行手写一次性 Chrome / Node 探测脚本**：

```sh
python3 scripts/html5_check.py assets/*.html
python3 scripts/html5_check.py --browser /tmp/widget.html
python3 scripts/html5_check.py --browser /tmp/widget.html --grid-out /tmp/widget_grid.png
python3 -m unittest discover -s tests -p "test_*.py"
```

静态层逐文件检查 HTML5 文档骨架和三个必选 meta、离线资源与网络调用、宿主接口残留、暗色媒体查询或 `color-mix()`、内嵌 JSON 及原始 `</script` 风险、字面量 `getElementById` 引用及文件大小（`< 1,000,000` 字节；常规组件 `< 100 KB` 直接放行，不反复重写压缩几 KB 体积）。`--browser` 模式通过进程内临时同源服务并发调用无头 Chrome，在 `960px` 与 `360px` 亮暗四态下等待字体就绪并自动点击遍历最多 8 个离散交互态，实测零运行时异常、零横向溢出、零 `overflow: hidden/clip` 静默文本裁切、零 SVG `<text>` 越框与碰撞、双主题有效合成 WCAG 对比度达标，通过后输出定量回执 `OK <path> (<bytes> bytes) [PASS sha256=<12hex> states=<N> overflow=0 clip=0 svg_overlap=0 min_contrast(L=<x.xx>,D=<y.yy>)]`；传 `--grid-out` 时重载回干净初始态并按实际高度裁切输出单张 `≤1280px` 四宫格验收图。

全部通过返回 0，任一文件违规返回 1。`--json` 输出含 `path`、`bytes`、`errors`、`browser` 与 `receipt` 的结构化诊断。

## 在飞书中制作与维护（L1/L2 低 Token 快路径与单图停机规则）

1. **优先走 L1 数据填充与 L2 标准壳层扩展，严禁整篇 `Overwrite`**：多流时间线/阶段瀑布优先复制 `assets/trace-waterfall.html` 仅替换 `<script id="trace-data">` JSON（L1 快路径，派 `Gemini Helium (Medium)`）；定制状态机复制 `assets/widget-shell.html` 填入业务 DOM 与纯函数状态推演（L2 快路径，常规派 `Gemini Helium (High)`）。首稿落盘 `/tmp/*.html` 后，一切报错修复与样式微调**强制使用 `edit_file` 局部替换，严禁调用 `write_file(Overwrite=True)` 整篇重吐 HTML**。JSON 将小于号转义为 `\u003c`，外部文本一律通过 `textContent` 挂载。
2. 单文件包含 CSS、JS 和必要数据，声明 `use-iframe=true`、`html-box-height-mode=auto` 和描述性 `description`。不要依赖宿主 DOM、远程资源、网络、持久化、剪贴板或账户凭据。
3. **单次成像停机与跨 Agent 回执复用**：① **L1 纯数据模板填板**在 `python3 scripts/html5_check.py --browser /tmp/widget.html` 输出 `PASS sha256=...` 全绿回执后 **0 次截图**直接交付写回；② **新建 L2 自定义交互组件**在 `html5_check.py --browser` 全绿后**最多看 1 张 `/tmp/widget_grid.png` 终态四宫格合图**确认视觉语义，后续非布局的文案或色值微调只要确定性复检全绿即禁止重复截图；③ **跨 Agent 回执复用**：子 Agent 已返回匹配当前文件 `sha256` 的 `PASS` 回执时，主 Agent 直接采信，禁止在主窗口重复截图复审，直接将 `docs +update block_replace`、`pull` 与 `lint` 归并入 `lark_mem.py batch` 写回。
4. 用 `docs +fetch --detail full` 获取 `data-ref` 并在 `document.reference_map["html5-block"]` 中核对实际资源映射，更新后重取块 ID，缓存里的占位标签仅用于定位。
5. 存量白板批量巡检与双主题验收统一调用 `python3 scripts/wb_check.py --raw-file /tmp/wb_raw.json`、`--token <WB_TOKEN>`、`--doc <页面>` 或 `--all-wiki`（**0 视觉 Token**，确定性校验悬空连线、`section`/`group` 坐标归一化、SVG 内嵌暗字与浅/深双主题合成 WCAG 对比度），仅对新建复杂原生画板在 `wb_check.py` 全绿后最多看 1 张终态预览图；**严禁将成批预览图塞入主会话或调用 CUA 浏览器 `getState()` 抓取飞书网页无障碍树**。
