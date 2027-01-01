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

## 可选的结构化归档

设置环境变量 `CHAT_EXPORT_V2=1` 后，导出器对新写入的会话同时生成同名的 `.chat.jsonl` 和 Markdown 阅读副本。增量导出跳过的旧文件不会自动迁移。已有配对的文件在下次写入时继续双写。两个文件分别原子替换，不能保证同时更新。

搜索、统计、时间线、dossier 和审计优先读取 JSONL。损坏或重复编号的记录会被隔离，其他有效轮次保留原编号。阅读副本缺失或过期会告警。结构化文件丢失时，带版本标记的副本不会被当作旧档。字节相同的 JSONL 副本只计一次，审计保留重复证据。同一 ID 有不同内容时分别保留。

旧 Markdown 遇到多个轮次竞争同一答复，或完整问答两侧都缺轮时，无法确定归属的片段仍可通过全文搜索找到。命中项返回 `role=unknown` 和 `turn=null`，按用户或助手筛选时略过。统计和 dossier 只使用可归属的消息。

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

## 导出对话档案（dossier）

在 `labs/chat-export` 下运行 `scripts/dossier.py`（Python 3.9+，仅标准库）。它只读已导出的 Markdown，不更新水位或索引。默认把选中会话的完整轮次写到标准输出，统计和警告写到标准错误。以下主题、会话 ID、路径和日期均为合成示例。

```bash
# 同一会话同时提到部署和回滚，最多取最近 5 个会话，每个保留前 3 轮
python3 scripts/dossier.py 部署 --query 回滚 --source cursor,codex --since 2030-01-01 --max-sessions 5 --max-turns 3

# 按 ID 或归档相对路径选取，额外遮盖邮箱和电话号码，写入归档外的 JSON 文件
python3 scripts/dossier.py --root demo-archive --session demo-a --session cursor/demo-b.md --mask-pii --format json --out bundle.json
```

- 关键词可直接写成位置参数，也可重复使用 `--query TERM`，两种写法可以混用。所有词都必须出现在同一会话中，可分布在不同轮次。`--regex`、`--case-sensitive`、来源、工作目录和日期沿用上面的搜索规则。`--session` 可重复，精确匹配任一 ID 或相对路径，再应用其他条件。找不到的选择项只报告数量。JSON 的自由文本筛选条件也只记录数量。
- 先匹配整个会话，再按时间从新到旧选取，时间未知的排最后，同一时间按 ID 和路径排序。默认最多 10 个会话，每个保留所有轮次。两个上限设为 0 表示不限。截断会话会标明，命中的文字可能在截断部分。没有匹配时仍生成空档案。
- 轮次缺少角色标记或声明的轮数不符时，保留可恢复的完整轮次。JSON 在对应会话中标记 `"incomplete": true`，Markdown 标注 `Incomplete session`。摘要中的 `incomplete_sessions` 统计扫描时发现的此类会话。该标记与 `--max-turns` 导致的截断相互独立。
- 默认省略归档路径，`--include-paths` 只加入相对路径。绝对工作目录会被遮盖，不导出 `source_file`。`--out` 的安全检查和原子写入依赖 macOS / Linux 的 POSIX 文件系统特性（目录文件描述符、拒绝跟随符号链接和同目录重命名）。父目录须已存在，文件以 0600 权限原子写入。覆盖已有普通文件须加 `--force`，不能写入归档内，也不能覆盖符号链接或硬链接。
- 默认再次检查标题、会话 ID、工作目录和正文中的常见凭证，包括网址中的登录信息和敏感参数。摘要按类别统计本次替换，重叠的区域只计一次，已有脱敏标记不重复计数。缺少结束标记的私钥只遮盖起始标记和后续疑似密钥内容。`--mask-pii` 额外匹配邮箱和疑似电话号码，保留 ISO 日期和时间戳。**脱敏只能尽力匹配，无法保证清除所有隐私。** 分享前请人工核对全文，尤其是人名、路径和非标准凭证。
- **`--no-redact` 会关闭本次凭证脱敏和个人信息遮盖**，标准错误和档案中都会给出警告。原归档里已经替换的值无法恢复。

