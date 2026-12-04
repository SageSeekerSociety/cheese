---
title: 数据存在哪
kind: 参考
summary: 每一类数据的位置、谁写、怎么备份。
covers:
  - deploy/db-backup.sh
  - deploy/gateway-db-backup.sh
  - deploy/r2-upload.py
  - deploy/r2-sync-uploads.py
  - deploy/systemd/
  - deploy/README-backup.md
---

# 数据存在哪 {#data}

每一类数据的位置、谁写、怎么备份。

> 讲：数据的位置和备份。不讲：数据库表结构。

## 位置 {#where}

| 数据 | 位置 | 说明 |
|---|---|---|
| 记录、事件、权限 | Postgres | dev 的数据库在单独的主机上，`okcheese.com`、`okcheese.cn`、`cheese.ruc.edu.cn` 都读写它；etrip 在容器里 |
| 上传文件（题目 PDF、附件、头像） | 主机目录，挂到主 API 的 `/data/uploads`（`UPLOADS_HOST_PATH`） | 不在镜像里，发版不动 |
| 会话文件、附件、迁移用的源仓库 | 主机目录，挂到 `/app/.workspaces`（`WORKSPACES_HOST_PATH`） | 活跃的代码仓库在代码托管上，不在这里 |
| 项目网站的发布快照 | 工作区卷里的 `.sites/<项目 id>/<发布记录 id>` | 备份工作区卷时一起带上 |
| 代码 | 项目绑定的代码托管：平台自带的 Forgejo 或 GitHub | 采纳即合并到那里 |
| 缓存 | Valkey | 丢了可以重建 |
| 模型网关的账 | LiteLLM 自己的数据库（`litellm-db`） | 与平台数据库分开，网关升级碰不到平台数据 |

这些目录都在主机上挂载进容器，所以发版替换容器不会动数据（`deploy/compose/docker-compose.base.yml`）。

## 备份 {#backup}

脚本在 `deploy/`，由主机上的 systemd 定时器执行（`deploy/systemd/`）：

| 什么 | 脚本 | 频率 |
|---|---|---|
| 数据库转储（`pg_dump -Fc`，校验后保留 30 天；`~/ops/backup.env` 设了 `CHEESE_BACKUP_HOURLY_DAYS` 的盒子（dev 设 7）按 `r2-prune-dumps.py` 分层：这几天内每小时一份，之后每天一份到 30 天，多出来的本地那份只在 R2 副本大小核对上之后才删；超过 30 天的直接删） | `db-backup.sh` | 每小时整点 |
| 转储的异地副本（Cloudflare R2） | `r2-upload.py` | 每次转储校验通过后 |
| 上传文件增量镜像到 R2（远端不删） | `r2-sync-uploads.py` | 每小时 :30 |
| 会话记录归档镜像到 R2 | 同一个脚本，`UPLOADS_PREFIX=transcripts` | 每小时 :45 |
| etrip 的两个数据库与上传卷 | `etrip-backup.sh` | 每小时 :15 |
| 模型网关的数据库（`pg_dump -Fc`，校验后本机留最新 28 份，传 R2 `db/`、30 天后过期；由 `.github/workflows/gateway-db-backup.yml` 跑，不是 systemd 定时器；恢复见[模型网关](/dev/gateway#backup)） | `gateway-db-backup.sh` | 每 6 小时（UTC :23） |

会话记录归档那一行是在**保留历史**：现在已经没有新归档写进那个目录，它不再增长。归档房间的 CLI 记录现在由房间清理直接传进私有桶 `transcripts/rooms/`、核对后永久保留（见[资源回收与磁盘](/dev/cleanup#transcripts)）；runner 记下的原始记录封存在同一个私有桶的 `session-records/` 下，也永久保留（见[原始记录](/dev/session-records)）。这两份不经过上面的定时器。

后端写进私有桶的对象里，由桶的生命周期规则删除的只有 `restore/` 下的；保留 30 天的房间文件（`kept-room-files/`）等由后端自己的定时任务删除，不靠桶规则。同一席位换电脑接着原对话时，后端把从记录重建的对话放在 `restore/` 下等 runner 下载，会话启动后就删掉（`agent.session_restore`）；桶的生命周期规则 `restore-expire-1d` 删掉上传满一天还在的对象，清掉后端在上传和删除之间退出时留下的那一份。这个私有桶是 `cheese-db-backups`，和数据库异地备份是同一个桶（见 `deploy/README-backup.md`）；它属于 dev 主机上的那一个部署，`okcheese.com`、`okcheese.cn` 和 `cheese.ruc.edu.cn` 都由这个部署服务（后两个是 `FRONTEND_ALIASES` 里的别名），所以这条规则管到所有入口。

## 检查备份真的能用 {#verify}

- `.github/workflows/backup-freshness.yml`：每天检查，最近一次备份超过 26 小时就报警。
- `.github/workflows/backup-restore-test.yml`：每周一把最新的转储恢复进一个临时 Postgres 并做抽查，恢复失败就报警。

从 R2 恢复上传文件和数据库的命令见 `deploy/README-backup.md`。
