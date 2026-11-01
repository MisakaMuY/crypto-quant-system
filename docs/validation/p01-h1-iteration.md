# P01 第二代：确认入场、成本核对和代际状态

截至本次实现，真实历史研究完成的是第一代 P01 双向 v1.0。Claude 的 TRAIN 总结见沟通区评论 6527986892；DeepSeek 的 H1/H5 方案见 6528431636。`research-runs/gen2` 是批次目录名，不等于第二代策略已完成。第二代代码完成和第二代真实回放完成必须分别记录。

## 冻结规则

- 基线 `P01_DUAL_5M` v1.0 保留。新版为独立注册项 `P01_DUAL_CONFIRM_5M` v1.1。
- 突破 K 线收盘时执行原版趋势、通道、ATR、相对成交量规则；只用当时已收盘数据。
- 再等一根 5m K 线：做多收盘严格高于突破前冻结的通道上沿 B，做空严格低于下沿 B。确认根不要求再次放量，不增加新的趋势过滤。
- 确认成功后，最早下一根开盘入场。入场价格上限仍使用“最新已收盘价加/减 0.25 ATR”的原规则，ATR、止损和结构失效线沿用突破时冻结值。超限、止损或强平风险不合格仍拒绝。
- 仅接即时/SCAN；条件模式保持原版，不把未实现的条件 H1 算作完成。
- H1 比基线多读取一根前置 K 线，使其内部判断前一突破的历史长度与基线完全一致。两版本的 T、评估区间、种子、费用和参数相同；前置历史起点允许相差一根，已消费窗口包含这根额外历史。

## 自动迭代边界

`prepare-h1-iteration` 校验父代批次收据，继承一致的基线 SCAN 参数及扫描时长、配置和成本口径；不会把父代非默认参数恢复默认值。不一致父代或改变扫描时长会报错。候选只保留 2021–2024 TRAIN，并排除父代链及通过 `--observed-archive` 明确列出的全部独立批次已消费/重叠窗口；每个档案校验收据，规格记录其 spec/report 摘要。必须由运行者列全所有已观察档案，不能自动发现遗漏的档案。每个选中窗口同时跑基线和 H1；数量不足时失败，不重复补抽。

生成规格时打印 `FROZEN_NOT_RUN`，这表示尚未验证。运行后 `IterationReview.json.structured_summary` 自动汇总 TRAIN 状态、模型 R 和观察到的离场代码，并包含规格/报告哈希；父代收据覆盖该总结。VALIDATION、SEALED_OOS、REGRESSION 不进入 TRAIN 分析。收益缺成本时仍为未知，不能据此晋级。共同成交对的差值有选择偏差警告，不等于所有窗口的策略收益。

改进后的旧窗口只能标 REGRESSION；下一代真实验证必须用未参与改进的新窗口。2025 只检验冻结候选版本，封存段只在最终流程释放。自动总结不把离场相关性当作失败原因证明，也不无限自动调参或宣布策略达标。

## H5 止损成本核对

每案新增 `results/StopCostAudit.json`。已解析的普通止损按模型账本拆成：理论 −1R、跳空/成交价与标记价基差调整、worst-bar 模型调整、配置的退出滑点、手续费、已定价资金费和剩余误差。入口滑点已包含在实际入场价对应的风险分母中。

OHLC 无法分开真实跳空、成交价与标记价偏离和实际成交顺序。因此这里是模型算术对账，不能把 worst-bar 差额命名为真实滑点。遇到未解析强平路径或非普通止损，不编造拆解；资金费未定价时净 R 保持 null。

## 在有本机历史数据的环境运行

以下为 PowerShell 示例，先同步本项目代码。数据仍由 `config/data.local.yaml` 读取，不在代码写死 D 盘路径。`$parent` 必须指向含四件套且状态为 `COMPLETE` 的合格父代目录；不得修改旧档状态或收据绕过检查。原有 `research-runs/gen2/run` 的收据可核验，但批次为 `COMPLETE_WITH_ERRORS`，不能直接用于以下命令。抽样前还须排除所有独立历史批次已观察或重叠的窗口；使用重复的 `--observed-archive` 列出每个独立批次；检查不能自动发现未列出的档案。原目录还存在不属于这三个批次的单案例窗口；须通过重复的 `--observed-case` 提供每个单案例的 input 目录。单案例只用于保守排除，旧格式收据通过关键输入哈希及 manifest 身份核验，不意味着其数据或收益已完全验证。

```powershell
$version = git rev-parse HEAD
$parent = "<合格父代的 run 目录>"
$oldRuns = "<原 research-runs 目录>"
# 还须按实际目录向下面的准备命令逐一追加 --observed-case "<单案例 input 目录>"。
$pool = python -c "from app.validation.batch import default_pool; p=default_pool(); assert p is not None, 'missing pool'; print(p)"
python -m validation_core pool-candidates --pool $pool --first-month 2021-01 --last-month 2024-12 --history-days 22 --eval-hours 30 --per-symbol-month 3 --seed 17 --output research-runs/h1-candidates.json
python -m validation_core prepare-h1-iteration --previous $parent --observed-archive "$oldRuns/gen1/run" --observed-archive "$oldRuns/gen2trial/run" --observed-archive "$oldRuns/gen2/run" --candidates research-runs/h1-candidates.json --count 200 --seed 17 --code-version $version --windows-per-symbol 3 --scan-hours 24 --output research-runs/h1-spec.json
python -m validation_core run-generation --spec research-runs/h1-spec.json --previous $parent --output research-runs/h1-result
```

这些命令使用已有本地数据，不下载行情或读取账户密钥。不要把合成测试数据运行标成真实第二代结果。完整批次及原始行情不在云工作区时，状态应写“等待本机真实回放”，不可声称已经得到第二代收益。

输出目录和规格采用独占创建，不覆盖旧实验。失败后修复输入，保留原结果并换新输出目录重跑同一冻结规格；新策略变更必须另建代际规格。

## 缺口补充与基线重放

Misaka 于 2026-11-01 明确确认采用路径 A：补齐可核验的数据，在独占新目录重跑基线，保留原行情和旧档案。本机旧窗口 REGRESSION 重放结果见 `reports/p01-baseline-recovery-20261101.json`；批次 COMPLETE 只表示任务完成，资金费及准入限制仍保留，不等于策略通过验证。

`run-generation --recovery-manifest <manifest.json> --store-dir <原行情目录>` 可在读取时合并已归档的 5m 日度补充数据。清单逐项核验字节 SHA256、官方日度 URL 和连续 UTC 日；与原数据重叠且数值不同则报错，不覆盖原文件。冻结规格的 changes 必须包含 `RECOVERY_MANIFEST_SHA256=<清单文件 SHA256>`，防止运行时悄悄替换补充集。

清单本身不是发布方签名：收集时须另行校验发布方 CHECKSUM。底层月文件原始来源的限制、未定价资金费和 OHLC 路径假设仍保留；补齐已知窗口不代表全部历史质量合格。

旧窗口用当前模型重放时标 REGRESSION，并使用新的 code_version、规格和独占输出目录；记录来源旧规格的哈希及模型变化。特别是当前模型增加实际成交名义上限复查、mark 强平路径不确定标志和不完整成本标志，不能把旧版与新版的 R 差额全部归因为 H1。重放基线不是下一代盲测。
