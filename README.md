# crypto-quant-system

加密货币 USDT 本位永续合约的短线量化自动交易系统（简称「系统」）。

当前阶段：Python桌面、研究策略和OKX研究模拟执行持续开发；尚未完成整体自动交易验收或S2准入。2026-11-17起，默认OKX接口迁移为固定版本的官方Agent Trade Kit core，保留原策略、风险、订单账本与历史资料。迁移范围及未完成项见 [官方迁移说明](docs/exchange/official-migration.md)。

所有协作者（人和 AI）开工前先读 [AGENTS.md](AGENTS.md)。

## 运行（Windows PowerShell）

首次安装：

官方接口运行需要Node.js 18+。发布包自带固定官方core产物及版权声明；缺失或校验失败会明确报错，不自动切换接口。源码重建步骤见迁移说明。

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
