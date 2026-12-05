# 决策流程与如何读 trace / Decision flow and how to read a trace

Ahead of Time · Mistral × ClickHouse · Paris, 5 Dec 2026 · Track 3 (The plant room)

> **中：** 给队友和评委的入门说明，对应 `energytwin/` 里的代码。结果数字以 [README](../README.md) 为准，本文不重复。第 4 节的 trace 树展示的是步骤名称和层级，取自代码；实际顺序由统筹模型决定，耗时和成本请看真实 trace。
>
> **EN:** A primer for teammates and judges, matching the code in `energytwin/`. The [README](../README.md) is the source for result figures; they are not repeated here. The trace tree in section 4 shows step names and nesting taken from the code; the orchestrator decides the actual order, and latency and cost are in the real traces.

## 1. 我们在做什么 / What we are building

**中：** 一个德州电网的"周前计划员"。Timestral 预测 8 个 ERCOT 天气分区未来 168 小时的用电负荷，检查员复核预测和方案，起草员给出检修窗口、负荷转移和增加容量的建议。每条建议都带 q50 和 q90 两个数字，并且由一位具名的真人批准或拒绝。系统不执行任何动作，只记录决定。

**EN:** A week-ahead planner for the Texas grid. Timestral forecasts hourly load for the 8 ERCOT weather zones 168 hours ahead, a Critic checks the forecast and the plan, and a Drafter proposes maintenance windows, load shifts and extra capacity. Every action carries a q50 and a q90 figure, and a named human approves or rejects it. The system executes nothing; it only records the decision.

**中：** 范围说明：计划只基于负荷预测。光伏和风电数据已入库，但来自别的地区和年份，所以不会从德州负荷里扣减，也没有电池调度。

**EN:** Scope: the plan is based on the load forecast only. Solar and wind data are stored, but they come from other places and years, so they are never subtracted from Texas load, and there is no battery dispatch.

## 2. 四个工具各做什么 / What each of the four tools does

| 工具 / Tool | 角色 / Role | 中 | EN |
|---|---|---|---|
| ClickHouse | 记忆 / Memory | 存原始数据、每次预测、回测结果和每条决定；回测指标在 SQL 里计算 | Stores raw data, every forecast, backtest results and every decision; backtest metrics are computed in SQL |
| Timestral | 预测 / Forecast | 8 个分区联合预测，存 7 个分位数（q05 到 q95），即一个范围而不是单个数字 | Forecasts the 8 zones jointly and stores 7 quantiles (q05 to q95): a range, not a single number |
| Mistral Large 4 | 统筹 / Orchestration | 通过工具调用决定下一步交给哪个 agent | Decides through tool calls which agent takes the next step |
| Langfuse | 记录 / Record | 每次运行一条 trace，含每个 agent、SQL、LLM 调用、评分和成本 | One trace per run, with every agent, SQL query, LLM call, score and cost |

## 3. 决策流程 / Decision flow

```text
问题或触发 / Question or trigger
        │
        ▼
统筹 / Orchestrator (Mistral Large 4, tool calls)
        │
        ├─► 数据 agent / Data agent      SQL：历史、各分区设计峰值、最近一次回测
        │                                 SQL: history, each zone's design peak, latest backtest
        ├─► 预测 agent / Forecast agent  Timestral，8 分区，168 小时，结果落库
        │                                 Timestral, 8 zones, 168 h, stored
        ├─► 检查员 / Critic              四项确定性检查 / four deterministic checks
        └─► 起草员 / Drafter             方案 + 检查员带方案复核 / plan + Critic re-check with the plan applied
        │
        ▼
决定记录 / Decision record ─► 3D 孪生 / 3D twin ─► 真人批准或拒绝 / human approves or rejects
```

### 数据 agent / Data agent

**中：** 用 SQL 从 ClickHouse 取历史负荷、每个分区的历史最高负荷，以及最近一次回测的结果。历史最高负荷被当作该分区的"设计峰值"，也就是运行上限的近似值。

**EN:** Uses SQL on ClickHouse to pull historical load, each zone's record load and the latest backtest. The record load is used as the zone's "design peak", a proxy for its operating limit.

### 预测 agent / Forecast agent

**中：** 把 8 个分区作为一个多变量序列交给 Timestral，一起预测未来 168 小时。日历（周末、节假日）和气温可以作为协变量输入。预测连同生成时间和模型大小写入 `forecasts` 表。

**EN:** Hands the 8 zones to Timestral as one multivariate series and forecasts 168 hours ahead. Calendar flags (weekends, holidays) and temperature can be passed as covariates. The forecast is written to the `forecasts` table with the time it was made and the model size.

### 检查员 / Critic

**中：** 检查员是确定性的代码，不是 LLM。它做四项检查，任何一项不通过，结论就是 `BLOCKED_FOR_HUMAN`：

**EN:** The Critic is deterministic code, not an LLM. It runs four checks, and if any one fails the verdict is `BLOCKED_FOR_HUMAN`:

