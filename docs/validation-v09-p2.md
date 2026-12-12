# PlayMatch v0.9 P2 验收记录

2026 年 12 月 12 日，[草稿 PR #22](https://github.com/volcano-code/PlayMatch/pull/22) 的分支 `feat/v09-recommendation-p2-20261212` 基于 [PR #21](https://github.com/volcano-code/PlayMatch/pull/21) 的 `cb68c4c18c611d5d79d2084c6a4bd1fbb3ac6b66`。以下结果对应[源码提交 084f0a5](https://github.com/volcano-code/PlayMatch/commit/084f0a5a0383ecb214481fa5b302449670c8bae9)。后续验收提交仅改文档。部署时请看[迁移 0011 和索引操作](recommendation-p2.md#持久索引升级)。

## 对照结果

[原 40 条开发查询](../evals/catalog-challenge-v06.json)包括 24 条主题发现、8 条别名和 8 条约束检查。前 32 条具有部分正例标签。所有实验使用同一份 48 款发行目录、同样的正例和排除项。未启用账户偏好、LLM 或实时报价。

| 检索模式 | 候选上限 | 重排 | 实际最大候选数 | 查询向量数 | 与完整 BM25 不同的结果列表数 |
| --- | ---: | --- | ---: | ---: | ---: |
| BM25 | 256 | 关 | 48 | 0 | 0 |
| BM25 | 256 | 开 | 48 | 0 | 2 |
| BM25 | 32 | 关 | 32 | 0 | 9 |
| BM25 | 32 | 开 | 32 | 0 | 9 |
| 持久索引融合 | 256 | 关 | 48 | 40 | 0 |
| 持久索引融合 | 256 | 开 | 48 | 40 | 5 |
| 持久索引融合 | 32 | 关 | 32 | 38 | 9 |
| 持久索引融合 | 32 | 开 | 32 | 38 | 10 |

- [八组逐条结果](../evals/recommendation-p2.json)的候选命中、Hit@1、Hit@5 均为 32/32，MRR@5 为 1.0，硬约束违规均为 0/40。最后一列比较顺序和成员，变化本身不代表更好。完整候选包含全目录，候选命中不衡量召回难度。
- 在本机 CPU 上使用[固定的中文量化模型](https://huggingface.co/Xenova/bge-small-zh-v1.5/tree/75c43b069aac4d136ba6bc1122f995fedcfd2781)，相似度阈值 0.65。单次八组实验生成 48 个文档向量和 156 个查询向量。两条查询的硬条件排除了全部游戏，两个受限融合组均跳过这两次编码。没有调用付费模型 API。另用无效的 tokenizer 和 ONNX 文件分别验证了 SHA-256 不符时拒绝加载。按[复现命令](recommendation-p2.md#复现对照)再次运行，报告与提交文件逐字节相同。
- 早期重排曾把 `discovery-08` 的正例挤出前五，两个融合重排组的首位和前五命中均降至 31/32，MRR@5 为 0.96875。通用“经营”标签掩盖了“婚姻、继承”等细节。调整主题权重以计入细节覆盖，并用另一组虚构的无线电塔与解谜候选回归。旧标签未变，开发过程已看过结果，不能据此推断泛化或优于 BM25。
- 这些标签由开发代理暂定，未标注游戏不能当作负例。P3 仍需独立查询与人工判断，才能评估真实召回、排序质量和用户偏好。尚未测量生产时延、部署成本或外部模型服务可用性。

## 行为与边界

| 验证场景 | 观察结果 |
| --- | --- |
| [语义召回与降级](../services/api/tests/test_semantic_candidates.py) | 用合成向量找回无词项交集的候选。5,000 款可扫描，5,001 款拒绝大目录索引路径。索引过期时 API 返回带警告的 BM25 部分结果。硬要求已筛空时不请求向量 |
| [损坏与单人证据](../services/api/tests/test_semantic_candidates.py) | SQLite 截断的向量 JSON 与 PostgreSQL 错误类型都能触发降级并允许重建。40 款中只有第 40 款有单人证据时，词项路径在截取 32 款之前先核验证据 |
| [多轮条件](../services/api/tests/test_followup.py) | 用文本要求取消人数仍保留二人限制，显式解除后只返回符合中文、合作和非恐怖要求的合成游戏。验证四轮上限、父任务授权、冲突拒绝、旧请求幂等与检查点失效 |
| [偏好排序](../services/api/tests/test_preference_runs.py)与[证据重排](../services/api/tests/test_rerank.py) | 合成候选 a、b 在默认路径按原序返回，开启偏好使 b 的基础分增加 2% 并移至首位。切换账户后无反馈时恢复原序。硬条件、排除、冷启动、负反馈和事件隐私均有回归 |
| [浏览器交互](../tests/e2e/specs/recommendation-p2.spec.ts) | 匿名追问通过请求头授权，手机端提交失败保留输入且可重试，登录后可选偏好，退出后清除。仅使用测试账户 |

## 本地回归

Python 3.13.5 全量 720 项通过，耗时 76.05 秒，较 P1.5 增加 69 项。独立 PostgreSQL 17.12 复跑审核、采样、候选和重排 101 项，另复跑持久索引 24 项。这些是全量套件的子集，有些为纯计算用例，不重复计数。Ruff、格式校验及 OpenAPI 28 路径同步检查通过。关键词与 BM25 各通过原 23 条用例。原 40 条目录报告与固定文件逐字节一致。

Node 24.13.1 下前端单元 34 项、Chromium 浏览器 30 项通过，类型检查、格式检查和生产构建通过。锁定的 Next.js 16.4.2 在本地构建时发出安全升级提示并中止，原命令重试成功后警告仍在。本次没有升级依赖，也没有将构建通过视作安全问题已解决。

## GitHub Actions

[分支 CI](https://github.com/volcano-code/PlayMatch/actions/runs/48958450120) 和 [PR CI](https://github.com/volcano-code/PlayMatch/actions/runs/48958463775) 的三个任务均通过。下表取自分支 CI。

| 任务 | 核对结果 |
| --- | --- |
| [Python 与 PostgreSQL](https://github.com/volcano-code/PlayMatch/actions/runs/48958450120/job/150581839073) | 720 项通过，80.88 秒。持久索引复跑 24 项，审核、采样、语义召回、重排专项复跑 101 项。四组 BM25 结果比对、旧基准、数据库迁移、账户任务重启和 OpenAPI 检查通过 |
| [前端构建与浏览器](https://github.com/volcano-code/PlayMatch/actions/runs/48958450120/job/150581839123) | 单元测试 34 项，Chromium 30 项通过，浏览器测试耗时 49.3 秒 |
| [容器启动](https://github.com/volcano-code/PlayMatch/actions/runs/48958450120/job/150581838847) | 同源 API、48 款目录及分页、独立 worker、合成通知、Steam 身份和资料导入到检索流程均通过 |

[分支源码归档](https://github.com/volcano-code/PlayMatch/actions/runs/48958450139)和[PR 源码归档](https://github.com/volcano-code/PlayMatch/actions/runs/48958463745)通过。CI 没有下载或调用 BGE 模型。真实模型对照、[桌面和手机追问截图](recommendation-p2.md#继续一次推荐)均在本地完成，未发布数据库、原始令牌或模型权重。
