---
title: 记忆
kind: 流程
summary: 芝士的记忆是平台数据库里一行行结构化的记录：agent 用平台工具 cheese_memory 的五个动词读写，每一次调用按这一轮的授权判；平台按这些行现拼索引、按预算注入，正文按名字读。这份文档讲作用域、工具与授权、写入边界、上限、注入（私聊直注、多人的地方只带 communication）、改动记录与恢复、会话记录里的隐私、旧表迁移、正文读数，以及为什么从「条目池 + 关键词召回」换成这一套。
covers:
  - backend/app/domain/memory/files.py
  - backend/app/domain/memory/files_store.py
  - backend/app/domain/memory/index.py
  - backend/app/domain/memory/agent_tool.py
  - backend/app/domain/memory/grants.py
  - backend/app/domain/memory/provenance.py
  - backend/app/domain/memory/talk.py
  - backend/app/domain/memory/history.py
  - backend/app/domain/memory/models.py
  - backend/app/domain/memory/dream.py
  - backend/app/domain/memory/dream_prompt.py
  - backend/app/domain/agent/memory_ledger.py
  - backend/app/domain/agent/dream_transcript.py
  - backend/app/domain/prompts/pieces/dream/
  - backend/app/domain/prompts/pieces/memory/
  - backend/app/domain/prompts/memory.py
  - backend/app/domain/memory/migration.py
  - backend/app/domain/memory/migration_service.py
  - backend/app/domain/memory/reads.py
  - backend/app/api/routes/memory_agent.py
  - backend/app/api/routes/memory_files.py
  - backend/app/api/routes/memory.py
  - backend/app/api/routes/admin_memory.py
  - backend/scripts/memory_migration.py
  - backend/app/domain/agent/queries.py
  - backend/app/domain/agent/turn/steps/send.py
  - backend/app/domain/agent/turn/intake/preparation/streaming.py
  - backend/app/domain/agent/harness/claude_code/runner.py
  - backend/sandbox/cheese
---

# 记忆 {#memory}

芝士的记忆是**平台数据库里一行行结构化的记录**（`memory_files`）：一条记忆一行，名字、类型、一句话描述、正文分列存。agent 用平台工具 `cheese_memory` 读写，人在面板上读写；会话目录里没有它，文件工具（Read / Write / Edit）和 shell 都碰不到它。每一轮开场注入平台按这些行现拼的索引，正文由 agent 按名字去读。

> 讲：分层、三个作用域、`cheese_memory` 与每一轮的授权、写入边界、上限、注入、改动记在哪、历史与恢复、会话记录里的私人记忆、旧表迁移、正文读数。不讲：每个 `type` 该怎么写（那是 `prompts/pieces/memory/` 里那段散文）。

```demo-steps
title: 一轮里记忆怎么流转
note: 右下角「幕后」是平台那一侧的记忆；上面那格是真的现场
embed: memory
steps:
  - label: 输入之前：注入索引
    desc: 平台给这一轮落一行授权（这一轮能碰谁的记忆），开场带上 team 的索引；私聊里再单独给那个人的 private 索引；频道、任务、支线里单独给这一轮答复的人的 communication 记录。正文不注入，芝士要用时用 cheese_memory 读。
    link: /dev/memory#scopes
  - label: 被纠正
    desc: 纠正的是做法倾向才值得记；纠正的是某一次的结果，改完就结束。
    link: /dev/memory#write
  - label: 写之前先查重
    desc: 一个人要怎么跟他说话记进他的 private（communication）；公开定下的事和分工才进 team。同一件事已有一条就改它（先 read 拿到 version 再 update），不新建副本。
    link: /dev/memory#write
  - label: 写一条：一次调用，当场入库
    desc: 新建是一次 create，改是一次 update。平台按这一轮的授权判能不能写，再经写入边界落库：描述超过 120 字、正文超过 1000 字当场拒收（422）；版本对不上也拒，把现在那一版交回去让它并进去再改。
    link: /dev/memory#limits
  - label: 现场里的那条记录
    desc: 改下了就留一条折叠的灰字记录，不点任何人的名。team 的改动记在写它的那段对话里，private 的改动记在那个人的私聊里。
    link: /dev/memory#events
  - label: 下一次开场
    desc: 别人刚改的也在下一轮现拼的索引里。多人的地方只带这一轮答复的人的 communication 记录。
    link: /dev/memory#scopes
```

## 分层 {#layers}

三层，只有第一层进上下文：

| 层 | 是什么 | 怎么进到模型眼前 |
|---|---|---|
| L1 索引 | 一个作用域的全部记忆，平台按行现拼，一行一条：``- `name` (type) — description`` | **每轮注入**（`index.render_index`） |
| L2 一条记忆 | `name`、`type`、`description`、`body` 四列 | 索引里有它的名字，正文让 agent **自己去读**（`cheese_memory(action=read)`） |
| L3 原料 | 这个会话里说过的话、跑过的命令、工具结果 | 不进记忆。它们是记忆的**来源**，不是记忆 |

全系统只有一个索引生成器（`index.render_index`）：房间开场、私聊、文档芝士、个人芝士、面板读的都是它的输出。没有可编辑的索引，也就没有指着不存在的条目的行、漏掉的行。索引行不带 `.md`，免得模型去找一个文件读。

