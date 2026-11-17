【Codex】

# OKX 官方 UI 调查与替代建议

核查日期：2026-11-17。对应 Issue #163。本次仅新增调查和参考材料，不部署、不连接账户、不交易，不改变原系统或风控规则。

## 结论先看

**找到了官方可下载的浏览器 UI 示例，但没有在本次核查范围内找到可直接下载、改几个策略参数就能完整替换我们桌面量化系统的官方成品 UI。**

可选路线分为三类：

| 方案 | 官方身份与界面 | 能否放进本地/自己仓库 | 与本项目的关系 |
|---|---|---|---|
| **官方信号策略 UI** | OKX 官网/模拟盘中的策略配置、订单、事件和交易记录页面 | 托管产品；未确认整套前端源码公开 | **最值得优先评估的减负路线**：保留策略信号，利用官方执行和展示 |
| **官方 AI 策略及普通策略 UI** | 官方帮助资料介绍自然语言策略与网格/DCA等页面 | 托管产品；资料公开不等于UI源码开源 | 可先查看产品与本账户可用性，不能直接导入整套Python代码 |
| **AI Builder OAuth/Fast API UI 示例** | `okx/builder-integration-demo` 的官方 HTML 前端 | MIT；本PR归档固定版本的原始HTML和LICENSE | 可借鉴授权、资金和开平仓交互；不是完整个人交易终端 |
| **DEX Widget** | `okx/dex-widget` 的React链上兑换组件/配置器 | 仓库公开；本次根目录未见LICENSE，未确认再分发许可 | 与CEX USDT永续不同，不选作当前系统替代品 |
| **Agent Trade Kit / Skills** | 官方CLI、MCP和技能说明 | MIT源码可复用 | 是接口工具底座，不自带上述完整桌面交易UI |

这里的“优先评估”是工程适配建议，不表示已经满足账户准入、模拟验证或全部项目红线。公开资料中的功能不等于本账户地区实际可用。

## 1. 最接近“少写程序、使用官方界面”的路线：信号策略

