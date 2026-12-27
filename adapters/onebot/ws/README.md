# OneBot 正向 WebSocket 转发

接 NapCat / Gensokyo 的正向 WS。纯标准库自实现 WS 客户端（握手+帧编解码），
断线自动重连，无需装 websockets。

## 用法
1. `cp config.example.json config.json`，改 `ws_url`（如 NapCat 正向 WS 地址）、`access_token`。
2. `python3 forward_onebot_ws.py`

## 配置项
同 onebot-http 版：`self_id`、`group_whitelist`、`keywords`、`trigger_prefix`、`core_path`。
回复带图时用 CQ 图片码 `file://` 发送。

共享口径（批准群白名单、@ 改昵称、异步指令名单、B站链接默认不自动解析）见 [`../../COMMON.md`](../../COMMON.md)。离线自测：`python3 forward_onebot_ws.py --selftest`。
