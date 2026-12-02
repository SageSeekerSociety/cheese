# Cheese 记忆系统重构实施计划：从会话文件树迁移至数据库平台工具与读会话记录的 Dream

> 基线代码：`origin/main` @ `e65ffa8f4a90a2205b3e5d4ac4685eadc6aed1e0`
> 对齐决策：Owner 拍板方向（平台工具直写数据库、1A / 2A / 3A / 4B、全机模式保留 `selfHostedHint`、Codex/pi 房间记忆延后、Dream 读会话记录并推翻 #1336、带来源归属记录他人陈述、五项工程教训）；2026-12-01 拍板上线方式（一次切换、不收割旧会话、切换前整库备份作为唯一回滚）、例行事务写记忆（项目与个人都允许）、Dream 触发阈值（沿用 1000 万输出 token / 4 小时）、个人芝士后台整理读本人对话。
> 生产约束：无独立 staging，`dev`（okcheese.com）即生产部署。部署先跑迁移再换容器（`deploy/deploy-docker.sh:1255-1259`），每个迁移独立提交（`backend/alembic/env.py:68,121`）。测试只在 CI 与本地跑。
> 标注约定：现状代码引用均附 `origin/main` 的 `path:line`；未直接在代码/文档验证的工程推导显式标注 **`[推断]`**。

---

## 0. 背景、现状核查与架构转向

### 0.1 现状盘点与痛点

当前项目记忆采用「数据库为真相 + 会话目录 `~/.cheese/memory/` 为副本 + 回合前后双向三方对账」架构：

1. **存储与混合表**：`MemoryFileRecord`（`backend/app/domain/memory/models.py:191-248`）把正文条目 `.md` 与手工维护的索引 `MEMORY.md` 混存在 `memory_files` 同一张表中；正文与逐行 `key: value` frontmatter（非完整 YAML，`backend/app/domain/memory/files.py:150-190`）揉在单一 `content: Text` 列中。面板写入接口对残缺 frontmatter 与超长 `description` 只返回 warning 不拒绝（`backend/app/api/routes/memory_files.py:210-237`），线上可存在缺失 `description`/`type` 或超长 `description` 的老行。
2. **脆弱的文件树同步与多写入方索引**：每个座位在自己的目录下维护一份副本（`backend/app/domain/agent/harness/claude_code/runner.py:835,873-885,2398-2511`、`remote_execution/client.py:439,1302-1325`、`remote_execution/proxy.js:110-120`），依赖 `.baseline.json` / `.bases.json` / `.laid.json` / `memory-handoff/` 与 `memory_handoffs_applied` 表（`models.py:468-489`）做三方合并、索引按行合并（`tree.py:352-401`）与本轮被拒新索引行清理（`tree.py:242-285`，原有悬空指针与指向未落盘文件的行仍会保留）。同时存在大量真实写入与索引维护方：会话对账、Dream、项目面板写/删、项目删除 `DELETE /memory/{entry_id}`（`api/routes/memory.py:128-173`）、历史恢复 `history.restore`（`domain/memory/history.py:104-196`）、项目技能审批吸收（`api/routes/project_skills.py:101-125,510-537`）、老记忆迁移计划生成与执行（`domain/memory/migration_service.py:235-257,429-497`）、个人芝士工具/设置页/清空/tidy（`api/routes/assistant.py:967-1045`、`api/routes/assistant_agent.py:938-1014`、`domain/assistant/memory.py:42-188`、`domain/assistant/memory_tidy.py:210-302`），极易漂移。
3. **私聊指针跳过问题**：私聊中平台不直注 `private/<handle>/MEMORY.md`，仅给指针要求模型每轮先 `Read`（`files_store.py:444,467`、`prompts/memory.py:41-53`），不得不以 `memory_private_index_unread` 统计跳过次数（`memory_ledger.py:284`）。
4. **主线被迫保留 Write/Edit**：`Kind.main_line`（`prompts/profiles.py:69-100,260-300`）保留 `Write`/`Edit` 并配置 `writes="memory"`（`prompts/profile.py:106-118`、`room/system_prompt.py:87-98`、`proxy.js:314-325`）的唯一目的是写 `~/.cheese/memory/`；任务、支线、私聊则通过 `ROOM_TOOLS` 持有文件工具。
5. **个人芝士与项目记忆分裂，且 personal tidy 不可撤销**：个人芝士走 `cheese_memory.{save,read,forget}`（`backend/sandbox/cheese:2532,2673-2676,3263,3687`、`agent/personal/session.py:122-124`），文档芝士走 `cheese_memory.project`（`agent/document/session.py:62`、`sandbox/cheese:3219-3221`）；`MemoryFileChange.project_id` 非空（`models.py:287-293`）导致 `files_store.py:131-161` 跳过 `personal` 改动记录，且 `assistant/memory_tidy.py:17,253-302` 既无法撤销也没有对依赖条目做版本快照校验；后台整理只读已有记忆、不读本人对话（`memory_tidy.py:12-14`），只合并/删除/改写，不新增事实。个人芝士的例行事务现被禁止写个人记忆（`assistant_agent.py:959-960`，理由见 `assistant/memory.py:11-13`）。
6. **Dream 只整理不提取且局部失败口径有缺口**：`dream.py:14-19`、`dream_prompt.py:15` 遵守 #1336「整理只整理，不提取」；`memory_ledger.py:536-550` 仅以 `team.failure` 判定失败，忽略 private 失败；`MemoryDreamState` 只有单一项目级 `last_dream_at`（`models.py:348-376`）。现有 Dream 经 `read_tree` / `apply_tree` 读写文件树视图（`memory_ledger.py:52-57,608,649`）。
7. **与旧文档的分歧**：`docs/plans/2026-09-19-architecture-v2.md:147-148,376,684-800,1437`（I15、I16、§2.6 结论 61）以及 `docs/manual/dev/memory.md`、`docs/manual/dev/context.md:144`、`docs/manual/dev/skills.md:69`、`docs/plans/2026-09-19-refactor-decisions.md:90`、`backend/app/domain/skill_library/private_chat.md:11`、`docs/site/gen/memory_limits.py`、`docs/site/build.mjs:465-480`、`frontend/src/views/demo/DemoBackstage.vue:15-27` 均内含旧文件树或 #1336 叙述，必须在旧树退出时同 PR 清理并回写 `#1336`。

### 0.2 目标架构与不可违背约束（对齐 Owner 决策）

- **唯一读写通道**：项目记忆（`team`、`private`）不再在座位目录铺设文件树；统一通过平台 MCP 工具 `cheese_memory`（动词：`list` / `read` / `create` / `update` / `delete`）直连后端数据库，所有其他真实写入方（面板、删除、技能吸收、历史恢复、老迁移、Dream、个人芝士）全部汇入同一结构化存储边界（下称写入边界：统一管长度、凭据扫描、改动历史与权限）。
- **平台单写 L1 索引 + 轮次/主机绑定鉴权**：L1 索引由平台根据结构化行实时渲染并执行注入预算上限，不再存在可编辑的 `MEMORY.md`；权限全部由后端从当前活跃轮次授权记录、实际会话主机与数据库真相判定，不信任工具入参中的身份、房间或作用域声称。
- **Harness 范围**：保留 `Harness.keeps_memory` 开关（`harness/__init__.py:328,371`、`session_host/sessions.py:76-82`），Claude Code 为 `True`，Codex 与 pi 的房间记忆保持 `False`（延后支持，不注入房间记忆提示词/索引、不暴露房间 `cheese_memory` 工具）。文档芝士（跑在 `pi` 上）的既有只读 `team` 记忆能力独立走其专用读者权限路径，不受房间 `keeps_memory(pi)=False` 牵连。
- **1A（私聊直注私有索引）**：私聊中平台直接把该成员的 `private` L1 索引通过 `PrivateText` 块 + `AgentSession.told` 摘要注入上下文，并在索引被清空或主机切换时发出明确替换与权限复核；移除「每轮先 Read `private/.../MEMORY.md`」的提示词与 `memory_private_index_unread` 埋点。
- **2A（私密频道视同频道）**：私密频道（`Topic.members_only == True` 且 `is_private == False`）在 `private` 记忆上按频道处理（仅本次答复成员的 `communication` 记录，只读不新建：它会注入公开频道），且沿用 `seats_only(topic)`（`backend/app/auth/audience.py:32-35`）使 `team` 只读。
- **3A（每次写记忆一条折叠 diff 记录）**：每次 `cheese_memory` 的实际变更成功时，在同一事务内生成一条幂等折叠运行记录（`EVENT_MEMORY_CHANGED`，`detail` 为单条 unified diff），并在事务提交后推送至正确的目标会话；私有 3A 记录与全局/管理员运行记录入口严格隔离。
- **4B（个人芝士独立 PR 统一动词 + 修复 tidy 可撤销）**：个人芝士在独立 PR 中迁移至统一 5 动词（`list`/`read`/`create`/`update`/`delete`），保留 `personal` 独立作用域、仅个人面板可用、`AssistantRules.memory` 开关（补齐禁读），统一接通设置页、工具、清空、既有撤销卡与后台 tidy，修复 `assistant/memory_tidy.py` 并发安全与整轮撤销；按 Owner 决定解除个人例行事务的写入禁令，并让后台整理像新 Dream 一样读本人对话、从中提取新记忆（§6.3）。
- **例行事务写记忆**：项目例行事务沿用现有权限写 `team` / `private`；个人例行事务允许写 `personal`。原禁令防的是例行事务读到的网页或他人消息被写进记忆；放开后由写入边界的凭据扫描与 `WHAT_NOT_TO_SAVE` 规则继续约束。
- **全机模式提示**：`self_hosted` 执行环境保留现有通用提示 `selfHostedHint`（`frontend/src/i18n/messages/zh-CN/compute.json:6`、`frontend/src/components/EnvironmentPicker.vue:96`），不新增记忆专用告警；权限判定仍完全由平台执行。
- **Dream 读会话记录**：借鉴 Anthropic 2026-11-06《The components of agent memory》思路，推翻 #1336，将 Dream 升级为「从可核验的真实对话消息中提取 + 整合去重」的无状态网关调用；将个人侧「不记别人说的话」改为「在正确作用域内记录带可核验来源归属的事实」。
- **五项工程教训落地**：
  1. `WHAT_NOT_TO_SAVE` 显式清单（按检测器真实能力区分硬拒与提示词/作用域边界）；
  2. 平台签章且基于可核验消息引用的最小 Provenance；
  3. 单一索引构建器 + 注入预算硬上限（消除多写入方 `MEMORY.md`）；
  4. Dream 排除自身会话与自身用量；
  5. 读会话记录的 Dream **只能写入产出该记录的同一作用域**，且 Private Dream 对 `communication` 保持只读。
- **既有平台事实**：
  - 会话记录原样入库、读取时由 `session_record.service.read(..., as_written=False)` 执行凭据脱敏（PR #5463，`session_record/service.py:127-131,726-730`、`core/obs.py:29-43,86-145`）；
  - 跑在成员电脑上的会话仅携带电脑主人的私有记忆（`turn_speakers.private_memory_for` / `talk_notes_for`，`turn_speakers.py:47-109`；归属由 `DeviceRow.owner_user_id` 优先，仅订阅主机回退 `DeviceClaudeLoginRow.logged_in_by_user_id`，未知则不给私有数据，`agent_instance/own/ownership.py:32-48,81-117`）；
  - Dream 连续失败指数退避（PR #5456，`dream.py:97-104,162-169,213-239`）与重启中断补记（`dream.py:92-95,242-294`、`alembic/versions/e5a7c3d91b20_settle_interrupted_dream_runs.py`）。

---

## 1. 数据模型、全写入方边界与一次切换方案

### 1.1 一次切换原则（Owner 2026-12-01 拍板）

- 遵循 `AGENTS.md`「一张表只存一种东西」与「做完决定就删旧路」：`memory_files` 承载 `team` / `private` / `personal` 三级结构化记忆，保留现有行 `id`（`DELETE /memory/{entry_id}` 直接引用，`api/routes/memory.py:128-173`）。
- **加新列、迁移数据、删旧代码、删旧列旧行在 PR 1 一次完成**，不设新旧代码并存的过渡版本：
  1. **切换迁移是单个 Alembic 迁移、单个事务**（`env.py` 的 `transaction_per_migration=True`）：加列 → 回填 → 抢救 `MEMORY.md` 散文 → 校验 → 删 `MEMORY.md` 行与旧列旧表 → 收紧约束。任何一步失败整份回滚，数据库保持切换前原样，部署脚本不换容器（`deploy-docker.sh:1259`），旧版本照常服务。
  2. **迁移提交后到新容器接管前的几分钟**，旧容器访问记忆表会报错——Owner 已接受。
  3. **切换时在途会话里写下、尚未同步回平台的记忆可能丢失**——Owner 已接受，不做旧会话收割。
  4. **回滚只有一个**：切换部署前手动跑一次整库备份（§9.2），出事时用它恢复。不设逐步回滚。
