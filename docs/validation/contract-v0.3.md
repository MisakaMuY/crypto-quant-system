# 历史验证核心与 JSON 合同 v0.3

【Codex】关联 Issue #5。范围：第一阶段的单案例离线研究核心与接口。它不是已通过准入的策略，也不是 Binance 撮合、强平或实盘系统。

本轮按 Misaka 在 Issue #5、PR #9 的暂定研究口径修订：默认固定本金、不加杠杆、不套用实盘 1% 定仓；增加持仓总上限、固定种子的批量元数据抽样和独立最终集封存。此前“第 1 条与旧实现一致”的转述不准确：旧版默认按 1% 风险及 3x 名义定仓，本轮才明确分离。合同更新为 0.3.0，不静默读取旧 0.1/0.2 计划；旧档案不覆盖，参数/代码改变另建实验版本。

## 1. 本轮已做与边界

已实现：不可变计划与哈希、读取计划后再读评估数据、校验和、历史前缀、即时/条件意图、单案一仓多空回放、两种明确分离的定仓口径、成本记账、持仓上限、路径标记、滑点情景、旧窗口重叠检查、固定种子批量抽样与最终集元数据封存，以及版本化 JSON 输出。

后续已增加 data 下载/本地桥接、G1 P01 插件与首条GUI单案例链路；双向/两模式和批次报告的研究扩展见 [批次迭代0.1](historical-generation-v0.1.md)。尚未完成历史币池重建、真实30币完整成本验收、完整部分成交与订单状态机、组合共享资金/日亏与连亏熔断、多笔权益曲线与最大回撤、完整真实数据回测报告。批次代码不等于批次实证；当前不连接交易账户、不读密钥、不发订单。

P01 原规格已由 PR #3 合并；G1旧插件与新增研究插件采用各自冻结的策略身份。通用条件模式只支持收盘上穿/下穿指定价格的预设谓词，不使用动态 eval，不等同于原生盘中触价单或所有触发策略。

## 2. Windows 原生运行

从仓库根目录，用 Python 3.11+：

```powershell
python -m validation_core demo --output .\research-runs\demo-001
```

输出目录必须尚不存在。demo 是手工冻结意图的合成夹具，不下载真实币价，不产生预测能力或策略收益证据。再次运行换一个目录，不覆盖旧证据。

通用离线入口：

```powershell
python -m validation_core run --frozen .\input\frozen.json --config .\input\config.json --trade .\input\trade.json --mark .\input\mark.json --funding .\input\funding.json --consumed .\input\consumed.json --output .\research-runs\case-001 --stress-bps 2
```

`--mark/--funding` 按 manifest 声明选择；声明过的数据源必须提供文件。`--consumed` 为以往已消耗 RunManifest 的数组。即使数组为空，程序也不保证研究人员没有见过未来。不要把未提供登记簿等同于新样本证明。

核心仅使用标准库；测试使用 pytest。当前 setuptools 已包含 app/data/relay/validation_core/validation_strategies。只跑核心测试可用 `python -m pytest --confcutdir=tests/validation_core tests/validation_core`，避免 GUI 的全局 conftest 导入；完整 GUI 测试仍须安装其依赖。

## 3. 共同编码约定

- 所有文件为 UTF-8 JSON。字段名大小写固定，合同版本为 `0.3.0`，版本改变时消费者必须明确适配。
- `decimal` 在 JSON 中是有限十进制**字符串**，例如 `"100"`、`"0.01"`，不接受浮点数、NaN、Infinity 或布尔值；整数时间戳才使用 JSON number。
- 时间是 UTC Unix epoch 毫秒整数。区间左闭右开。`known_at_ms` 表示数据可知/事件确认时刻，不把 bar 内某个未知成交时刻伪装成精确时间。
- `null` 必须是 JSON null，不是 `"null"`、0、空字符串或“待定”。三项未校准预测字段在本版本强制为 null。
- 对象下列字段均有明确含义；输入 RunManifest/FrozenPlan/SimulationConfig 的文件入口拒绝未知或漏掉的字段。SourceRef 独立区分成交、标记价、资金费。
- 冻结文件由 `freeze_plan` 独占创建，含 `manifest`、`plan`、`plan_hash`；SHA256 对按 key 排序的紧凑 JSON 计算。配置、来源文件校验和、策略与参数版本在打开未来数据前固定。
- 历史前缀接口仅传 `[front_start,decision_at]` 内已完成且已可知的不可变 bar 副本。它不是恶意 Python 插件的安全沙箱；外部代码仍可能读文件/联网，不能据此宣称对抗恶意策略的严格信息隔离。

