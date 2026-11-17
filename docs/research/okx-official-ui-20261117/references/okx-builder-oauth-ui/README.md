【Codex】

# 官方OAuth/Fast API前端参考归档

这份HTML来自OKX官方仓库，原样保存，**不是本项目新实现的UI，也不是可独立运行的完整交易系统**。

- 上游仓库：https://github.com/okx/builder-integration-demo
- 上游提交：2abc1b9ccc2eda9b3da428a464c9249b02e90b8d
- 原路径：demos/oauth-user/frontend/index.html
- Git blob SHA：2951f2b10067a0f757aa2119fb6c02e085be572e
- 许可证：[MIT](LICENSE)，保留OKX版权声明。
- 上游用途与配套后端说明：https://github.com/okx/builder-integration-demo/blob/2abc1b9ccc2eda9b3da428a464c9249b02e90b8d/demos/oauth-user/README.md

用途：供Issue #163比较官方UI、授权和订单交互。源码有外部SDK脚本以及对/config和/api/*的请求，不能将双击HTML当作已接通账户。归档没有配套后端，不加载到当前应用，不执行脚本，不启动授权或交易。

该示例针对第三方服务的OAuth Broker/Fast API接入；个人自用账户应按上游路由说明选用其他路径。开仓示例默认全仓；我们的逐仓、保护止损、风险预算、恢复及幂等要求仍需额外适配。不要填真实密钥或为查看页面就开通Broker。

本轮仅保存前端，不复制上游后端、.env或AGENTS.md，不建立运行依赖，也不修改任何上游文件。参见[完整调查报告](../../README.md)。
