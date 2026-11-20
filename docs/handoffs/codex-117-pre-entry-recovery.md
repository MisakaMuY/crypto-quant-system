# Codex：开仓前状态恢复

Issue117。已登记SET_LEVERAGE但未登记CREATE_ENTRY的现代意图，明确NOT_SUBMITTED，控制器重新核对账户；有CREATE_ENTRY或无现代阶段日志的旧订单仍保持未知/不重发。杠杆回执不明时只读核对准确目标值，不重复POST；补充白名单协议失败码，禁止输出交易所异常原文。

814项pytest通过。真实历史副本的只读恢复检查通过，原账本/暂停未改。实际部署与后台结果另存three-track-20261112检查点。

### 接下来该谁动
- → Codex：部署核验并继续历史证据效率和策略整合。
- → DeepSeek：无需动作
- → Claude：无需动作
- → Misaka：审核PR；不能把程序测试或信号判断当成交。
