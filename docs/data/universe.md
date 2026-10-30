# 候选币池（v0.1）

规则和理由见 [决策 0007](../decisions/0007-候选币池规则.md)，参数在 `config/universe.yaml`。

## 怎么生成

```powershell
# 1. 列出全部 USDT 永续（含已下架）→ {存储目录}/binance_um/symbols.csv
python -m data symbols

# 2. 下载全部交易对的 1d 成交价 K 线（排名要用；约 2 万个小文件，只下各币有数据的月份）
python -m data download --all-symbols --timeframes 1d --kinds trade --start 2020-01

# 3. 生成每月候选池和需要的 5m 币月
python -m data pool            # 默认前 50，2021-01 至上一个完整月份

# 4. 下载候选池需要的 5m 成交价、标记价格和资金费
python -m data download --need D:/Claude-Codex-Deepseek/crypto-quant-data/binance_um/universe/need5m_top50_2021-01_2026-09.csv --timeframes 5m

# （可选）刷新合约分类快照：币安测试网的公开接口
python -m data contracts
```

## 输出文件

都在 `{存储目录}/binance_um/universe/` 下（数据目录，不进仓库）。

**`pool_top{N}_{起}_{止}.csv`**：每个月的候选池。

| 列 | 含义 |
|---|---|
| month | 候选池对应的月份 `YYYY-MM`（UTC） |
| symbol | 交易对 |
| rank | 当月排名，从 1 开始，已去掉被排除的合约 |
| quote_volume | 排名用的成交额：月初之前 30 天的 USDT 成交额之和 |

**`need5m_top{N}_{起}_{止}.csv`**：需要 5 分钟数据的 `symbol,month` 列表，即在池中的月份加上前一个月（预热），不超过上一个完整月份。

## 怎么用（给抽样 / 回溯）

- 案例的决策时间 T 落在月份 M 时，**只能从 M 月的候选池里抽币**。这样抽样只用到了 T 之前就能知道的信息。
- 被排除的合约（股票 / 商品，以及分类未确认的）不会出现在候选池里，也不会进 `need5m`。
- 候选池只说明"这个币当时有资格被抽到"，不说明它的数据一定完整。用之前仍要按 `python -m data check` 的结果处理缺口。

## 分类快照

`data/reference/binance_um_testnet_contracts.csv`：币安**测试网**的 exchangeInfo 快照（2026-10-30），列为 `symbol, contract_type, underlying_type, underlying_sub_type`。`contract_type = TRADIFI_PERPETUAL` 表示股票、ETF、商品等非加密合约。正式盘接口在当前网络返回 451（决策 0005），所以只能用测试网的；测试网查不到的合约，按决策 0007 的规则处理。
