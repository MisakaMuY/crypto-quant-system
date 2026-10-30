# 双向、双模式历史回溯与批次迭代 0.1

> 【Claude】v0.4 补充：下文"每案 100 USDT、无杠杆"已经按 Misaka 的更正改为**逐仓杠杆、按风险定仓**（默认 3 倍、1%）。批次报告新增 R 统计，候选窗口可以用 `pool-candidates` 从按时点生成的币池里生成。见 [leveraged-research-v0.4.md](leveraged-research-v0.4.md)；指标触发接口草案见 [indicator-trigger-v0.4.md](indicator-trigger-v0.4.md)。

【Codex】Issue #32；承接沟通区评论6523448018。这里实现的是可重放的离线研究流程，最终产品仍面向OKX永续自动化。没有连接账户、下单或提高杠杆。研究本金继续按ADR0004采用每案100USDT、无杠杆；独立案例不能当成共享本金的连续交易账户。

## 与用户描述的对应

| 用户的方式 | 本版行为 |
|---|---|
| 在过去时间T根据此前指标判断多空，随后按退出信号平仓 | IMMEDIATE：冻结LONG/SHORT/NO_TRADE，下一可执行开盘按限价/滑点模型检查成交 |
| 在T先定一个设想，后来出现信号才做多空 | CONDITIONAL：在T冻结方向、触发价、截止、入场限制和退出；后续逐根检查，不事后挑触发 |
| 根据结果改进并进入下一代 | 冻结批次、保留全部结果、按观察原因码归档；人工/DeepSeek提出修改理由，新参数新目录新代号，旧窗口只能回归，新验证窗口不得与已用窗口重叠 |

这与原Issue #5的目标一致。此前G1_P01_5M_LONG只做多、即时；本版另加P01_DUAL_5M v1.0.0，不改旧算法身份，不把新做空/条件规则冒充已验证策略。当前执行周期仅5m，不能据此声称1m/15m或全部三周期批次已经实现。

## 新插件的冻结规则

所有决策只收到T前完整连续21天5m历史。参数字段必须完整，数值型小数用字符串。复用旧P01的Wilder ATR/ADX与UTC同槽成交量计算；周期固定为通道20、ATR14、ADX14、SMA20、RVOL20日，不给当前样本临场调指标长度。

- ADX达到登记门槛后，收盘在SMA20上方选LONG，下方选SHORT，相等不交易；side_policy=AUTO自动按规则选，LONG/SHORT仅允许指定方向，不强迫不合格方向成交。
- B：LONG取当前根之前20根high最大值，SHORT取low最小值；A是前一根ATR14。当前根不进入B，避免用自身突破点反算通道。
- RVOL：当前根真实成交量除以前20个完整UTC日同5分钟槽均量，默认至少1.5；两模式都在T检查此门槛。
- IMMEDIATE：LONG收盘>B+0.1A；SHORT收盘<B-0.1A。离通道不得超过1A，当前bar幅度不得超过3A。入场上/下界分别为C+0.25A、C-0.25A。
- CONDITIONAL：在T尚未越过触发价，距该价不超过1A；触发价分别为B+0.1A、B-0.1A，后续成交价bar收盘严格高/低于该价才登记触发，下一根开盘才可成交。入场界限为触发价±0.25A。默认等待1小时，截止时刻排他；同根收盘才确认的信号不能按该根开盘或收盘无滑点成交。
- 条件等待期间标记价触及冻结保护阈值就取消；缺标记价报告数据不足，不用成交价冒充。未触发、跳空超入场限价、最小数量不足均保留原状态，不换T或补一笔假成交。
- 入场后：LONG初始mark保护阈值B-A，SHORT为B+A；目标2R，结构失效收盘阈值B∓0.1A（下一开盘离场）；1小时内从未达到1R则下一开盘离场；最长持有4小时。同根止损/目标都出现按核心保守顺序并留路径限制。
- 条件模式只更新未来bar收盘与冻结价格的比较，不在触发时重新计算ADX/RVOL或另选锚点。本版没有声称动态未来指标组合规则已经实现。
- 截止、停滞、持有与冷却时间必须对齐5m，评估窗口必须覆盖整个入场等待期限加完整持有期限，建议6小时。当前默认关闭宏观过滤，未接入的宏观信息不能假装有用。

参数文件见examples/p01-dual-immediate-parameters.json与p01-dual-conditional-parameters.json。可以修改登记的门槛/时间参数创建新实验；结构或指标定义改变时需要新策略版本，而非只改名字。

## 单案例CLI：给Claude的最小接线变化

原prepare-local与run-local不变；只在计划步骤显式选新策略和参数文件：

```powershell
python -m validation_core plan-local-p01 --case research-runs/new/input --parameters docs/validation/examples/p01-dual-conditional-parameters.json --strategy P01_DUAL_5M --output research-runs/new/plugin
```

旧命令省略--strategy时仍是G1旧版。请求必须在开始前写明实际code_version与新run_id，未来路径至少覆盖等待+持有。输入文件不得在看到结果后原地替换。

## 程序随机抽样与批次CLI

