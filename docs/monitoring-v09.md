# PlayMatch v0.9 P4.1 内部监控

API 提供两个只读端点。它们使用现有数据库连接，不提交推荐，不执行迁移，不访问供应商。响应均带有 `Cache-Control: no-store`。这两个路径位于 FastAPI 根目录，未加入公开 OpenAPI 和 Next.js 的 `/api` 路径。端点自身不做身份认证，请保持 API 端口仅在内部网络可达。使用独立反向代理时也要阻止外部访问。

## 从容器内部检查

在项目根目录运行以下命令。在生产部署中，请给 `docker compose` 补上启动时使用的同一组项目名称、配置文件和环境文件参数。

```bash
docker compose exec -T api python - <<'PY'
import httpx

with httpx.Client(base_url="http://127.0.0.1:8000", trust_env=False, timeout=5) as client:
    for path in ("/health", "/readyz", "/metrics"):
        response = client.get(path)
        print(path, response.status_code, response.text)
PY
```

- `GET /health` 继续返回版本和目录总数。Compose 的 API 健康检查保留此路径。独立推荐 worker 等待 API 健康才启动，若把这项检查改成 `/readyz`，双方会互相等待。
- `GET /readyz` 在四项检查全部通过时返回 HTTP 200 和 `status="ready"`，否则返回 HTTP 503 和 `status="not_ready"`。响应只含状态和四个布尔值。当前置条件失败时，无法判断的后续项也为 `false`。
- `GET /metrics` 返回 HTTP 200 和 Prometheus 文本格式 0.0.4。数据库不可用时也保留可判断的状态，便于区分数据库故障和抓取进程失联。

| 就绪字段 | 通过条件 |
| --- | --- |
| `database` | 能查询数据库当前时间 |
| `schema` | 当前迁移版本为 `0013`，队列锁、目录锁和检索版本单例存在，探针所需的表可读 |
| `catalog` | 至少一条游戏资料未屏蔽，且没有过期 |
| `worker` | 外部模式至少一个常驻推荐进程有有效心跳，内嵌模式至少一个本地执行线程存活且执行器未停止 |

数据库时钟、单例和读查询检查无法证明所有表结构、写权限或所有上游服务可用。worker 可以正在忙碌。判断是否有处理能力时，请结合队列积压和最老等待时间。

## 心跳与升级

升级前备份数据库，停旧 API 和 worker。让新 API 完成 `0013` 迁移，再启动配套的新 worker。当前资料审核工具也要求 `0013`。降级前先停止新版本进程。降至 `0012` 会移除邮箱验证状态与验证码，再降至 `0011` 会移除心跳表及索引，保留推荐任务和游戏目录。重新升级后需重新启动常驻进程。

`RUN_EXECUTION_MODE=external` 时，每个常驻推荐 worker 使用随机进程键，在成功轮询队列后，或监督仍持有租约的子任务时，向共享数据库表 `recommendation_worker_heartbeats` 写入数据库时间。写入间隔至少 5 秒，空闲轮询不会每次都写心跳。通过数据库时钟判断最近 30 秒内的心跳，排除未来时间。

- 正常停止时，进程注销自己的记录。若进程突然终止或被暂停，旧记录最多还会被计为活跃 30 秒。后续成功的心跳会清除过期记录。全部进程都停止时，过期记录即使仍在表中，也不会计入活跃数。
- `python -m playmatch.worker --once` 不登记心跳，不改变常驻进程的健康标记。`--health` 仅检查当前容器的本地文件更新时间。共享队列是否有活跃推荐进程应看 API 的 `/readyz`。
- 还原包含心跳数据的外部备份时，先核对数据库时间。在启动新 worker 之前，等待旧记录超过 30 秒的有效期，确认 `worker=false`，然后启动新 worker 并复查。
- `RUN_EXECUTION_MODE=embedded` 只统计本地执行器线程。独立的 Steam 目录、资料补全、通知消费者都不计入推荐 worker 数。

## 指标与排查

所有样本都是无标签的 gauge。没有按用户、任务、请求内容、进程、游戏、凭证、主机或异常消息细分的指标。数据库或迁移检查失败时，仅输出前三项，避免将未知队列误报为空。

| 指标 | 含义 |
| --- | --- |
| `playmatch_ready` | 与就绪检查对应的 0 或 1 |
| `playmatch_database_up` | 数据库时间查询成功为 1 |
| `playmatch_schema_ready` | 迁移与探针查询通过为 1 |
| `playmatch_catalog_eligible` | 未屏蔽且未过期的游戏数 |
| `playmatch_workers_active` | 活跃推荐进程数或内嵌执行线程数 |
| `playmatch_runs_queued` | 当前排队任务数，包括等待重试的任务 |
| `playmatch_runs_running` | 当前记录为运行中的任务数，可能包含等待回收的过期租约 |
| `playmatch_runs_failed` | 数据库中保留的失败任务数，清理历史记录后可下降 |
| `playmatch_queue_oldest_seconds` | 最老排队任务从首次提交到现在的秒数，含重试前的时间。没有排队任务时为 0，无法解析最早时间时省略 |

可从同一容器网络的 Prometheus 用以下配置抓取。部署方需要自行运行采集器并配置告警投递。目录和失败记录计数需要按数据库实际规模评估开销。

```yaml
scrape_configs:
  - job_name: playmatch
    scrape_interval: 15s
    scrape_timeout: 5s
    static_configs:
      - targets: ["api:8000"]
```

先检查 `up{job="playmatch"}` 是否为 1，再检查 `playmatch_ready`。若数据库和迁移通过而 `playmatch_workers_active` 持续为 0，请检查独立进程日志、共享数据库配置及队列读取权限。若活跃数正常但等待时间逼近部署的 `RUN_TIMEOUT_SECONDS`，请检查处理时长、重试和容量。失联时没有样本，请同时对抓取失败配置告警。

## 离线回归测试

```bash
uv run --frozen --extra dev pytest -q services/api/tests/test_operations.py
```

默认使用独立临时 SQLite。也可将 `METADATA_REVIEW_TEST_DATABASE_URL` 设为专用、可丢弃的 PostgreSQL 测试库，并显式设置 `PLAYMATCH_ALLOW_DISPOSABLE_DB=yes`。测试夹具为每个用例建立和删除独立 schema，包含真实常驻进程的注册及退出，以及 `0013 → 0011 → 0013` 升降级检查。请勿指向运行库。
