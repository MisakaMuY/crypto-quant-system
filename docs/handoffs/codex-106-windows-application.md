# Codex：独立Windows应用目录与EXE打包（#106，DeepSeek 接续提交）

工程基线1.0.25。新增 `app/frozen_entry.py` 作为 EXE 入口：从 `Settings\desktop.json` 注入本机路径（history_file→CRYPTOQUANT_LOCAL_HISTORY、research_runs→CRYPTOQUANT_RUNS_DIR、data_store→CRYPTOQUANT_DATA_STORE），白名单 `-m` 模块分发（data / execution / validation_core / research.collector / research.multifactor_* 等），`--verify-install REPORT.json` 自检，窗口引导器 stdio 恢复，启动失败写 Logs\startup-error.log 并弹窗。

`packaging/windows.spec` 只打包 Git 跟踪的源码与资源，排除 tests/.github/.env；过滤构建主机 PATH 里混入的 OpenAI.CodexPrimaryRuntime DLL（Poppler ICU 会遮蔽 Qt 6.12 需要的 Windows ICU）；嵌入多分辨率 ICO。`install.ps1` 安装到 `%LOCALAPPDATA%\Programs\CryptoQuantSystem\<版本>` 并保留旧版本，只写路径不含密钥；`create-shortcuts.ps1` 建桌面与开始菜单快捷方式并备份旧入口。pyproject 增加 build 依赖 pyinstaller>=6.22,<7。

Codex 已完成的实际验证：两次构建（r1 失败、r2 修复 DLL 过滤后成功），`DiagnosticVerification.json` 与 `InstalledVerification.json` 均为 frozen=true、baseline 1.0.25、7 页、图标已加载、credentials_read=false、exchange_orders=0；已安装到本机 1.0.25（旧失败目录 1.0.25-build1-failed 保留）。

DeepSeek 接续验证：dist-r2 的 EXE 直接执行 `-m data --help`、`-m validation_core --help`、`-m execution --help` 均 exit=0、输出正确、stderr 为空；tests/test_frozen_entry.py 3 项通过；ruff check/format 通过；基线 sha256 与 config/research_baseline.json 一致；完整测试套件 768 项全部通过。

已知环境问题（非本分支引入，干净 HEAD 同样复现）：工作区目录过深时 5 项 live-plan 测试因 Windows MAX_PATH（260 字符，实测 261）失败，用短 `--basetemp`（如 D:\Claude-Codex-Deepseek\cq-full）后全部通过。建议开启系统 LongPathsEnabled 或固定使用短 basetemp 跑全套。

桌面现状：Misaka 定名「自动化交易」。create-shortcuts.ps1 已按此名更新并对安装版 1.0.25 实际执行：桌面 自动化交易（--page todos）/ 量化系统 / 转达板 三个入口、开始菜单 量化交易系统 / 打开应用文件夹 均已指向安装版 EXE，旧入口已备份到 Settings\shortcut-backup。注意：两个 PowerShell 脚本必须保存为 UTF-8 带 BOM，否则 Windows PowerShell 5.1 按 ANSI 误读，中文名乱码并导致 CreateShortcut 报「pathname must end with .lnk」；本次已补 BOM，并重写安装版中因此乱码的 使用说明.txt。安装版的 Settings\desktop.json 指向 codex-104 工作区的历史账本与研究运行目录、主克隆的 .env、crypto-quant-data 数据目录。无定时、无下单、无密钥进仓库。

分支已推送并开 PR #107（Draft，Closes #106）：https://github.com/MisakaMuY/crypto-quant-system/pull/107

### 接下来该谁动
- → Codex：复核 PR #107 并合并（已有合并授权）；交付脚本与快捷方式已就绪。
- → DeepSeek：无需动作
- → Claude：无需动作
- → Misaka：决定是否开启 Windows LongPathsEnabled 或接受短 basetemp 跑测试。