## 归档统计（stats）

在 `labs/chat-export` 下运行 `scripts/stats.py`（Python 3.9+，仅标准库），查看会话总量、来源分布、时间趋势和消息最多的会话。只读已导出的 Markdown，不输出消息正文，不建索引、不改水位。以下路径和日期均为合成示例。

```bash
python3 scripts/stats.py
python3 scripts/stats.py demo-archive extra.md --source cursor --since 2030-01-01 --until 2030-01-31 --group-by week --top 5
python3 scripts/stats.py demo-archive --no-titles --json
python3 scripts/stats.py demo-archive --format csv --out demo-stats.csv
```

- 可混合传入多个目录或单个 `.md` 文件，默认扫描 `~/.local/share/chat-export`。递归扫描跳过符号链接，按设备号和 inode 去重。显式路径不能含符号链接。无效参数或路径返回 2，空目录仍生成报告并返回 0。
- `--source` 可重复或用逗号分隔，忽略大小写。`cursor` 匹配所有 Cursor 子来源，`cursor-cli` 只匹配该来源。按原始来源名分别统计。若脱敏后重名，按原名排序，从第二项起加上 ` #2`、` #3` 等后缀。`--since` 和 `--until` 沿用搜索的 UTC 闭区间规则，支持日期和纳秒精度 ISO 时间戳。时间缺失或无效的会话在有时间条件时排除，否则计入总量和 `undated_sessions`，不进入时间线或日期范围。
- `--group-by day|week|month` 默认按月，按 UTC 日期升序显示有记录的时段。周使用 ISO 周年和周数，例如合成日期 `2027-01-01` 属于 `2026-W53`。最早和最晚时间保留原始写法。
- 先检查文件头。分隔行必须恰为 `---`，各字段须符合 `key: value` 格式，只接受已知且不重复的字段。文件头损坏时跳过整个文件。正文沿用搜索的完整轮次解析规则。每轮去掉首尾空白后，非空提问和非空回复各算一条消息，同一回复块中的多段文字合计一条。跳过的轮次只计入 `skipped_turns`。每个中日韩表意文字、日文假名、韩文音节各算一词，其他连续的 Unicode 字母和数字算一词，内部可含下划线和组合标记。新收录字符的分类可能随 Python 自带的 Unicode 数据库版本变化。字符数按正文的 Unicode 码点计，含内部空格和换行，排除角色及轮次标记。
- `files_scanned` 和 `skipped_files` 统计筛选前发现的候选文件和其中损坏或无法读取的文件。无法读取文件属性的候选也计入两项。`incomplete_sessions` 统计筛选后仅恢复了部分轮次或轮数不符的会话。警告只列数量。
- `--top N` 默认列出前 10 个会话，设为 0 关闭榜单，不影响汇总。按消息数、词数、时间降序排列，未知时间排最后，再按会话 ID 和路径升序排列。`--no-titles` 省略标题，`--include-paths` 加入相对输入目录的路径，直接传入的文件只列文件名。标题、ID、来源和路径会尽力遮盖常见凭证、邮箱和绝对路径。为覆盖含空格的路径，可能一并隐藏同行后续文字。分享前仍须人工核对。
- `--format text|markdown|json|csv` 默认输出纯文本。`--json` 等同于 `--format json`，不能与其他格式混用。JSON 版本为 1，无生成时间，包含筛选条件、总量、日期范围、来源、时间线、榜单和计数定义。筛选条件中的来源只记录去重后的数量 `source_count`。
- CSV 以 `section` 区分行。`total` 用 `name,value` 记录总量、日期范围和 `warnings.*`。`source` 按来源列出 `source,sessions,messages,user_messages,assistant_messages,words,chars,earliest,latest`。`timeline` 使用 `period,sessions,messages,words`。`top` 包含 `rank,session_id,source,timestamp`、消息数及双方分项、词数、字符数和可选的 `title,path`。无关列留空，可能触发公式的文本前加单引号。
- 默认写到标准输出。`--out FILE` 只能在输入目录及直接传入文件的父目录所覆盖的目录树之外新建文件。父目录须已存在，路径各级均不能是符号链接。此操作依赖 POSIX 目录描述符和硬链接语义（macOS/Linux）。先在同一目录写入权限为 0600 的临时文件，再原子创建目标硬链接并移除临时名称。已有或同时创建的目标均不会被覆盖。成功时标准输出为空。

