# OneBot 适配器

接 go-cqhttp / NapCat / Gensokyo 等 OneBot v11 实现，三种接法：

| 模式 | 目录 | 说明 |
|---|---|---|
| HTTP 上报 / get_updates 长轮询 | `http/` | HTTP 上报通用；长轮询仅 go-cqhttp，不用公网地址 |
| 正向 WebSocket | `ws/` | 适配器连 OneBot 的 WS 地址（NapCat/Gensokyo 常用），纯标准库 WS 客户端 |
| **反向 WebSocket** | `reverse-ws/` | **适配器起 WS 服务端，go-cqhttp/NapCat 反向连入**（真寻 ZhenxunBot 基于 NoneBot2 常用此模式），需 `pip install websockets` |

三者逻辑相同：提取纯文本（剥 CQ 码与 @机器人、@ 改昵称）→
只转发斜杠/# 指令或关键词（批准群白名单外直接丢弃）→ 调核心
`core/ruimiao_plugin.py` → 发回文本/图片。共享口径（等待提示、
投递不重不丢、B站链接默认不自动解析、异步指令名单）见
[`../COMMON.md`](../COMMON.md)。各自目录有 README 与
`config.example.json`。

反方向的「夺舍」（主人用客户端连机器人后端、以机器人身份
说话）见 [POSSESSION.md](POSSESSION.md)：那是桥接当 OneBot
服务端给主人客户端用，不要拿上面的转发适配器去接；反向 WS
转发适配器是给 go-cqhttp/NapCat 连的，两者别混。
