# PlayMatch

> **v0.9 P5 默认目录扩至 500 款 PC 游戏。** 可按单人、在线合作、本地合作和已核验人数找游戏。查看[数据来源与升级步骤](docs/catalog-p5.md)、[首批 15 款合作人数依据](docs/party-sources-v1.md)和[验收记录](docs/validation-v09-p5.md)。

> **v0.9 P4.4 已支持人民币到价提醒。** 在收藏中单独授权，主动查价达到目标后生成一次站内通知。见[提醒说明](docs/price-alerts-v05.md)和[验收记录](docs/validation-v09-p4-4.md)。

> **v0.9 P4.3 支持中国区人民币查价。** 选择“中国大陆”后，可从游戏详情和对比页查看 Steam 商店标价、查询时间及版本依据。见[地区报价说明](docs/regional-prices-v09.md)和[验收记录](docs/validation-v09-p4-3.md)。

> **v0.9 P4.2 支持邮箱验证和密码找回。** 在页顶账户入口验证邮箱，或在登录弹窗选择“忘记密码？”。[账户邮件](docs/account-mail-v09.md)默认关闭。升级已有 HTTPS 部署时须新增独立的 `PLAYMATCH_PROXY_SECRET`，见[按客户端 IP 限流](docs/client-limits-v09.md)。

> **v0.9 P4.1 提供单机 HTTPS 部署和恢复演练。** 见[启动与预检](docs/operations-v09.md)、[监控](docs/monitoring-v09.md)和[备份恢复](docs/backup-v09.md)。默认仍仅在本机使用，尚未部署公网。

> **v0.9 P3 已冻结新题集并完成八组离线测量。** 双人盲评表可离线使用，目前尚无真人评分结论。见[评审流程与复现命令](docs/evaluation-p3.md)。评测仍使用冻结的 48 款目录，运行时默认使用 BM25，支持[四轮追问与可选排序](docs/recommendation-p2.md)。

