# 一轮活跑在哪台机器上

芝士干活需要一台机器。这份文档说清楚今天有几种机器、一轮活怎么被分配到其中一台，以及没有任何一台可用时会发生什么。

面向零前置知识的读者。

---

## Central sessions and private chat execution

All Claude Code sessions run, each under its runner, on the central device configured by `AGENT_SESSION_DEVICE_ID`, except a member's own Claude Code on a machine's login, which runs on that machine of its owner's and works in its own execution environment like any session; one on an encrypted team API key or model service runs here too (`remote-execution.md`, "A member's own Claude Code"). Ordinary rooms keep their selected machine for project files, shell commands, environment scripts, custom stdio MCP processes and preview. Platform tools (chat, living document, task cards, acceptance, memory) run on the session host against the backend and do not depend on that machine. Private chats use a temporary container on the central host, which also runs the stdio MCP servers the teammate's agent type declares. A member's own Claude Code on a machine's login uses that same container in a private chat: its session runs on its owner's computer and its commands and file tools reach the container through the platform (below). A missing or offline session host produces an explicit setup failure.

A person's 芝士 outside any project (the task page's 问芝士) also runs on the session host: one pi session per conversation, with no machine and no execution environment at all, only its three read-only tools, which call the platform's own routes with a credential minted for each question that acts as that person. It needs no machine and claims none. Each such session has its own 512 MB memory cap, exits after three idle minutes, and a person keeps at most two running. The details are in [个人芝士](manual/dev/assistant.md#session). A comment on a document that names the document's agent (a task's agent for its living document, the project's own for any other), and a question from the document's selection box, are answered the same way, by a session of their own: the document's tools and project lookups, a 512 MB cap, exits after a minute idle. It claims no machine; while the task's sessions hold their machine, it reads the task's checkout there with a credential that only reads. The details are in [文档里的芝士](manual/dev/doc-agent.md#session).

Each chat gets a separate execution container with a read-only image and 64 MiB of writable temporary storage. Shell commands, file operations and Cheese CLI run there. The container has no host directory mounts or model credentials. It retains drafts across turns while it lives; releasing the chat removes its scratch files. Published documents remain in platform storage.

A member's own Claude Code in a private chat runs on its owner's computer and works in that chat's container on the session host all the same, so the computer needs neither a container runtime nor a sandbox of its own, and a Windows PC gets the same scratch as any other (`private_chat.relay_targets`). The platform starts the container before the session (`launch.relay_script`); each call the session makes to it goes, with the session's own credential, to the route a session's machine is reached by (`POST /topics/{conversation}/execution/session-{resource}`), which answers a session holding no machine from its scratch, and the backend runs it there with `docker exec` over the session host's device link, whose `execution.run` frame carries the whole answer, however large (`DeviceHub.run`). The route reads which container from where the session runs (`runtime_location["scratch"]`), never from the call, refuses `configure_private` (the container's environment is the platform's to set), and allows a session 5 calls a second with a burst of 30 (`PRIVATE_RELAY_RATE_PER_S`, `PRIVATE_RELAY_RATE_BURST`). The person in each such chat keeps at most 3 of these containers on the session host (`PRIVATE_RELAY_CONTAINERS_PER_MEMBER`), counted against the chat's person and not the agent's owner, so one member talking with another's agent never takes the owner's scratch: a fourth chat's makes the oldest of theirs go (`private.make_room`), and a chat whose container went gets an empty one at its next call. Whether a container went is decided on the session host by asking docker after a call failed, never from what the call printed. A credential of a session no longer placed there (its room archived or reopened, or the session moved) starts nothing. The session holds nothing of the computer (`whole_machine: false`: kept to its own seat there on Linux and macOS), so the per-turn check of a process holding its machine whole never asks about it. Its WebFetch reads pages from the computer, on its owner's network, as it does in a room; the container's commands still leave only through the egress proxy.

The build workflow publishes the executor from `backend/sandbox/Dockerfile.private` as the `private-executor` image, and each deploy pulls the deployed commit's copy and tags it with the local name in its `com.cheese.local-image` label, which is the name `PRIVATE_CHAT_EXECUTOR_IMAGE` selects by default. A deploy that cannot fetch it logs a warning and continues; private chats then fail with a setup error until a later deploy delivers it. Backend authorization governs platform operations.

The container reaches the public internet and the platform endpoint in its `CHEESE_API`, and no other internal address: not the host's own services, the other hosts on its LAN, the deployment's other containers, or a cloud metadata endpoint. Internal means not public by the definition `/fetch` refuses by (`backend/app/domain/fetch/addresses.py`). The container runs on the Docker network `cheese-private-chats`, which is internal (no route out) and carries no address of the host. The one thing it reaches there is the session host's egress proxy, `cheese-private-egress` (`remote_execution/private_egress.py`): one container per host, shared by every private chat, started from the executor image without added capabilities and also attached to the default bridge. It serves HTTP (with `CONNECT`) and SOCKS5 on port 3128, and the container's commands are given `HTTP_PROXY`, `HTTPS_PROXY` and `ALL_PROXY` (`socks5h`) pointing at it; a program that ignores them has no other way out. For each connection the proxy resolves the destination itself, asks DNS over HTTPS (`FETCH_DNS_OVER_HTTPS`) for the real addresses when the host's resolver answers only with fake-IP placeholders (`198.18.0.0/15`), as dev's does, refuses the connection unless every address is public, and connects to an address it checked rather than resolving the name again. The platform's exact `host:port` is the only internal destination it allows. The chat's WebSearch runs at the model's provider and opens no connection from the host. Its WebFetch reads pages from Claude Code on the host, outside the container, so the WebFetch transport preload (`webfetch_transport.cjs`) tunnels every page read through the same proxy with `CONNECT`, at the address the launcher gives it in `CHEESE_WEBFETCH_EGRESS`; the proxy takes the default bridge's gateway, which is the host, as a client. A page read is refused exactly where the container's connection would be. A session started without that preload is not given WebFetch. The launcher creates the network and the proxy when a private chat starts, adopts a running proxy started with the same image and settings, and replaces one that is missing, stopped or configured differently. While the proxy is down, the containers have no network at all. Private chats on one host share the network and can reach each other's containers on it.

The remaining sections describe ordinary work topics and their selected compute providers.

---

## 一、执行环境：沙箱，或者一台人自己的电脑

每位 AI 队友在每个对话里有自己的执行环境（`agent/environment.py`，记在 `agent_environments`）。它是下面两种之一：

| 执行环境 | 是什么 | 谁的机器 |
|---|---|---|
| **沙箱**，规格 `standard` | 平台机器上的一个沙箱，每条会话一个；放在哪台宿主机上由平台调度，多个项目的沙箱共用一台 | 平台的，随时可以销毁重建，按时长计费 |
| **沙箱**，规格 `vm` | 一整台虚拟机做的沙箱，有 sudo，能跑 Docker、要 KVM 的任务和内核模块 | 平台的，会话用完就删，按规格和时长计费 |
| **沙箱**，规格 `team_devices` | 项目所属团队中能提供沙箱的一台设备上的沙箱 | 团队的，不收费 |
| **不进沙箱**（`self_hosted`） | 直接跑在选定的那台人自己的电脑上，看得见整台机器 | 团队的；只有团队管理员能选 |

规格之间是平级的，沙箱从不点名机器：放在哪台由规格说（`machine/environments.py` 的 `device_for_spec`，平台的规格交给 `HostPool.place`）。平台的规格只在这个部署配了云平台的地址和密钥时可选；`vm` 还要运维配了虚拟机的规格（`MICROCLOUD_VM_OFFERING_ID`）。

`vm` 规格的沙箱和别的沙箱走同一条执行通道，区别在落点：`HostPool.place` 不往宿主机上放沙箱，而是为这条会话开一台虚拟机（`CloudHost.whole_machine`），不从预热池领，不放别的会话。它和宿主机一起算进平台的容量上限（`CLOUD_POOL_MAX_HOSTS`）。规格只有一种（`CLOUD_VM_CORES` / `CLOUD_VM_MEMORY_MB` / `CLOUD_VM_DISK_GB`，默认 4 核、8 GB、40 GB），记在虚拟机那一行上，连同为哪个项目开的；按「规格 × 时长」收费时从释放那一处（`services._vm_released`）读。虚拟机在三种时候删：会话换走、房间清理删掉了会话目录、会话闲置 `CLOUD_VM_IDLE_RELEASE_S`（默认 30 分钟，闲置的定义和沙箱相同：房间没在跑任务，会话最后一次工具调用和房间最后一轮结束都在这之前）。闲置释放前先像换环境一样做一次尽力而为的 checkpoint（`machine/cloud_vm.py`），推没推上去都释放；会话下一次要用时再开一台新的，要等几分钟。

These environments decide each session's execution machine. Claude Code runs on the separately recorded central session host, which does not appear as a project execution choice. The two locations are described in `remote-execution.md`.

## 这些机器上有什么工具

工具分三层，落点各不相同：

| | 是什么 | 谁放的 |
|---|---|---|
| **平台必需** | tmux、git、python3、harness 本身 | 机器接入时检查，缺了当场拒绝（`machine/enrollment.py`）。没有它们平台自己就跑不起来 |
| **项目依赖** | 这个仓库要什么 | 项目自己的初始化脚本。工具装进项目共用的前缀，包也落在项目共用的 store 里 |
| **文档工具** | typst、pandoc、uv、一对中文可变字体 | 平台放（`machine/toolchain_dist.py` + `agent/machine_launcher.py`） |

第三层放在机器的 home 下（`$CHEESE_TOOLCHAIN`，即 `~/.cheese/toolchain`），不在房间的
session home 里：**这些属于机器，那台机器上每个房间共用一份**，而且比任何一个房间活得久。
路径里带版本号，所以升级是落在旧的旁边，下次启动才取，没有东西需要卸载。

**它们是能力，不是依赖。** 只回答问题的房间一样都不需要，所以放置是脱离启动脚本跑的，
既不会让一轮失败也不会让它变慢。代价是刚开机的房间可能还取不到——`skills/documents`
因此要求 agent 先确认工具在不在，不在就如实说这台机器现在做不了。

第二层分两半，因为它们的寿命不同。

**工具:每台机器每个项目装一次。** 初始化脚本唯一能写的地方是 `$HOME`，而房间的
HOME 必须各自独立（会话的配置、记录和凭证都在它下面）—— 这两件事凑一起，就是每个房间都
把同一套工具重下一遍的原因。2026-09-17 实测：每房间一份 Node 22 约 254MB、228 个
房间，三小时里看到 5 个房间各下一遍同一个 54MB 的 tarball。

所以**脚本拿一个自己的 HOME**：`~/.cheese/store/<项目>/env`。这是平台给得起的 ——
`HOME` 本来就是项目**不许设**的保留变量（`project/environment.py`），而产品里这个
脚本就叫「安装工具」，写着「工作房间共用这份配置」。

`agent/environment_runner.py` 里那条缝本来就在：`environment` 给 agent、
`script_environment` 给脚本，今天已经用来区分（给脚本剥掉 HTTPS_PROXY）。现在多一条：
**脚本的 HOME 是项目前缀，agent 的 HOME 还是房间自己的。**

凭据和锁也跟着上移，所以 setup 每台机器每个项目只跑一次。两个房间同时启动时，**后到的
那个等**，不是失败 —— 它的 `status.json` 一直是 preparing/setup，界面上就是「正在安装
工具」，这话是真的，只是干活的不是它。拿到锁之后要**再读一次凭据**：等的那个东西很可能
正是它想要的，不再读一遍就是两个房间前后各装一遍，锁白拿了。

`startup`（准备任务代码）保持房间的 HOME：它写进检出，而且同一个项目的两个任务会并发，
共享 HOME 只会让它们在一个谁都没锁的目录里打架。

**包:每个项目一份 store。** uv、pnpm、npm、pip 默认都把自己的 store 放在 HOME 里，所以
不管的话同一个项目每开一个房间就多一份完整的依赖树。启动脚本因此把它们指向
`~/.cheese/store/<项目>/`（`agent/machine_launcher.py`，路径来自
`device_provider.device_store_dir`）——uv 和 pnpm 会从 store 里**硬链接**出来而不是拷贝。

量级不是估的：CI 上实测同一个 venv，从热 store 建出来是 56891 个共享文件加 8MB 独占，
留着不共享则是 1.3G（#1104）；容器时代同样的问题让一个项目的 220 个 worktree 吃掉
236GB。

**按项目分，不按机器分。** 同一个项目的房间本来就共用一个仓库、能读彼此的 checkout，
store 在这条线以内；跨项目则是一条真实存在的线，沙箱里只挂进本项目的 store（§四）。
**硬链接跨不过 bind mount**（`link(2)` → EXDEV，同一个文件系统内也一样，dev 上实测过）：
沙箱里会话目录和 store 是两个挂载点，平台宿主机上还各是一个 project quota，硬链接两样都跨不过；
所以那里 uv 和 pnpm 改用克隆（`UV_LINK_MODE=clone`、`npm_config_package_import_method=clone-or-copy`），
在宿主机的 XFS 数据盘上共享 store 的块，别处退回复制。
隔离和去重不是同一个开关。

**存量房间会在下一次启动时回收掉自己那份死缓存。** 重定向之后，房间 HOME 里原来那几份
就没有任何东西再读了，而房间是不会自己消失的（今天没有东西回收闲置房间）。所以做重定向
的那次启动同时把它们删掉，脱离启动脚本跑。回收多少不是一回事（2026-09-17 实测）：

| | 总计 | 真正回收 |
|---|---|---|
| `~/.npm/_cacache` | 792MiB | **100%** |
| `~/.cache/pip` | 240MiB | **100%** |
| `~/.cache/uv` | 1.5GiB | 12% |
| pnpm store | 3.0GiB | 2% |

前两个是下载缓存，没有东西链接它们，每个字节都能拿回来。uv 和 pnpm 的是内容寻址 store，
安装是从里面**硬链接**出去的——98% 的字节同时在留下来的 `.venv`/`node_modules` 里，删了
只是把 link count 减一，不释放空间。照删，因为剩下那部分是真的、而且没有风险；但也不是
免费的：那个房间下次安装要把共享 store 里还没有的东西重新解析、重新下载。每个房间一次。

**已经装好的树不会因此变小。** 要让它变共享得删掉重装，而我们不知道某个项目的初始化脚本
装了什么、装在哪；而且就算删掉 `initialized.json` 让 setup 重跑，`uv sync` 面对一个已经
满足的 venv 也不会重新链接。所以存量房间的树留到房间退休为止。**也因此，存量房间不会给
store 播种**——store 是被下一个新房间填起来的。

`store/<项目>/uv-python` 是这里唯一不能当缓存清的东西：它不是缓存，是 venv **指向**的
解释器。清掉 `uv-cache` 只是下次重下；清掉 `uv-python` 会让这个项目所有 venv 指空，
直到某次 `uv run` 把它们重建出来。房间 HOME 里的 `.local/share/uv` 同理，所以上面那个
清理**不碰它**。

二进制按 digest 钉死在 `toolchain_dist` 里，而不是取上游的校验和：typst 和 pandoc
根本不发校验和（2026-09-16 实测），而钉在仓库里的 digest 还多一道 PR review，
同一个 tag 被重新打包会验不过。

字体是 `TYPST_FONT_PATHS` 指过去的，没有设 `TYPST_IGNORE_SYSTEM_FONTS`——我们的字体
本来就排在系统字体前面，屏蔽掉只会白白拿走用户自己装的字。缺中文字体的失败是静默的：
typst 退出码 0、PDF 大小正常、每个中文字是空心方框。

## 二、没人选过时用哪个

一位队友第一次要手时，平台按 任务的默认（`tasks.default_environment`）→ 房间的默认（`topics.default_environment`）→ 项目的默认（`settings.execution_environment`）→ 标准沙箱 取一份，写成它自己的（`agent/environment.py` 的 `environment_of`）。之后默认再改，已经有环境的队友一个也不动。

能选的规格就是 `GET /topics/{id}/environment` 的 `specs`（`environments.offered_specs`）：配了云平台的部署有 `standard`，配了虚拟机规格的还有 `vm`，项目所属团队有能提供沙箱的电脑时，列出一个 `team_devices`。每一种都带一句它是什么、怎么收费（`description`），项目设置里选默认环境时就写在那一项旁边。平台的两种写的是每小时多少点，数取自计费本身用的价格（`usage.compute.hourly_price`，即 `CLOUD_SANDBOX_CREDITS_PER_HOUR`，和 `CLOUD_VM_CREDITS_PER_HOUR` 里配置的虚拟机创建规格 `cloud_vm_cores` / `cloud_vm_memory_mb`），虚拟机还写出它的核数和内存；没定价的规格照实说它暂时无法启动。

## 三、放不下的时候

**一个沙箱没地方放时，这次工具调用得到一句明确的话，对话和平台工具照常。** 平台的规格在没配云平台的部署上放不下，会说这个部署没有平台的机器、可以换一种规格；团队设备都不在线或都给不了沙箱时，说这个规格的电脑现在用不了。不会悄悄换到别的规格上。

配了云平台时，一条会话第一次要动手，平台把它的沙箱放到池里一台还有空位的宿主机上；都满了就从预热池领一台，预热池也空了才现开一台，这时房间里先收到「正在准备沙箱」，就绪后工具调用自动接着跑。池子到了平台的容量上限时，这条会话被告知云端资源紧张、稍后再试。项目的额度用完时，平台的规格拒绝，并说额度用完了。`vm` 规格每条会话第一次要动手时都现开一台，房间里收到的是「正在准备虚拟机沙箱」；虚拟机不休眠，会话闲置后推送、释放，下次要用再开一台。

## 四、沙箱里看得见什么

沙箱里的执行器只写得到自己的会话目录和本项目的包缓存，看不到别的会话、别的项目和机器主人自己的文件（自托管设备上主人用户目录里装的工具也在其中）。平台的机器上，沙箱连得上公网，连不上内网、机器本身和别的沙箱，内存、CPU、进程数有上限；人自己的电脑上，沙箱和机器共用网络、不设上限。Linux 上要有 bubblewrap 和非特权用户命名空间，缺了的话安装程序在动会话之前就拒绝，那台电脑之后不再放沙箱，这一次换到同一个规格的另一台去。

macOS 的沙箱是系统自带的 `sandbox-exec`（`bootstrap.seatbelt_profile`）：规则跟着命令行传进去，不落在会话能改的文件里。它没有 pid 命名空间，所以信号只能发给同一个沙箱里的进程，Unix socket 只能连会话自己的目录，LaunchServices 和剪贴板也不给用，这几样都会替沙箱在外面办事。停房间时，会话的进程一起结束，用 `setsid` 脱离、被 launchd 收养的也在内：认它们靠的是每个进程甩不掉的 Seatbelt 规则——在沙箱里、能写这个会话的目录、不能写装着各会话目录的那一层（`environment_runner.end_seatbelt`，系统的 `sandbox_check`）。Windows 没有沙箱：Windows 设备上不放沙箱，只能不进沙箱地用。沙箱怎么搭见 `docs/remote-execution.md`。

不进沙箱的会话看得见整台机器：能操作上面的服务、进得去别的会话的目录。只有设备所属团队的管理员以人的身份登录时能选（`PUT /topics/{id}/sessions/{session}/environment`），会话凭据选不了。

`vm` 规格的虚拟机就是这条会话自己的，执行器不再套沙箱，有 sudo 和 Docker（`session_work._sandboxed`），那台机器上没有别的会话。沙箱的网络规则不在那里，虚拟机里有 root 的人可以改掉机器内的任何规则，所以虚拟机连得到哪里由云平台那一侧限制。MicroCloud 把新开的虚拟机和它所在的私网隔开：MicroCloud 的接口和控制台、私网里部署的服务器、Proxmox 的内网地址和别的虚拟机都连不上，公网、DNS、apt 照常，平台经 SSH 反向转发连接器的那条路也照常。Proxmox 的公网地址也连不上它的 8006 和 22 端口：直连由虚拟机的防火墙挡住，按域名经实验室路由器的那条路由路由器的规则挡住。这一档默认不开（`MICROCLOUD_VM_OFFERING_ID` 为 0），由部署配置打开。

## 五、能从这些机器上拿回来什么

**给人看结果：`cheese show <文件>` 点名一个网页或 SVG。** 平台读那个文件、渲染进预览面板。这条路跟机器无关——文件在工作树里，工作树在哪台机器上都一样。

**看跑起来的应用：`cheese serve <端口>`。** 芝士把 dev server 起在那台机器的 `127.0.0.1` 上，报一个端口，房间的预览面板里就能直接用它——HTTP 和 WebSocket（dev server 的热更新）都走。

这条路和上面两条一样，**没有一条网络路径是通往机器的**。平台仍然打不进去，是那台机器多拨出来一条 WebSocket，浏览器的请求在这条连接上分流回去（`agent/preview_tunnel.py` 是机器那一半，`agent/preview_hub.py` 是平台这一半）。

三件事把它的边界钉死：

- **地址永远不在线上。** 机器那半只拨一个地方：`cheese serve` 在**那台机器的磁盘上**写下的那个端口。平台发下去的帧里根本没有主机字段，所以平台就算被攻陷也没法让一台笔记本去扫别的端口。
- **不是连接器那条链路。** 连接器那条是一轮活的命脉（提示词、控制、会话记录），两端都用一把锁串行发帧；dev server 的静态资源和热更新排在 prompt 前面就是活活拖死一轮。同一条网络路径、同一个网关、同样是拨出——但另一条连接，另一个失效域。
- **能看的人，本来就能让芝士在那台机器上跑命令。** 预览的门槛是频道所在项目的成员/所有者，这些人在房间里说一句话，芝士就在那台机器上执行，所以「读一个 loopback 端口」不是一道新增的权限，是已有边界里面的一件小事。反过来，页面本身是芝士写的，所以 iframe 拿不到任何凭证：不带 `?token=`（那是页面自己的 JS 读得到的），只有一个按路径限定的 HttpOnly cookie，且 sandbox 不给 `allow-same-origin`。

**一位队友一条通道。** 一个房间可以坐几位队友，每位在自己的工作树里起自己的 dev server、拨自己的一条通道（按凭据里的房间和队友两项认）；房间的预览跟着登记它的那位队友走。同一位队友换了机器或重开，签发更晚的那份凭据接管，旧的那条被告知原因后退出，不再重拨。

要给人看一个**静止**的结果，仍然是 `cheese show` 更省事——它连机器在不在线都不关心。

## 六、已定但还没做完的

**芝士自己提交、推送；PR 由平台开。** 平台不再替它写工作树。任务分支推上第一个提交后，平台开出这条任务的 draft PR（`review/pr_publish.py`），芝士用 `cheese_card(action=ready)` 把它标成可评审、用 `cheese_card(action=request)` 交给人验收；它自己开 PR 的命令（`gh pr create` 一类）在三个骨架里都被拒（`agent/pr_creation.py`）。详见[退掉 jj 的历史设计](https://github.com/SageSeekerSociety/cheese/blob/b47ad9850/docs/plans/2026-08-27-retire-jj-design.md)。

## 七、归档退掉什么

Open rooms retain their agent sessions and environments, including while idle or
after accepting a delivery. Archival is an authenticated owner/admin action.
It records a cleanup deadline using `TOPIC_ARCHIVE_CLEANUP_DELAY_S` (default
300 seconds). Deployment and later configuration changes do not move that deadline.

The host's `cheese-room-cleanup.timer` triggers a check every minute. Startup and
device reconnect also retry due operations. Each operation records its resource
generation, directories, progress and failure reason in PostgreSQL. It inventories
both device storage roots in one visit. Unknown historical directories are retained;
absence from the database never grants deletion permission.

Cleanup first requests a graceful agent exit and verifies that no process holds the
resource open. Stop commands share a device lock and durable completion receipt,
including subprocesses that could outlive a timed-out caller. Unpublished source keeps
cleanup pending. The platform does not create a
separate backup of dirty working trees or unpushed commits.

The CLI's own transcript files are kept permanently in the private bucket,
beside what the runner journaled (`session_records`, see
[原始记录](manual/dev/session-records.md)). A room's raw
`.claude/projects/**/*.jsonl` files, subagent files included, are in its home on
each machine its sessions ran on: the central session host, and the machine
holding a member's own subscription. There each seat keeps its own in its config
directory, and the room's directory holds those written before seats kept their
own. A seat takes up the conversation it goes on
with from there, claimed for its agent where no session's sandbox can write, as
a copy that leaves the room's directory every file it had: the release before
archives the room's directory alone, and still finds them after a rollback.
No room's command reads the room's directory: the room's sandbox hides it as it
hides the seats (`confinement.ROOM_TRANSCRIPTS`).
Once a conversation is taken up, nothing written to the room's directory of it
afterwards reaches a seat. Another agent under the same seat takes nothing of
it, and a runner resumes the conversation its journal names only for the agent
it last ran for.
A seat also brings in the conversation from a seat the same agent was launched
under before, when that one holds it further on, whole or not at all. Only what
a seat lacks comes in: lines its transcript already holds and files it already
has are left out (`runner.adopt_room_transcripts`). Codex's and pi's session files are under the
resource's harness state (`~/.cheese/harness/<project>/<resource>/`). Removing the
resource on each machine, whether or not the room has a home there, first
compresses them into `~/.cheese/home/.transcripts/<project>/<room>/<resource>.tar.gz`
on that machine, beside the rooms' homes and in none of them, where no room's
session can open it (each is left only its own room's home there). It is then
sent to
`transcripts/rooms/<project>/<room>/<resource>/<machine>.tar.gz` in the private
bucket, one object per machine. Every machine a session of the generation was
placed on counts, the ones it moved away from included (`agent_session_machines`):
the cleanup waits for one that is offline, and passes over one whose record is
gone; the migration that added the table recorded where each session was then.
The machine's archive is deleted 30 days later
(`TRANSCRIPT_RETENTION` in `room_cleanup/retire.py`), and only once the bucket is
found to hold it as sent; a machine whose record is gone by then is not asked.
A machine whose record is gone before the bucket holds its archive can never
send it: the next sweep ends that machine's retention, the archive lost with the
machine, and logs a warning.

Before cleanup takes ownership of deletion, unarchive cancels it and reuses the
room's resources. If a stop or worktree move has an unresolved outcome, unarchive reports
that it must finish confirmation first. Once deletion is claimed, reopening allocates
a new resource UUID and drops only obsolete session-resume pointers. Published Git
branches, platform memory, room messages and task records remain. Old cleanup commands
keep their original UUID and parked backend worktree path; they cannot target the
replacement. On a cloud host, cleanup removes the room's directories. The host
itself is the pool's, and the pool releases it once no sandbox is left on it.
A session's whole cloud VM is released by the next pool sweep once cleanup has removed
its directory.
Reopening restores no transcripts: the new generation starts new sessions, and a
retained archive of the old one still expires on schedule.

`GET /topics/{id}/cleanup` reports the deadline, stage, progress and pending reason.
Installation and storage configuration are described in
[`deploy/README-room-cleanup.md`](../deploy/README-room-cleanup.md).

---

## 相关

- `backend/app/domain/agent/compute.py` — 两条路的装配与默认值
- `backend/app/domain/machine/toolchain_dist.py` — 文档工具钉在哪个版本、哪个 digest
- `backend/app/domain/agent/machine_launcher.py` — 把它们放到机器上的那一段
- `backend/app/domain/agent/preview_tunnel.py` — 运行环境预览：机器那一半（发到机器上跑的那份）
- `backend/app/api/routes/app_preview.py` — 运行环境预览：平台这一半，机器的那端在这里
- `backend/app/api/preview_relay.py` — 运行环境预览：平台这一半，浏览器的另一端和两端共用的 hub
- `backend/app/domain/machine/environments.py` — 能选的规格（`offered_specs`），以及没人选过时用哪个
- `backend/app/domain/device/supply.py` — 可见性两档与「哪档真能跑」
- `docs/device-self-hosting.md` — 自托管设备那条路的完整说明