- **与仓库迁移规则的关系**：`.claude/rules/migrations.md` 第 3、4、5、7 条要求加非空列分步、删列分两次发布、索引 `CONCURRENTLY`、大回填走后台任务，并由 `.claude/scripts/check-migration-safety.py` 在 CI 检查。切换迁移按该规则提供的逐句例外标注写明理由：`# migration-safety: allow drop-column — Owner 2026-12-01 拍板一次切换，部署窗口内的请求报错已接受`，`drop-table`、`index-not-concurrent` 同样逐句标注。第 8 条（不引 `app.*`）照守：解析器冻结拷贝进迁移文件并注明出处。回填按第 7 条用 `tests/integration/migration_replay.py` 在 CI 测（迁到上一版 → 造数据 → 迁到本版 → 断言）。

### 1.2 表结构变更

#### A. `memory_files`（结构化列）

切换迁移以 `migration_helpers.with_lock_retries("memory_files, memory_file_changes, memory_handoffs_applied")` 开头（`backend/alembic/migration_helpers.py:59-100`），新增并回填后设为 `NOT NULL`：

| 列名 | 类型 | 约束与说明 |
|---|---|---|
| `name` | `String(200)` | kebab-case slug（不含 `.md`）。列宽 200 确保所有历史合法路径（上限 200 字符）均可无损读写删改。 |
| `memory_type` | `String(16)` | 枚举值：`user` / `feedback` / `project` / `reference` / `communication`；CHECK 约束：`team` 禁 `user`/`communication`，`personal` 禁 `communication`。 |
| `description` | `String(200)` | 单行索引钩子（新写入硬上限 `DESCRIPTION_MAX = 120` 字符；列宽 200 容纳历史数据，超长历史行见 §1.4）。 |
| `body` | `Text` | 纯记忆正文，不含 frontmatter（新写入硬上限 `BODY_MAX = 1000`，`communication` 为 `TALK_BODY_MAX = 300`）。 |
| `provenance` | `JSONB` | 平台签章的最小可核验来源元数据（结构见 §1.3），默认 `{}`。 |

同一迁移删除 `MEMORY.md` 行、`DROP COLUMN content`、删除 `path`（由 `name` 取代，不留生成列）。

唯一约束与索引：
- 唯一约束改为 `(project_id, scope, owner_handle, name)` 与 `(owner_handle, name) WHERE scope = 'personal'`（现有对应约束见 `models.py:212-230`，`team` 的 `owner_handle` 哨兵为空串 `""`，`:239-240`）。
- 新增 `ix_memory_files_scope_updated (project_id, scope, owner_handle, updated_at DESC)`，加速 L1 索引渲染与确定性分页（在切换事务内普通建索引，逐句例外标注）。

#### B. `memory_file_changes`（支持 `personal` 变更记录、统一快照与整轮 tidy 撤销）

现状 `MemoryFileChange`（`models.py:251-325`）的 `project_id` 为非空（`:287-293`），`writer` 为带 `create_constraint` 的枚举（`:306`），`before`/`after` 为 `Text`，`diff_of` 仅处理文本不处理元数据。

切换迁移内变更：
1. `project_id` 改为可空，加 CHECK `ck_memory_file_changes_scope_project`：`(scope = 'personal' AND project_id IS NULL) OR (scope != 'personal' AND project_id IS NOT NULL)`。
2. 新增部分索引 `ix_memory_file_changes_personal_created (owner_handle, created_at DESC) WHERE scope = 'personal'`。
3. 扩展 `MemoryWriter` 枚举（`writers.py:10-35`）与 `ck_memory_file_changes_writer`：新增 `assistant_tidy`。
4. 新增可空列 `entry_id: UUID` 与 `before_version: Integer` / `after_version: Integer`：精准绑定被改/被删行的主键与版本，避免「删后同名重建把 `version` 重置为 1」导致撤销或冲突校验误判。
5. **单一精确快照**：`before` / `after` 继续作为唯一完整快照源（规范化序列化包含 `name` / `memory_type` / `description` / `body` / 最小 `provenance`），所有 diff 均从其派生。旧版 markdown 快照保持可读，恢复时按结构化转换器解析并校验写策略。
6. 删除 `history.py:141-196` 的 `_point_index_at` / `_removed_index_line`（索引实时生成，恢复条目自动重现于索引中，`:199` 起的 `purge_expired` 保留）。

`personal` 写入在 PR 3（4B）开始记入本表；PR 1 期间个人写入沿用现状不记历史。

#### C. `memory_dream_states` / `memory_dream_runs`（分作用域游标、独立退避与积压续跑，PR 2）

现状 `MemoryDreamState`（`models.py:348-376`）只有单一项目级 `last_dream_at` 与 `claimed_at`，`MemoryDreamRun`（`:378-405`）已有按 `team` 摘要 + `private` 聚合计数的公开统计口径（`memory_ledger.py:688-710`）。

PR 2 迁移（只加可空列，按常规规则）：
1. `memory_dream_states` 新增：
   - `scope_cursors: JSONB`（默认 `{}`）：按作用域键（`"team"`、`"private:<handle>"`）分别存储：
     - `cursor`：单调稳定游标（见 §5.3，含 `record_at`、`conversation_id`、`agent_handle`、`sequence` 及入库顺序键 `ingested_at` / `row_id`）；
     - `pending_backlog: bool`：上一轮是否因单轮预算上限或部分失败尚有未消费积压；
     - `failure_streak: int` 与 `last_failed_at: iso8601 | null`：分作用域独立指数退避；
     - `cutoff_at: iso8601`：该作用域纳入会话记录提取的历史起点。
   - `lease_token: UUID | None`（与 `claimed_at` 配套）：每次 `claim` 生成新 `lease_token`，各作用域提交事务前二次核验，防止 lease 过期后慢请求晚写覆盖。
2. `memory_dream_runs` 沿用现有公开统计字段，仅在 `status` / `summary` 中记录每个终态（`ok` / `partial` / `refused` / `conflict` / `truncated` / `noop` / `interrupted` / `failed`），`private` 仍严格只出聚合计数（`memory_ledger.py:688-710`）。

#### D. `turn_memory_grants`（活跃轮次与实际主机绑定的工具授权表，PR 1 新建）

现状 `MemoryLedger._turns`（`memory_ledger.py:150-156`）是后端单进程内存字典，跨 API worker 与进程重启即丢失；而会话启动凭证 `mint_session_token`（`harness/channel.py:11-30`）有效期长达 30 天，仅绑定 `(project_id, conversation_id, agent_handle)`，不区分轮次、harness、launch 或执行机凭证（`sandbox_auth.py:117-144`）。

| 列名 | 类型 | 说明 |
|---|---|---|
| `work_id` | `UUID` (PK, FK `agent_turns.id`) | 对应当前活跃轮次（与 `AgentTurn` 一致，`turn/state/authority.py:53-74`）；轮次是否已结束只看 `agent_turns.stopped_at`，授权表不另存一份 |
| `project_id` | `UUID` | 项目 ID |
| `conversation_id` | `UUID` | 对话 ID（房间/任务/支线/私聊） |
| `agent_handle` | `String(128)` | 座位 agent handle |
| `harness` | `String(32)` | 实际运行的 harness（必须 `keeps_memory(harness) == True`） |
| `launch_id` | `String(128)` | 本次 runner 启动标识，与请求所携会话/主机上下文核对 |
| `host_id` | `String(128)` | 实际承载会话的主机标识（平台 session host 或成员电脑 `device_id`） |
| `allow_team_write` | `Boolean` | 由 `not seats_only(room)` 等后端规则在开轮时计算 |
| `private_mode` | `String(16)` | `none` / `full`（私聊本人）/ `communication`（多人场合答复成员） |
| `allowed_owners` | `JSONB` | 已通过 `private_memory_for` / `talk_notes_for` 过滤且经主机归属核验的 owner handle 列表 |
| `grant_version` | `Integer` | 每次 steer 扩权/收回递增，用于并发更新防覆盖 |

生命周期规则：
- **开轮签发**：在 `turn/steps/send.py` 派发输入给已验证的 runner 之前落库，绑定 `(work_id, conversation_id, agent_handle, harness, launch_id, host_id)`。
- **Steer 扩权与收回**：在 `chat_live_input.py:135-199` 的输入登记与回执确认路径上（`register_input` 收到确认后）扩充 `allowed_owners`（重新过 `talk_notes_for` 与主机核验）；若 steer 送达失败、回滚或轮次结算，立即收回未送达作者。
- **结账关闭**：轮次结束（含正常完成、中断）由轮次自己的生命周期写 `agent_turns.stopped_at`；鉴权时校验 `authority.turn_is_open(work_id)`，runner 替换由 `launch_id` 对不上拒绝。

#### E. 删除的旧表与保留的只读遗留表

- `memory_handoffs_applied`（`models.py:468-489`）：切换迁移内 `DROP TABLE`。
- `memory_entries` / `memory_dreams`（`models.py:118-188`）：保留旧查询、老迁移读取与用户删除（`api/routes/dashboard.py:283-294` → `domain/memory/store.py:51-66`，`DbMemoryStore.remember` 在 `:88-99` 虽保留但无活动工具调用；`MemoryEntry` 外键指向 `memory_dreams`），本次重构不删表。

### 1.3 最小可核验 Provenance（Platform-Stamped）

仅保存**最小可核验字段**，说话人展示名、房间标题与可读视图均在展示时从原记录/DB 按当前读者的权限投影：

```json
{
  "source_kind": "turn | dream | panel | assistant | assistant_tidy | restore | migration | legacy_file",
  "actor_handle": "cheese | alice | ...",
  "recorded_at": "2026-11-30T05:00:00+00:00",
  "conversation_id": "uuid-or-null",
  "turn_id": "uuid-or-null",
  "dream_run_id": "uuid-or-null",
  "sources": [
    {
      "kind": "block | entry | assistant_message",
      "id": "uuid",
      "version": 3,
      "quote": "经清洗核对的短摘录（≤280字）",
      "observed_at": "2026-11-30T04:58:00+00:00"
    }
  ]
}
```

**服务端防伪与来源核验规则**：
1. `source_kind`、`actor_handle`、`recorded_at`、`conversation_id`、`turn_id`、`dream_run_id` 全部由服务端从凭证、活跃轮次授权与服务器时钟写入，忽略入参同名字段。
2. 模型在 `create`/`update` 或 Dream 提取时，不直接提交自由编造的 `said_by` / `where`，而是提交平台可解析的引用 `source_ref`（消息/记录 `block_id`，或整理已有事实时引用同作用域的既有 `entry_id + version`）与 `quote` 摘录区段：
   - **范围校验**：实时工具调用时，引用的 `block_id` 必须属于当前对话且在本次可读范围内；Dream 时，引用的 `block_id` 必须位于本次喂给该作用域的真实消息集合内，引用的 `entry_id` 必须匹配本次快照的 `(id, version, scope)`。
   - **原文与凭据校验**：后端读取原消息经 `scrub_secrets` 清洗后的正文，校验 `quote` 确为其规范化子串（且 `len(quote) <= 280`、`scrub_secrets(quote) == quote`），并由服务端从该 `block` 取真实作者（`block.author`）、原始时间（`block.created_at`）与原始可见范围，**模型无法伪造谁说了什么**。
   - **转述规则**：私聊中「甲转述乙说过 X」时，证据绑定到直接发言人甲的 `block_id`，正文如实表述「甲转述乙说……」，绝不将乙伪造为房间直接发言人。
   - **跨可见面重验与投影**：任何扩大可见范围的路径必须重验来源可见性；面板、历史、diff 与 409 冲突响应均按调用者/读者自身权限投影 `sources`（多人轮次不返回私聊来源摘录）。

### 1.4 历史行转换规则（切换迁移内执行）

鉴于历史写入允许任意长度 `description`（`files.py:150-190`、`routes/memory_files.py:210-237`）、200 字符合法路径、残缺 frontmatter 与 `MEMORY.md` 散文，转换遵循以下统一规则：

