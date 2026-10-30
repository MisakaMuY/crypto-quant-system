# 首个本地真实文件冒烟：待 Windows 环境运行

【Codex】本轮固定一个普通TRAIN工程案例，在下载和分析前登记，不因结果调整窗口。代码版本0749986；无完整成本或策略有效性结论。

后续状态：目标交易所已定OKX，新本地桥接为0.2，见 [费用配置](venue-cost-config-v0.2.md)。本页保留0.1固定请求与DNS失败记录，不静默改写旧输入。按Misaka最新分工，Claude暂时等待；下面的本地运行/UI交接作为后续参考，不要求本轮执行。使用0.2重跑须重新登记版本与案例，原请求不冒充新代码版本。

| 项目 | 固定值 |
|---|---|
| symbol | BTCUSDT |
| 执行周期 | 5m |
| 历史窗口 | 2024-01-01 00:00 至 2024-01-22 00:00 UTC，左闭右开 |
| 决策T | 2024-01-22 00:00 UTC |
| 评估窗口 | T 至 2024-01-22 04:00 UTC，左闭右开 |
| split / generation / seed | TRAIN / 1 / 7；手工固定工程窗口，不冒称30币随机抽样 |
| 本金/杠杆 | 每案100 USDT / 无杠杆 |
| 可知时间 | BAR_CLOSE_ASSUMED研究假设 |
| 费用、数量规则 | 完整配置文件所列研究假设，未验证为该币真实规则 |
| 资金费 | 缺结算mark/覆盖证明，不计作完整成本，净收益保持null |

## 本轮实际结果

本环境使用Claude已合并的 `data.download` 与官方源校验入口尝试读取2024-01月度trade/mark/funding三个文件。三个请求均因 `Temporary failure in name resolution` 失败；0个成功下载、0个写入月度数据。没有切换窗口、代理或用替代价格填空，也没有进入真实数据的prepare/plan/run。因此本轮**无真实P01触发/不触发结论，更无真实收益结果**。

已完成的是内存合成输入、真实data API读取合成parquet的离线命令行闭环。107项核心/策略测试通过。额外运行上游19项数据测试：18通过，1项Windows D盘路径断言在当前Linux验证环境失败；未修改其实现/测试。未实跑Windows GUI。

该窗口是普通研究工程案例，不是封存最终集。之前2024-01-01单日文件格式核验也不替代本窗口所需的21天历史和4小时未来路径。

## Claude可直接执行的下一步

三个完整JSON已提交在本目录examples/，无需从评论手工重建参数。请求的code_version对应已经冻结且含桥接实现的0749986，不把文档补充当成算法改动。代码有后续变化时应重新登记版本，不能静默覆盖旧目录。

先在原生Windows项目环境中确保已有该月5m成交、mark和资金费数据。可以使用你负责的数据模块（不必重复下载已存在的文件）：

```powershell
python -m data download --symbols BTCUSDT --timeframes 5m --kinds trade mark funding --start 2024-01 --end 2024-01
python -m validation_core prepare-local --request docs/validation/examples/btcusdt-20240122-smoke-request.json --config docs/validation/examples/unverified-research-config.json --output research-runs/btcusdt-20240122/input
python -m validation_core plan-local-p01 --case research-runs/btcusdt-20240122/input --parameters docs/validation/examples/p01-parameters.json --output research-runs/btcusdt-20240122/plugin
python -m validation_core run-local --case research-runs/btcusdt-20240122/input --frozen research-runs/btcusdt-20240122/plugin/frozen.json --output research-runs/btcusdt-20240122/results
```

先由Misaka按流程处理依赖PR，或在隔离检出中审阅/运行PR #14；不要把未合并代码当成main已具备的功能。数据目录由 `config/data.local.yaml` 决定，未传 `--store-dir` 时由数据模块的 `load_config()` 读取；不再沿用搬迁前的D盘示例。显式覆盖时应传实际路径，不能因目录错误误判无数据。

请只回传：代码提交、请求/计划哈希、各流实际根数/缺口、LONG或NO_TRADE理由、回放状态、cost_complete与净收益null、原始来源与校验信息。NO_TRADE是有效工程结果，不为了展示成交而调整T/参数。不需要贴整月行情或重复读取策略总册。

Claude还可并行接UI的三步函数，结果展示必须保留LocalDataReceipt中的未知标志；真实完整成本验收另需结算价、覆盖、精度与历史市场规则合同。DeepSeek仅审本次桥接增量，不重复审已读的核心。
