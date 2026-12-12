# PlayMatch v0.9 P1.5 验收记录

2026 年 12 月 12 日，[草稿 PR #21](https://github.com/volcano-code/PlayMatch/pull/21) 的分支 `feat/v09-metadata-sample-20261212` 基于 [PR #20](https://github.com/volcano-code/PlayMatch/pull/20) 的 `f4fa9841411a5a3eb75befa660942bfe056e9fc6`。以下结果对应[源码提交 2defaab](https://github.com/volcano-code/PlayMatch/commit/2defaab4a62ec270d74a5c246a1c6beecffbcc22)。后续验收提交仅修改文档。

## 真实小样本

[采样过程与复现命令](metadata-sample-v09.md)列出全部 17 次 HTTP 尝试、身份来源及七字段结果。单款完整详情成功，双 ID 请求返回 400。拆分为逐项请求后，首次网络错误停止整批，无应用回执。后续两轮各成功 5 次。没有更改运行服务和默认 48 款目录，没有执行官方 Web API 身份同步或真实 RAWG、IGDB 请求。

| 真实 Steam Store 候选 | 输入 / 来源接受 | 新增 / 更新 / 保留 / 拒绝 | 核验通过的词项 |
| --- | --- | --- | ---: |
| [首次成功采集](examples/metadata-sample-live-initial.json) | 5 / 5 | 3 / 0 / 2 / 0 | 731 |
| [同组刷新](examples/metadata-sample-live-refresh.json) | 5 / 5 | 0 / 3 / 2 / 0 | 729 |

- 两轮 HTTP 响应体逐项摘要一致。刷新时移除 2 个未翻译的分类标签，3 条自动记录的过期时间按新观测时刻更新。两条人工记录和搜索词项均按发行目录校验。未知字段保留未知。
- 首次采样发生在开发过程中。清单绑定完成后，另建空库，以新的 featured 响应核对相同身份，针对两份既有 live 候选分别重新预览。核对计划和新的外层摘要后离线应用，结果与原库相同。两个报告取自这次复核，每份报告在下一次变更前生成。重复应用的输出与各自首次回执逐字节一致。
- 两个独立库均为 5 款游戏、3 条来源、729 条词项、2 张回执。SQLite `quick_check` 均为 `ok`，`foreign_key_check` 均无结果。未发布完整响应、游戏文案、真实审核包或数据库。
- 此次观察范围限于美国区商店英文响应和即时刷新。未实测长期限流、生产新鲜度或游戏客户端语言支持。

## 合成及离线验证

| 项目 | 结果 |
| --- | --- |
| [合成 CLI 演练](examples/metadata-featured-fixture.json) | 虚构游戏本体与 DLC 各一条。模拟 Steam 2 次、RAWG 3 次。新增 1、拒绝 1，核实 2 条来源和 12 条词项 |
| 额外合成边界检查 | MockTransport 为 10 款虚构游戏各返回 3 个 RAWG 候选，其中只有一个商店链接精确匹配。模拟 Steam 10 次、RAWG 50 次，审核写入 10 款、20 条来源和 50 条词项。此手工检查未计入 pytest 数量 |
| [HTTP 证据](../tests/provider/test_metadata_http.py)与[顺序请求](../tests/provider/test_steam_single_requests.py) | 检查逐项时间、请求顺序、压缩响应摘要、网络中断、429、超限关闭、可选补充降级、重算摘要后的矛盾数据和 v1 完整审核重放 |
| [样本准备](../services/api/tests/test_sample_catalog.py)与[报告](../services/api/tests/test_metadata_sample_report.py) | 缺失或重复身份、清单变动、合成与真实模式混用、重复 AppID、资料及来源漂移、词项和到期日变动、禁止覆盖，均按预期处理 |
| [worker](../services/api/tests/test_metadata_sample_worker.py)与[审核事务](../services/api/tests/test_metadata_review.py) | 检查并发认领、UTC 预算、批次缩减、超时及中途限流退避、失败不发布部分结果、幂等、租约与回滚 |

本地 Python 3.13.5 全量 651 项通过，耗时 93.06 秒，较上一阶段增加 112 项。容器内独立 PostgreSQL 17 复跑其中 47 项通过，耗时 11.63 秒。Ruff、格式、`git diff --check`、配置预检及 28 个 OpenAPI 路径检查通过。关键词和 BM25 各通过原有 23 条开发用例，40 条目录评测与固定结果文件逐字节一致。没有调整评测标签、公开 API 或迁移 0010。

## GitHub Actions

[分支 CI 48955561342](https://github.com/volcano-code/PlayMatch/actions/runs/48955561342) 和 [PR CI 48955585982](https://github.com/volcano-code/PlayMatch/actions/runs/48955585982) 的三个任务均通过。以下用时取自分支 CI。

| 任务 | 核对结果 |
| --- | --- |
| [Python 与 PostgreSQL](https://github.com/volcano-code/PlayMatch/actions/runs/48955561342/job/150572605875) | 全量 651 项通过，51.31 秒。审核事务 30 项与 worker 17 项在 PostgreSQL 合计复跑 47 项通过，10.59 秒。质量持久化 23 项通过。迁移、队列、索引、通知、账户持久化、OpenAPI 和原有评测均通过 |
| [Web 与浏览器](https://github.com/volcano-code/PlayMatch/actions/runs/48955561342/job/150572605532) | 类型、格式、构建通过，单元测试 27 项通过，无失败或跳过。Playwright 27 项通过，51.4 秒 |
| [容器](https://github.com/volcano-code/PlayMatch/actions/runs/48955561342/job/150572605794) | Compose 构建与启动、同源 API、初始质量状态、48 款及第二页、独立任务 worker、站内通知、合成身份与资料到推荐的流程通过 |

CI 仅使用合成上游响应。10 万身份及 1 万资料是容量测试数据，未计入真实采样。[分支源码快照](https://github.com/volcano-code/PlayMatch/actions/runs/48955561270)与 [PR 源码快照](https://github.com/volcano-code/PlayMatch/actions/runs/48955585977)均成功生成。
