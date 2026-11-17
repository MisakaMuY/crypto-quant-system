# 官方工程的独立量策扩展

运行主体是OKX Agent Trade Kit官方工程，本目录只迁出纯量策和必要数据类型，不使用旧app、execution、exchange、risk运行模块，不导入旧控制器/状态机/账户账本，也不复制密钥。

在项目源码运行：`python official_quant/export.py --upstream <官方工程根目录>`。
导出到官方工程的`extensions/misaka-quant`，在官方工程完成core构建后，用Node运行该目录probe.mjs，显式传`--python <Python路径>`，可选`--proxy <本地代理>`和`--output <收据路径>`。

probe.mjs直接导入官方packages/core/dist/index.js，读取真实公开时间/已收盘5分钟K线，再由独立Python加载迁出的7个量策规格与原参数。量策源文件指纹见SourceManifest.json。仅标准库，不需要旧Qt、ccxt或执行服务。

这是独立迁出与数据/量策接口的第一步；尚未实现量策逐根评估、自动调度、下单、止损、退出、费用和独立界面。不得将目录存在/量策已加载/公开行情可读当成自动交易成功。STR036依然仅本地研究，不能借迁移升级资格。

新程序写入前仍须明确真实账户暴露、订单归属和风险；旧审计事实归档保留，迁移不清除风险，也不作为绕开此前执行工具拒绝的途径。此probe不读任何API密钥、不提交交易。
