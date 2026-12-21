# PlayMatch 阶段记录

> 当前权威状态置顶；历史阶段记录保留供追溯。各阶段 CI 结果以对应提交的验收记录为准；合成/离线验证不代表已执行真实外部数据同步。

## 当前研发 v0.9 P5.1 与 P5.2 游戏资料和 500 款运行目录（2026-12-21）

- 新库默认装入 [500 款 PC 游戏](catalog-p5.md)，历史 48 款评测数据保持原样。支持开发商与发行商检索、发行日期、单人、在线和本地合作模式，以及按模式单独核对人数。
- [15 款游戏](party-sources-v1.md)具备具体人数来源。500 款中 498 款列有简体中文、438 款列有单人、182 款列有在线合作、42 款列有本地合作。人数缺失时保留未知，499 款的恐怖内容仍待核验。
- [验收记录](validation-v09-p5.md)覆盖存量库升级、两种数据库、检索、浏览器、容器和冻结基准。5,000 款真实资料、持续更新验收、扩大人数证据仍待推进。

## v0.9 P4.4 人民币到价提醒（2026-12-21）

- [美区与中国区](price-alerts-v05.md)分别授权。主动查价达到目标后，通过已有 SQL 事务和独立消费者投递一次站内通知。沿用迁移 0013。
- [验收记录](validation-v09-p4-4.md)覆盖授权隔离、报价时效、并发去重、关闭与重建收藏、停用来源及历史通知。未接入自动监控或价格邮件。

## 已有基线 v0.9 P4.3 地区报价（2026-12-13）

- [地区报价与预算](regional-prices-v09.md)提供 Steam 商店中国区人民币和 CheapShark 美区美元观测值。详情与对比页分开标注版本、来源、查询时间和激活状态。一次性提醒仍仅限美区美元。
- [验收记录](validation-v09-p4-3.md)分列离线用例和三款游戏的真实只读查询。本阶段沿用迁移 0013，公开 API 仍为 32 条路径。

## 已有基线 v0.9 P4.2 账户安全（2026-12-12）

- [邮箱验证和密码找回](account-mail-v09.md)由用户主动申请。迁移 0013 保留旧账户，初始邮箱状态为未验证。重置成功会撤销该账户的全部会话和未用验证码，须重新登录。
- [客户端限流](client-limits-v09.md)用 TLS 网关看到的直接地址分配额度。升级生产叠加配置必须新增独立的 `PLAYMATCH_PROXY_SECRET`。账户邮件默认关闭。公开 OpenAPI 现有 32 条路径。
- [验收记录](validation-v09-p4-2.md)涵盖临时 TLS 邮件接收器、浏览器流程、数据库并发和双客户端 HTTPS 演练。未发送真实外部邮件。

## 已有基线 v0.9 P4.1 单机部署与恢复（2026-12-12）

- [HTTPS 入口与预检](operations-v09.md)使用独立项目和数据库卷，默认绑定回环地址。Next.js 更新至 16.4.5。
- [内部探针与指标](monitoring-v09.md)通过迁移 0012 记录常驻推荐 worker 心跳。公开 API 契约不变。
- [备份恢复](backup-v09.md)支持 PostgreSQL 17 和迁移 0011、0012。隔离演练覆盖 worker 中断、队列恢复、切换还原库及会话和事件回读。详见[验收记录](validation-v09-p4-1.md)。

## 已有基线 v0.9 P3 离线评测与双人盲评（2026-12-12）

- [新题集](../evals/p3-v1.json)在首次排名前冻结。独立模型会话起草 14 条需求，2 条校准、12 条留出。另有 10 条基于固定目录的硬条件检查。没有改动推荐引擎、数据库或旧 23、40 条用例。
- [八组离线基准](../evals/p3-baseline.json)每组违反硬条件的查询均为 0/10，12 条留出需求中 4 条无结果。相同候选上限和重排设置下，向量融合与 BM25 的前五列表逐题一致。详见[本地工作流计量](../evals/p3-local-measurements.json)。
- [A、B 盲评流程](evaluation-p3.md)已能独立出卷、恢复草稿并核验两份完整评分。尚无真人标注，主观相关性指标保持空值。见[源码 f1a5d3e 验收记录](validation-v09-p3.md)。

## 已有基线 v0.9 P2 推荐引擎实验（2026-12-12）