| 检查 / Check | 中 | EN |
|---|---|---|
| `design_peak` | 悲观情形（q90）是否超过该分区的设计峰值 | Whether the pessimistic case (q90) is above the zone's design peak |
| `forecast_range` | 预测区间是否宽到无法据此行动，即 (q90 − q10) / q50 超过阈值（默认 0.35） | Whether the range is too wide to act on: (q90 − q10) / q50 above a threshold (default 0.35) |
| `backtest` | 该分区在回测中的区间覆盖率是否过低（默认下限 60%） | Whether the zone's interval coverage in the backtest is too low (default minimum 60%) |
| `powerflow` | 在全系统 q90 峰值小时跑一次交流潮流，线路负载率或电压是否越限 | AC power flow at the system's q90 peak hour: whether line loading or voltage breaks a limit |

**中：** 关于潮流检查：我们只有分区级负荷，没有真实的线路和变压器数据，所以用 pandapower 自带的 CIGRE 中压基准馈线作为代表性网络。它不是德州电网的模型。

**EN:** About the power-flow check: we have zone-level load only, with no real line or transformer data, so pandapower's CIGRE medium-voltage benchmark feeder stands in as a representative network. It is not a model of the Texas grid.

**中：** `APPROVED` 的意思只是"常规情况，可以交给人签字"，同样不会触发任何执行。

**EN:** `APPROVED` only means "routine, ready for sign-off". It does not trigger any execution either.

### 起草员 / Drafter

**中：** 方案里的数字由确定性的规划代码根据预测算出，LLM 只负责把它们写成文字。三种动作：

**EN:** The numbers in the plan are computed from the forecast by deterministic planning code; the LLM only puts them into words. Three kinds of action:

- **转移负荷 / Shift load** — 中：q90 超过设计峰值时，把超出的部分挪到 24 小时内能容纳它的时段。EN: when q90 is above the design peak, move the excess to a window within 24 hours that can absorb it.
- **增加容量 / Add capacity** — 中：连中位数都超限，或者附近没有可接收的时段。EN: when even the median is above the limit, or no nearby window can take the load.
- **安排检修 / Schedule maintenance** — 中：每个分区一周内余量最大的窗口（默认 6 小时）。EN: the window with the most headroom in each zone's week (6 hours by default).

**中：** 之后检查员带着方案再检查一遍。方案可以把负荷拉回上限以内，但不能让预测变得更确定；这类问题会明确留给人判断。

**EN:** The Critic then checks again with the plan applied. A plan can bring load back under a limit, but it cannot make a forecast less uncertain; those cases are explicitly left to a human.

### 真人批准 / Human approval

**中：** 每次运行在 `agent_decisions` 表里写入一条状态为 `PENDING` 的决定。有人批准或拒绝后，记录下是谁、选了什么。一条决定只能处理一次。

**EN:** Every run writes a decision with status `PENDING` to the `agent_decisions` table. When someone approves or rejects it, the record keeps who did it and what they chose. A decision can be handled only once.

## 4. 怎么读 trace / How to read a trace

**中：** 一条 trace 是一次运行的完整流水账，从提问到决定记录。它是一棵树：缩进表示从属关系，每个 agent 下面挂着它调用的 SQL 和工具。

**EN:** A trace is the full log of one run, from the question to the decision record. It is a tree: indentation shows what belongs to what, with each agent's SQL queries and tools nested under it.

```text
energytwin.run                      根节点：一次运行 / root: one run
├─ orchestrator.turn_1              LLM 调用：选择下一个 agent / LLM call: picks the next agent
├─ agent.data
│   └─ clickhouse.…                 每条 SQL 一步，输入里有 SQL 原文 / one step per query, SQL text in the input
├─ orchestrator.turn_2
├─ agent.forecast
│   ├─ timestral.forecast           预测调用：起点、步长、协变量、模型 / origin, horizon, covariates, model
│   └─ clickhouse.insert            预测落库 / forecast stored
├─ agent.critic
│   └─ critic.evaluate.base         输出：结论和理由 / output: verdict and reasons
│       └─ pandapower.runpp         潮流检查 / power-flow check
├─ agent.drafter
│   ├─ critic.evaluate.with_plan    带方案复核 / re-check with the plan applied
│   └─ drafter.llm                  LLM 调用：把方案写成文字 / LLM call: words the plan
└─ clickhouse.insert                决定记录落库 / decision record stored
```

### 每一步看四样 / Four things to look at in each step

1. **输入 / Input** — 中：这一步拿到了什么（提示词或 SQL 语句）。EN: what the step received (the prompt or the SQL).
2. **输出 / Output** — 中：它返回了什么。EN: what it returned.
3. **耗时 / Latency** — 中：哪一步最慢。EN: which step is slowest.
4. **Token 与成本 / Tokens and cost** — 中：只有 LLM 调用有。EN: LLM calls only.

### 三种读法 / Three ways to read it

