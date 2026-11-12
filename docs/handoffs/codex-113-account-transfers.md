# Codex：转入资金与交易盈亏核对

本轮暂停根因是type1/sub11转入5000USDT。核算显式校验type1仅sub11正数/sub12负数、USDT、空instType、零/空头寸变化/费用/盈亏、时间/唯一性与余额链。钱包总变化包含划转，交易损益核对剔除划转；日风险权益采用日初权益+已核验净外部现金流，不将存款当盈利，不清除历史损失或熔断。初始零余额但已核验转入允许建立正的资金口径；资金为负/不一致仍拒绝。

官方字段参考：https://www.okx.com/docs-v5/en/#trading-account-rest-api-get-bill-types 。真实只读预检PREFLIGHT_PASSED：eq5000/day_equity5000/day_net0，1条sub11，无订单、暂停和原账本未改。旧UI方案1.0.32随本版保留。

### 接下来该谁动
- → Codex：测试完成后构建安装1.0.33，按既有模拟启动授权做恢复核验，保留其余阻塞证据。
- → DeepSeek：无需动作
- → Claude：无需动作
- → Misaka：无需重复授权模拟启动。
