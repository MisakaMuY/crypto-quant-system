# 本地桥接0.2：交易所与费用输入配置

【Codex】关联#11 / PR #14，按已合并决策0006和P01修订4执行。目标交易所为欧易（OKX）；当前历史读取仍是币安USDⓈ-M公开数据。

## 配置边界

回放算法与SimulationConfig合同仍为0.3.0，没有硬编码欧易手续费或8小时资金费。新本地案例使用bridge_version=0.2.0；旧0.1.0档案仍按旧合同读取，不补写OKX标签、不覆盖旧结果。

- 手续费数值仍在完整config.json的 `taker_fee`（decimal string，每次成交的名义金额比例）中；当前模型开/平仓使用相同taker假设。改该数值无需改算法，config哈希随之变化。已有示例数值是研究假设，不是已核实的欧易账户费率。
- 资金费不当成固定“手续费”。`UNPRICED`保留原始观测但不计算现金流；`EXPLICIT_EVENTS`读取调用者提供的事件数组，每个事件含实际/情景结算时刻、带符号费率、结算mark。切换费率、时刻、结算价仅改数据文件，无需改回放代码。
- `funding_interval_ms`可为null或任意正整数；只记录登记的间隔，不据此生成结算事件、补零或证明覆盖。可变间隔/逐次费率应由事件本身表达，不将8小时写死，也不把年化利率直接当单次结算费率。

标记execution_venue=OKX不等于已实现OKX下单。BTCUSDT仍是币安数据标识；OKX产品ID、合约乘数、数量单位、最小订单和真实止损字段仍待核实，没有自动转换或交易客户端。P01当前mark止损仍是研究模型。

## VenueCostProfile字段

完整profile JSON必须恰好包含以下字段，不静默补遗漏键：

| 字段 | 类型 | 含义/校验 |
|---|---|---|
| profile_id | string | 非空研究配置标识 |
| market_data_venue | string | 当前适配器固定BINANCE_USDM；禁止把币安行情改名OKX |
| execution_venue | string | OKX或BINANCE_USDM；当前默认OKX，仅目标标签 |
| fee_venue | string | OKX / BINANCE_USDM / UNVERIFIED；费用情景来源声明，不是自动核验 |
| fee_source_uri | string | 非空费率来源/假设说明；数值只在SimulationConfig.taker_fee中，避免双重配置 |
| funding_mode | string | UNPRICED或EXPLICIT_EVENTS |
| funding_venue | string | OKX / BINANCE_USDM / UNVERIFIED；被定价资金费输入的情景来源 |
| funding_source_uri | string | 非空资金费/结算价来源或情景假设说明 |
| funding_interval_ms | integer/null | 正整数毫秒间隔或未知；不是覆盖证明 |

不传profile时使用已保存到示例文件的默认研究配置：币安历史、OKX目标、手续费来源未核实、资金费未定价、间隔未知。不能在没有成本来源的情况下自动把通用默认值宣称为欧易数值。

准备阶段另外读取的原始未定价资金费观测始终来自当前币安data API；quality中的raw_funding_observations_venue单独固定BINANCE_USDM。外部OKX情景事件不会把这份原始观测改名。

## 命令行

```powershell
python -m validation_core prepare-local --request request.json --config config.json --cost-profile docs/validation/examples/venue-cost-unverified.json --output research-runs/new-case/input
```

若事先准备了外部资金费与结算价事件文件，则使用显式事件profile：

```powershell
python -m validation_core prepare-local --request request.json --config config.json --cost-profile docs/validation/examples/venue-cost-external-template.json --funding-events external-funding.json --output research-runs/new-scenario/input
```

external-funding.json必须是FundingEvent数组，每项恰好包含timestamp_ms（非负整数UTC毫秒）、rate（十进制字符串，正负按核心多空现金流语义）、mark_price（正十进制字符串）。时刻须在[T, evaluation_end)中、有序且唯一，不取整。数组允许为空，但只表示调用者交了空文件，不证明没有资金费。

模板profile显式标为未核实情景，既没有真实费率，也不提供虚构的OKX结算数据。应在新案例创建前填入真实来源或明确假设；不得把模板当作交易所参数验收。缺文件、模式不匹配、重复/越界事件会在data API调用前拒绝。UNPRICED模式即使收到空数组，也拒绝悄悄丢弃该文件。

后两步仍是 `plan-local-p01 --case ... --parameters ... --output ...` 与 `run-local --case ... --frozen ... --output ...`。冻结步骤不打开trade/mark/funding.json未来文件，回放才核验和读取；不需要给策略增加下单权限。

修改配置、来源或数据应创建新的冻结案例，旧案例不能原地切换。已看过结果的重跑登记为REGRESSION，不冒充新的样本外成绩。原首次冒烟请求绑定0749986/桥接0.1代码；在0.2运行时应重新登记实际代码版本和新run_id，而不是沿用旧标签。

## 归档、结果与限制

0.2准备目录在0.1的七个输入文件之外增加CostProfile.json；显式事件模式再增加funding.json，并作为FUNDING SourceRef进入RunManifest哈希链。所有文件字节哈希在LocalDataReceipt中。费用配置仍由manifest的simulation_config_hash冻结，profile/质量标签由复制到插件档案的receipt绑定；不能把另一来源标签或另一案例receipt贴到已冻结计划。

quality新增cost_profile对象、explicit_funding_input_events数量及raw_funding_observations_venue。与行情来源不一致的目标明确标TARGET_VENUE_DIFFERS_FROM_HISTORICAL_DATA；已声明的费用/显式资金费来源不一致时，再标CROSS_VENUE_COST_SCENARIO。费用来源未知时保留FEE_VENUE_UNVERIFIED。这些标签不是官方费率或私有账户核验结论。

显式事件会进入模型资金费现金流；结算与开/平仓处于同一OHLC不确定区间时，核心仍标记顺序不确定。没有使用未来bar收盘补结算价。

本地桥接两种模式都继续强制funding_complete=false。外部文件不自动补足原始来源、事件覆盖、真实精度和历史交易规则证据；其提供的mark也只是输入值，未核实为真实结算价。因此 LONG/SHORT 交易路径的净收益/净PnL仍为null，模型收益不能作为真实OKX回测、策略排名或准入成绩。完整成本验收待新数据合同，不因profile写了OKX就放行。

冻结计划为 `NO_TRADE` 时，核心没有建立仓位，返回cost_complete=true，modeled_return/net_return/modeled_pnl/net_pnl均为"0"，账本为空、权益不变。这是零持仓现金流的确定性，不是外部成本文件通过了覆盖验收；两种funding_mode都保留config与receipt中的funding_complete=false，以及全部费用来源/跨交易所limitations。核心对确认未建仓的EXPIRED/CANCELLED/REJECTED也可报告已知零现金流，但不能把数据不足或回放失败补零；详见 [核心合同](contract-v0.3.md#no_trade-的零现金流例外)。

验证：配置费率变化、正负资金费现金流、未知覆盖/空文件、未来资金费文件不进入规划、改写哈希拒绝、跨交易所标签、0.1兼容与CLI参数传递均有离线测试；没有访问交易账户或填入欧易实际费率。