候选文件是由数据准备流程提供的资格清单，字段严格为symbol/front_start_ms/decision_at_ms/evaluation_end_ms/split。需先检查历史上市、产品状态、流动性及数据可用性。当前代码无法核实历史币池/退市情况，报告明确保留HISTORICAL_UNIVERSE_NOT_VERIFIED，不把今天的币池说成历史完整币池。

程序用固定种子先抽不同币，再为每币选一个候选窗口；同币同T配对两模式，以减少币种差异。30个不同币产生60个模式案例，不等于60个独立样本；不足30个合格币直接报错，不重复补币。候选输入顺序改变不会改变相同种子的抽样结果。

以下示例只含已公开的一个TRAIN窗口，用count=1演示接口，不是假造30币的真实数据验证。正式运行请替换候选清单并设置实际代码提交号；数据下载仍归已有data模块，run-generation本身不自动联网或重采样。

```powershell
python -m validation_core sample-generation --candidates docs/validation/examples/generation-candidates-example.json --count 1 --seed 7 --generation 1 --code-version REVIEWED_COMMIT_SHA --universe-source local-eligibility-list --config docs/validation/examples/unverified-research-config.json --cost-profile docs/validation/examples/venue-cost-unverified.json --output generation-1.json
python -m validation_core run-generation --spec generation-1.json --output research-runs/generation-1
```

输出目录必须不存在；数据路径默认由data.load_config()/config/data.local.yaml解析，也可显式--store-dir。新CLI不写死任何Windows路径，不要求密钥。实际历史路径不可用时保留ERROR而非造零收益。

GenerationSpec.json在读取市场数据前冻结，包含版本、代号、seed、代码版本、父代spec哈希、changes、币池来源、完整费用配置/来源情景及jobs。每个job有唯一安全run_id、symbol、窗口、split、strategy与全部parameters；不得夹带SEALED_OOS。每案沿用input/plugin/results归档和冻结哈希。

批次产物：

| 文件 | 内容 |
|---|---|
| GenerationSpec.json | 本轮完整冻结输入，规范内容SHA256成为spec_hash |
| BatchReport.json | 所有案例、状态/模式/方向/分区分组、quality与限制、已消耗窗口、父代关联 |
| IterationReview.json | 原策略/退出/失败观察码对应案例ID，登记的修改理由；不是自动得出的因果解释 |
| BatchReceipt.json | 上述3个文件的字节哈希，下一代使用前检查 |

任何单案准备、规划或回放异常都保留ERROR、失败stage、异常类型/说明；其他案继续，批次返回COMPLETE_WITH_ERRORS。无ERROR时为COMPLETE，也不表示策略有效。未完成或被取消的批次没有最终receipt，不能冒充完成。

## 统计与下一代

NO_TRADE是明确的零持仓收益，保留为独立状态；核心的EXPIRED/CANCELLED/REJECTED在确认尚未持仓且没有现金流时也可返回零，而不是把未知成本填零。CENSORED/INCOMPLETE_DATA/ERROR的未知净收益继续null。成本来源/覆盖不全的实际成交仍然null，即使模型收益为正。不要仅凭cost_complete筛选赚钱案例。

批次报告按策略、模式、方向政策、实际判断、split分组，记录CLOSED数量和已知净收益的成交数。成交净收益不全时胜率为null；有任何未知案例时平均案例净收益为null。NO_TRADE等不计为获胜成交。ranking_allowed恒false；本轮成本证据不能支持优化排名或自动晋级。

不把各自100USDT的案例拼成共享账户曲线；没有编造最大回撤、夏普或独立样本数。真实结果的解释须同时读limitations、信号理由、账本、成本/滑点情景和数据缺失。STOP/TARGET等是观察结果，不足以证明失败的因果；下一代改动应提出可检验假设和消融对照。

改进流程：复制上一代spec到新文件，generation加1，parent_spec_hash设为上代spec_hash，changes写明改了哪项、为何改、预期验证什么。旧窗口改标REGRESSION；新的VALIDATION窗口要与所有祖先已用的同币历史+评估窗口不重叠。不同split在本批次内也不能重叠。然后运行：

```powershell
python -m validation_core run-generation --spec generation-2.json --previous research-runs/generation-1 --output research-runs/generation-2
```

上代receipt或报告被改写则拒绝；祖先已消耗窗口会继续传递。此链用于可追溯和防误用，不是对抗操作者篡改所有哈希的安全保险箱，blindness_guarantee恒false。封存最终集仍走原独立release-final流程，不由此批次解封。历史结果已存在使重放更快，但数据准备和无偏验证仍有成本，不能承诺两代盈利或几次转达完成策略准入。

## 本轮验收边界与分工

Codex负责本版核心/CLI与合成离线测试；DeepSeek只在PR评论集中审查多空镜像、条件因果、结果分母和迭代隔离，并提出下一代可检验改进；Codex集中修正后交Claude接界面。Claude只调用CLI读取JSON，需在Windows实测模式/方向显示、null、ERROR及限制完整保留。

本版没有运行用户Windows数据，也未完成真实30币批次或完整成本验收；测试里的TOY收益只证明记账和事件顺序。可执行研究功能、Windows接线、真实历史验收和实盘准入是各自有证据的交付，不能互相代替。