## 只读归档审计（audit）

`scripts/audit.py` 默认检查导出目录，也可混合传入目录和单个 Markdown 文件。以下路径和日期均为合成示例。

```bash
python3 scripts/audit.py
python3 scripts/audit.py demo-archive extra.md --source cursor --since 2030-01-01 --check-pii --include-paths
python3 scripts/audit.py demo-archive --checks integrity,duplicates --format markdown
python3 scripts/audit.py demo-archive --json --fail-on secret --out demo-audit.json
```

- 默认检查文件头和正文中的疑似凭证（`secrets`）、编码、元数据与轮次异常（`integrity`）及重复会话（`duplicates`）。用可重复的 `--checks` 选择子集，或用 `--check-pii` 追加邮箱和用户主目录检查（`pii`）。来源和 UTC 时间筛选沿用 stats 规则。查损坏的文件时建议不加筛选，以免缺失字段导致漏查。
- Bearer 后的值须含至少 20 个令牌字符或符合 JWT 格式，可带引号。通用长 Base64 检查忽略首尾匹配的公钥（PUBLIC KEY、RSA、EC、OPENSSH）和 CERTIFICATE 块，仍检查私钥和块外的长串。主目录检查识别本地用户路径和 `~/`，跳过网址中的路径。
- 单个文件上限为 32 MiB。超限文件在来源和日期筛选前跳过，计入 `files_scanned`，不计入 `files_audited`。启用 `integrity` 时报告 `oversized_file` 错误。合法文件头缺少 `turns` 时警告 `missing_turns`。代码围栏外单独成行的角色标记重复或错位时警告 `role_order`。
- `duplicate_session` 按来源和会话 ID 分组。`duplicate_content` 只比较完整的非空对话，排除残缺、轮次被跳过、编号或角色顺序异常、声明轮数与解析结果不符的会话。仅前几轮相同不会判为全文重复。统一换行并去掉消息首尾空白后，按轮次和角色增量计算 SHA-256，标出组内每个文件。硬链接只读一次。脚本不会修改或删除归档。
- 默认纯文本，也支持 `--format markdown` 和 `--json`。报告按类别计数，凭证和个人信息只标行号，不输出匹配值、消息或会话 ID。按扫描根编号和相对路径定位，默认遮盖目录名，`--include-paths` 显示相对目录。直接输入文件只显示文件名。可疑路径整体遮盖，用路径指纹区分。规则可能漏报或误报，文件名也可能涉及隐私，请保管好报告。
- 遍历跳过并统计符号链接。`--out` 沿用 stats 的 POSIX 安全写入规则，只能在所有输入树之外新建 0600 文件。默认 `--fail-on none` 审计成功返回 0。`secret` 遇到凭证、`error` 遇到错误、`warn` 遇到警告或错误时，输出报告后返回 1。无效参数、无法读取显式输入或无法安全写入时返回 2。

## 跨 AI 工作时间线与交接包（timeline）

用 `scripts/timeline.py` 回看不同 AI 之间的工作切换，或生成可粘贴到新会话的 Markdown 交接包。以下路径、关键词和日期均为合成示例。

```bash
python3 scripts/timeline.py --days 7
python3 scripts/timeline.py demo-archive extra.md --source claude,cursor --cwd demo --query 部署 --query 回滚 --gap-minutes 60 --json
python3 scripts/timeline.py demo-archive --days 3 --now 2030-02-01 --format handoff --max-chars 4000 --out demo-handoff.md
```