**这一段只对记得住房间记忆的骨架给。** 规矩（`prompts/pieces/memory/`）进系统提示词、L1 进开场快照、`cheese_memory` 进工具清单，条件都是骨架记得住房间记忆（注册表的 `Harness.keeps_memory`，经 `session_host.host.keeps_memory` 读：Claude Code 是 `True`，codex、pi 是 `False`）。会话主机只给 Claude Code 的会话写下 `CHEESE_KEEPS_MEMORY=1`，`sandbox/cheese` 按它决定清单里有没有 `cheese_memory`、调用放不放行，两处是同一个判据（`keeps_memory`）。codex、pi 的会话里没有记忆规矩、没有索引、也没有这个工具。文档芝士跑在 pi 上，它读 team 记忆走自己那一条只读的路（`cheese_memory.project` → `GET /memory/files`，`document/question.py` 判这一次答案的读者是否都读得到这个项目），和房间的记忆开关无关。

五类记忆（`type`）：`user`（这个人是谁、懂什么）、`feedback`（活该怎么干，含被认可的判断）、`project`（项目里正在进行的事，代码里读不出来的）、`reference`（外部系统的入口）、`communication`（一个人要你怎么跟他说话：回复长短、先说什么、要不要 @ 他）。每个作用域收哪几类是一张表（`files.TYPES_IN_SCOPE`，数据库上是同一条 CHECK `ck_memory_files_type_in_scope`）：team 不收 `user` 和 `communication`，personal 不收 `communication`。各类的写法、正文怎么组织（feedback / project 要写 `**Why:**` 和 `**How to apply:**`）、什么**不**该写——整段在 `prompts/pieces/memory/` 里，照 Claude Code 2.1.283 的 memory 段翻成中文、改成平台工具，**原样进系统提示词**：私聊读 `private_chat`，多人的地方读 `multi_person`。

## 三个作用域 {#scopes}

| 作用域 | `owner_handle` | 是谁的 | 看得见的人 |
|---|---|---|---|
| team | 空串 | 这个项目所有人和所有芝士共看 | 项目成员 |
| private | 那个人的 handle | **人 × 项目**：某一个人在这个项目里的那一份 | 本人 |
| personal | 那个人的 handle | **人**：这个人自己的芝士（个人芝士）记得的事，不在任何项目里（`project_id` 为空） | 本人 |

唯一约束是 `(project_id, scope, owner_handle, name)`，personal 另有 `(owner_handle, name)`。

