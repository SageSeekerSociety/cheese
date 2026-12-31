# 执行机与订阅：两个独立概念，一条内部连接记录

状态：设计已定（产品负责人 2026-11-29 裁定），按第 8 节的 PR 系列实施。本文的 `file:line` 指 `main` 的 `c82c11d00`。

## 1. 裁定

用户只看到两个互不依赖的概念：

- **执行机**：登记进某个团队、接活、跑命令的机器，在「算力」页。主人是登记它的人。
- **订阅 / 模型连接**：一个模型账号，在「模型」页。订阅登录存放在某台电脑上，「模型」页只写这份订阅需要哪台电脑开机在线；它不必是执行机，也不出现在执行机列表里，两页互不提及。平台加密保存的 key 不在任何电脑上。订阅的主人是登录它的人。

**电脑只在内部存在**：每个连接器一条连接记录（机器身份 + 唯一的一张门禁卡摘要），被执行机和/或这台机器上的订阅登录引用，平台由此知道两者是不是同一台机器。没有电脑页面，没有“电脑”概念，也没有“电脑主人”。连接记录的生灭全自动：既没有执行机、也没有订阅登录引用它时，门禁卡吊销，在线连接立刻断开。

由主人决定的行为跟着可见的主人走：

- 私人笔记过滤（`turn_speakers.py`）按会话所在的订阅或执行机的主人判断；只存订阅的机器，主人就是订阅的主人。
- “本人的助理”= 用个人连接添加的队友。添加人只用于审计。
- 进房间问同意、私密频道要求主人在场（`own_calls.py`）只对“本人的助理”成立；团队连接的队友进房间不问任何人，私密频道里不要求添加人在场（产品负责人 2026-11-30 裁定，见第 11 节）。

其余裁定：

- 移除执行机不影响这台机器上的订阅（两者独立），只撤掉登记和随登记授予的东西（目录授权、机器技能、MCP 批准、沙箱探测；外键级联的还有健康记录和这台机器上的沙箱家目录 `sandbox_homes`），然后跑一次生命周期检查。
- 移除订阅时，不管电脑在不在线，这一行都立即从「模型」页消失；电脑离线时，等它下次连上再登出。没有“立即吊销”的操作（产品负责人裁定，见第 7 节）。
- 注销账号时，撤销这个人的订阅（个人连接，以及由他登录的团队连接），移除他个人团队里的执行机，并跑生命周期检查。他登记进共享团队的执行机留下：共享团队的资源比成员活得久（现有规则，`test_account_closure_keeps_shared_team_connections_and_teammates`）。
- 只存订阅的机器以后可以用同一个连接器、同一张门禁卡登记成执行机。
- 同一台机器可以同时服务两个团队（现状，保留）。
- 老的只存订阅的机器，主人从其登录的主人回填。
- 放置规则仍按凭据类型：订阅的模型进程跟着存放它的电脑，key 在平台会话机上。

## 2. 现状（证据）

### 2.1 同一台机器有两份身份

| 东西 | 位置 | 说明 |
|---|---|---|
| 执行机登记 | `device`（`DeviceRow`，`device/models.py:35-82`） | 有 `token_digest`、`team_id`、`owner_user_id`、`supply` |
| 订阅存放机 | `model_credential_hosts`（`ModelCredentialHost`，`device/models.py:245-254`） | 只有 `id`、`token_digest`、`name` |
| 订阅登录 | `claude_logins`（`DeviceClaudeLoginRow`，`device/models.py:157-242`） | `device_id`（SET NULL）、`host_id`（CASCADE）、`team_id`、`owner_user_id`（空 = 团队连接） |
| 人接入的执行机子类型 | `hosted_device`（`HostedDeviceRow`，`device/models.py:85-100`） | 又存一份 `owner_user_id`（`sql_repository.py:80-88` 两处同写），`list_enrolled_by` 读它。本系列不动它 |

