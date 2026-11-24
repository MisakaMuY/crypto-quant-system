"""内置使用说明与量化名词解释中心（集成于设置中心与策略升级中心）。"""

from __future__ import annotations

from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from app.expandable import attach_expand_button
from app.theme import is_light_theme

WORKFLOW_GUIDE_TEXT = """【一、全系统核心闭环：从历史数据 → 随机盲测 → 实盘/模拟盘 → 四源汇合进化】

本系统是一套具备「自我验证与代数进化能力」的加密货币量化交易工作台。完整使用流程分为以下 5 步：

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
第一步：准备与分级优化本地历史数据
📍 入口：【历史回测】页 → 右侧 Tab 2【📦 历史数据采集与分级管理】
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
1. 如需补充新的历史月份或币种，在「下载币安公开历史 K 线 / 标记价 / 资金费率」填写交易对、起始/结束月份与周期（推荐 5m 15m），点击「开始下载」。
2. 下载后点击「🧹 整理优化数据库 · 分级索引」：
   • 系统会自动扫描本地全部 5m K 线、标记价与资金费率，生成 v2 分级可用池索引；
   • 自动将所有币种划分为三级：
     - 主力主流币 (Tier-1)：BTC、ETH、SOL、BNB、XRP、DOGE 等核心高流动性币（进化权重 1.5x）；
     - 活跃永续合约 (Tier-2)：欧易与币安均可交易的常规永续合约（进化权重 1.0x）；
     - 训练扩展池 (Tier-3)：无欧易永续或已退市币种（自动使用零费率/收盘价容错回退，仅作广谱训练，进化权重 0.35x）。

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
第二步：运行随机抽样因果盲测 & 智能止盈 A/B 检验
📍 入口：【历史回测】页 → 左侧参数栏 + 右侧 Tab 1【📊 随机盲测对比明细】
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
1. 在左侧设置参数，也可直接点击「⚡ 自动历史回溯（随机安全填参并开跑）」或「🎲 随机安全填参」让系统自动填入安全区间的合理参数：
   • 量策代数：选择当前要检验的代数（如 Gen-2 / Gen-3）；
   • 交易模式：默认「全模式智能随机轮换（最充分验证 · 推荐）」，每次自动回溯会在「短线快周转 (20~60m)」「标准日内短波 (1~4h)」「趋势波段持仓 (4~12h)」「主流稳健低回撤」4 套经过实证校对的安全模式中按权重轮换抽参，亦可单独指定某一模式深入验证；
   • 币池抽样重心：日常升级强烈推荐「主力主流币优先 (~80%核心主流+20%活跃永续)」，避免小山寨异常插针带偏策略参数；
   • 随机抽币数量 & 每币切点数：例如抽 10~24 个币 × 每币 2~5 段；
   • T 后验证时长：短线/标准/稳健 ≥ 2.0h（默认 2.5~6.0h）、趋势波段 ≥ 4.0h（默认 8~16h）；若低于模式最低门槛或设固定 >=50x 对照实验，系统会自动隔离标记为「仅实验对照(不升级)」防污染；
   • 单笔止损风险：范围 0.5%~25.0%（默认 2.0%），含义是单笔触发止损时最多允许亏掉模拟本金 (100U) 的 X%；
   • 直观资金账本：顶部与表格同时展示「100U 模拟资金变化（含最大回撤/盈亏比）」与「每切点 1U 试投变化列（例如 1.00→1.42U）」，并在批次标题记录当轮全部参数与交易模式；
   • 支持手动点击顶部「屏蔽升级 / 恢复升级」或「移除此批次」清理任意测试批次。
2. 点击「🎲 开始随机抽样盲测验证」：
   • 右侧表格会逐笔展示切点 T 预测、动态换策次数、模拟操作、止盈评价、真实走势、最高浮盈 MFE、净 R 与差异归因；
   • 每批盲测完成后，关键摘要、智能止盈判例与智能动态杠杆判例会自动汇入「策略分析 → 策略升级数据采集中心」。

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
第三步：单币择策诊断、策略研究与 K 线看盘下单
📍 入口：【策略分析】页 & 【K线行情与下单】页
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
1. 【策略分析 → ⚡ 单币智能择策与缠论诊断】：
   • 选择目标永续合约与「交易模式」（短线快周转 / 标准日内 / 趋势波段 / 主流稳健），一键诊断当前行情状态、缠论结构以及 Top-K 策略实证评分；分析期间可随时点击「⏹ 停止」立即中止拉取与计算。
2. 【策略分析 → 📚 策略研究（31 策略总库）】：
   • 查阅全部 31 个实装策略的所属流派、适用行情、核心入场/出场逻辑及当前启用状态。
3. 【K线行情与下单（顶部导航图标页）】：
   • 查看多周期（1s / 1m / 5m / 15m / 1h）实时动态 K 线与量化预测轨迹云带；
   • 右侧下单面板支持手动市价/限价开仓，可选「智能动态杠杆」或「固定杠杆」（动态模式实时预估当前币种推荐杠杆倍数），勾选「启用动态智能止盈止损系统」后，手动单也会由系统自动计算自适应止损/止盈并托管移动保本与 ATR 追踪。

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
第四步：欧易模拟盘 / 实盘自动托管交易
📍 入口：【自动交易】页
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
1. 在左侧「启动前参数配置」中设定：
   • 交易环境：建议先在「模拟盘 (Demo)」充分运行，稳定后再切「实盘 (Live)」；
   • 合约与下单设置：逐仓/全仓、杠杆模式（推荐「智能动态杠杆」+ 设定最高上限；或选「固定杠杆」严格按设定倍数执行）、单笔风险比例（推荐 1.0%）、启用智能止盈止损；
   • 交易币池与策略选择：选择量策代数、交易模式（短线快周转 / 标准日内短波 / 趋势波段持仓 / 主流稳健低回撤）与智能择策；顶部与左侧 4 个主导航栏还支持直接鼠标拖拽调整排列顺序（自动保存同步）。
   • 左上角侧栏收起与品牌图标联动：点击左上角缩略按钮收起侧栏时，5 方块标志会平滑缩放停靠到顶栏左侧，导航栏随之外移贴左；点击左上角小标志即可动画展开还原。
2. 点击「保存并应用设置」（按钮变为「✓ 已设置好」），再点击「▶ 启动自动交易」。
3. 运行期间，所有已平仓交易（无论是盈利锁盈单，还是止损/回吐亏损单）都会自动记录止盈模式并同步至升级中心；也可在「历史成交」标签页随时点击「📥 采集交易与智能止盈记录到升级中心」。

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
第五步：四源汇合分析、状态标记、一键升级与迭代历史归档
📍 入口：【策略分析】页 → Tab 3【策略升级数据采集中心】
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
该中心统一收集并融合四大核心数据源（各案例均带颜色对勾状态标记）：
  ① 历史回测随机盲测结果（同步展示于「回溯验证案例库」与「历史回测」表）
  ② 欧易实盘 / 模拟盘全部已平仓交易与亏损回吐案例（「实盘/模拟盘交易与亏损案例库」）
  ③ 回溯验证与实盘/模拟盘的「智能止盈选择系统」专项分析
  ④ 回溯验证与实盘/模拟盘的「智能动态杠杆选择系统」专项分析

状态颜色与刷新机制：
• 蓝色对勾「✓ 已收集(待升级)」：已进入采集中心但尚未用于生成新一代量策；
• 绿色对勾「✓ 已升级(Gen-N)」：已被升级系统采纳并融入指定代数 Gen-N（同步标在历史回测、自动交易历史成交与采集中心）；
• 点击右上角「刷新工作区」：可将已升级处理完成的样本从当前工作区列表中清空，仅保留待升级新样本；所有历代样本数、时间与策略功过榜快照均永久累积在「收集迭代历史」与功过榜历史下拉框中！

累积一定样本后，直接点击右上角超级主按钮即可一键走完完整进化闭环：
【一键采集升级 · 启动 Antigravity】（全自动串联 4 步，省心高效）：
   1. 自动全量采集：自动扫描欧易模拟盘 + 实盘全部已平仓交易（盈利锁盈与亏损回吐）、智能止盈、智能动态杠杆与随机盲测样本；
   2. 自动本地参数级快速进化并归档：生成 `Gen-(N+1)` 并写入「收集迭代历史」（含时间戳与新增/累计数量统计），同时立刻全域同步到【自动交易】、【K线行情→行为预测】、【单币择策】、【智能止盈】、【智能动态杠杆】与【历史回测】；
   3. 自动生成最新四源完整诊断简报 `AI_EVOLUTION_BRIEF_LATEST.md` 并将深度优化指令自动复制到剪贴板；
   4. 自动唤起并置顶桌面版 Antigravity（专属窗口默认为「量策技术升级」，可在「设置 → 窗口与维护」自定义修改），切到专窗直接按 `Ctrl+V` 回车即可由 AI 继续代码级深度重构与同种子对比验收！

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
第六步（快捷入口）：双击左上角 5 方块图标进行「系统运行体检与漏洞审计」
📍 入口：主窗口左上角或左侧边栏顶部的 5 方块品牌图标（双击）
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
• 双击图标将弹出菜单：
  1) 【系统综合运行体检与漏洞审计】：自动扫描欧易历史平仓、盲测归因与当前短线配置，按持仓时长分段（<15分钟 / 15~30分钟 / 30~60分钟 / 60~120分钟 / >120分钟）定位亏损与手续费漏损点，列出高/中危漏洞与改进建议，并可在 Tab 2 查阅和记录「综合调整历史记录」。
  2) 【生成体检简报 · 唤起 Antigravity 深度分析】：一键导出 `SYSTEM_HEALTH_AUDIT_LATEST.md` 并唤起 Antigravity 进行全局排障优化。
  3) 【重播启动动画】：随时从左上角重新预览 CryptoQuant 动态开场动画（也可在「设置 → 外观与主题」中开关）。
"""

