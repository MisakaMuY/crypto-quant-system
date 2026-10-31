# 连接欧易模拟盘（只读检查）

按决策 0006 与 AGENTS.md 第 3 节：**默认模拟盘**；API Key **只开读取 + 交易，绝不开提币**；密钥**只放在本地 `.env`**，不进仓库，也不发给任何 AI。

## 1. 在欧易创建模拟盘 API Key（你自己操作）

菜单名称以欧易当前界面为准，大致步骤如下：

1. 登录欧易网页版（www.okx.com）或 App。
2. 切换到**模拟交易**（Demo Trading）。网页版一般在顶部"交易"菜单里，App 在首页"更多"里。
3. 在模拟交易界面打开个人中心的 **API** 页面，选择"**创建模拟盘 API Key**"。注意要是模拟盘的 Key，实盘 Key 连不上模拟盘。
4. 权限：只勾 **读取** 和 **交易**，**不要勾提币**。
5. IP 白名单：模拟盘阶段可以先不绑，因为程序经代理访问，出口 IP 可能会变。**实盘前必须固定出口 IP 并绑定**（决策 0006 遗留问题 2）。
6. 设置一个 **Passphrase**，自己记住。
7. 创建完成后，记下三样东西：**API Key**、**Secret Key**（通常只显示一次）、**Passphrase**。

## 2. 填到本地 `.env`

1. 在仓库根目录 `D:\Claude-Codex-Deepseek\crypto-quant-system` 里，复制 `.env.example`，改名为 `.env`。
2. 用记事本打开 `.env`，把三样东西填到等号后面，保存：

   ```
   OKX_API_KEY=你的 API Key
   OKX_API_SECRET=你的 Secret Key
   OKX_API_PASSPHRASE=你的 Passphrase
   LIVE_TRADING=false
   ```

3. `.env` 已经写在 `.gitignore` 里，不会被提交。**不要把它的内容发到聊天、转达板或 GitHub。**

## 3. 运行检查

```powershell
cd D:\Claude-Codex-Deepseek\crypto-quant-system
.\.venv\Scripts\python.exe -m exchange check
```

只读，不下单。会依次检查：

1. 欧易服务器时间和 BTC-USDT 永续的公开行情（不需要 Key）；
2. 账户配置与 **Key 权限**，**发现开了提币权限会直接报错**；
3. 模拟盘 USDT 余额。

输出里的 Key 只显示前 4 位，Secret 和 Passphrase 不会显示。网络和客户端异常只输出异常类型及已知错误码的固定说明，不输出可能含敏感请求信息的异常原文。

如果需要排查 Key 的环境，可运行 `python -m exchange diagnose`：默认只探测模拟盘。仅当你明确设置 `LIVE_TRADING=true` 时，诊断才会额外访问实盘的只读账户配置，并显示醒目警告；检查完成后请恢复模拟盘配置。

## 常见问题

| 提示 | 原因 |
|---|---|
| 连不上欧易公开接口 | 代理没开，或系统代理不是 `127.0.0.1:29290`；可以在 `.env` 里写 `OKX_PROXY=...` |
| 私有接口失败 / Invalid Sign / API key doesn't exist | Key、Secret、Passphrase 填错；或者用实盘 Key 连了模拟盘 |
| 没有交易权限 | 重建 Key 时勾上"交易" |
| 开了提币权限 | **删除这把 Key**，重建一把只有读取 + 交易的 |

## 还没做的

下单、带止损的开仓、熔断这些执行和风控模块还没有实现，之后按 AGENTS.md 第 3 节的红线在 `exchange/` 和 `risk/` 里实现。实现以后也默认只连模拟盘。