- 在一台执行机上登录订阅时，`credential_login.register` 会**新建一行 host，id 和门禁卡摘要都照抄 device**（`agent/credential_login.py:84-92`）。同一张门禁卡在两张表里各存一份。
- 认卡时 `owner_reads.token_holders` 把两张表 `UNION ALL`，device 优先（`device/owner_reads.py:66-96`）；`credential_login.refresh` 又各查一遍（`credential_login.py:115-125`）。
- 登录指向哪台机器要写 `coalesce(host_id, device_id)`（`models.py:240-242` 的 `transport_id`；`owner_login.py` 里 `or_(device_id==x, host_id==x)` 出现多次）。

dev 只读计数（2026-11-29）：`device` 85 行，其中云机 57；host 15 行，其中 11 行与某台 device 同 id（twin），twin 的摘要全部一致（分叉 0），摘要被另一个 id 的 device 共用的 0；**没有 device 的 host 4 行，全部仍有有效门禁卡，且上面没有任何在用或待登出的登录**；`claude_logins` 15 行，全部有 `host_id`，团队连接 1 行，当前登录态 0。

### 2.2 生命周期缺口

1. **注销账号后，这个人的订阅照样能用、机器照样连着。** `account/deletion.py:208-222` 的注释说删 device 行会“级联删掉 Claude 登录”，实际上：用户是软删除，`claude_logins.owner_user_id` 的 CASCADE 不会触发；`claude_logins.device_id` 是 SET NULL；只删了个人团队的 device 和 `AccountConnection`（`deletion.py:216-230`），`claude_logins` 和 host 都没动。所以 host 上的门禁卡继续有效，个人订阅通过 `personal_model_resources` 共享到别的团队后仍为 `logged_in=True`。（他登记进共享团队的执行机不受影响，这一点是对的，保留。）
2. **移除执行机时，门禁卡可能还有效。** `DeviceService.remove` 只删 device 行（`device/service.py:222-225`），不碰同 id 的 host（`api/routes/connector/connections.py:500-507` 的接口说明写着 “its durable token stops working”）。这台机器上还有订阅时这是对的（裁定：两者独立）；**上面已经没有订阅时就是漏洞**：`token_holders` 落到 host 分支，连接器照常上线，hub 照常能 `exec`。
3. **吊销门禁卡不会断开在线连接。** `DeviceHub`（`agent/device_hub/__init__.py`）和跨进程 RPC 没有断开某台机器的方法；`/connector/agent` 建连后不再复查门禁卡（`api/routes/connector/devices.py:360-448`）。连接一直活到网络断开或连接 owner 进程重启。
4. **只存订阅的机器无法登记成执行机。** `cheesehost link connect` 只在 profile 里没有令牌、或 `auth.Forgotten` 认定令牌失效时才走登记（`cli/internal/daemoncmd/daemoncmd.go:320-333`），`doLogin` 里也有同样的短路（`:212-226`）；`auth.Forgotten` 只把 401 当失效（`cli/internal/auth/auth.go:144-157`），而 `/device/me` 对 host 回 200（`devices.py:348-357`）。改跑 `auth login` 则另开一个 profile、拿第二张门禁卡，同一台机器成了两个身份。
5. host 的门禁卡在 main 上从不吊销。在途的第 0 步（第 8 节）补上“最后一份登录被移除”这一种情况。

### 2.3 主人

- 执行机主人：`device.owner_user_id`，批准登记的人（`device/service.py:135-141`）。
- 订阅主人：个人连接的 `claude_logins.owner_user_id` 就是本人；**团队连接（`owner_user_id` 为空）不记录是谁登录的**。登录票据里有 `user`（发起登录的人，`credential_login.py:29-40`），register 没有存。
- `turn_speakers` 只读 `DeviceRow.owner_user_id`（`agent/turn_speakers.py:61-69,85-91`）。会话在只存订阅的机器上时 `machine is None`，谁的私人笔记都不带，连登录订阅的本人也不带。
- 队友的 `OwnAgent.owner_user_id` 是添加人（`api/routes/projects_own_agents.py:221-229`）。`own_calls.py:61-72,96-123` 用它决定问谁同意、私密频道要求谁在场。

