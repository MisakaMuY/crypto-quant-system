# 加密货币自动化交易研究与规则知识库

版本 0.1.0　编制日期 2026年10月28日　语言 中文　状态 研究草案

这套资料为穆煜后续设计 Windows 行情分析与量化研究程序提供前置内容，供 Codex、DeepSeek、Claude 和人工审阅者持续补充。当前任务只建立知识与规则规格，不开发交易客户端，不连接账户，不产生实盘交易。

本库当前以加密货币现货、永续合约和自动化交易规则为主；加密期权等作为进阶研究，股票材料移入未来扩展附录。目标是把“手法、战法、指标判断”拆成可观察、可实现、可检验的规则。它是一套覆盖面较广的研究底稿，不是穷尽所有策略的百科，也不代表任何策略已在目标市场获得盈利证据。

## 从哪里开始

1. 人工通读：打开配套的 `CRYPTO_QUANT_HANDBOOK.html` 或总册 Markdown。
2. AI 接手：先读 `00_scope_and_evidence.md`、`10_collaboration_and_roadmap.md`，再按任务读取章节。
3. 讨论加密战术：先读 `13_crypto_automation.md`，再查看 `04_strategy_catalog.md` 与 `05_trigger_playbooks.md`。
4. 开始编码之前：确认 `01_data_and_market_contracts.md`、`06_execution_and_risk.md`、`07_research_validation.md`。
5. 新增规则：使用 `templates/strategy_template.json`、`schemas/strategy.schema.json` 和 `reviews/REVIEW_TEMPLATE.md`。

## 文件职责

| 文件 | 用途 |
|---|---|
| 00_scope_and_evidence.md | 定义、证据等级、禁止混淆的概念 |
| 01_data_and_market_contracts.md | 数据字典、时间语义、交易制度、数据质量 |
| 02_indicators_and_features.md | 指标公式、计算边界、解释与触发方式 |
| 03_price_action_patterns.md | K线、结构、支撑阻力及主观战法的量化 |
| 04_strategy_catalog.md | 策略与执行方法目录，按家族分类 |
| 05_trigger_playbooks.md | 完整触发流程与变化应对剧本 |
| 06_execution_and_risk.md | 仓位、组合风险、订单生命周期与故障处理 |
| 07_research_validation.md | 回测、滚动验证、统计、验收与反例 |
| 08_ml_and_advanced_quant.md | 统计模型、机器学习、期权与高级研究技术 |
| 09_market_adapters_and_architecture.md | 平台接入、Windows 后续项目结构与更新方式 |
| 10_collaboration_and_roadmap.md | 多模型补充、异议处理、版本与推进顺序 |
| 11_sources.md | 可追溯来源、支持范围与访问限制 |
| 13_crypto_automation.md | 加密市场状态路由、OI/资金费/清算/脱锚与自动化分支 |
| appendix_stock_future.md | 股票的未来扩展材料，不属于当前实施范围 |
| 12_requirements_to_confirm.md | 后续实施前需要确定的产品需求 |
| catalog/indicators.json | 第02章的机器索引，按原章同步 |
| catalog/strategies.json | 目录的结构化母数据，生成第04章 |
| catalog/sources.json | 来源母数据，生成第11章 |
| schemas/strategy.schema.json | 研究规格的 JSON Schema，不是下单语言 |
| examples/ | 完整规则示例与场景验收用例 |
| reviews/ | 审阅模板、已知缺口与本次内容检查结果 |
| CHANGELOG.md | 版本变化，禁止用新内容抹掉原有异议 |
| manifest.json | 文件职责、数量与版本索引 |

## 哪些文件是母文件

第00至03、05至10、12章为人工可编辑章节；第04章以 `catalog/strategies.json` 为准，第11章以 `catalog/sources.json` 为准。总册 Markdown 与 HTML 是汇总阅读副本。修改时先改母文件，再同步目录和阅读副本，避免出现两套不一致的规则。目录里标注的 `playbook` 是详细规格的导航，不表示目录内的简略条件能直接执行。

本库自身不含“已通过回测”的策略。所有数值阈值、时间窗口和风控预算均为解释规则用的研究示例；以后必须以市场、产品、成本、数据版本和样本外结果重新审定。

## 交给另一个模型的最短指令

请先读取 README、00_scope_and_evidence、10_collaboration_and_roadmap 与 reviews/REVIEW_TEMPLATE。保持稳定 ID，针对指定章节指出错误、歧义、未来数据泄漏和缺失分支。为事实性修正给出可核验的一手来源；把新策略标为未验证。输出差异补丁、受影响文件、需要新增的验收场景。不要把本库当成实盘授权，不要自动提高证据等级。

## 本轮范围确认

按用户最新要求，当前重点是加密货币自动化交易的技术、策略与规则内容。第07章是未来历史验证模块的设计备忘，本轮不实现、不运行该模块。它将来输出的数据用于版本化修订规则，不能把本库示例当成已经历史验证的结论。