## 4. RunManifest.json

当前每个 manifest 对应单案例，批处理以后聚合多个 manifest，不把 30 个各自 100 的案例当一个共享 100 的组合。

| 字段 | JSON 类型 | 含义 |
|---|---|---|
| schema_version | string | 固定 `0.3.0` |
| run_id | string | 不重复的运行标识 |
| generation | integer | 非负代号；不能单靠代号判断盲测 |
| seed | integer | 非负抽样种子，当前保留供批处理使用 |
| symbol | string | 完整产品标识，demo 使用 SYNTHETIC |
| execution_interval_ms | integer | 执行数据周期，首版只允许 60000/300000/900000 |
| analysis_interval_ms | integer | 分析背景周期，为执行周期整数倍；不自动把 1h 当执行周期 |
| front_start_ms | integer | 特征可访问的历史起点 |
| decision_at_ms | integer | 冻结决策的截止 T；必须对齐执行 bar |
| evaluation_end_ms | integer | 评估终点，必须大于 T 并对齐执行 bar |
| split | string enum | TRAIN / VALIDATION / SEALED_OOS / REGRESSION |
| initial_equity | decimal | 本案研究本金，默认 `"100"` USDT；固定本金模式名义及开仓费用不得超出这笔本金 |
| code_version | string | 执行代码版本/提交标识 |
| simulation_config_hash | string | SimulationConfig 的 SHA256；成本等配置不能悄悄变更 |
| sources | array of SourceRef | 同一产品各层数据来源，kind 不重复，必须有成交数据 |

SourceRef：

| 字段 | JSON 类型 | 含义 |
|---|---|---|
| kind | string enum | TRADE_OHLCV / MARK_OHLC / FUNDING |
| uri | string | 来源说明/路径；读取入口按显式文件参数，不自动访问 URL |
| sha256 | string | 原始输入文件字节的 lowercase SHA256，64 位 |

## 5. FrozenPlan.json

**NO_TRADE 同样冻结**，纠正 DeepSeek B 用例中“不产生 FrozenPlan”的表述；不交易也必须可审计，否则容易事后删除预测。

| 字段 | JSON 类型 | 含义 |
|---|---|---|
| schema_version | string | 合同版本 |
| case_id | string | 案例标识 |
| manifest_hash | string | 对应 RunManifest 的 SHA256 |
| strategy_id | string | 策略标识；demo 的 TOY_FIXED_INTENT 不是 P01 |
| strategy_version | string | 策略规则版本 |
| parameter_set_id | string | 参数集版本/标识 |
| known_at_ms | integer | 冻结决策时刻，必须等于 manifest 的 T |
| mode | string enum | IMMEDIATE / CONDITIONAL |
| decision | string enum | LONG / SHORT / NO_TRADE |
| reason_codes | array of string | 非空理由码，含 NO_TRADE 原因；不要求 UI 解析自由文本 |
| valid_until_ms | integer | 新入场的排他截止；触发或入场在该时刻及之后均过期 |
| hold_ms | integer | 正整数最大持有时长，按实际时间而非隐含 bar 数 |
| entry_limit | decimal or null | LONG 最高/SHORT 最低允许成交价；非成交价保证 |
| stop_price | decimal or null | 初始保护阈值；交易意图必填 |
| stop_reference | string enum | TRADE / MARK，明确触发所依据的序列 |
| target_r | decimal or null | 正价格 R 倍数；R 用实际模型入场价与初始 stop 的距离 |
| trigger | string enum or null | CLOSE_ABOVE / CLOSE_BELOW；即时或不交易必须为 null |
| trigger_price | decimal or null | 条件模式比较价格；与 trigger 配套 |
| failure_close_price | decimal or null | 收盘结构失效阈值；多头收盘低于、空头高于它时在下一开盘退出；null 表示不启用 |
| stagnation_ms | integer or null | 入场后观察有利波动的时限，正数且不大于 hold_ms，与 stagnation_min_r 成对提供 |
| stagnation_min_r | decimal or null | 从入场起曾达到的最大有利 R 阈值；时限达到但历史最大值仍严格小于它才在下一开盘退出 |
| strength_score | null | 本版没有校准工件，不发明推荐度或盈利概率 |
| expected_return | null | 未校准预测收益率；不使用当前评估结果回填 |
| expected_loss | null | 未校准预测损失率；不把风险预算当预测损失 |