- [推荐操作与复现](recommendation-p2.md)包括大目录混合召回、可选本地证据重排、最多四轮补充条件和登录后的可选偏好排序。默认仍使用 BM25。迁移 0011 后应重新核验并激活旧持久索引。
- [八组开发集结果](../evals/recommendation-p2.json)在未修改的 40 条查询上均有 32/32 首位命中和零硬约束违规。已根据开发集发现的问题调整重排权重，结果不能用于盲测结论。偏好和追问另用合成场景与浏览器用例验证。
- [源码 084f0a5 验收记录](validation-v09-p2.md)已核对分支和[草稿 PR #22](https://github.com/volcano-code/PlayMatch/pull/22) 的 CI。Python 720 项、前端单元 34 项、浏览器 30 项及容器检查通过。尚未合入 main。

## 已有基线 v0.9 P1.5 Steam Store 小样本（2026-12-12）

- [实测与复现](metadata-sample-v09.md)覆盖 5 个真实 AppID。单次多 ID 完整详情请求返回 HTTP 400，改为逐 ID 限速请求，按认领数量和补充配置预留额度。审核包 v2 记录逐次响应摘要，保留 v1 兼容。
- 两轮各接受 5 条。隔离 SQLite 初次新增 3 款，刷新更新这 3 款，每轮保留 2 款人工资料。未改默认 48 款或运行库，未执行官方目录同步、RAWG 或 IGDB 真实查询。
- 仅样本库通过商店 featured 列表确认额外身份，清单与审批目标绑定。没有新增迁移或公开契约变动。
- [源码 2defaab 验收记录](validation-v09-p1-5.md)已核对分支和[草稿 PR #21](https://github.com/volcano-code/PlayMatch/pull/21) 的 CI。Python 651 项、前端单元 27 项、浏览器 27 项通过。PostgreSQL 复跑其中 47 项，容器检查通过。尚未合入 main。

## 已有基线 v0.9 P1.4 多来源资料审核（2026-12-12）

- 新增 [操作员 CLI](metadata-review-v09.md)，支持合成 HTTP 采集、无数据库写入的预览、精确摘要与 key 确认、原子写入和回执重放。
- 迁移 0010 隔离审核回执和数据库标识，增加 AppID 及来源反查索引。保留人工资料保护与租约隔离，按观测时间计算到期日。
- 范围为 Steam Store 主资料和可选 RAWG 补充。公开接口保持兼容，默认 48 款，真实资料覆盖尚未验收。
- [源码 2646d3e 验收记录](validation-v09-p1-4.md)已核对分支和 [草稿 PR #20](https://github.com/volcano-code/PlayMatch/pull/20) 的 CI。Python 539 项、前端单元 27 项、浏览器 27 项通过。PostgreSQL 审核专项复跑其中 30 项，容器检查通过。尚未合入 main。

## 已有基线 v0.9 P1.3 资料来源质量观测（2026-12-11）

- 已增加Steam Store、RAWG、IGDB实际HTTP请求观测，包含认证、重试及可选补充失败；与预算预留分开显示。
- 已增加来源阶段接受／拒绝／跳过、固定原因分类、7个字段的非未知覆盖与平均／最大耗时。
- 迁移0009持久化30个UTC日期的回执与每日来源汇总；保留期内幂等、并发累计及回滚一致性已加入专项验证。读取在同一SQL快照内汇总，不请求供应商或清理数据。
- 前端资料面板、Python/TypeScript/OpenAPI契约、配置状态与旧文案已对齐；补充metadata worker只读心跳检查。
- 来源阶段接受不是成功入库，重复观测不是不同游戏数；未持久化请求可能因强杀／数据库不可用而缺失。没有真实上游扩库、账单精确性或推荐质量提升声明。
- 验证记录见 [P1.3验收](validation-v09-p1-3.md)；默认推荐目录仍48款。
- 源码提交 `019eb38b5699d7eb995d7c4b866a3fa4745a62a8` 的 [GitHub CI](https://github.com/volcano-code/PlayMatch/actions/runs/48794479597) 三个job全部通过：Python 450项、前端单元27项、Playwright 27项；质量持久化在独立PostgreSQL上复跑23项通过（是全量测试的重叠子集）。改动位于 [PR #19](https://github.com/volcano-code/PlayMatch/pull/19)，尚未合入main。

## 已有基线：v0.9 多数据源 Metadata Engine

- 默认 Metadata Provider 已从 IGDB-only 改为 `steam_rawg`：Steam Store AppDetails 为 best-effort 主资料源；RAWG 可选补充；IGDB 保留为 legacy 可选适配器。
- Steam Store AppDetails 不需要 Twitch 2FA 或 metadata API key，但它是未文档化商店端点，不是官方承诺稳定的 Steam Web API。
- RAWG 仅在其商店链接端点返回精确匹配当前 Steam AppID 的 HTTPS Steam Store URL 后才补充资料；不使用标题相似度确认身份。公开/商业使用前必须核对 RAWG 当前免费计划、署名及商业许可。
- 新增 provider-neutral MetadataProvider 接口、字段级 evidence、多来源 CatalogSource provenance 和 migration 0008；人工/策展资料仍受保护。
- 缺失的中文支持、合作模式、恐怖标签和平台事实继续保持 unknown，不推断负面结论。
- CI 验收：Python 406 passed、Playwright 25 passed，三个 CI job（Python/PostgreSQL、Web/browser、containers）全部通过。详见 [v0.9 多数据源验收](validation-v09-multi-source.md) 和 [最终 CI run 44323099466](https://github.com/volcano-code/PlayMatch/actions/runs/44323099466)。
- 未完成：没有执行真实 Steam Store/RAWG/IGDB 外部请求；真实目录覆盖、字段命中率、供应商可用性和生产新鲜度 SLA 均未验证。默认策展推荐目录仍48款。

## 下一步

RAWG 真实补充仍需单独配置密钥并核对适用许可。

1. P3 尚需两位评审分别完成 672 项判断，按冻结协议评分并核对留出题有效分母及评审一致率。后续调参需保留新的未见题。
2. P4 后续需在目标环境验收邮件送达、代理与限流、告警、加密备份、恢复和持续运行。上线前核对地区报价来源的使用范围和实际可用性，核验目标网络中的实际查价与投递表现。

---

## 历史阶段记录

## v0.1 已完成

- Next.js 中文界面、响应式目录、推荐输入、真实流式进度、详情与报价、三款对比。
- FastAPI + SQLAlchemy + Alembic；SQLite 本地启动与 PostgreSQL 部署配置。
- LangGraph 结构化工作流、明确的规则基线、可配置真实模型意图接口、校验失败降级。
- 24 款人工启动目录；10 款中文界面与 9 款在线合作具有逐字段 Steam 证据。
- CheapShark 用户触发的真实观测报价；金额、身份、非本体商品、地区和来源错误处理。
- Argon2id / HttpOnly Cookie、任务与账号权限隔离、CSRF 校验、请求体限制、有限并发与限流。
- 任务与事件入库、幂等键、SSE 重放、重启中断状态处理。
- 收藏目标价、持久化喜好与已拥有反馈、撤销、账户切换清理。
- 依赖锁定、OpenAPI 导出检查、容器定义与 GitHub Actions。

## 已执行的本地验证

| 验证 | 结果 | 覆盖范围 |
| --- | --- | --- |
| Python 测试 | 61 passed | 24 个 API/领域测试 + 37 个供应商与目录测试；含 SSE 鉴权连接释放回归 |
| 前端测试 | 4 passed | SSE 分块解码、金额转换、安全链接 |
| Playwright | 6 passed | 真实 Web + API、认证、推荐、SSE、收藏、对比、CSRF代理、手机布局 |
| 开发评估 | 23/23 | 12 个主题案例 + 11 个约束案例；非独立盲测 |
| Ruff | 通过 | Python 静态检查与格式 |
| TypeScript / Prettier | 通过 | 路由类型生成、类型检查、统一格式 |
| Next.js 生产构建 | 通过 | 不依赖在线 API 或远程字体 |
| OpenAPI 一致性 | 通过 | 17 个路径与仓库导出一致 |
| CheapShark 真实探针 | 成功返回观测报价 | 两款游戏，详见带时间的探针报告 |

本地浏览器使用 Chromium 153 临时运行包，Playwright 为 1.64.1。CI 安装 Playwright 对应的标准 Chromium，再独立重跑浏览器验收。测试使用隔离账号与数据库，不使用真实用户资料。

PostgreSQL 和 Docker Compose 不在当前本地环境内运行；它们有独立 CI 门禁。实际远端结果见 [GitHub Actions](https://github.com/volcano-code/PlayMatch/actions/workflows/ci.yml)，以具体提交的运行状态为准。

## 没有声称完成的能力

| 后续能力 | 当前状态与接续验收 |
| --- | --- |
| 大规模目录与 IGDB 导入 | 适配器已实现；需凭证、去重映射、字段级证据与增量同步验收 |
| 向量 + 词法混合检索 | 目前为关键词基线；需加入语义向量、融合排序与对照评估 |
| 列表整体推荐质量 | 开发集只验证主题命中与约束；尾部候选仍可能偏离组合偏好，需要更难查询与人工盲评 |
| 图 checkpoint 与持久队列 | 目前单进程有界执行；需任务幂等、投递可靠性、进程崩溃和恢复测试 |
| 中国区报价 | 未接通；需允许使用且实际覆盖地区、币种与版本的来源 |
| 可确认最低可购价 | 当前资格信息不足；需要购买地区、激活平台、版本等价性证据 |
| 自动价格提醒 | 未启用；先确定允许的来源与用户明确授权，再验证订阅/退订/去重和实际投递 |
| 真实模型质量评估 | HTTP 适配器有确定性测试；未调用用户真实模型账户，不把规则结果归因于 LLM |
| 公开生产部署 | 仓库提供单机 HTTPS 及隔离恢复演练。尚未验证公网域名、实际邮件送达、异地备份或持续运行 |

## 下一里程碑的建议顺序

1. 将真实 IGDB 导入做到至少 100 款有可靠身份和关键属性的目录，保留现有人工数据的来源关系。
2. 加入可离线复现的向量检索与融合排序，对比纯关键词基线；先解决组合偏好与尾部相关性。
3. 将 run 执行迁移到有投递保证的队列，并接入持久 checkpoint；以故障注入验证恢复和幂等。
4. 扩充独立评估集与压力测试，报告实际数据规模、延迟、成本和失败边界。
5. 在来源使用范围明确后接入新的地区报价与用户主动订阅的价格提醒。

这是完整规划的第一轮工作版本，不是所有后续里程碑已结束的声明。


## v0.2 recovery increment

Implemented: BM25 default and preserved lexical baseline; opt-in bounded embedding/RRF
with explicit degradation; atomic operator-reviewed normalized IGDB import, receipts,
curated preservation and stale/conflicting identity rejection; UI page navigation,
per-record metadata source and actual retrieval/fingerprint display; Docker option
passthrough. Original v0.1 sections above are historical, not the current capability list.

The original interrupted v0.2 was not recovered. Do not reuse its reported 132 Python /
11 web / 7 browser counts or model results. This increment has its own CI evidence.
No bulk live IGDB import, independent semantic model evaluation, notifications, distributed
execution or production readiness is claimed. Main changes only after final acceptance.


## v0.3 increment (acceptance recorded separately)

Added bounded real IGDB collection code producing review bundles; exact-hash approval before
applying collected bundles. No live authorization or production directory expansion is implied.
Added immutable database vector snapshots, incremental reuse, explicit resume, lease fencing,
CAS activation/compatible rollback and protected deletion. New indexed query path sends only
one query to the configured model; current default remains BM25. Indexed UI/status API and
Docker CLI are wired. Optional pinned-model integration probe reports real inference separately
from synthetic regression tests. See catalog-index-v03.md; test counts and execution evidence
are recorded against the delivered commit, not inferred from earlier stages.

## v0.4 — durable runs (supersedes earlier single-process execution notes)

Persisted queue admission, shared capacity, fenced claim/renew/progress/finalization,
bounded crash retries, explicit cancellation, safe-stage snapshots and independent
supervised worker implemented. Compose now runs a worker service. Browser offers
same-task reconnect across refresh and separate cancellation. Regression and cloud
acceptance evidence for this increment are recorded in its PR and validation-v04.md.
No new provider credentials, catalog expansion, notification service, paid generation
call, ANN index or public production deployment is implied by this stage.

## v0.5 increment — own-query price alerts

Implemented explicit one-shot USD observation consent, CAS/idempotent commands,
fresh server-side quote evaluation via an explicit POST, transactional outbox,
fenced leases/retries and owner-scoped in-app notification history/read/delete.
UI makes background polling and external email absence explicit. Same-origin/auth,
existing worker, migration0005 and full source/test/config/docs delivery retained.
No new genuine catalog import, independent recommendation-quality result, CN price,
continuous price monitoring, external email or public production deployment.
See docs/price-alerts-v05.md and this increment's recorded validation, not prior counts.


## v0.6: source-linked catalog expansion and reproducible measurement

- 24 new distinct official Steam product records; default release 48. Sources,
  checked times and coding-agent provenance committed; no IGDB credentials used.
- Chinese interface, online/local co-op and unknown horror remain separate facts.
- Optional editorial aliases, actual coverage endpoint/panel and true second page.
- Original 24-game snapshot and 23-case labels frozen. Separate 40-case development
  challenge, same-catalog alias ablation, exact report and pending review templates.
- Two-reviewer pooled metric workflow implemented; no human grades fabricated.
- Full checks/results for this increment belong in docs/validation-v06.md.
- No new live prices, paid model/embedding run, background polling or deployment.
