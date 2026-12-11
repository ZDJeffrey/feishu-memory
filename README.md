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

`install.py` 默认将 Codex、Antigravity 与 Claude Code 的技能目录通过符号链接指向当前本地克隆仓库（支持 `--copy` 回退复制模式），并幂等注册 Fail-Open 上下文压缩恢复 Hook（支持 `--no-hooks` 跳过、`--uninstall-hooks` 一键卸载），不修改 `AGENTS.md`、`CLAUDE.md` 或 `codex.md`。使用时在对话中显式引入 `/feishu-memory` 或 `$feishu-memory`。

## 核心流程

1. **首次配置**：按 [首次配置](references/setup.md) 安装 `lark-cli`、绑定 App ID 并完成浏览器授权，自动连接“知识与协作入口”并写入 `~/.config/feishu-memory/config.json`。
2. **秒级启动与多机同步**：主 Agent 运行 `python3 scripts/mirror.py sync`，并行同步目录元数据、更新核心规范页、生成本地 `TREE.md`，并按 24 小时周期执行非阻塞 Git 快进更新与 `lark-cli` 被动版本感知；进入具体项目时运行 `mirror.py pull --scope <目录>` 懒加载目标子树。
3. **压缩后按需重装**：仅在启用过 `feishu-memory` 的会话发生上下文压缩后，Fail-Open Hook 自动注入一次最近访问文档清单，引导 Agent 按当前阶段按需重读必要飞书规范并丢弃过期上下文。
4. **原子富 XML 写回与 Mermaid 优先**：主 Agent 100% 负责正文与结构撰写，直接调用 `mirror.py write-section` 或 `mirror.py upsert-table-row` 单步完成基准版本校验、富格式 DocxXML 替换、Mermaid `.mmd` 自动抽离、受保护资源熔断与单页缓存刷新（支持 `--revision-id REV` 指定预期基准或 `--force-latest` 基于远端最新版本写入）；常规流程图、时序图与架构图默认使用 `<whiteboard type="mermaid">`。
5. **安全红线**：写入限于记忆 Wiki 空间；删除/移动节点、权限变更、整篇 `overwrite` 及扩大外部范围前必须取得用户确认。

## 验证

```bash
python3 scripts/check.py
lark-cli --profile agent-memory auth status --json --verify
```