**中：** 想确认结果对不对，从下往上读。从最终方案出发，问"这个数字哪来的"，逐级向上找到 `timestral.forecast`，再找到取数的 SQL。方案里的每个 MW 数字都应该能在预测里找到依据。

**EN:** To check correctness, read bottom-up. Start from the final plan, ask where each number came from, and walk up to `timestral.forecast` and then the SQL. Every MW figure in the plan should be traceable to the forecast.

**中：** 想查慢或贵，看耗时和成本里最大的那一项。LLM 调用是 `orchestrator.turn_N` 和 `drafter.llm`。

**EN:** To find what is slow or expensive, look for the largest latency and cost. The LLM calls are `orchestrator.turn_N` and `drafter.llm`.

**中：** 想知道为什么被拦截，打开 `critic.evaluate.base` 的输出，里面逐条列出了理由；再对比 `critic.evaluate.with_plan`，看方案解决了哪些。

**EN:** To see why a run was blocked, open the output of `critic.evaluate.base`, which lists each reason; then compare with `critic.evaluate.with_plan` to see which ones the plan resolves.

### 评分 / Scores

**中：** 每条运行 trace 上挂着这些分数：

**EN:** Each run trace carries these scores:

| 分数 / Score | 中 | EN |
|---|---|---|
| `critic_blocked` | 1 表示检查员拦截并交给人 | 1 when the Critic blocked the run for a human |
| `grid_safety_compliance` | 1 表示应用方案后所有检查都通过 | 1 when every check passes once the plan is applied |
| `uncertainty_attached` | 需要决策的动作是否都带 q50 和 q90 数字 | Whether actions needing a decision carry q50 and q90 figures |
| `backtest_wape_improvement` | 最近一次回测相对朴素基线的改进：1 − WAPE / 基线 WAPE | Improvement of the latest backtest over the naive baseline: 1 − WAPE / baseline WAPE |
| `run_cost_usd` | 本次运行的 LLM 成本 | LLM cost of this run |
| `human_approved` | 有人处理后写入：1 批准，0 拒绝 | Written once a person acts: 1 approved, 0 rejected |

**中：** 其他 trace：`energytwin.backtest`（回测）、`human.decision`（批准或拒绝）、`energytwin.whatif`（假设分析）。

**EN:** Other traces: `energytwin.backtest` (backtest), `human.decision` (approval or rejection), `energytwin.whatif` (what-if analysis).

## 5. 回测：怎么证明预测可信 / Backtest: how we show the forecast can be trusted

**中：** 选取若干个每周的预测起点，每个起点之后的数据都不给模型，让它预测接下来的 168 小时，再与真实值比较。指标在 SQL 里计算，并与朴素基线（上周同一小时）对比。我们报告误差（WAPE）、相对基线的误差比，以及区间覆盖率：声称 80% 的 q10–q90 区间，是否真的覆盖了约 80% 的实际值。

**EN:** We pick a set of weekly forecast origins, give the model no data after each one, have it forecast the next 168 hours and compare with what happened. Metrics are computed in SQL and compared with a naive baseline (the same hour one week earlier). We report error (WAPE), error relative to the baseline, and interval coverage: whether the nominal 80% q10–q90 range really contains about 80% of actual values.

**中：** 一个要说明的限制：带气温的回测用的是事后观测到的气温，相当于"完美的天气预报"，结果偏乐观。实际运行时用的是天气预报，第 4 到第 7 天的不确定性会更大。结果、失误和这个限制的完整说明见 [README](../README.md#backtest-results)。

**EN:** One limitation to state: the backtest with temperature uses observed temperature, which amounts to a perfect weather forecast, so results are optimistic. Live operation would use weather forecasts, with more uncertainty on days 4 to 7. Results, misses and this caveat are set out in full in the [README](../README.md#backtest-results).

## 6. 术语表 / Glossary

| 术语 / Term | 中 | EN |
|---|---|---|
| 分位数 / Quantile (q90) | 预计实际值有 90% 的时候不超过这个数 | The value the actual is expected to stay below 90% of the time |
| 设计峰值 / Design peak | 分区的历史最高负荷，用作运行上限的近似 | A zone's record load, used as a proxy for its operating limit |
| 协变量 / Covariate | 帮助预测但本身不被预测的信息，如气温、节假日 | Information that helps the forecast but is not itself forecast, such as temperature or holidays |
| 零样本 / Zero-shot | 不用我们的数据训练，直接预测没见过的序列 | Forecasting an unseen series without training on our data |
| 回测 / Backtest | 用模型没见过的历史检验预测 | Testing forecasts on history the model has not seen |
| WAPE | 绝对误差之和除以实际值之和 | Sum of absolute errors divided by the sum of actual values |
| 覆盖率 / Coverage | 实际值落在预测区间内的比例 | The share of actual values that fall inside the forecast range |
| 潮流计算 / Power flow | 给定负荷后计算线路负载和电压 | Computing line loading and voltages for a given load |
| Trace | 一次运行的完整记录 | The full record of one run |
