# G1：P01 首条运行链路与开源去重

【Codex】2026-10-29，关联 Issue #5/#11，回应 PR #3 新评论及 DeepSeek 候选。当前先完成共同的一个 P01；假突破/均值回归保留候选。整代数量后续由 Misaka 定，不以增加条目数拖慢首次真实运行。

## 1. 来源、去重、采纳状态

所有来源是项目官方仓库。许可证标识以本次 GitHub 元数据/所读 LICENSE 为记录，不据此复制源代码；后续实际引入代码仍要核对对应提交的许可证与 NOTICE。本轮算法独立实现，无第三方策略代码或整套框架依赖。

| 项目/具体来源 | 许可证记录 | 与本库的重复 | 本轮采纳/不采纳 |
|---|---|---|---|
| [TrendRider](https://github.com/darkvolg/Trading)，[README](https://github.com/darkvolg/Trading/blob/master/README.md)、[LICENSE](https://github.com/darkvolg/Trading/blob/master/LICENSE) | 已核对 GNU GPL v3 文本，元数据 GPL-3.0；无需 Misaka 再查 | ADX/EMA共振对应 STR-006/009；突破归 STR-003/P01 | P01已有ADX+SMA状态门，不把相关价格指标投票当独立证据。额外EMA/8+指标得分不进入基线；公开成绩及调优阈值未用作本项目验证证据 |
| [Freqtrade](https://github.com/freqtrade/freqtrade)，[sample_strategy.py](https://github.com/freqtrade/freqtrade/blob/develop/freqtrade/templates/sample_strategy.py)、[lookahead分析](https://github.com/freqtrade/freqtrade/blob/develop/docs/lookahead-analysis.md) | 元数据 GPL-3.0 | RSI/布林对应 STR-011/012，均线归 STR-002；不是新增策略族 | 采纳前视偏差检查的设计目标，独立实现严格历史输入、不可变参数、错误身份拒绝与测试；没有声称复刻其完整 lookahead-analysis。RSI/布林回归仍为后续候选 |
| [NautilusTrader](https://github.com/nautechsystems/nautilus_trader)，[EMA教程](https://github.com/nautechsystems/nautilus_trader/blob/develop/docs/tutorials/ema_cross.py) | 元数据 LGPL-3.0 | EMA交叉归 STR-002 | 仅参考时间/事件边界的工程设计；不引入高频、做市、Rust引擎，不把事件引擎设计当预测优势 |
| [QuantConnect LEAN](https://github.com/QuantConnect/Lean)，[FillModel](https://github.com/QuantConnect/Lean/blob/master/Common/Orders/Fills/FillModel.cs) | 元数据 Apache-2.0，所查模型源码亦有该许可说明 | 成交/费用属于执行层，不是新 alpha | 保持信号与成交/费用分层。当前OHLC模型仍有路径限制，未因为参考LEAN就变成真实撮合或强平模拟 |

星数、营销中的“高信心”和第三方回测收益均不作为采纳门槛。G1 不引入资金费套利、横截面、多腿、期权、高频或做市。许可证/项目名在这里用于溯源，不替代本项目样本外证据。

## 2. 第一条可运行策略

`G1_P01_5M_LONG` 将已审 P01 修订3映射到插件合同；完整字段/参数与种子见 [插件合同](../validation/plugin-contract-v0.1.md)。核心只产生一个案例的一组意图与仓位，避免多个同义策略对同一个 T 各自开仓。

保持：通道排除当前bar、前值ATR、同UTC槽RVOL、ADX+SMA趋势门、限价防追高、冻结止损/结构失效、历史最大有利R停滞判定、最长持有与冷却。研究按100本金无杠杆，不把实盘1%规则塞回该定仓口径。

决策0006与P01修订4已将目标交易所确定为OKX；该修订未改变以上研究数学规则。当前仍读币安历史，来源/目标/成本情景通过 [桥接0.2费用配置](../validation/venue-cost-config-v0.2.md) 分别冻结；跨交易所成本情景不等于真实OKX回测或订单接口已适配。正式回测数据来源仍待后续决定，不阻塞工程接口验证。

不默认叠加更多指标。若后续比较额外EMA等过滤，只能建立新参数/代码版本，与原基线在相同成本和独立样本上比较；“准确度优先”首先要求预测/数据/评分可复现，不能靠少量案例追最高胜率或把新增条件数当准确度。

宏观仅作可选事件暂停，不以通胀/利率数值直接决定多空。背景按真正公布/可知时刻选vintage，缺数据为未知。当前没有真实宏观采集，默认不启用未确定的暂停窗口。

## 3. 其他候选如何处理

- STR-017/P05 假突破：与P01是不同研究假设，不因“看起来互补”就推定组合有效；保留下一候选。
- STR-011/012 布林/RSI回归：已存在，开源样例不新增编号；只有规则完整且有独立比较才进入运行集合。
- 不将三个策略各自最佳参数在同一评估样本上拼成“总能抓到”的策略。后续若采用状态路由，路由条件、优先级与不交易区域必须事先冻结。
- 1m/15m及条件模式需要自己的规格版本。当前仅P01-5m-即时可用，六格抽样元数据并不自动证明六格都有合格插件。

## 4. 数据/界面交接与完成门槛

Claude 负责 Issue #12 数据、本地存储及 `docs/data/schema.md`；他已记录当前改用币安公开历史归档，交易步长等规则待补。Codex只接读取层，不另写下载器；Claude 后续接GUI。打包已加 validation_core，本轮插件包再加入 validation_strategies。

已做的真实文件冒烟：Binance 2024-01-01 BTCUSDT 5m 成交和mark日归档各288根，官方CHECKSUM通过。只验证文件格式，不运行策略或给收益结论；该日期已被查看，不作为大模型从未见过的最终集。字段注意事项已交接 Issue #12。下载原型未提交入核心。

schema已随PR #13合并；本地读取适配见 [桥接合同](../validation/local-data-bridge-v0.1.md)，已通过真实data API读取合成parquet的离线测试，资金费未知时净收益保持null。G1实际验收还需：足够5m预热+评估路径、真实费用/资金费结算价及交易规则绑定、冻结案例计划、批量结果与数据失败/未触发/截尾完整统计、GUI可启动任务并显示真实结果。当前仅代码与合成测试闭环，尚无真实30币评分，不标“第一代验证已完成”。

软件/策略/参数/数据/案例清单作为G1版本一起冻结。失败案例复跑标REGRESSION；新评价用未参与改进的新窗口，最终集在迭代结束前不加载。研究成绩仍不能代替 AGENTS 第6节的策略准入报告。
