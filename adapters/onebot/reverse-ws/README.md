# OneBot 反向 WebSocket 转发

本机起 WS 服务端，go-cqhttp / NapCat 反向连入——真寻
ZhenxunBot（基于 NoneBot2）常用的就是这个模式。事件与 API
调用走同一条连接，API 用 echo 配对响应。共享口径见
[`../../COMMON.md`](../../COMMON.md)。

## 照着做

1. `pip install websockets`
2. `cp config.example.json config.json`，改：
   - `access_token`：自己定一串，两边一致（示例
     `YOUR_ONEBOT_ACCESS_TOKEN` 换掉）；
   - `group_whitelist`：批准群号（示例 0 换成你的，生产
     必填，未批准群直接丢弃）；
   - `self_id`：机器人 QQ 号；`admin_ids` 示例 0 换成你的。
   **token 不要提交到仓库。**
3. `python3 forward_onebot_reverse_ws.py`
   （默认监听 `ws://127.0.0.1:6700/onebot/v11/ws`）
4. 按下面示例配 go-cqhttp 或 NapCat 的反向 WS，重启它，
   看到适配器打印「OneBot 客户端已反向连入」即可。
5. 群里发 `/菜单` 验证。离线自测：
   `python3 forward_onebot_reverse_ws.py --selftest`

## go-cqhttp 配置示例（config.yml）

```yaml
servers:
  - ws-reverse:
      # universal: 事件与 API 同一条连接（推荐）
      universal: ws://127.0.0.1:6700/onebot/v11/ws
      reconnect-interval: 3000
      middlewares:
        <<: *default  # 按你的 config.yml 结构调整
        access-token: 'YOUR_ONEBOT_ACCESS_TOKEN'
```

（不同版本字段位置略有差异，以 go-cqhttp 文档为准；核心是
反向 WS 地址指到本适配器、access-token 两边一致。）

## NapCat 配置示例

NapCat 的 OneBot 配置（`config/onebot11_<QQ号>.json`）里
`network.websocketClients` 加一项：

```json
{
  "name": "ruinyanbot",
  "enable": true,
  "url": "ws://127.0.0.1:6700/onebot/v11/ws",
  "messagePostFormat": "array",
  "reportSelfMessage": false,
  "token": "YOUR_ONEBOT_ACCESS_TOKEN",
  "debug": false,
  "heartInterval": 30000
}
```

（字段以你用的 NapCat 版本为准；`messagePostFormat: "array"`
消息段格式适配器解析最稳，CQ 码字符串也能认。）

## 能力与口径

- access_token 校验：`Authorization: Bearer` 头或
  `?access_token=`，不一致拒绝连接。配置 token 为空 =
  不校验，只许本机测试，别暴露到公网。
- echo 配对 + 超时报错；客户端断线时未决 API 调用全部
  收尾，服务端常驻等它重连，不退出。
- @ 改昵称（段内 name / `nickname_map`，自己删掉，未知
  `@QQ号`）、引用回复段与图片段透传核心
  `RUIMIAO_CONTEXT`、批准群白名单、慢任务等待提示、
  投递日志（message_id、不重不丢）、B站链接默认不自动
  解析（`/B站解析 链接` 显式、管理员开关），见 COMMON.md。
- 回复带图用图片段 `file://` 本地路径，OneBot 进程需能
  读到该路径（同机最稳）。

未在真实 go-cqhttp/NapCat 上真机验证（自测为离线纯逻辑：
段解析、token 校验、echo 配对）；上线前用自己的账号试
连入、指令、发图、断线重连。