MODULES_GUIDE_TEXT = """【二、四大顶层页面与核心功能模块速查】

1. 【自动交易】（全自动多币扫描、智能择策开仓与动态保本追踪主控台）
   • 顶部状态栏：连接状态、交易模式切换（模拟盘 Demo / 实盘 Live）、账户权益、今日实现盈亏、连亏计数与「启动自动交易 / 停止」按钮。
   • 左侧参数配置抽屉（可向左拖拽边界收起）：
     - 合约与下单设置：保证金模式（逐仓/全仓）、杠杆模式与上限、市价/限价、单笔风险比例或固定保证金、智能止盈止损总开关（关闭则按手动止损/止盈百分比执行）。
     - 止盈止损与可选风控：交易所端止损/止盈、单币自适应止盈、自动移动保本、自适应追踪止盈、强平保护与自动降杠杆、超时/停滞平仓、日最大亏损与连亏熔断。
     - 交易币池与策略选择：量策代数选择（Gen-1 / Gen-2 / Gen-3...）、智能择策或经典手动勾选、固定监控币种 + 24h 成交额前 N 活跃币。
   • 右侧实时监控标签页：
     - 当前持仓：实时展示未实现盈亏、强平价、当前止盈/止损触发价及预估盈亏金额，支持一键市价平仓。
     - 当前委托 / 策略条件单：查看挂单与交易所端止盈止损算法单明细。
     - 实时策略扫描：展示每轮对监控币池的市场状态识别、入选策略、信号方向与倒计时。
     - 历史成交：SQLite 持久化的全部已完成交易记录（含绿色/蓝色对勾收集与升级状态标记），顶部含「采集交易与智能止盈记录到升级中心」按钮。

2. 【策略分析】（单币诊断 + 31 策略总库 + 策略升级数据采集中心）
   • Tab 1【单币智能择策与缠论诊断】：
     - 实时拉取目标币种 K 线，输出量化特征画像（趋势效率、ADX、波动率分位、资金费率）、缠论结构诊断（分型、笔、中枢区间、买卖点与背驰）及 Top-K 入选策略回测实证评分。
   • Tab 2【策略研究（31 策略总库）】：
     - 展示系统实装的全部 31 个量化策略（趋势 10、均值回归 5、价格行为 6、缠论 3、横截面 3、衍生品 2 及基线策略），支持按类别、行情状态与关键词筛选查看详细交易逻辑。
   • Tab 3【策略升级数据采集中心】：
     - 子页 1「四源汇合诊断与策略功过榜」：查看四源样本汇总、四大待改进模块占比、系统进化建议与各子策略加权均 R 排行榜（支持切换查看当前工作区 / 历史累计 / 任意一轮迭代快照）。
     - 子页 2「回溯验证案例库」：直接在升级中心内查看来源 1（随机盲测）全部切点案例，带绿色「✓ 已升级(Gen-N)」/ 蓝色「✓ 已收集(待升级)」状态标识，并支持按当前工作区与全部历史筛选。
     - 子页 3「实盘/模拟盘交易与亏损案例库」：查看从欧易模拟盘/实盘采集的全部已平仓记录及其状态对勾标记、盈亏/回吐筛选与逐笔归因诊断。
     - 子页 4「智能止盈选择系统专项分析」：对比回溯与实盘/模拟盘中「智能止盈 vs 手动止盈止损」的胜率、均 R、MFE 捕获率、判例分布与调参建议。
     - 子页 5「智能动态杠杆专项分析」：对比回溯与欧易实盘/模拟盘中「智能动态杠杆 vs 固定杠杆」的平均实际倍数、强平/避强平统计与调参建议，并自动驱动新一代量策进化杠杆安全系数。
     - 子页 6「收集迭代历史」：永久累积保存每一轮升级的时间戳、本轮新增样本数、累计样本总数、各指标快照与策略调权清单；配合「刷新工作区」实现清爽增量迭代。

3. 【K线行情与下单】（实时图表、量化预测与手动辅助交易）
   • 支持 1s、1m、5m、15m、1h 多周期实时 K 线、均线/布林带/成交量叠加与 GPU OpenGL 硬件加速渲染。
   • 实时绘制未来量化预测路径（自动同步当前最新量策代数参数）、置信区间云带、支撑/阻力位与缠论笔段标注。
   • 右侧可收起下单面板：支持手动开多/开空/平仓，支持「智能动态杠杆」或「固定杠杆」及一键开启「动态智能止盈止损系统」。

4. 【历史回测】（随机抽样因果盲测 + 本地历史数据仓库管理）
   • 左侧「随机盲测参数设置」：设置量策代数、币池抽样重心、起止月份、随机抽币数、每币切点数、T 后验证时长、智能/手动止盈模式、动态/固定杠杆与随机种子。
   • 右侧 Tab 1【随机盲测对比明细】：按批次查看随机盲测汇总指标、筛选不同归因类型的案例，展示该批次与逐笔的「✓ 已升级(Gen-N)」/「✓ 已收集(待升级)」颜色对勾状态，点击任意行可查看完整动态换策轨迹与 T 前后对比。
   • 右侧 Tab 2【历史数据采集与分级管理】：查看本地历史数据仓库统计、下载币安公开历史数据、更新成交额候选池、一键执行「整理优化数据库 · 分级索引」。
"""

