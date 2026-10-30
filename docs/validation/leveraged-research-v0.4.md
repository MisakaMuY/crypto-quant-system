# 杠杆永续研究模型与按币池抽样（v0.4）

【Claude】承接 PR #33。Codex 额度用完后，由 Claude 接手本轮剩余工作，见 PR #33 的交接评论。决策记录见 [0008](../decisions/0008-回溯按逐仓杠杆计算.md)。

Misaka 在沟通区 #23 的更正："回溯要按杠杆永续来算，不再用无杠杆口径。"本版把这件事落到验证核心、批次报告和界面上。**仍然只是研究回放**：不连账户、不读密钥、不下单。

## 1. 仓位怎么算（`SimulationConfig.sizing_mode = "RISK_BUDGET"`）

| 设置 | 允许范围 | 默认值 | 含义 |
|---|---|---|---|
| `risk_fraction` | 0.001–0.01（0.1%–1%） | 0.01 | 打到止损时亏掉的本金比例。超过 1% 核心直接拒绝（AGENTS.md §3） |
| `exchange_leverage` | 1–100（决策 0009，原为 1–5） | 3 | 逐仓杠杆，决定这笔仓位要占用多少保证金 |
| `gross_leverage_cap` | 1 至 `exchange_leverage` | 3 | 名义仓位上限 = 本金 × 这个值 |
| `maintenance_margin_rate` | 大于 0，且小于 1/杠杆 | 0.005 | 维持保证金率。**研究假设，未按欧易分档核实** |
| `margin_mode` | 只能是 ISOLATED | ISOLATED | 只做逐仓 |

仓位数量 q = min(本金 × 风险比例 / 每张止损亏损, 本金 × 杠杆上限 / 入场价)，再按数量步长向下取整。每张止损亏损包括价差、双边手续费和止损滑点。所以：
- 止损近 → 按风险算出的仓位大 → 被杠杆上限截住，实际亏损**小于** 1%；
- 止损远 → 仓位小，杠杆用不满。

核心的默认 `SimulationConfig()` 仍然是旧的无杠杆 `FIXED_CAPITAL`，保证旧案例和 Codex 的测试不受影响。**界面和示例配置 `examples/leveraged-research-config.json` 默认用 3 倍、1% 风险。**

## 2. 强平（逐仓、线性 USDT 本位）

开仓时用实际成交价 E 计算强平价（保证金 = 名义 / 杠杆 L，维持保证金率 mmr）：

- 多：`E × (1 − 1/L) / (1 − mmr)`
- 空：`E × (1 + 1/L) / (1 + mmr)`

规则：
1. **止损必须在强平价之前触发**：多单要求止损 > 强平价，空单要求止损 < 强平价。这一条在**读取任何未来 K 线之前**检查：用入场限价（允许的最差成交价）计算强平价。限价都满足的话，任何实际成交价都满足。不满足就不开仓，状态 `REJECTED`，原因 `STOP_BEYOND_LIQUIDATION`。没有开仓、现金流为零，这个零是已知的。
2. 持仓中，如果某根 K 线**跳空穿过强平价**（按现有止损跳空逻辑，按开盘价离场，算出来的亏损 ≥ 保证金），按逐仓规则**最多亏掉这笔保证金**：原因 `LIQUIDATED`，同时标注 `LIQUIDATION_FEE_NOT_MODELED`。
3. 没有建模的部分：分档维持保证金、强平手续费、资金费对逐仓保证金的侵蚀、自动减仓（ADL）。这些都是已知限制。

3 倍杠杆时，多单的强平价大约在入场价下方 33%。5 分钟级别的止损一般只有百分之零点几到百分之几，所以正常情况下碰不到强平。这一条是**红线保护**，不是常态。

## 3. 结果新增字段（`ReplayResult`）

| 字段 | 含义 | 未开仓时 |
|---|---|---|
| `notional` | 名义仓位（USDT） | null |
| `margin` | 逐仓保证金 = 名义 / 杠杆 | null |
| `effective_leverage` | 实际杠杆 = 名义 / 本金 | null |
| `liquidation_price` | 开仓时的强平价 | null |
| `risk_amount` | 1R = 数量 × \|入场 − 止损\|（USDT） | null |
| `r_multiple` | **模型** R = 模型盈亏 / 1R，只在 CLOSED 时有值（资金费可能没定价） | null |
| `net_r_multiple` | **净** R = 净盈亏 / 1R，只有净成本完整时才有值（按 DeepSeek 在 #33 建议的定义） | null |