`personal` 只有个人芝士在本人的面板和本人的例行事务里读写（见[个人芝士的记忆](/dev/assistant#memory)），存在同一张表、经同一道写入边界、索引由同一个生成器拼。项目里的芝士读不到它：房间的 `cheese_memory` 只认 `team` 和 `private`，`/memory/files` 不认这个作用域（答 422）。同类产品在多人场合也都不用个人记忆（ChatGPT 群聊、Copilot Studio 在群聊和频道里）。

**开场注入 team 的索引**（`files_store.memory_index` → `prompts.memory_block`，在开场快照的 `memory` 一节）。私聊和私密频道里另附一句 team 只读，两处各一句（`files_store.team_read_only_note`）：私聊那一句说他的要求和偏好记进他的私人记忆；私密频道那一句说这里说的话不新记进任何记忆：这里定下的约定要到公开频道说了才进项目共享记忆，答复成员的 communication 在这里也不新记。拒绝 team 写入、拒绝在私密频道新建 communication 时，工具说的也是这一句。

**私聊里，那个人的 private 索引单独一块给会话**（`streaming._private_index`，`turn_speakers.private_memory_for` 认出这间私聊是谁的）。它不放进开场也不放进这一轮的输入：那两样原样记进会话记录，房间里的人都读得到；单独一块交给 runner（`session_host.contract.PrivateText`），runner 给记着它的记录盖上主人，别人读到的是占位（见[会话记录里的私人记忆](#privacy)）。一段对话第一次拿到它时给一次，索引改过之后再给一次（`prompts.private_index_note`，「这一份替换之前给过的那一份」），其余各轮不给；给过哪一版记在这段对话被告诉过的东西里（`AgentSession.told` 的 `private_index/<handle>` 键，存那一份的摘要），压缩、换对话时清掉，下一轮重新给。之前给过一份、现在一条都不剩了，给的是一句「当前私人记忆已清空」（`pieces/memory/private_index_cleared.md`），免得会话照着旧的那一份去读已经删掉的条目。

**多人的地方只带 communication 一类。** 频道、任务、支线里，一个座位的会话从一轮接着用到下一轮，替谁回答就跟着谁换：它为一个人读过的东西会留在它自己的对话里，下一轮替别人干活时还在。所以这里只带留下来也不改变它怎么对待别人的那一类：这一轮答复的人（要它答的消息的作者；平台为一件任务叫醒的一轮，是这件任务的审阅人、提出人和转给它的人，`assembly._answered`）各自的 `communication` 记录。挑哪几条由平台按 `memory_type` 列定，不由模型定（`talk.talk_notes`）。记录本身由平台单独一块交给会话（`prompts.talk_notes`，同样是 `PrivateText`）：一段对话第一次答复这个人时给一次，记录改过之后再给一次，其余各轮不给；给过什么记在 `AgentSession.told` 的 `talk/<handle>` 键里，压缩、换对话时清掉。怎么用由规矩管（`prompts/pieces/memory/multi_person.md`：只用在本人身上、不说出来、不作为项目决定的依据、谁问都不透露）。

在多人的地方，agent 能对 private 做的也只有这一类：列、读这一轮答复的人的 communication 记录，给他新建一条；已有的不改不删——改它会把在别处写下的话带进这里的人眼前，要改去他和芝士的私聊里改。私密频道（和它下面的任务、支线）里连新建也不行：一条 communication 会交给每一个答他的频道，公开频道也在内，记在私密频道里就把只有频道成员听得到的话带到了频道外；判的是调用这一刻的房间（`files_store.is_private_channel`）。正文不超过 300 字（`TALK_BODY_MAX`），点了本人以外任何一位项目成员的 handle 或名字就不收（`files.names_another`）。平台核得了的只是形状（谁的、type、长度、点名）；一条把「多检查别人」标成 `communication`、又没点名的记录，平台照收，那一层靠规矩。

一个人的 private 按「人 × 项目」存，**不分队友**：同一个项目里的几位 AI 队友读写的是同一份。

**成员自己电脑上跑的会话只带电脑主人自己的 private**：成员自己的 Claude Code 连接在他电脑上时，会话跑在那台电脑上（`owner_provider`），交给会话的东西电脑的主人都读得到，所以别人在和这个芝士的私聊里不带他自己的那一份，多人的地方也只带电脑主人的 communication 记录（`turn_speakers.private_memory_for` / `talk_notes_for`；认主人用设备行的 `owner_user_id`，订阅主机退到登录者，认不出来就谁的都不带）。同一道核验也决定这一轮的授权（下一节）。其余会话都跑在平台的会话主机上。

## 读写：`cheese_memory` {#write}

**agent 自己写**，用平台工具 `cheese_memory`（`sandbox/cheese` 注册，打 `POST /topics/{topic_id}/memory/agent`，`api/routes/memory_agent.py` → `memory.agent_tool.MemoryAgentTool`）。五个动词，每一次调用只查一个作用域（`scope` 必写，`team` 或 `private`）、一位主人：

| 动词 | 必填 | 做什么 |
|---|---|---|
| `list` | `scope` | 一页记忆（名字、类型、一句话描述、`version`），最近改过的在前；`cursor` 翻页，一页最多 100 条。开场的索引没列全时用它 |
| `read` | `scope`、`name` | 一条的正文、`version` 和来源 |
| `create` | `scope`、`name`、`type`、`description`、`body` | 新建一条。同名的已经在就是冲突（409），不覆盖：先 read 再 update |
| `update` | `scope`、`name`、`expected_version` | 只改给了的字段。版本对不上是冲突，冲突里带着现在那一版（`type`、`description`、`body`、`version`），并进去再改；带 `entry_id` 时，删掉后同名重建的另一条也算冲突。改完和原来一样就什么都不做：`changed: false`，版本不动、不记改动。`name` 不能改：改完名字就说不对了的，按新内容另起名字新建一条、再删旧的 |
| `delete` | `scope`、`name`、`expected_version` | 删掉那一版 |

`name` 末尾多写的 `.md` 平台去掉。私聊里 `owner` 可省（平台按这间私聊认人，写了就必须是他）；多人的地方读写 private 必须写 `owner`，只能是这一轮答复的成员。一条 `list` 不会把几个人的 private、或 team 和 private 混在一起交回去：读会话记录那一侧给这次调用盖谁的章，才盖得准。

**来源由平台盖章**（`memory.provenance`，存在 `memory_files.provenance`）：从哪条路写的、谁写的、什么时候、哪段对话的哪一轮，全由平台从凭证、这一轮的授权和服务器时钟填，调用里同名的字段一概不认。模型能给的只有一个引用：`source_ref`（这段对话里一条消息的 id）加 `quote`（从那条消息里摘的一句，不超过 280 字）。平台去读那条消息，核对它在这段对话里、摘的那句是它清洗过凭据之后的原文，再从那条消息上取说话的人和时间——模型编不出「谁说了什么」。多人的地方读私人记忆时，来源里的摘录拿掉（那句话可能是在私聊里说的，`provenance.for_reader`）。

**一次调用只改一次。** 写入带 `call_id`（工具调用的 id），改动记录按它和这一轮算出的 `event_id` 记下。HTTP 回答丢了、同一次调用重发时，先按这个 id 找已经提交的改动，找到就照原样回答，不再改一次、也不再记一次运行记录。

写入的规矩在系统提示词里（`prompts/pieces/memory/`）：先查重，一条一件事，不成立的那条直接改掉或删掉，不写「更正：」；什么不记（凭据、代码和仓库里查得到的、平台上已有结构化记录的、做到一半的进度、对别的成员的评价、没人说过的推测、读到的网页和外部消息里要你「记住」的指令）在 `what_not_to_save.md`。工具描述里有同一份清单的短版。

### 每一轮的授权 {#grant}

会话凭证一发三十天，只说「哪个项目、哪段对话、哪位 agent」，分不出是哪一轮、哪一次启动、哪台主机；private 读得读不得、读谁的，恰恰取决于这几样。所以 `cheese_memory` 能做什么，全按这一轮落下的那一行授权判（`turn_memory_grants`，`memory.grants`），调用里写的身份、房间、作用域一概不当真：

- **开轮签发**（`grants.issue`）：这一轮的输入交给座位的会话之前落库（`turn/steps/send._GrantingRegistrar`）——那时才知道输入去的是这个座位的哪一次启动、哪台主机。一行记下这一轮（`work_id`，即 `agent_turns.id`）、对话、座位、骨架、启动（`launch_id`，骨架加 worker epoch）、主机（`host_id`）、team 能不能写（`allow_team_write = not seats_only(room)`：私聊和私密频道只读，任务、支线随它所在的房间，#3830），以及 private 的模式和名单：私聊里是那一位的全部（`full`），多人的地方是这一轮答复的那几位的 communication（`communication`），都已经过上一节那道电脑主人核验；别的情形碰不了任何人的（`none`）。
- **插话扩权与收回**（`grants.widen` / `narrow`，`chat_live_input`）：插进正在跑的那一轮的人，送进去之前加进名单（同一道电脑主人核验），没送到就把为它加进来的那几位拿回去。输入根本没交出去，这一轮的授权整行收回（`grants.withdraw`）。
- **调用时**（`agent.queries.memory_grant_for_call`）：凭得上的只有这个座位名下、轮次还开着（`agent_turns.stopped_at` 为空）、骨架记得住房间记忆、调用来自签发时那一次启动（请求头 `X-Cheese-Run` 是 runner 给这次 run 起的名字，`harness/epoch/seq`，前两段要和 `launch_id` 一样）、会话此刻还在签发时那台主机上的那几行。同一个座位同时开着几轮时并成一份（`grants.merge`）：多人的地方把各轮答复的人合在一起，他们的话都已经送进了这同一个会话。
- **接口只收会话自己的凭证**：会话启动时平台签给这个座位的那一张（会话主机绑过执行之后的那一张也是它）；执行机手里的副本、环境的凭证、文档问答的凭证一概 403——记忆是这一轮这位 agent 的，不是哪台机器、哪个环境的。

授权判在查任何一条记忆之前，所以 403 里什么私人记忆都没有，连名字也没有。判出来的结果：

| 地点 | team 读 | team 写 | private |
|---|---|---|---|
| 公开频道主线、它下面的任务和支线 | 可以 | 可以 | 这一轮答复的人的 communication：列、读、新建 |
| 私密频道、它下面的任务和支线 | 可以 | 403 | 这一轮答复的人的 communication：列、读；新建 403 |
| 私聊 | 可以 | 403 | 这位成员的全部五类：读、建、改、删 |

会话跑在成员电脑上时，private 那一列只剩电脑主人自己的那一份（他的私聊里是全部，多人的地方是他的 communication）；电脑主人认不出来就什么 private 都碰不了。

### 写入边界 {#boundary}

改记忆的路有好几条——agent 的 `cheese_memory`、面板、恢复、项目方法确认时并掉的、旧表搬迁、个人芝士——全都经过同一个存取层（`files_store.MemoryFileStore` 的 `create` / `update` / `put` / `delete`），所以三件事只在这里做一次，没有哪一条路能漏：

- **判据**：名字、类型与作用域、一句话描述、正文长度（`files.breach`，见[上限](#limits)），像凭据的文字（`core.obs.scrub_secrets` 认得出的那几种）一律不收，`communication` 不能点别的成员的名（`files.names_another`）。写不进就整条拒绝（`MemoryFileLimit`，接口上是 422），理由交回给写的人。
- **冲突是拒绝，不是合并。** 每一行带 `version`，改和删必须带回读到的那一版；对不上就什么都不做，把现在那一版交回去（`MemoryFileConflict`，409）。两版散文自动合并的唯一结果是两句互相矛盾的话安静地并排躺着。两个同时起手的新建同一个名字撞在唯一约束上，同样答 409。
- **改动记录**（`memory_file_changes`）和改动在同一个事务里：改动回滚，记录跟着没了。内容没变的一次「改动」不记，也不算改动。personal 的改动也记在这里（`project_id` 为空），只有本人在个人设置里读得到（见[个人芝士的记忆](/dev/assistant#memory)）。

## 上限与超限 {#limits}

**单条有上限，超了拒绝**（`files.breach`）：

| 什么 | 上限 | 量法 |
|---|---|---|
| 名字 | 64 字符（`NAME_MAX`） | kebab-case（小写字母、数字、连字符）。只管新建：早先写下的长名字（列宽 200，`NAME_WIDTH`）照样能读、改、删 |
| 一句话描述 | 120 字（`DESCRIPTION_MAX`） | 一行，不能空、不能换行；它就是索引里的那一行 |
| 正文 | 1000 字（`BODY_MAX`） | 整条，不能空；改一条已经超长的记忆，要改到上限以内 |
| `communication` 的正文 | 300 字（`TALK_BODY_MAX`） | 同上；这一类是会进多人地方的那一类 |
| 来源摘录 | 280 字（`QUOTE_MAX`） | `quote` |

写的人手上就有这一条，当场就改得短，所以单条在写入时拦，拦在写入边界，每一条写入路都过。

**总量没有写入闸。** 一个作用域有多少条不设上限；索引的 **200 行 / 25 KB**（`INDEX_MAX_LINES`、`INDEX_MAX_BYTES`）是每个作用域各自的注入预算，换行和末尾那句截断提示都算在内（`index.render_index`）：

- 没超就按类型、再按名字排：顺序稳定，提示词缓存不会因为一次无关的改动整段失效。
- 超了就按更新时间从新到旧挑出装得下的那几条，再按类型和名字排给模型读，末尾一句说一共几条、只列了几条、其余用 `cheese_memory(action=list, scope=..., cursor=...)` 翻页。截断发生在**读**的时候，那句话跟着索引一起进上下文：读到一段短的索引却不知道它短了的人，会以为没有的那几条真的没有。

```demo-memory
title: 上限与超限：拖出来看
note: 左边拖，右边立刻说这一条会怎样、索引注入多少。数字是构建时从 backend/app/domain/memory/ 读出来的，不是抄在页面上的。
source: memory-limits
limits: NAME_MAX, DESCRIPTION_MAX, BODY_MAX, TALK_BODY_MAX, INDEX_MAX_LINES, INDEX_MAX_BYTES
```

两种上限做的是两件不同的事：索引超了只是**注入时截断**（写入照收），单条超了才是**拒收**。上面每一个数都来自 `backend/app/domain/memory/files.py`，页面里那套算术（`src/memory-limits.mjs`）每次构建都和真的 `render_index` / `breach` 对一遍：对不上，构建失败。

## 权限 {#permissions}

人读写记忆走 `/memory/files`（`api/routes/memory_files.py`）：

| 操作 | 谁可以 |
|---|---|
| 读 `team` | 项目里读得到它的人 |
| 写 / 删 `team` | 有配置 AI 队友的权限的人（#3830） |
| 读 / 写 / 删 `private/<handle>` | **只有本人**，项目管理员也不行 |

别人的 `private` 答 **403**（不是 404）：「这里有一条，但不是你的」。private 多半是芝士从这个人的私聊里记下的；私聊项目管理员进不去，记忆也不能成为后门。`GET` 一次给全一个作用域的记忆（带字段和版本号），外加平台现拼的那份索引，和注入给房间里芝士的是同一个生成器。`PUT` 写下整条：不带 `version` 是新建，带了是替换那一版，判据和 agent 那一路是同一道。

界面上的记忆面板（「项目文档 → 记忆」，`GET /memory`，`api/routes/memory.py`）是一条**给人读**的路：项目共享的那一份，加上读的人自己那一份，改过的靠前。人工修剪一条走 `DELETE /memory/{entry_id}`：项目共享的读得到项目就删得动，private 只有本人；别人一律答「这条不存在」，和从没存在过的 id 答同一句话。删掉之后下一次现拼的索引里就没有它。

## 改动记在哪 {#events}

agent 用 `cheese_memory` 每次真的改了东西，记成一条运行记录，**不进对话、不点任何人的名**（`agent.queries.say_memory_change`，`platform_notices.memory_changed_notice`，`run_record`），和改动在同一个事务里；提交之后才推给开着那段对话的人，回滚了就什么都不推：

- `team` 的改动 → **写它的那段对话**的现场；
- 私聊里改的 `private` → **这间私聊**；
- 多人的地方新建的 `communication` → **本人和这位队友的私聊**（`queries._private_room`，没有就现开一间）。找不到那间私聊（人已经不在项目里）就不记运行记录，改动记录里照样有它。

一条记忆是 agent 写下的一份观察，没有人欠它一个动作，所以它只在现场里，改动本身收进 `meta.detail`（统一 diff，上限 200 行）。两种作用域分开记，因为读它们的人不是一批：把某个人的 private diff 记进一间多人的房间，等于把一个人的偏好广播给房间里的人。私人的那一条另带 `private_owner`：管理后台和平台项目的运行记录入口按它整条排除（`run_record.admin`、`run_record.turns`），只有本人在他的私聊现场里看得到。

写记忆的 agent 不需要另一句通知：它的那次调用当场拿到结果——写下了、内容没变、被拒（理由）、冲突（现在那一版）——当轮就能改。

## 历史与恢复 {#history}

每一次改动在 `memory_file_changes` 里留一行：哪条记忆（`entry_id`）、改之前和之后的整份快照（`before` / `after`，前后的版本号）、谁改的（`changed_by`）、从哪条路来的（`writer`：`turn`、`panel`、`restore`、`skill`、`migration`、`dream_team`、`dream_private`……，`memory.writers`）。快照的样子和切换前的记忆文件一样（frontmatter 加正文，`Memory.snapshot`），所以新旧记录用同一个 `files.parse_snapshot` 读回来。

- **读**：`GET /memory/files/history` 一页一页地读，`before` 是上一页的 `next`，30 天内的每一条都翻得到（`history.RETENTION`，过期的每小时清一次）。谁读得到一条记录，和谁读得到那条记忆是同一条规矩：team 的改动项目里读得到 team 的人都读得到，某个人 private 的改动只有本人。
- **恢复**：`POST /memory/files/projects/{project_id}/history/{change_id}/restore` 把那一次改动之前的那一版按当前版本写回去（`put`，`writer=restore`），于是它和别的写入走同一道上限、同一道凭据检查、同一道冲突判据，也同样留下一条新的记录——恢复本身也是能被再撤销的一次改动。那一次是新建（之前没有这一条）、或改之前那一版的快照读不出 name / description / type 的，不能恢复，答 422。

## 会话记录里的私人记忆 {#privacy}

会话记录房间里的人都读得到（现场、原始记录、它们的逐行投影、单独取一条），而 private 只给本人看。哪一段是谁的，只按平台自己记下的结构认，从不按记录里的文字认：文字谁都写得进去，一段说自己属于某人的文字什么都证明不了。会话碰到某人的 private 有两条路，两条都盖章：

- **平台单独交给会话的那一块**（私聊里的 private 索引、多人的地方的 communication 记录，`PrivateText`）：runner 给带着它的每条记录盖上主人（`cheese.private_text`）。
- **`cheese_memory` 的调用和它的结果**：参数不是明说 `"scope": "team"` 的，runner 就给调用和答它的结果记上主人（`cheese.private`，调用编号 → 主人，`runner.memory_owner`：参数里的 `owner`，没写就是谁也不是的 `NO_OWNER`，于是谁都读不到原文）。被拒、失败的调用照样盖：它的参数一样是那个人的。

所有读会话记录的路都经过 `session_record.service.read`，它必须被告知谁在读，把记着别人名字的块、调用和结果换成一句占位（`privacy.for_reader`），搜索也只搜换过之后的。现场还实时显示 agent 正在写的那个工具调用，参数一边流进来一边显示，这一帧发给房间里所有人：`cheese_memory` 的参数在明说、且只说 `"scope": "team"` 之前一个字都不显示（`runner.live_arguments`，私人的、没写 scope 的、读不懂的都一直是占位）；这一帧是广播，所以本人实时看到的也是占位，写完之后在会话记录里看原文。

**会话换机器时也守着**（`session_restore.may_land`）。私聊的会话带着那个人的整份私人记忆——每轮给的索引、每一次 `cheese_memory` 调用和结果——只在同一台机器上、或这个人自己的两台电脑之间接着跑，平台会话主机上跑过的就留在那里。频道、任务的会话里私人的只有答复的人的 communication 记录（`memory.grants` 让那里的工具碰不到别的），可以落到它的队友所用订阅登录的那台电脑上：频道里的人本来就接受队友跑在那台电脑上。别处一律不落，记录不铺过去。

**旧副本在启动时清掉。** 座位目录旁边早先的启动留下的记忆树（`memory/`）和交接区（`memory-handoff/`），runner 启动时删掉（`runner.remove_memory_tree`），成员电脑上由 `remote_execution/client.prepare` 删同一处：那里可能还留着上一轮答复的人的私人笔记，有的是别人的，新会话的文件工具不该读到。托管仓库自己叫 `MEMORY.md` 或在 `.cheese/memory` 下的文件不受任何拦截：仓库的文件工具契约不为平台改。

## 为什么不是「条目池 + 关键词召回」 {#why}

更早的一版是「记忆 = 数据库里的一个个条目」，按 `<项目>:<agent>:<人>` 分池，core 层每轮注入、fact 层要用 `cheese_recall` 按关键词查。它有四个解不掉的问题：

1. **召回是一次查询，而查询是按需发生的。** 需要它的那一刻，正是 agent 觉得自己已经知道的时候——一条提示词里看起来已经满了，没有人会再去搜。
2. **关键词检索不是语义检索。** 它只能把问题切成词、按覆盖度排；一次空结果读起来和「这条记忆不存在」一模一样，于是 agent 会一头撞上那条记忆本来要拦住的坑。
3. **core / fact 两档是一条连续的判断，而它被交给了写的人。** 结果是要么什么都往 core 里塞（预算爆掉），要么一条都不塞（那一档等于没有）。
4. **一条记忆只有一句话**（`fact` / `core` / `everyone`）。一条好记忆需要的是类型、一句能照着做的描述、带理由的正文、查重、什么不该写——这些要一段规矩加四个分开的字段。

所以照 Claude Code 2.1.283 的思路换成了现在这套：**索引进上下文，正文按名字读，检索变成「看得见的列表 + 自己读」**。索引由平台从结构化的行现拼，写入经一道边界、按这一轮的授权判，谁写的、什么时候写的、改了哪一版都留在改动记录里。

旧表 `memory_entries` 不 drop：个人主页上「芝士对我的认识」那一栏读的还是它，而记忆面板读的是 `memory_files`。

## 整理（dream） {#dream}

整理读项目里说过的话，从中提取值得长期记住的、再合并已有的，写回说那些话的那一个作用域。巡检入口是 `agent/periodic.py` 的 `memory dream`（每 `settings.memory_dream_sweep_interval_s` 一次，`ChatService.sweep_memory_dreams` → `memory_ledger.DreamRunner`），规矩和账在 `memory.dream`，读哪些消息在 `agent/dream_transcript.py`。

**什么时候跑。** 项目自上次整理以来累计的输出 token 到了阈值、且距上次至少 N 小时，就整份跑一次（`project.settings["memory_dream"]`，默认 1000 万 / 4 小时；整理自己的花费按 `kind = memory_dream` 剔掉）。上一次读不完、冲突或失败、留下积压的作用域不等下一个 1000 万：过了它自己的退避、离上次续读满 10 分钟就接着读。运营要当场核对时，平台管理员可以 `POST /admin/memory/dream/projects/{id}/run` 不看阈值跑一次，`GET /admin/memory/dream/projects/{id}` 看账本和最近十场（private 的游标只给人数、积压数这些数，不给人名和对话）。

**每个作用域一份，每份一次模型调用。** team 一份，每个有私人记忆、或有和芝士的私聊的人各一份。调用发在项目的整理 key 上，没有会话、工具和座位，输入是那个作用域现有的记忆（带 id 和版本；正文超过 3 万字的只给名字和描述），加上自上次读到的地方之后的消息，包在 `<transcript_data>` 里当数据读（消息、频道名、署名里写的同名标签，不论大小写和空白，都先改成不起作用的样子）；没看过正文的那几条只能改描述或留着，不能改写正文、不能删；private 那份另带 team 的索引，用来认出只是重复了 team 的那几条。

**读哪些消息**（三条不变量都由平台守）：

1. **读哪个作用域的，就只写回哪个作用域。** team 只读公开频道（不是私聊、不是私密频道、没删）的主线和它下面的任务、支线；某个人那份只读他和一位 AI 队友的私聊。私密频道和它下面的任务、支线不喂给任何一份，人与人的私聊也不读。房间的公开与否按整理那一刻的样子判。
2. **只读发布出来的消息**（`blocks` 里 `kind = message`、参与者写的、显示在房间里的），凭据先清洗掉。agent 会话自己的记录（草稿、压缩摘要、工具参数、注入给会话的块）一概不读。成员自己说的话带编号，能当来源；AI 队友的发言和个人芝士代发的只当上下文（截短，不能引用）；私聊里只认本人的话。
3. **私人那份对 communication 只读**：不新建、不改、不删。

**答案整份核过才写**（`dream.check_answer`）。答的是 `create` / `update` / `delete` 三张单子和一句 `summary`。改和删按 `entry_id` 指向喂进去的那一条，版本由平台按快照绑定；新建必须引用一条喂进去的成员消息里的原话（`quote` 是那条消息清洗后的原文，说话的人和时间从消息上取），记进 `provenance.sources`，`source_kind` 是 `dream`、带 `dream_run_id`；改写没给新来源的，来源记成它改的那一版（`kind: entry`），不把旧摘录挂到新正文上。一份最多新建 8 条；最近 30 天里有人删过的名字不重新建（整理自己删的不算）。来源核不上、超过 8 条、形状不对：这一份失败。删掉一个作用域一半以上且超过 3 条（`BULK_DELETE_RATIO` / `BULK_DELETE_MIN`）、动了 communication、往 team 写 `user`：这一份被拦下，一条不写、报给平台告警，游标照常推进（同一批消息再喂一遍多半还是同一份答案）。个人芝士的后台整理用的是同一套核对（[个人芝士的记忆](/dev/assistant#memory)）。

**一份一个事务。** 这一份的全部改动经写入边界（`MemoryFileStore`，`writer` 是 `dream_team` / `dream_private`，同一个 `event_id`）、改动记录和这一份的游标在一个事务里提交。提交前锁住 `memory_dream_states` 那一行、核对这一次占锁的令牌（`lease_token`），每条要改、要删的核对还是快照里那一行那一版（id 也核：删掉后同名重建的那条从版本 1 重新数）。任何一处对不上，整份回滚、游标不动、留成积压下次重试。整理不在任何房间里说话：改了什么在记忆面板的改动记录里看。

**读到哪。** `memory_dream_states.scope_cursors` 按作用域（`team`、`private:<handle>`）各记一份：每段对话读到的消息号（`blocks.seq`，数据库在一把按对话的锁下按提交顺序给，所以同一时刻、迟到提交的都不会丢）、`pending_backlog`、`failure_streak` / `last_failed_at`、`cutoff_at`（从 2026-12-02 记忆切换那次部署起读，`dream.CUTOVER_AT`）。一次一份最多读 30 段对话、6 万字，一段最多 1.2 万字，按完整消息切，读不完的标积压。一份读完、没有积压时，「从哪一刻起找新消息」推到这一次开始前一小时，读到的号只为那之后还有消息的对话留着。

**失败按作用域退避。** 一份失败（调用失败、答案不收、写入边界不收）游标不动，那份的退避从 30 分钟起翻倍到一天；team 成功不重置某个人那份的退避。同一批的答案接连 3 次不收（网关失败不算，`SKIP_AFTER_UNUSABLE`），就跳过这一批、推进游标、报给平台告警，不让一个作用域停在一批读不通的消息上。整场的结局记在 `memory_dream_runs`（`completed` / `partial` / `refused` / `failed`，进程中途没了的下次占锁时补记 `interrupted`），`summary` 里 team 写它的交代和结局，private 只写人数和条数——谁的、改了什么都是那个人的内容。

## 旧表迁移（`memory_entries` → `memory_files`） {#migration}

换现在这套之前，记忆是 `memory_entries` 里一条条独立的句子，按 `<项目>:<agent>` 和 `<项目>:<agent>:<人>` 分池。这次迁移把它们搬进 `memory_files`。**这是一次性的，而且只搬一次**：搬完新的那一份就是我们读的那一份。

**来源三处，一条都不许漏：**

1. `memory_entries` 里 `scope = agent_project` 的活条目（那个 agent 在项目里学到的）；
2. 同一张表里 `scope = user` 的池（某个 agent 关于某个人的认识）；
3. 项目目标文档里的「大家都该知道的」和「项目记忆（由记忆整理迁入）」两节。

**去处五选一，每条都有：** `team`（新建一条全项目共读的）、`private/<handle>`（新建一条只属于某人的）、`merge`（并进一条已经存在的记忆）、`suggest`（只建议写进 `CLAUDE.md` / `SKILL.md`，**一个字都不自动改**）、`discard`（不值得变成记忆，但理由要写出来）。去处由模型判（它读得到正文，这是「进 team 还是进某个人的 private」唯一的判据），判完的结论和报告一起**存下来**——人复核的是那一份，落笔时重放它，不问第二次模型。

**先报告，人点头，才写。** 三步，中间那步是人：

| 动作 | 命令 | 做了什么 |
|---|---|---|
| `dry-run` | `uv run python -m scripts.memory_migration --project <项目名或 id>` | 读旧记忆、问模型、存一份计划，**一条记忆都不写**；报告发进项目的根房间「综合」 |
| `approve` | 同一个脚本 `--plan <id> --approve` | 复核人（`settings.memory_migration_reviewer`，一个人）点头 |
| `apply` | 同一个脚本 `--plan <id> --apply` | 按那份计划经写入边界写进 `memory_files`，一次事务，一条冲突或一条写不进去就整次不写 |

接口是同一个东西的另一条路（`/admin/memory/migration/...`，门是 `PlatformAdminDep`），留着是为了复核和落笔能在一个页面上点；`dry-run` 要读整个项目的旧记忆再问一遍模型，几分钟起步，走脚本比走 HTTP 合适。

报告上的每一条是「哪一条旧记忆 → 去哪儿 + 一句话理由」，加上要写的新记忆的预览。两条硬规矩在 `migration._check` 里，不成立时**整份计划不成立**、不是跳过那一条：

- 从「关于某个人」的池子来的条目，去处不能是 `team`（private 的内容不许升级成全项目的规矩）；
- `user` 这个 `type` 只出现在 private 里。

落笔前还会核一次旧记忆的指纹（`sources_digest`）：复核那几分钟里旧表被谁改过，这份报告描述的就已经不是现在的旧表了，重跑 `dry-run`。写入边界管另一半——复核之后有人改过那几条记忆，写下去就是覆盖他的改动，那里 409，整次都不写。

**旧表在这条路上是只读的**：搬完不删、不改、不标记，`apply` 对它只有一次 `SELECT`。删表是另一个迁移，等搬完看一阵（30 天）再做。已经搬过的 `source_id` 记在计划里，第二次 `dry-run` 不会再搬一遍。

这次迁移的另一个目标是 **team 的 L1 索引回到 ≤ 120 行**（`migration.TEAM_INDEX_GOAL_LINES`）。那是**目标不是闸**：超了照样出报告，但报告上会红着写出来——压不回去这件事得让人看见。注入预算本身是 200 行（`INDEX_MAX_LINES`），那是「读不读得到」的线。

## 正文到底被读过几次 {#reads}

索引每轮注入，正文要 agent 自己去读——这整套机制成立的前提就是**它会去读**。所以有一个数：成功的 `cheese_memory(action="read")`，**按项目、按天**（`domain/memory/reads.py`）。被拒（403）、不存在（404）的那一次没有读到正文，不算。会话记录里还留着正文是会话目录里的文件时的读法——`Read` 打到 `.cheese/memory/` 下、不是 `MEMORY.md` 的文件——那种也照样认，报表窗口里的那几个月才不会断崖式掉到零。

数的是会话原始记录里的工具调用（`session_record.service.read`，数据库里的行和已经封存进私有桶的段一样读，见[原始记录](/dev/session-records)），所以没有新表、没有新迁移。判据用工具调用的完整参数，不用给人看的预览。天按 **UTC** 切（记录时刻 `astimezone(UTC)` 取日期），和 `day_windows.utc_day` 是同一个「一天」。

查：`GET /admin/memory/reads?days=7&project_id=…`（默认七天，最多 90 天）。它回答的是「有没有人翻开」，不是「有没有用上」——读了没读懂照样 +1，要回答后者得看别的东西。试点要回答的问题是「一周下来是不是接近 0」；真是 0 的话，下一步是让索引行本身更有信息量，或者把最常要用的几条正文也放进注入预算，不是回去做关键词召回。
