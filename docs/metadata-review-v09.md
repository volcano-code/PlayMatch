# P1.4 多来源资料审核

操作员可以先采集一批 AppID，核对每款游戏的资料与字段证据，再批准针对指定数据库的一份写入计划。入口是 `scripts/metadata_review.py`，没有新增公开写入接口。既有 `metadata_worker --once` 会直接写库，旧 IGDB 工具仍使用自己的文件格式和回执。

## 先跑一个完全离线的例子

在仓库根目录运行。演示使用[合成 HTTP 响应](examples/metadata-review-fixture.json)，不会访问 Steam 或 RAWG。准备脚本只在一个**不存在的目录**内创建 SQLite 数据库、执行迁移并放入两个虚构身份，不读取运行库配置。重复演示时更换目录名。

```bash
uv sync --frozen --extra dev
demo=.state/review-demo
uv run python scripts/prepare_metadata_review_demo.py "$demo"
uv run python scripts/metadata_review.py collect \
  --fixture docs/examples/metadata-review-fixture.json \
  --appid 4100000001 --appid 4100000002 --output "$demo/candidate.json"

DATABASE_URL="sqlite:///$demo/demo.db" uv run python scripts/metadata_review.py preview \
  "$demo/candidate.json" --key demo-v1 --output "$demo/review.json"
cat "$demo/review.json"
```

检查 `candidate.mode`、`target_id`、`key`、`plan` 和 `candidate.items`。示例第一条为 PC 本体，计划新增 Steam Store 和 RAWG 两条来源。第二条是 DLC，预览标记为 `rejected / not_verified_base_game`。核对后将本次预览打印的 **外层 sha256** 粘贴到下面的提示处。候选摘要、整份文件的字节摘要和文档里的历史示例摘要都不能用于这次确认。

```bash
read -r -p '输入已审核的 64 位摘要 ' approved
DATABASE_URL="sqlite:///$demo/demo.db" uv run python scripts/metadata_review.py apply \
  "$demo/review.json" --key demo-v1 --confirm-sha256 "$approved" --allow-synthetic
```

预期回执含 `inserted=1`、`rejected=1`，其他分类为零。原样重跑 apply 会返回同一回执，保留第一次的时间。可对照一次实际演示的[完整审核包](examples/metadata-review-synthetic.json)与[回执](examples/metadata-review-receipt.json)。样例绑定当时的临时库和时间，仅供阅读。

## 三步的权限与副作用

| 命令 | 供应商 HTTP | 数据库 | 输出 |
| --- | --- | --- | --- |
| collect | 必选 `--fixture 文件` 或 `--live`，二者互斥 | 不连接，不迁移，不认领作业 | 不覆盖已有候选文件 |
| preview | 无 | 只读已迁移的 `DATABASE_URL`，不创建目录或数据库 | 不覆盖已有审核包，终端显示摘要和计划 |
| apply | 无 | 事务内复核后按计划写入，失败整批回滚 | 终端输出与数据库保存相同的 JSON 回执 |

- 每次重复传入 1 至 10 个不同的 `--appid`，取值 1 至 4294967295。Steam Store 每个 AppID 顺序请求一次，间隔至少 0.5 秒，HTTP 超时设为 10 秒。仅在明确传入 `--live --with-rawg` 并配置 `RAWG_API_KEY` 时追加真实 RAWG 搜索、最多三个商店链接查询和一次详情请求，每 AppID 最多五次，单次超时 8 秒。Steam 单独最多 10 次，带 RAWG 最多 60 次，整批总时限 90 秒。非本体等单项拒绝不影响其他条目。主来源网络、状态码或协议失败时停止后续请求，整批记录拒绝。整批超时不发布文件。合成 fixture 是否带 `rawg` 决定是否模拟补充。
- 自动 worker 的启用、额度、游标和心跳不参与此流程。手工 live 采集不会预留 worker 的日预算，请先确认调用权限、额度和署名要求。商店端点实测与隔离库验证见 [P1.5](metadata-sample-v09.md)。IGDB 继续使用 `scripts/collect_igdb.py` 与 `scripts/import_catalog.py`。
- 采集读取 `METADATA_REFRESH_SECONDS`，范围 3600 至 2592000 秒，默认 604800 秒。每条有效期从观测时刻起算，整个包在最早一条到期时失效。预览和应用不延期。缺少已同步身份的条目不自动创建身份。演示身份只能留在测试库，CLI 应用合成包还须显式加 `--allow-synthetic`。
- 审核文件包含游戏描述、证据和来源投影。请放在本地受限目录，如已忽略的 `.state/`，避免提交真实审核数据。命令只接收非机密的审核 key，数据库连接与真实凭证由环境提供。输出通过同目录临时文件、fsync 和不可覆盖的原子硬链接发布。

## 如何读审核包