`modeled_return` / `net_return` 仍然是占本金的比例。所以每笔结果同时有"**占权益百分比**"和"**R 倍数**"两种口径，并且都分成"模型"和"净"两档。资金费没有定价时，净收益和净 R 都保持 null，不补零。

## 4. 批次报告新增 `modeled_r`

`BatchReport.json` 的 `summary` 和每个分组都多了 `modeled_r`，只统计已完成（CLOSED）的交易：

`trades`、`win_rate`、`mean_r`、`median_r`、`average_win_r`、`average_loss_r`、`payoff_ratio`（盈亏比）、`profit_factor_r`、`worst_r`、`best_r`、`longest_losing_streak_in_job_order`、`liquidations`、`max_effective_leverage`。

- `basis` 固定为 `MODELED_CASHFLOW_FUNDING_MAY_BE_UNPRICED`：这些都是**模型现金流**，可能没算资金费。
- R 把不同币、不同仓位的结果放到同一把尺子上，适合拿来**审查和比较两代策略**，但 `ranking_allowed` 仍然是 false，不能当准入成绩。
- "最长连亏"按批次里任务的顺序数，不是时间顺序的账户曲线。
- 每行和每个分组都带 `sizing_mode`，分组键也包括它。无杠杆（FIXED_CAPITAL）和按风险定仓（RISK_BUDGET）的结果绝不混在一起统计（DeepSeek 在 #33 的建议）。

## 5. 按候选币池抽样（解决 `HISTORICAL_UNIVERSE_NOT_VERIFIED`）

数据模块的 `python -m data pool` 会生成每月候选池（[docs/data/universe.md](../data/universe.md)）：按**当时**的成交额排前 50，包括后来下架的币，只做加密币并保留黄金。`pool-candidates` 把它转成 Codex 的候选窗口格式：

```powershell
python -m validation_core pool-candidates --pool D:/Claude-Codex-Deepseek/crypto-quant-data/binance_um/universe/pool_top50_2021-01_2026-09.csv --first-month 2021-01 --last-month 2024-12 --split TRAIN --history-days 21 --eval-hours 6 --per-symbol-month 1 --seed 7 --output candidates-train.json
python -m validation_core sample-generation --candidates candidates-train.json --count 30 --seed 7 --generation 1 --code-version <提交号> --universe-source pool_top50_2021-01_2026-09 --config docs/validation/examples/leveraged-research-config.json --cost-profile docs/validation/examples/venue-cost-unverified.json --output generation-1.json
python -m validation_core run-generation --spec generation-1.json --output research-runs/generation-1
```

规则：
- 决策时间 T 落在月份 M，**只能抽 M 月池子里的币**。池子只用 M 之前的数据排名，所以抽样本身不用到未来信息。
- T 是按种子抽的 5 分钟时间点，并保证**整个评估窗口都落在 M 月内**。历史窗口最长 28 天，正好落在数据模块已经下载的"前一个月"里。
- 只能用于研究切分（TRAIN / VALIDATION / REGRESSION），SEALED_OOS 仍走独立的封存流程。
- 建议按时间切分：比如 2021–2024 做 TRAIN，2025 做 VALIDATION，2026 留作封存。具体切法由 Misaka 决定，不在代码里写死。

## 6. 界面

「历史回溯验证」页的表单新增了这几项：
- **策略**：P01 双向即时 / P01 双向条件 / P01 只做多（第一代）；
- **每笔风险**：0.1%–1%；
- **杠杆上限**：1–100 倍，默认 3 倍；旁边实时显示该杠杆下的强平距离。

每次运行都会在运行目录里写一份 `config.json`，作为这次运行冻结的设置。结果区新增了"仓位"（名义仓位、保证金、实际杠杆、强平价）和"R 倍数"两项。

## 7. 验证

- 新增 `tests/validation_core/test_leverage.py`，覆盖：
  - 强平公式（多、空）；
  - 止损在强平价之外时拒绝开仓；
  - 跳空穿过强平价时只亏保证金；
  - 普通跳空止损不误判成强平；
  - 风险 / 杠杆 / 维持保证金的红线范围；
  - R 统计；
  - 杠杆批次；
  - 按币池抽样（只用当时的池子、不跨月、拒绝不安全的请求）。
- 本地桥接新增端到端测试 `test_leveraged_risk_budget_runs_through_local_bridge`。
- 界面测试覆盖红线校验、config 写入和新字段显示。
- 在 Misaka 的 Windows 机器上，用 BTCUSDT 2024-01-22 的真实数据跑完三种策略的四个步骤。这个时间点三种策略的判断都是"不交易"，这本身就是有效结果，没有为了看到成交而换时间点。