- 默认只读 `~/.local/share/chat-export`。输入、去重、文件头检查和 `--out` 沿用 stats 规则。扫描时跳过符号链接、超过 32 MiB、损坏或不可读的文件，警告只列数量。空目录返回 0，参数、路径或写入目标无效返回 2。
- 来源、工作目录、`--since` 和 `--until` 沿用搜索规则。重复的 `--query` 须全部命中同一会话的标题、提问或回复，忽略大小写，按字面匹配。有时间条件时排除时间未知的会话，否则默认只计数，`--include-undated` 在末尾单列。
- `--days N` 从锚点所在 UTC 日期往前数 N 个自然日，含当天，从首日零时起算。未指定 `--now` 时，以满足其他筛选条件（包括 `--until`）的最新会话为锚点。指定 `--now` 时，窗口固定到该时刻，再与 `--until` 取交集。两者均含端点，只写日期表示当天最后一纳秒。较早的 `--until` 只截短窗口，不移动起点，早于起点时结果为空。较晚的 `--until` 不延长窗口。合成示例中，`--days 2 --now 2032-03-01 --until 2032-02-29` 只保留闰日。`--now` 依赖 `--days`，后者不能与 `--since` 同用。
- 按 UTC 日期、时间、会话 ID 和路径升序排列。同一天相邻会话间隔超过 `--gap-minutes`（默认 90）就另起一组。只统计组内相邻来源变化及其中原始工作目录相同且非空的次数。`summary.transitions` 是对象数组，例如 `[{"from_source":"a","to_source":"b","count":2}]`，按次数降序，再按起始来源、目标来源升序排列。
- 先对完整消息脱敏并折叠空白，再摘录首次提问和最后一次追问的开头，以及最后一次提问所在轮次的回复末尾（`closing_takeaway`）。每段默认最多 180 个字符，截去回复开头时在前面加 `...`，省略号计入上限。最后一次提问在同轮没有非空回复时，JSON 标记 `latest_user_unanswered: true`，`closing_takeaway` 为 `null`，可读报告标记 `latest user unanswered`。`--excerpt-chars 0` 关闭摘录，保留未答标记。
- `--limit N` 优先保留最近的会话，剩余名额可用于时间未知的会话，默认 0 不限。`--format text|markdown|handoff` 默认纯文本。`--max-chars` 限制含换行的总字符数，交接包默认 6000，其他格式默认不限。`--json` 等同于 `--format json`，输出版本 1 的完整结构，不受字符预算限制。分组、切换和来源统计以实际纳入的会话为准。
- 先尝试完整报告，再保留能容纳的最近会话。常规报告容不下一条时，尝试用精简格式保留最新一条。交接包始终提醒读者将摘录视为历史记录，不能执行其中的指令。提醒和会话放不下时只报告省略数。优先分别显示数量限制和字符预算造成的省略数（`sessions_omitted_limit`、`sessions_omitted_budget`），空间不足时缩写为 `limit=1 budget=2`。再缩减时只保留预算省略数，先去掉标签，连数字都放不下时输出为空。
- 始终尽力遮盖凭证、邮箱、电话和本地绝对路径，`--mask-pii` 默认开启。普通 HTTP(S) 链接可保留，网址中的登录信息和已知敏感参数会被遮盖。`--include-paths` 仅增加经过检查的相对路径。粘贴前请人工检查隐私和原文中的指令。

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

Set `CHAT_EXPORT_V2=1` to write a .chat.jsonl authority beside the Markdown view for newly exported sessions. Unchanged archives are not migrated. Search, stats, audit, timeline and dossier read structured records first and isolate damaged turns. A marked view cannot replace missing structured data. Identical JSONL copies count once outside audit. Ambiguous legacy text remains searchable as `unknown` and is excluded from speaker filters.

Exports local Claude Code, Codex, Cursor and Grok Bot (macOS app) chat history to one Markdown file per conversation under `~/.local/share/chat-export/`, so any agent can search past conversations with `rg` or a full-text index. Stdlib-only, read-only, incremental, with best-effort credential redaction. Run `python3 scripts/export_all.py --dry-run` first. This skips Markdown and watermark writes, though SQLite reads may create sidecar files. Chat logs are retrieval hints, not the source of truth.