## 3. 目标模型

```
连接记录（内部）  id · token_digest · revoked_token_digest · name
   ▲                         ▲
   │ device_id = 连接 id      │ claude_logins.host_id
执行机 device                 订阅登录 claude_logins
 team_id · owner_user_id      team_id · owner_user_id（个人/团队） · logged_in_by_user_id（主人）
 supply · 健康 · 沙箱 · 授权
```

- **连接记录**：每个连接器一行，唯一的门禁卡表。认卡只查这一张表。被一台执行机（`device.device_id` = 连接 id）和/或若干订阅登录（`claude_logins.host_id`）引用。没有主人列。平台云机也有一行，由它的执行机引用。
- **执行机**：`device` 行，不再存门禁卡。主人 `owner_user_id` 不变。健康、沙箱、目录授权、机器技能、MCP 批准都外键到 device，删 device 时随之级联删除（今天就是这样）。
- **订阅登录**：`claude_logins.host_id` 是它唯一的机器引用，`device_id` 列退役。新增 `logged_in_by_user_id`：登录它的人，即订阅的主人。`owner_user_id` 保留原义（非空 = 个人连接，决定“本人的助理”和谁能管理）。
- 平台加密保存的 key（`account_model_connections`）不动。

## 4. 表形状：扩展 `model_credential_hosts`，不复用 `device`

两个候选：

- **甲（选定）**：把 `model_credential_hosts` 扩成所有连接器的连接记录，每台 device 补一行同 id 的连接记录，device 不再存门禁卡。
- **乙**：把 `device` 当连接记录，把 `team_id`、`owner_user_id` 挪到新的登记表，host 并进 device。

按 `main` 计数，改动面：

| | 甲 | 乙 |
|---|---|---|
| 要改的读写 | 写门禁卡的地方：`device/service.py`、`sql_repository.py`、`memory_repository.py`、`repository.py`、`credential_login.py`、`owner_reads.py`；把“有没有 host 行”当作事实的 `owner_login.refresh_on_connect`（`:396-399`）和 `room_cleanup/retire._machine_gone`（`:163-170`）；退役 `claude_logins.device_id` 要改的 `owner_login.py`、`turn_speakers.py`、`agent_instance/own/ownership.py`、`agent_instance/own/connections.py`、`agent/model_connections.py`。约 13 个文件 | 乙也要退役 `claude_logins.device_id`，那 5 个文件同样要改；此外读 `DeviceRow.team_id`/`owner_user_id` 的列引用 17 处、7 个文件，`device.team_id`/`.owner_user_id` 属性读取 18 处、14 个文件（权限、MCP、会话恢复、平台统计、算力列表……），`hosted_device` 也要并进登记表 |
| 随登记授予的东西 | 已经外键到 device，删执行机自动级联 | 外键要改指登记表，或在移除时逐表手删 |
| 云机 | 加一行连接记录，`team_id` 原样 | `device.team_id` 要放开 NOT NULL，云机的伪团队要处理 |
| id | twin 已经同 id；其余 device 补一行同 id 的连接记录。没有任何 id 改变 | host 行搬进 device，id 不变 |

甲改的文件约为乙的三分之一，而且形状和裁定一一对应：device 就是执行机，连接记录就是“内部的电脑”。乙会把执行机页面、权限检查全部改成读一张联表，换来的只是表名好看。表名 `model_credential_hosts` 不改（改表名要两个版本，收益为零），类名改为 `MachineConnection`，文档和代码里统一叫“连接记录”。

“一张表放一种东西”：host 行今天装的就是“一个连接器和它的门禁卡”，扩展后装的还是这一种东西，只是不再限于只存订阅的机器。

