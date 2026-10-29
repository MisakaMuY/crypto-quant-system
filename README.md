# crypto-quant-system

加密货币 USDT 本位永续合约的短线量化自动交易系统（简称「系统」）。

当前阶段：搭建流水线 `数据采集 → 策略 → 回测 → 模拟盘 → 小资金实盘`。目前只有桌面程序的界面框架，没有任何交易或数据功能。

所有协作者（人和 AI）开工前先读 [AGENTS.md](AGENTS.md)。

## 运行（Windows PowerShell）

首次安装：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

打开桌面程序：

```powershell
.\.venv\Scripts\python.exe -m app
```

检查与测试：

```powershell
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\python.exe -m pytest
```
