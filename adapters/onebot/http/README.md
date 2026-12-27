# OneBot HTTP 转发

接 go-cqhttp / NapCat / Gensokyo 的 OneBot v11 HTTP。纯标准库。

## 模式 A：HTTP 上报（推荐，通用）
1. `cp config.example.json config.json`，改 `api_base`（OneBot HTTP API 地址）、`access_token`。
2. `python3 forward_onebot.py` 起监听（默认 127.0.0.1:5701）。
3. 在 go-cqhttp/NapCat 配置里把 HTTP 上报（post）地址指到 `http://127.0.0.1:5701/`。

## 模式 B：get_updates 长轮询（仅 go-cqhttp）
`python3 forward_onebot.py --poll`，不需要上报配置；NapCat/Gensokyo 无此接口。

## 配置项
- `api_base` / `access_token`：OneBot HTTP API 地址与令牌
- `listen_host` / `listen_port`：模式 A 监听地址
- `self_id`：机器人 QQ 号（剥 @机器人 用；留空自动从事件取）
- `group_whitelist`：群号列表，空=全部群
- `keywords`：不加斜杠也触发的指令词
- `trigger_prefix`：指令前缀，默认 `/`
- `core_path`：核心入口路径，留空用包内 `../../../core/ruimiao_plugin.py`

回复带图时用 CQ 图片码 `file://` 发送，OneBot 进程需能读到该路径。

共享口径（批准群白名单、@ 改昵称、异步指令名单、B站链接默认不自动解析）见 [`../../COMMON.md`](../../COMMON.md)。离线自测：`python3 forward_onebot.py --selftest`。