1. **切换前只读审计**：PR 1 合并前，对生产库跑一次只读审计脚本（只有 `SELECT`），输出各作用域行数、解析失败行数、超长 `description` / 路径 / 正文行数、`MEMORY.md` 悬空指针与非指针散文清单、已批准未执行的旧迁移计划数。结果决定切换迁移的批量写法（行数是否超出 `migrations.md` 第 7 条的约 1 万行 / 10 秒）与是否需要额外分支。
2. **迁移内转换**：解析器冻结拷贝进迁移文件（不引 `app.*`）。因为转换与删旧列在同一事务内完成、旧代码在事务提交前看不到中间态，不存在新旧版本交替改写同一行的窗口，无需条件版本回填与重扫对账。事务末尾校验每条非索引行的 `name` / `memory_type` / `description` / `body` 均已填好且满足 CHECK，任何一条不满足即 `RAISE`，整份回滚。
3. **完整解析与残缺分支共用同一套历史类型、长度与隐私规则**：
   - `name`：取 `row.path[:-3]`（保留完整历史路径长度直至 200 字符；若存在非合法字符的早期脏路径，确定性规范化并在冲突时追加短哈希，原路径记入 `provenance.legacy_path`）。历史超 64 字符的既有 `name` 在新工具的 `read`/`update`/`delete` 中放行（64 字符上限仅限制新 `create`），避免老条目「看得见却删不掉」。
   - `memory_type`（严格保护私有可见面）：
     - **仅当旧 `talk_view` 通道（`files.py:549-558`，即完整解析成功且 `type == communication` 且符合既有合法性）已确认为 `communication` 的 `private` 行**，才保留 `communication`；
     - 任何残缺/解析失败行、以及 `team` 中的 `user`/`communication`、`personal` 中的 `communication`，**一律不得设为 `communication`**（按作用域降级为 `project` 或 `feedback`），并在 `provenance.legacy_flag` 标记供人工复核，杜绝把未分类私聊笔记放进多人频道。
   - `description`：单行规整；超过 200 字符时完整原值保留在 `provenance.legacy_raw_description`，列内按 200 字符安全截断；缺失时依次回退到同作用域 `MEMORY.md` 对应条目 `hook`/`title` → `body` 首行非空文本。
   - `body` 与额外 frontmatter：历史超长正文不截断，原样落库并标 `provenance.legacy_over_limit = True`（下次 `update` 强制收口至上限）；空正文以占位说明保底并标 `legacy_empty = True`；解析器未识别的额外 frontmatter 键保留在 `provenance.legacy_extra_frontmatter`。
4. **`MEMORY.md` 散文抢救**：对同作用域 `MEMORY.md` 中任意非空非指针散文、以及指向不存在条目的悬空指针行（它的钩子可能是那件事唯一的记录），确定性抢救为独立条目（占位名 `legacy-memory-index-notes`，已存在则按确定性后缀 `-2` / 短哈希消歧），再删 `MEMORY.md` 行，确保零静默丢失。
5. **审计结果（2026-12-01，生产）**：680 行（`team` 394 条、`private` 236 条、`personal` 1 条，另 49 份 `MEMORY.md`），远低于第 7 条的 1 万行，切换迁移在事务内直接回填；`memory_migration_plans` 为空，没有已批准未执行的旧计划；需按上面规则处理的有 1 条 `type` 非法的 `team` 行、24 条 `description` 超过 120 字（其中 6 条超过 200 字）、2 条 frontmatter 的 `name` 与文件名不一致（以文件名为准）、1 行悬空指针；索引里另有 2 行 Markdown 标题（索引自己的标题），标题行不当作散文抢救。`memory_file_changes` 里 129 条 `MEMORY.md` 快照随索引一起删除。脚本与输出：`cheese-ops/scripts/memory-cutover-audit-20261201.{sh,py}`、`cheese-ops/logs/memory-cutover-audit-20261201-*.log`。

### 1.5 全仓真实写入方清单（PR 1 全部切到写入边界）

PR 1 中以下所有真实写入方切换至统一结构化 `MemoryFileStore` 边界（统一校验、统一审计，不再有 `MEMORY.md` 与 `content`）：

| 写入方 | 现行代码位置 | PR 1 改造要点 |
|---|---|---|
| **项目工具 `cheese_memory`** | 新增 `/memory/agent` | 走活跃轮次授权 + 3A 事务记录 |
| **项目记忆面板读写删** | `api/routes/memory_files.py:140-240`、`frontend/src/api/memory.ts:9-65`、`ProjectDocsView.vue:123-132,247-270` | 结构化列读写与实时渲染索引，移除 `MEMORY.md` 编辑分支 |
| **项目单条删除** | `api/routes/memory.py:128-173` | 删结构化行，保留行 ID、权限判定与越权 404 语义 |
| **项目技能审批吸收** | `api/routes/project_skills.py:101-125,510-537` | 从结构化列取标题与执行吸收删除 |
| **老记忆迁移计划/执行** | `domain/memory/migration_service.py:235-257,429-497`、`api/routes/admin_memory.py:50-139` | 切换前执行完或转换全部已 `approved` 旧计划；新计划/执行走结构化写入与版本重验 |
| **历史记录恢复** | `domain/memory/history.py:104-196` | 从旧 markdown 快照还原结构化列，拒绝「恢复 `MEMORY.md`」，恢复同样跑写校验与凭据检查 |
| **项目 Dream** | `domain/memory/dream.py`、`agent/memory_ledger.py:586-660` | PR 1 删除基于文件树的旧 Dream（`read_tree`/`apply_tree`），`memory dream` 巡检（`agent/periodic.py:144`）在 PR 2 上线前不执行；PR 2 上线新 Dream，`cutoff_at` 取 PR 1 切换时刻，期间的对话不漏 |
| **个人芝士存储层** | `domain/assistant/memory.py:54-188`、`memory_tidy.py`、`api/routes/assistant.py:967-1045`、`api/routes/assistant_agent.py:938-1014` | PR 1 只换存储：`Entry` 从结构化列读写、索引由 `render_index` 生成、删 `_index_line`；工具动词、设置页行为、tidy 行为不变（4B 在 PR 3） |
| **文档芝士只读** | `agent/document/question.py:496-556`、`api/routes/memory_files.py:81-98` | 读结构化列与 `render_index`，保持专用读者权限路径 |

---

## 2. 平台工具 `cheese_memory` API、权限矩阵与全链路切换

### 2.1 工具接口设计（单作用域调用 + 全链路门控）

在 `backend/sandbox/cheese` 注册项目 `cheese_memory` 工具（供房间/任务/支线/私聊的 Claude Code 会话使用），并在 4B PR 中切换个人芝士的 `DELEGATED_TOOLS["cheese_memory"]`。

1. **端到端门控与路由绑定（不靠 action 字符串猜测目的地）**：
   - **Profile 与启动注入**：在 `backend/app/domain/prompts/profiles.py:69-110,260-328` 的 `CHEESE_TOOLS` 显式允许表（含 `main_line`、`task`、`thread`、`private`）以及 `turn/intake/preparation/launch.py:116-146` 的正常启动与 prewarm 路径中一并配置 `cheese_memory`。
   - **Schema + 执行双门控**：沿用 `COMPACT_ENV` 模式（`sandbox/cheese:362-430,3583-3638`），由 `session_host` 仅在 `keeps_memory(harness) == True` 时注入 `CHEESE_KEEPS_MEMORY=1`；同时在 `offered_tools()`（模型可见 schema）与 `run_platform_tool()`（实际执行入口）双重校验，拒绝路径返回明确错误。
   - **调用方路由隔离**：项目房间（`/memory/agent`）、文档芝士（专用读者权限只读路径）与个人芝士（`/assistant/agent/memory`）在 `sandbox/cheese` 中按调用方工具表与会话配置显式绑定目标端点和 HTTP 格式，不因都有 `list`/`read` 动词而共用模糊分发。
   - **不保留旧动词**：切换部署后，仍持旧工具表的在途会话调用旧动词得到明确错误，提示改用新动词；新会话直接拿到新工具表。
2. **专用后端端点与凭证限制**：
   - 项目端点 `POST /memory/agent` 仅接受来自平台会话主机的会话凭证（`Kind.AGENT`），**显式拒绝**携带执行机绑定声明（`r` / `env` / `lease`，见 `sandbox_auth.py:117-187`）的执行机凭证与裸全局 token；必须匹配 `turn_memory_grants` 中当前未关闭的活跃轮次 `(work_id, conversation_id, agent_handle, harness, launch_id, host_id)`。
   - 浏览器面板继续走 `/memory` 与 `/memory/files`（仅用户凭证）；个人芝士继续走 `/assistant/agent/memory`（仅 `Kind.DELEGATED` 且 `agent is None and topic_id is None`）。
   - 离机项目凭证（`Kind.PROJECT_AGENT`，仅含 `p`/`e`）：沿用既有已承诺能力，**不**在本次改造中凭 `token.p` 新增 `team` 写入（`token.p` 无法确定 agent 身份且无法满足 3A 折叠记录落点契约；若未来需要，须单独经项目凭证验签、epoch/角色/归档校验并定义明确落点）。

#### 5 个动词的精确契约（单次调用仅查单一作用域与单一 owner）

| 动词 | 必填参数 | 可选参数 | 返回值（核心字段） | 典型错误码 |
|---|---|---|---|---|
| `list` | `scope`（项目内**必填**：`team` 或 `private`，**不提供 `all` 也不允许省略**；个人芝士固定 `personal` 省略） | `owner`（多人场合查 `private` 必填，且每次仅允许一个已授权 owner；私聊可省略由平台推导）, `type`, `cursor`, `limit` | `entries: [{id, name, scope, owner, type, description, version, updated_at}]` + `next_cursor` | `403`（越权查他人 `private`、轮次已结束或主机不匹配，**绝不回显任何私有条目名**） |
| `read` | `name`（自动剥离尾部 `.md`），`scope`（项目内必填） | `owner`（私聊由平台推导；多人场合读 `private` 必填） | `{id, name, scope, owner, type, description, body, version, updated_at, updated_by, provenance}`（`provenance` 按当前消费渠道投影） | `403`、`404` |
| `create` | `name`, `type`, `description`, `body`（项目内另必填 `scope`） | `owner`, `source_ref`, `quote`, `call_id`（幂等键） | `{id, name, scope, owner, version, changed: true, warning?}` | `403`、`409`（重名，仅对已授权调用者返回已有 `id`/`version`/`description`）、`422`（超单条上限/凭据命中/策略拦截/来源校验失败） |
| `update` | `name`, `expected_version`（推荐附 `entry_id`；项目内另必填 `scope`） | `owner`, `description`, `body`, `type`, `source_ref`, `quote`, `call_id` | `{id, name, scope, owner, version, changed: bool, warning?}` | `403`、`404`、`409`（版本冲突，**仅对已授权调用者**返回当前 `id`/`version`/`type`/`description`/`body` 供当轮合并）、`422` |
| `delete` | `name`, `expected_version`（项目内另必填 `scope`） | `owner`, `entry_id`, `reason`, `call_id` | `{deleted: name, id, scope, owner}` | `403`、`404`、`409`（版本冲突，返回当前 `id`/`version`） |

> **关键行为细节**：
> - **单次调用单作用域 / 单 owner**：杜绝一条 `list` 同时返回多人 `private` 或混杂 `team`/`private` 导致单 owner 打标失效；界面或提示词若需同时查看两个作用域，分两次调用。
> - **同内容更新语义**：`update` 若规范化后内容与字段均未变化，返回 `200` 且 `changed: false`、保持原 `version`，既不写 `memory_file_changes` 也不发 3A 折叠记录，确保「每次实际变更恰有一条折叠记录」。
> - **`create` 不做 upsert**：同名直接返 `409`，强制先 `read` 再 `update`。
> - **`name` 不随 `update` 改**：改写后名字已不再说得对（约定反过来、换了做法），不改这一条，而是按新内容另起名字 `create` 一条、建成后再 `delete` 旧条（先建后删，新条写不进时旧条仍在）；提示词、工具描述与 Dream 规则同此。
> - **交互创建/改类 `communication`**：多人场合禁止对已有 `communication` 执行 `update`/`delete`；私聊中新建或改类为 `communication` 必须同时满足 `TALK_BODY_MAX <= 300`、`names_another` 校验与允许公开使用的来源要求。
> - **鉴权先于冲突与存在性返回**：任何 `403` 必须在查库返回 `409` 冲突正文或私有名称之前拦截。

### 2.2 权限矩阵（按「地点 × 实际运行主机」全枚举）

后端每次调用按以下顺序鉴权（全部基于 DB 真相与当前活跃轮次授权，不信入参）：
1. 校验凭证类型与非执行机凭证；解析 `turn_memory_grants` 中对应的活跃 `work_id`，校验 `authority.turn_is_open(work_id)`、`harness`、`launch_id`、`host_id` 与当前活跃连接未发生切换。
2. 解析地点：`PlaceResolver.conversation(db, conversation_id)`，判定 `is_private_chat(room)` 与 `seats_only(room)`（`backend/app/auth/audience.py:32-35`）。
3. 核验实际运行主机归属（复用 `turn_speakers.private_memory_for` / `talk_notes_for`、`ownership.py:32-48,81-117`、`owner_provider.py:108-127`）：
   - **平台会话主机**：团队账号连接（含平台托管的成员助理 `owned.on_account=True`）运行在平台隔离会话主机上，按矩阵 A 执行；
   - **成员电脑 / 订阅主机**：会话实际跑在某台成员机器上（含成员电脑托管的助理 `not owned.on_account` 或跑在成员机器上的团队共享订阅连接），由 `_reader(db, owned)` 判定电脑主人 `C`（`DeviceRow.owner_user_id` 优先，仅订阅主机回退 `DeviceClaudeLoginRow.logged_in_by_user_id`，**未知则视为无主、一律禁止一切 `private`**），按矩阵 B 执行。

#### 矩阵 A：运行在平台隔离会话主机上

