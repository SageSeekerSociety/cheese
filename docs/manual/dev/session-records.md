---
title: 原始记录
kind: 参考
summary: 每个会话的 harness 记下的每一条记录，原样保存（凭据也在）、读出时去掉凭据、只增不改；最近几分钟在表里，更早的封存进私有桶，桶里的对象永久保留，表里的行留 30 天。
covers:
  - backend/app/domain/session_record/
  - backend/app/api/routes/topics_session_records.py
---

# 原始记录 {#session-records}

每个会话的 runner 给 harness 写出的每一条记录编号，记在会话机上的 journal 里。Claude Code 的 runner 讲生命周期协议，后端每次读它时连同事件一起拿到新记录（`harness.driven.reporting`）；Codex 和 pi 仍由后端把 journal 镜像下来再读（`harness.driven.subscription`）。原始记录把这些行全部留下：Claude Code 的 stream-json 行、Codex 的 app-server 通知、pi 的 entry，连同平台盖的 `cheese` 戳。

现场的概览和原始记录都从这份记录派生，设计见 #4398。概览默认打开，浏览器记住上次选择。房间成员可以展开阅读思考内容，工具参数和输出保留全文。原始记录显示原有内容，并提供 JSON；概览将工具结果和分身归到对应调用下。

## 存什么 {#what}

journal 里的每一行，不管房间读没读：放了太久没落进房间的、房间一直拒收的、第一条输入之前的，都在。记录按 runner 写下的样子存，凭据也原样存着。存储前只做以下处理：

- JSONB 存不下的 NUL（二进制输出里会有）换成 U+FFFD（`service.storable`），这是记录进库时唯一的改动。
- Claude Code 的图片独立存入私有桶，记录里保留 SHA-256、MIME 和字节数。单张最多 10 MiB（界面标作 10 MB）；超过上限只保留大小说明。图片先上传并回读校验，引用它的记录才写入；图片没存成，这一页下次再交。图片按需鉴权读取，点击缩略图可以打开原图。

凭据在读出时去掉（`service.scrubbed`）：按 `core.obs.scrub_secrets` 的规则替换成 `***`；字段名像凭据的（`{"password": ...}`），整个值换成 `***`，不管值是字符串、数字还是列表（几个词的字段名按最后一个词判断，“Admin password”算，“Basic usage”不算）；空值和 null 照旧。读记录的人——房间成员、他们让芝士去查的、平台自己做统计的——手里没有会话拿到的那些密钥，所以 `service.read` 交出的每一条都先去掉凭据，`q` 搜索也只搜去掉之后的内容。只有一处读到原样：同一个席位换电脑接着原对话时，从记录重建对话（`agent.session_restore`，`read(as_written=True)`），重建出的对话只落在 `may_land` 允许的地方。各读取路径：

| 读取路径 | 拿到 |
|---|---|
| `GET /topics/{id}/session-records`（列表、`lines=true`、`channel=true`）和 `/session-records/{cursor}` | 去掉凭据 |
| `GET /topics/{id}/transcript`（现场） | 去掉凭据 |
| `memory.reads.body_reads`（管理后台的记忆正文读取次数） | 去掉凭据 |
| `session_record.tail`（卡住判断里的未答工具调用，只带工具名、调用 id 和时间） | 工具名和调用 id 去掉凭据 |
| `agent.session_restore`（同一席位接着原对话） | 原样 |

房间在队友干活时实时看到的，不经过原始记录，按同一条规则去掉凭据，在它变成给人看的东西的地方去：正在写的那一块（`live` 帧，`agent.live_frames`）先 `scrubbed`，还没写完的 URL 里 `@` 之前的密码也先遮住；请求重试时服务的原话（`turn.intake.notes`）、压缩失败的原因（`agent.prompt._compaction_notice`）、这一轮失败的说法（`turn.state.notices`）先 `scrub_secrets`。工具的返回值只留在原始记录里，不进房间，所以大输出不在这里花时间。原始记录照样存原样，会话自己收到的东西不变。

平台开始原样存储之前存下的记录已经去掉了凭据，留着原样：行不许 UPDATE，封存对象不再改动。

一行的身份是它在 journal 里的位置：runner 的序号加 runner 写下它的时刻。同一页读两遍、换一个后端进程从头再读，都只落一次。

