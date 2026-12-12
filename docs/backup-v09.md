# 单机 PostgreSQL 备份与恢复

[`scripts/backup_postgres.py`](../scripts/backup_postgres.py) 支持 Linux 宿主机、Python 3.11 及以上和仓库所用的 PostgreSQL 17 Alpine 容器。它只需要 Python 标准库与 Docker CLI。普通备份针对单个 PlayMatch 数据库，可在源库继续服务时执行。恢复命令总是新建数据库，不会删除数据库、覆盖旧库、运行应用迁移或切换流量。

## 适用范围与隐私

- 支持 Alembic 0011、0012、0013。备份期间请暂停迁移和其他 DDL。并发普通写入遵循 `pg_dump` 的一致性快照，快照之后的变更不会进入备份。计划切换时先暂停写入并确认最后的恢复点。
- 备份采用 PostgreSQL 自定义归档。按 Compose 单角色部署恢复为 `playmatch`，不复制对象所有者和授权。集群角色、密码配置、证书、环境文件、外部模型和镜像需要另行保管。从 0012 起，`recommendation_worker_heartbeats` 仅备份表结构。0013 同样排除临时 `account_challenges` 行，恢复后须重新申请验证码。账户表中的邮箱验证状态随库恢复。
- **归档包含查询、推荐结果、用户资料、密码哈希、会话记录等敏感数据。** 归档未加密。只使用受管的加密本地存储，限制 Docker 权限，在代码仓库外保存，禁止提交、上传到 CI、附在工单中或公开日志。另行安排受控的加密异地副本和保留策略。
- 工具经 `docker exec -i` 调用容器自带的 `pg_dump`、`pg_restore` 和 `psql`，以 `playmatch` 角色连接容器内 `/var/run/postgresql` 的 5432 端口。恢复需要建库权限。若自定义本地认证要求额外凭据，命令会失败，请按当地凭据管理流程处理。不要把密码或连接 URL 传给脚本。

## 创建备份

从仓库根目录运行 Bash。下面以已部署的生产叠加配置为例，请按实际项目选择正在使用的 Compose 文件、环境文件和项目名。默认开发环境可将数组改为 `dc=(docker compose)`。若只有 Docker CLI，可直接指定已确认归属的 PostgreSQL 容器完整 ID。核对 Docker 上下文和源库，避免误选其他实例。

```bash
set -eu
umask 077
dc=(docker compose --env-file /etc/playmatch/production.env -f compose.yaml -f compose.production.yaml)
db_container=$("${dc[@]}" ps -q db)
test -n "$db_container"
source_db=playmatch
private_root=/srv/playmatch-private/backups
mkdir -p -m 700 "$private_root"
export TMPDIR="$private_root"
bundle="$private_root/$(date -u +%Y%m%dT%H%M%SZ)"
python3 scripts/backup_postgres.py backup \
  --container "$db_container" --database "$source_db" --directory "$bundle"
```

如果先前已切换数据库，务必把 `source_db` 设置为应用实际连接的库名。脚本不会从 Compose 环境文件读取 `PLAYMATCH_DB_NAME`。支持 `playmatch` 和以 `playmatch_` 开头的库名，后缀以小写字母或数字开头，只含小写字母、数字、下划线，完整名称至多 63 个字符。

脚本独占创建最后一级目录，模式为 `0700`。父目录必须已存在。归档 `playmatch-backup.dump` 完成后会用 `pg_restore` 解码并丢弃输出，再次核对迁移号，最后写入 `playmatch-backup.json`。两个文件均为 `0600`。清单包含源库、UTC 开始时间、版本、排除项、归档长度与 SHA-256。

**单独保存成功输出的 `manifest_sha256`**，将其连同备份时间和位置记入独立、受保护的运维记录。没有成功回执的目录应隔离，重试时使用新目录。每个 Docker 子命令的宿主机等待上限为一小时。脚本返回 0 表示当前步骤成功，1 表示操作失败，2 表示命令参数有误。

## 验证并恢复至新库

只恢复经过授权、来源可信的备份。归档可以包含可执行 SQL。摘要能发现文件变化，无法认证提供者。请从独立记录取回原摘要，切勿直接从待检清单重新计算后作为信任依据。文件移动后，核对目录与文件均由当前操作账号持有，权限与创建时一致。不要使用符号链接或多重硬链接。