[![CI](https://github.com/volcano-code/PlayMatch/actions/workflows/ci.yml/badge.svg)](https://github.com/volcano-code/PlayMatch/actions/workflows/ci.yml)

**通过主题、偏好和约束发现游戏，再查看有来源、可核验边界的购买报价。**

PlayMatch 是一个中文全栈游戏发现与购买辅助 Agent。用户描述想玩的题材、偏好和限制，系统解析需求、检索候选、执行硬约束过滤并解释推荐理由；用户也可以比较游戏、保存偏好，并主动查询中国区人民币或美区美元报价。

![PlayMatch 桌面端实际运行界面](docs/screenshots/discover-desktop.jpg)

[查看移动端截图](docs/screenshots/discover-mobile.jpg)

## 当前能力

| 模块 | 已实现能力 |
| --- | --- |
| 游戏发现 | 中文主题搜索、别名与开发商检索、玩法与人数详情、响应式对比 |
| Agent 工作流 | LangGraph 意图理解、候选检索、约束过滤、报价阶段与推荐解释 |
| 意图解析 | 无密钥时使用规则解析；配置兼容 Chat Completions 模型后可启用结构化模型解析 |
| 检索 | 默认 BM25，可选向量融合。大目录支持在载入有限正文前合并 SQL 词项与持久索引候选 |
| 可信约束 | 区分 verified / unknown；处理平台、简体中文语言声明、合作模式与人数、负向主题、预算和已拥有排除 |
| 持久任务 | SQL 持久队列、幂等提交、独立 worker、租约 fencing、有限重试、取消、SSE 重连 |
| 用户系统 | Argon2 密码哈希、HttpOnly 会话、CSRF 防护、邮箱验证、重置密码后撤销全部会话 |
| 个性化 | 收藏、目标价、喜欢/不喜欢/已拥有反馈，可选基于个人主题和类型的排序 |
| 地区报价 | Steam 商店 CN/CNY、CheapShark US/USD，展示观测时间、来源、版本范围及激活资格 |
| 价格提醒 | 中国区 CNY、美区 USD 独立授权，主动查价达标后投递一次站内通知 |
| Steam 目录 | 可选全量/增量身份发现、持久游标、失败续传和状态查询 |
| Metadata Engine | Steam Store 主资料源；可选 RAWG 精确 Steam 链接补充；IGDB 保留为可选 legacy provider；多来源 provenance 与冲突保护 |
| 资料质量观测 | 按来源区分实际 HTTP 请求与预算预留；30 个 UTC 日期内的资料校验、字段覆盖与耗时；只读页面和持久化去重 |
| 资料审核 | 单批最多 10 个 AppID，离线核对字段和来源，按审核摘要原子写入与重放回执 |
| 工程验证 | Alembic、锁定依赖、OpenAPI 检查、Python/前端/Playwright 测试、PostgreSQL 与容器 CI |

## 数据和产品边界

- **新库默认装入 500 款游戏。** [固定版本](docs/catalog-p5.md)保留 48 款原始作品，另加入 452 款公开快照记录。可选 Steam 身份同步与资料补全独立运行。目录不保证游戏仍在售或能在所选地区购买。
- **发现身份不等于可推荐资料。** 未补全、冲突或缺少证据的记录不会被编造成完整游戏条目。自动补全按 AppID 精确匹配，不以标题相似度兜底。
- **大目录仍可能漏召回。** 默认使用 SQL 词项候选。可选 `indexed_hybrid` 对最多 5,000 款有效资料进行精确向量扫描，按排名融合后截断候选。合成容量测试无法证明真实覆盖率或推荐质量。
- **中文与玩法有不同的证据要求。** 语言表列出简体中文时记录支持，字幕和配音需要另查。商店功能可确认模式，具体人数要查[对应模式的来源](docs/party-sources-v1.md)。未确认的数字不会用于满足人数要求。
- **按地区查询原币标价。** 中国区使用 Steam 商店原生 CNY，美区使用 CheapShark USD。无可靠报价时保留未知。购买包匹配不能证明账号可激活或已找到最低可购价。
- **价格提醒不是持续监控。** 用户需要明确开启一次性规则并主动点击“查价并检查提醒”；目前没有后台持续轮询或价格邮件投递。
- **真实上游需要部署后验收。** Steam Store AppDetails 是未文档化的 best-effort 商店接口，不是官方 Web API；RAWG 需要自行申请 API Key，且必须遵循其当前计划、署名和使用条款。HTTP fixture、合成数据和容量测试不代表已经抓取真实全库或证明上游持续可用。
- **公开部署尚待验收。** 目标主机仍需证书与续期、代理网络拓扑、实际邮箱送达、异地备份、恢复演练、告警和持续运行验收。

## 快速启动

### Docker Compose（推荐）

需要 Docker Engine 和 Docker Compose v2。

```bash
git clone https://github.com/volcano-code/PlayMatch.git
cd PlayMatch
cp .env.example .env
docker compose up --build -d --wait
```

打开 [http://localhost:3000](http://localhost:3000)。默认 Compose 启动 Web、API、PostgreSQL 和独立推荐 worker；Steam 身份同步与 Metadata 补全服务默认不启动。Web 端口只绑定宿主机 loopback，数据库不对宿主机公开。

```bash
docker compose logs -f api worker web
docker compose ps
# 停止服务并保留数据库卷
docker compose down
```

本地开发默认密码仅用于本地体验。部署时请使用[单机 HTTPS 叠加配置](docs/operations-v09.md)和独立环境文件。

### 本地开发（SQLite）

需要 Python 3.12（支持范围 3.12–3.13）、uv 0.12.23、Node.js 22.13+（CI 使用 Node 24）。

```bash
cp .env.example .env
uv sync --frozen --extra dev
npm --prefix apps/web ci
```

终端 A，启动 API（默认 SQLite、内嵌 SQL 队列消费者，并在启动时执行迁移）：

```bash
uv run uvicorn playmatch.main:app --host 127.0.0.1 --port 8000 --no-proxy-headers
```

终端 B，启动前端：

```bash
npm --prefix apps/web run dev
```

打开 [http://localhost:3000](http://localhost:3000)，API 文档位于 [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs)。本地数据库默认保存在 `.state/playmatch.db`。Web 通过同源 `/api/` 代理访问 API；需要时可在 `apps/web/.env.local` 设置 `API_INTERNAL_URL`。

如需在本地单独运行推荐 worker，先在 API 和 worker 共用的环境中设置 `RUN_EXECUTION_MODE=external`，启动 API 并等待迁移完成，再在另一个终端执行：

```bash
uv run python -m playmatch.worker
```

不要让不同代码版本同时消费同一个任务数据库。队列和阶段快照是应用层 SQL 实现，不是 Redis/Celery，也不是 LangGraph 原生 checkpointer。

## 可选模型和检索配置

在后端 `.env` 配置以下三项，才会启用真实模型意图解析：

```dotenv
LLM_BASE_URL=https://your-provider.example/v1
LLM_API_KEY=your-private-key
LLM_MODEL=your-supported-model
```

服务需支持兼容的 `/chat/completions` 接口和 JSON 对象输出。密钥只放在后端环境；模型不可用或结构化结果不合格时，系统按实现边界降级并提示，不生成游戏或价格数据。

检索模式与 LLM 意图解析相互独立。默认 `RETRIEVAL_MODE=bm25`，embedding/RRF 路径需要单独配置 embedding 服务；`indexed_hybrid` 还需要先由操作员构建兼容的持久索引。大目录的 SQL 倒排候选召回不应被描述为全库向量检索。索引操作和兼容性规则见 [catalog-index-v03.md](docs/catalog-index-v03.md)。

## 启用 Steam 身份同步与多数据源 Metadata Engine

数据采集分成两个独立服务：

1. **Steam identity worker**：通过官方 IStoreService 身份目录同步 AppID 和名称，需要 Steam Web API Key。
2. **Metadata worker**：默认使用 Steam Store AppDetails 作为主资料源；可选调用 RAWG 补充类型和标签，但只有 RAWG 结果包含与当前 Steam AppID 完全一致的 Steam 商店链接时才接受。IGDB 仍保留为可选 legacy provider，不再是默认前置条件。

先阅读 [Steam 同步说明](docs/steam-directory-v07.md) 和 [多数据源 Metadata Engine 说明](docs/multi-source-metadata-v09.md)。

服务端 `.env`：

```dotenv
# Steam identity sync (official IStoreService)
STEAM_WEB_API_KEY=your-steam-server-key
STEAM_SYNC_ENABLED=true

# Metadata provider: steam_rawg (default), steam_store, or legacy igdb
METADATA_PROVIDER=steam_rawg
METADATA_ENRICHMENT_ENABLED=true

# Optional RAWG supplement; Steam Store primary source works without this key
RAWG_API_KEY=
```

启动服务：

```bash
docker compose --profile catalog-sync --profile metadata-enrichment up --build -d --wait
docker compose logs -f catalog-sync metadata-enrichment
```

如果暂时没有 Steam Web API Key，可先对已有 `steam_directory_apps` 记录运行 Metadata worker；Steam Store 主资料查询本身不需要 Steam API Key。运行库新增 Steam 身份仍需启用 catalog-sync。仅做隔离验证可用[样本工具](docs/metadata-sample-v09.md)，它不会推进同步游标。

RAWG 的免费计划条款目前要求非商业使用并在使用其数据/图片的页面署名和链接；若项目未来商业化，应先核实并取得适用商业授权。参见 [RAWG API 计划和条款](https://rawg.io/apidocs)。

状态接口：

- `GET /api/v1/catalog/steam/status`：Steam 身份发现、心跳、游标和失败状态。
- `GET /api/v1/catalog/enrichment/status`：当前 provider、worker、成功批次、积压和可用资料情况。

资料补全面板同时展示来源质量观测。请求统计包含失败、认证和重试；接受／拒绝是资料源校验结果，当前已入库数量另行统计。未观测时明确显示空态，页面读取不会调用上游。字段覆盖以重复处理观测为分母，不能直接解释为不同游戏覆盖率。见 [资料质量观测](docs/metadata-quality-v09.md)。

**配置完成不等于同步成功。** 先执行只读预检，再做一页 Steam 身份同步和一批 Metadata 补全，检查实际 AppID、来源记录、字段证据和拒绝原因。不要把合成容量测试当作真实上游覆盖。

## 操作员资料审核

`uv run python scripts/metadata_review.py --help` 列出三个命令。使用 [P1.4 操作手册](docs/metadata-review-v09.md)中的独立演示库跑完整流程，或直接查看[合成审核包](docs/examples/metadata-review-synthetic.json)。本版预览和应用要求数据库已完成迁移 0013。自动 worker 的 `--once` 仍会直接处理一批任务。

## Steam / Metadata 接入预检

在配置真实凭证前，可以先执行只读预检。它不会请求 Steam、RAWG 或 IGDB，启动 worker 或修改数据库，也不会输出密钥：

```bash
uv run python scripts/check_ingestion_readiness.py
# API 启动并完成迁移后，读取运行状态：
uv run python scripts/check_ingestion_readiness.py --api-base-url http://127.0.0.1:8000
# 部署验收时可启用严格门禁：
uv run python scripts/check_ingestion_readiness.py --require-steam --require-metadata
uv run python scripts/check_ingestion_readiness.py --api-base-url http://127.0.0.1:8000 --require-api --require-steam-full-sync --require-metadata-success
```

报告会区分“已配置”与“已完成真实同步”。详细字段、严格门禁和安全边界见 [ingestion-readiness-v09.md](docs/ingestion-readiness-v09.md)。

## 地区报价与价格提醒

中国区价格查询默认启用，无需 Steam Web API Key。点击游戏或打开对比即可查价。输入人民币预算后，系统最多查询 5 个候选，并在推荐理由下列出查询时间和未核验项。关闭方式及来源限制见[地区报价](docs/regional-prices-v09.md)。

用户登录后可在收藏中设置中国区人民币或美区美元目标价。阅读并同意该地区的授权说明后，开启一次性规则，再点击“查价并检查提醒”。本次观测报价不高于目标价时，系统将投递一条站内通知。修改地区或金额须重新授权。普通查价、刷新、推荐与保存目标均不触发提醒。没有后台持续抓价或价格邮件投递。

## 测试与复现

```bash
# Python 后端、供应商契约和领域逻辑
uv run ruff check .
uv run ruff format --check .
uv run pytest -q
uv run python scripts/check_openapi.py

# 前端类型、单元测试、格式和生产构建
npm --prefix apps/web run typecheck
npm --prefix apps/web run format:check
npm --prefix apps/web test
npm --prefix apps/web run build

# 浏览器端到端测试（需要 Playwright Chromium）
npm --prefix tests/e2e ci
npx --prefix tests/e2e playwright install chromium
npm --prefix tests/e2e test

# 固定开发评测；不是独立盲测
uv run python scripts/evaluate_recommendations.py --check
uv run python scripts/benchmark_catalog.py evaluate --check --output /tmp/catalog-v06-results.json
cmp /tmp/catalog-v06-results.json evals/catalog-v06-results.json

# Compose 配置检查
docker compose config --quiet
```

PostgreSQL 专项测试、迁移冒烟、独立 worker、Steam/IGDB 合成集成测试及大目录合成容量测试见 [CI 工作流](.github/workflows/ci.yml) 和对应验收报告。专用 PostgreSQL 测试必须使用空的、可丢弃的测试数据库，**绝不能指向真实运行数据库**。

## 架构概览

```mermaid
flowchart TD
    Browser[Next.js 中文界面] --> Proxy[同源 API 代理]
    Proxy --> API[FastAPI]
    API --> DB[(PostgreSQL / SQLite)]
    API --> Queue[SQL 持久推荐任务]
    Worker[独立推荐 Worker] --> Queue
    Queue --> Graph[LangGraph 工作流]
    Graph --> Retrieval[目录检索与约束过滤]
    Graph --> LLM[可选模型意图解析]
    Graph --> Price[用户主动触发的地区报价]
    API --> Price
    Price --> CN[Steam 商店 CN/CNY]
    Price --> US[CheapShark US/USD]
    Graph --> Events[持久化任务事件]
    Events --> DB
    DB --> SSE[SSE 重放]
    SSE --> Browser
    Steam[可选 Steam 同步 Worker] --> SteamAPI[Steam Web API]
    SteamAPI --> Identity[Steam 身份目录]
    Identity --> Enrich[可选 Metadata 补全 Worker]
    Store[Steam Store 主资料源] --> Enrich
    RAWG[可选 RAWG 补充] --> Enrich
    IGDB[可选 IGDB 适配器] --> Enrich
    Enrich --> Metadata[游戏资料与 SQL 词项索引]
    Enrich --> Quality[按来源质量观测]
    Quality --> DB
    Metadata --> DB
```

关键设计与契约：

- [实现契约及增量](docs/implementation-contract.md)
- [运行与部署说明](docs/deployment.md)
- [数据来源说明](docs/data-sources.md)
- [v0.4 持久任务边界](docs/durable-runs-v04.md)
- [v0.5 价格提醒边界](docs/price-alerts-v05.md)
- [v0.9 P5 运行目录、来源与扩库步骤](docs/catalog-p5.md)
- [v0.6 目录与评测说明](docs/catalog-evaluation-v06.md)
- [v0.7 Steam 身份同步](docs/steam-directory-v07.md)
- [v0.8 IGDB 自动补全（历史适配器）](docs/metadata-enrichment-v08.md)
- [v0.9 多数据源 Metadata Engine](docs/multi-source-metadata-v09.md)
- [v0.9 多数据源验收记录](docs/validation-v09-multi-source.md)
- [v0.9 P1.3 资料质量观测](docs/metadata-quality-v09.md)
- [v0.9 P1.4 多来源资料审核](docs/metadata-review-v09.md)
- [v0.9 P1.4 验收记录](docs/validation-v09-p1-4.md)
- [v0.9 P1.5 Steam Store 小样本](docs/metadata-sample-v09.md)
- [v0.9 P1.5 验收记录](docs/validation-v09-p1-5.md)
- [v0.9 P2 推荐实验、四轮追问与索引升级](docs/recommendation-p2.md)
- [v0.9 P2 验收记录](docs/validation-v09-p2.md)
- [v0.9 P3 离线测量与双人盲评](docs/evaluation-p3.md)
- [v0.9 P3 验收记录](docs/validation-v09-p3.md)
- [v0.9 P4.1 单机 HTTPS](docs/operations-v09.md) · [内部监控](docs/monitoring-v09.md) · [数据库恢复](docs/backup-v09.md)
- [v0.9 P4.1 验收记录](docs/validation-v09-p4-1.md)
- [v0.9 P4.2 账户邮件](docs/account-mail-v09.md) · [客户端限流](docs/client-limits-v09.md) · [手机端找回密码界面](docs/screenshots/account-reset-mobile.png)
- [v0.9 P4.2 验收记录](docs/validation-v09-p4-2.md)
- [v0.9 P4.3 地区报价](docs/regional-prices-v09.md) · [验收记录](docs/validation-v09-p4-3.md)
- [v0.9 P4.4 人民币提醒](docs/price-alerts-v05.md) · [验收记录](docs/validation-v09-p4-4.md)
- [阶段记录](docs/implementation-status.md)
- [v0.8 验收记录](docs/validation-v08.md)

## 开发路线

v0.9 已完成多来源资料小样本和推荐引擎实验，正在进行独立评测。

1. **P0 工程基线对齐**：修复文档、运行模式、环境配置和验收说明之间的漂移。
2. **P1 真实数据验收**：Steam Store 小样本已验收。RAWG 精确链接补充另需密钥和使用许可；IGDB 仅作为可选 provider。
3. **P2 推荐引擎升级**：已在原开发集上对照 BM25、向量融合与证据重排，并测试多轮条件继承和偏好排序。尚无独立质量提升证据。
4. **P3 独立评测**已覆盖新查询划分、硬约束违规、延迟与用量。收齐两份人工评分后可计算全目录 Recall、MRR 和 nDCG。
5. **P4 产品化**已支持单机 HTTPS、内部监控、备份恢复、邮箱验证与找回、按客户端 IP 限流及中国区人民币报价。后续需在目标环境验收实际可用性和运营流程。

不把计划、合成测试、开发挑战集或未配置的供应商能力写成已交付成果。