# (类别, 名词术语, 详细解释与实战举例)
GLOSSARY_ITEMS: tuple[tuple[str, str, str], ...] = (
    (
        "量策进化与功过榜",
        "建议淘汰 / 建议本代暂停 (待AI重构)",
        "【绝不是删除策略代码！】31 个策略的源码永远完整保留在策略库中。当某个策略同时触发 3 条严苛红线（① 加权样本数 ≥ 4.5；② 胜率 < 28%；③ 加权平均 R ≤ -0.45R）时，点击「一键升级新一代」会将其加入新一代量策（如 Gen-3）的 disabled_strategies（本代暂停名单），不让它继续自动开单亏钱。你随时可以切回旧代数，或点击「🤖 召唤 AI 处理」让 AI 修复该策略的入场/止损代码后重新启用。",
    ),
    (
        "量策进化与功过榜",
        "建议大幅降权 (-28%) / 建议降权",
        "针对近期表现偏弱（如加权均 R < -0.18R 或胜率 < 34%），但尚未触及暂停红线的策略。升级新一代时不会停用它，而是将其在智能择策中的评分权重乘以 0.72（下调 28%，最低降至 0.25）。降权后平时少派它上场，只有当某币种当前行情与它极度契合、滚动实证分极高时才会被选中。",
    ),
    (
        "量策进化与功过榜",
        "建议提权优先 (+18%)",
        "针对在主力主流币与实盘/模拟盘中表现优异（加权样本 ≥ 2.0、胜率 ≥ 45% 且加权均 R > +0.14R）的高贡献策略。升级新一代时会将其择策权重乘以 1.18（上调 18%，最高至 1.85），在同类行情下优先采用其信号。",
    ),
    (
        "量策进化与功过榜",
        "保持观察",
        "策略样本量尚少（< 2 笔）或盈亏处于正常波动区间（-0.15R ~ +0.14R），在新一代进化时保持其当前权重 1.0 不做激进调整。",
    ),
    (
        "量策进化与功过榜",
        "量策代数 (Gen-1 / Gen-2 / Gen-3...)",
        "保存在 config/quant_generations.json 中的完整量化策略参数版本快照。每一代包含：各子策略权重 (strategy_weights)、本代暂停策略名单 (disabled_strategies)、准入质量分门槛、手续费安全倍数、动态重扫周期、移动保本触发 R 与 ATR 追踪止盈参数。升级出新一代后，可在「自动交易」与「历史回测」立刻切换使用。",
    ),
    (
        "量策进化与功过榜",
        "四大差异归因模块",
        "系统对每笔亏损、回吐或踏空案例自动诊断出的改进指向：\n"
        "1) 动态择策层 (DYNAMIC_SELECTOR)：T 后行情状态突变，旧策略切换偏慢，需缩短重扫周期或调低异动重扫阈值；\n"
        "2) 策略内容层 (STRATEGY_LOGIC)：入场后直接反向止损或遇假突破，需降权该子策略或优化其入场过滤逻辑；\n"
        "3) 止盈保本追踪层 (EXIT_AND_TRAIL)：方向看对且盘中曾出可观浮盈（如 >+0.8R），但最终回吐转亏，需提前保本或收紧追踪；\n"
        "4) 择策门槛层 (SELECTOR_THRESHOLD)：真实行情走出大单边，但因准入评分或费率门槛过严而观望踏空，需适度放宽门槛。",
    ),
    (
        "量策进化与功过榜",
        "进化权重 (Evolution Weight) 与 1.25x 实盘加权",
        "为防止流动性差的山寨币插针污染策略升级，系统按币种分级赋予不同进化权重：主力主流币 Tier-1 为 1.5x，活跃永续 Tier-2 为 1.0x，无永续/退市训练币 Tier-3 为 0.35x。同时，来自欧易模拟盘/实盘的真实成交记录会在此基础上再乘以 1.25x 真实度权重。",
    ),
    (
        "量策进化与功过榜",
        "收集迭代历史与刷新工作区",
        "每完成一次「一键采集升级」，系统会将该轮的时间戳、本轮新增回溯/欧易样本数、累计样本总量、各模块占比与当轮「子策略功过榜」快照永久归档到「收集迭代历史」。之后点击「刷新工作区」，已升级处理的样本就会从当前工作区列表中清空（保留未升级新样本），方便清爽开启下一轮采集与迭代；在「子策略功过榜」上方下拉框也可随时切换查看历史快照。",
    ),
    (
        "量策进化与功过榜",
        "绿勾 ✓ 已升级(Gen-N) vs 蓝勾 ✓ 已收集(待升级)",
        "在【历史回测】、【自动交易 → 历史成交】与【策略升级数据采集中心】表格中，每条记录都带有颜色状态标记：\n"
        "• 绿色「✓ 已升级(Gen-N)」：代表该记录已被升级中心采集，并且已正式参与某一代（如 Gen-3）的进化处理与归档；\n"
        "• 蓝色「✓ 已收集(待升级)」：代表该记录已进入升级中心，但尚未执行「一键采集升级」。",
    ),
    (
        "智能止盈与风控指标",
        "R（风险单位 / 风险收益倍数）",
        "量化交易中最核心的标准化盈亏单位。1R 定义为「该笔订单从入场价到初始止损价的风险距离」（例如单笔风险设为账户权益的 1%，则打初始止损固定亏 -1.0R = 亏 1% 本金；若赚了初始止损距离的 2.5 倍，即 +2.5R = 赚 2.5% 本金）。使用 R 可以跨不同价格的币种、跨不同杠杆公平评估策略真实水平。",
    ),
    (
        "智能止盈与风控指标",
        "盘中最高 MFE (+R) 与 最大逆向 MAE (-R)",
        "• MFE (Maximum Favorable Excursion，最大有利位移)：持仓期间价格向有利方向最多冲到过多少 +R（即盘中最高浮盈倍数）。若某单 MFE 达到 +1.4R 最终净 R 却是 -1.0R，说明曾大赚却坐过山车变亏损。\n"
        "• MAE (Maximum Adverse Excursion，最大不利位移)：持仓期间最多承受过多少浮亏 -R。",
    ),
    (
        "智能止盈与风控指标",
        "MFE 捕获率 (MFE Capture Ratio)",
        "计算公式：最终已实现净 R ÷ 盘中最高 MFE R。用来衡量「智能止盈选择系统」把盘中最大浮盈成功锁住落袋的效率。例如盘中最高冲到 +2.0R，追踪止盈在 +1.5R 平仓落袋，则 MFE 捕获率为 75%。",
    ),
    (
        "智能止盈与风控指标",
        "单币自适应止盈 + 手续费安全门槛",
        "智能止盈系统的第一层：开仓前根据该币种当前波动率分位、ATR 幅度以及处于「趋势」还是「震荡」状态，自动缩放止盈目标 R（趋势放大格局、震荡加快落袋），并强制校验「预期止盈空间 ≥ 往返手续费(约0.14%) × 安全倍数」，空间不够扣手续费的鸡肋单直接拒单。",
    ),
    (
        "智能止盈与风控指标",
        "自动移动保本 (Breakeven Lock)",
        "智能止盈系统的第二层：当持仓浮盈达到保本触发门槛（如 Gen-2 默认 +0.72R）后，系统自动将止损线移动到「入场均价 + 手续费与利润缓冲（如 +0.18R）」之上，彻底锁死该单绝不会再由盈转亏。",
    ),
    (
        "智能止盈与风控指标",
        "ATR 动态追踪止盈 (Trailing TP)",
        "智能止盈系统的第三层：当持仓浮盈突破追踪触发门槛（如 +1.0R）后，止损线转为跟随盘中最高价（多单）或最低价（空单），按「ATR 波动率 × 状态系数」动态上移抬升。一旦行情见顶回撤触及追踪线即自动平仓锁利。",
    ),
    (
        "智能止盈与风控指标",
        "智能止盈 6 类评估判例",
        "系统对每笔交易的止盈离场质量做出的反事实诊断：\n"
        "• 保本/追踪锁盈有效 (SMART_SAVED_PROFIT)：通过移动保本或 ATR 追踪止盈落袋，成功躲过了离场后的行情回撤；\n"
        "• 精准命中自适应止盈 (SMART_TP_HIT)：价格精准触及自适应校准的止盈目标价止盈；\n"
        "• 追踪/保本偏紧踏空后段 (SMART_TOO_TIGHT)：过早被保本或追踪止损扫出，而离场后行情继续大幅单边冲高（升级时会自动适度放宽追踪 ATR 倍数）；\n"
        "• 锁盈偏迟导致浮盈回吐 (SMART_GIVEBACK_LATE)：盘中 MFE 曾达到 ≥+0.75R 却未及时锁住，最终回吐转亏（升级时会自动下调保本触发 R 并收紧追踪）；\n"
        "• 直接止损/未入浮盈 (SMART_DIRECT_SL)：入场后未走出明显浮盈即触发初始止损（问题在入场策略而非止盈系统）；\n"
        "• 手动固定止盈止损对照 (MANUAL_EXIT)：关闭智能止盈后按手动固定止损/止盈百分比执行的对照样本。",
    ),
    (
        "回溯盲测与数据分级",
        "随机切点 T (Cut Time T) 与严格因果盲测",
        "在历史回测中，系统先随机抽取币种和可用月份，再在该月内随机抽取一个时间点 T。T 时刻之前的 K 线作为已知历史供量策建模选策；T 时刻之后的 K 线被严格当作未知的未来，按 5 分钟逐根推进模拟真实盯盘，杜绝任何偷看未来数据的「未来函数」作弊。",
    ),
    (
        "回溯盲测与数据分级",
        "T 后动态择策重选 (Dynamic Switch)",
        "在切点 T 之后未知行情的推进过程中，系统并非死守 T 时刻选出的策略，而是每隔固定周期（如每 5~6 根 K 线）或检测到波动率突增 / 行情状态切换时，仅用当时已收盘的 K 线重新评估并自动切换到更匹配的新策略；若持仓中出现高置信度反向共识还会触发 ADAPTIVE_FLIP 反转平仓。",
    ),
    (
        "回溯盲测与数据分级",
        "三级币池分级 (Tier-1 / Tier-2 / Tier-3)",
        "由「整理优化数据库 · 分级索引」自动生成的币种分类：\n"
        "• Tier-1 主力主流币（37 个核心高市值高流动性币，权重 1.5x）；\n"
        "• Tier-2 活跃永续合约（157 个欧易/币安正常交易永续币，权重 1.0x）；\n"
        "• Tier-3 训练扩展币（299 个无欧易永续或已退市历史币，权重 0.35x）：可在「全库广谱训练池」模式下扩充极端形态训练样本，同时因低权重不会带偏主流币实盘参数。",
    ),
    (
        "择策、市场状态与缠论",
        "五大行情状态 (Market Regime)",
        "系统对单币种实时识别的 5 种市场环境，不同状态下会自动路由给对应的策略流派：\n"
        "• 趋势 (TREND)：方向明朗、ADX 与效率比高 → 优先启用趋势突破与均线回踩策略；\n"
        "• 震荡 (RANGE)：价格在区间内往复波动 → 优先启用布林/RSI/区间边缘均值回归策略；\n"
        "• 压缩待突破 (COMPRESSION)：波动率极度收窄蓄势（如 NR7/布林收口）→ 优先启用波动率挤压突破策略；\n"
        "• 剧烈爆发 (BREAKOUT_VOL)：成交量与 ATR 突然放大 → 启用动量冲击与假突破识别策略；\n"
        "• 过渡 (TRANSITION)：多空胶着方向未明 → 提高准入门槛，宁可空仓观望。",
    ),
    (
        "择策、市场状态与缠论",
        "滚动实证分 (Walk-Forward Score) 与 收缩夏普/均R (Shrunk R)",
        "智能择策不仅看策略与当前行情状态的理论匹配度，还会在最近 220~240 根 5m K 线上对该币种立即做一轮快速滚动实证回测。为防止某策略只成交 1 笔碰巧暴赚产生虚高分，系统采用贝叶斯收缩（Shrunk R）将小样本收益向 0 收缩，确保选出的 Top-K 策略既有近期赚钱效应又足够稳健。",
    ),
    (
        "择策、市场状态与缠论",
        "缠论核心术语（分型 / 笔 / 中枢 / 背驰 / 一二三买）",
        "• 顶分型 / 底分型：经过包含关系处理后的三根相邻 K 线局部高点或低点转折形态；\n"
        "• 笔 (Bi)：相邻顶分型与底分型之间满足独立 K 线数量要求的真实上涨段或下跌段；\n"
        "• 中枢 (Zhongshu)：至少由连续三笔重叠价格区间构成的多空筹码密集震荡区；\n"
        "• 背驰 (Divergence)：价格创出新高/新低，但进入段与离开段的 MACD 力度或斜率明显衰减，预示趋势即将反转；\n"
        "• 一买/一卖 (1B/1S)：趋势背驰点反转入场；二买/二卖 (2B/2S)：首次反转后回踩不破前低/前高的稳健确认点；三买/三卖 (3B/3S)：突破脱离中枢后回踩不进中枢的强趋势加速点。",
    ),
    (
        "欧易合约交易基础",
        "固定杠杆 vs 智能动态杠杆",
        "系统在【自动交易】、【K线手动下单】与【历史回测】均提供两种杠杆模式：\n"
        "• 固定杠杆 (Fixed)：严格按你设定的倍数开单（如设 20x 就一直是 20x，绝不自动缩减）。适合明确控制固定倍数的手动策略；注意高倍固定杠杆时若止损宽于强平距会触发强平风控提示。\n"
        "• 智能动态杠杆 (Dynamic，推荐)：你设定的倍数作为「最高杠杆上限」（例如设 100x 表示最高不超过 100x）。每次开仓前系统会综合 4 大量化因子自动选择最合适的实际杠杆（如 35x 或 74x）：\n"
        "  1) 止损强平安全线：确保强平价永远远在止损价之外，避免未到止损先爆仓；\n"
        "  2) 5m ATR 波动率：高波剧烈行情自动降倍防插针，低波平稳主流币适当提倍；\n"
        "  3) 行情状态与信号置信度：明确趋势+高共识信号给更高倍数，震荡/过渡/极端费率期主动降倍；\n"
        "  4) 币种流动性分级：主力主流币 (Tier-1) 系数 1.0x，常规山寨永续 0.85x。\n"
        "所有动态与固定杠杆交易表现都会自动汇入「策略升级数据采集中心 → 智能动态杠杆专项分析」，在升级新一代量策时自动校准动态杠杆系数 (dynamic_lev_scale) 与强平安全缓冲 (dynamic_lev_liq_buffer)。",
    ),
    (
        "欧易合约交易基础",
        "逐仓 (Isolated) vs 全仓 (Cross)",
        "• 逐仓 (Isolated)：每笔持仓分配独立固定的保证金，万一极端行情触发强平，最大亏损严格限制在该仓位保证金内，绝不牵连账户其余资金（本系统默认推荐逐仓）；\n"
        "• 全仓 (Cross)：账户内所有可用余额共同作为持仓担保。",
    ),
    (
        "欧易合约交易基础",
        "标记价 (Mark Price) 与 强平价 (Liq Price)",
        "• 标记价 (Mark Price)：交易所综合多家现货指数与资金费率计算的公允价格，止损单与强平统一按标记价触发，防止单一合约盘口恶意插针扫损；\n"
        "• 强平价 (Liquidation Price)：保证金亏损至维持保证金率红线时的爆仓价格。开启「止损必须在强平价之前」与「自动降杠杆适配」后，系统会确保你的止损单永远在爆仓前先安全触发。",
    ),
)


