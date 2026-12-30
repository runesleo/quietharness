# Chat Export Lab

把 Claude Code、Codex、Cursor、Grok Bot 的本地聊天记录导出成 Markdown，一会话一个文件，任何 AI 都能用 grep 或全文检索查到。

> 实验性模块，不是 QuietHarness 的安装前提。只用 Python 3 标准库，只读本地文件，不联网、不登录、不改任何 App 状态。

## 解决什么问题

同时用好几家 AI 时，聊天记录各存各的：Claude Code 是 jsonl，Codex 是 rollout 文件加 SQLite，Cursor 是两个 SQLite 库，Grok Bot 是 App 里的二进制 blob。你在 Claude 里讨论过的东西，Codex 查不到；换一家 AI，上下文就断了。

这个模块把它们统一成同一种 Markdown，放进同一个目录。可以直接用自带的搜索脚本筛选会话、摘录原文，也可以用 `rg`、qmd、Obsidian，或者让 Agent 直接读。

## 先试一次

```bash
cd labs/chat-export

# 1. 预览导出数量，不写 Markdown 或水位文件
python3 scripts/export_all.py --dry-run

# 2. 真正导出到 ~/.local/share/chat-export/<来源>/
python3 scripts/export_all.py

# 3. 查一下
rg -l "上次那个部署问题" ~/.local/share/chat-export
```

即使使用 `--dry-run`，SQLite 读取 WAL 模式的源数据库时也可能在旁边创建 `-wal` 和 `-shm` 文件。

重复运行只处理有变化的会话（按文件修改时间和大小记水位），可以放进你自己的定时任务。`--full` 忽略水位全部重导。

## 搜索和摘录

在 `labs/chat-export` 下运行 `scripts/search.py`（Python 3.9+，仅标准库）。它只读已导出的 Markdown，结果打印到标准输出，不建索引、不更新水位、也不打开源数据库。默认目录是 `~/.local/share/chat-export`，可用 `--root` 或 `--dest` 改成自己的归档目录。根路径不能包含符号链接。扫描时跳过符号链接、无法读取或无法识别的文件，并在摘要中报告数量。

下面的关键词、日期和项目名均为虚构示例。

```bash
# 看整个归档，或只统计符合条件的会话
python3 scripts/search.py --stats
python3 scripts/search.py --root ~/demo-archive --source claude,codex --stats 部署

# 找到同一会话中讨论过部署和回滚的记录
python3 scripts/search.py 部署 回滚
python3 scripts/search.py --regex '回滚|rollback'

# 只看某项目里 AI 给出的回复
python3 scripts/search.py --source cursor --since 2026-10-01 --until 2026-10-31 --cwd demo --role assistant 回滚

# 输出带原文摘录的 Markdown，或供程序处理的单个 JSON 对象
python3 scripts/search.py --format markdown --limit 5 --context-chars 240 回滚
python3 scripts/search.py --json --limit 0 --source grok 部署
```

- 不给关键词时列出会话。多个词须在同一会话中全部出现，可以分散在不同轮次。默认按字面搜索，忽略大小写。用 `--case-sensitive` 区分大小写，或用 `--regex` 把每个词当作独立正则表达式。
- `--role all` 搜索标题、提问和回复，`user` 和 `assistant` 只查对应一方。每条命中的消息在首次命中处摘录，默认最多 160 个字符。用 `--context-chars 0` 保留命中信息，摘录留空。标题命中在 JSON 中用 `role=title` 和 `turn=null` 表示。
- `--source` 可重复或用逗号分隔，至少要给出一个非空来源，任一来源匹配即可。`cursor` 包括 `cursor-cli` 和 `cursor-app`，`grok` 包括 `grok-bot`，`codex` 包括 `codex-thread`。指定完整子来源名只匹配该来源。重复的 `--cwd` 只要有一个是工作目录的子串即可，忽略大小写。
- 日期和 ISO 时间戳都包含端点，支持最多 9 位小数秒，结束日期包含当天 UTC 的最后一纳秒。带时区的时间换算到 UTC，无时区的按 UTC 处理。给出任一时间条件时，跳过缺失或无法解析时间的会话。
- 按时间从新到旧列出，未知时间排最后。同一时间优先显示命中次数多的会话，再按会话 ID 和路径排序。默认最多 20 个会话，`--limit 0` 不限。`--stats` 只显示筛选后的统计，不受条数限制。总轮次含超长跳过的轮次，同一轮的提问和回复都命中时只计一轮。
- 解析时忽略围栏代码块内的轮次和角色标记。遇到缺少角色标记或轮数不符的文件时，保留完整轮次并在 `incomplete_sessions` 中计数。没有完整轮次的文件会被跳过，明确声明 `turns: 0` 且无轮次标题的会话除外。
- `--json` 等同于 `--format json`，不能与 `--format` 同用。没有匹配时返回空结果，退出码为 0。参数、正则、日期或归档目录无效时退出码为 2。摘录、标题和路径可能包含隐私，分享前请逐项检查。

