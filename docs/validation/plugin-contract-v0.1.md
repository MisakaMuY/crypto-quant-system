# 代码策略插件合同 0.1.0

【Codex】Issue #11；依赖验证核心 schema 0.3.0。此协议是可信仓库代码的接口，不是运行恶意 Python 的安全沙箱。当前没有动态模块导入、eval 或大模型逐 T 调用。

## 1. 调用与职责

```python
from pathlib import Path

from validation_core.plugins import generate_frozen_plan
from validation_strategies.p01 import DEFAULT_PARAMETERS, P01Plugin

plan = generate_frozen_plan(
    P01Plugin(),
    manifest,
    dict(DEFAULT_PARAMETERS),
    history_prefix,
    Path("research-runs/case-001/plugin"),
    background=(),
    last_exit_at_ms=None,
)
```

manifest 与 Bar 使用 `contract-v0.3.md`。调用方只给已知历史前缀；未来行情不属于函数参数。输入带未来/尚未收到的最终 bar、缺口、周期错误、预热不足、缺真实成交量时，在调用插件前拒绝，不归档一个虚假的零收益“不交易”。数据失败应由批次控制器登记失败，不能删掉不利样本。

插件只返回 FrozenPlan：方向、理由、触发/限价、初始止损、退出条件与期限。合约张数、成交价、费用、资金费和权益由核心计算。NO_TRADE 同样归档。策略不更改 manifest、不下载、不读密钥、不直接调用回放或 GUI。

接口：`plugin.analyze(history: tuple[Bar, ...], context: StrategyContext) -> FrozenPlan`。history 的 Bar 不可变；parameters 递归为只读 mapping/tuple。库限制接口能见的数据，不能阻止恶意代码自己读文件或联网；研究版本必须经过代码审查。

## 2. 字段与类型

PluginSpec（冻结的 dataclass）：

| 字段 | 类型 | 含义 |
|---|---|---|
| strategy_id | string | 策略族/版本标识；不能把不同规则都叫 P01 |
| strategy_version | string | 算法版本，改规则必须改变版本 |
| execution_interval_ms | integer | 本插件唯一执行周期，必须等于 manifest |
| minimum_history_bars | integer | 正整数最低预热根数，额外完整自然日条件由策略再验 |
| requires_volume | boolean | true 时每根都须有真实 base 成交量；mark OHLC 不能替代 |
| supported_modes | array of string | IMMEDIATE / CONDITIONAL；本首个 P01 只支持 IMMEDIATE |
| protocol_version | string | 固定 0.1.0 |

StrategyContext（只供代码策略，不是大模型输入格式）：

| 字段 | 类型 | 含义 |
|---|---|---|
| manifest | RunManifest | 固定 T、窗口、来源、费用配置哈希等 |
| parameters | read-only mapping | 完整冻结参数；十进制使用字符串，不接受浮点数 |
| parameter_set_id | string | 规范化参数对象的 SHA256；插件不得自行编一个不对应的标签 |
| background | tuple of BackgroundObservation | 仅 T 前可知的最新修订快照；G1 只允许事件过滤，不据宏观数值决定多空 |
| last_exit_at_ms | integer or null | T 前已知的上次退出，供冷却检查；独立初始本金案例为 null；禁止未来退出事实 |

FrozenPlan 的 manifest_hash、known_at_ms、strategy_id/version、parameter_set_id、mode 都要与上下文/spec 匹配；新入场截止不能越过评估窗口，否则拒绝归档。给张数/余额的任意 dict 不能冒充 FrozenPlan。

## 3. 宏观可知时间与版本

BackgroundObservation：

| 字段 | 类型 | 含义 |
|---|---|---|
| series_id | string | 系列/事件标识，如某国 CPI；本轮测试均为 TOY |
| observation_end_ms | integer | 数据所属观察期结束，不是可交易时间 |
| released_at_ms | integer | 这个版本实际公布的 UTC 时刻 |
| available_at_ms | integer | 系统假设/实测可知时刻，不早于公布；假设须在数据来源中说明 |
| vintage_id | string | 原始/修订版本的唯一标识 |
| value | decimal string or null | 可缺失，禁止用 0 代替未知 |
| unit | string | 单位，不能混同比、环比、百分点和利率绝对值 |
| source_uri | string | 原始数据/发布记录来源 |