新采集使用版本 2，保留 `playmatch_metadata_candidate` 和 `playmatch_metadata_review` 两个 kind，策略为 `steam-store-rawg-v2`。上面的历史样例是版本 1，仍按原 `steam-store-rawg-v1` 的单次主请求规则校验、预览和重放。两层版本不能混用。

`candidate.http_attempts` 按顺序保存来源、Steam 请求的 AppID、状态码、编码以及读完的响应体字节数和 SHA-256。没有收到响应时状态码为空。未读完时字节数与摘要为空。记录不含请求 URL、请求头或响应正文。合成模式记录的是本地 MockTransport 编码的响应，不能证明曾访问上游。

文件限 2,000,000 字节，UTF-8 JSON，拒绝重复键、非有限数值、类型错配和未声明字段。每层仅排除自己顶层的 `sha256`，对 Python JSON 的排序键、紧凑分隔符、保留 Unicode 的 UTF-8 编码计算 SHA-256。数组顺序有意义，外层包含内层完整摘要。审核 key 为 1 至 100 个 ASCII 字母、数字或 `_.:-`。

`candidate.items` 逐项携带拒绝码，或 `facts`、`payload`、`sources` 和 UTC 观测时刻。离线复算身份、字段、evidence 及来源摘要。Steam 必须是对应 AppID 的 Windows 游戏本体。RAWG 必须返回唯一、准确的 HTTPS Steam 商店身份，失败时保留合格主资料。语言、合作与恐怖信息缺失时保留 unknown。摘要只能校验审核内容的一致性，无法证明供应商真实出具了输入。只批准来自可信采集过程且经人工核对的文件。

`candidate.observations` 标记 `scope=collection` 和 `mode=synthetic|live`，单独记录来源请求、接受、拒绝、跳过、原因、字段覆盖和耗时，不写入 P1.3 质量窗口。来源接受数与数据库新增数分别报告。

| plan.action | 操作 |
| --- | --- |
| inserted / updated | 按完整资料快照更新。核对 changed_fields、added_sources、removed_sources 和 valid_until。额外旧字段或异常来源 ID 以摘要标识，避免回显未知内容 |
| preserved | 保留人工导入或策展资料及其来源 |
| unchanged | 相同观测与相同内容，不续期、不重建词项 |
| rejected | 来源拒绝或缺少身份时跳过。若 blocking 为 true，存在身份冲突、来源重映射或不安全的时间顺序，整批禁止写入 |

## 一致性与恢复

当前预览和应用命令要求迁移到 0011。迁移 0010 创建随机目标标识和独立回执表，并为 AppID 和来源反查建索引。数据库整库克隆会复制目标标识，因此操作员仍需核对实际连接的环境。SQLite 支持本地文件路径，不支持内存库或 URI 参数。预览用只读连接，静止数据库避免创建 WAL 辅助文件并复核文件状态，活动 WAL 通过现有日志取得一致快照。PostgreSQL 预览开启只读、可重复读事务。

审核按条绑定 Steam 身份摘要、资料内容、所有权、有效期、推荐阻断状态和来源映射。无关游戏变化不使审批作废。应用按调度状态、目录锁、升序 Steam 身份取得互斥，复算完整计划，拒绝相关活动处理租约。应用不认领、清理或改写作业。仅写入项设为 `provider_auto` 并解除阻断，后续仍可由 worker 刷新或失效。来源、游戏、检索词项、检索版本、目录版本和回执在同一事务中提交。向量索引沿用目录指纹检查，内容改变后按既有流程重建。

命令成功退出 0。错误退出 2，stderr 最后一行为仅含固定错误码的 JSON。

| 错误码 | 处理 |
| --- | --- |
| invalid_arguments / invalid_key / rawg_not_configured / invalid_input_or_configuration | 检查参数、配置、AppID 和 fixture，勿将密钥作为参数传入 |
| file_error / output_exists / file_too_large / collection_timeout | 检查路径权限，使用新文件名，或缩小批次 |
| invalid_json / duplicate_key / unsupported_bundle / digest_mismatch / invalid_bundle | 丢弃损坏的包，从可信输入重建 |
| invalid_candidate / invalid_observations / invalid_provider / duplicate_appid / invalid_timestamp / future_observation / invalid_expiry / expired_candidate | 核对时钟、身份与来源，重新采集 |
| database_missing / unsupported_database / database_busy / database_unavailable / migration_required | 核对目标库，先独立完成迁移，遇到忙状态稍后重试 |
| invalid_target / wrong_target / target_changed / invalid_plan / active_lease | 确认连接与任务状态，等待 worker 完成并重新预览 |
| approval_mismatch / synthetic_requires_opt_in / key_conflict | 对照已批准的原包和 key。不同内容用新的 key 重新预览。合成数据只允许写入隔离测试库 |
| all_rejected / conflicting_records | 查看逐项 reason，先解决冲突或补齐身份再申请批准 |

若提交后终端断开，使用完全相同的审核包、key 和确认摘要重试。已成功应用的回执即使过期也能重放。切勿自动读取刚生成的摘要直接提交。