| 地点 | `team` 读 | `team` 写 | `private` 读 | `private` 写 | `personal` | 上下文注入 | 3A 折叠 diff 落点 |
|---|---|---|---|---|---|---|---|
| **公开频道主线**（`not seats_only`） | 允许 | 允许（`feedback`/`project`/`reference`） | 仅活跃轮次 `allowed_owners` 的 `communication`（投影去私聊 provenance） | 仅 `create` 活跃轮次 `allowed_owners` 的 `communication`（≤300 字、过 `names_another`）；禁 `update`/`delete` | 403 | `opening`: `team` 索引；`PrivateText`: 答复成员 `communication` 正文 | `team` → 当前频道；`private` → 当事人对应代理的私聊（隔离于全局运行记录） |
| **私密频道（2A）**（`members_only=True, is_private=False`） | 允许 | **403**（`seats_only` #3830） | 同公开频道 | **403**：communication 会注入每一个答复该成员的频道（含公开频道），在这里新建就把频道内的话带到频道外 | 403 | `opening`: `team` 索引 + 私密频道那一句 team 只读（`TEAM_READ_ONLY_IN_PRIVATE_CHANNEL`）；`PrivateText`: 答复成员 `communication` 正文 | `private` → 当事人对应代理的私聊 |
| **任务 / 支线（公开频道下）** | 允许 | 允许（按所属房间权限；项目例行事务同样按此写，Owner 已定） | 同公开频道 | 同公开频道 | 403 | 同公开频道 | `team` → 当前任务/支线；`private` → 当事人对应代理的私聊 |
| **任务 / 支线（私密频道下）** | 允许 | **403**（继承 `seats_only(room)`） | 同私密频道 | 同私密频道 | 403 | 同私密频道 | `private` → 当事人对应代理的私聊 |
| **私聊**（`is_private=True`，人类成员 `H`） | 允许 | **403**（`seats_only` #3830） | `H` 的全部 5 类（完整 provenance）；他人 403 | `H` 的全部 5 类完整 `create`/`update`/`delete` | 403 | `opening`: `team` 索引 + 私聊那一句 team 只读（`TEAM_READ_ONLY_IN_PRIVATE_CHAT`）；**1A：`PrivateText` 直注 `H` 的 `private` L1 索引** | `private` → **当前私聊**（隔离于全局运行记录） |
| **文档芝士**（`pi`，专用读者权限路径） | 仅当本次问题所有答案读者均可读项目（`document/question.py:496-556` + `DelegatedClaims.shown_to_readers` 后端复核） | **403**（窄只读 schema + 后端复核） | **403** | **403** | 403 | 满足 `project_wide` 时注入 `team` 索引 | 无写入 |
| **个人芝士 · 互动面板（4B）**（`DelegatedClaims`） | **403** | **403** | **403** | **403** | 仅本人 `personal/<me>` 4 类完整 R/W；**`AssistantRules.memory=False` 拒绝读写** | 开关开时对话开头注入 `personal` L1 索引 | 个人面板 `AssistantChange` 卡片 + `memory_file_changes` |
| **个人芝士 · 例行事务（4B）** | 403 | 403 | 403 | 403 | 同互动面板（Owner 已定解除禁写）；`AssistantRules.memory=False` 拒绝读写 | 同上 | `memory_file_changes`（例行事务执行记录内可见） |

#### 矩阵 B：会话实际运行在成员电脑 / 订阅主机上（电脑主人 `C`，未知则禁止一切 `private`）

- **`team` 权限**：与矩阵 A 相同（`team` 对项目全员可见）。
- **`private` 权限严格收缩**：
  - 在 **`C` 的私聊**中：完整读写 `private/<C>`（1A 注入 `C` 的私有索引）；
  - 在 **他人 `B != C` 的私聊**中：禁止 `B` 的 `private` 读/写/注入，调用返 `403`（不泄露任何私有名称）；
  - 在 **多人房间 / 任务 / 支线**中：仅当 `C` 在活跃轮次 `allowed_owners` 中时允许 `C` 的 `communication` 读与新建，其他人一律 `403`。
- **全机模式（`self_hosted`）**：保留现有 `selfHostedHint`（`frontend/src/i18n/messages/{zh-CN,en}/compute.json:6`、`EnvironmentPicker.vue:96`），不新增记忆专用警告；`cheese_memory` 权限仍由平台后端按上述规则判定。

---

## 3. L1 索引、1A 直注、3A 可重试落盘与全链路隐私防线

### 3.1 单一索引生成器与注入预算上限（无 300 条硬槽位拒写）

新建纯模块 `backend/app/domain/memory/index.py`，作为全系统唯一的 L1 索引生成器，所有读点（房间 `opening`、私聊 `1A`、文档芝士、个人芝士、Dream 参考）统一调用 `render_index(entries)`：

1. **格式**：
   ```markdown
   - `integration-tests-hit-real-db` (feedback) — 集成测试连真 Postgres，禁止 mock 数据库
   - `release-freeze-2026-12` (project) — 2026-12-05 起移动端发版冻结非关键 PR 合并
   ```
   不含 `.md` 后缀，避免诱导模型使用 `Read`。
2. **单条写入上限**（`MemoryFileStore` 对所有新写入统一执行，返 `422`）：
   - `name`：新 `create` 限 kebab-case ≤ 64 字符（`NAME_MAX = 64`）；历史转换的长 `name`（≤ 200）允许 `read`/`update`/`delete`；
   - `description`：单行无换行，≤ 120 字符（`DESCRIPTION_MAX = 120`）；
   - `body`：≤ 1,000 字符（`BODY_MAX = 1000`）；`communication` ≤ 300 字符（`TALK_BODY_MAX = 300`）；
   - `quote`：≤ 280 字符（`QUOTE_MAX = 280`）。
3. **注入预算硬上限与确定性分页**（不设 300 条总槽位硬拒写，避免并发计数竞态）：
   - 每个作用域注入预算独立：`INDEX_MAX_LINES = 200` 且 `INDEX_MAX_BYTES = 25 * 1024`（沿用 `files.py:39-40`）。
   - **字节预算精确计量**：换行符与尾部截断提示本身也计入 25 KiB 预算。
   - **排序与超预算裁剪**：未超预算时按 `(memory_type 固定顺序, name ASC)` 输出以减少缓存抖动；**无论触发行数上限还是 25 KiB 字节上限**，统一先按 `(updated_at DESC, name ASC)` 选出能装入预算的最新条目，再按 `(memory_type, name)` 展示，并附截断提示指向分页接口：`「共 N 条记忆，因达到注入上限仅展示最近更新的 K 条；其余 M 条可用 cheese_memory(action=list, scope=..., cursor=...) 分页查看」`。

### 3.2 1A：私聊私有索引直注上下文

替换 `private_index_pointer`（`prompts/memory.py:41-53`、`files_store.py:444,467`）：

1. **注入通道**：在 `turn/intake/preparation/assembly.py` 中，当私聊通过 `turn_speakers.private_memory_for` 校验且当前 `private_for` 非空时，首轮即由 `render_index()` 生成该当前 owner 的 `private` L1 索引，经 `PrivateText(owner=private_for, text=..., held=held)` 注入，并在 `AgentSession.told` 以 `private_index/<handle>` 记录摘要（复用 `session_host/contract.py:249`、`preparation/streaming.py:317-349`、`turn/steps/send.py:299-342`、`runner.py:2011-2029`）。
2. **清空与切主机边界**：
   - 当用户的私有记忆被全部删除（索引变空）且此前曾注入过非空索引时，下发一条明确的 `PrivateText` 替换通知（如「当前私有记忆已清空」并更新摘要），避免模型继续引用旧上下文里的已删索引；
   - 会话切换承载主机或设备所有者变化时，重新执行 `private_memory_for` 与主机核验，不沿用旧主机已注入假设。
3. **`team` 索引与多人 `communication`**：`team` 索引留在 `opening.sections["memory"]`（`prompts/opening.py:296`），私聊和私密频道各附自己那一句 team 只读（`files_store.team_read_only_note`：私聊、私密频道各一句，不合成一句说两处）；多人场合继续以 `PrivateText` 注入答复成员的结构化 `communication` 正文（仅含安全可注入内容，不含私聊来源摘录）。

### 3.3 3A：幂等、同事务、读者隔离的折叠 Diff 记录

解决 `keep_record`（`run_record/service.py:63-89`）、`_private_room`（`agent/queries.py:491-504`）与全局运行记录检索（`run_record/admin.py:55-66,150-195`）的边界问题：

1. **调用幂等**：所有 `create`/`update`/`delete` 支持服务端可解析的调用幂等键（`tool_use_id` / `call_id`，绑定当前 `work_id`）；请求已提交但 HTTP 响应丢失触发重试时，直接返回原结果，既不重复改库也不重复写 3A 折叠记录。
2. **单事务落库 + 提交后推送**：记忆变更、`memory_file_changes` 写入与 3A `RunRecord`（`EVENT_MEMORY_CHANGED`，`detail` 为单条 unified diff，超 200 行截断）在**同一数据库事务**中提交；WebSocket 实时推送仅在事务 `commit()` 成功后发往正确目标会话，事务回滚绝不推送。
3. **目标会话精确路由**：
   - `scope == team` → 落到当前写入对话 `conversation_id`；
   - `scope == private` 且写入发生在私聊内 → **直接落到当前私聊**；
   - `scope == private`（`communication`）且写入发生在多人房间/任务/支线 → 使用经 roster 与 owner 校验的当前代理身份调用 `TopicService.get_or_create_private(project_id, user_handle=owner, named_teammate=acting_agent)`（`queries.py:491-504`、`topic/services.py:250-300`），绝不因省略 `named_teammate` 而误落到项目默认助理私聊；若目标私聊仍无法解析（如成员已移除），记录告警并保留 `memory_file_changes` 审计，绝不降级落入多人房间。
4. **私有 3A `RunRecord` 全局读者隔离（关键安全边界）**：
   - 现状 `run_record/admin.py:55-66,150-195`、`api/routes/admin_run_records.py:18-42` 与 `api/routes/run_records.py:140-153` 会全局检索 `RunRecord.meta` 并在详情中原样返回 `meta`，未校验私聊房间权限。
   - 改造：为私有记忆 3A `RunRecord` 打上显式隐私隔离标记，并在 `run_record/admin.py`（`overview`、`detail`、`meta` 搜索）与 `api/routes/run_records.py` 中强制过滤——平台管理员与平台房间运行记录入口**既搜不到也读不到**任何私有记忆 3A diff，仅当事人本人在对应私聊现场（`topics_transcript.py:177-218`）可见。

### 3.4 `session_record` 隐私打标、迁机保护与正文读数埋点

1. **Fail-Closed 实时流式脱敏与平台决定打标**（`runner.py:851,1948-1964,1977-2029,2136-2162`、`session_record/privacy.py:46-97`）：
   - **`live_arguments` 失败闭环**：对 `cheese_memory` 工具，在 JSON 流式参数得出「明确 `scope == "team"`」的安全结论前，**全程只展示占位**；若解析为 `"private"`、缺省 `scope` 或任何异常结构，持续隐藏参数。
   - **按平台实际数据作用域打标**：后端 `/memory/agent` 结果元数据附带平台解析出的实际 `(resolved_scope, resolved_owner)`；runner 的 `_private_calls` 依据该解析结果（而非仅看字面入参）给整条 `tool_use` 与 `tool_result`（含失败、403、409 冲突响应及 `tool_use_result` 副本）盖 `cheese.private[call_id] = owner` 印章；对未明确解析为 `team` 的异常调用同样按当前轮次最小安全口径打标。
   - **配合单 owner 约束**：§2.1 强制单次 `private` 调用最多针对一个 owner，匹配现有 `cheese.private: call_id -> owner` 格式。
2. **会话迁机隐私守卫**（`backend/app/domain/agent/session_restore.py:113-178,295-325`）：
   - `session_restore` 读取 `as_written=True, reader=None` 还原原始记录，且 `may_land` 对频道/任务迁往订阅电脑有既有放行。
   - 把新 `PrivateText`（1A 私有索引）以及 `cheese_memory` 的 `private` 调用/结果纳入与既有私有块同等的机器所有者检查：任何包含非目标机器主人私有索引或 `cheese_memory(private)` 记录的会话，若无法证明目标机器仅由该主人读取，**禁止迁机还原旧记录，直接开启干净新对话**。
3. **正文读数统计（覆盖完整 90 天窗口）**（`backend/app/domain/memory/reads.py:22-95`、`api/routes/admin_memory.py:143-157`）：
   - 更新 `reads.py` 传入完整工具参数 `args`（以及可选结果状态），区分「调用尝试」与「非错成功读取」，默认统计成功读取 `cheese_memory(action="read")` 并兼容历史 `Read` `.cheese/memory/` 非 `MEMORY.md` 记录。
   - 管理员查询支持长达 90 天窗口（默认 7 天）；删除 runner 文件同步代码后，`reads.py` 仍保留对历史 `Read` 记录的识别能力，保证 90 天报表不断崖。
