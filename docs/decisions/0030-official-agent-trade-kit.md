# 0030：官方Agent Trade Kit接替OKX传输底座

2026-11-17 Misaka明确要求以官方底座整改，替代此前0006的统一ccxt传输选择。

保留Python策略、分钟级决策、风险计算、原订单归属/幂等账本及回溯。默认make_client、公开数据源及工作台行情通过OfficialClient，调用固定OKX官方core的REST实现；ccxt仅保留异常类型兼容及显式legacy_ccxt回退。不是把官方CLI交易按钮直接挂到策略上绕过风控。

官方快照包版本1.5.1；exchange/vendor/SourceLock.json记录构建输入与产物指纹。scripts/build-official-core.mjs从独立官方源码构建单文件Node运行时，保留OKX MIT和依赖版权。启动校验产物指纹；依赖本机Node>=18，不捆绑原仓库node_modules。

桥接仅开放既有账户/行情GET及订单、撤单和逐仓杠杆POST；无提币、划转、机器人创建接口。模拟盘与公共生产行情明确传头；实盘写入拒绝。私有读取必须使用显式传入的本地API配置，无OAuth/用户profile回退。密钥仅通过子进程环境传递，不进命令行/日志/归档。错误仅保留类别和数字代码。

官方core的readOnly配置主要作用在工具注册层，本桥接另外强制检查写权限。下单POST明确retryOnNetworkError=false，保持不重发；expTime传给官方request.extraHeaders。官方privatePost便捷方法不接受extraHeaders，故桥接使用公开request方法。模拟行情请求显式simulatedTrading，避免官方market工具默认生产来源。

现有代理显式传入官方proxyUrl，保留本机路由；无自定义代理时官方Pilot行为依上游实现，需单独核验，不因迁移更换账户站点。地域限制错误不能用换站点/代理规避。

旧DOGE未知请求、旧SOL/BNB隔离和真实亏损不清除。迁移测试不等于交易所成交或S2准入。离线协议与公开接口通过后才能报告对应部分完成，私有/保护/退出/成本实际闭环没有证据时仍待验证。更换底座不自动启动交易后台。

旧版回退：应用本地.env显式OKX_TRANSPORT=legacy_ccxt；缺省official。此选择只改变传输，不改风险、归属或暂停状态。Node缺失/产物损坏必须明确失败，不偷偷回退成另一个执行端。