## 5. 主人与跟着主人走的行为

| 行为 | 依据 | 改动 |
|---|---|---|
| 私人笔记过滤 | 会话所在机器有执行机：执行机主人；没有执行机：会话所用订阅的 `logged_in_by_user_id` | `turn_speakers.private_memory_for` / `talk_notes_for` 改读这两个事实 |
| “本人的助理” | 队友用的是个人连接（`owner_user_id` 非空），且是这个人的 | 不改语义；`remove_own_agent` 已经是这样判断 |
| 添加人 | `OwnAgent.owner_user_id` | 只作审计；列不改名（它是 handle 的一部分） |
| 进房间问同意、私密频道要求在场 | 只对“本人的助理”（个人连接）：主人是连接的 `owner_user_id` | 产品负责人 2026-11-30 裁定，单独一个 PR 改 `own_calls.py`；团队连接的队友不问同意，私密频道里不要求添加人在场。见第 11 节 |
| 注销账号撤销哪些订阅 | `owner_user_id` 是此人（PR 1），或 `logged_in_by_user_id` 是此人（PR 4 加列，PR 5 起撤销） | 第 8 节 PR 1、PR 4、PR 5 |

回填 `logged_in_by_user_id`：个人连接取 `owner_user_id`；团队连接在只存订阅的机器上，取不到就留空（dev 上这种行 0 条）；团队连接在执行机上，取执行机主人（推断：同一个 profile 的令牌，通常是同一个人登录的）。留空的行在私人笔记过滤里谁的也不带，与今天一致。

## 6. 生命周期

“引用”指：一台执行机（device 行）、或一份主人没有移除的订阅登录，或一个还没释放、或仍有会话挂着的环境（第 0 步的 `credential_host.in_use`）。

| 事件 | 动作 |
|---|---|
| 设备流批准登记 | 新连接器：建连接记录 + 执行机，签发门禁卡。带着已有门禁卡来的（只存订阅的机器）：在原连接记录上建执行机，复用 id 和门禁卡 |
| 订阅登录 register | 带来的门禁卡认得：复用连接记录。认不得或没带：建连接记录，签发门禁卡（不建执行机） |
| 平台开云机 | 建连接记录 + `supply=cloud` 的执行机，`bootstrap_token` 写连接记录的摘要 |
| 移除执行机 | 删 device（级联授权、技能、MCP、沙箱），推送空目录授权，跑生命周期检查 |
| 移除订阅，机器在线 | 机器登出这份登录，然后跑生命周期检查 |
| 移除订阅，机器离线 | 登录立即停用、不再列在「模型」页，等机器下次上线登出后跑生命周期检查 |
| 注销账号 | 撤销此人的订阅（个人连接 + 由他登录的团队连接）、删除他个人团队里的执行机，对受影响的连接记录逐一跑生命周期检查；他登记进共享团队的执行机不动 |
| 平台回收云机 | 删执行机 + 连接记录，断开连接 |
| 生命周期检查 | 仍有引用：什么都不做。没有引用：清空 `token_digest`、存进 `revoked_token_digest`（连接器据此卸载自己）、hub 立刻断开这台机器 |
| 环境释放 | 移除执行机或订阅时若只剩环境占着连接记录，它被标记待复查（`release_wanted_at`）。任何一次放掉环境的提交（释放、删除、换机器、结束附着）提交后，数据库里已没有任何引用的待复查电脑，若在线，立刻像刚连上一样被问一遍登录：确实没有引用就吊销门禁卡、断开连接；离线的照旧等它下次连上（`environment/released.py`、`owner_login.release_freed`） |


## 7. 页面

用户只碰到两样东西：「设备」页上团队用来运行任务的电脑，和「模型」页上的模型连接。连接器只出现在安装说明里。