## 怎么存 {#storage}

`session_records` 一行是一个会话 journal 里、同一轮的一段连续记录。

- 新记录一条一行，记录本身在 `records` 里。
- `SEAL_AFTER`（5 分钟）之后，巡检 `session record seal` 每分钟把一轮的一段（最多 512 条、2 MiB，和一页的量级相当）打成一个 gzip JSONL，放进私有桶 `session-records/<对话>/` 下。对象名带起止时间和来源身份；上传并回读校验后，在 `session-record-index/<对话>/` 发布同名的空索引对象，最后在一个事务里删掉短段、写一行指向封存对象的。读取只发现已经发布的索引；上传失败或校验失败不会让未验证对象进入视图。
- 一页现场会跨好几个轮，也就跨好几个封存对象；这些对象并行取，取回来的块在进程内留一份（对象不可变，容量有上限），所以打开后每 3 秒一次的兜底刷新不再重新下载历史。gzip 不能从中间读，块的大小因此按一页来定：一页要的是最后那一小段，不是整轮。
- 没配私有桶的部署（本地开发）不封存，记录一直留在行里。
- 表上有触发器，拒绝任何 UPDATE。封存是删短段、写长段，记录内容不变。
- 读取时取回的封存块在进程内和 Redis（`cheesex:sealed-body:*`，一小时）各留一份，和桶里一样是原样、带凭据的；它们只给 `service.read` 用，交出去之前照样去掉凭据。

Codex 和 pi 的镜像保留（`RETENTION_S`）只删原始记录已经留下的行：镜像在 `state` 里记着 `recorded` 游标，第一次记录时从落地游标起步，平台开始记录之前房间已经读过的那些不补。Claude Code 没有镜像，runner 自己记着记录交到了哪里。

## 留多久 {#retention}

桶里封存的对象永久保留，没有任何代码删它：过了 30 天不删，对话删掉也不删（#4398 定下转写永久保留）。

会过期的是行。巡检 `session record retention` 每十分钟看一次，删掉最后一条记录已超过 30 天（`models.RETENTION`）的封存段的行。读取合并数据库和永久桶索引，按原始身份去重，因此行过期后仍能翻页和搜索封存记录。增量读（`after` 游标）的游标落在保留窗口以内时不再列桶索引——那时索引里不可能有这一页缺的任何一条，而每 3 秒一次的现场刷新列一遍，正是被限流打回超时的那一步。这一点只对发布过索引的封存段成立：索引出现之前封存的段用的是旧的对象名，在 `session-record-index/` 下也没有索引，它们照样留在桶里，但行过期之后应用里读不到。这些旧段不补索引。还在行里、没封存的记录（没配私有桶的部署）不过期，因为行是它唯一的一份。

对话删掉了（频道一删除就算，不等清理做完；连同它的任务和讨论串），它的行同一个巡检删掉，桶里的对象照样留着。有私有桶时只删已封存的段：还没封存的（最后几分钟，或者删除之后会话还写下的）先等封存进桶，下一轮再删行。`session_records` 不设到 `conversations` 的外键：频道删除后它在 `topics` 里的那一行要留到清理做完，级联赶不上，所以删行只走这一处。

原始记录不挡住生命周期事件：写不进去的那一页记一条错误日志，下一次读取再交。Claude Code 的这一页等交进去之后才在房间里显示。Codex 和 pi 每次拉取在房间读之前最多交 4 页（`RECORD_PAGES`），交不进去的留在镜像里，房间照常往下读。

## 怎么读 {#reading}

`GET /topics/{topic_id}/session-records`：按写下的先后排，`turn_id` 只看一轮，`after` / `before` 使用接口给出的不透明游标，`newest` 从最新一页开始，`author` 选择来源，`q` 搜索完整 JSON，`channel=true` 包括房间内任务和讨论串；`limit` 最多 500。和 `/transcript` 同一道门：能看这段对话现场的人就能读，频道删除立即禁止读取。精确记录和图片接口使用同样的权限检查。

`/transcript` 将原始记录、平台状态和上线前轮次说明合并翻页。平台状态每次变化追加一行，概览显示同一状态的最新变化，原始视图显示全部变化。上线前没有原始记录的轮次只显示一行说明。现场不再写入或读取隐藏的 `blocks.kind=event`。