class UserGuideWidget(QWidget):
    """内置使用说明与名词解释组件：包含全流程指南、模块速查与可搜索的名词解释词典。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._build_ui()
        self._refresh_glossary_table()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)

        self.guide_tabs = QTabWidget(self)

        # ---- Tab 1: Full Workflow Guide ----
        w_flow = QWidget()
        lf = QVBoxLayout(w_flow)
        lf.setContentsMargins(8, 8, 8, 8)
        self.txt_workflow = QPlainTextEdit()
        self.txt_workflow.setReadOnly(True)
        self.txt_workflow.setPlainText(WORKFLOW_GUIDE_TEXT.strip())
        attach_expand_button(self.txt_workflow, title="全系统完整闭环使用流程")
        lf.addWidget(self.txt_workflow, 1)
        self.guide_tabs.addTab(w_flow, "全流程使用指南")

        # ---- Tab 2: Page & Module Reference ----
        w_mod = QWidget()
        lm = QVBoxLayout(w_mod)
        lm.setContentsMargins(8, 8, 8, 8)
        self.txt_modules = QPlainTextEdit()
        self.txt_modules.setReadOnly(True)
        self.txt_modules.setPlainText(MODULES_GUIDE_TEXT.strip())
        attach_expand_button(self.txt_modules, title="四大页面与功能模块详解")
        lm.addWidget(self.txt_modules, 1)
        self.guide_tabs.addTab(w_mod, "四大页面功能详解")

        # ---- Tab 3: Searchable Glossary ----
        w_gl = QWidget()
        lg = QVBoxLayout(w_gl)
        lg.setContentsMargins(8, 8, 8, 8)
        lg.setSpacing(8)

        filter_bar = QHBoxLayout()
        filter_bar.setSpacing(8)
        self.cb_glossary_cat = QComboBox()
        self.cb_glossary_cat.addItem("全部类别", "ALL")
        seen_cats: list[str] = []
        for cat, _, _ in GLOSSARY_ITEMS:
            if cat not in seen_cats:
                seen_cats.append(cat)
                self.cb_glossary_cat.addItem(cat, cat)
        self.cb_glossary_cat.currentIndexChanged.connect(self._refresh_glossary_table)
        filter_bar.addWidget(self.cb_glossary_cat)

        self.ed_glossary_search = QLineEdit()
        self.ed_glossary_search.setPlaceholderText(
            "🔍 搜索名词或解释（如：淘汰、暂停、降权、R、MFE、保本、追踪、切点 T、代数、缠论...）"
        )
        self.ed_glossary_search.textChanged.connect(self._refresh_glossary_table)
        filter_bar.addWidget(self.ed_glossary_search, 1)

        self.lbl_glossary_count = QLabel()
        self.lbl_glossary_count.setObjectName("CardBody")
        filter_bar.addWidget(self.lbl_glossary_count)
        lg.addLayout(filter_bar)

        self.tbl_glossary = QTableWidget(0, 3)
        self.tbl_glossary.setHorizontalHeaderLabels(["分类", "名词 / 状态标识", "详细解释与实战含义"])
        self.tbl_glossary.verticalHeader().setVisible(False)
        self.tbl_glossary.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_glossary.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_glossary.setAlternatingRowColors(True)
        self.tbl_glossary.setWordWrap(True)
        hdr = self.tbl_glossary.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.tbl_glossary.currentCellChanged.connect(self._on_glossary_row_selected)
        attach_expand_button(self.tbl_glossary, title="量化名词解释大全", corner_inset=(12, 4))
        lg.addWidget(self.tbl_glossary, 1)

        self.glossary_detail = QPlainTextEdit()
        self.glossary_detail.setReadOnly(True)
        self.glossary_detail.setMaximumHeight(92)
        self.glossary_detail.setPlaceholderText("点击上方任意一行名词，可在此完整查看或复制该名词的详细解释。")
        lg.addWidget(self.glossary_detail)

        self.guide_tabs.addTab(w_gl, "名词解释大全")
        root.addWidget(self.guide_tabs, 1)

    def _refresh_glossary_table(self) -> None:
        cat_f = str(self.cb_glossary_cat.currentData() or "ALL")
        kw = self.ed_glossary_search.text().strip().lower()
        filtered = [
            item
            for item in GLOSSARY_ITEMS
            if (cat_f == "ALL" or item[0] == cat_f)
            and (not kw or kw in item[0].lower() or kw in item[1].lower() or kw in item[2].lower())
        ]
        self._filtered_glossary = filtered
        self.lbl_glossary_count.setText(f"共 {len(filtered)} 条")

        light = is_light_theme()
        green_c = QColor("#059669" if light else "#3bd198")
        blue_c = QColor("#2563eb" if light else "#7dd3fc")
        amber_c = QColor("#b45309" if light else "#f3c168")

        self.tbl_glossary.setUpdatesEnabled(False)
        try:
            self.tbl_glossary.setRowCount(len(filtered))
            for r, (cat, term, desc) in enumerate(filtered):
                it_cat = QTableWidgetItem(cat)
                it_term = QTableWidgetItem(term)
                it_term.setForeground(green_c if ("提权" in term or "有效" in term or "绿勾" in term) else blue_c)
                if "淘汰" in term or "暂停" in term:
                    it_term.setForeground(amber_c)
                it_desc = QTableWidgetItem(desc.replace("\n", " "))
                for col, it in enumerate((it_cat, it_term, it_desc)):
                    it.setToolTip(f"【{term}】\n{desc}")
                    self.tbl_glossary.setItem(r, col, it)
            self.tbl_glossary.resizeRowsToContents()
        finally:
            self.tbl_glossary.setUpdatesEnabled(True)

        if filtered:
            self.tbl_glossary.selectRow(0)
            self._on_glossary_row_selected(0, 0, -1, -1)
        else:
            self.glossary_detail.clear()

    def _on_glossary_row_selected(self, row: int, _col: int, _pr: int, _pc: int) -> None:
        items = getattr(self, "_filtered_glossary", [])
        if not (0 <= row < len(items)):
            return
        cat, term, desc = items[row]
        self.glossary_detail.setPlainText(f"【{cat} · {term}】\n{desc}")
