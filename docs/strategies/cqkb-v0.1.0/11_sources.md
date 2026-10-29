# 11 来源与支持范围

本表收录39个一手来源条目，来自作者或机构论文、交易所/平台官方文档、项目官方实现和监管原始规则。没有复刻文章或付费课程。检索日期为2026年10月28日。部分只核对到官方检索摘录或论文摘要，并非全部阅读全文；访问受阻和未来股票材料均明确标记。

文内[S编号]指向此表。来源支持机制、定义或原研究，不为本库自拟参数和组合条件证明盈利。股票与其监管材料保留供以后扩展。协议与规则实施前重新检查；本库未自动安排持续更新。

## S01 Time Series Momentum

作者或机构：Moskowitz Ooi Pedersen AQR。类型：PAPER。适用：METHOD_BACKGROUND。

链接：[Time Series Momentum](https://www.aqr.com/Insights/Research/Journal-Article/Time-Series-Momentum)

核验范围：官方研究页检索摘要。

支持内容：时间序列动量研究的对象与基本思路。

限制：不能证明本库分钟/小时加密策略有效。

## S02 A Century of Evidence on Trend Following Investing

作者或机构：Hurst Ooi Pedersen AQR。类型：PAPER。适用：METHOD_BACKGROUND。

链接：[A Century of Evidence on Trend Following Investing](https://www.aqr.com/insights/research/journal-article/a-century-of-evidence-on-trend-following-investing)

核验范围：官方研究页检索摘要。

支持内容：长期多资产趋势研究背景。

限制：不是特定加密交易规则的验证。

## S03 Pairs Trading Performance of a Relative Value Arbitrage Rule

作者或机构：Gatev Goetzmann Rouwenhorst NBER。类型：PAPER。适用：METHOD_BACKGROUND。

链接：[Pairs Trading Performance of a Relative Value Arbitrage Rule](https://www.nber.org/papers/w7032)

核验范围：检索可见机构摘要；直接打开403。

支持内容：距离法配对的原始研究与研究区间。

限制：不是任意两币协整和可获利的保证。

## S04 Foundations of Technical Analysis

作者或机构：Lo Mamaysky Wang NBER。类型：PAPER。适用：METHOD_BACKGROUND。

链接：[Foundations of Technical Analysis](https://www.nber.org/papers/w7613)

核验范围：检索可见机构摘要及论文首页；直接打开403。

支持内容：将图形识别形式化并统计检验的方法背景。

限制：不代表全部K线形态或扣费策略有效。

## S05 The Probability of Backtest Overfitting

作者或机构：Bailey Borwein Lopez de Prado Zhu。类型：PAPER。适用：FUTURE_VALIDATION。

链接：[The Probability of Backtest Overfitting](https://escholarship.org/uc/item/4w1110bb)

核验范围：机构仓库检索摘要与版本信息。

支持内容：PBO与CSCV研究问题。

限制：不能给本库策略颁发通过证明。

## S06 The Deflated Sharpe Ratio

作者或机构：Bailey Lopez de Prado。类型：PAPER。适用：FUTURE_VALIDATION。

链接：[The Deflated Sharpe Ratio](https://www.davidhbailey.com/dhbpapers/deflated-sharpe.pdf)

核验范围：作者原始PDF可打开；摘要与选定说明。

支持内容：选择偏差与非正态对绩效评估的影响。

限制：未在本项目计算DSR。

## S07 The Price Impact of Order Book Events

作者或机构：Cont Kukanov Stoikov。类型：PAPER。适用：CRYPTO_METHOD_ADAPTATION。

链接：[The Price Impact of Order Book Events](https://arxiv.org/abs/1011.6402)

核验范围：作者论文摘要和元数据可打开。

支持内容：OFI与价格影响研究背景。

限制：同期解释关系不等于延迟后可交易收益。

## S08 High Frequency Trading in a Limit Order Book

作者或机构：Avellaneda Stoikov NYU。类型：PAPER。适用：CRYPTO_METHOD_ADAPTATION。

链接：[High Frequency Trading in a Limit Order Book](https://math.nyu.edu/inmemoriam/avellaneda/HighFrequencyTrading.pdf)

核验范围：作者机构PDF检索摘录。

支持内容：库存风险与动态做市框架。

限制：理论假设不保证现实盘口盈利。

## S09 Kenneth French Data Library

作者或机构：Dartmouth Kenneth French。类型：DATA_METHOD。适用：FUTURE_STOCK_AND_BACKGROUND。

链接：[Kenneth French Data Library](https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/data_library.html)

核验范围：官方页面可打开；含因子与数据变化说明。

支持内容：股票因子定义与研究数据参考。

限制：股票因子不能直接证明币种轮动有效。

## S10 TA Lib Functions

作者或机构：TA Lib project。类型：SPEC。适用：CORE_FEATURES。

链接：[TA Lib Functions](https://ta-lib.org/functions/)

核验范围：官方函数目录检索摘录。

支持内容：常见指标分类与参考实现入口。

限制：软件实现不是策略收益证据。

## S11 Binance Spot API Filters

作者或机构：Binance official GitHub。类型：SPEC。适用：CRYPTO_CORE。

链接：[Binance Spot API Filters](https://github.com/binance/binance-spot-api-docs/blob/master/filters.md)

核验范围：官方仓库检索摘录。

支持内容：价格精度、数量步长、名义额等规则。

限制：不能固定为所有平台共同数值。

## S12 Binance WebSocket Streams

作者或机构：Binance official GitHub。类型：SPEC。适用：CRYPTO_CORE。

链接：[Binance WebSocket Streams](https://github.com/binance/binance-spot-api-docs/blob/master/web-socket-streams.md)

核验范围：官方页面可打开；选定盘口同步说明。

支持内容：快照与增量序号构建本地盘口。

限制：更新间隔不是端到端交易延迟保证。

## S13 Binance USD M Futures Market Data

作者或机构：Binance Developer Docs。类型：SPEC。适用：CRYPTO_CORE。

链接：[Binance USD M Futures Market Data](https://developers.binance.com/en/docs/catalog/core-trading-derivatives-trading-usd-s-m-futures/api/rest-api/market-data)

核验范围：旧资金费链接跳转后官方页面可打开。

支持内容：资金费历史、标记价、OI等市场接口。

限制：不把预测费率等同于已结算现金流。

## S14 OKX API v5

作者或机构：OKX。类型：SPEC。适用：CRYPTO_CORE。

链接：[OKX API v5](https://www.okx.com/docs-v5/en/)

核验范围：官方检索摘录；整页打开因内容过大失败。

支持内容：订单、持仓模式、合约单位和reduceOnly限制。

限制：需要实施时逐端点复核地区与产品条件。

## S15 Bybit V5 Place Order

作者或机构：Bybit official API docs。类型：SPEC。适用：CRYPTO_CORE。

链接：[Bybit V5 Place Order](https://bybit-exchange.github.io/docs/v5/order/create-order)

核验范围：官方检索摘录。

支持内容：订单类型、保护市价、IOC、postOnly语义。

限制：不能外推为所有平台必然成交。

## S16 Stop Stop Limit and Trailing Stop Orders Investor Bulletin

作者或机构：SEC Investor.gov。类型：SPEC。适用：ORDER_CONCEPT_BACKGROUND。

链接：[Stop Stop Limit and Trailing Stop Orders Investor Bulletin](https://www.investor.gov/introduction-investing/general-resources/news-alerts/alerts-bulletins/investor-bulletins-15)

核验范围：监管原始说明检索摘录。

支持内容：止损触发价非保证成交价，限价可不成交。

限制：属于股票教育说明；加密须另核平台具体语义。

## S17 Common Pitfalls and Recommended Practices

作者或机构：scikit learn project。类型：SPEC。适用：FUTURE_VALIDATION。

链接：[Common Pitfalls and Recommended Practices](https://scikit-learn.org/stable/common_pitfalls)

核验范围：官方文档检索摘录。

支持内容：训练测试隔离与预处理泄漏。

限制：Pipeline不自动解决全部金融时序泄漏。

## S18 TimeSeriesSplit

作者或机构：scikit learn project。类型：SPEC。适用：FUTURE_VALIDATION。

链接：[TimeSeriesSplit](https://scikit-learn.org/stable/modules/generated/sklearn.model_selection.TimeSeriesSplit.html)

核验范围：官方文档可打开。

支持内容：顺序划分、gap与样本间距限制。

限制：不是事件区间感知purged CV的替代。

## S19 About Market Data API

作者或机构：Alpaca。类型：SPEC。适用：FUTURE_STOCK。

链接：[About Market Data API](https://docs.alpaca.markets/us/docs/about-market-data-api)

核验范围：官方检索摘录。

支持内容：数据覆盖与基础股票IEX范围。

限制：不引用套餐价格作长期承诺。

## S20 Authorities and Quota

作者或机构：Futu OpenAPI。类型：SPEC。适用：FUTURE_STOCK。

链接：[Authorities and Quota](https://openapi.futunn.com/futu-api-doc/en/intro/authority.html)

核验范围：官方检索摘录。

支持内容：API行情权限与配额，可能不同于应用行情。

限制：不代表用户账户已具备交易资格。

## S21 TWS API Historical Data Introduction

作者或机构：Interactive Brokers。类型：SPEC。适用：FUTURE_STOCK。

链接：[TWS API Historical Data Introduction](https://www.interactivebrokers.com/docs/tws-api/doc/md/introduction)

核验范围：检索可见过滤与历史数据说明；打开404。

支持内容：历史与实时数据口径差异的核对线索。

限制：链接需更新复核，不能当可用接口地址。

## S22 上海证券交易所交易规则2026年修订

作者或机构：上海证券交易所。类型：RULE。适用：FUTURE_STOCK。

链接：[上海证券交易所交易规则2026年修订](https://www.sse.com.cn/lawandrules/sselawsrules2025/stocks/exchange/c/c_20260424_10816482.shtml)

核验范围：官方规则检索摘录，含生效与暂缓说明。

支持内容：股票交收、回转与按产品适用的规则。

限制：不应用于加密市场，也不只读通则忽略例外。

## S23 深圳证券交易所交易规则2026年修订通知

作者或机构：深圳证券交易所。类型：RULE。适用：FUTURE_STOCK。

链接：[深圳证券交易所交易规则2026年修订通知](https://www.szse.cn/lawrules/rule/trade/current/t20260424_620190.html)

核验范围：官方发布通知检索摘录。

支持内容：2026修订及其生效信息。

限制：未逐条核验附件的全部制度细节。

## S24 Regulated Short Selling

作者或机构：HKEX。类型：RULE。适用：FUTURE_STOCK。

链接：[Regulated Short Selling](https://www.hkex.com.hk/Services/Trading/Securities/Overview/Regulated-Short-Selling?sc_lang=en)

核验范围：交易所原始说明检索摘录。

支持内容：指定证券、覆盖及价格约束。

限制：不是任意港股可借与可卖空的保证。

## S25 上海证券交易所程序化交易管理实施细则

作者或机构：上海证券交易所。类型：RULE。适用：FUTURE_STOCK。

链接：[上海证券交易所程序化交易管理实施细则](https://www.sse.com.cn/lawandrules/sselawsrules2025/trade/universal/c/c_20250612_10781696.shtml)

核验范围：官方规则检索摘录。

支持内容：程序化交易定义与适用范围。

限制：不替代券商对具体账户的规则判断。

## S26 What Is Contango and Backwardation

作者或机构：CME Group。类型：SPEC。适用：METHOD_BACKGROUND。

链接：[What Is Contango and Backwardation](https://www.cmegroup.com/education/courses/introduction-to-base-metals/what-is-contango-and-backwardation)

核验范围：交易所教育说明检索摘录。

支持内容：期限结构、持有成本与到期收敛背景。

限制：实物交割例子不能直接套永续无到期产品。

## S27 Options Assignment

作者或机构：OCC Options Industry Council。类型：SPEC。适用：FUTURE_STOCK_OPTIONS。

链接：[Options Assignment](https://www.optionseducation.org/referencelibrary/faq/options-assignment)

核验范围：官方教育说明检索摘录。

支持内容：美式股票期权提前指派背景。

限制：不适用于假定Deribit欧式期权提前指派。

## S28 Naked Call Uncovered Call Short Call

作者或机构：OCC Options Industry Council。类型：SPEC。适用：FUTURE_STOCK_OPTIONS。

链接：[Naked Call Uncovered Call Short Call](https://prd-web.optionseducation.org/strategies/all-strategies/naked-call-uncovered-call-short-call)

核验范围：官方教育说明检索摘录。

支持内容：裸卖看涨潜在无上限风险的产品背景。

限制：不是加密期权的具体交易与结算规则。

## S29 Relative Strength Index

作者或机构：TA Lib project。类型：SPEC。适用：CORE_FEATURES。

链接：[Relative Strength Index](https://ta-lib.org/functions/rsi.html)

核验范围：官方公式与边界说明检索摘录。

支持内容：Wilder RSI与当前边界行为。

限制：历史库版本可能不同，必须锁定与测试。

## S30 Candlestick Outputs

作者或机构：TA Lib project。类型：SPEC。适用：CORE_FEATURES。

链接：[Candlestick Outputs](https://ta-lib.org/api/candlestick-outputs/)

核验范围：官方输出解释检索摘录。

支持内容：形态检测值不等于交易信号。

限制：不提供收益概率或趋势确认。

## S31 XtQuant XtData行情模块

作者或机构：迅投知识库。类型：SPEC。适用：FUTURE_STOCK。

链接：[XtQuant XtData行情模块](https://dict.thinktrader.net/nativeApi/xtdata.html)

核验范围：官方页面可打开。

支持内容：历史实时行情、财务和产品信息入口。

限制：不代表具体券商已开通交易模块。

## S32 证券市场程序化交易管理规定试行发布说明

作者或机构：中国证监会。类型：RULE。适用：FUTURE_STOCK。

链接：[证券市场程序化交易管理规定试行发布说明](https://www.csrc.gov.cn/csrc/c100028/c7480577/content.shtml)

核验范围：监管机构原始发布说明检索摘录。

支持内容：股票程序化交易规则背景。

限制：不用于定义境外加密平台规则。

## S33 statsmodels coint

作者或机构：statsmodels project。类型：SPEC。适用：ADVANCED_METHODS。

链接：[statsmodels coint](https://www.statsmodels.org/dev/generated/statsmodels.tsa.stattools.coint.html)

核验范围：官方文档检索摘录。

支持内容：Engle Granger检验原假设与I1前提。

限制：低p值不保证未来关系不变或净收益。

## S34 Probability Calibration

作者或机构：scikit learn official repository。类型：SPEC。适用：ADVANCED_METHODS。

链接：[Probability Calibration](https://github.com/scikit-learn/scikit-learn/blob/main/doc/modules/calibration.rst)

核验范围：官方文档源文件检索摘录。

支持内容：概率校准、可靠性曲线与评分的解释。

限制：校准是需验证的性质，不自动跨时间保持。

## S35 Forecasting

作者或机构：arch project。类型：SPEC。适用：ADVANCED_METHODS。

链接：[Forecasting](https://arch.readthedocs.io/en/latest/univariate/forecasting.html)

核验范围：官方文档检索摘录。

支持内容：GARCH预测形式与多步预测限制。

限制：波动预测不是方向预测保证。

## S36 Inverse Options

作者或机构：Deribit Support。类型：SPEC。适用：CRYPTO_OPTIONS_ADVANCED。

链接：[Inverse Options](https://support.deribit.com/hc/en-us/articles/31424939096093-Inverse-Options)

核验范围：官方最新检索摘录，含2026结算变更。

支持内容：币本位欧式期权与两步结算过程。

限制：不套用旧规则或美式股票提前指派机制。

## S37 Linear USDC Options

作者或机构：Deribit Support。类型：SPEC。适用：CRYPTO_OPTIONS_ADVANCED。

链接：[Linear USDC Options](https://support.deribit.com/hc/en-us/articles/31424932728093-Linear-USDC-Options)

核验范围：官方检索摘录，含2026结算说明。

支持内容：USDC欧式期权、乘数与到期过程。

限制：产品乘数和支持标的需当日获取。

## S38 Funding Fee Calculation

作者或机构：Bybit Help Center。类型：SPEC。适用：CRYPTO_CORE。

链接：[Funding Fee Calculation](https://www.bybit.com/en/help-center/article/Funding-fee-calculation?category=cd60af6303161fd598)

核验范围：官方检索摘录。

支持内容：费率、结算持仓、动态间隔与计费。

限制：不能固定所有产品每8小时或锁定未来收益。

## S39 Perpetual Funding Fee Mechanism

作者或机构：OKX Help Center。类型：SPEC。适用：CRYPTO_CORE。

链接：[Perpetual Funding Fee Mechanism](https://www.okx.com/en-gb/help/perps-funding-fee-mechanism)

核验范围：官方检索摘录，页面更新日期2026年10月28日。

支持内容：结算窗口、间隔调整与资金费机制。

限制：不能保证整点前后瞬时进出一定避费/收费。

