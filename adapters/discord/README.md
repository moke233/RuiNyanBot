# Discord 适配器

基于 discord.py。共享口径见 [`../COMMON.md`](../COMMON.md)。

## 照着做

1. 在 Discord 开发者后台建应用/机器人，拿到 bot token，
   打开 **Message Content Intent**（不然读不到消息文本），
   用 OAuth2 URL 把机器人邀进服务器（权限至少：查看频道、
   发送消息、嵌入链接、附加文件、读取消息历史）。
2. `pip install discord.py`
3. `cp config.example.json config.json`，填 `bot_token`
   （或环境变量 `DISCORD_BOT_TOKEN`）、`channel_whitelist`
   （批准频道 id，示例 0 换成你的；生产必填，未批准频道
   直接丢弃）。**凭证不要提交到仓库。**
4. `python3 forward_discord.py`，频道里发 `/菜单` 或
   @ 机器人验证。离线自测（不需 discord.py）：
   `python3 forward_discord.py --selftest`

## 能力

- @ 改昵称显示：正文 `<@id>` 按 mentions 换 `@昵称`，
  机器人自己的删掉，未知 `@某人`，不留原始 ID。
- 引用消息附件并入：`message.reference` 拉引用消息，
  引用图与本条附件一起透传核心 `RUIMIAO_CONTEXT`；
  回复多图同条发、上限 10 张分批，不拼图；长文按
  2000 字切分。
- 原生斜杠命令注册示例：`enable_slash_commands: true` 后
  注册 `/歌う`、`/編曲`、`/メニュー`、`/運勢` 并 sync。
  四语别名口径：同一功能中文/繁体/日文/英文名等价
  （如 唱歌=歌う=sing），注册时按频道语言选一套名字，
  别名表在代码 `SLASH_COMMAND_SPECS`；介绍指令时用频道
  语言的指令名，不沿用触发者打的别名语言。注册/sync
  失败只记日志，不拖垮消息监听。
- 语音条：ogg/opus + `flags=8192`（IS_VOICE_MESSAGE）+
  waveform/duration 走原始 API 发送，是真语音条不是
  音频附件；核心回 `voice_path`/`voice_duration` 时走这条。
- 慢任务等待提示（typing + 文案）、投递日志（message_id、
  不重不丢）、B站链接默认不自动解析（`/B站解析 链接`
  显式解析，主人/管理员 `/B站解析 开/关/状态`）。
- 语言口径（上层实现，适配器透传 `default_language`）：
  能确定对方语言按对方语言回复（文字/语音同理），不确定
  用频道默认语言；指令别名语言不能冒充对方语言；明确
  要求某种语言只管这一条。朗读按文本实际语言。

## 配置项

- `bot_token`：机器人令牌。
- `channel_whitelist` / `guild_whitelist`：批准频道/服务器
  id，空 = 全部（仅测试，生产必填频道白名单）。
- `admin_ids`：主人/管理员 user id（示例 0 换成你的）。
- `default_language`：频道默认语言（如 `ja`）。
- `enable_slash_commands`：原生斜杠命令开关（默认关）。
- `keywords` / `core_path` / `bilibili_auto_parse`（默认关）/
  `delivery_log`：同其他适配器。

未在真实 Discord 服务器上全量真机验证（自测为离线纯逻辑）；
斜杠命令注册、语音条 flags 上线前请在自己的服务器实测。
机器人只能删自己发的消息（撤重复靠投递日志里的 id）。