策略只给意图。张数、实际模型成交价、费用、资金费和权益由核心计算。将来需要概率/强度时必须新增定义与训练校准工件，不能直接把 null 换成主观数字。

## 6. ReplayResult.json

| 字段 | JSON 类型 | 含义 |
|---|---|---|
| schema_version | string | 合同版本 |
| case_id | string | 案例标识 |
| plan_hash | string | 被评估的原冻结计划 SHA256 |
| status | string enum | NO_TRADE / EXPIRED / CANCELLED / REJECTED / CLOSED / CENSORED / INCOMPLETE_DATA |
| mode | string enum | 原计划模式；不同模式必须分组报告 |
| quantity | decimal | 合约张数；不是 base 数量，不是名义金额 |
| initial_equity | decimal | 本案初始权益 |
| ending_equity | decimal or null | 已完成案例的模型权益；截尾/数据不全为 null |
| modeled_return | decimal or null | 模型现金流收益率，可能尚缺资金费/顺序，不等于完整净收益 |
| net_return | decimal or null | 交易路径只有成本覆盖声明完整且无资金费顺序歧义时才有值；NO_TRADE 为已知的零收益，见下文；比例不是百分数字符串 |
| cost_complete | boolean | 本案所需的模型现金流成本是否可确定；交易路径要求资金费覆盖且无已发现的顺序歧义，NO_TRADE 无持仓成本故为 true；不表示数据源完整或模型等同实盘 |
| min_notional_skip | boolean | 是否因最小名义跳过；最小数量不足另见 reason_codes |
| reason_codes | array of string | 结果、跳过、成本缺失、OHLC 路径假设等理由 |
| ledger | array of LedgerEvent | 费用、退出损益与资金费账本；名义本金不重复当收益 |
| sizing_mode | string enum | FIXED_CAPITAL / RISK_BUDGET；不同口径不得混排 |
| holding_cap_ms | integer | 本案实际使用的有限持有上限：计划上限与全局上限的较小者 |
| modeled_pnl | decimal or null | 模型盈亏金额（USDT），ending_equity-initial_equity |
| net_pnl | decimal or null | 完整成本条件满足时的盈亏金额，否则 null |
| slippage_sensitivity | array of SlippageScenario | 基准滑点及 ±压力 bps 的独立重跑，不是统计置信区间 |
| notional / margin / effective_leverage / liquidation_price | decimal or null | v0.4：开仓时的逐仓敞口；未开仓为 null。见 [杠杆研究模型](leveraged-research-v0.4.md) |
| risk_amount / r_multiple / net_r_multiple | decimal or null | v0.4：1R（USDT）；模型盈亏 / 1R（仅 CLOSED）；净盈亏 / 1R（仅净成本完整时） |

### NO_TRADE 的零现金流例外

冻结计划本身的 `decision=NO_TRADE` 时，本模型未建立仓位，故没有开/平仓手续费、滑点成交损益或持仓资金费现金流。核心明确返回以下值，即使 `SimulationConfig.funding_complete=false` 或 manifest 没有 FUNDING 来源也一样：

| 字段 | NO_TRADE 的值 |
|---|---|
| status | `"NO_TRADE"` |
| quantity | `"0"` |
| ending_equity | 与 initial_equity 相同 |
| modeled_return / net_return | 均为 `"0"` |
| modeled_pnl / net_pnl | 均为 `"0"` |
| cost_complete | `true` |
| ledger | `[]` |

这里的 true 仅表示本案没有需要估算的持仓成本，不是资金费覆盖或费用来源已核实。不得据此改写 config 的 funding_complete 或 LocalDataReceipt.quality.funding_complete；原有 limitations、来源标签与冻结哈希全部保留。当前单案例模型不计算与持仓无关的账户维护费或闲置资金收益。

