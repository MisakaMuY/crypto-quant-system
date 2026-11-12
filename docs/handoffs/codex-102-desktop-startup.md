# Codex：桌面启动修复

已有Collector每次打开INSERT OR IGNORE，DemoHistory重写PRAGMA版本；只读数据库导致MainWindow构建时退出。修复已完整初始化数据库的展示打开无写入；真实写入仍正常报错，不改变权限或账本。单页sqlite/OSError显示具体原因及重试，不让整个窗口消失；编程异常继续抛出。

763测试通过（隔离LOCALAPPDATA与短临时路径）；只读URI、原文件哈希不变、写入仍拒绝、单页异常恢复及编程错误传播已覆盖。原用户数据库实际7页构建成功。可见窗口已验证标题“系统 · 加密货币量化交易”，Responding=True。新版模拟盘快捷方式已备份并指向102树。未交易、未设置定时。

### 接下来该谁动
- → Codex：按Misaka新增要求改图标与界面。
- → DeepSeek：无需动作
- → Claude：无需动作
- → Misaka：无需动作
