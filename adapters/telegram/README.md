# Telegram 适配器

纯标准库长轮询，不用装包、不用公网地址。共享口径见
[`../COMMON.md`](../COMMON.md)。

## 照着做

1. 在 Telegram 里找 @BotFather 建机器人，拿到 bot token。
   群里要能收到普通消息（关键词触发），在 BotFather 关掉
   Group Privacy；只用 `/` 指令触发则不用关。
2. `cp config.example.json config.json`，填 `bot_token`
   （或环境变量 `TELEGRAM_BOT_TOKEN`）、`chat_whitelist`
   （批准群 chat id，示例里的数字换成你的；生产必填，
   未批准群直接丢弃）。**凭证不要提交到仓库。**
3. `python3 forward_telegram.py`，群里发 `/菜单` 验证。
   离线自测：`python3 forward_telegram.py --selftest`

## 能力

- 长轮询 `getUpdates`（message + callback_query），offset
  落盘，重启不重复处理。
- 指令 `@BotName` 剥离：`/菜单@YourBot` → `/菜单`；@ 的是
  别的机器人直接忽略（bot_username 留空时启动自动 getMe 学）。
- 引用消息透传：`reply_to_message` 文本与引用图片/文件
  file_id 进核心的 `RUIMIAO_CONTEXT.quoted`，搜图/改图等
  上层逻辑可认引用图；本条附件进 `attachments`。
- 发送：`sendMessage`、`sendPhoto`、多图 `sendMediaGroup`
  album（2-10 张同条、不拼图，超 10 分批）、`sendVoice`
  语音条（ogg/opus）、`sendDocument` 文件，multipart 上传
  纯标准库实现。核心回 `image_paths`/`voice_path`/
  `file_path` 时自动走对应发送。
- 按钮回调 `callback_query`：data 当指令转发核心。
- 慢任务等待提示、投递日志（message_id、不重不丢）、
  B站链接默认不自动解析（`/B站解析 链接` 显式解析，
  主人/管理员 `/B站解析 开/关/状态`），见 COMMON.md。

## 配置项

- `bot_token` / `bot_username`：令牌与机器人用户名（可留空）。
- `chat_whitelist`：批准群 chat id，空 = 全部（仅测试）。
- `admin_ids`：主人/管理员 user id（示例 0 换成你的）。
- `keywords` / `core_path` / `bilibili_auto_parse`（默认关）/
  `delivery_log` / `offset_file`：同其他适配器。

未在真实 BotFather 账号上全量真机验证（自测为离线纯逻辑）；
上线前在自己的机器人上试指令、引用图、album、语音条。