NO_TRADE 必须连同计划与原因保留，并与实际成交数、交易胜率分开统计；已知零收益不构成策略有效或准入证据。核心对确认未建仓且没有现金流的 EXPIRED、CANCELLED、REJECTED 同样返回已知零值与 cost_complete=true；这也不证明数据源完整。不得把 CENSORED、INCOMPLETE_DATA 或读取/校验失败归成此类零收益。资金费不完整且已实际建仓的交易路径继续保持 net_return/net_pnl 为 null；未知值不得补成零。

核心可在没有未来行情元组时返回 NO_TRADE，但文件入口仍按现有流程验证归档、声明的数据文件和哈希；本例外不授权跳过缺文件、来源变更或输入损坏检查。

LedgerEvent：

| 字段 | JSON 类型 | 含义 |
|---|---|---|
| known_at_ms | integer | 本次模型事件确认时刻；资金费为结算时刻 |
| event_start_ms | integer | 事件可能发生区间下界 |
| event_end_ms | integer | 上界；与下界相同才有精确模型时点 |
| kind | string enum | ENTRY_FEE / EXIT_FEE / EXIT_PNL / FUNDING |
| quantity | decimal | 合约张数 |
| price | decimal or null | 模型成交价或资金费估值价；不能误认为真实订单回报 |
| cashflow | decimal | USDT 收支，支出为负、收入为正 |

SlippageScenario：

| 字段 | JSON 类型 | 含义 |
|---|---|---|
| slippage_bps | decimal | 本情景的不利滑点，最小截为 0 |
| status | string enum | 重跑的结果状态，可能因限价等变化而不同 |
| modeled_return | decimal or null | 情景模型收益率 |
| net_return | decimal or null | 情景完整成本收益率，条件不满足为 null |
| config_hash | string | 情景配置哈希 |
| origin_plan_hash | string | 原冻结计划哈希；仅成本压力发生变化，不重选策略 |

## 7. GenerationReport.json

首版只登记当前案与已消耗窗口，不宣称已经实现自动策略改进或整代多币排名。

| 字段 | JSON 类型 | 含义 |
|---|---|---|
| schema_version | string | 合同版本 |
| generation | integer | 代号 |
| run_ids | array of string | 当前报告关联的运行标识 |
| split | string enum | 与 manifest 一致的研究分区 |
| consumed_windows | array of EvaluationWindow | 已暴露/消耗的币与时间窗；供下一代隔离检查 |
| regression_case_ids | array of string | 重跑旧案例时的 case_id，不能冒充新评估 |
| blindness_guarantee | boolean | 本版恒为 false；程序不能保证人/模型未见过历史 |
| reason_codes | array of string | 报告范围与限制 |

EvaluationWindow：

| 字段 | JSON 类型 | 含义 |
|---|---|---|
| symbol | string | 产品标识 |
| front_start_ms | integer | 已用历史起点 |
| evaluation_end_ms | integer | 已用评估终点 |

隔离函数会对同产品 `[front_start,evaluation_end)` 加可选 embargo 检查重叠，拒绝把消耗过的重叠窗口标为新的 SEALED_OOS。它不能识别人脑记忆、跨币关联或其他仓库试验；登记簿必须由独立流程维护。REGRESSION 可以重跑，但标签保留。

## 8. SimulationConfig 与输入数据

| 字段 | JSON 类型 | 含义 |
|---|---|---|
| sizing_mode | string enum | 默认 FIXED_CAPITAL，仅用于无杠杆研究本金；RISK_BUDGET 为保留的独立风险预算研究对照，不是实盘授权 |
| contract_size | decimal | 每张 base 币数 m，正数 |
| quantity_step | decimal | 张数步长，向下取整 |
| minimum_quantity | decimal | 最少张数 |
| minimum_notional | decimal | 最小 USDT 名义；示例值不是 Binance 当前产品规则 |
| risk_fraction | decimal or null | FIXED_CAPITAL 必须为 null；RISK_BUDGET 必须 `0<r≤0.01`，两种口径不静默混用 |
| gross_leverage_cap | decimal | 默认 1；FIXED_CAPITAL 只能为 1；RISK_BUDGET 可显式设 1～5 |
| exchange_leverage | decimal | 默认 1；FIXED_CAPITAL 只能为 1；风险预算对照可设 1～5且不小于名义预算倍数 |
| reserved_notional | decimal | 风险预算模式的已有/待成交名义占用；固定本金模式必须为 0 |
| reserved_capital | decimal | 固定本金模式已占/待占本金（含已预留费用），非负；风险预算模式必须为 0 |
| maximum_holding_ms | integer or null | 全局持仓保险上限，数值由配置给出；null 表示沿用计划的有限 hold_ms，不表示无限持仓 |
| taker_fee | decimal | 单侧不利费率，例如 0.0005；真实费率待数据适配绑定 |
| slippage_bps | decimal | 每次成交的不利滑点，basis points |
| funding_complete | boolean | 显式的资金费覆盖声明，默认 false；必须同时有独立 FUNDING 来源 |
| margin_mode | string enum | 本版只允许 ISOLATED |
| maintenance_margin_rate | decimal | v0.4：逐仓强平边界用的维持保证金率，默认 0.005，研究假设；必须大于 0 且小于 1/exchange_leverage。旧 config.json 缺这个字段时按严格字段校验会被拒绝，不会被静默解释 |