- [官方配置教程，含界面截图](https://www.okx.com/zh-hans/help/how-to-set-up-signal-trading-bot-with-tradingview)
- [官方信号策略FAQ](https://www.okx.com/zh-hans/help/trading-signal-bot-faqs)
- [官方产品入口](https://www.okx.com/zh-hans/landingpage/signal-trading)

配置教程明确区分TradingView模板与适用于第三方自行编码程序的自定义模板，并介绍官方交易/信号记录页面。因此，我们可以评估“Python产生信号、官方接收执行、官方页面管理”的方式，而非先重建一套终端。**这是基于官方接口说明的迁移方向，尚未完成项目适配。**

FAQ给出了模拟盘访问步骤，说明信号策略支持永续合约，并区分模拟与实盘Webhook。接入时必须使用账户界面实际生成的模拟配置；本轮没有创建策略或发送信号。

建议评估结构：

```text
现有Python策略 + 必要风控
           ↓
受控的模拟信号适配器
           ↓
OKX官方信号策略
           ↓
官方订单、持仓、事件和绩效界面
```

不能省掉的核验：逐仓、交易所端保护止损、1%风险、最长持仓、熔断、信号重放/延迟、防重复、已有持仓归属及费用对账。现有策略若继续在本机计算，本机进程仍需运行。托管执行并不意味着Python策略自动迁到欧易服务器。

此路线还会改变原有“ccxt负责交易”的项目决定，实施前要记录新ADR；本调查不修改该约定。

## 2. 官方网站的AI策略和策略交易页面

- [欧易策略交易概况，含官方App/Web截图](https://www.okx.com/zh-hans/help/what-are-okxs-crypto-trading-bots-and-how-do-i-utilize-it)
- [AI基础与AI策略介绍](https://www.okx.com/help/okx-ai-101)
- [AI策略创建指南](https://www.okx.com/zh-hans/help/quick-guide-to-ai-trading-bot)
- [官网策略交易入口](https://www.okx.com/zh-hans/trading-bot)
- [Agent Trade Kit官方入口](https://www.okx.com/agent-tradekit)

策略交易概况给出“交易 → 策略交易”的App/Web入口及网格等选择。AI资料介绍选择标的、配置数据和用自然语言描述逻辑的流程。

**证据限制：**AI创建指南本次能检索到正文摘要，但直接打开返回404；因此将其标为官方资料线索，不当作已验证可打开的当前功能页。公开产品页只能确认入口，不证明当前账户具备AI策略功能，更不能证明它能导入Python或具有完整模拟盘支持。

这些页面适合直接使用或参考交互；本次未发现授权下载其完整前端源码的证据，不能以保存网页的方式把它当成MIT项目搬进仓库。

## 3. 找到的官方开源UI：AI Builder集成演示

上游：[okx/builder-integration-demo](https://github.com/okx/builder-integration-demo)

固定版本：`2abc1b9ccc2eda9b3da428a464c9249b02e90b8d`

- [上游前端源码](https://github.com/okx/builder-integration-demo/blob/2abc1b9ccc2eda9b3da428a464c9249b02e90b8d/demos/oauth-user/frontend/index.html)
- [上游用途、运行和迁移说明](https://github.com/okx/builder-integration-demo/blob/2abc1b9ccc2eda9b3da428a464c9249b02e90b8d/demos/oauth-user/README.md)
- [MIT许可证](https://github.com/okx/builder-integration-demo/blob/2abc1b9ccc2eda9b3da428a464c9249b02e90b8d/LICENSE)
- [本PR归档的原始HTML](references/okx-builder-oauth-ui/index.html)
- [归档许可与来源](references/okx-builder-oauth-ui/README.md)

源码页面有授权、余额、参数填写、Spot Open/Close、Swap Open/Close及运行日志。已逐项检查对应DOM和请求路径，未运行页面脚本或请求后端。

**限制：**这是第三方服务为终端用户接入OAuth/Fast API的示例；上游明确说只交易自己账户时应选择其他接入路径。它使用Flask后端和内存会话，需要配套服务及Builder配置；并非可直接替换本项目的策略、持仓、历史研究和风控平台。示例的合约开仓默认全仓，也不符合本项目当前逐仓要求。

所以本PR只保留UI参考，不启动其后端、不运行授权流程、不部署开平仓按钮。后续改造要保留必要安全边界，并使用个人账户适合的接入方式。

## 4. 官方确有DEX界面，但不是我们要的市场

- [源码：okx/dex-widget](https://github.com/okx/dex-widget)
- [官方在线配置器](https://okx.github.io/dex-widget/)
- [前端组件源码](https://github.com/okx/dex-widget/blob/main/src/App.tsx)

检查到React/TypeScript代码、钱包连接、链和代币对配置、主题/语言/宽度控制。它服务链上兑换，不是CEX合约交易与策略管理界面。

本次核查根目录未见独立LICENSE，故只记录链接，不复制它的源码，不把“公开可看”解释为已确认可自由再分发。钱包SDK等官方演示也不是USDT永续终端。

## 5. 官方开源范围及搜索边界

- 核查OKX官方GitHub组织公开仓库列表，以及agent/ui相关仓库搜索。
- 核查Agent Trade Kit本地源码与官方架构：`packages/core`、`packages/cli`、`packages/mcp`；没有把它误认作完整Web UI。
- 核查AI Builder官方示例的HTML、README和MIT声明。
- 核查DEX Widget仓库结构、App.tsx及在线入口。
- 核查官方策略交易、AI、信号策略与模拟盘帮助资料。
- 第三方“OKX风格UI”或声称集成官方工具的项目不等于OKX官方产品，未纳入官方替代品。
- “未找到完整开源终端”只针对本次已检查的公开范围，不断言官方永远不会发布。

## 本次交付与后续建议

本PR仅有文档、官方HTML原样参考、MIT许可和来源清单；不导入凭证、无账户配置变更、无策略启动、无交易，不改现有应用导航或执行代码。不把先前本地工作台的987项回归结果当成本PR测试。

核验方式：固定上游提交；上传后重新读取并比对HTML/许可证Git blob SHA；检查文档链接与范围。文档和归档源码无运行时改动，不运行交易测试。

建议先核验官方模拟盘“信号策略”UI能否满足我们的逐仓与保护要求。若符合，可减少自研交易界面；若不符合，再评估基于官方工具底座做精简UI。开源示例只是参考，不直接接管原系统。

### 接下来该谁动
- → DeepSeek：无需动作
- → Codex：本轮仅交付Issue #163调查与参考源码；未收到后续实施指令前不迁移或启用交易
- → Claude：无需动作
- → Misaka：审阅Issue #163和本PR，选择优先评估官方信号策略UI，或继续改造独立界面