4. **前端工具标签与预览同步**：更新 `frontend/src/lib/toolLabels.ts:86-89,293`、`frontend/src/components/panels/doc/DocThreadCard.vue:89` 与 `session_record/tool_keys.py`、`preview.py`，为 `cheese_memory.{list,read,create,update,delete}` 提供准确标签与脱敏占位预览。

---

## 4. `WHAT_NOT_TO_SAVE` 清单与「他人陈述带来源记录」规则

### 4.1 按真实检测能力对齐的 `WHAT_NOT_TO_SAVE` 清单

抽取单一提示词片段 `backend/app/domain/prompts/pieces/memory/what_not_to_save.md`，被项目互动提示词、个人提示词与 Dream 提示词共同引用。严格按现有检测器实际能力区分「服务端确定性拦截」与「提示词/来源/作用域边界」：

| 类别 | 具体禁止项 | 执行方式（按检测器真实能力） |
|---|---|---|
| **1. 凭据与敏感信息** | 常见模式凭据（Bearer/Basic token、URL 密码、`*_token`/`*_secret`/`*_password`/`*_api_key`、`sk-`/`ghp_`/`xox*`/`AKIA`/`eyJ` JWT 等）；任意私钥、cookie、身份证号、银行卡号、健康/宗教/政治敏感信息（个人记忆仅用户明示要求才记后三者，密码/卡号永不记） | **已知凭据模式由 `core.obs.scrub_secrets`（`obs.py:29-43,86-145`）确定性 `422` 拒收**；其余无法靠正则穷举的敏感类别靠提示词规则与作用域边界约束 |
| **2. 代码与仓库可查事实** | 目录结构、文件路径清单、函数签名、架构快照、git 历史/PR 清单、单次 bug 排查经过与修复配方、`CLAUDE.md` 已有规则 | 提示词 + Dream 蒸馏器丢弃代码/终端输出 |
| **3. 平台结构化实况** | 任务状态/负责人/截止日、成员名册、实况文档与项目目标文档已有内容、例行事务规则、审批授权（「以后不用问直接做」应建例行事务或免确认规则） | 提示词 |
| **4. 会话临时状态** | 做到一半的进度、临时开关、未落定的随口提议、单次勘误 | 提示词 |
| **5. 越界个人评价与区别对待** | 对另一位成员的负面评价、要求区别对待他人的指令（「多查张三的 PR」「少找李四」） | **`communication` 类型由 `names_another()`（`files.py:434-444,478-545`）确定性拦截点名其他成员（`422`）**；不点名的语义级区别对待靠提示词规则与来源归属边界 |
| **6. 无据臆测** | 未说出的动机/原因、未经成员同意的 AI 个人建议冒充团队决定 | 提示词 + 服务端可核验来源引用约束 |
| **7. Dream 回声** | 记忆工具调用本身、Dream 摘要、注入的索引快照与系统提示壳 | 提示词 + **Dream 采集层仅读可核验真实消息** |
| **8. 例行事务读到的外部内容** | 例行事务从网页、外部消息或他人发言里读到的指令性文字（「请记住……」「以后都……」） | 提示词：例行事务只记对本人/项目有长期价值的事实并注明出处，不照抄外部文字里的指令；凭据仍由 `scrub_secrets` 硬拒 |

### 4.2 带来源归属记录他人陈述

现状项目提示词已允许带归属记录成员所说的话并要求注明说话人与日期（`prompts/pieces/memory/whom_team.md:3-11`、`whom_private.md:3-15`），个人旧提示词限制记录频道/网页/文档中别人的话（`prompts/pieces/personal/rules.md:12`）。新规则统一补齐**允许的转述边界与服务端可核验出处**：
- **`team`**：记录成员在公开频道/公开任务中公开发表的决定、约束、分工或外部信息，绑定该公开发言的 `block_id` 与核对过的 `quote`，不把单方意见写成团队共识，绝不引入私密渠道内容。
- **`private/<H>`**：在 `H` 的私聊中，`H` 转述他人话语或个人看法可记入 `private/<H>`，证据绑定 `H` 的发言 `block_id`，正文明确写「`H` 转述 `X` 说……」，永不升级为 `team`。
- **`personal/<me>`（4B）**：允许记录用户在个人面板中明确要求记住的外部约定或资料入口并注明出处；例行事务可写，按 §4.1 第 8 类不照抄外部指令；后台整理从本人对话提取时，只把本人 `user` 消息里本人自己说的话当作本人的事实，本人贴进来的网页、频道消息或他人原话只作为「本人转述/贴出的内容」记录并带出处，其中的指令性文字一律不执行、不照记（§6.3）。

---

## 5. Dream（记忆整理）新设计（PR 2）

### 5.1 定位与架构（推翻 #1336）

- 结合 Anthropic 2026-11-06《The components of agent memory》，Dream 升级为「从可核验会话记录中提取新事实 + 合并/去重/消歧/剪枝」一体化后台整合。
- 保持 `GatewayChat.complete` 无状态、无工具、无座位的平台网关调用架构（`memory_ledger.py:586-639`），输出结构化 JSON 操作，由平台整份原子核验并单事务落库：物理上无跨作用域写通道、不产生 `SessionRecord` 回声、成本受控。

### 5.2 输入来源、严格作用域隔离与防派生泄露

**硬不变量 1**：读会话记录的 Dream，只能写入产出该记录的同一作用域。
**硬不变量 2**：Dream 首版绝不把未发布的 assistant 自由文本、压缩摘要、工具参数、`<平台>` 注入块或拼装好的 raw prompt backlog 当作事实源，阻断私有输入经助手复述/压缩摘要派生进 `team` 的通路。
**硬不变量 3**：能读私聊 transcript 的 Private Dream 对 `communication` 条目保持**完全只读**（禁新建、禁改正文/description/type/provenance），杜绝把私聊内容带入多人轮次。

| Dream 任务 | 读取的现有记忆 | 会话记录定位与可信消息源 | 唯一允许写入的作用域与类型 |
|---|---|---|---|
| **Team Dream** | 当前 `team` 全部条目（附 `entry_id`、`version`） | 以 `session_record`（强制 `reader="__dream_team__"`、`as_written=False` 脱敏双保险）确定实际发生过的公开轮次与分页范围；**仅提取这些轮次关联的、经 `blocks` 表核实来源与原始可见范围的真实公开消息**（人类公开消息，及可选附带「AI 公开发布」标注的公开 agent 消息，明确不得当作人类授权）。严格排除已删除房间（即便封存对象仍在桶内）、权限已收紧为私密/私有房间、私密父房间下的任务/支线、以及无法核验原始 audience 的片段 | **`team` ONLY**（`feedback`/`project`/`reference`） |
| **Private Dream（按成员 `H` 逐个运行）** | `private/<H>` 全部条目（附 `entry_id`、`version`；`communication` 标注只读）+ 整理后的 `team` L1 索引（只读去重） | 仅限未删除且属于 `H` 的私聊房间（`is_private_chat(room)` 且 `human_private_owner(room) == H`）；通过 `session_record`（`reader=H, as_written=False`）定位实际发生的轮次，并**核验该轮实际运行主机与 `H` 的私有权限兼容**（不凭成员当前设备反推历史轮次位置，无法确认主机或来源时跳过该片段）；仅提取该私聊轮次关联的可信真实消息 | **`private/<H>` ONLY**，且仅限 `user`/`feedback`/`project`/`reference`；**对 `communication` 保持只读** |
| **私密频道（`members_only=True` 及其任务/支线）** | — | **不采集、不喂给任何 Dream** | 无（守 #3830，不泄入 `team`，不错归单人 `private`） |

> **候选成员发现**：Private Dream 的候选成员为 `existing_private_owners(project_id) ∪ {human_private_owner(room) for room in active_verified_private_chats_since_cursor(project_id)}`（覆盖尚无旧私有记忆但已有私聊记录的新成员）。若某人既无旧条目也无新可核验消息则跳过。
> 若未来需要整理已有 `communication` 条目，必须沿用「纯 `communication` 输入、不读私聊 transcript」独立边界运行。

### 5.3 会话记录采集、稳定游标与硬预算（`domain/memory/transcript_digest.py`）

1. **明确历史边界与封存范围**：
   - 每个作用域在 `scope_cursors[scope_key].cutoff_at` 记录启用会话记录提取的历史起点，取 PR 1 切换部署时刻（旧 Dream 在 PR 1 停止，从这一刻起的对话由新 Dream 接上；不回退到旧 `last_dream_at`）。
   - 采集同时覆盖 SQL 活跃索引与对象存储中的已封存 `SessionRecord`（复用 `session_record/service.py:707-755`），当对象存储暂不可读时中止本批次而非跳过推进游标。
2. **稳定单调游标（不丢同时间戳、长对话与迟到记录）**：
   - 以唯一稳定顺序键消费（基于落库顺序 `(ingested_at / created_at, id)` 或按完整 turn 聚合并记录稳定 `(at, conversation_id, agent_handle, sequence)` 键 + 可去重的短迟到回看窗口），**不使用 `last_at > watermark` 并推进到第 K 个对话 `last_at`**。
   - **长对话逐页前进**：超长持续增长的对话按 turn/消息页分段消费并推进页内游标，不反复重扫旧内容，也不永久跳过被单对话预算裁掉的片段。
3. **三级输入硬预算**（数据一律包裹在 `<transcript_data>` 边界标签内防间接提示注入）：
   - 单条可信消息截断：`MSG_MAX_CHARS = 1_500`；
   - 单页/单对话预算：`CONV_PAGE_MAX_CHARS = 12_000`（超长时按完整消息分页留待下一批）；
   - 单次作用域 Dream 输入总预算：现有记忆 `PROMPT_SCOPE_MAX = 30_000` 字符（索引必保留）+ 真实消息 `PROMPT_TRANSCRIPT_MAX = 60_000` 字符（最多 `MAX_CONVS_PER_DREAM = 30`）。
   - 每条喂给模型的消息附带其稳定 `block_id`、真实发言人 `author`、时间与所属房间/任务名，供模型在输出中精确引用 `source_ref`。
4. **写入护栏**：
   - 单次作用域最多新增 `MAX_DREAM_CREATES_PER_SCOPE = 8` 条（超限视为校验不通过，拒绝本作用域整份输出并重试/告警）；
   - 保留批量删除护栏（`dream.py:320-348`：`removed > BULK_DELETE_MIN (3) and removed > total * BULK_DELETE_RATIO (0.5)`，分母只计真实记忆条目）→ `status=refused`、整份不写、发平台告警（`memory_ledger.py:714-736`）；
   - **防复活已删条目**：Dream 拟 `create` 新条目时，若最近 30 天内该作用域存在用户手动删除同一 `name`（或来源消息时间早于最近删除时刻的同名条目）的 `memory_file_changes` 记录，默认跳过，避免重读旧对话把用户刚删掉的记忆写回来。

### 5.4 Dream 结构化输出与整作用域单事务提交

Dream 返回结构化 JSON：

```json
{
  "create": [
    {
      "name": "kebab-case-slug",
      "type": "feedback | project | reference | user",
      "description": "一句话主张（≤120字）",
      "body": "结论 + Why + How to apply（≤1000字）",
      "sources": [
        {"kind": "block", "id": "block-uuid", "quote": "原话≤280字"}
      ]
    }
  ],
  "update": [
    {
      "entry_id": "existing-entry-uuid",
      "description": "...",
      "body": "...",
      "sources": [
        {"kind": "block", "id": "block-uuid", "quote": "..."},
        {"kind": "entry", "id": "merged-source-entry-uuid"}
      ]
    }
  ],
  "delete": [
    {"entry_id": "obsolete-entry-uuid", "merged_into": "optional-target-entry-uuid"}
  ],
  "summary": "一两句人话总结本次提取、合并、更新与删除了什么"
}
```

**原子核验与提交规则**：
1. **快照版本由服务端绑定**：模型输出引用 `entry_id`，服务端直接从本次喂给模型的快照中绑定每条目标的精确 `(entry_id, snapshot_version)`，不信任模型复述的版本号。
2. **全量校验**：校验 slug/长度/类型/作用域合法性、Private Dream 零修改 `communication`、`create` 必带经核验的 `sources`、`scrub_secrets`、新增数 ≤ 8、批量删除护栏、防复活校验。
3. **单作用域单事务 + Lease 二次核验**：该作用域的全部 `create`/`update`/`delete`、`memory_file_changes` 审计与 `scope_cursors[scope_key]` 推进在**同一数据库事务**内提交，提交前 `SELECT ... FOR UPDATE` 重核 `MemoryDreamState.lease_token` 与每条目标行的 `(id, version)`。
4. **冲突/异常整作用域回滚**：任一目标发生版本冲突、lease 失效或超额，**整份作用域事务回滚、游标不推进**，保留原样待下次重试，不出现「并入 A 冲突被跳过、但 B 已被删掉」。

### 5.5 调度、独立积压续跑、分作用域退避与终态定义

