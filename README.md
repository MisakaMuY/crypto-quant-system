# crypto-quant-system (v2)

欧易（OKX）USDT 本位永续合约短线量化自动交易与智能择策桌面系统。

协作者开工前先读 [AGENTS.md](AGENTS.md)。

## 核心能力（v2）

- **全自动交易引擎 (`trader/`)**：直连 OKX v5（支持模拟盘 / 实盘切换、逐仓 / 全仓、1–100x 杠杆、市价 / 限价、自动识别 `net_mode` / `long_short_mode`），开仓同时在交易所端挂止损与止盈（`attachAlgoOrds`），支持持仓超时 / 停滞 / 离场信号自动平仓、SQLite 持久化、重启对账与 `trades.csv` 导出。
- **31 个可执行策略库 (`strategies_v2/` + `validation_strategies/`)**：覆盖趋势、均值回归、价格行为、横截面、加密衍生品，以及从零实现的完整程序化**缠论**（K 线包含合并 → 顶/底分型 → 严格成笔 → 中枢 `[ZD, ZG]` → MACD 面积背驰 → 一/二/三类买卖点）。完整 90 卡片审核表见 [docs/strategies/AUDIT_90_STRATEGIES.md](docs/strategies/AUDIT_90_STRATEGIES.md)。
- **单币量化画像 + 智能择策引擎 (`trader/adaptive_selector.py`)**：对每个币实时计算 Kaufman 效率比（ER）、Lo-MacKinlay 方差比（VR）、ADX、布林压缩分位、实时资金费率与缠论结构，并对近 240 根 K 线执行含手续费/滑点的因果滚动回测（贝叶斯收缩），动态为每只币挑出 Top-K 最优策略组合并加权共识驱动自动交易。
- **桌面应用 (`app/`)**：PySide6 深色交易工作台，含 6 个模块：**自动交易**、**智能择策**、**行情与下单**、**历史回测**、**策略研究**、**数据采集**。

## 运行（Windows PowerShell）

> Windows + Python 3.14 环境下，请将虚拟环境建在 C 盘（D 盘 venv 存在 `_ssl`/`_ctypes` DLL 加载问题）。

```powershell
python -m venv C:\Users\a\.venvs\quant-app
C:\Users\a\.venvs\quant-app\Scripts\python.exe -m pip install -e ".[dev]"

# 启动桌面程序
C:\Users\a\.venvs\quant-app\Scripts\python.exe -m app

# 命令行工具
C:\Users\a\.venvs\quant-app\Scripts\python.exe -m trader check
C:\Users\a\.venvs\quant-app\Scripts\python.exe -m trader profile BTC-USDT-SWAP
C:\Users\a\.venvs\quant-app\Scripts\python.exe -m trader scan
C:\Users\a\.venvs\quant-app\Scripts\python.exe -m trader run
```

## 检查与测试

```powershell
C:\Users\a\.venvs\quant-app\Scripts\ruff.exe check trader strategies_v2 app/pages/auto_trader.py app/pages/selector_lab.py app/pages/okx_trade.py app/pages/data_page.py tests/test_trader_v2.py
C:\Users\a\.venvs\quant-app\Scripts\python.exe -m pytest -q tests/test_trader_v2.py
```
