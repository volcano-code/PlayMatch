# P2 推荐实验与操作步骤

检索默认使用 BM25，无需模型或密钥。证据重排、偏好排序可以分别开启，两者默认关闭。语义召回由部署者单独配置。默认 48 款目录和原有的 23、40 条开发用例均未更改。

## 继续一次推荐

例如，输入“两人在线合作，必须中文”。当前目录没有可靠的精确人数证据，界面允许勾选“不再限定人数”。提交后，人数限制解除，在线合作与中文要求仍生效。还可以补充“不要恐怖”。更换平台、已有预算或合作方式时，请点击“重新设置条件”。

下图来自本地 390 像素宽度的实际推荐页面。第三轮加入“不要恐怖”后没有匹配结果，界面保留已有条件。可对照[桌面端第三轮](screenshots/p2-desktop-round-3.png)。

| 第一轮 · 勾选取消人数，尚未提交 | 第二轮 · 已解除人数，保留中文和在线合作 |
| --- | --- |
| ![第一轮勾选不再限定人数](screenshots/p2-round-1.png) | ![第二轮保留其余条件](screenshots/p2-round-2.png) |
| **第三轮 · 补充排除恐怖内容** | **第四轮 · 补充解谜，达到上限** |
| ![第三轮继续征询线索](screenshots/p2-round-3.png) | ![第四轮可以重新设置条件](screenshots/p2-round-4.png) |

每轮向 `POST /api/v1/runs` 提交独立请求并生成新的 `Idempotency-Key`。重试同一份请求时复用它。匿名用户保留原浏览器 Cookie，用上一轮的 `access_token` 作为 `X-Run-Token` 请求头，后续读取新任务及再次追问时使用新任务自己的凭证。登录用户使用同一账户的会话并沿用原有写请求保护。凭证不能放入 URL 或 JSON。

首轮示例

```json
{"query":"两人在线合作，必须中文","country":"CN","rerank":true}
```

第二轮示例（将 UUID 替换为上轮返回的 id）

```json
{"parent_run_id":"a3dd1f51-16f6-4231-a6f2-529279f7b3dc","query":"保留在线合作，不要恐怖","release_player_count":true,"rerank":true}
```

- 只允许继续 `completed` 或 `partial` 任务。每条分支含首轮最多四轮，追问 2–300 个字符。展示澄清问题不会自动发起下一轮或询价。
- 后端从有权访问的父任务中继承地区、已有预算、已拥有排除设置及筛选条件。客户端不能上传历史记录。未设置预算时可在文本中补充。只有显式的 `release_player_count=true` 可以解除原来的多人数量要求。识别到冲突的修改会返回 422，状态或轮次不符返回 409。规则解析覆盖有限，提交后请查看本轮条件。
- 每次请求分别指定 `rerank` 和 `personalize`。页面会按当前勾选项提交。匿名请求开启 `personalize` 返回 401。`intent.turn` 和 `intent.clarification` 说明轮次与可补充条件，`query` 只显示本轮文本。
- 历史文本和继承条件作为新任务快照写入数据库。若部署者开启 LLM，意图解析仅传当前一轮的查询。向量检索使用按轮拼接的检索文本，配置外部向量服务时可能向其发送前几轮原文。偏好统计在本地计算，原始投票、画像与父任务令牌不写入公开事件或检查点。

## 排序与说明

先执行平台、语言、合作、排除等硬条件，启用任一排序选项时再处理前 32 个合格候选。排序后至多取 5 款进入预算检查。自 P4.3 起可查[中国区人民币标价](regional-prices-v09.md)。价格或激活资格未知时不会声明预算已满足。

| 开关 | 对排序的影响 | 可观察字段 |
| --- | --- | --- |
| `rerank` | 本地规则 `evidence_v1` 按标题、别名、主题和检索词覆盖加分。没有额外模型调用 | `intent.reranker`、`rerank_pool_size` 与逐条理由 |
| `personalize` | 账户本人直接喜欢或不喜欢的游戏优先应用 ±10% 调整。相近类别每个净票单位 ±2%，总幅度上限 6% | `intent.personalized` 表示候选池是否实际得到过调整，冷启动可为 false |

证据加分以候选最高基础分为单位。对规范化的名称或别名完全匹配加 0.35，主题覆盖最高 0.20，词项覆盖最高 0.10。主题加分还会乘以候选相对最优的细节词覆盖比（分子分母各加一）。有负向要求时只用解析出的正向主题计算词项覆盖，避免给排除项加分。同分保留原顺序。

相近类别统计按游戏 ID 排序选取最多 64 个有效投票目标，只读取可推荐资料中的主题和类型，各保留最多 32 个净票绝对值最高的标签。同一标签避免跨字段重复计算。已拥有不视为喜欢，排除及自相矛盾的投票不提供正向信号。仅有语义相似且缺乏相关词项或主题证据的候选不会单靠个人偏好上升。关闭偏好排序时仍保留原检索器对该游戏自身反馈的处理，开启后在硬过滤后统一调整一次。

## 持久索引升级