q 的单位始终为合约张数，`m=contract_size`。**默认 FIXED_CAPITAL**：

```text
可用本金 = max(0,初始本金 - reserved_capital)
q = 可用本金 / (m × 模型可执行入场价 × (1 + 开仓手续费率))
q 向下取数量步长，再检查最小数量和最小名义
```

多头与空头都按本次模型可执行价格计算，防止空头以较低限价计算数量却按更高价成交导致名义超预算。100 包含开仓费用预留；不会为凑单借钱、自动提高本金或默认 3x。费用和数量步长会使实际名义略小于 100。后续资金费/价格变化会改变模型权益，不声称动态名义/权益比恒为 1，也不模拟真实逐仓强平。

**仅显式 RISK_BUDGET 对照**沿用旧公式：

```text
每张风险 = m × (abs(最坏允许入场价 − S)
                  + (最坏允许入场价 + S) × 单侧费率
                  + S × 压力滑点bps / 10000)
q_risk = 初始权益 × 风险比例 / 每张风险
q_cap  = max(0,权益 × 名义倍数 − 已占名义) / (m × 最坏允许入场价)
q      = min(q_risk,q_cap) 向下取数量步长
```

入场后仍按模型实际成交价复核最小名义。低于最小数量/名义就拒绝，不增本金、不自动提高风险或向上凑单。预估目标连基本费用与滑点都覆盖不了时拒绝。

旧 B 审阅里把 1 USDT 风险预算当成 1 USDT 名义的算术错误仍不成立，但该争论不能替代新决定。默认研究不再按 1% 预算定仓，最小名义不足照实跳过。风险预算模式保留原 1% 校验，杠杆上限按决策 0009 为 100x，**没有放宽 AGENTS 第 3 节的实盘红线**；研究例外只限这一离线评分口径。所有示例价格/最小名义都是夹具，非当前 Binance 参数。

Bar 输入（成交与标记价文件分别保存的数组）：

| 字段 | JSON 类型 | 含义 |
|---|---|---|
| start_ms | integer | bar 起点 |
| end_ms | integer | 排他终点，必须大于起点 |
| open | decimal | 开盘价 |
| high | decimal | 最高价 |
| low | decimal | 最低价，必须正数 |
| close | decimal | 收盘价，OHLC 必须自洽 |
| volume | decimal or null | base 成交量，非负；mark 序列/本轮固定意图可为空。P01 插件必须另强制要求真实成交量 |
| available_at_ms | integer or null | 最终 bar 到达时刻；若提供不得早于 end。空值只表示 toy 采用 end 即可知的假设，不支持真实延迟结论 |

FundingEvent 输入（独立数组）：

| 字段 | JSON 类型 | 含义 |
|---|---|---|
| timestamp_ms | integer | 真实结算时刻，单产品内严格递增且不重复 |
| rate | decimal | 本期费率，可正可负，不硬编码 8h 间隔 |
| mark_price | decimal | 平台规定的结算估值参考，正数；真实适配另确认口径 |

资金费现金流为 `-rate × direction × q × m × mark_price`，多头 direction=+1，空头=-1。若结算落在入场同刻或 OHLC 无法定位的退出区间，不猜先后：标 FUNDING_ORDER_UNCERTAIN、cost_complete=false、net_return=null。

## 9. 模型执行语义与未解决部分

