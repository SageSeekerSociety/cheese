# CheeseX（知是）· 产品行为 + 实现 Spec

> 这份文档描述**当前真实落地**的产品行为与实现方式（截至 spec-align 第一轮 + 复审 + Batch J）。
> 与 `docs/spec.md`（原始产品愿景）、`docs/evals.md`（验收场景）配套：spec 是"要做成什么"，
> 本文是"现在做成了什么、怎么做的"。每条行为都标注实现位置（`backend/app/...` / 前端组件 / 接口）
> 和**现状**（✅ 完整 / 🟡 部分 / ⛔ 未做）。

---

## 0. 一句话

CheeseX 是"AI 全过程学生项目平台"：每个**项目**是一个 git 仓库，里面用**频道**组织工作，
**芝士**（AI 队友，每个频道和每条任务里各有它的一段会话）**在隔离沙箱容器里**（一个房间一个容器，房间里每个频道一个 tmux 会话）用原生工具干活、用 `cheese` CLI 改平台状态，**文档是状态、对话是过程**，
**采纳＝当场 merge（不归档，归档是人的另一个动作）**。后端 FastAPI + PostgreSQL，前端 Vue 3 + Vuetify，AI 走 Claude Code（作为骨架之一，经 hooks 与平台对话）
路由到智谱 GLM。

---

## 1. 核心概念与数据模型

### 1.1 本体 / 频道 / 任务

| 概念 | 实体 | `TopicKind` | 说明 |
|---|---|---|---|
| 项目 = 本体 | 根频道 | `root` | 每个项目自动建一个根频道，芝士本体在此协调全局 |
| 频道 | 二级频道 | `topic` | 一条工作线（≈ GitHub PR）；默认挂在本体下 |
| 任务 | 频道旁边的一段对话 | `tasks` 一行；它的消息、轮次、用量按 `conversation_id` = 任务 id 记 | 人创建、一个负责人，有自己的会话、实况文档、分支；不是 `topics` 表里的行，在 `conversations` 登记表里是 `kind = task` |

- 模型：`backend/app/domain/topic/models.py`（`Topic`）。
- **新建频道默认挂到项目根频道下**（`TopicService.create`，Batch A 修），树形：本体 ▸ 频道 ▸ 任务。
- 实现位置：`TopicService`（`backend/app/domain/topic/services.py`）。

### 1.2 块（对话树 + 引用）

`Block`（`backend/app/domain/block/models.py`）是对话里的最小单元，挂在对话树上 + 引用列表。文档不是块，见 `backend/app/domain/living_doc/models.py`（`Document`）：

| 字段 | 作用 | 视图 |
|---|---|---|
| `reply_to` | 对话树 | 群聊回复线程 |
| `refs[]` | 引用 | 决策/结论指回来源（如 `return_conclusion` 写 `refs=[sub_id]`） |
| `kind` | 块类型 | `message`/`decision`/`event`/`attachment`/`artifact`/`weekly` 等（文档上的评论在 `document_comments`，不是块） |
| `author_type` | 作者 | `participant`（人和 agent 都是参与者）/ `platform`（平台自己）。「是人还是芝士」看 `author` 这条 handle |

这些字段经 `BlockOut`（Batch A）全部暴露给前端。

### 1.3 频道生命周期

`TopicStatus`：`active`（进行中）/ `archived`（已归档）/ `draft`（草稿）。
**归档即工作面冻结**（spec §6.3；采纳不再顺手归档，#442 决定 1）：归档房间禁止改文档、禁止升级块、禁止写文件、禁止再递验收卡（文档写入 / upgrade / write_file / create_card 各处加守卫）。

### 1.4 项目 = git 仓库

每个项目在 `workspace_root/<project_id>/` 有一个独立 git 仓库（`backend/app/domain/repository/service.py`），
默认分支 `main`。每频道 = 一个 git worktree = 一个 git 分支（工作区就检出在那条分支上）；
产出（代码/报告/数据）= 文件，由干活的芝士自己 commit 成提交。详见 §3.10。

---

## 2. 界面与行为

顶栏（`frontend/src/App.vue`）：品牌 + 导航 Tab（工作台 / 项目总览 / 机构看板）+ 项目切换 + 记一笔 + 通知铃 + 用户。
对标产品保真（spec §1）：工作台=Cursor/Replit，对话=飞书群聊，文档=飞书文档，总览/看板=Linear，个人主页=LinkedIn/GitHub，整体=Vuetify Material。设计语言克制：95% 中性灰 + 琥珀橙 `#F57F17` 只点主按钮/激活态/品牌。

