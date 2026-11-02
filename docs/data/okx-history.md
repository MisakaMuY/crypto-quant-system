# 欧易公开历史数据

无需账户凭证，使用ccxt抓取并冻结独立归档；默认币安数据保持原位。

```powershell
python -m data okx-history --instruments BTC-USDT-SWAP ETH-USDT-SWAP `
  --start 2026-10-01T00:00:00Z --end 2026-11-01T00:00:00Z `
  --interval 5m --output <配置的数据目录中的一个全新归档路径>
```

支持1m、5m、15m、UTC日线。输出Archive.json给出每币每类记录数量和缺口，Receipt.json记录文件摘要，原始页和normalized.json保留原始数值字符串。输出路径已存在就报错；不把不完整数据补零或覆盖旧结果。当前挂牌库存不能证明某币在过去某时点符合交易资格，也不包含完整已下架库存。

数据准备工具可读取欧易归档：

```powershell
python -m validation_core prepare-local --request request.json --config config.json `
  --okx-archive <欧易归档目录> --output <全新案例目录>
```

不指定cost-profile时，使用欧易数据/欧易目标/费用未核验/资金费未定价的研究口径。指定成本文件时，market_data_venue必须是OKX；默认币安适配器不能被标签伪装成欧易。后续plan-local-strategy和run-local沿用现有不可变文件协议。原GUI批次币池仍是原来的历史时点候选池，新增归档不会自动把今天的币追加成过去的合格样本。

资金费使用实际realizedRate，公开接口约3个月的保留限制使较老历史费率不能靠此接口补齐。即使有费率记录，结算日程完整性和结算时标记价还需核对；成本未知仍不出完整净收益结论。盘口/OI随抓取保存的只是当下快照，不是历史盘口或历史持仓量，不得用于过去时点决策。

采集结果、单案例工程验收、合成测试、真实历史策略效果和正式准入分别报告。
