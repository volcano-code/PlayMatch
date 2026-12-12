# PlayMatch v0.9 P1.4 验收记录

2026 年 12 月 12 日，分支 `feat/v09-metadata-review-20261212`，[草稿 PR #20](https://github.com/volcano-code/PlayMatch/pull/20) 基于 #19 的 `feat/v09-metadata-quality`。基线为 `c92348ebea68437821b7c7c278bf7595c60bb611`。以下结果对应[源码提交 2646d3e](https://github.com/volcano-code/PlayMatch/commit/2646d3e10bab46034608b8eeaa7baa198efe7ee8)。后续补录验收证据的提交只修改文档。

## 结论与边界

已用合成 HTTP 响应跑通单批采集、只读预览与按摘要确认应用。两个独立测试数据库分别使用 SQLite 与容器内的 PostgreSQL 17.12。未使用运行库，未访问真实 Steam、RAWG 或 IGDB。默认离线目录仍为 48 款，公开 API、TypeScript 和 OpenAPI 形状不变。

## 操作员演示

[操作手册](metadata-review-v09.md)提供可重跑的命令。[合成 fixture](examples/metadata-review-fixture.json) 包含一个 Windows 游戏本体与一条 DLC。模拟 Steam Store 请求 1 次、RAWG 请求 3 次。主来源接受 1 条、拒绝 1 条，RAWG 接受 1 条、跳过 1 条。预览输出新增 1 款和 `not_verified_base_game` 拒绝 1 条。游戏保留 Steam/RAWG 两条来源与字段证据，恐怖属性维持 unknown。

| 验证 | 实际结果 |
| --- | --- |
| SQLite | [审核包](examples/metadata-review-synthetic.json)摘要 `6724245cf50b14ab2462e12ae0b2e7831a0bb3151044b80237ed5a0125a45a50`，[回执](examples/metadata-review-receipt.json)新增 1、拒绝 1，重放输出字节一致 |
| PostgreSQL | 同一候选在另一目标重新预览，审核包摘要 `4cdc924ef536128b8e82e10a31bf122e8c15a1e47557596c653ccfbc8600ea33`。独立查询确认只读、可重复读。应用并重放后查得 1 款、2 条来源、12 个词项、1 张回执，作业和质量回执均为 0 |

## 回归与故障验证

- [文件与 CLI](../services/api/tests/test_metadata_review_cli.py)覆盖禁止覆盖输出、只读 SQL、SQLite 缺库与缺迁移、DELETE/WAL 文件前后比对、活动 WAL 可见性、错误脱敏、篡改、错误确认、重复键、非有限数值、越界及重算摘要后的不实证据。
- [数据库集成](../services/api/tests/test_metadata_review.py)覆盖人工保护、来源重映射、旧时间和同时间冲突、资料或身份变动、并发插入、相同与不同 key 的并发应用、活动 worker 租约、过期与幂等。模拟回执插入失败时，两条游戏和词项已写入事务，回滚后整个目录、来源、版本和回执恢复原状。额外 5,001 条无关记录不会被加载，更新后原向量快照失效。
- [共享写入和迁移](../services/api/tests/test_metadata_review_storage.py)验证 0009 与 0010 间的迁移、旧回执隔离、无符号 AppID 查询索引、写入保护和租约到期。[来源测试](../tests/provider/test_review_collection.py)覆盖 RAWG 不可用、错误身份、非本体、字段归属、图片与证据 URL 和离线复算。
- 新增的 89 项包含 37 项文件与 CLI、30 项数据库集成、12 项存储和 10 项来源测试。PostgreSQL 重跑属于重叠子集。

## 本地检查

| 项目 | 结果 |
| --- | --- |
| Python 3.13.5 与 uv 0.13.5 | 全量 539 项通过，用时 54.07 秒。独立 PostgreSQL 17.12 审核集成复跑 30 项通过，用时 4.57 秒 |
| 代码与契约 | Ruff 检查与格式、git diff --check、只读配置预检、OpenAPI 导出一致性通过，共 28 个路径 |
| 离线开发集 | 关键词、BM25 两种方式均通过原有 23 条，40 条目录评测报告与固定文件字节一致 |
| Node.js 24.13.1 | 类型、Prettier、27 项前端单元、生产构建通过 |
| Playwright | 系统 Chrome 144 运行 27 项，全部通过，34.0 秒 |
| 容器 | 本地 Docker 可运行 PostgreSQL，未安装 Compose 插件，完整容器组由 GitHub Actions 验证 |

第一次本地生产构建因 Next.js 16.4.2 自带的安全更新提示中断。同一锁文件在 CI 模式下重跑成功，工具仍显示警告。本次保留现有依赖。仓库另有 [Next.js 升级提案 #13](https://github.com/volcano-code/PlayMatch/pull/13)，需单独核对升级范围并复测。

## GitHub Actions

源码提交的 [分支 CI 48948028830](https://github.com/volcano-code/PlayMatch/actions/runs/48948028830) 和 [PR CI 48948051836](https://github.com/volcano-code/PlayMatch/actions/runs/48948051836) 三个任务均成功。以下数字取自分支 CI，避免混用两次计时。

| 任务 | 核对结果 |
| --- | --- |
| [Python 与 PostgreSQL](https://github.com/volcano-code/PlayMatch/actions/runs/48948028830/job/150548390480) | 全量 539 项通过，用时 51.46 秒。审核专项在独立 PostgreSQL 复跑 30 项通过，用时 11.49 秒。质量专项 23 项通过。原有导入、索引、队列、提醒、Steam、自动资料、迁移与重启持久化检查通过。OpenAPI 28 个路径一致 |
| [Web 与浏览器](https://github.com/volcano-code/PlayMatch/actions/runs/48948028830/job/150548390113) | 单元测试 27 项通过，无失败或跳过。类型、格式、生产构建通过。Playwright 27 项通过，用时 42.5 秒 |
| [容器启动](https://github.com/volcano-code/PlayMatch/actions/runs/48948028830/job/150548390376) | Compose 配置与构建、同源 API、未观测状态、目录分页、独立推荐 worker、站内通知、合成身份和资料到推荐流程通过 |

CI 还通过了 10 万条合成身份和 1 万条合成资料的容量检查。[分支源码归档](https://github.com/volcano-code/PlayMatch/actions/runs/48948028838) 与 [PR 源码归档](https://github.com/volcano-code/PlayMatch/actions/runs/48948051833) 均成功。文档补录提交的检查可从 PR 的 Checks 页核对。

## 下一步

P1.5 使用独立采样库、已同步的 Steam 身份和明确的供应商调用权限，先试单个 AppID，再验证最多 10 个的实际批量行为。启用 RAWG 前另行确认密钥、额度、授权与署名。分别报告真实请求和入库数量，保留人工资料与未知字段的保护规则。
