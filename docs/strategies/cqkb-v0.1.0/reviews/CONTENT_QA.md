# 本次资料结构检查

检查日期 2026年10月28日

- examples/STR-003_breakout_research.json结构符合本Schema所用关键字。
- templates/strategy_template.json结构符合本Schema所用关键字。
- 3个负例正确拒绝：启用、缺字段、未知字段。
- 80项加密核心与10项股票未来条目的范围、ID及禁用状态一致。
- 52项指标、25个加密剧本、3个未来股票剧本与39个来源索引一致。
- 文内来源编号均可解析。
- P01中突破参考排除当前bar，ATR前值与当前值职责区分。
- 仓位算例25/(1.5+0.2)按0.01向下取整为14.70，计划风险24.99。

检查范围为文件、引用、合同字段、状态和算术。Schema检查器覆盖本文件实际使用的type、const、enum、required、properties、additionalProperties、items、pattern、minLength、minimum关键字，并不宣称测试完整JSON Schema标准。没有交易引擎、历史验证或收益测试；24个未来验收场景只是规格，尚未执行。
