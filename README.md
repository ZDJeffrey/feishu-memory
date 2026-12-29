# Feishu Memory

为具有本机工具的 Agent（Antigravity/Gemini、Codex/GPT、Claude Code）提供可迁移的飞书远程记忆：启动时秒级同步目录与核心规范，按需懒加载目标子树，任务结束后精准局部写回并维护两级索引。

## 安装

```bash
npx skills add ZDJeffrey/feishu-memory --skill feishu-memory --global
```

或从源码安装：

```bash
git clone https://github.com/ZDJeffrey/feishu-memory.git
cd feishu-memory
python3 scripts/install.py
```

`install.py` 默认将 Codex、Antigravity 与 Claude Code 的技能目录通过符号链接指向当前本地克隆仓库（支持 `--copy` 回退复制模式，完整拷贝 `feishu_memory/` 包与脚本资源），幂等注册 Fail-Open 上下文压缩恢复 Hook（支持 `--no-hooks` 跳过、`--uninstall-hooks` 一键卸载），并在 `~/.codex/rules/feishu-memory.rules` 安装 `lark-cli`、`lark_mem.py`、`html5_check.py` 与 `wb_check.py` 的 `execpolicy` 免审放行规则（`lark_mem.py self-update` 设为 `prompt` 需确认；支持 `--no-rules` 跳过），不修改 `AGENTS.md`、`CLAUDE.md` 或 `codex.md`。使用时在对话中显式引入 `/feishu-memory` 或 `$feishu-memory`。

### 迁移已安装的 Git 源目录

在本机终端，从已安装仓库进入。示例使用 Codex 的现有入口，无需在各平台分别复制仓库。

```bash
cd "$HOME/.codex/skills/feishu-memory"
git pull --ff-only
python3 -B scripts/relocate.py "$HOME/Documents/feishu-memory"
python3 -B scripts/relocate.py "$HOME/Documents/feishu-memory" --apply
```

默认只预检。确认列出的源、目标、软链接、Hook 和 Codex 规则文件后再带 `--apply` 执行。迁移要求单工作树、工作区干净、同一文件系统、目标父目录存在且目标未被占用。它会保留原路径作为软链接，原子更新已有的 Codex、Antigravity 和 Claude Code 入口、匹配的 Hook 命令及 `~/.codex/rules/feishu-memory.rules`。未安装的平台保持原样。请暂停同时修改这些配置的任务。迁移后可用 `git -C "$HOME/Documents/feishu-memory" status -sb` 核对。

软链接只解决共享路径。宿主仍需对实际目标目录有写权限。维护源码时把目标目录作为可写项目打开。飞书授权凭据与缓存目录另行管理。

## 核心流程

1. **首次配置**：按 [首次配置](references/setup.md) 安装 `lark-cli`、绑定 App ID 并完成浏览器授权，自动连接“知识与协作入口”并写入 `~/.config/feishu-memory/config.json`。
2. **秒级启动与多机同步**：主 Agent 运行 `python3 scripts/lark_mem.py sync`，并行同步目录元数据、更新核心规范页、生成本地 `TREE.md` 并输出被动 `lark-cli` 版本感知（`--check-update` 立即检查 `lark-cli` 新版；技能仓库快进更新使用独立的 `python3 scripts/lark_mem.py self-update`）；进入具体项目时运行 `lark_mem.py pull --doc <页面>` 或 `pull --scope <目录>` 懒加载目标页面或子树。
3. **压缩后按需重装**：仅在启用过 `feishu-memory` 的会话发生上下文压缩后，Fail-Open Hook 自动注入一次最近访问文档清单，引导 Agent 按当前阶段按需重读必要飞书规范并丢弃过期上下文。
4. **增量/批量富 XML 写回、零重定向透传与分级门禁**：修改既有页面优先用 `lark_mem.py dump-section --out /tmp/sec.xml` 导出逐行富 XML 并以 `edit_file` 局部修补（配合 `lark_mem.py lint --xml-file` 离线预检），单页写回调 `write-section` / `upsert-table-row`，多页联动调 `lark_mem.py batch --spec-file /tmp/ops.json`，原始 CLI 落盘调 `lark_mem.py raw --out /tmp/res.json -- <args>`。写前内置分级门禁：**L0 硬拦截**阻断语法/版本冲突、受保护原生资源误毁、媒体丢失与未渲染公式；**L1 软告警**以 `[lint-warn]` 提示单行折叠代码块与非字面量行内代码误用，篇幅拆分、表格维度纯净度与免责语境交由主笔与双审 Agent 语义判断。
5. **文风分流、会话归档与周期维护**：按 Wiki《写作总则》文风矩阵、《会话记忆读写协议》与 [学习与知识归纳](references/learning.md) 解耦人读正文、Guide、共享事实与 Agent 续接记忆；发出“收尾至飞书中”口令时由 `lark_mem.py archive-session` 确定性脱敏归档会话至私有云盘 `Agent Sessions`，配合 `list-sessions` 与 `lark_mem.py lint --all` 支撑周期性知识库审查与收敛。
6. **安全红线**：永久物理删除无备份节点、跨项目搬移根目录树、修改对外分享权限及写入记忆 Wiki 与 `Agent Sessions` 之外的位置前必须取得用户确认。

## 验证

```bash
python3 scripts/check.py
python3 -m unittest discover -s tests
python3 scripts/lark_mem.py lint --all
lark-cli --profile agent-memory auth status --json --verify
```