| 界面 | 组件 | 行为 |
|---|---|---|
| 工作台 | `views/WorkspaceView.vue` | 左栏(频道树/项目文档/成员) ｜ 对话 ｜ 实况文档 + 跨区输入栏；栏宽可拖拽(持久化) |
| 对话 | `components/ChatPanel.vue` | 飞书群聊式；只显示 message + 系统行（doc/decision/🔧 事件不混入）；本地时区 |
| 实况文档 | `components/DocPanel.vue` | 飞书文档式；TipTap 编辑器，块手柄(＋插入/⠿ 拖动排序，真功能)；右侧工具可**钉住停靠** |
| 左栏 | `components/TopicSidebar.vue` | 频道树(本体▸频道▸任务) + 项目文档(项目目标/周报/记忆) + 成员(私聊从名册进)；右缘可拖拽调宽 |
| 项目首页 | `views/workspace/RunningWorkView.vue` | 等你决定（一叠卡，一次摆一条）+ 四列看板：施工中 / 交付中 / 待处理（按「该谁动」分列）+ 做出了什么（产物清单，网站钉在它最上面） |
| 单项产物 | `views/ProjectArtifactView.vue` | 预览 / 下载当前版本 / 版本历史 / 发布成网站 / 任选两版比较 —— Word 按段落、表格按单元格、幻灯片按页（`domain/documents/compare.py`），其余按字节 |
| 机构看板 | `views/SpaceBoardView.vue` | Linear 表：团队/负责人/AI模式/频道数/活跃/**最近活动**/状态 |
| 个人主页 | `views/ProfileView.vue` | `/users/:handle` 与 `/projects/:id/members/:handle` 两个入口同一页：头像/简介/团队 + 一年活动图（点一周筛频道）+ 项目 + 最近参与的频道；自己的页多「编辑资料」和芝士眼中的你（可删）；从项目进来多「在这个项目里」 |
| 项目文档 | `views/ProjectDocsView.vue` | 项目目标/周报集/记忆；**在工作台内打开、保留左栏**（docs 模式，Batch f3c631b） |

---

## 3. 功能模块（具体行为 + 实现）

### 3.1 对话与召唤 @芝士  ✅