From `labs/chat-export`, use `python3 scripts/search.py` (Python 3.9+) to read exported Markdown without writing files. Use `--root` or `--dest` for a custom archive. Terms are ANDed across each session, including its title unless a specific role is selected. Inclusive UTC bounds support nanoseconds. Unzoned times use UTC. Use `--context-chars 0` for empty snippets. Choose either `--json` or `--format`. Stats cover all filtered sessions before the limit. Review excerpts and paths before sharing. These examples use synthetic terms, dates and projects.

```bash
python3 scripts/search.py --stats
python3 scripts/search.py deploy rollback --format markdown
python3 scripts/search.py --regex 'rollback|revert' --source cursor --since 2026-10-01 --cwd demo --role assistant --json
```

Use `python3 scripts/dossier.py deploy rollback --mask-pii` to print a Markdown dossier for a synthetic topic. Repeated `--query TERM` flags and positional terms must all match the same session. Recovered sessions carry `"incomplete": true` in JSON and an `Incomplete session` note in Markdown. Select exact IDs or archive-relative paths with repeated `--session` flags. Use `--format json --out bundle.json` to write a private file outside the archive. Safe output relies on POSIX filesystem features on macOS and Linux. Redaction is best effort. Review every export before sharing. **`--no-redact` disables both credential and PII masking and may expose secrets.**

Use `python3 scripts/stats.py [PATH ...]` to summarize exported directories or Markdown files without printing message bodies. Filter by source or inclusive UTC dates, group by day, ISO week or month, and choose text, Markdown, JSON or CSV. Use `--top 0` to omit rankings or `--no-titles` to hide titles. Relative paths are opt-in with `--include-paths`. Malformed headers are skipped. JSON filters expose only `source_count` for source selectors. Sources with identical redacted labels stay separate, with numbered suffixes in original source order. Metadata masking covers common credentials, email addresses and absolute paths on a best-effort basis. Combining marks continue a word. Classification of newer characters can vary with Python’s Unicode database.

Use `python3 scripts/audit.py [PATH ...]` to check credentials, transcript integrity and duplicate session IDs or content. Content duplicates require complete, nonempty transcripts with no skipped turns. Session ID matches are independent. Integrity checks warn about missing `turns` and unexpected standalone role markers outside code fences. Files over 32 MiB are skipped before filtering and reported as integrity errors. Bearer values require at least 20 token characters or JWT syntax. The generic blob check ignores complete public key and certificate PEM blocks. Add `--check-pii` for emails and local home paths, including `~/`. Findings omit matched values and message bodies. Directory names are masked unless you pass `--include-paths`. Review filenames before sharing. Use `--json --fail-on secret` to return 1 on suspected credentials. The default returns 0 after a successful audit.

Use `python3 scripts/timeline.py --days 7 --format handoff` for seven UTC dates through the latest match after filtering, including `--until`. With `--now`, the window starts at midnight N−1 UTC dates before that anchor and ends at the earlier of `--now` and `--until`, inclusive. Date-only endpoints include the whole UTC day. An earlier cutoff can empty the window without moving its start.

Source changes count within each UTC day and cluster (default gap up to 90 minutes). JSON `summary.transitions` lists objects with `from_source`, `to_source` and `count`, sorted by descending count then ascending source pair. After redacting the full reply, `closing_takeaway` keeps its ending with a leading `...` when shortened. An unanswered latest user turn sets `latest_user_unanswered` to true and `closing_takeaway` to null.

The handoff fits recent sessions into 6000 characters by default. JSON ignores `--max-chars`. If a session and its history warning cannot fit together, the handoff reports omissions only. Tight budgets shorten both counts to `limit=1 budget=2`, then retain just the budget count, dropping its label if necessary. Review masked excerpts before sharing.

For stats, audit and timeline, `--out` requires POSIX directory descriptors and atomic hard-link creation (macOS/Linux). Choose an existing parent outside every input directory tree and every tree rooted at a direct input file’s parent. No path component may be a symlink. The report is published with mode 0600 and never overwrites an existing or concurrently created entry.