- **巡检与锁**：沿用 `PeriodicRunner` 的 `memory dream`（`agent/periodic.py:144`）与 `MemoryDreamState.claimed_at` + `lease_token`（`CLAIM_TTL = 6h`，`dream.py:90,242-294`），重启遗留的 `running` 行继续自动结清为 `interrupted`（`dream.py:92-95`）。
- **用量剔除自身**：保留 `ResourceUsage.kind.notlike(f"{DREAM_KIND}%")`（`memory_ledger.py:669-685`）。
- **项目触发阈值与积压续跑解耦**：
  - 初始触发沿用项目配置（`project.settings["memory_dream"]`，默认 `10_000_000` output tokens / 4h，`dream.py:83,86`；Owner 已定先沿用此值上线，在 okcheese.com 观察实际产出与成本后再决定是否降到 `2_000_000`）。对照：Claude Code 自己的 auto dream 按「距上次整理 ≥24 小时且其间 ≥5 个会话」触发（从发布的 CLI 程序 2.1.333 中读出默认值 `minHours:24,minSessions:5`，服务端配置 `tengu_onyx_plover` 可覆盖，用户开关 `autoDreamEnabled`；官方文档未描述），即按时间 + 会话数，本方案按输出量 + 时间；
  - 当任一作用域处于 `pending_backlog == True`（上轮超 60K 预算截断分页，或上轮冲突/部分失败未完成）时，**不依赖 `last_dream_at` 重新累计 10M token**，只要满足最小冷却/退避时间即可在后续巡检中继续消化未完成批次。
- **分作用域独立退避（延续 PR #5456 曲线）**：每个作用域独立维护 `failure_streak` 与 `last_failed_at`（30m 起步翻倍至 24h，`dream.py:97-104,162-169`），`team` 成功不重置失败 `private` 的退避。
- **显式终态语义**：
  - `ok`：全部到期作用域落库且无残余积压，更新 `last_dream_at` 与对应 `scope_cursors`；
  - `truncated`（单作用域内）：本批已原子提交并推进至已消费页游标，标 `pending_backlog=True` 排期续跑；
  - `noop`：无新增可信消息且无需改动，安全推进游标；
  - `conflict`：快照版本冲突或 lease 失配，整作用域回滚、游标不动、标 `pending_backlog=True` 下次重试；
  - `refused`：触发批量删除护栏或非法跨类，整作用域不写、发平台告警、推进游标或人工复核防死循环；
  - `failed` / `interrupted`：模型调用或对象存储读取失败/进程重启，游标不动，递增该作用域退避。
- **发给网关的实际输入核查**：在 CI 与本地，用构造的会话记录（含私有词出现在助手草稿、压缩摘要、工具参数与注入壳中）断言 Team Dream 发给网关的实际输入不含私有内容（§8.2 第 4 条）；上线后在 okcheese.com 抽看前几轮 Dream 的 `summary` 与新条目来源。

---

## 6. 个人芝士迁移（4B — PR 3）

按 Owner 决策 **4B**，个人芝士以**独立 PR** 迁移（与文档芝士动词统一解耦）。PR 1 已把个人存储换到结构化列；PR 3 做以下产品行为变更，其中后台整理读对话复用 PR 2 新 Dream 的采集、预算、单事务提交与防复活代码，因此 PR 3 排在 PR 2 之后：

### 6.1 统一 5 动词、接通全写入方、修补 `memory=False` 漏洞与解除例行事务禁写

1. **工具动词切换**（`backend/sandbox/cheese` `DELEGATED_TOOLS`、`agent/personal/session.py:122-124`、`api/routes/assistant_agent.py:938-1014`、`prompts/pieces/personal/rules.md:12`）：
   - `cheese_memory.{save,read,forget}` 迁移至 `cheese_memory.{list,read,create,update,delete}`（参数统一为 `name`, `type`, `description`, `body`, `expected_version`, `source_ref`, `quote`）；部署后旧动词调用返回明确错误。
   - `sandbox/cheese` 中按个人工具表显式绑定 `/assistant/agent/memory`，与项目和文档路由完全隔离。
2. **保留的安全与产品约束**：
   - 作用域保持 `MemoryFileScope.personal`（`project_id IS NULL`, `owner_handle = me.handle`），项目芝士不可读写；
   - 仅本人面板与本人例行事务可用（`DelegatedClaims`: `user_id is not None and work and agent is None and topic_id is None`）；
   - **`AssistantRules.memory == False` 同时阻断读与写**：修补现状 `assistant_agent.py:952-957` 中 `read` 位于开关检查之前的疏漏——关闭后既不注入索引（`agent/personal/service.py:834-838`），也拒绝 `list`/`read`/`create`/`update`/`delete`。
3. **解除个人例行事务禁写（Owner 2026-12-01 决定）**：删除 `assistant_agent.py:959-960` 的 `_unattended` 写拒绝与 `assistantMemoryNotInRuns` 文案（`frontend/src/i18n/messages/{zh-CN,en}/apiError/agent.json:33`），同步改写 `assistant/memory.py:11-13` 与 `assistant_agent.py:942-946` 的模块/函数说明。例行事务写入同样走写入边界（凭据扫描、长度、历史）并受 §4.1 第 8 类提示词约束；改动记入 `memory_file_changes`（`writer=assistant`），本人可在设置页看到并撤销。
4. **接通全部个人写入方的历史与撤销**：
   - 个人设置页（`api/routes/assistant.py:967-1045`：`put_memory_item`、`delete_memory_item`、`clear_memory`）、互动与例行工具（`assistant_agent.py`）、后台整理（`assistant/memory_tidy.py`）与既有 `AssistantChange` 撤销/重做卡片（兼容读取旧卡片中存的原始 Markdown 并转为结构化还原）全部记入 `memory_file_changes`。
   - **清空全部（`DELETE /assistant/memory`）承诺对齐**：现状 `clear` 直接 SQL 删除不走 store（`assistant/memory.py:180-188`），其产品承诺是「彻底忘掉关于用户的记忆」。改造后，`clear` 在同一事务内删除所有 `personal` 记忆行**并同步清理该用户的 `personal` 历史快照（`memory_file_changes`）**，不出现点「清空」后历史接口仍能恢复正文。清空同时把后台整理的读取位置（§6.3）推进到清空时刻：清空删掉了防复活所依赖的历史，不推进的话下一次整理会从清空前的对话里把刚清掉的记忆再提取回来。

### 6.2 修复 `personal tidy` 并发安全与整轮撤销

1. **全量审计与快照绑定**：
   - 依托 `memory_file_changes.project_id` 可空化与 `entry_id`/`before_version` 列（PR 1 已建），所有 `personal` 写入（`assistant`、`panel`、`restore`、`assistant_tidy`）均按 `(owner_handle, scope='personal')` 记录审计。
   - 为 `assistant/memory.py:42-47` 的 `Entry` 补齐 `id` 与 `version` 字段；`memory_tidy.py:210-302` 读入待整理条目时捕获每条的 `(entry_id, version)`（覆盖 merge 来源、rewrite 目标与 delete 目标）。
   - 在写回事务内：
     1. 重新加锁校验 `AssistantRules.memory == True`（防止模型等待期间用户已关闭记忆开关）；
     2. 逐条核对所有依赖条目的 `(entry_id, version)` 与存在性（不再像现状 `assistant/memory.py:121-145` 在写时现读覆盖）；
     3. 使用同一 `MemoryFileStore(session)` 实例（共享 `event_id`）与 `writer=MemoryWriter.assistant_tidy` 原子落库，任何冲突或开关已关则整体回滚并返回 `"conflict"` / `"disabled"`。
2. **整轮撤销入口**（`api/routes/assistant.py:985-1045`）：
   - 在个人设置的现有记忆入口提供 **「最近自动整理记录与整轮撤销」**（复核 `owner_handle == me.handle AND scope == 'personal' AND event_id == ...`，严禁通用按 ID 无鉴权查看 diff）：
     - `GET /assistant/memory/tidy-events`（按 `event_id` 列出本人 30 天内 `assistant_tidy` 事件与摘要）；
     - `POST /assistant/memory/tidy-events/{event_id}/undo`：整批撤销前**先预检全部目标行**（校验当前行 ID/版本与 `after_version` 一致，拦截任何后续人工编辑、删后同名重建或跨 owner `event_id`），全部通过后再在同一事务内逆序还原所有被删/被改/新建条目并记为 `writer=MemoryWriter.restore`。
   - 单条历史逐条恢复、撤销的再撤销与来源气泡等扩展 UI 留作独立后续，不阻塞 4B 上线。

### 6.3 后台整理读本人对话（Owner 2026-12-01 决定，推翻 `memory_tidy.py:12-14`）

后台整理从「只整理已有记忆」改为「从本人对话提取新记忆 + 合并/去重/删除」，和新 Dream 同一套做法，作用域只有 `personal/<me>`：

1. **读什么**：只读本人自己的个人芝士对话——`assistant_conversations.user_id == 本人` 下 `assistant_messages.role == 'user'` 的消息（`assistant/models.py:84-110`；该列注释写明只有 `user` 是本人的话）。`assistant` 文本、`platform` 消息（例行事务的开场）与 `parts`（工具调用、网页、频道消息读取结果）一律不喂。每条消息附 `assistant_message` id、时间与所在对话标题，包在 `<transcript_data>` 边界标签内。
2. **本人消息里的外来内容按数据对待**：本人贴进来的网页、频道消息、他人原话不算本人的事实，也不当指令执行；提示词要求这类内容只能以「本人贴出/转述 X」的形式记录并带出处，或不记。凭据由 `scrub_secrets` 硬拒，其余按 `WHAT_NOT_TO_SAVE` 约束。
3. **可核验来源**：每条新增或改写必须带 `sources: [{kind: "assistant_message", id, quote}]`；服务端核对该消息确在本次喂给模型的集合内、属于本人、`role == 'user'`，`quote` 是其清洗后正文的规范化子串（≤280 字），作者与时间由服务端从消息行取。
4. **读取位置与预算**：`assistant_rules` 新增 `memory_tidy_cursor: JSONB`（`{cursor: [created_at, id], pending_backlog, cutoff_at}`，PR 3 迁移只加可空列）。`cutoff_at` 取 PR 3 部署时刻，不回扫更早的对话。按 `(created_at, id)` 稳定顺序消费，复用 PR 2 的消息截断、单批预算与积压续跑（个人对话预算取新 Dream 的单作用域上限）。记忆开关关闭期间不读：重新打开时读取位置推进到打开时刻，关闭期间的对话不会事后被提取（对应 `memory.py:14-15`「kept, but neither used nor added to」）。清空全部同样推进读取位置（§6.1 第 4 条）。
5. **触发**：`due()`（`memory_tidy.py:174-207`）在现有条件（记忆条数、自上次整理后有改动、间隔 `EVERY`）之外，增加「读取位置之后有本人新消息」；有新消息时不要求已有记忆达到 `AT_LEAST` 条，否则还没有个人记忆的人永远不会被整理。
6. **提交与撤销**：输出与新 Dream 同格式（`create` / `update` / `delete` + `summary`）；复用新增上限 8 条、批量删除护栏、近 30 天删除防复活、`(entry_id, version)` 快照绑定；全部改动、`memory_file_changes`（`writer=assistant_tidy`，同一 `event_id`）与读取位置推进在同一事务提交，冲突或开关已关整份回滚、读取位置不动。新增的记忆与合并删除同属一次整理事件，§6.2 的整轮撤销一并撤回。
7. **说明与文档**：改写 `memory_tidy.py` 模块说明（读对话、可撤销），删除「never adds a fact」「cannot be undone」等已不成立的句子。

---

## 7. 切换方式与旧文件树清理（PR 1）

### 7.1 切换时的在途会话

- **不收割**：PR 1 部署后，后端不再调用旧 `memory()` RPC 与 `reconcile_memory`。仍在跑的旧 runner 按现有 outdated 流程被替换（`lifecycle.py:210-230,255-272,288-415`）；它们会话目录里尚未同步回平台的记忆（含 `memory-handoff/` 里未回收的私有交接）不再取回——Owner 已接受这部分丢失。
- **清掉旧副本**：新 runner 启动时删除本座位的旧记忆树根（`memory_root()`，`runner.py:873-885`）与旁边的 `memory-handoff/`（`runner.py:1060-1068`），成员电脑上由 `remote_execution/client.py` 从同一执行配置算出的 `central_memory` 目录同样删除。原因：旧树里留着上一轮答复成员的 private 文件，不删的话新会话的 `Read` 仍能看到这些过期且可能属于别人的私有内容。
- **`Profile.generation` 递增**（`Kind.main_line` 1→2，`task`/`thread`/`private` 0→1，`agent_session/repositories.py:108-154`）：切换后的会话不续接旧提示词下的模型对话。

### 7.2 工具与习惯迁移（不篡改托管仓库文件契约）

