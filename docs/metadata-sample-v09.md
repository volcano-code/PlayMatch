# P1.5 Steam Store 小样本验证

2026 年 12 月 12 日，5 个 AppID 在两次完整采集中均通过 Steam Store 主资料校验。隔离库初次新增 3 款，刷新更新相同的 3 款，每轮都保留了 2 款人工资料。默认目录仍为 48 款。可对照[首次写入核验](examples/metadata-sample-live-initial.json)和[刷新核验](examples/metadata-sample-live-refresh.json)。报告只保留计数、AppID、字段名、时间、分类和摘要。

## 真实请求与身份

使用英语、美国区的 [Steam Store AppDetails](https://store.steampowered.com/api/appdetails?appids=620&l=english&cc=us) 及 [Steam Store featured](https://store.steampowered.com/api/featured?l=english&cc=us)。这些商店端点可能变化。没有使用 Steam Web API Key，未执行 GetAppList 同步，没有访问 RAWG 或 IGDB。使用其他来源前需确认调用、展示和署名条件。

| 步骤 | HTTP 尝试 | 观测结果 |
| --- | ---: | --- |
| 单 AppID 预检 | 1 | `appids=620` 返回 200，28,282 字节，ID、Windows、本体匹配 |
| 同参数改为多 ID | 1 | `appids=620,413150` 返回 400，4 字节 JSON `null` |
| 选样与初次建库 | 2 | 两次 featured 均为 200，三个非策展 AppID 都在 `featured_win` 中 |
| 第一次采集 | 1 | 首次连接未得到 HTTP 状态，`network_unavailable`。整批 5 条拒绝，无写入 |
| 单项排查 | 1 | 620 返回 200，摘要与预检一致 |
| 新一轮人工重试 | 5 | 5 次 200，5 条接受，0 条拒绝 |
| 刷新 | 5 | 5 次 200，5 条接受，0 条拒绝 |
| 清单绑定后独立复核 | 1 | 重新读取 featured，三个身份摘要不变。复用两个原始候选文件离线重新预览、核对和确认 |

合计 17 次 HTTP 尝试，16 次收到响应。两轮有效样本各 5 次，只有 5 个不同 AppID。两个报告来自最后的独立复核库，`preparation_requests=1` 指同一次建库。审核包绑定各自的数据库和时间。复核库与第一套隔离库得到的两份逐项计划完全一致。两次写入各自重放后均返回字节相同的回执，最终均为 5 款、3 条来源、2 张审核回执，worker 作业和质量回执均为零。

多 ID 预检响应 SHA-256 为 `74234e98afe7498fb5daf1f36ac2d78acc339464f950703b8c019892f982b90b`。初次建库的 featured 摘要为 `663f62fbbf99bd1a3655d0272c5b69986ab8a46e0da358d5dd82725be4758fae`。列表会变动，复核时为 25,300 字节，摘要见两份报告。采集失败没有触发 CLI 自动重试。真实样本未触发 429，worker 退避由合成测试验证。

| AppID | 独立参照 | 初次 / 刷新 | 简中 | 合作 | 恐怖 |
| ---: | --- | --- | --- | --- | --- |
| 620 | 策展目录 | 保留 / 保留 | 有声明 | 在线 | 未知 |
| 413150 | 策展目录 | 保留 / 保留 | 有声明 | 在线 | 未知 |
| 2694490 | featured | 新增 / 更新 | 未知 | 在线 | 未知 |
| 4745300 | featured | 新增 / 更新 | 有声明 | 未知 | 未知 |
| 5478190 | featured | 新增 / 更新 | 有声明 | 未知 | 未知 |

五个响应的 AppID 和规范化名称都与参照匹配。每轮来源中，描述、平台、类型、主题均为 5/5，简中 4/5，合作 3/5，恐怖 0/5。缺失保留 unknown。供应商声明未经安装实测，表内字段属于候选资料，人工记录未被覆盖。样本按身份可核查性选择，不能推算全库覆盖率或持续可用性。

两轮采集的逐项 HTTP 响应摘要相同。首次采集后发现两条 `#category_playable_at_your_own_pace`，新采集会在提取时过滤未翻译的 `#category_` 标签。刷新后 2694490 仅证据时间变化，另两款同时清理主题，词项总数由 731 变为 729。每个有效期从各自观测时刻起算，默认 7 天。此次只验证了即时刷新。

## 离线复现

从仓库根目录用 Bash 运行。准备工具只接受尚不存在的目录，忽略运行库配置，建立隔离的 SQLite 库（P1.5 为 0010，当前为 0013）。示例的两份 fixture 都是虚构数据。

```bash
uv sync --frozen --extra dev
mkdir -p .state
sample=.state/sample-demo
ids=(--appid 4100000001 --appid 4100000002)
uv run python scripts/prepare_metadata_sample.py --output-dir "$sample" \
  --fixture docs/examples/metadata-featured-fixture.json "${ids[@]}"
uv run python scripts/metadata_review.py collect "${ids[@]}" \
  --fixture docs/examples/metadata-review-fixture.json --output "$sample/candidate.json"
DATABASE_URL="sqlite:///$sample/sample.db" uv run python scripts/metadata_review.py preview \
  "$sample/candidate.json" --key demo-01 --output "$sample/review.json"
cat "$sample/review.json"
```

确认 `target_id`、`mode`、`key`、逐项资料、来源增删和有效期。应有一款新增并包括两条来源，一条 DLC 拒绝。人工输入本次审核包外层的 `sha256`。

```bash
read -r -p '已审核摘要 ' approved
DATABASE_URL="sqlite:///$sample/sample.db" uv run python scripts/metadata_review.py apply \
  "$sample/review.json" --key demo-01 --confirm-sha256 "$approved" --allow-synthetic
uv run python scripts/verify_metadata_sample.py --sample-dir "$sample" \
  --review "$sample/review.json" --output "$sample/verified.json"
```

预期 `mode=synthetic`，Steam 主请求模拟 2 次、RAWG 模拟 3 次，真实供应商请求为零。apply 会写入一次，verify 仅离线读取身份清单、回执、游戏、来源与词项，在新路径输出核验报告。重复演练用新目录。

## 真实采样

先用一个 AppID 核对响应，再增加到最多 10 个不同 ID。以下示例只查一款策展游戏。准备阶段无需联网，collect 发起 1 次真实请求。

```bash
mkdir -p .state
sample=.state/sample-live
ids=(--appid 620)
uv run python scripts/prepare_metadata_sample.py --output-dir "$sample" --live "${ids[@]}"
uv run python scripts/metadata_review.py collect --live "${ids[@]}" --output "$sample/first.json"
DATABASE_URL="sqlite:///$sample/sample.db" uv run python scripts/metadata_review.py preview \
  "$sample/first.json" --key live-01 --output "$sample/review-01.json"
cat "$sample/review-01.json"
```

预期 620 保留。确认来源及计划后再输入摘要。真实模式无需合成数据开关。

```bash
read -r -p '已审核摘要 ' approved
DATABASE_URL="sqlite:///$sample/sample.db" uv run python scripts/metadata_review.py apply \
  "$sample/review-01.json" --key live-01 --confirm-sha256 "$approved"
uv run python scripts/verify_metadata_sample.py --sample-dir "$sample" \
  --review "$sample/review-01.json" --output "$sample/verified-01.json"
```

- 多 ID 验证请另选新目录，修改两条命令共用的 `ids` 数组。只要存在非策展 ID，准备阶段就额外请求一次 featured。只有 `featured_win` 中精确匹配的单一应用才能作为该样本的发现身份。列表外的 ID 标记 `missing`，不能靠手填 AppID、标题相似或详情响应补造发现证据。样本库不得接入运行服务。
- 样本库目标标识绑定 `identities.json` 的内容和随机数。核验要求同一目标、同一模式和已成功应用的 v2 审核包。报告的 `name_matches` 是辅助复核项，不能替代 AppID。摘要只支持一致性检查，无法独立认证响应来源。
- 刷新时保留同一库，重新 collect、preview、apply、verify，换用新文件名和新 key。先保存首轮核验，再写第二轮。刷新后旧回执仍可重放，但旧报告针对的目录状态可能已过时。
- 网络失败、限流或 5xx 会中止后续 Steam 请求。检查 `observations` 与 `http_attempts`，整批拒绝时不应用。不要循环重试。worker 的限流退避至少 1 小时，普通网络错误从 30 秒起退避。手工采集有独立的 90 秒总时限，不预留 worker 额度。
- 完整审核包、候选与数据库只在本地受限目录保存。排错、RAWG 可选开关及 v1 兼容规则见[审核操作手册](metadata-review-v09.md)。
