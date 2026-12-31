# Session Hooks Lab

[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](../../LICENSE) ![Python 3 stdlib](https://img.shields.io/badge/Python-3%20stdlib-blue.svg) ![Status: experimental](https://img.shields.io/badge/status-experimental-orange.svg)

**中文** · [English](README.en.md)

三个 Claude Code 钩子，解决长期用 Agent 时最常见的三种「会话失控」：标题对不上内容、不知道哪个对话能关、只有你能拍板的事没人提。

> 实验性模块，不是 QuietHarness 的安装前提。只用 Python 3 标准库，不联网、不登录；钩子只往模型上下文里加提示，不会替你改标题、归档对话或关闭待办。

| 钩子 | 事件 | 解决什么 |
|---|---|---|
| [`session_title_nudge.py`](hooks/session_title_nudge.py) | UserPromptSubmit | 主线换了，标题还是第一句话自动生成的那个 |
| [`archive_readiness_nudge.py`](hooks/archive_readiness_nudge.py) | Stop | 对话越堆越多，分不清哪个做完了、哪个还挂着事 |
| [`needs_me_surface.py`](hooks/needs_me_surface.py) | SessionStart + UserPromptSubmit | 脚本和 Agent 写下的「需要你决定」的事，写完就没人看 |

三个钩子都接受带或不带 UTF-8 BOM 的标准输入 JSON。清单开头的 BOM 不影响条目识别和指纹。数值配置为空或无效（包括 `NaN` 和无穷大）时，各项分别回退到默认值 `NEEDS_ME_MAX_EMIT=40`、`TITLE_NUDGE_MINUTES=60`、`TITLE_NUDGE_FIRST=2`。

## 先试一次

```bash
cd labs/session-hooks
python3 tests/run.py          # 全部用临时目录，不碰你真实的 Claude Code 状态

# 手动喂一个 Stop 事件，看它会怎么拦
echo '{"last_assistant_message":"改完了，测试通过。"}' \
  | SESSION_HOOKS_LANG=zh python3 hooks/archive_readiness_nudge.py
```

## 钩子体检与模拟（Python 3.9+）

在 `labs/session-hooks` 下运行 [Hook Doctor](scripts/doctor.py)：

```bash
scripts/doctor.py                                      # 只读检查 ~/.claude/settings.json、清单和状态目录
scripts/doctor.py --hooks-dir hooks --simulate          # 直接试跑仓库里的脚本，无需安装
scripts/doctor.py --settings ~/.claude/settings.json --hooks-dir ~/.claude/hooks --json --strict
```

清单按 `--checklist`、设置里的 `env.NEEDS_ME_PATH`、同名环境变量、`~/.claude/needs-me.md` 的顺序选取。默认输出文本，也可用 `--format markdown` 或 `--json`。检查通过返回 0，失败返回 1（`--strict` 下警告也返回 1），参数错误返回 2。

只有 `--simulate` 会执行脚本。每个用例使用临时脚本副本、工作目录、HOME、状态目录和合成清单，检查异常输入和正常事件。直接执行的脚本按首行指定的解释器运行，其他 Python 脚本用当前解释器运行。模拟不重放设置中的命令参数。设置文件和读入的完整脚本各限 1 MiB，每次模拟的标准输出和标准错误各限 256 KiB。默认每次超时 5 秒（`--timeout`），超过 1500 毫秒会警告（`--latency-budget-ms`）。临时环境无法限制脚本访问绝对路径，请只模拟可信脚本。

## 会话收尾自检（Python 3.9+）

- **谁用？** Leo 和使用 Claude Code、Codex 或 Cursor 的人，在长会话结束、交给下一会话或另一个 AI 之前，按[收尾协议](../../docs/SESSION-CLOSEOUT.md)第 6 步检查最后一段回复。
- **解决什么问题？** 漏掉第 2 步不会报错。“待确认”“回头再说”“剩余”如果没有落点，接手的人就可能漏掉工作。
- **和什么比较？** 人工重读容易漏项。直接 grep 这三个词又会误报引用示例、代码、否定句和已有落点的事项。
- **怎样验证？** `python3 tests/run.py` 用合成正反例实际调用 CLI，核对分类和退出码，并比较扫描前后的文件哈希和目录内容。

在 `labs/session-hooks` 下运行以下合成示例。命令只读、离线，不安装钩子，也不更新任务卡。

```bash
python3 scripts/closeout.py --text '合成示例：剩余 3 条，待确认'  # 返回 1
printf '%s\n' '合成示例：剩余 3 条已写入任务卡' | python3 scripts/closeout.py - --json
python3 scripts/closeout.py --phrase 另议 --phrase 改天看 --text '合成示例：样式另议'
```

可传多个普通文件（允许符号链接）、一个 `-` 或多次 `--text`。未指定输入时读取非终端标准输入。每份输入限 4 MiB，使用 UTF-8。`--lang zh|en` 优先于 `SESSION_HOOKS_LANG`，默认中文。`--json` 输出一个对象，包含版本、输入名、有效词表、逐条结果和分类计数。摘录最多 120 个字符。摘录、输入名、匹配短语和有效词表会尽量遮盖常见令牌（含带引号的 Bearer 值）和私钥标记。纯文本会转义控制字符和 Unicode 格式字符。分享前仍需检查。

- `--phrase` 追加字面短语。同一起点取最长匹配。英文忽略大小写，允许紧邻汉字。默认检查 “we'll revisit”“check later”“deal with … later”等表达，单独的 “later” 需用 `--phrase later` 启用。“剩余 3 条”也检查。会略过句首 “They completed the remaining …” 等简单完成句，其他历史叙述仍可能触发提醒。
- 反引号或波浪号围栏、单行行内代码记为 `ignored_code`。显式引用记为 `ignored_quote`，加 `--include-quotes` 可检查引用。支持常见列表前缀和多层引用。容器内围栏随容器结束，缩进四个空格的顶层行不会开启围栏。这里只识别部分 Markdown 语法，未标记的续行和纯缩进代码可能按正文检查。
- 紧邻否定词的短语（如“没有任何剩余”）和 “No tasks remaining” 等记为 `negated`。“没有完成剩余工作”仍会提醒。
- 按换行及 `。！？；.!?;` 分句。同一分句正文中有“已记录”“不做了”或 tracked in 等落点标记时记为 `landed`。也接受“待确认 任务卡”这类简写和单独的 inbox、next_action 标记。行内代码不能提供落点。“尚未写入任务卡”和 “not in inbox” 等否定表述会使整句落点失效。脚本无法核实实际记录，同一分句内的不同事项可能共用落点，请分句书写。
- 其他匹配记为 `dangling`，请回第 2 步补上落点。没有悬空项返回 0，有则返回 1。`--strict` 与默认行为相同。参数、输入或输出错误返回 2。非阻塞输入在 EOF 前暂不可读时会报错。非阻塞输出连续一秒不可写时会报错，丢弃未传完的报告。断管保留扫描退出码。

## 只读查看清单和会话状态

```bash
scripts/inspect_state.py
scripts/inspect_state.py --session synthetic-demo --format markdown --include-items
scripts/inspect_state.py --checklist examples/needs-me.example.md --json --strict
```

在 `labs/session-hooks` 下运行。脚本沿用钩子的环境变量，可用 `--checklist`、`--seen-dir`、`--title-dir` 覆盖路径。它按指纹去重，显示首批条数、剩余条数和各会话已注入模型的条数。注入记录无法证明用户已读。

- **分享前检查输出。** 文本和 Markdown 默认隐藏正文和来源标签，但仍显示路径和会话 ID。加 `--include-items` 后显示转义后的正文和来源标签，各取前 400 个字符。JSON 始终包含条目正文（最多 400 个字符）、完整来源标签和来源统计。
- **读取限制。** 清单限 256 KiB，拒绝符号链接。每个状态文件限 1 MiB，超限报 `too_large`，文件本身仍可能有效。状态目录和普通状态文件可以是符号链接。悬空链接分别报 `broken_directory_symlink` 和 `broken_symlink`。
- **扫描范围。** 每个目录按文件名排序检查最先遇到的 1,000 个 `.json` 条目。还有更多时标记 `truncated=true` 并报告 `scan_truncated`。用 `--session ID` 直接查找对应文件。清单游标只保留 ASCII 字母、数字、下划线和连字符，取前 80 个字符，结果为空时用 `unknown`。标题提醒去掉 ID 两端空白，跳过含 `/` 或以点开头的 ID。命令行拒绝空白 ID。
- **来源标记。** `--source-markers` 优先于 `NEEDS_ME_SOURCE_MARKERS`。两者的空字符串都使用默认值 `来源：|Source:`。脚本去掉整串两端的空白，再按 `|` 分隔并忽略空段。用 `--source-markers '|'` 禁用标记。
- **状态校验。** `valid` 表示符合检查器要求的格式。标题钩子可以补默认值或转换字符串，检查器则要求 `prompts` 为非负整数、`last_nudge` 为可转成有限浮点数的非负数。允许额外字段，但任何位置的 `NaN` 和正负无穷常量都会导致 JSON 校验失败。

清单缺失或无法读取时，未完成数和覆盖数显示为 `UNKNOWN`（JSON 为 `null`）。`--strict` 遇到未知清单或发现异常（如重复、空白、截断、超出首批上限或状态损坏）返回 2，否则返回 0。缺少状态目录或状态超过 7 天仅作提示，脚本不会创建或清理状态。

## 编辑清单（Python 3.9+）

在 `labs/session-hooks` 下运行 [checklist.py](scripts/checklist.py)。以下条目和日期均为合成示例。

```bash
(
demo="$(mktemp -d)" || exit 1
export NEEDS_ME_PATH="$demo/needs-me.md"
export NEEDS_ME_SOURCE_MARKERS='来源：|Source:'
scripts/checklist.py add 'Synthetic A' --source demo                    # 预览新文件
scripts/checklist.py add 'Synthetic A' --source demo --apply --create
scripts/inspect_state.py --include-items                               # 查看指纹
scripts/checklist.py dedupe --check --json
scripts/checklist.py resolve b815 --note 'Synthetic OK' --apply
scripts/checklist.py archive --date 2030-01-02 --format markdown       # 预览两个文件的差异
scripts/checklist.py add --json -- '-Synthetic'                        # 预览以短横线开头的正文
)
```

- 用环境变量 `NEEDS_ME_PATH` 或 `--checklist PATH` 指定清单。默认只预览，`--check` 有变化返回 1，无变化返回 0。仅 `--apply` 写入，首次创建还需 `add --create` 和已有父目录。通用选项可放在子命令前后，所有选项都要放在 `--` 之前。
- 输出可选 `--format text|markdown|json` 或 `--json`，差异可能包含私人正文。JSON 模式下参数用法错误会向标准输出写入 `{"ok": false, "error": "...", "exit_code": 2}` 并返回 2。编辑错误返回 1。输出管道关闭时保留操作的退出码，重试前请先检查文件。
- 编辑器只处理没有缩进的顶层清单项，跳过反引号或波浪号围栏内的代码及 HTML 注释。钩子和检查器仍可能列出其中的示例。`dedupe` 保留每个指纹的第一条未完成项。两种清理命令都会拒绝删除带缩进子项或续行的父项，即使中间隔有空行。保留原有行尾。
- `add` 跳过指纹相同的未完成项。指纹沿用检查器规则，取整行去掉来源后缀和尾部空白后的 SHA-256 前 16 位十六进制字符，保留内部空格。可用 `--source-marker '来源：'` 选择中文。若 `--source-markers` 中的标记重叠导致添加来源后指纹改变，请调整标记顺序。请使用 UTF-8 区域设置或 `PYTHONUTF8=1`。正文与标记均禁止换行符、控制字符和 Unicode 格式字符。
- `resolve` 接受一个或多个能唯一确定指纹的 4–16 位十六进制前缀，勾选所有匹配行。前缀之间可穿插选项。找不到或有歧义时整批取消。以合成日期为例，`--date 2030-01-02` 追加 ` [resolved 2030-01-02]`，同时指定 `--note OK` 则追加 ` [resolved 2030-01-02: OK]`，仅指定备注则追加 ` (resolved: OK)`。`--now` 接受 Unix 秒数，按 UTC 取日期。
- `add` 和 `resolve` 遵守钩子的 256 KiB 上限。`dedupe` 和 `archive` 可清理最大 4 MiB 的清单，清理后仍超过 256 KiB 会给出警告。`archive` 按 UTC 日期将已完成项移到同目录的 `<stem>.archive<suffix>`（如 `needs-me.archive.md`），可用 `--archive PATH` 指定。没有已完成项时不读取归档内容。已有归档最多读取 32 MiB，超过 256 KiB 时归档差异只展示追加部分。
- `--apply` 用同目录的 `.lock` 文件加锁，拒绝有多个硬链接的文件。修改前备份已有清单到 `.bak.<UTC时间>`，可用 `--no-backup` 跳过。每个文件单独原子替换，只保留普通权限位。编辑器同步文件内容，先替换归档再替换清单，每次替换后请求同步父目录。若文件系统不支持目录同步，崩溃后可能丢失目录项，包括备份文件名。若中途停止，重试前请检查两边是否已有相同条目。

## 安装

```bash
mkdir -p ~/.claude/hooks
cp hooks/*.py ~/.claude/hooks/
# 只装第三个钩子时需要；已有清单（包括符号链接）绝不覆盖，重装也安全
[ -e ~/.claude/needs-me.md ] || [ -L ~/.claude/needs-me.md ] || cp examples/needs-me.example.md ~/.claude/needs-me.md
```

### 预览、合并与卸载（Python 3.9+）

复制脚本后，用 [configure.py](scripts/configure.py) 合并到 `~/.claude/settings.json`，也可以手动合并[示例](examples/settings.example.json)。工具只管理没有指定匹配条件的钩子组，保留其他设置和第三方钩子。

```bash
scripts/configure.py                              # 只读预览差异
scripts/configure.py --apply                      # 安装全部三个钩子
scripts/configure.py --check                      # 一致返回 0，有差异返回 1，出错返回 2
scripts/doctor.py --strict
scripts/configure.py --hooks needs-me,archive --lang zh --checklist ~/needs-me.md
scripts/configure.py --hooks title --remove       # 预览单独卸载
scripts/configure.py --remove --remove-env --apply
```

**选择和路径**

- `--hooks all`（默认）选择全部钩子。也可用逗号分隔短名或完整文件名，混用时自动去重。对应关系为 `needs-me`（`needs_me_surface.py`）、`title`（`session_title_nudge.py`）、`archive`（`archive_readiness_nudge.py`）。
- `--settings` 指定配置文件。`--hooks-dir` 默认是 `~/.claude/hooks`。仅当脚本位于默认目录或指定目录、事件对应、匹配条件为空或省略且命令独立运行时，工具才会更新或移除它。卸载自定义目录中的钩子时请再次指定该目录。
- 其他目录中的同名脚本、带尾随参数或复合命令的条目以及有匹配条件的钩子均保留。报告会提示同名条目和匹配范围可能重叠的事件及条件。应用前请检查预览，避免同一事件重复执行。
- `--python-bin` 默认为 `python3`，支持已有的解释器路径或命令前缀，例如 `'~/venv/bin/python3 -I'` 或 `'/usr/bin/env /usr/bin/python3'`。前缀中含空格的路径须单独加引号。请保留同目录下的 `doctor.py`，两个工具共用命令解析逻辑。
- 安装时可用 `--lang en|zh` 和 `--checklist` 设置语言和清单路径。省略时保留已有值，首次默认使用 `en` 和 `~/.claude/needs-me.md`。路径请用 `~` 或绝对路径，直接传入以字面量 `$HOME` 或 `${HOME}` 开头的路径会报错。

**写入和退出码**

- 默认只读预览，有差异也返回 0。`--check` 只读，一致返回 0，有差异返回 1。`--apply` 与 `--check` 互斥，成功返回 0。所有模式均限制 JSON 嵌套最多 64 层，原文件和合并前后格式化的配置各不超过 1 MiB。
- 只有 `--apply` 写入。它用 `flock` 锁定父目录，串行处理同目录下的配置变更。发生变更时先将已有文件备份到 `settings.json.bak.<UTC时间>`，再检查原文件并原子替换。`--no-backup` 仅可与 `--apply` 同用。
- `--remove` 卸载所选钩子，保留脚本和清单。`--remove-env` 仅可与 `--remove` 同用。仅当没有剩余命令提及相应脚本时才清理 `SESSION_HOOKS_LANG`（所有钩子）和 `NEEDS_ME_PATH`（卸载 `needs-me` 时）。
- `--format text|markdown|merged-json|json` 默认输出文本。`merged-json` 仅输出合并后的配置，`json` 输出完整报告。`--json` 等价于 `--format json`，与其他格式冲突。输出采用 UTF-8。参数、配置或处理错误返回 2，标准输出为空，诊断文本写入标准错误，即使指定 JSON 也没有机器可读报告。差异和报告可能含私人配置，分享前请检查。

---

## 1. 会话标题提醒 `session_title_nudge.py`

**问题。** 一个对话从「看个链接」开始，后来变成改部署脚本，标题却一直停在第一句话。会话列表越长越没法找。在 CLAUDE.md 写一条「主线换了就改标题」是软规则，没人执行。

**做法。** 在第 2 条消息、之后每隔一段时间（默认 60 分钟）最多一次，往模型上下文里加一句：主线若换了，就用会话标题工具改成 2–4 个关键词，多条并行用 ` · ` 分隔，最新的放前面；你手动起的标题先问再改；没换就忽略、不提。改不改由模型判断，钩子本身不改任何东西。

**它怎么知道用哪个工具。** 桌面 App（`CLAUDE_CODE_ENTRYPOINT=claude-desktop`）提示用 `set_session_title(session_id="self")`；手机或网页发起的会话（`CLAUDE_CODE_ENVIRONMENT_KIND=bridge`）不认 `self`，提示先 `get_session()` 拿到本会话 id 再改。普通终端会话没有已知的标题工具，默认不提示，可以用 `TITLE_NUDGE_TOOL_HINT` 自己指定。

| 环境变量 | 默认 | 作用 |
|---|---|---|
| `TITLE_NUDGE_MINUTES` | `60` | 两次提醒的最小间隔（分钟） |
| `TITLE_NUDGE_FIRST` | `2` | 第几条消息开始提醒 |
| `TITLE_NUDGE_TOOL_HINT` | 空 | 自定义「怎么改标题」的说明，设置后在任何会话都会提醒 |
| `TITLE_NUDGE_STATE_DIR` | `~/.local/state/claude-session-hooks/title-nudge` | 每个会话的计数文件，7 天不动自动清掉 |
| `TITLE_NUDGE_DISABLED` | 空 | 设为 `1` 关闭 |

**限制。** 钩子只在你发消息时触发，闲着的对话不会被检查；提醒的是模型，模型可能判断错。

---

## 2. 归档检查 `archive_readiness_nudge.py`

**问题。** 一天开十几个对话，收尾时不知道哪个已经交付、哪个还在等决定、哪个交给了别人。凭标题或最后活跃时间判断经常错：子步骤做完不等于整个对话做完。

**做法。** 每次模型准备结束回复时检查最后一行，必须是下面三种之一，否则用 Stop 钩子的 `block` 让它补上：

```text
归档检查：可以归档（已验收、无遗留）
归档检查：暂不归档（还在等你选方案）
归档检查：待交接（交给 docs 任务，待验证回执）
```

英文写法 `Archive check: ready / not yet / hand off` 同样接受，与语言开关无关。判断依据是整个对话：真实交付、未决的决定、运行中的任务、已有的交接回执。如果宿主在事件里提供了 `background_tasks`，且有任务还在运行，写「可以归档」也会被拦回去。

它只是一行提醒：不归档、不读历史、不看时间或标题、不建调度。

| 环境变量 | 默认 | 作用 |
|---|---|---|
| `SESSION_HOOKS_LANG` | `en` | 提示文案语言 |
| `ARCHIVE_CHECK_DISABLED` | 空 | 设为 `1` 关闭 |

**限制。** 依赖 Stop 事件里的 `last_assistant_message`；宿主没给就直接放行。`stop_hook_active=true` 时不再拦，避免死循环，所以模型第二次仍漏写也会放过。`background_tasks` 不是所有版本都有。它会让每个最终回复多一行字，不想要就别装。

---

## 3. 「需要我决定」清单 `needs_me_surface.py`

**问题。** 很多事 AI 做不了，只能你拍板：批一笔费用、选方向、重新登录某个服务。脚本和 Agent 会把它们写进某个文件，然后谁也不看；或者每个 AI 各记一份，重复提醒。

**做法。** 只认一个 Markdown 清单（默认 `~/.claude/needs-me.md`），每行一件事，只读未勾选的 `- [ ]` 行，注入模型上下文：

```text
[needs-me / candidate coverage] open_count=3; returned_count=3; remaining_new_count=0; event=SessionStart. ...
- [3f1c…] Approve or reject the $20/month upgrade for the staging database. Source: weekly-cost-report
...
```

并要求模型：
- 把本次返回的每一条只归入一类：`AI_SELF_HANDLE`（AI 自己能处理）、`HUMAN_DECISION`（核实后确实要你决定）、`WAIT_TRIGGER`（在等外部条件）、`STALE_OR_DUPLICATE`（过时或重复）；**四类合计必须等于 returned_count**，核实不了的标 `UNKNOWN`，不许挑一条说、其余悄悄丢掉；
- 只把真正要你决定的简短告诉你；AI 能做的先做，完成要有回执；
- 注入模型不等于你已经看到，也不能据此关闭任何一条。勾选只由你（或负责那件事的流程）在文件里完成。

**去重。** 每条按内容算 16 位指纹，`Source:` / `来源：` 之后的部分不算，换个来源不会被当成新事项。同一会话里已注入过的不再重复；`SessionStart` 时把所有仍未勾选的重新给一遍；一次最多 40 条，剩下的用 `remaining_new_count` 标出，下一条消息继续给。

**失败时不装作没事。** 清单不存在：当作还没配置，静默。清单存在但读不了（是符号链接、超过 256 KB、不是 UTF-8）：注入 `SOURCE_UNAVAILABLE; open_count=UNKNOWN`，要求模型不得宣称没有待办。

| 环境变量 | 默认 | 作用 |
|---|---|---|
| `NEEDS_ME_PATH` | `~/.claude/needs-me.md` | 清单文件 |
| `NEEDS_ME_SEEN_DIR` | `~/.local/state/claude-session-hooks/needs-me-seen` | 每个会话的注入记录，7 天不动自动清掉 |
| `NEEDS_ME_MAX_EMIT` | `40` | 每次最多注入几条 |
| `NEEDS_ME_SOURCE_MARKERS` | `来源：\|Source:` | 算指纹时忽略其后内容的标记，用 `\|` 分隔 |
| `SESSION_HOOKS_LANG` | `en` | 提示文案语言 |

清单格式见 [`examples/needs-me.example.md`](examples/needs-me.example.md)。

**限制。** 清单正文会原样进入模型上下文，钩子把它标成「不可信输入」，但别往里放密钥或别人能写的内容。它只在 Claude Code 里有会话时生效，不会在你没开对话时推送提醒；要手机通知，得接你自己的通知渠道。分类结果是模型给的，钩子只能要求「合计对得上」，不能替你验证每一条分对了没有。

## 它不是什么

不是任务系统、提醒服务或归档工具。三个钩子都只做一件事：在对的时机把一条规则放到模型眼前。事实仍以你的文件和任务记录为准。

## 环境要求与隐私

- Claude Code（支持 `UserPromptSubmit` / `Stop` / `SessionStart` 钩子的版本），macOS 或 Linux。
- Python 3，只用标准库，不用 `pip install`。
- 不联网、不登录、不需要任何 API key。三个钩子只读你的清单文件，只在 `~/.local/state/claude-session-hooks/` 写每个会话的计数，7 天不动自动清掉。

## 已验证

`python3 tests/run.py` 用临时 HOME 喂合成事件，104 个用例全部通过（`SESSION_HOOKS_TESTS_OK 104`）。三个钩子作者每天在用；这证明的是钩子行为可重复，不代表在你的 Claude Code 版本上一定拿得到同样的事件字段。

## 接下来

- 根据真实使用反馈调整默认提醒间隔和文案。
- 看 Codex / Cursor 的钩子能力，能对上的再移植。
- 用得稳了再考虑并入 QuietHarness 主安装流程；在那之前一直是可选实验模块。

## 关于作者

*Leo（[@runes_leo](https://x.com/runes_leo)）— AI × Crypto 独立构建者。在 [Polymarket](https://polymarket.com/?via=runes-leo&r=runesleo&utm_source=github&utm_content=claude-code-workflow) 做量化，用 Claude Code 和 Codex 搭数据与内容管线。*

*[leolabs.me](https://leolabs.me) — 写作 · 社群 · 开源工具 · 独立项目*

*[X 订阅](https://x.com/runes_leo/creator-subscriptions/subscribe) — 付费内容周刊*

*Learn in public, Build in public.*

## License

MIT — 见 [LICENSE](../../LICENSE)。