- **「设备」**：只列执行机。“移除”确认框只写后果：「移除「{name}」？团队将不再用它运行任务。」
- **「模型」**：订阅那一行显示电脑名，点开写「需要「{电脑名}」开机在线」。电脑名全产品只有一个：这台电脑在「设备」页有名字就用那个，否则用连接记录的名字；团队的每个成员看到的都是这个名字（个人订阅也一样）。移除订阅后这一行立即消失，弹条「已解除」，电脑离线时也一样；没有“解除中”，也没有“立即吊销”。
- **添加 AI 队友**：选中订阅时写明需要哪台电脑开机在线；执行环境另外选，不按订阅所在的电脑预选。
- **桌面「这台设备」**：不提订阅。只存订阅的机器显示「暂无接入」，要运行任务就在团队「设备」页接入。
- 不新增任何电脑页面。

文案和控件的改动按 `product-ui-review` 出前后对比，先提方案再实现。

## 8. PR 系列

读比写早一个版本迁移，旧列再晚一个版本删除（连接 owner 进程跨版本运行旧镜像，`device/owner_reads.py:1-31`）。每个 PR 单独可上线。

| # | PR | 内容 | 数据 |
|---|---|---|---|
| 0 | 在途（`fix/revoke-idle-credential-host`，另一位 agent） | 最后一份登录被移除且没有别的引用时吊销 host 门禁卡；`/device/me` 对吊销的卡回 410，新连接器据此卸载自己 | 加 `removed_at`、`revoked_token_digest` |
| 1 | 注销账号撤销订阅 | 撤销此人的个人订阅（停用 + 在线时登出），个人团队的执行机照旧删除，对受影响的连接记录跑生命周期检查。先写测试复现 | 无 schema；PR 前在 dev 数已注销用户的残留 |
| 2 | 吊销即断开 | hub 和跨进程 RPC 加“断开这台机器”；生命周期检查吊销时、平台回收云机时调用 | 无 |
| 3 | 移除执行机跑生命周期检查；离线等待登出 + 立即吊销 | `DeviceService.remove` 后跑检查；第 0 步的离线行为按第 6 节调整，加“立即吊销”接口；一次性迁移：吊销已经没有任何引用的连接记录（dev 上 4 行） | 数据迁移，走部署 |
| 4 | 连接记录覆盖所有连接器（扩展） | 每台 device 补同 id 的连接记录；签发门禁卡的地方同时写两处；`refresh_on_connect` 改为看这台机器有没有订阅登录（否则 57 台云机每次连上都会被问 Claude 登录）；`claude_logins.logged_in_by_user_id` 加列、register 写入、回填 | 加列 + 回填 |
| 5 | 读迁到连接记录 | 先跑一次对账迁移：PR 4 部署时旧版本仍在服务，它批准的 device 没有连接记录，它给云机换的门禁卡没写进连接记录，它回收云机时留下了连接记录。对账给没有连接记录的 device 补上，把摘要与 device 不一致的连接记录改成 device 的，把 device 已删除、也没有别的引用的连接记录吊销（判断条件同迁移 `b5e83c1f7a62`）。然后：认卡、refresh、`in_use` 只读连接记录；注销账号按 `logged_in_by_user_id` 撤销由他登录的团队连接（PR 4 起写入）；登录只读 `host_id`；`turn_speakers` 按第 5 节读主人；`_machine_gone` 把门禁卡已吊销的连接记录算作“不会再连上来”（第 0 步已经这样做） | 对账迁移 |
| 6 | 停写旧列 | 不再写 `device.token_digest`、`claude_logins.device_id`，去掉映射；唯一约束 `uq_claude_logins_device_id_local_id` 换成 `(host_id, local_id)` | 先放开 NOT NULL（若有）；新唯一索引 `CONCURRENTLY` |
| 7 | 删旧列 | `drop_column` 删 `device.token_digest`（连同唯一索引和填它的触发器）、`claude_logins.device_id`（连同外键） | 收缩迁移 |
| 8 | 只存订阅的机器登记成执行机 | 后端：设备流接受携带的已有门禁卡，批准时在原连接记录上建执行机；`/device/me` 返回是否已登记。连接器：`link connect` 和 `doLogin` 在未登记时带着现有令牌走登记，不另开 profile | 无 |
| 9 | 页面 | 第 7 节的文案和控件；去掉 PR 3 的“立即吊销”接口，列表不再返回已移除的订阅 | 无 |

