# AGENTS.md — 量化自动交易系统（v2 整修版）

> 所有 AI 协作者开工前先读本文件。本文件 + 仓库代码是唯一可信来源。
> 项目负责人：**Misaka**（物理背景，懂 Python / 蒙特卡洛 / 数据分析；Windows 原生，不用 WSL）。
> 2026-11-20 起本文件取代旧版 AGENTS.md；旧版规则、决策记录和检查点仅作历史归档，不再约束开发。

## 1. 目标

在欧易（OKX）USDT 本位永续合约上，**按已定策略全自动交易**：
选币 → 策略出信号 → 入场（交易所端同时挂止损/止盈）→ 持仓管理 → 平仓 → 继续下一笔，循环运行。

交易界面和选项与欧易 App 对齐（杠杆、逐仓/全仓、止盈止损、持仓、委托、成交）。

## 2. 角色分工

| 角色 | 负责 |
|---|---|
| **Misaka** | 提需求、做决定、验收、调度 Codex |
| **Antigravity**（研发核心） | 架构、交易引擎、策略库、智能择策、桌面主线、代码审查、版本发布与分支合并；按需向 Misaka 提出交给 Codex 的任务 |
| **Codex**（Astra 6.2 / Sol 6.2） | 由 Antigravity 规划任务、经 Misaka 派发执行（如批量历史回测、策略参数敏感性实验、新增策略实现、独立代码审查等）；产出经 Antigravity 审查后合入 `main` |
| **DeepSeek**（可选） | 策略想法、第二审查 |

## 3. 风控 = 交易器里的可选项

风控不再是写死的"红线"，而是交易设置里由用户选择的选项，代码负责**按用户选的执行**：

| 选项 | 默认 |
|---|---|
| 运行环境 | 模拟盘（切实盘需在设置里显式选择，并弹窗确认） |
| 杠杆 | 3x（1–100x 可选） |
| 保证金模式 | 逐仓（可选全仓） |
| 单笔风险（占权益 %） | 1%（仓位由止损距离反推） |
| 交易所端止损 | 开 |
| 止盈 | 按策略 `target_r` |
| 同时持仓上限 / 同币单仓 | 3 / 是 |
| 日亏停机 / 连亏停机 | 关（可开，阈值可设） |

硬性只保留两条：
1. **密钥只放本地 `.env`**，绝不进仓库、日志、提交记录；API Key 不开提币权限。
2. **默认模拟盘**，实盘必须用户在界面上主动切换。

## 4. 架构

```
strategies（validation_strategies，原样复用）
   → engine/selector（行情状态 + 优先级选计划）
   → engine/risk（按用户选项算仓位、校验）
   → engine/broker（OKX 下单 + 附带止损止盈 + 撤单 + 查询）
   → engine/position（持仓管理：超时 / 停滞 / 离场信号 → 平仓）
   → 状态存 SQLite，重启后与交易所对账
```

- 回测和实盘用**同一套**入场/离场语义。
- 外部调用都要处理超时、限流、重试；单个币出错不影响整体循环。

## 5. 开发约定

- Python 3.11+，类型注解，`ruff` + `pytest`。
- 时间统一 UTC；数量/价格按交易所 `precision` / `limits` 取整。
- 效率优先：能用的旧代码直接复用，不能用的重写；不做与交易无关的仪式性流程（冻结哈希、收据、多层授权）。
- 分支：`overhaul/*` 或 `feat/*`；Antigravity 测试通过后可自行合并。Codex 的改动由 Antigravity 审查后合并。
- 提交信息末尾注明作者（`Co-Authored-By: Antigravity` / `Codex`）。

## 6. 运行（Windows PowerShell）

venv 放在 C 盘（D 盘上的 venv 加载 `_ssl`/`_ctypes` 会失败）：

```powershell
python -m venv C:\Users\a\.venvs\quant-app
C:\Users\a\.venvs\quant-app\Scripts\python.exe -m pip install -e ".[dev]"
C:\Users\a\.venvs\quant-app\Scripts\python.exe -m app
```