约束 `observation_end <= released_at <= available_at`。`background_asof` 先排除 T 后不可知版本，再按 `(series_id, observation_end_ms)` 选当时最新版本；未来修订不得影响 T 时的快照。重复版本或同刻无法判断顺序的修订要报错。

G1 的宏观用途仅是事先登记的事件暂停窗口。当前可选 P01 仅实现已发布事件后的暂停；事前经济日历需要单独的“日历何时已知”数据合同，不能把未来公告的实际值提前拿来。没有数据或未确定窗口时，默认关闭此可选过滤；明确打开但缺背景则输出 MACRO_FILTER_UNKNOWN。不调用任何宏观 API。

[FRED 官方观察值接口](https://fred.stlouisfed.org/docs/api/fred/series_observations.html)支持 realtime/vintage 相关参数，但仅有系列所属日期或 vintage 日期仍不足以推断分钟级准确公布时刻；需另配官方发布时间。当前尚未下载真实宏观历史版本数据。大模型分析将来若加入，必须另做币名/日期匿名与因果归一化，本代码接口不声称已实现这些步骤。

## 4. 归档与回放顺序

`generate_frozen_plan` 校验数据与身份后，独占创建新目录，保存：

- `frozen.json`：现有 manifest/plan/plan_hash 包装。
- `PluginSpec.json`：PluginSpec 全字段。
- `ParameterSet.json`：完整参数对象，plan 的 parameter_set_id 对应其规范化内容哈希。
- `BackgroundSnapshot.json`：`as_of_ms`（integer）与 `observations`（已筛选数组），没有未来修订。
- `ExecutionState.json`：`known_at_ms`（integer）与 `last_exit_at_ms`（integer/null）。这是可知执行状态，不是调参。
- `HistoryPrefix.json`：实际交给插件的 Bar 数组，仅截至 T 的可知历史；单独保存以追溯信号输入。
- `PluginReceipt.json`：`protocol_version`（string）、`plan_hash`（string）、`files`（以上 spec/参数/背景/状态/历史五个文件名到原始字节 SHA256 的 mapping）。

`verify_plugin_archive` 校验冻结计划、receipt、五个文件哈希及参数对应关系。现有 run 入口发现同目录 receipt 会先验证它，再读费用配置/未来行情。归档失败或哈希不匹配时不能继续评估；普通手工合成计划仍可走原入口。

可选本地桥接归档会再附 `LocalDataReceipt.json`，其字节哈希也进入PluginReceipt.files并校验；旧五文件归档兼容。字段和三步命令见 [本地数据桥接](local-data-bridge-v0.1.md)。

当前本地新案例使用 [桥接0.2成本配置](venue-cost-config-v0.2.md)：行情来源、目标交易所、费用/资金费情景分开保存，旧0.1归档仍兼容；插件协议本身不变。

命令行使用已规范化的本地 JSON，不涉及数据下载或尚未公布的 parquet 列名：

```bash
python -m validation_core plan-p01 --manifest RunManifest.json --history history.json --parameters parameters.json --output research-runs/case-001/plugin
python -m validation_core run --frozen research-runs/case-001/plugin/frozen.json --config config.json --trade future-trade.json --mark future-mark.json --funding funding.json --output research-runs/case-001/results
```

history.json 是 Bar 数组；parameters.json 必须列全下表参数。manifest 的来源哈希对应回放文件，历史输入另由 receipt 保存哈希。可选 `--background` 接 BackgroundObservation 数组，`--last-exit-at-ms` 接已知退出整数时间。未来文件只传给第二步；存在归档 receipt 时先核验归档再读未来。示例路径需由调用者准备，不能将缺资金费覆盖标记为完整。

哈希用于可追溯及意外改写检查，不是防止操作者同时篡改所有档案的数字签名。已有目录拒绝重跑，不覆盖旧计划。

## 5. 与 Claude 数据模块的边界

数据下载、parquet、断点续传和实际字段以 Issue #12 及 `docs/data/schema.md` 为准；Claude 在该 Issue 已记录受访问条件影响，改用币安公开历史归档，交易步长/最小名义等规则尚缺。验证核心没有新增下载命令。本轮公开归档核验只产出交接笔记，未把下载器提交进核心。

数据PR #13/schema已合并。新增本地桥接通过load_* API转换Bar与SourceRef，保存规范化哈希、时间假设和缺失标志；资金费缺结算mark时仅存审计观测，不伪造FundingEvent。它不能把mark占位量当RVOL，不能因局部文件可解析就声称资金费覆盖完整。桥接已用合成parquet测试，但没有用户本机真实数据运行或真实30币结果。

## 6. 首个 G1 P01

实现：`validation_strategies/p01.py`，`strategy_id=G1_P01_5M_LONG`，版本 1.0.0，固定 5m、仅做多、即时模式，最低 6048 根连续成交 bar（21天）。不支持的周期/模式不得冒名运行。

前置与触发严格沿已审 P01 修订3：ADX14>=20、C>SMA20；B 为排除当前 bar 的前20根最高价；A 为上一根 Wilder ATR14；C>B+0.1A、RVOL>=1.5、伸展<=1A、当根范围<=3A。RVOL 分母只取当前 bar 所在 UTC 日之前20个完整自然日的同一5m槽均量，不用未来/当前整日量。

入场意图为下一可执行事件、最高允许价 C+0.25A；S=B-A，mark 触发；目标2R，收盘<B-0.1A结构失败；1小时内从未达到1R则停滞退出；计划最长4小时，另受核心全局上限；上次退出后25分钟冷却。所有数值是研究参数，不是收益建议；完整参数必须传入，不静默填遗漏项。

指标种子已写入代码：第一根 TR=H-L、DM=0；ATR/DM 的 Wilder 初值为首14项算术均值，后续递推；DX 从第14根开始，ADX 用首14个可用 DX 均值作初值，再递推；DX分母0定义为0。实现与边界以单调/平坦数列测试核对，不假称与所有第三方平台逐位相同。

P01 参数对象必须包含全部键（十进制用 string）：

| 字段 | 类型 | 默认/含义 |
|---|---|---|
| channel_bars | integer | 20，排除当前bar的通道长度；v1固定 |
| atr_period | integer | 14，v1固定 |
| adx_period | integer | 14，v1固定 |
| sma_period | integer | 20，v1固定 |
| adx_min | decimal string | 20，状态门下限 |
| breakout_buffer_atr | decimal string | 0.10，突破边界缓冲 |
| max_extension_atr | decimal string | 1，突破后最大价格伸展 |
| max_bar_range_atr | decimal string | 3，当根范围上限 |
| rvol_days | integer | 20，前完整UTC日同槽，v1固定 |
| rvol_min | decimal string | 1.5，成交量确认门槛 |
| entry_limit_buffer_atr | decimal string | 0.25，下一事件价格上界缓冲 |
| stop_atr | decimal string | 1，初始止损在B下方距离 |
| target_r | decimal string | 2，价格R目标，不是净货币R保证 |
| stagnation_ms | integer | 3600000，观察进展时间 |
| stagnation_min_r | decimal string | 1，时限内历史最大有利波动阈值 |
| hold_ms | integer | 14400000，计划最长持有；受核心全局保险上限约束 |
| failure_buffer_atr | decimal string | 0.1，收盘结构失效阈值缓冲 |
| entry_deadline_ms | integer | 300000，新入场排他截止与T的距离 |
| cooldown_ms | integer | 1500000，已知上次退出后的冷却长度 |
| macro_filter_enabled | boolean | false，默认不启用未绑定数据的过滤 |
| macro_pause_ms | integer | 0；启用宏观过滤时须明确给正数，否则未知并不交易 |

“强化”主要是冻结接口、可知数据、完整退出、成本与失效处理；未增加 TrendRider 的8+指标投票或自动超参优化，未把投票分当胜率。额外 EMA 过滤先保留为待消融的研究想法。

本版核心仍是独立案例的一案一仓，不提供连续多笔账户调度。初始100本金按核心 FIXED_CAPITAL计算；策略不计算张数。连续账户驱动将来必须传真实已知 last_exit_at_ms，不能把彼此独立的 T 案例伪装为同一账户的连续交易。窗口不足则拒绝，不能默默缩短已登记持有期限。

## 7. 当前完成程度

插件合同、P01代码、本地读取桥接与合成端到端测试可审阅；不等于 G1 真实数据验收或策略准入。仍需真实资金费覆盖/结算价与市场规则、第一批完整案例、界面按钮接线。第一代最终只保留一个还是扩至2–3个，不阻塞本轮共有的 P01 链路。
