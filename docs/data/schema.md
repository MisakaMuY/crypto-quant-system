# 数据模块字段说明（v0.1）

验证核心、策略、回测**只通过下面两个函数读取数据**，不要直接读 parquet 文件，也不要自己去下载数据。

```python
from data import load_klines, load_funding

bars = load_klines("BTCUSDT", "1m", "2023-01-01", "2023-02-01")  # 成交价 K 线
mark = load_klines("BTCUSDT", "1m", "2023-01-01", "2023-02-01", kind="mark")  # 标记价格 K 线
fund = load_funding("BTCUSDT", "2023-01-01", "2023-02-01")  # 资金费率
```

- 区间是**左闭右开** `[start, end)`。不带时区的时间一律按 UTC 解释。
- 返回的是 pandas DataFrame，按时间升序排列。本地没有数据时返回空表，**不会自动下载**。
- 数据源是币安官方公开数据站 `data.binance.vision`（USDⓈ-M 永续，按月打包）。来源选择的原因见决策 0005。

## 成交价 K 线（`kind="trade"`）

| 字段 | 类型 | 含义 |
|---|---|---|
| `open_time` | datetime64[ns, UTC] | K 线开盘时间。这根 K 线覆盖 `[open_time, open_time + 周期)` |
| `open` / `high` / `low` / `close` | float64 | 开 / 高 / 低 / 收价格，单位 USDT |
| `volume` | float64 | 成交量，单位为**基础币**（例如 BTC） |
| `quote_volume` | float64 | 成交额，单位 USDT |
| `trades` | int64 | 成交笔数 |
| `taker_buy_volume` | float64 | 主动买入成交量（基础币） |
| `taker_buy_quote_volume` | float64 | 主动买入成交额（USDT） |

**使用注意**

- 只有**月度文件发布之后**才能下载到对应月份，所以数据截止到上一个完整月份。当月数据不提供。
- 时间点 T 的决策**只能使用 `open_time + 周期 <= T` 的 K 线**，也就是已经收盘的 K 线。数据模块不替调用方做这一步截断。
- 价格是 float64，用于研究足够；涉及下单数量和金额时，必须按交易所的精度规则重新取整（`AGENTS.md` 第 7 节）。

## 标记价格 K 线（`kind="mark"`）

只有 `open_time`、`open`、`high`、`low`、`close` 五个字段，含义同上。源文件里的成交量字段恒为 0，已经去掉，避免被误当成真实成交量。判断止损是否按 mark 触发时用这份数据。

## 资金费率（`load_funding`）

| 字段 | 类型 | 含义 |
|---|---|---|
| `funding_time` | datetime64[ns, UTC] | 结算时间 |
| `funding_interval_hours` | int64 | 本次结算的间隔，单位小时（常见为 8，个别交易对为 4 或 1） |
| `funding_rate` | float64 | 本次结算的费率，例如 `0.0001` 表示 0.01% |

资金费的符号约定（多头付还是收）由回测 / 验证核心按合约规则处理，数据模块只提供原始费率。

`funding_time` 是币安记录的实际计算时间，可能比整点晚几毫秒（例如 `08:00:00.008`）。按整点对齐时，向下取整到秒即可，不要按精确相等去匹配。

## 已知的源数据问题（实测）

- BTCUSDT 标记价格 K 线**缺了 2023-02-24 一整天**，币安官方文件里就没有这一天的数据；同期的成交价 K 线是完整的。`check` 命令能检测出来。验证或回测如果用到这段时间的 mark 止损，必须标记为"无法确定"，不能用成交价代替。

## 数据质量

`python -m data check --symbols BTCUSDT --timeframes 1m` 会报告以下问题，**只标记、不修补**：缺口（缺了哪些 K 线）、重复、时间没对齐到周期边界、OHLC 关系异常（例如 high 低于 close）、零成交量 K 线。缺失的 K 线**不会**被补成 0 或用前值填充，怎么处理由使用方决定。

## 交易对范围（抽样用）

`python -m data symbols` 会生成 `{存储目录}/binance_um/symbols.csv`，包含数据站上**所有** USDT 永续交易对（**含已下架的**），以及每个交易对有数据的首月、末月和月数。抽样时从这张表里选，可以避免只选"活到今天的币"带来的幸存者偏差。

每个月具体从哪些币里抽，由 `python -m data pool` 按当时的成交额生成，见 [候选币池](universe.md)。

## 暂缺

最小价格变动、数量步长、最小下单金额等交易规则，数据站上没有。等以后有了合规的 API 访问再补，或者手动维护。
