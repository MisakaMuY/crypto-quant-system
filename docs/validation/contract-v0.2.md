# 历史验证核心与 JSON 合同 v0.2

【Codex】关联 Issue #5。范围：第一阶段的单案例离线研究核心与接口。它不是已通过准入的策略，也不是 Binance 撮合、强平或实盘系统。

相对 PR #8 首提交的增量：增加三项可选退出字段，支持“限定时间内未曾达到指定 R”的停滞退出及收盘结构失效退出。合同版本更新为 0.2.0；不静默读取旧 0.1.0 计划。旧文件原样保存，若重跑需登记新代码/合同和实验版本，不能覆盖旧预测。

## 1. 本轮已做与边界

已实现：不可变计划与哈希、读取计划后再读评估数据的文件入口、数据校验和、历史前缀切片、即时/条件两种通用意图、单案一仓的多空回放、风险预算/名义上限/最小数量约束、费用与资金费、路径不确定标记、滑点情景重跑、已消耗窗口重叠检查，以及四类 JSON 输出。

尚未实现：Binance 下载及历史币池重建、30 币批处理、P01 指标/状态门插件、完整部分成交与订单状态机、组合共享资金/日亏与连亏熔断、多笔权益曲线与最大回撤、全套真实数据回测报告、GUI 接线。当前程序不连接交易所、不读取密钥、不发订单。未来这些能力各自通过测试后再增加，不能因当前小核心可运行而声称全部红线模块已完成。

P01 规格仍在 PR #3 审阅中，本核心没有偷偷实现一个自选 P01。通用条件模式只支持收盘上穿/下穿指定价格的预设谓词，不使用动态 eval，不等同于原生盘中触价单或所有触发策略。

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

核心仅使用标准库；测试使用 pytest。当前从检出目录运行。PR #7 的 setuptools 只打包 app，发布安装包接线时由 Claude 统一处理核心分发，不在另一分支同时改 pyproject。只跑核心测试可用 `python -m pytest --confcutdir=tests/validation_core tests/validation_core`，避免 GUI 的全局 conftest 导入；完整 GUI 测试仍须安装其依赖。

## 3. 共同编码约定

- 所有文件为 UTF-8 JSON。字段名大小写固定，合同版本为 `0.2.0`，版本改变时消费者必须明确适配。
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
| schema_version | string | 固定 `0.2.0` |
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
| initial_equity | decimal | 初始账户权益，用户默认仍为 `"100"` USDT，不是全仓名义 |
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
| net_return | decimal or null | 只有成本覆盖声明完整且无资金费顺序歧义时才有值；比例不是百分数字符串 |
| cost_complete | boolean | 此模型中是否具备所需资金费覆盖且无已发现的现金流顺序歧义；不表示模型等同实盘 |
| min_notional_skip | boolean | 是否因最小名义跳过；最小数量不足另见 reason_codes |
| reason_codes | array of string | 结果、跳过、成本缺失、OHLC 路径假设等理由 |
| ledger | array of LedgerEvent | 费用、退出损益与资金费账本；名义本金不重复当收益 |
| slippage_sensitivity | array of SlippageScenario | 基准滑点及 ±压力 bps 的独立重跑，不是统计置信区间 |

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
| contract_size | decimal | 每张 base 币数 m，正数 |
| quantity_step | decimal | 张数步长，向下取整 |
| minimum_quantity | decimal | 最少张数 |
| minimum_notional | decimal | 最小 USDT 名义；示例值不是 Binance 当前产品规则 |
| risk_fraction | decimal | 权益风险预算，`0<r≤0.01` |
| gross_leverage_cap | decimal | 总名义预算倍数，默认 3，最大 5 |
| exchange_leverage | decimal | 逐仓杠杆配置，1～5；首版要求不小于名义预算倍数 |
| reserved_notional | decimal | 已有暴露/待成交意图占用的名义额度，非负 |
| taker_fee | decimal | 单侧不利费率，例如 0.0005；真实费率待数据适配绑定 |
| slippage_bps | decimal | 每次成交的不利滑点，basis points |
| funding_complete | boolean | 显式的资金费覆盖声明，默认 false；必须同时有独立 FUNDING 来源 |
| margin_mode | string enum | 本版只允许 ISOLATED |

q 的单位始终为合约张数，`m=contract_size`：

```text
每张风险 = m × (abs(最坏允许入场价 − S)
                  + (最坏允许入场价 + S) × 单侧费率
                  + S × 压力滑点bps / 10000)
q_risk = 初始权益 × 风险比例 / 每张风险
q_cap  = max(0,权益 × 名义倍数 − 已占名义) / (m × 最坏允许入场价)
q      = min(q_risk,q_cap) 向下取数量步长
```

入场后仍按模型实际成交价复核最小名义。低于最小数量/名义就拒绝，不增本金、不自动提高风险或向上凑单。预估目标连基本费用与滑点都覆盖不了时拒绝。

**纠正 B 审阅中的金额推导**：100 权益×1%=1 USDT 是损失预算；不是 1 USDT 名义。忽略成本、止损距离 0.2%～0.7% 时，反推名义为 500～约142.86 USDT，再受 3x（300 USDT）等约束。能否满足某产品最小名义须代入该产品当时规则与实际止损，不能据此断言 100 几乎不可能开仓。继续保留用户的 100 默认；1000 不构成当前开发的必需决定。测试中的价格和最小名义均为数学夹具，不声称是当前 Binance 参数。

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
- 可选退出使用已完成 bar：先处理保护止损/目标，再更新入场以来最大有利 R，依次判结构失败、停滞、最大时长；计划在下一开盘退出后不因下一根行情好转而撤销。曾达到阈值即保留记忆，不用当前浮盈替代历史最大有利波动。首版 P01 可登记 3600000ms/1R，最大持有 14400000ms；结构阈值由插件在 T 时冻结，不能让核心事后重画 B。
- 不用 OHLC 推断强平、账户档位和真实保证金引擎。极端跳变、负权益等结果不能直接解释为真实逐仓账户结算。此模型只用于早期研究程序验收，不满足策略准入所需的完整回测证明。
- 滑点情景是冻结意图后的成本压力比较；不是调参集，也不是盈利概率。多模式、不同资金口径、不同样本分区以后分别报告。

## 10. 分工与交接

- **Codex 本轮**：本合同、纯核心入口与测试。真实数据加载/批处理、多笔账本和评分后续分阶段推进；这不是“整个验证系统已完成”。
- **DeepSeek 下一轮**：先修 PR #3 剩余 RVOL 桶口径、状态门缺定义、时间退出条件 3 点；再只审本合同/核心 diff，重点看 B 项 4 个字段是否落实以及验收案例。P01 插件先不要并发写入 validation_core。
- **Claude**：本轮不需要改 UI。后续依上述 JSON 接界面，再处理包发现与 GUI 测试 fixture 范围。未接核心时保留等待策略接入。
- **Misaka**：目前没有阻塞此核心阶段的决定。100 默认保留；是否合并 UI PR #7、最终交易对/价源及策略准入门槛先留待后续，实际接真实批次前再明确哪些缺项构成运行门禁。
