# 500 款 PC 游戏运行目录

P5.1 增加游戏资料和按模式筛选人数，P5.2 把新数据库的默认目录从 48 款扩至 500 款。旧评测仍读取 [48 款冻结数据](../data/catalog-release.json)。Steam 身份目录、可选资料补全和本地运行目录各自计数。

![新数据库的实际覆盖统计](screenshots/catalog-coverage-p5.png)

## 能查到什么

在目录中搜索“黑神话悟空”、英文标题、开发商或发行商。向推荐助手输入“四人联机”或“本地双人”，再打开详情核对模式和来源。不指定合作方式时，人数大于一按在线合作查找。查询“单人”只使用有单人模式依据的记录。

| 新库覆盖 | 款数 | 依据 |
| --- | ---: | --- |
| AppID、名称、发行日期、开发商和发行商 | 500 | 日期取自 Steam 数据快照，可能与其它平台或时区的首发日不同 |
| 列有简体中文 | 498 | 原目录或快照的语言表。沿用 API 字段 `chinese_interface_verified`，不保证字幕、配音或所有版本 |
| 单人 | 438 | Single-player |
| 在线合作 | 182 | Online Co-op 或对应来源说明 |
| 本地合作 | 42 | Shared/Split Screen Co-op 或对应来源说明 |
| 有明确合作人数 | 15 | [19 条分模式来源记录](party-sources-v1.md)，在线 14 条，本地 5 条 |
| 有检索别名 | 384 | 24 款沿用原别名，360 款新增 482 个常用检索词。中文展示名含整理的别名，商店原名也保留 |

同一游戏可计入多种模式。27 款缺少上述三种模式的正向依据。499 款恐怖内容待核验，严格排除恐怖时可能没有结果。具体统计以 `GET /api/v1/catalog/coverage` 为准，包含历史记录。可推荐数量还受停用标记、有效期和检索限制影响。

![星露谷物语手机端模式与人数](screenshots/catalog-details-p5-mobile.png)

人数包含房主。在线和本地分别核对，不用一般多人标签、对战、远程同乐或服务器容量推断人数。仅有上限的资料仅登记该数字。例子是《幻兽帕鲁》收录了 2 人和 4 人，尚未据此认定 3 人。无结果时保持原限制，用户可通过追问明确取消。SQL 和可选持久向量索引在截断候选前检查条件，推荐返回前再校验。实际联机仍需核对版本、跨平台限制、账号和购买资格。

## 数据来源与筛选

- 原 48 款保留 AppID、标题、简介与来源，加入日期、厂商和模式，按正向来源补足未知语言与合作字段。其余 452 款来自 Fronkon Games 维护的 [Steam Games Dataset](https://huggingface.co/datasets/FronkonGames/steam-games-dataset/tree/3465405ac8e9d9761f886a9163c16d84973791f9)。使用 [games.csv 固定版本](https://huggingface.co/datasets/FronkonGames/steam-games-dataset/blob/3465405ac8e9d9761f886a9163c16d84973791f9/games.csv)。快照证据时间 2026-12-20 06:16:18 UTC 指上游文件发布时间，各游戏的实际采集日可能更早。
- 上游[数据卡](https://huggingface.co/datasets/FronkonGames/steam-games-dataset/blob/3465405ac8e9d9761f886a9163c16d84973791f9/README.md)标注 MIT，采集项目为 [Steam Games Scraper](https://github.com/FronkonGames/Steam-Games-Scraper)。保留[作者版权和 MIT 许可声明](fronkongames-license.md)。商标和外链资源归各自权利人。仓库只保存选取的事实字段、中文检索提示和出处，不分发原始 CSV、商店介绍、用户评论、联系方式或图片。
- [生成脚本](../scripts/build_catalog_p5.py)检查输入 SHA-256，核对 Steam 图片路径中的 AppID 和原目录的归一化标题。新增候选要求 Windows、语言表列有简体中文、有类型和分类、标签、开发商与发行商、发行日期不晚于快照日。好评数超过 1,000，差评数小于好评数的 40%，按好评数降序、AppID 升序取样。剔除工具、已标明的退役版本、已识别的测试条目与重复身份。该筛选偏向热门作品，无法证明当前在售、地区可买或版本可激活。
- 新增简介由厂商、类型和社区标签组合。标签用于主题检索，不证明合作人数、中文支持或内容安全。开发商和发行商原始字符串可能包含多个名称，保留完整署名，避免把公司名称中的逗号拆开。实时查价仍按地区独立请求。快照不含价格、游玩时长估算或个人评价。

## 离线复现

从上述固定版本下载 games.csv 到仓库以外的位置，例如 `/tmp/playmatch-games.csv`。在仓库根目录运行以下命令。应用启动和 CI 不需要上游 CSV 或凭证。

```bash
LC_ALL=C uv run python scripts/build_catalog_p5.py /tmp/playmatch-games.csv --output /tmp/catalog-p5.json
cmp data/catalog-p5.json /tmp/catalog-p5.json
uv run pytest -q services/api/tests/test_catalog_runtime.py services/api/tests/test_play_modes.py
```

输入 SHA-256 为 `7ad4cf951d25c6799cd1fc7f76a46ffbdd02e9c8cef71bfe4574ac981787ab40`。[清单](../data/catalog-p5-release.json)记录[快照事实](../data/catalog-p5.json)、[别名](../data/aliases-p5.json)和[人数](../data/party-sizes-v1.json)的行数与摘要。更新时先复核新增和移除的 AppID、来源、标签、别名与人数，重新生成各项摘要并复跑测试。新版本需明确旧种子升级条件。直接替换清单不会刷新已经修改的行。

## 升级与回退

1. [备份数据库](backup-v09.md)，让现有任务结束，停止旧 API 与 worker。P5 沿用 0013，新增字段在 JSON 资料内。升级前保留原版本镜像。
2. 启动新 API。默认目录在既有目录锁和同一事务内导入。补充缺失的游戏，只升级与历史标准载荷和标题完全一致的人工种子。已修改、被停用、带有效期和供应商管理的同 ID 记录保持原样。收藏、目标、反馈和通知仍引用原游戏 ID。重复启动相同版本不会反复重建词项索引。
3. 显式注入目录或配置 `PLAYMATCH_CATALOG_PATH` 时沿用指定来源和同 ID 更新行为，不追加默认 500 款，也不会清空数据库已有的其它游戏。需完全隔离目录时使用独立数据库。
4. 确认 `/readyz` 和覆盖统计，重启相同版本的 worker。采用持久向量检索时按[索引升级步骤](recommendation-p2.md#持久索引升级)重建并激活。自动补全仍需单独启用，新 Steam 资料可保留多个明确模式，现有审核包按原格式重放。
5. 回退时停止新服务并恢复升级前备份和原版本。仅切换镜像不会撤销新增行。恢复备份前处理升级后的新增业务数据。

下一阶段需扩充有来源的合作人数、复核更多游戏身份与区域可用性，并在扩大到 5,000 款前验证刷新、去重、冲突保留和实际检索质量。冻结题集的历史结果不能代表新目录质量。