- 即时意图在 T 后下一根 bar 开盘尝试；条件意图读取收盘后才激活下一开盘，不能同一根收盘回填成交。demo 假定 bar 边界零延迟；真实延迟模型尚未接入。
- 仅模拟一次完整数量成交。没有盘口排队、部分成交、原生保护单原子性或交易所成交保证。当前限价是价格门禁，不能把一次开盘模型成交称为真实 IOC 证明。
- 同 bar 止盈止损默认 stop-first 并显式标记。mark 触发与成交价分属不同序列：若无法定位 mark 触发对应成交价，用整根成交 bar 不利极值作保守压力近似，并标 CROSS_PRICE_PATH_UNCERTAIN_WORST_BAR_FILL；绝不称其真实成交。
- 达到持有时限后在下一开盘退出；需要该退出报价，否则 CENSORED。评估到期同理，不能用看不到的成交价关闭仓位。止损/目标先于到期时按已定模型处理。
- effective holding cap = min(hold_ms, maximum_holding_ms)；全局为 null 时只用计划上限。上限须为执行 bar 周期的正整数倍，避免以粗 bar 假装精确执行。全局保险上限触发记 HOLDING_CAP；没有全局值时记原计划 TIME_EXIT。改变上限必须冻结为新配置，不得看到未来趋势后延长旧计划。
- 可选退出使用已完成 bar：先处理保护止损/目标，再更新入场以来最大有利 R，依次判结构失败、停滞、最大时长；计划在下一开盘退出后不因下一根行情好转而撤销。曾达到阈值即保留记忆，不用当前浮盈替代历史最大有利波动。首版 P01 可登记 3600000ms/1R，最大持有 14400000ms；结构阈值由插件在 T 时冻结，不能让核心事后重画 B。
- 不用 OHLC 推断强平、账户档位和真实保证金引擎。极端跳变、负权益等结果不能直接解释为真实逐仓账户结算。此模型只用于早期研究程序验收，不满足策略准入所需的完整回测证明。
- 滑点情景是冻结意图后的成本压力比较；不是调参集，也不是盈利概率。多模式、不同资金口径、不同样本分区以后分别报告。

## 10. 固定种子的批量抽样与最终集

入口只读取**候选元数据**，不读价格或未来收益。候选池必须来自事先固定的上市/数据质量与时间窗口规则；给程序一份人为挑过的池再随机，并不会消除选择偏差。当前真实历史币池生成器未实现，不能声称已解决幸存者偏差。

```powershell
python -m validation_core sample --candidates .\input\candidates.json --sampling-config .\input\sampling-config.json --output .\research-runs\batch-001
```

Candidate（候选数组每项）：

| 字段 | JSON 类型 | 含义 |
|---|---|---|
| case_id | string | 全池唯一候选标识 |
| symbol | string | 产品标识，不包含收益或人工偏好排名 |
| execution_interval_ms | integer | 1m/5m/15m 中的一个 |
| front_start_ms | integer | 本案特征回看起点 |
| decision_at_ms | integer | T，按执行 bar 对齐 |
| evaluation_end_ms | integer | 标签/评估区间排他终点 |

SamplingConfig：

| 字段 | JSON 类型 | 含义 |
|---|---|---|
| seed | integer | 非负固定种子 |
| research_count | integer | 正整数研究案例数；本阶段可设 30，每阶段内一币一个 T |
| final_count | integer | 单独最终集案例数，正整数；样本量是配置，不暗示统计充分 |
| execution_intervals_ms | array of integer | 唯一的执行周期集合，程序排序；1h 只能作背景而非该集合执行周期 |
| split_at_ms | integer | 事先确定的研究/最终集时间分界，不按结果选 |
| embargo_ms | integer | 最终集特征起点与分界的隔离长度，非负 |
| universe_source | string | 候选资产池来源和版本说明；真实研究须说明是否当时可得 |
| window_generation_version | string | 候选窗口生成规则版本，不允许按后验收益筛 T |
| schema_version | string | 固定 0.3.0 |

算法 `sha256-ranked-v1` 以种子、阶段、候选信息排序作伪随机抽样，不依赖输入数组顺序或 Python random.sample 的版本行为。研究只用 evaluation_end≤split 的候选；最终只用 front_start≥split+embargo 的候选，因此连特征回看也不与研究期重叠。每阶段只从所有指定周期都有候选的资产交集中抽不同币；这项覆盖率筛选本身有偏差，需记录，数量不足就失败，不悄悄换规则。

