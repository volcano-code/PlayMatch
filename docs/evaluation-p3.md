# P3 离线评测与双人盲评

目前的[八组基准](../evals/p3-baseline.json)记录了排序摘要、返回覆盖和硬条件检查。[本地计量](../evals/p3-local-measurements.json)记录延迟与模型工作量。**两份真人评分尚未收齐，`human_relevance` 保持 `null`。** 未评分的游戏不能当作负例。

## 先给两位评审各准备一份表

从仓库根目录运行。每条命令使用新的输出目录，避免覆盖以前的工作。`.state` 默认不受 Git 跟踪。

```sh
uv sync --frozen --extra dev
uv run --frozen python scripts/evaluate_p3.py prepare --directory .state/p3-forms
```

`prepare` 使用固定目录生成 `review-A.html` 和 `review-B.html`。无须启动 API、数据库、Next.js 或模型。两份文件各自独立，已内嵌卡片和操作界面。也可以从 GitHub Actions 的 `backend-validation` 构件中取出这两个空白文件。只向每位评审提供自己那一份 HTML，不提供仓库、实验报告、对方的表或分数。

![浏览器离线评审表，未评分](screenshots/p3-review-desktop.png)

[手机端预览](screenshots/p3-review-mobile.png)

1. 两人分别在浏览器打开自己的 HTML。每份有 14 题，每题展示全部 48 款游戏，共 672 项。题目和候选顺序分别打乱，隐藏检索方式、排名、原始编号及划分。评审前不要查看模型输出或讨论答案。
2. 只根据题目与卡片资料判断。点击按钮或按 0–3 打分，左右键翻看，N 跳到未评项。允许撤销、更正和切换题目。进度格可定位具体游戏。
3. 评分过程没有联网请求。**页面不会自动保存**，分段完成时请先导出草稿，确认下载成功再关闭。回到同一份表点击“恢复草稿”。恢复会替换当前进度，已有评分时需确认。
4. 评完所有项目后，填写不含个人信息的独立代号（3–32 位 ASCII 字母、数字、下划线或短横线，以字母或数字开头），勾选本人独立完成的声明，下载最终报告。修改评分或代号后需再次声明。
5. 操作员私下收集 `PlayMatch-A-report.json` 和 `PlayMatch-B-report.json`。不要把草稿、最终报告、代号或私有评审数据提交到仓库。两人身份、未接触排名及独立性由组织者核实，离线工具只能检查自声明和格式。

| 分值 | 判分标准 |
| ---: | --- |
| 0 | 没有相关证据，或与需求明显冲突 |
| 1 | 外围主题相似，关键体验缺少证据 |
| 2 | 核心体验符合，少数细节尚未确认 |
| 3 | 核心体验和重要细节都有依据 |

## 运行无评分基准

```sh
uv run --frozen python scripts/evaluate_p3.py run \
  --check --directory .state/p3-bm25
```

默认执行完整目录和 32 候选上限两种 BM25 路径，各自比较关闭和开启证据重排。`--check` 用提交的八组基准核对所执行的四组，比较全部查询的有序结果摘要、覆盖与硬条件结果，不比较机器相关的耗时。省略 `--check` 可单独观察新实现，不能据此替换冻结基准。