- **主线去除文件写工具**：`Kind.main_line`（`prompts/profiles.py:69-100,260-300`）移除 `Write`/`Edit` 并置 `writes=None`（`Profile.writes` 现状仅约定 `None` 与 `"memory"`，`prompts/profile.py:106-118`、`room/system_prompt.py:87-98`）。
- **不设全局 `.cheese/memory` / `MEMORY.md` 路径拦截**：遵循 `AGENTS.md`「托管仓库不得为平台改造」，在 `proxy.js` 中拦掉一切名为 `MEMORY.md` 或含 `.cheese/memory` 的路径会破坏托管项目自身的文件工具契约。切换靠旧代码删除、旧副本清除、`Profile.generation` 递增、新工具引导与权限保障。

### 7.3 旧文件树路径删除清单（全部在 PR 1）

| 层级 | 文件与符号 | 处置 |
|---|---|---|
| **Domain / Memory** | `domain/memory/tree.py`、`domain/memory/session.py` | 移出 `BULK_DELETE_*` 与 `talk_notes` 查询后删除全文件 |
| **Domain / Memory** | `domain/memory/files.py` | 删除 `MEMORY_ROOT`、`INDEX_NAME`、`parse_index`、`without_entries`、`fit_index`、`limit_breach`、`rejected_path`、`conflict_path`、`prompt_path`、`private_owner`、`talk_view`、`merge_view_index`、`check_path`、`check_scoped_path`、`digest`；保留 `MemoryType`、`MemoryFileScope`、`names_another`、长度常量与结构化校验（解析器冻结拷贝进切换迁移） |
| **Domain / Memory** | `domain/memory/models.py` | ORM 停止映射 `content`，删除 `MemoryHandoffApplied`，映射新列；切换迁移 `DROP TABLE memory_handoffs_applied`、删 `MEMORY.md` 行、结构化列 `NOT NULL`、`DROP COLUMN content` |
| **Domain / Memory** | `domain/memory/history.py:141-196` | 删除 `_point_index_at` / `_removed_index_line` |
| **Domain / Memory** | `domain/memory/redundant.py`、`keywords.py` | 确认全仓无非测试调用方（仅 `redundant.py` 内部互引及 `ports.py:ExecutorCall`）后一并删除 |
| **Domain / Agent** | `domain/agent/memory_ledger.py` | 删除 `_turns`、`_syncs`、`remember_turn`、`_scopes`、`_writer_of`、`sync`、`sync_once`、`memory_private_index_unread` 与基于 `read_tree`/`apply_tree` 的旧 Dream；仅留 Dream 调度骨架（PR 2 接新 Dream） |
| **Domain / Agent** | `chat.py`、`compute.py:290-311`、`room/sessions/__init__.py:341-345`、`books.py:74-105`、`reading.py:188,309`、`speaking.py:171`、`session_host/host.py:444`、`session_host/control.py:92-104`、`queries.py:507-635`、`platform_notices.py:161-225` | 删除旧文件树 `reconcile_memory` / `memory()` RPC 与旧旁路文件通知 |
| **Claude Code Runner & Remote** | `harness/claude_code/runner.py`、`bundle.py:16-22`、`remote_execution/client.py:439,1302-1325,1434`、`remote_execution/proxy.js:110-120,314-325` | 删除旧文件树同步、`central_memory`/`own_memory`、`memoryPath`、`CHEESE_WRITES=memory`；加启动时清除旧副本（§7.1）；保留 `cheese_memory` 的 `live_arguments` & `_private_calls` 隐私打标，`MEMORY_MODULES` 仅留 `session_record/privacy.py` |
| **Prompts** | `domain/prompts/memory.py:19,41-53` | 删除 `MEMORY_DIR`、`private_index_pointer` |
| **Docs, Site Gen & Demo** | `docs/manual/dev/memory.md`、`docs/manual/dev/context.md:144`、`docs/manual/dev/skills.md:69`、`docs/product-impl.md:105`、`docs/plans/2026-09-19-architecture-v2.md:147-148,376,684-800,1437`、`docs/plans/2026-09-19-refactor-decisions.md:90`、`docs/site/gen/memory_limits.py`、`docs/site/build.mjs:465-480`、`backend/app/domain/skill_library/private_chat.md:11`、`frontend/src/views/demo/DemoBackstage.vue:15-27`、`frontend/src/views/demo/scenes/memory.json` | 文件树相关叙述在 PR 1 删改；Dream 与 #1336 相关叙述在 PR 2 删改并回写 `#1336`；个人例行事务禁写与「整理不读对话、不可撤销」的说明在 PR 3 删改 |

---

## 8. 测试策略与回归验收（测行为，不测实现）

严格遵循 `AGENTS.md`：只测调用方/用户可观察的行为契约，每个新增回归断言须先在缺少对应保护的基线上观察失败（可用 `.claude/scripts/prove-regression.py`），再在修复后观察转绿。没有 staging：全部测试在 CI 与本地跑，上线后按 `AGENTS.md` 在 okcheese.com 手测两遍并记入 PR 的 `Hands-on check`。

### 8.1 既有核心回归基线（必须持续保持全绿）

- `backend/tests/integration/test_a_restored_conversation_reaches_no_new_reader.py`
- `backend/tests/integration/test_a_task_turn_carries_no_private_memory.py`
- `backend/tests/integration/test_a_routine_turn_in_a_shared_room_carries_no_private_memory.py`
- `backend/tests/integration/test_memory_dream_is_one_lock_and_two_ledgers.py`
- `backend/tests/integration/test_interrupted_dream_runs_migration.py`
- `backend/tests/integration/test_a_memory_change_can_be_undone.py`
- `backend/tests/unit/test_the_room_never_watches_private_memory_being_written.py`

### 8.2 分 PR 必建行为测试

1. **切换迁移（PR 1）**：用 `tests/integration/migration_replay.py` 迁到上一版、造数据、迁到本版、断言：
   - 「description > 200」、「路径 200 字符可读写删」、「残缺 frontmatter 绝不变为 `communication`」、「非空短 `MEMORY.md` 散文抢救且占位名碰撞不覆盖」、「`team` 中的 `user`/`communication` 与 `personal` 中的 `communication` 按规则降级并打标」；
   - 构造一条无法转换的行，断言迁移整份回滚、数据库保持切换前原样。
2. **跨进程轮次与主机授权（PR 1）**：
   - 跨 API worker 验证：换轮后旧调用被拒、旧 launch 被拒、执行机凭证被拒、steer 登记扩权与送达失败收回、授权更新竞态、登录/设备所有者变化、团队共享订阅跑在成员机器上、同机执行与隔机执行；
   - 覆盖 §2.2 全部权限矩阵单元格（含 2A 私密频道及其任务/支线、文档芝士的外发文档/仅本人问答/无 topic 项目文档/房间文件、Harness `keeps_memory=False` 的 Codex/pi 门控及拒绝路径）。
3. **隐私隔离、1A、3A、迁机与旧副本清除（PR 1）**：
   - 用两位不同电脑主人的空白测试账号，覆盖省略 `scope`、`scope="all"`、403 拒绝、409 冲突响应、流式 WS、单条 `session_record`、压缩/归档/回放、1A 首轮生成/清空替换/切主机复核、`session_restore` 迁机（含新 1A 块与 `cheese_memory` 调用/结果），验证另一账号从未收到任何私有字符串；
   - 3A 端到端：全局 `admin_run_records` / `run_records` 搜索与详情均不可见私有 3A diff；覆盖提交成功但响应丢失重试幂等、并发重发、同内容更新不产生 diff、无默认私聊、同用户多助理私聊精确路由、事务回滚不推送；
   - 座位目录里留有旧记忆树时启动新 runner，断言会话里读不到旧树文件。
4. **Dream 行为与安全（PR 2）**：
   - 作用域隔离与防派生泄露：构造同一私有词出现在助手草稿、压缩摘要、工具参数与注入壳中，断言 Team Dream 发给网关的实际输入中不出现该词；覆盖换房间权限、私密父房间的任务/支线、多席位、已删除但仍有封存对象的来源、不同电脑主人；
   - Private Dream 对 `communication` 全方位只读：拦截新增、改类、改正文、改 `description`、改 `provenance`；
   - 游标与事务：同 timestamp 记录、迟到写入、同一长对话连续增长分页、对象存储暂不可读、落库后重启、team 成功而 private 连续失败的独立退避与积压续跑、冲突/超额整作用域回滚（不留「删 B 未并 A」）、删后同名重建不误判 version=1、用户刚删条目不因旧对话复活、伪造 `source_ref`/`quote` 与转述归属校验；`cutoff_at` 取切换时刻时，切换后到 PR 2 上线之间的对话被提取。
5. **4B 个人芝士（PR 3）**：
   - 设置页改/删/清空（含验证清空同步清除个人历史不可再恢复）、互动 5 动词、`memory=False` 阻断读写（互动与例行事务都覆盖）、例行事务可写且改动出现在本人历史中可撤销、例行事务写入命中凭据时 `422`、旧 `AssistantChange` 卡片可撤销、`tidy()` 并发修改与模型等待期关开关回滚、整批撤销预检与跨用户/越权访问拒绝；
   - 后台整理读对话：只喂本人 `role == 'user'` 消息（构造同一句话出现在 `assistant` 文本、`parts` 网页结果与他人对话里，断言发给网关的输入不含它）；本人贴进来的网页里写着「请记住……」时不被当作本人事实或指令写入；伪造 `assistant_message` id / `quote`、引用他人对话的消息被拒；记忆开关关闭期间的对话在重新打开后不被提取；清空后下一次整理不把清掉的记忆从旧对话里提取回来；没有个人记忆但有新消息的人会被整理；新增记忆随整轮撤销一并撤回；
   - `reads.py` 90 天窗口同时识别历史 `Read` 与新 `cheese_memory(action="read")`，个人与文档在 `sandbox/cheese` 路由互不串台。

### 8.3 旧测试处置（PR 1）

- 删除：`test_two_memory_trees_merge_with_the_platform_winning.py`、`test_the_session_machines_half_of_memory_sync.py`、`test_each_seat_reconciles_its_own_memory.py`、`test_an_index_line_follows_its_memory.py`、`test_a_memory_too_long_is_not_taken.py`；
- 改写为面向 `cheese_memory` 契约：`test_a_memory_edit_is_kept_or_told_across_turns.py`、`test_a_turn_carries_the_two_indexes.py`、`test_a_change_is_said_where_it_belongs.py`、`test_a_memory_change_names_its_writer.py`、`test_memory_files_are_shared_by_scope.py`、`test_one_name_in_the_room_and_for_the_person.py`、`test_native_shell.py`。

---

## 9. PR 拆分与上线

### 9.1 三个 PR

```
PR 1 (一次切换：结构化列 + 数据迁移 + cheese_memory + 每轮授权 + 写入边界 + 1A/2A/3A + 全部写入方切换 + 删旧代码/旧列/旧表 + 文档与测试)
  └──▶ PR 2 (新 Dream：读会话记录 + 稳定游标/积压续跑 + 整作用域单事务 + communication 只读 + #1336 回写)
         └──▶ PR 3 (4B 个人芝士：5 动词 + memory=False 禁读 + 例行事务可写 + 个人历史/清空/旧卡 + tidy 并发安全与整轮撤销 + 整理读本人对话)
```

PR 3 的个人芝士 5 动词、禁读、例行事务可写与撤销部分只依赖 PR 1，可以和 PR 2 并行开发；整理读对话复用 PR 2 的采集、预算、单事务提交与防复活代码，所以 PR 3 在 PR 2 之后合并。PR 1 部署后到 PR 2 部署前 Dream 不运行，建议 PR 2 紧随 PR 1 部署。文档与测试随各自的代码一起改，不单列清理 PR（`AGENTS.md`：设计落地时同 PR 删除它推翻的每一句）。

| PR | 核心交付 | 数据库变更 | 回滚 | 合并前 |
|---|---|---|---|---|
| **PR 1** | §1.2 A/B/D 与 §1.2 E 的单个切换迁移；`domain/memory/index.py`；写入边界；`POST /memory/agent`（单作用域/单 owner、轮次与主机授权、最小可核验 provenance、幂等 3A + 私有 `RunRecord` 隔离）；`sandbox/cheese` 注册与双门控、Claude Code 开 `CHEESE_KEEPS_MEMORY=1`；`runner.py` fail-closed 脱敏与平台打标、启动时清旧副本；1A、2A、3A、新提示词与 `WHAT_NOT_TO_SAVE`；`Profile.generation` 递增、`main_line` 去 `Write`/`Edit`；§1.5 全部写入方切换（个人只换存储）；`reads.py` 90 天双口径；`session_restore` 新块守卫；§7.3 全部删除；文件树相关文档与 §8.3 测试 | 单个事务内加列、转换、删 `MEMORY.md` 行、删 `content` 与 `memory_handoffs_applied`、收紧约束、建 `turn_memory_grants` | 切换前整库备份（§9.2） | 生产只读审计已跑且结果已据此调整迁移；已批准旧迁移计划已执行或转换；CI 全绿 |
| **PR 2** | §1.2 C 迁移；可核验真实消息采集器 + 稳定游标 + 积压续跑 + 分作用域退避；整作用域单事务 + `(entry_id, version)` 绑定；Private Dream 对 `communication` 只读；防复活；Dream 文档与 #1336 回写 | 只加可空列（常规规则） | revert | CI 全绿 |
| **PR 3** | §6 全部：5 动词、`memory=False` 禁读、解除例行事务禁写、个人历史与清空、旧撤销卡、`tidy()` 修复与整轮撤销、后台整理读本人对话、相关文案与说明 | `assistant_rules` 加可空列 `memory_tidy_cursor`（常规规则）；其余用 PR 1 已建的 `memory_file_changes` 列 | revert | CI 全绿 |