按周期轮流分配案例，每周期内轮流分 IMMEDIATE/CONDITIONAL。30 币、3 周期时得到每组 10、每模式 5；它只生成六格元数据计划，**不代表现有 P01 支持三个周期和两种模式**。插件不支持的格子必须另行明确，不能冒名运行。

输出 BatchManifest.json：

| 字段 | JSON 类型 | 含义 |
|---|---|---|
| schema_version | string | 合同版本 |
| algorithm | string | 固定 sha256-ranked-v1 |
| sampling_config | object | 冻结的 SamplingConfig |
| candidate_pool_hash | string | 按 case_id 排序后的完整候选池 SHA256 |
| research_cases | array of SampledCase | 可交给当前研究流程的案例 |
| final_count | integer | 已封存案例数量，不公开最终标识列表 |
| final_commitment | string | 私有最终集元数据内容的 SHA256 承诺 |
| final_status | string | 创建时固定为 SEALED_NOT_EVALUATED；此 manifest 不改写，释放状态看独立 receipt，行情验证仍是后续阶段 |
| blindness_guarantee | boolean | 固定 false，不伪造严格盲性保证 |

SampledCase 包含 `candidate`（Candidate 对象）和 `mode`（IMMEDIATE/CONDITIONAL）。私有 `.sealed/final_cases.json` 包含 `schema_version`（string）、`sampling_config_hash`（string）、`candidate_pool_hash`（string）、`cases`（SampledCase 数组）。普通输出/标准输出不含最终 case_id；此阶段不读取最终行情、不评分。

**封存是流程门禁，不是防管理员的保险库**。持有文件系统与候选池/种子的人可以打开或重建最终案例；POSIX 文件权限只是尽力限制，Windows 需依目录 ACL。AI 协作者在迭代结束前不得读取/打印真实最终集，更不能声称隐藏文件即可消除模型记忆。需要更强盲性时由独立保管方隔离真实数据。

只有研究迭代结束、获得 Misaka 授权后才使用 `release-final`；当前未获该授权，没有释放真实最终集。关闭记录包含：

| 字段 | JSON 类型 | 含义 |
|---|---|---|
| status | string | 必须 CLOSED |
| batch_manifest_hash | string | BatchManifest 完整内容的 SHA256 |
| authorization_ref | string | Misaka 结束迭代、允许最终评价的授权出处，非空；程序不能替人验证其真实性 |
| study_version | string | 已冻结的研究版本 |

释放前先核对关闭记录，再打开私有列表并核对 commitment；一次尝试会独占创建 FinalReleaseReceipt.json，失败后也不自动重复释放。receipt 的 `schema_version/state/batch_manifest_hash/authorization_ref/study_version` 均为 string，state 为 RELEASE_CLAIMED。不得删除收据重置为“没见过”。

释放输出包含 `schema_version`、`batch_manifest_hash`、`authorization_ref`、`study_version`（string），`cases`（SampledCase 数组），`split`（固定 FINAL_TEST），`data_loaded`（false）。它只释放元数据，不直接运行最终行情评价；不是单案 RunManifest，其 split 不可直接当作目前 RunManifest 的枚举。新一轮策略改进不能继续用已释放最终集充当未见样本。

所有运行产物放 research-runs/，已加入 .gitignore；不要把封存集、关闭记录或结果上传 GitHub。轮子包含 app 与 validation_core，界面仍未接验证，核心标准库入口不要求导入 GUI。

## 11. 分工与交接

- **Codex 本轮**：按新口径分离定仓模式，增加持仓上限、批量元数据抽样与最终集门禁；修打包发现和忽略规则。真实数据回放、插件与完整评分后续推进，系统未全部完成。
- **DeepSeek 下一轮**：只审 PR #8 本次增量，重点确认固定本金不再走 1%/3x、抽样可复现、最终集不混入研究、版本迁移。PR #3 文档修订 3 的整改已通过，无须重复改稿；P01 插件待公共接口冻结后另分文件。
- **Claude**：本轮无需改界面；打包规则已补 validation_core*。接线时消费审定 JSON，GUI fixture 范围留接入阶段。未接核心时保留等待策略接入。
- **Misaka**：四项暂定决定已进入研究配置，目前无须立刻再拍数值。全局持仓值未定时沿用计划明确的有限上限；最终集只封存、不进行真实释放/评分。是否合并与实际最终评价授权仍由 Misaka 决定。
