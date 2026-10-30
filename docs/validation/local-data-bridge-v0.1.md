# 本地数据读取桥接 0.1.0

【Codex】关联 #11 / PR #14；读取已合并数据 PR #13 的 schema v0.1。实现仅在 validation_core，未改 Claude 的 data 模块，不下载、不联网、不直接读 parquet。

版本提示：本页保留0.1冻结档案的说明。新增生成已升级为 [0.2交易所与费用输入配置](venue-cost-config-v0.2.md)，旧档案继续按0.1解释，不补写交易所标签。

## 可用范围

先完成一个固定5m、100 USDT初始本金、无杠杆的独立P01案例。接口调用 `data.load_klines(..., kind="trade"|"mark", store_dir=...)` 与 `data.load_funding(...)`。数据目录默认由数据模块的 `load_config()` 读取 `config/data.local.yaml` 决定；不在代码中写死。只有显式覆盖时才传 `--store-dir`，下面命令沿用本机配置。

三步有不同职责：

1. **准备案例**：评估器读取预先登记窗口内的历史、未来trade/mark和原始资金费观测，生成规范化JSON及哈希。这一步会接触未来数据，不是分析器预测。
2. **冻结P01**：只读取准备好的manifest、request、config、历史与receipt，不打开未来trade/mark/资金费文件；严格前缀、预热和可知时间检查后冻结。代码策略只收到历史和已知状态。
3. **回放**：先验冻结档案与来源绑定，再读取未来文件、计算模型结果。修改未来文件不会改变已经冻结的信号，但会在回放时报来源哈希不匹配。

准备和规划分开，不等于对操作者的防窥保险库。当前不涉及大模型匿名化；也不证明人或模型从未见过某段历史。此桥接拒绝 SEALED_OOS，最终集继续走封存/关闭研究/释放流程，不通过这个便捷命令绕过。

## 请求与输入

request.json 必须恰好包含 LocalCaseRequest 的全部字段：

| 字段 | 类型 | 含义 |
|---|---|---|
| run_id | string | 唯一案例ID |
| generation | integer | 非负研究代号 |
| seed | integer | 非负、事先冻结的选择种子；本接口不替用户抽样 |
| symbol | string | 与本地数据一致的USDT永续交易对 |
| front_start_ms | integer | UTC历史起点，包含；对齐5m |
| decision_at_ms | integer | 决策T，历史排他终点/评估包含起点；对齐5m |
| evaluation_end_ms | integer | UTC评估排他终点，对齐5m |
| split | string | TRAIN / VALIDATION / REGRESSION；禁止SEALED_OOS |
| code_version | string | 实际冻结代码提交/版本；不要复用旧版本标签 |
| availability_model | string | 必须明确写 BAR_CLOSE_ASSUMED |

P01默认需要至少21天连续5m历史，以及T后至少4小时路径；参数改长持有时评估窗口也必须足够。窗口应在看到结果前登记，不能为找到触发而不断换T并删掉NO_TRADE。

config.json 是 `SimulationConfig` 的完整字段对象（合同0.3）；拒绝缺字段和 `funding_complete=true`，只接受 FIXED_CAPITAL。它的手续费、滑点、合约乘数、数量步长、最小名义等在本桥接中全部属于**研究假设**，不声称是某币的已验证交易所规则。初始本金固定100，无杠杆。parameters.json 必须包含P01完整参数，见插件合同。

## 调用方法

在已安装项目依赖、已有本地数据的原生Windows环境中运行：

```powershell
python -m validation_core prepare-local --request request.json --config config.json --output research-runs/case-001/input
python -m validation_core plan-local-p01 --case research-runs/case-001/input --parameters parameters.json --output research-runs/case-001/plugin
python -m validation_core run-local --case research-runs/case-001/input --frozen research-runs/case-001/plugin/frozen.json --output research-runs/case-001/results
```

`plan-local-p01` 可传 `--last-exit-at-ms`（整数）作当时已知冷却状态，独立初始案例默认null。当前本地便捷入口不接真实宏观背景，默认过滤关闭；若参数明确开启却没有背景，插件按未知不交易。`run-local` 可传 `--consumed`（已有manifest数组文件），沿用核心登记入口，但不因此开放最终集。

上述request/config/parameters文件须由调用者先准备，命令不会猜真实市场规则或自动下载。Claude原先本机下载验收是1m/1h；P01须另有5m窗口，不能把已有其他周期当作满足条件。空历史会明确失败，不偷偷下载或重采样。

