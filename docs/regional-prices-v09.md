# PlayMatch v0.9 P4.3 地区报价与预算

## 使用方法

在“购买地区”选择中国大陆或美国。打开游戏详情可以查价、刷新和跳转商店。把最多三款游戏放进对比页，可以并排核对报价来源、查询时间和版本范围。两个地区的预算输入分别保留，切换地区不做汇率换算。重新加载页面恢复推荐时沿用该任务的地区。手动改选后，不显示另一地区的报价说明。

| 购买地区 | 来源 | 金额 | 版本依据 | 目标价与提醒 |
| --- | --- | --- | --- | --- |
| 中国大陆 | Steam 商店，按 Steam AppID 请求 `cc=cn` | CNY，整数分 | 应用页或匹配到的单个购买包 | 自 P4.4 起可单独授权[人民币一次性查价提醒](price-alerts-v05.md) |
| 美国 | CheapShark | USD，整数美分 | 来源商店条目 | 另行同意后才可[主动查价并检查一次性站内提醒](price-alerts-v05.md) |

[手机详情截图](screenshots/price-cn-mobile.png)和[桌面对比截图](screenshots/price-cn-compare.png)均为 P4.3 的合成报价，图中关于人民币提醒的说明已在 P4.4 更新。相同游戏和地区的页面查询可在一分钟内复用，点击刷新可重新查询。查询失败会隐藏旧金额。普通详情、比较和推荐不会开启提醒或写入提醒事件。

## 核对证据

Steam 商店请求仅包含一个目录 AppID、地区、语言和字段列表。不会转发登录会话、用户输入、预算或 Steam 凭据。价格来源是 `store.steampowered.com/api/appdetails`，不依赖 Steam Web API Key、目录同步或资料补全。该接口缺少稳定性承诺，运营方上线前需确认使用范围和目标网络的可用性。参阅 [Steamworks 支持的货币](https://partner.steamgames.com/doc/store/pricing/currencies)和[蒸汽平台说明](https://partner.steamgames.com/doc/store/china)。本功能只观察 Steam 商店人民币标价，不能确认蒸汽平台收录情况。

- 仅接收成功、AppID 精确匹配、类型为游戏且有明确 CNY 整数分标价的结果。免费标记、缺少原生价格、错币种、负数或折后价高于原价均不作为报价。仅当原价为正且明确标注 100% 折扣时才接受零元折后价。格式化金额文本不参与数值计算。
- 每款游戏最多展示一条中国区报价。默认 `edition_scope=app`。只有单个购买包、唯一默认非订阅购买项、包 ID、标题标签与原生折后金额等证据一致才标为 `package` 并展示 `package_id`。多选项或证据不足保留应用页范围。点击来源打开该 AppID 的商店页，不代用户加入购物车或购买。
- `fetched_at` 为本次查询时间。Steam 来源变更时间未知，`source_updated_at=null`。CheapShark 可另有来源更新时间。中国区始终保留 `activation_status=unknown`、`eligible_for_best=false`、`best_offer_id=null`。请在商店核对账号地区、版本内容、激活与结算资格。

## 预算与调用限制

填写预算上限或在描述中写明“预算 50 元”“预算人民币 39.90”“under $10”等可触发查询。单独写“预算 50”按所选地区的货币解释。“不超过”“under”“below”需附货币标记，避免将时间或容量当成金额。文字中识别到的币种与地区冲突时，即使表单填了金额也跳过查询。解析规则不能覆盖所有自然语言，建议使用地区选择和预算框。

每次推荐的预算阶段最多串行查询前五个候选，共用 8 秒时限。来源不可用时停止后续查价，保留已取得的有效结果。中国区会显示已观察的金额、时间和不确定项。高于输入金额时明确提示，缺少版本或激活证据时不会据此剔除游戏或确认满足预算。已有任务结果保存当时的说明，再次打开详情可以另查新价格。

单次 Steam 请求默认最多 4 秒，响应上限 1,000,000 字节。禁止重定向和自动重试。收到 HTTP 429 后按 `Retry-After` 让当前进程暂停请求，缺少有效值时默认 60 秒。不同进程之间不共享限流状态。详情查询沿用每个客户端每分钟 30 次的额度。没有后台轮询或批量价格同步。

## 部署与检查

`STEAM_CN_PRICES_ENABLED` 默认开启。需要停用时，在 API 与推荐 worker 使用的环境中同时设为 `false` 并重启两者。Compose 共用该配置。停用不影响中国区推荐、保存目标价或美国区查价。没有新增数据库表或迁移。

`GET /api/v1/capabilities` 的 `pricing_regions` 显示配置。顶层 `supported_price_countries` 列出已启用地区，旧字段 `pricing_provider` 与 `pricing_currency` 保留美国区默认值。提醒单独看 `price_alerts.supported_price_countries`。`GET /api/v1/providers/health` 的 `steam_store.cn_prices` 只反映配置，不主动查询。

`GET /api/v1/games/{game_id}/offers?country=CN` 返回目录 AppID 和来源。`partial` 表示有标价但资格未核验。`unavailable` 表示已启用但本次取不到可靠价格。`unsupported` 表示已停用，币种为 null。后两种均无报价，不回退到美元。省略地区仍默认 US。

```bash
# 不访问上游
uv run python scripts/probe_providers.py --country CN
uv run pytest tests/provider/test_steam_prices.py services/api/tests/test_regional_prices.py services/api/tests/test_regional_budget.py -q

# 可选的真实只读检查，最多三个 AppID。不要放入自动测试
uv run python scripts/probe_providers.py --live --country CN --app-id 413150 --app-id 753640 --app-id 620
```

探针只记录状态、数量、时间和证据范围，禁用、请求失败或无有效人民币标价时返回退出码 2。查阅[验收记录](validation-v09-p4-3.md)可区分真实查询与离线测试。