1. 备份数据库，停旧 API 与 worker，用新版本 API 迁移至 `0013`。从 `0011` 起，`embedding_pointer` 新增可空的 `search_revision` 与 `manifest_hash`。旧检查点会按原条件重新计算。仅用 BM25 时无需建索引。
2. 按[持久索引配置](catalog-index-v03.md#2-持久索引配置与操作)为 API、worker 和命令行设置同一数据库、端点、模型及不可变版本，选择 `RETRIEVAL_MODE=indexed_hybrid`。用下列命令查看当前指针和可选快照。

```sh
uv run python scripts/semantic_index.py status
uv run python scripts/semantic_index.py list
```

3. 超过候选上限的旧索引会显示过期。小目录沿用全量指纹校验。若 ready 快照仍匹配，使用查到的 `active_index_id` 及 `generation` 重新激活。此操作会完整校验向量和目录，成功后写入指针，无需重新编码。若有并发切换，请先重新核对状态。

```sh
uv run python scripts/semantic_index.py activate "$INDEX_ID" --expected-generation "$GENERATION"
uv run python scripts/semantic_index.py status
```

4. 如果目录或模型不匹配，确认允许把目录文本发送给指定服务后，再运行 `uv run python scripts/semantic_index.py build --allow-network --activate`。核对状态后启动新版 worker。`ready` 只表明索引元数据就绪，未探测服务。回滚可以重激活兼容的 ready 快照，也可把 API 和 worker 切回 BM25。

配置 `RETRIEVAL_CANDIDATE_LIMIT` 控制单轮载入的候选正文数量，默认 256，允许 32–512。有效目录未超过上限时沿用原小目录路径。超过上限时，默认路径先按 SQL 词项召回。启用持久索引后按以下步骤执行。

1. 核对目录版本、有效游戏 ID、模型和激活时的校验清单，用 SQL 预筛硬要求。全部排除时返回 `retrieval=hard_filter_only` 和 `query_embedded=false`，不会请求向量。
2. 释放数据库连接，最多编码一次查询。重新检查索引和目录，以 32 行为一批校验向量，精确计算合格游戏的余弦相似度。此路径最多支持 5,000 款，成本随目录线性增长，未使用 ANN。
3. 对词项与达到 `SEMANTIC_MIN_SCORE` 的语义 ID 排名分别取前 K，按 `100/(60+排名)` 求和，截断后才载入正文。复用对应分数进行原 BM25 与向量融合，随后再次硬过滤。截断仍可能漏掉相关游戏。
4. `intent.candidate_source=sql_semantic_rrf` 标识合并路径。查看 `query_embedded`、`lexical_candidate_count`、`semantic_candidate_count`、`candidate_count`、`candidate_truncated` 和实际 `retrieval`。若快照缺失、过期、损坏或模型服务不可用，回到 SQL 词项和 BM25，任务标为 `partial` 并显示警告。遇到目录并发变化时放弃本次不一致的读取。

## 复现对照

从仓库根目录执行。脚本使用临时 SQLite，运行时屏蔽 Python socket 连接，不读取用户运行库。报告包括每条查询的返回 ID、候选命中数、排名指标、硬约束违规和模型调用计数。CI 只对比四组 BM25 结果，并用合成向量测试索引行为。

```sh
mkdir -p .state
uv run --frozen --extra dev python scripts/evaluate_p2.py \
  --output .state/p2-offline.json --check-against evals/recommendation-p2.json
```

要复跑全部八组，先在仓库外准备[固定版本的量化模型](https://huggingface.co/Xenova/bge-small-zh-v1.5/tree/75c43b069aac4d136ba6bc1122f995fedcfd2781)。下列两条 curl 只下载模型文件。uv 可能需要下载可选依赖，模型权重不进入源码库。

```sh
models="$(mktemp -d)"
rev=75c43b069aac4d136ba6bc1122f995fedcfd2781
base="https://huggingface.co/Xenova/bge-small-zh-v1.5/resolve/$rev"
curl -fLsS "$base/tokenizer.json" -o "$models/tokenizer.json"
curl -fLsS "$base/onnx/model_quantized.onnx" -o "$models/model_quantized.onnx"
mkdir -p .state
uv run --frozen --extra dev --with onnxruntime==1.32.0 \
  --with tokenizers==0.22.2 --with numpy==2.5.5 \
  python scripts/evaluate_p2.py --model-dir "$models" \
  --output .state/p2-local.json --check-against evals/recommendation-p2.json
```

[本地编码器](../scripts/p2_local_encoder.py)先核对两个文件的 SHA-256，再用单线程 ONNX CPU 逐条编码，按 [BAAI 检索说明](https://huggingface.co/BAAI/bge-small-zh-v1.5)为查询添加中文检索前缀，文档不加。输入截断到 512 个 token，取首个 token 的隐藏向量并作 L2 归一化。每条推理前后检查超时，无法中途打断单条计算。其他硬件或运行时若导致排名变化，应保留输出比对。

[开发集报告](../evals/recommendation-p2.json)仅用于回归。48 款游戏配 32 个候选可触发截断路径，无法模拟数千款真实游戏的相关性分布。四轮交互及偏好隔离另有端到端和合成测试。[P3 已冻结新题集并提供双人盲评工具](evaluation-p3.md)，尚待人工判断。