```bash
read -r -p '输入原备份回执中的 manifest_sha256 ' digest
python3 scripts/backup_postgres.py verify \
  --directory "$bundle" --manifest-sha256 "$digest"

new_db="playmatch_restore_$(date -u +%Y%m%d_%H%M%S)"
python3 scripts/backup_postgres.py restore \
  --container "$db_container" --directory "$bundle" \
  --manifest-sha256 "$digest" --target "$new_db"
```

- `verify` 完全离线，核对清单、归档头、字节数和摘要。它不执行 SQL。恢复时会再次校验，在私有临时文件里保留已核对的字节。请确保 `TMPDIR` 位于受保护的文件系统，有至少一份归档的额外空间，并为 PostgreSQL 数据、索引与 WAL 留足磁盘。
- 目标名必须以 `playmatch_restore_` 开头，后缀及长度要求与源库相同。目标和源库必须不同。命令通过维护库 `postgres` 从 `template0` 创建全新目标。重名、权限不足或创建失败都会立即退出，已有空库同样不会被使用。
- 恢复使用 `pg_restore --single-transaction --exit-on-error`。SQL 失败会回滚该恢复事务，先前创建的目标库仍保留。提交后核对迁移号和关键表，0012 及以上还会确认推荐 worker 心跳表为空，0013 额外确认验证码表为空。遇到超时、连接中断或后置检查失败，目标库可能已经提交。隔离目标库并调查，禁止接入应用，重试时换新库名。

## 人工切换与回退

1. 先在隔离环境核对恢复点、目录、账号与已完成任务等抽样记录，评估备份后写入的丢失风险。保留源库和原部署配置。阻止新流量，停止原 API、推荐 worker、可选同步与补全服务，避免新旧进程同时消费任务。
2. 核对恢复后的会话与访问权限。备份后撤销的会话或修改的密码可能恢复旧状态。按实际事件决定是否需要使会话失效和轮换凭据。复核未完成任务、租约、提醒与待发通知，过期任务可能失败，未完成的读取可能重复执行。审核目标标识也会随库复制，请重新确认每次操作的连接目标。
3. 生产叠加配置使用 `PLAYMATCH_DB_NAME` 指定应用库。将其显式设置为已验证的目标名，执行[生产预检](operations-v09.md)，独立传入 `--expected-database` 和目标库名并按部署流程重建应用容器。仅修改 `POSTGRES_DB` 无法切换已有数据卷中的应用连接。先启动 API 完成所需迁移，再启动工作进程。恢复 0011 或 0012 时由新版 API 升级到 0013。
4. 确认新 worker 在目标库持续写入心跳，检查内部 `/readyz` 并验证一次合成推荐的持久化、结果和事件。若使用其他方式复制了历史心跳，停止旧进程后等待超过 30 秒再核对。恢复流量前确认所有写入端使用相同目标，并更新后续备份的源库名。
5. 如需回退，先重新停止写入，核对新旧库间的差异，明确切换后新增数据的处理方式，再按原配置切回保留的源库。脚本不会自动合并数据或回退。

## 仅限一次性合成环境的演练

CI 运行 [HTTPS 整栈演练](operations-v09.md)，在临时环境中完成备份、比对及应用切换。要单独检验归档，可在一次性 Compose 项目中启动持续运行的外部 worker。先运行 `scripts/smoke_worker.py` 得到持久化的已完成合成任务，然后从宿主机执行演练。不要在真实用户库上运行 `drill`。

```bash
docker compose exec -T api python scripts/smoke_worker.py
python3 scripts/backup_postgres.py drill --container "$(docker compose ps -q db)" --disposable
```

演练要求源库有游戏、带非空结果和 `done` 事件的已完成任务，0012 及以上还要求有源 worker 心跳。它用随机新库做一次完整恢复，并对比源库备份前后及恢复库中的 `games`、`runs`、`run_events` 内容摘要。演练期间请避免改动这三张表。比对不输出数据或行摘要，临时归档在正常退出时清理。新库保留在测试实例中，由一次性测试环境统一回收。

演练通过仅表示这次备份恢复和上述比对成功。生产恢复时间、可接受数据丢失范围、异地恢复和可用性需要在实际部署环境另行验证。