已提交一个固定TRAIN工程案例的完整输入和命令，见 [首次冒烟状态](first-local-smoke-status.md)。本环境下载因DNS失败，尚无真实回放结果；该例不能作为封存最终集或策略成绩。

## 产物与哈希

准备目录：request.json、config.json、history.json、trade.json、mark.json、funding-unpriced.json、manifest.json、LocalDataReceipt.json。history是T前最终bar；trade/mark是评估流，二者独立，mark的volume固定null。来源SHA256对应实际写出的规范化JSON字节，包括末尾换行，不冒充原始ZIP哈希。

LocalDataReceipt 包含 bridge_version=0.1.0、manifest_hash、files（以上七个输入文件的原始字节SHA256）以及 quality：请求/实际根数、未定价资金费观测数量、funding_complete=false、limitations数组。各窗口有序且不重复的bar数量可与请求数比较看缺失；历史不连续时插件拒绝，未来/mark缺失由回放报告INCOMPLETE_DATA或截尾。零成交量保留为0，不用来填缺口。

冻结目录沿用插件五个输入档案，并复制 LocalDataReceipt.json；PluginReceipt.files额外包含它的哈希。旧的无本地receipt归档继续可验证。来源receipt和冻结manifest必须与同一准备目录匹配，不能把另一个案例的质量说明贴到本案例。

结果目录沿用 ReplayResult/GenerationReport，并复制该 LocalDataReceipt 供GUI呈现限制。应使用run-local保持这条展示链路；基础run仍可使用，但不会额外复制本地数据质量说明。任何已有输出目录均拒绝覆盖。

## 交易路径暂不提供完整净收益；NO_TRADE 例外

当前数据API未提供以下证据，桥接明确保留限制：

- **当时可知时间**：available_at_ms设为bar结束，只是“当时市场观察者收盘可知”的研究假设，不是测得延迟，也不是月度归档可下载时间。
- **原始精度**：上游是float64，转Decimal(str(value))只能保存上游给出的十进制表示，不能还原已丢失精度。NaN/无穷、无时区、亚毫秒/越界/未对齐、重复/乱序值拒绝，不能静默修复。
- **原始来源与覆盖**：API不暴露ZIP/CHECKSUM证明链或完整月份清单；规范化哈希仅能证明本次导出文件一致，不能证明供应源完整。
- **资金费结算价**：保留原始毫秒时刻、费率、间隔与settlement_mark=null；不取包含结算时点那根bar的未来收盘当结算价，不向下取整篡改事件先后。空表亦不证明没有资金费。该审计流不传为已定价FundingEvent，不产生资金费现金流。
- **交易规则**：仍未知，配置中正数不能替代真实步长、最小数量/名义和生效历史证据。

因此config强制资金费不完整；对于 LONG/SHORT 交易计划，本桥接的净收益/净PnL保持null，模型收益仅含当前可建模部分，不能用于排名、策略准入或宣传。实际建仓后即使目标退出或本次没有被计入资金费，也不会自动升级为完整成本。确认没有建仓的EXPIRED/CANCELLED/REJECTED沿用核心的零现金流处理，不能与数据不足或回放失败混同。

冻结计划 `decision=NO_TRADE` 是既有设计例外：本案没有建立仓位，quantity="0"、ledger=[]、ending_equity等于initial_equity，modeled_return/net_return/modeled_pnl/net_pnl均为十进制字符串"0"，cost_complete=true。此true只说明本案零持仓现金流确定，不表示资金费数据覆盖完整。config.funding_complete和LocalDataReceipt.quality.funding_complete仍为false，limitations完整保留。

GUI应同时展示NO_TRADE状态、已知零收益及数据限制；不能把这个零记为一次盈利交易，不能把其他状态的null显示为0，也不能为了得到NO_TRADE而忽略数据读取或校验失败。完整字段语义见 [核心合同：NO_TRADE例外](contract-v0.3.md#no_trade-的零现金流例外)。

后续Claude补来源/覆盖/结算价及精度合同后，用新桥接版本接入，不回填已冻结旧案例。第一代30币真实评价、连续多笔账户调度及GUI接线仍是后续工作。

## 验证边界

新增测试使用内存合成DataFrame，以及真实data API读取本地合成parquet的命令行全链路；全部离线，未运行用户D盘数据或真实币种策略。还检查规划时禁止读取未来文件、未来文件改写后拒绝回放、毫秒保留、mark缺失、冷却合同继承、错误数据拒绝、receipt改写与最终集禁止。通过接口测试不代表策略有效。