要复跑八组，请按 [P2 本地模型准备步骤](recommendation-p2.md#复现对照)设置 `models` 目录，放入指定的 `tokenizer.json` 和 `model_quantized.onnx`。以下可选命令使用固定版本依赖。下载依赖及模型可能需要网络，评测阶段阻断网络。

```sh
uv run --frozen --extra dev --with onnxruntime==1.32.0 \
  --with tokenizers==0.22.2 --with numpy==2.5.5 \
  python scripts/evaluate_p3.py run --model-dir "$models" \
  --check --directory .state/p3-eight
```

## 收齐两份报告后评分

假设报告放在 `.state/returned`。下面的命令评估四组 BM25。若要评估八组，使用上面的三项 `--with` 参数，在 `score` 之后添加 `--model-dir "$models"`，并换用一个新目录。

```sh
uv run --frozen python scripts/evaluate_p3.py score \
  --reviews .state/returned/PlayMatch-A-report.json .state/returned/PlayMatch-B-report.json \
  --directory .state/p3-judged
```

`score` 先验证文件和每一项评分，再重新运行推荐，强制核对冻结结果。无法传入自选排名。A、B 卷可交换顺序。重复 JSON 键、不同版本或卷别不符、同一代号（忽略大小写）、草稿、未完整覆盖、不属于本卷的候选、布尔值和非整数分数均会被拒绝。输入上限每份 2 MB。若模型与机器差异导致排名变化，应保留材料核查，不得通过改摘要使其通过。

- `report.json` 包含复现结果。人评通过后在 `human_relevance.arms.<组名>.by_split.holdout` 查看主要指标和有效分母，`cases` 查看逐题结果，`agreement` 查看一致率、平均绝对分差及跨相关阈值的分歧计数。报告不含代号或游戏排名列表，仍应按私有数据管理。
- `measurements.json` 记录基准摘要、测量口径与各组计量。人评通过时另含 `scored_report_sha256`，绑定最终评分报告。所有内容摘要均按 UTF-8、键排序、无多余空格的规范 JSON 计算 SHA-256。可用 `playmatch.benchmark.digest` 复算。
- 退出码 0 表示执行成功，1 表示有硬条件违规，2 表示参数、输入、匹配或运行检查失败。输出目录已存在时命令拒绝覆盖。没有真人报告时只运行 `run` 和 `prepare`。

## 题集与指标口径

[冻结版本](../evals/p3-v1.json)在[提交 aa0a3f6](https://github.com/volcano-code/PlayMatch/commit/aa0a3f6588b3c1d23381014b055544cf3fff2d8e)确定。独立的模型会话只接收中文 PC 玩法发现题的写作要求，没有接触仓库、旧题、排序或目录，全部 14 条按原顺序保留。最前两条为校准题，余下 12 条为留出题。题目有非典型需求，也允许没有合适的游戏。10 条硬条件探针另由开发者根据目录字段编写。

检查会拒绝与旧 23、40 条开发集规范化后相同的查询、重复题号及已有的同名题族。规范化使用 NFKC、大小写折叠并只保留字母和数字，不能保证语义完全不重叠。题目已公开，来源为模型起草，目录本身也有人工整理的描述与标签。不能据此推断真实玩家分布，或在调参后继续将同一组题称为未见样本。

每位评审看完整目录，两个整数分的算术均值为最终等级。按 K 为 1、3、5 分别计算以下指标。

| 指标 | 单题计算 | 宏平均的分母 |
| --- | --- | --- |
| Recall@K | 前 K 命中数除以全目录均分至少 2 的游戏数 | 至少一款达到 2 分的题目 |
| MRR@K | 前 K 首个均分至少 2 的游戏名次的倒数，未命中为 0 | 同上 |
| nDCG@K | 各名次用 `(2^均分 − 1) / log₂(名次 + 1)` 累加，再除以全目录理想排序的同一指标 | 理想增益大于 0 的题目 |

指标分母为零时输出 `null`。有合适游戏但推荐为空时得 0。只有弱相关游戏的题目可能计入 nDCG，却不计入 Recall 或 MRR。划分结果分开报告，校准题不混入留出题主指标。

硬条件探针对 48 款资料逐一检查，用预先写明的要求判断，独立于引擎输出的意图。查询违规率按至少一条违规的探针数除以 10，结果违规率按违规游戏条数除以返回条数。同一游戏可违反多个条件，只计一条违规。另列 `empty_despite_eligible`，避免全空结果掩盖漏召回。`binary_eligibility_only` 以满足要求为 3、其余为 0，衡量前列覆盖了多少符合条件的资料，不能代替人工相关性评分。