PR 1、2、3 依赖第 0 步合并。PR 4→5→6→7 有先后，各隔一个版本。PR 8 依赖 PR 5。PR 9 依赖 PR 3、8，先给方案。

## 9. 兼容

- 已安装的连接器不用改：门禁卡的值、`/connector/agent`、`/device/me`、`/model-login/*` 都不变，变的只是服务端查哪张表。
- id 一个都不变：twin 本来同 id；其余 device 补一行同 id 的连接记录；老的第一份登录 `claude_logins.id == device_id` 只是一个主键值，不动。
- PR 4 的双写是这次的设计决定：连接 owner 进程跨版本，读先迁才能在中间版本两种形状都读得到。它保护所有已连接的机器不在部署窗口里掉线；代价是一个版本里门禁卡写两处；PR 6 删掉它。
- 被吊销的老连接器收到 401，按退避重拨（第 0 步之前就是这样），是噪音不是故障；新连接器收到 410 自行卸载。

## 10. 风险

1. PR 5 漏掉一个签发门禁卡的地方，会让那类机器连不上。PR 4 的测试覆盖每条签发路径（设备流、订阅 register、云机 bootstrap、换卡），并断言连接记录与 device 的摘要一致。
2. 回填 `logged_in_by_user_id` 猜错，会让错误的人的私人笔记进会话。猜不准的留空（谁的也不带），dev 计数写进 PR。
3. PR 5 改变了注销账号的效果：由此人登录的团队订阅也会被撤销，团队要重新登录一份。发布说明里写清楚。
4. PR 3 的一次性迁移吊销没有引用的连接记录：这些机器上的连接器下次拨号被拒（新版卸载自己）。dev 上 4 行，都没有在用的登录。
5. 远程执行验收（`remote / acceptance`）用钉死版本的连接 owner 镜像去连迁移到 head 的数据库。镜像钉在 `.github/workflows/remote-execution.yml` 的 `ACCEPTANCE_OWNER_IMAGE` / `ACCEPTANCE_OWNER_REVISION` 和 `scripts/remote_execution/owner_fixture.py` 的默认值两处，验收的种子数据和它给端点签的凭证在 `backend/scripts/device_connection_lifecycle_acceptance.py`。这个系列里改变 owner 所读写内容的 PR（删它仍映射的列、改认卡读的表、改执行凭证的形状）会让钉着的镜像在验收里失败。这个验收只在合并后跑，PR 自己的 CI 看不到，红在 main 的 Required CI 上，dev 部署跟着被挡住：PR 7（#5487，已合并）删掉 `device.token_digest` 后，钉着的镜像仍查这一列，直到 #5503 换钉才恢复。所以改变 owner 所读写内容的 PR 在同一个 PR 里把两处钉换成已经不再读写旧形状的 owner 镜像（例如 #5503 钉的 `bf16410a1`，即当时 dev 上跑的 owner），并同步上面那个文件里的种子数据和凭证。

## 11. 补充裁定

- **团队连接的队友进房间是否向添加人要同意、私密频道里是否要求添加人在场**（`own_calls.py`）：产品负责人 2026-11-30 裁定，两条都只对“本人的助理”（个人连接，`owner_user_id` 非空）成立。团队连接的队友是普通的团队队友，进房间不问任何人，私密频道里频道成员点名即入座，不要求添加人在场；`OwnAgent.owner_user_id` 只作审计。连接已经移除的队友说不清是团队的，仍按添加人的助理处理（问添加人，私密频道要求他在场）。这一条不属于第 8 节的 PR 系列，单独一个 PR 实施。