- **行为**：输入栏发消息，默认**不** @芝士（人与人对话）；**正文里 @ 了它**它才回复——发送键旁的队友头像和 ⌘/Ctrl+Enter 是把那个 @ 写进正文的两个入口（右键或长按头像换一位队友），不是另一个开关。所有消息都会进库；**未 @ 的消息芝士下次被召唤时也会看到**，每条带 `[发言人]:` 标签（多人频道里芝士能分清谁说的，Batch I）。回复一条消息并 @ 它，被回复的那条原文跟着这次回复一起给它：那条往往已经被前一轮读过，不在待读里。发送键旁那颗头像画的是后端对这份草稿的判定（睁眼交给、闭眼不交给），不是浏览器另算的一份；头像旁不写字，交给谁由正文里的 @ 标签说，交给过芝士的支线里输入框空着时写「回复芝士…」；一条谁也没交给的消息，在发的人看起来在等芝士时（频道里只有他，或者他在这里的上一条是交给芝士的），芝士在它下面对发的人一个人说「这条没有交给我，我不会回复。要交给我吗？」（「仅你可见」，`EphemeralNotice`）；打字时任务被关闭，草稿留着，第一次发送就地问「@芝士」还是「仅发布讨论」。
- **实现**：发消息是 `POST /api/topics/{id}/messages`（`backend/app/api/routes/topics_messages.py`），人和 AI 队友走同一条路由，按发送者在这个房间里的席位决定它是人说的话还是队友的发言；房间里落下的东西经 WebSocket `/api/rooms/live`（`backend/app/api/routes/chat.py`）推给所有在看的人：一个页面一条连接，看着的每个房间在上面订阅、退订，这条 socket 不写任何东西。头像问「交给谁」用的是 `POST /api/topics/{id}/messages/addressing`：它照发送时的同一套读法（`agent.turn.intake.human.preview_addressing`）回答会为哪位队友开一轮、按哪条规矩，以及 @ 到了哪些人，不写任何东西。发送时带 `expects_agent` 的一条，此刻读来已经不交给任何队友，就不落库、回 409 `AddressingChanged`，带着此刻的回答；落了库、谁也没交给（没 @ 队友也没 @ 人）的一条，频道里只有发的人（「综合」算整个项目的人）时回答里带 `unasked: "alone"`，发的人在这段对话里的上一条是交给队友的时带 `unasked: "after_agent"`（`agent.mentions.unasked`），只在这次回答里，不落库。一轮失败之后的「重试」是 `POST /api/topics/{id}/summon`——它只开一轮，让待读窗口把没读到的消息捎上，房间已经在干活或没有待读内容时它什么都不做并说明是哪一种。
  帧：`user_block` → `delta`*（流式 token）→ `tool`*（工具调用：原生 Bash/Write/Edit/Read + cheese Skill）→ `assistant_block` → `done`（或 `error`）。
  编排：`converse`（`backend/app/domain/agent/turn/intake/preparation/streaming.py`）：存用户块+拼带标签的上下文+加载记忆 → 流式（不持事务）→ 存芝士消息 + token 用量；工具调用不再写成事件块，只留在会话原始记录里（`docs/manual/dev/session-records.md`）。每个座位一条跨进程租约串行（`admission.Lease`，见[串行只在座位内](/dev/turn#seats-serial)）。

#### 3.1.1 双实时：活消息(working log) + 实况文档  🟡 目标

@ 后**立刻**冒一条"芝士在看…"的占位消息，它是一条**活消息**——维护一个 **todo 勾选清单** + "此刻在做什么" + 流式答案，**原地不断更新同一条**（不是刷一堆新消息），做完去掉 spinner、留一句小结。

**两层都实时，但是两种不同的实时**（这是过程/状态分离的关键，混成一种会毁掉「文档=稳定状态」）：

- **消息 = 过程：连续流式实时**。todo/状态/流式答案，讲"怎么做"——越快越好、抖动无所谓，token 级跳动。todo 是平台工具 **`todo_write`**（每次传整份清单，三态 pending/in_progress/completed；三个骨架是同一个工具，各自自带的清单工具在启动时关掉）——写进进度层（总览读它，下一轮开场也读它）；在房间里它是芝士自己的一条清单消息：第一次写时发出，之后每次写都通过消息编辑改这同一条（消息标「已编辑」），有人提了新请求时芝士带 `new` 另起一条。任务自己的会话写的清单记在那条任务上，不发到房间。人在输入框里也能发一条清单（同一个接口），点每一步前面的记号改它的状态；人的清单只是他自己的一条消息，不写进进度层，所以不会变成芝士下一轮接着做的计划。谁的清单只有谁能改。
- **文档 = 状态：就绪式实时（离散、整段、不打扰）**。结论/产物进实况文档（§3.4，`cheese_doc(action=set)`），讲"结果是什么"。**不是逐字流**：每次 `cheese_doc(action=set)` = 一个自洽的完整版本就刷新一次（架构天然如此——整文件覆盖，一次一个完整版本）；回合中途也可多次更新（先计划后结果），只要每次都自洽。**不打断正在读/编辑文档的人**：用"芝士更新了文档 ⟳"的温和提示，别抢光标/别强行滚动重排。
- **分工纪律**：todo/状态留在消息、结论进文档，**不重复**；消息收尾只给一句小结 + 指向文档，不堆全文（避开 Claude Code `track_progress` 结束塞大段 final summary 的"吵"问题）。这正是 §2.2「对话是过程、文档是状态」的双实时落地。
- **现状**：✅ 整条消息（`MessageDisplay` 的多次刷新拼成一条）+ 现场工具事件（socket 推来即追加，顶部状态条说此刻在思考 / 做哪一步 / 重试 / 等机器，以及这一轮已用多久；摊开一步可看它输出的末尾 8 KiB，凭据已抹掉；房间里不止一个队友时可按队友看）+ 实况文档读写/工具事件刷新面板 + 芝士发在房间里的清单消息（`todo_write`，改的是同一条）；🟡 待做：@ 秒回占位消息、文档回合中途增量刷新。
- **参考 / prior art**：①范式——Anthropic **Claude Tag**（2026-06，常驻 Slack 的 AI 队友：@Claude、一频道一共享实例多人接力、拆 stages、ambient 盯/催、自排任务跨小时·天、审计日志），与本平台的 @芝士/频道/巡检/分身/现场高度同构，CheeseX 可定位为「Claude Tag for 学生项目制学习，但以文档为中心、git 原生、采纳=merge」（[anthropic.com](https://www.anthropic.com/news/introducing-claude-tag)）。②活消息机制——Claude Code 交互模式单条 tracking comment + `- [ ]/- [x]` 清单原地更新 + Task 工具（[github-actions](https://code.claude.com/docs/en/github-actions)、[todo-tracking](https://docs.claude.com/en/docs/agent-sdk/todo-tracking)）。

### 3.2 芝士（Agent）  ✅ 链路 / 🟡 部分能力

- **是什么**：一个交互式 `claude` 常驻在会话里，平台把提示词写进去，事件由会话核心从 runner 的日志读回来（`backend/app/domain/agent/session_host/`，房间那一份在 `agent/room/sessions/`）。喂进去和读回来是分开的：`send` 只回一个「收到了」，回复从游标读——所以后端被换掉，那一轮不会跟着没。
- **在沙箱里跑（spec §9.1）**：`claude` 不在宿主机跑，而是在**每频道一个 tmux 会话**里跑，会话在**每房间一个 Docker 容器**内；agent 连同它的**原生工具**（Bash/Read/Write/Edit/Grep/Glob）被容器牢笼隔离。容器常驻、跨回合复用，挂载该频道的 git worktree + 持久 session 目录（`CLAUDE_CONFIG_DIR`）。同一套流程也跑在用户自己入册的机器和租来的云机器上，只差一层 transport。
- **平台动作走 `cheese` CLI（不走 MCP）**：改平台状态（设实况文档、记记忆、创建任务、发通知/决策请求、递验收卡、关闭任务）一律调容器里的 `cheese` CLI（`backend/sandbox/cheese`），它经 REST 打回后端（`host.docker.internal`）。cheese 是一个 **Claude Code Skill**（`backend/sandbox/skills/cheese/SKILL.md`，挂进 `~/.claude/skills`，`setting_sources=["user"]` + `skills=["cheese"]` 自动发现），不是 system-prompt 大块塞工具。代码/产物则直接用原生工具写、跑。
- **cheese 写接口有 token 鉴权**：`Authorization: Bearer`（每容器注入 `CHEESE_TOKEN`），只有芝士调的写路由声明一项只有 AI 队友才有的权限（`Can`，`backend/app/api/write_access.py`；`project_permissions.AGENT_ONLY`），前端只读这些路径、不受影响。
- **记忆**：数据库里一行行结构化的记录（`memory_files`：名字、类型、一句话描述、正文），会话目录里没有它。agent 用平台工具 `cheese_memory`（`list` / `read` / `create` / `update` / `delete`）读写，每一次调用按这一轮开轮时落下的授权判（`turn_memory_grants`）。说明书进 system prompt、平台按行现拼的 team 索引进开场快照，私聊里那个人的 private 索引单独一块给会话，正文让 agent 自己读；只对记得住房间记忆的 harness 给（注册表的 `Harness.keeps_memory`）。整理（dream）读公开频道和各人私聊里成员说过的话，按作用域提取、合并，写回说话的那个作用域。详见 `docs/manual/dev/memory.md`。

### 3.3 任务  ✅

| 行为 | 接口 | 现状 |
|---|---|---|
| 新建任务 | `POST /api/topics/{room}/tasks` | ✅ 只有人能建，建的人是负责人；房间 ⋯ 菜单里的「新建任务」 |
| 讨论转为任务（A1） | `POST /api/blocks/{id}/upgrade` | ✅ 转的人是负责人。主线消息：它的支线原地转成任务，沿用支线的 id，对话和会话接着用（`api/thread_task.turn_into_task`），转两次是同一件；支线里的回复、主线上的文件：另开一件，任务的会话收到一段开场提示（那条消息和它前面的讨论）；私聊里不能转 |
| AI 创建任务 | `POST /api/topics/{支线}/teammate-tasks`（`cheese_task(action=open)`） | ✅ 只在有人说要做时调，负责人是要这件事的人；`here` 原地转这条支线，否则另开一件。自己看出来的先用 `cheese_ask` 问一句 |
| 转交 | `PATCH /api/topics/{task}/task` | ✅ 负责人交给房间里另一个人，或换一位 AI 队友 |
| 关闭 | `POST /api/topics/{task}/close` | ✅ 负责人或任务自己的会话（`cheese_task(action=close)`）；带不带结论都显示已关闭；房间里落一条平台消息（带结论的把结论写在后面） |
| 在任务里说话 | `POST /api/topics/{task}/messages` | ✅ 项目里的人都能说，AI 队友里只收任务自己的会话；负责人和协作者的话叫醒任务的队友，别人的话 `@` 了它才叫醒 |

任务建出来就在做，没有「开始」这一步；审阅人在建任务时定下（`TaskService.default_reviewer`）。

实现：`TopicService.create_task / upgrade_block_to_place`、`TaskService.default_reviewer / hand_over`（`backend/app/domain/room_task/services.py`）、关闭任务的唯一入口 `room_task/closing.close_task`，路由在 `api/routes/topics_tasks.py`。任务是一段对话，地址就是任务的 id：和房间同一套 `/api/topics/{id}/…` 接口。任务有自己的会话（`agent_sessions.conversation_id` = 任务 id），平台对任务说的话经投递账本直接交给它。

### 3.4 实况文档（改文档即指令）  ✅ / 🟡

- **行为**：右栏是芝士维护的 markdown 实况文档（状态，不是流水账）；用户可直接编辑，**改了等于给芝士下指令**——正在跑的那一轮当场收到「第几版 + 一句改了哪」的通知，不在跑就由下一轮开头读到最新文档。
- **实现**：文档是协同服务（`frontend/collab/`，Hocuspocus）里的一份 Yjs 文档，几个人同时编辑、看得到彼此的光标；协同服务停手几秒后把它存回后端，那一次存回才记一版（`api/doc_store.py`），`documents.content` 里的 Markdown 是从它导出的。归档频道文档只读。细节见 `docs/docs-canonical-data-map.md`。
- **编辑器以外的写入都经过协同服务**：`PUT /api/documents/{文档}` 带 `expected_version`（读到的那一版，0 = 还没有文档），协同服务只在实时文档还是那一版时应用，否则 409。芝士侧 `cheese_doc(action=get)` 记住它给出的版本、`cheese_doc(action=set)` 按那一版写——版本是读过的证据，没有让它自己声明的口子。
- 🟡 未做：编辑文档后对话流出现「编辑了文档」系统事件（存回时已写 event 块，但前端对话流过滤了 ai-event；human/system event 会显示）。

### 3.5 验收 / 采纳（状态机）  ✅

- **行为**：成果做完 → 把**验收卡递给一个具体的人**（非广播）→ 对方在"成果待采纳"框点**采纳并归档**（频道归档=PR Merged）或**退回**；可**改验收人**；采纳后可**撤回**（频道回 active）。「改动」页顶部写明这次交付定的是什么：哪一项产物的第几版（版号由后端按卡的状态算，还没采纳的那一张算的是它采纳之后的号），以及交出去的那一份——文件当场下载得到（快照在递卡那一刻就落好，所以不必等采纳），地址当场打开，交出去的是一次合并时没有可拿的东西。
- **铁律**：协作模式下 AI 不能验收自己的活（必须人来）；同频道**只允许一张待处理卡**；归档频道不能重复采纳；撤销需身份（原采纳人、项目所有者或团队的所有者、管理员）；空 `required_topic` 协议条件不再误判全员须外部成员验收。
- **采纳 = git merge**：采纳时把频道分支合并回 base（best-effort，冲突不阻断归档）。
- **实现**：`AcceptService`（`backend/app/domain/review/services.py`）；接口 `POST /api/topics/{id}/accept-card`、`/api/accept-cards/{id}/{accept|reject|reassign|revoke}`；前端 `WorkspaceView` 合并框。
- 🟡 剩余：合并冲突时仍归档(产物未入 main)、`reviewer_role` 只认 `mentor`，而它的意思是「由这个项目的外部成员验收」。（「采纳直接合 main 未走父分支」那条已经不成立：一件活的结论被采信时，提交折进它所在房间的分支，见 `conclusion/services.py::fold_into_room`。）

### 3.6 记忆（项目 / 关于某个人）  ✅

- **行为**：项目记忆（决策/进展，任何频道可引用）+ 关于某个人的记忆（"这位芝士眼中的 TA"，属于某个项目里的某位芝士，不跨项目）。私聊里 `remember` 写的就是这一份；在场的人各读一份，任何房间都读得到。
- **实现**：`MemoryEntry`（scope=project/user/agent_project）、`DbMemoryStore`（`backend/app/domain/memory/`）；`user` 池的 scope_id 由 `memory/models.py::user_scope_id` 拼，跨项目读不到靠的就是别的项目的键在这里拼不出来。

### 3.7 通知（分级 / 收件箱 / 拍板）  ✅

- **行为**：通知分 `silent`/`light`/`strong` 三级；待办页的「动态」**不显示 silent**、不计未读，`strong` 琥珀强调 + @目标人。广播（无目标人）在写入时展开成名册上一人一行 —— 说了房间就是房间的名册，没说房间就是项目名册加项目主人，agent 不在里面；展开成零行（名册上只剩 agent）直接报错，不静默丢掉。
- **决策请求拍板**：`decision_request` 带选项，项目首页「等你决定」把选项渲染成**一键按钮**，点一下即定 → 记 `resolved_at` + `payload.resolved_choice`，并把决策**写回问这件事的那条对话**（通知记着它是哪条：频道自己那条线、一条任务、或一条支线；芝士下轮看到）。多条在等时摆成一叠：一次只摆最上面那一条（也只有它接得了点击），标题那一行写「第几条 / 一共几条」，「下一条」把这一条挪到队尾。这一叠的高度和条数无关——首页钉在视口上，板按剩下的高度分列，按条数长高会让问题的多少决定板能摆几张卡。
- **收件箱（等你处理的事）**：决策请求**拍板后**才移出（不是读了就移出）；验收卡进收件箱。
- **分级限流**：今天没有分级限流在起作用，没有通知因为超额被丢掉。反馈提案卡有自己的配额（`settings.feedback_proposals_per_topic_per_day`）。
- **实现**：`ProjectNotificationService`（`backend/app/domain/notification/`，与人对人的通知同住 `notification` 一张表）；接口 `GET /api/projects/{id}/alerts`、`/inbox`、`POST /api/alerts/{id}/{read|feedback|resolve}`，通知 id 是 bigint。前端 `components/NeedsYou.vue`。

### 3.9 仪表盘（总览 / 看板 / 个人主页）  ✅ / 🟡

- **项目首页**（`views/workspace/RunningWorkView.vue`）：等你决定（项目收件箱，摆成一叠，一次一条）+ 四列看板——施工中 / 交付中 / 待处理按「该谁动」分列，最右边一列是做出了什么（产物清单，已发布的 Site 钉在它最上面）。🟡 人/AI 贡献统计没有落点。
- **机构看板**（`/spaces/{id}/dashboard`）：每个团队一行 + **最近活动时间**、人/AI 比例；**停滞按时间判定**（>7 天无活动）。
- **个人主页**（`/users/{handle}/profile`）：跨项目简历。**贡献只算本人 human 块**（排除 system 生命周期块）、发起频道数排除私聊（Batch D）。
- **成员页**（`/projects/{id}/members/{handle}/summary`）：发起的频道 + **在忙的频道** + **本周贡献**（Batch D）。

### 3.10 Git 工作区 + 沙箱执行  ✅

- **行为**：芝士在频道的隔离工作区里用**原生工具**写产物、跑代码/测试（真执行）。改动由**芝士自己** `git commit` + `git push` 成版本历史——平台不写任何人的工作树，没提交的东西不在分支上、也进不了 PR。**频道=分支=git worktree=tmux 会话**（容器按**房间**分配，房间和它里面的任务共用一个），并行频道互不污染。**采纳=merge**（§3.5）。Git/文件/diff 面板可看。
- **VCS = git**：每个项目一个主仓，每频道一个 `git worktree`，检出在这棵树自己的分支上。芝士在容器里那次 `git commit` 直接就把分支往前挪了——没有导出、没有代推、也没有一步会失败的中转；平台只读分支（采纳/diff/PR）。`backend/app/domain/repository/service.py`。
- **沙箱执行**：每**房间**一个常驻 Docker 容器（§3.2），`--memory/--cpus/--pids-limit` 是一份**房间**预算（`SANDBOX_MEMORY_GB`/`SANDBOX_CPUS`/`SANDBOX_PIDS_LIMIT`）；房间里每个频道占一个 tmux 会话，各自的频道 id、回调令牌、`CLAUDE_CONFIG_DIR`、工作目录、预览端口都写在会话环境里（`tmux new-session -e`），互不串。agent 的原生 Bash 在容器里跑，碰不到宿主机。`exec_in_sandbox` 另提供 `--network none` 的一次性执行（强隔离场景）。
- **文件面板（重点：看代码 / 轻量改代码）**：用户很看重**在平台里直接看代码、并能少量改代码**——文档面板的「文件」标签列出**当前频道工作区**的文件树，点开看内容(代码高亮)，可就地小改。所以：文件接口必须带 `?topic=`(读频道 worktree,不是空的 base 仓);芝士产物必须写进工作区(`./`)而非 `/tmp`,否则文件面板看不到、也不进版本库。`GET /api/projects/{id}/{files|file}?topic=` · `DocPanel` 文件标签。
- **实现**：接口 `GET /api/projects/{id}/{files|file|git/diff}`（`files|file|git/diff` 带 `?topic=` 看频道工作区/分支；`git/diff` 拒 ref 选项注入）。

### 3.11 Space / Task Template / Task  ✅ 协议侧 / 🟡 资源侧

- **行为**：机构（Space）发布 Task Template（协议：资源包 + 条件）→ Task；项目**链接 Task = 接受协议**，可**断开**；链接时把模板的默认 agent 类型给这个项目的默认 agent。验收时按协议条件强制（如某频道须外部成员验收）。
- **实现**：`backend/app/domain/{space,task,project}/`；接口 `POST/DELETE /api/projects/{id}/tasks/{task_id?}`、`/api/spaces/{id}/templates`、`/api/templates/{id}/tasks`。协议强制在 `AcceptService._enforce_protocol`。
- 🟡 资源包（`resource_pack`）只存不发放；多 reviewer 协议、必做频道自动创建未做。

### 3.12 反馈（Feedback）  ✅ 主干 / 🟡 附件

- **行为**：平台自带反馈系统，人和芝士都走同一条链路。
  - **人提反馈**：反馈中心（`/feedback`）按 Tab 筛选（全部 / 热门 / 已完成；另有「我的反馈」一页），提交时选类型（bug / 建议 / 其他…）和可见性；每条有个人类可读编号 `display_no`（如 `FB-7`，由 PG 序列 `feedback_seq` 生成）。
  - **芝士主动提**：芝士在频道里干完活，可以直接把一条反馈**作为提案卡**发进对话流（`cheese_feedback(action=propose)`）。卡上最显眼的是**「你当时说的」**（引用用户原话；用户没就此说过话时提案带 `user_said_absent`，卡上不出这个标题，只写一行「用户没有就此说过话（芝士主动发现）」），下面才是判断依据 / 发生了什么 / 复现 / 证据；用户点**采纳**才真的建出反馈（提交者=点的人，作者=卡上的芝士），点**不用**按**指纹**记一条 dismissal，同一指纹不再出现。每频道每天限 2 条（`settings.feedback_proposals_per_topic_per_day`），超了回 412 并说明是三道限流里的哪一道。
  - **可见性**：`public` / `private`。私密条目只有提交者本人、平台管理员、以及「提出它时在那个房间里、且今天还读得到那个房间」的人看得到（结论 47 的三档；房间来源只有发送提案卡那条路留得下，`topic_id` 不是请求体字段），列表对别人不显示（对无权者与不存在是同一个 404），且没有支持按钮、只挂一个中性的「私密」标签。平台管理员白名单是 `settings.platform_admin_handles`（环境变量 `PLATFORM_ADMIN_HANDLES`，旧名 `FEEDBACK_ADMIN_HANDLES` 仍认；部署必填，见 `AdminService`）。
  - **互动**：评论（可删自己的）、支持（一人一次，可取消）。
  - **管理端**（`/admin/feedback`）：改状态 / 优先级、指派负责人、标安全（`security` 是 `private` 之下的**读时收窄**——公开条目一旦标上，读路径也按私密鉴权）、加备注（只增不改）。管理端**没有**「转为公开」按钮：可见性由提交者定，管理员不能替他把私密的东西亮出来。
  - **默认筛选**：没有。2026-10-28 起「全部」装所有公开反馈（不论类型、不论是否办完）——此前「已解决的 bug 沉底」那条已撤销，因为它让「全部」比「已完成」还少，而屏幕上没有一句话解释少掉的那些去哪了。状态筛选只列当前栏位里真能出现的状态。
- **实现**：`backend/app/domain/feedback/`（`models.py` / `repositories.py` / `services.py` / `schemas.py` / `proposals.py`）；路由 `api/routes/feedback.py`（`/api/feedback`）、`admin_feedback.py`（`/api/admin/feedback`）、`admin_members.py`（`/api/admin/admins`，成员管理）、`feedback_proposals.py`（`/api/topics/{id}/feedback-proposals`）；平台管理员那一域在 `backend/app/domain/admin/`。**提案卡就是一条 `kind=message` 的 `Block`**（`meta.feedback_proposal`），不另开表；「采纳」在该块上落锁并建反馈，作者从卡上取、提交者取调用者。前端 `views/feedback/`（中心 / 详情 / 管理端 / 设计图）、`components/feedback/`、`stores/feedback.ts`、`api.ts`；对话流里那张卡是 `components/feedback/AgentFeedbackCard.vue`（`TopicChatColumn` 挂载）。
- 🟡 附件上传未接：表单里按钮是灰的并写明原因（等后端字段）。🟡 管理端指派是自由输入 handle（平台级页面拿不到项目成员名册）。

---

## 4. 技术架构

- **分层**：Route → Service → Repository → Model（`backend/app/api/routes/` → `domain/**/services.py` → `repositories.py` → `models.py`）。路由自动发现。
- **后端**：Python 3.13、FastAPI、SQLAlchemy 2.0 async（asyncpg）、PostgreSQL、Alembic 迁移、Pydantic v2。响应封套 `{code,message,data}`，错误用 `app.core.errors`。
- **前端**：Vue 3 + TS + Vite + Vuetify 4 + vue-router + TipTap（实况文档与各处富文本，共用一套扩展）+ marked/DOMPurify。
- **AI**：芝士是跑在中心会话机上的 Claude Code 进程（`harness/claude_code/`），文件与命令通过执行器落在房间的机器上；模型请求经平台的计量代理（订阅）或网关（API-key 供应商）出去；平台动作走 `cheese` CLI + token 鉴权。
- **VCS**：git。每个项目一个主仓，频道用 git worktree 检出在自己的分支上；提交由芝士自己做，平台只读分支（采纳/diff 走 git）。
- **测试**：`backend/tests/`（unit/integration/contract），内存 SQLite + StubAgent，行为测试。当前 **121 passed**，ruff/pyright/vue-tsc 全绿。真模型 smoke 脚本 `backend/scripts/smoke_*.py`。

---

## 5. 实现现状总览

- ✅ **完整**：三层频道树、双树块 schema、对话/召唤/全消息感知+发言者标签、实况文档读写、验收状态机(单卡/归档冻结/撤销鉴权/采纳=merge)、通知分级/收件箱/拍板/限流、仪表盘度量、Space/Task 协议链接/断开、项目文档保留左栏、栏宽拖拽、工具钉住、现场(Claude Code 风格)、反馈（中心/详情/我的反馈/管理端 + 芝士提案卡 + 指纹去重与每日配额）。
- ✅ **沙箱架构**：每频道在隔离 Docker 容器里跑 claude + 原生工具（真代码执行）；平台动作走 cheese CLI（Claude Code Skill）+ token 鉴权，已删 MCP；每频道 = git worktree（芝士自己提交推送）= 常驻容器里的一个 tmux 会话（跨回合复用），容器按房间共用；采纳/diff 走 git。activity/summary/私聊 全路径统一走沙箱+cheese。
- 🟡 **部分**：记忆自动提取、总览风险板块、改文档对话事件、资源包发放。
- ⛔ **依赖外部基础设施**：会议 ASR。

> 剩余项的精确清单见 spec-align 复审 backlog（`tmp_review/backlog2.md`，工作区临时文件）。开发/测试/UI 迭代流程见 `docs/workflows.md`。

---

## 6. 接口速查（按域）

```
项目   POST /api/projects · GET /api/projects[/{id}] · GET /{id}/{overview,decisions,private-chat,contributions,summary,usage}
频道   POST /api/topics · GET /api/topics?project_id= · GET /{id}[/blocks|transcript|children|doc|docs|usage]
       PUT /{id}/doc · POST /{id}/tasks · POST /{id}/teammate-tasks · POST /{id}/reopen · POST /api/blocks/{id}/upgrade
任务   {id} 是任务的：GET|PATCH /{id}/task · POST /{id}/{start,close,title,messages} · GET /{id}/document，其余同频道
对话   POST /api/topics/{id}/messages（人和队友同一条；作者取自凭据，请求体里的 author 不作数）
       WS  /api/rooms/live?token=<会话 token>（必带；一页一条，按房间订阅，只推送，不收消息）
验收   POST /api/topics/{id}/accept-card · GET 同路径 · POST /api/accept-cards/{id}/{accept,reject,reassign,revoke}
通知   GET /api/projects/{id}/{notifications,inbox} · POST /api/projects/{id}/notifications
       POST /api/notifications/{id}/{read,feedback,resolve}
成员   GET/POST /api/projects/{id}/members · PUT/DELETE .../{handle} · DELETE .../membership（自己退出） · GET .../{handle}/summary
机构   POST/GET /api/spaces · GET /spaces/{id}/dashboard · POST/GET /api/spaces/{id}/templates
任务   POST/GET /api/templates/{id}/tasks · POST/GET/DELETE /api/projects/{id}/tasks[/{task_id}]
工作区 GET /api/projects/{id}/{files,file,git/diff}
个人   GET /api/users/{handle}/{profile,topics} · DELETE /api/users/me/understanding/{id} · GET/PUT /api/users/{handle}
反馈   GET/POST /api/feedback · GET /api/feedback/{meta,counts,mine,{id},{id}/comments} · POST /api/feedback/{read,{id}/comments,{id}/supports}
       管理端 GET/PATCH /api/admin/feedback[/{id}] · POST /api/admin/feedback/{id}/{status,notes}
       提案 GET/POST /api/topics/{id}/feedback-proposals · POST .../{block_id}/{accept,dismiss}
```

（路径前缀以各 router 为准；部分 router 用空前缀并写全路径，见 `backend/app/api/routes/`。）