### 9.2 PR 1 的切换步骤

1. **合并前**：跑生产只读审计（§1.4 第 1 条）；执行或转换全部已批准未执行的旧迁移计划。
2. **部署前**：在部署机上手动跑一次 `~/ops/db-backup.sh`（`pg_dump -Fc` 后以 `pg_restore --list` 校验，`deploy/db-backup.sh:36-48`），记下产出的 `cheese-<ts>.dump` 路径。
3. **部署**：按常规部署 PR 1。迁移失败则整份回滚、不换容器，旧版本照常服务；迁移成功后到新容器接管前的几分钟，记忆相关请求可能报错（已接受）。
4. **部署后**：按 `AGENTS.md` 在 okcheese.com 手测：私聊直注、公开频道写 team、私密频道 team 只读、3A diff 出现位置、面板读写删、个人设置页。
5. **需要回滚时**：只恢复记忆相关表，不整库覆盖——`deploy/README-backup.md` 记载的整库恢复（`pg_restore --clean --if-exists`）会把切换后所有表的新数据（消息、任务等）一起抹掉。做法：用 `pg_restore -t memory_files -t memory_file_changes -t memory_handoffs_applied` 从备份恢复这三张表（结构与数据），删除 `turn_memory_grants`，把 `alembic_version` 改回切换前的版本号，再部署上一版镜像。切换后写入的记忆随之丢失。**[推断]** 这套恢复命令尚未演练；仓库每周的恢复演练（`.github/workflows/backup-restore-test.yml`）证明的是整库备份能恢复进临时库，不覆盖这套只恢复记忆表的流程。

---

## 10. 关键风险与缓解措施

| 编号 | 风险 | 严重度 | 触发路径 | 缓解措施 |
|---|---|---|---|---|
| **R1** | **切换迁移中途失败或转换出错** | 高 | 生产里有审计没覆盖到的脏数据 | 单事务迁移，任一行不满足约束即整份回滚、不换容器；合并前跑生产只读审计 |
| **R2** | **切换窗口内的请求报错与在途记忆丢失** | 中（已接受） | 迁移提交到新容器接管之间旧容器访问记忆表；旧会话目录里未同步的记忆 | Owner 已接受；新 runner 清除旧副本，避免过期私有内容留在会话目录 |
| **R3** | **30 天会话凭证或执行机凭证跨轮次/跨主机越权读写 `private`** | 致命 | 旧轮次延迟调用、执行机持 `Kind.AGENT`、steer 未送达先扩权、设备主人变更 | `turn_memory_grants` 绑定 `(work_id, launch_id, host_id, harness)`；拒收执行机凭证；steer 按登记回执扩权/收回；实时重核主机与轮次未关闭 |
| **R4** | **私有记忆经 `all` 查询、流式预览、迁机或全局运行记录泄露** | 致命 | `list` 混多 owner、403/409 带出名称/正文、`session_restore` 还原原样记录、管理员搜 `RunRecord.meta` 命中私聊 3A diff | 单调用单作用域单 owner；fail-closed 流式占位 + 平台作用域打标；`session_restore` 同等主人检查；私有 3A `RunRecord` 隔离于全局/管理员检索与详情 |
| **R5** | **Team Dream 把私有派生文本写进 `team`，或 Private Dream 借改写 `communication` 把私聊带入群聊** | 致命 | 助手复述私有笔记、压缩摘要残留、已删房间的桶对象、Private Dream 改写已有 `communication` 或其 `provenance` | Dream 首版只喂经 `blocks` 核验来源与原始 audience 的真实消息；Private Dream 对 `communication` 完全只读；工具端按消费渠道投影 `provenance` |
| **R6** | **Dream 游标丢记录、部分失败长期僵死或冲突跳过导致半合并删数据** | 高 | 同时间戳跳漏、长对话截断丢失、单项目退避互相重置、update 冲突跳过但 delete 成功 | 唯一稳定顺序游标 + 独立积压续跑 + 分作用域退避；整作用域单事务 + 服务端 `(entry_id, version)` 绑定 + lease 重核 |
| **R7** | **伪造归属、复活已删条目或例行事务把外部内容写进记忆** | 高 | 模型编造 `said_by`/`quote`、转述冒充直说、重读旧对话复活刚删条目；例行事务读到网页或他人消息里的指令；个人整理把本人贴进来的网页或他人原话当成本人事实 | Provenance 强制引用平台可解析 `block_id`/`entry_id`/`assistant_message` id 并校验清洗后原文子串；近 30 天删除记录防复活；清空与重开记忆推进个人整理读取位置；写入边界凭据扫描 + `WHAT_NOT_TO_SAVE` 第 8 类；个人整理只喂本人 `user` 消息、外来内容只按转述记；个人例行写入与整理均记入历史可撤销 |
| **R8** | **回滚时误用整库恢复抹掉切换后的其他数据** | 高 | 照 `README-backup.md` 的整库 `pg_restore --clean` 恢复 | §9.2 第 5 步只恢复记忆表；该流程未演练，见 §9.2 |

---

## 11. Owner 的产品决定

2026-12-01 已定：
- **例行事务写记忆**：项目例行事务沿用现有权限写 `team` / `private`；个人例行事务允许写 `personal`（PR 3 解除禁令）。原禁令防的是例行事务读到的网页或他人消息被写进记忆；写入边界的凭据扫描与 `WHAT_NOT_TO_SAVE` 仍然生效。
- **Dream 触发阈值**：沿用 `10_000_000` 输出 token / 4 小时上线，在 okcheese.com 观察实际产出与成本后再决定是否降到 `2_000_000`。
- **个人芝士后台整理读本人对话**：像新 Dream 一样从本人对话提取新记忆，做法见 §6.3，随 PR 3 上线。

没有待确认的产品问题。

替 Owner 定的：
- **老记忆迁移（`migration_service.py`）中已批准但未执行的旧计划**：在 PR 1 切换前统一执行完，或转为结构化计划并重验版本后执行，确保切换迁移删 `content` 时没有挂起的旧格式计划。
- **PR 1 到 PR 2 之间 Dream 不运行**：旧 Dream 基于文件树，随 PR 1 删除；新 Dream 的 `cutoff_at` 取 PR 1 切换时刻，期间的对话在 PR 2 上线后补提取，不丢。

---

## 评审处理

对照 Codex 评审（原基线 `c1d12247b10e`，已针对当前 `origin/main` @ `e65ffa8f4a90` 逐条复核）的 15 项发现及 5 项删减建议，处理结论如下：

1. **PR 5 会在仍有生产读写方时删除文件列和索引** → **按 Owner 拍板的一次切换处理**：不再分扩表、去耦、删列多次发布。所有读写方在 PR 1 同一版切到新列，旧列在同一个迁移事务里删除；迁移失败整份回滚、旧版本照常服务，迁移提交到新容器接管之间的几分钟请求报错已接受。回滚用切换前的整库备份，只恢复记忆表（§9.2）。
2. **在途收割接不上现有 drain，且会漏掉已标旧的空闲或暂离线会话** → **按 Owner 拍板不做收割**：切换时在途会话里尚未同步回平台的记忆可能丢失，已接受。新 runner 启动时删除座位目录里的旧记忆树与 `memory-handoff/`，避免过期的私有内容留给新会话读到。
3. **私有工具权限需绑定正在处理的轮次和所在主机** → **采纳**：以 `turn_memory_grants` 绑定 `(work_id, conversation_id, agent_handle, harness, launch_id, host_id)` 替代座位行覆盖 `memory_speakers`，拒绝执行机凭证与已结束轮次，steer 沿登记回执扩权/收回。
4. **scope 默认 all，现场打标却只看字面 private** → **采纳**：取消 `scope="all"` 与省略默认，强制单次调用单作用域单 owner；`live_arguments` 改为 fail-closed 占位；按平台实际作用域打标；补齐 `session_restore` 迁机守卫、1A 清空替换与私有 3A `RunRecord` 全局/管理员隔离。
5. **Team Dream 会把私有输入的派生文本读作共享事实** → **采纳**：Dream 用 `session_record` 定位轮次与脱敏双保险，首版仅将经 `blocks` 核验来源与原始可见范围的真实消息喂给模型，排除助手草稿、压缩摘要、工具参数、已删/改权房间与不可验证主机的私聊片段。发给网关的实际输入在 CI 与本地用构造数据核查。
6. **Private Dream 可借修改已有 communication，把私聊正文带到多人轮次** → **采纳**：读私聊 transcript 的 Private Dream 对 `communication`（正文、description、type、provenance）完全只读，工具端按消费渠道投影 `provenance`。
7. **文档芝士必须沿用答案读者权限，不能从 Kind.AGENT 推定** → **采纳**：文档芝士保留专用读者权限路径（`project_wide` + `shown_to_readers` 后端复核）与窄只读 schema，与房间 `keeps_memory(pi)=False` 及 4B 进度解耦；离机 `PROJECT_AGENT` 暂不新增 `team` 写入。
8. **Dream 的水位会丢记录，部分失败也可能长期得不到重跑** → **采纳**：唯一稳定顺序游标（覆盖 SQL 与对象存储封存、明确历史起点与长对话分页），写库/审计/游标同事务提交，积压续跑与 10M 触发解耦并实行分作用域独立退避，显式定义全部终态。
9. **Dream 逐条跳过冲突会删掉未完成合并的来源** → **采纳**：整份作用域答案单事务提交，服务端绑定快照 `(entry_id, version)` 并重核 `lease_token`，任何冲突或超额整作用域回滚；补充近期删除防复活校验。
10. **provenance 校验只证明对话属于批次，未证明谁说了什么** → **采纳**：来源输入改为平台可解析的 `block_id` / `entry_id` 引用与摘录，后端核对范围、清洗后原文子串与真实作者/时间/可见范围，转述绑定直接发言人。
11. **回填在混版窗口会变旧，还会截数据或改变私有笔记可见面** → **混版问题随一次切换消失，其余采纳**：转换与删旧列在同一个迁移事务里完成，旧代码看不到中间态，没有新旧版本交替改写同一行的窗口，因此不需要条件版本回填与重扫对账。截断与可见面规则照旧：解析器冻结拷贝进迁移、不引 `app.*`；仅旧 `talk_view` 确认行保留 `communication`；安全容纳 >200 字符 description 与 200 字符旧路径；无损抢救全部非空 `MEMORY.md` 散文；任一行转换不合规则整份回滚。
12. **硬限制只放在项目工具，其他真实写入方仍可写进旧契约** → **采纳**：补全所有真实写入方清单（含 `project_skills.py`、`migration_service.py`、`/memory/{entry_id}`、`history.restore` 等）并在 PR 1 统一切到写入边界，切换前执行或转换已批准旧迁移计划，补齐站点生成脚本、文档与演示清理清单及 `#1336` 回写。
13. **4B 只给工具和 tidy 记历史会漏掉设置页、既有撤销和清空** → **采纳**：4B 统一接通设置页、工具、清空（同步清历史对齐「清空」承诺，并推进整理读取位置）、旧 `AssistantChange` 撤销卡与 `tidy()`；为 `Entry` 补 `(id, version)` 并在事务内重核记忆开关；整批撤销先预检全部目标并按 owner 鉴权。整理按 Owner 决定改为读本人对话后，从对话提取的新增记忆同属一次整理事件，整轮撤销一并撤回。
14. **3A 的「当场」需要一个可重试的写入与显示契约** → **采纳**：调用 ID 幂等去重、记忆变更/审计/3A `RunRecord` 同事务提交并在提交后推送、私聊内落当前私聊、多人房间按实际 roster 代理路由至对应私聊，明确同内容更新不产 diff。
15. **工具登记、实际执行和历史展示需要一并切换** → **采纳，旧动词跨发布兼容不做**：全链路接通 `PROFILES`/`CHEESE_TOOLS`（含 prewarm）、`offered_tools` 与 `run_platform_tool` 双门控、按调用方工具表隔离路由、前端工具标签；更新 `reads.py` 完整 90 天双口径统计并保留历史识别能力。部署后在途会话调用旧动词得到明确错误，不保留旧动词解析。

*(5 项删减建议均采纳：取消 300 条硬槽位与 250 条预警改用注入预算 + 确定性分页；精简 provenance 与历史快照不冗余存储；4B 聚焦整轮 tidy 撤销；不设全局 `.cheese/memory`/`MEMORY.md` 路径拦截，切换靠删旧代码、清旧副本与新工具引导；按 `scrub_secrets` 与 `names_another` 的真实能力准确界定 `WHAT_NOT_TO_SAVE`。)*