## 支持的来源

| 来源 | 读取位置（默认） | 单独运行 |
|---|---|---|
| Claude Code | `~/.claude/projects/*/*.jsonl` | `scripts/export_claude.py` |
| Codex | `~/.codex/thread_history_*.sqlite`，以及 `~/.codex/sessions/**/rollout-*.jsonl` | `scripts/export_codex.py` |
| Cursor | App：`globalStorage/state.vscdb`；CLI：`~/.cursor/chats/*/*/store.db` | `scripts/export_cursor.py` |
| Grok Bot（macOS 桌面 App） | `~/Library/Application Support/Grok Bot/sand-client-persistence/*.blob` | `scripts/export_grok.py` |

本机没有的来源会自动跳过。运行 `python3 scripts/export_all.py --help` 只看参数，不执行导出。参数写错会报错退出。

- `export_all.py --dest ROOT` 指定父目录，四个来源分别写到 `ROOT/claude`、`ROOT/codex`、`ROOT/cursor`、`ROOT/grok`。显式指定的根目录和这四个子目录都不能是符号链接。单独运行某个导出脚本时，`--dest` 直接指定该来源的目录。
- `export_all.py --json` 在标准输出只打印一个 JSON 对象，包含导出选项、输出根目录、各来源的摘要和退出码。各来源的标准错误输出会照常显示，并在非空时写入该来源的 `stderr` 字段。任一来源失败，脚本以非零状态退出。

## 留什么、丢什么

留：你发的消息，和 AI 给你看的文字回复。

丢：系统提示和注入的上下文（`<system-reminder>`、整份 AGENTS.md、环境信息）、思考过程、工具调用与结果、子 Agent 的旁支对话。不丢的话，每个会话都带一份 AGENTS.md，任何关键词一搜就命中全部会话。

导出前会把常见凭证替换成 `<REDACTED_…>`：私钥（包括完整 BEGIN/END 标记的多行 PEM 私钥）、`sk-` 开头的 API key、GitHub / AWS / Slack token、Bearer 头、`*_TOKEN=` 这类赋值、超长 base64。这是尽力而为的规则匹配，**不能保证把所有敏感内容都清掉**。导出的目录和文件都只有你本人能读写（0700 / 0600），只适合留在本机，不要提交到仓库，也不要上传。截断/非标准编码的密钥和标题、路径等元数据未被全面覆盖，不能将输出视为可公开分享的安全脱敏版本。

## 踩过的坑

- **Codex 新版一轮对话会写好几条回复**：先是「我先看看」这类进度，最后才是结论。只取第一条回复，所有结论都会丢。这里保留一轮里的全部回复。新版 Codex 自己的 `thread_history` 库直接记了每轮的提问和最终回答，存在时优先用它；即使 rollout 文件已被清理，结论也还在。
- **同一个 Codex 会话会跨多个 rollout 文件**（继续、恢复对话时）。按会话 id 命名会互相覆盖，所以按 rollout 自己的 id 命名。
- **Grok Bot 的 blob 里，你的消息和它的回复是两种结构**。只解析一种，就只看到半边对话。
- **超过 6 万字符的一轮直接跳过**，通常是贴进去的日志或整份文件，切一半反而误导检索。

## 它不是什么

聊天记录只是线索，不是事实。决定、进展、下一步还是要写回任务卡、文档或仓库才算数；聊天记录和文件对不上时，以文件为准。这个模块让各家 AI 都能翻到「之前聊过什么」，但不替代这一层。

它也不是同步服务、记忆数据库或向量库：没有后台进程，不做语义合并，不往任何 AI 里写东西。

## 测试

```bash
python3 labs/chat-export/tests/run.py
# CHAT_EXPORT_TEST_OK
```

测试只用临时生成的假数据，不读你的真实聊天记录。

## English summary

Exports local Claude Code, Codex, Cursor and Grok Bot (macOS app) chat history to one Markdown file per conversation under `~/.local/share/chat-export/`, so any agent can search past conversations with `rg` or a full-text index. Stdlib-only, read-only, incremental, with best-effort credential redaction. Run `python3 scripts/export_all.py --dry-run` first. This skips Markdown and watermark writes, though SQLite reads may create sidecar files. Chat logs are retrieval hints, not the source of truth.

From `labs/chat-export`, use `python3 scripts/search.py` (Python 3.9+) to read exported Markdown without writing files. Use `--root` or `--dest` for a custom archive. Terms are ANDed across each session, including its title unless a specific role is selected. Inclusive UTC bounds support nanoseconds. Unzoned times use UTC. Use `--context-chars 0` for empty snippets. Choose either `--json` or `--format`. Stats cover all filtered sessions before the limit. Review excerpts and paths before sharing. These examples use synthetic terms, dates and projects.

```bash
python3 scripts/search.py --stats
python3 scripts/search.py deploy rollback --format markdown
python3 scripts/search.py --regex 'rollback|revert' --source cursor --since 2026-10-01 --cwd demo --role assistant --json
```
