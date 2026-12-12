# PlayMatch v0.9 P4.1 单机部署验收

2026 年 12 月 12 日，[P3 草稿 PR #23](https://github.com/volcano-code/PlayMatch/pull/23) 的 `7062820092f7d549fab540e978e3a54e2d8dc736` 为本轮基线。分支 `feat/v09-operations-p4-20261212` 上的[源码 073552f](https://github.com/volcano-code/PlayMatch/commit/073552f41e57105f8da3bcdd4088fc2b90ea9ac3)包含实现、测试、迁移、配置和操作说明。此记录另行提交。[GitHub Actions](https://github.com/volcano-code/PlayMatch/actions/workflows/ci.yml?query=branch%3Afeat%2Fv09-operations-p4-20261212) 对分支及草稿 PR 独立复验。

## 验证环境和范围

- Linux 本机使用 Python 3.13.5、Node.js 24.13.1、npm 11.14.1、Docker Engine 29.1.3 与 Compose 2.40.3。API 容器使用 Python 3.12。测试目录、临时证书、备份和合成登录会话不入库。
- Web 依赖从 Next.js 16.4.2 更新到 [16.4.5](https://github.com/vercel/next.js/releases/tag/v16.4.5)。本次 `npm audit` 从 1 个中等风险依赖降至 0，生产构建通过。该结果只覆盖本次 npm 锁文件和查询时的公告，不涵盖主机与镜像。
- [生产配置](operations-v09.md)在随机项目、回环端口、一次性受信证书、合成账户、默认目录和独立 PostgreSQL 17 卷上运行。未接入第三方模型、公开域名或真实用户库。

| 检查 | 本地结果 |
| --- | --- |
| Ruff 与格式 | 通过 |
| OpenAPI | 与已提交契约一致，28 条公开路径 |
| Python | 945 项通过，含 59 项预检、48 项归档和 13 项监控测试 |
| 内部监控、语义候选、资料审核子集 | SQLite 与独立 PostgreSQL 17 各 77 项通过，与全量用例有重叠 |
| Web | 干净安装、类型、Prettier、生产构建通过，单元测试 34 项通过 |
| 浏览器 | 本机 Chrome 运行生产构建，33 项通过 |
| Compose | 基础配置解析通过，生产叠加配置完成下述全流程 |

## 整栈结果

1. 预检解析包含可选服务的完整配置，校验端口、来源、数据库设置和证书。HTTPS 首页返回 HSTS，错误 Host 收到 421，跨站写入收到 403。注册返回 Secure、HttpOnly、SameSite=Lax 会话并通过登录检查。外部请求 `/health`、`/readyz` 和 `/metrics` 均收到 404。
2. 先确认内部就绪。暂停唯一 worker 32 秒，接收一条合成推荐。`/health` 返回 200，`/readyz` 返回 503，仅 worker 检查失败。指标显示活跃进程 0、排队任务 1。收到 SSE 进度后才恢复 worker，同一连接随后收到完成事件。任务成功且有结果，就绪恢复为 200，队列清空。
3. [备份工具](backup-v09.md)对带心跳和已完成任务的库进行备份，用原清单摘要校验后恢复到新库。源库备份前后和目标库的游戏、推荐、事件摘要相同，目标库心跳表为空。另在独立 PostgreSQL 17.12 容器核验 0011 兼容恢复、拒绝重复目标和损坏归档、恢复事务失败回滚。
4. 仅在临时项目内停止应用，使用 `PLAYMATCH_DB_NAME` 和独立预期库名重新预检并启动。恢复库产生新心跳，就绪恢复，原会话可用，读回的推荐结果相同，事件重放包含完成事件。退出时回收临时项目和数据卷。

## 复现

在仓库根目录运行。Web 端到端测试需预先安装 Playwright Chromium，或将 `PLAYMATCH_CHROMIUM_PATH` 指向本机兼容的 Chrome。

```bash
uv sync --frozen --extra dev
uv run ruff check .
uv run ruff format --check .
uv run python scripts/check_openapi.py
uv run pytest -q
npm --prefix apps/web ci
npm --prefix apps/web audit
npm --prefix apps/web run typecheck
npm --prefix apps/web run format:check
npm --prefix apps/web test
npm --prefix apps/web run build
npm --prefix tests/e2e ci
CI=1 npm --prefix tests/e2e test
uv run --frozen python scripts/smoke_production.py --disposable
```

## 未验证或仍待完成

- 实际域名与续期、生产容量、入口按客户端限流、异地加密备份、外部告警和持续运行仍需目标环境验收。归档本身不加密，当前代理下 API 的按 IP 配额由用户共享。心跳有 30 秒失效窗口。
- 本轮未实现邮箱验证与找回，未新增地区报价，未采集真人盲评。P3 的两份独立评分仍待收齐。
