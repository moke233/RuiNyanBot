# QQ 官方机器人适配器

走 QQ 官方机器人开放平台（q.qq.com），两种收事件方式任选，
发送走官方 HTTP API。共享口径（等待提示、投递不重不丢、B站
默认不自动解析、异步指令名单）见 [`../COMMON.md`](../COMMON.md)。

本目录有两条路线：`forward_qq_official.py`（上游适配器，
webhook / WebSocket 网关双收事件，见下）与 `bridge.mjs` +
`qq.mjs` + `send.mjs`（完整桥，Node，实测于真实 QQ 群，
见文末「完整桥」节）。

## 两种收事件方式

| 方式 | 配置 | 依赖 | 适合 |
|---|---|---|---|
| webhook 回调 | `mode: "webhook"` | 纯标准库 | 有公网 HTTPS 回调地址 |
| WebSocket 网关 | `mode: "websocket"` | `pip install websockets` | 不想暴露端口 |

webhook 的回调地址校验（op=13）与事件签名按官方口径做
Ed25519（种子 = AppSecret 重复填充/截断到 32 字节），适配器
内置纯 Python 实现。WS 网关走 `GET /gateway/bot` +
Identify/心跳/Resume，断线自动重连；缺 websockets 库时如实
报错提示安装，不假装能跑。

## 照着做

1. 在 q.qq.com 建机器人，拿到 AppID / AppSecret，开通群聊与
   单聊场景；在机器人资料卡按需开「获取群内全部消息」与
   「主动发言」（不开则只能收到 @ 消息、只能被动回复）。
2. `cp config.example.json config.json`，填 `app_id` /
   `app_secret`（或环境变量 `QQ_BOT_APP_ID` /
   `QQ_BOT_APP_SECRET`）、`bot_openid`、`group_whitelist`
   （批准群的 group_openid，生产必填，未批准群直接丢弃）。
   **凭证不要提交到仓库**（config.json 已被 .gitignore 挡住）。
3. 选收事件方式：
   - webhook：`python3 forward_qq_official.py`，把监听端口用
     反向代理/隧道暴露成公网 HTTPS，填到开放平台回调地址；
   - websocket：`pip install websockets` 后把 `mode` 改成
     `"websocket"` 再运行，不需要公网地址。
4. 群里 @ 机器人发 `/菜单` 验证；离线自测：
   `python3 forward_qq_official.py --selftest`

## 发送能力

- **群被动回复**：带触发消息 `msg_id` + 递增 `msg_seq` 去重
  （同一条触发消息回复多次靠 msg_seq 区分）。
- **群发图回复**：先上传媒体（`/v2/groups/{id}/files`）拿
  `file_info`，再 `msg_type=7` 带原 `msg_id` 发图；等待提示
  先发掉后也能这样补发图。
- **私聊（C2C）回复/发图**：`/v2/users/{openid}/...`。
- **主动发言**：不带 `msg_id` 发送（需资料卡开主动发言权限、
  受频次限制；被拒如实报错不反复试）。已确认能主动发言的群
  填 `proactive_groups`，等待提示就不带回复窗口说明；上层/AI 手写提示误带那句时，发送前也会自动剥掉（不能/不确定能主动发言的群保留）。
- **撤回自己发的消息**：`recall_group_message`（官方限约
  2 分钟内，message_id 查投递日志）。
- access_token 自动缓存、提前 60 秒刷新，401 时刷新重试一次。

## 配置项

- `app_id` / `app_secret`：开放平台凭证。
- `mode`：`webhook` | `websocket`；`listen_host`/`listen_port`
  webhook 监听地址；`intents` WS 网关订阅（默认群+C2C）。
- `group_whitelist` / `private_whitelist`：批准群/私聊 openid，
  空 = 全部（仅测试，生产必填）。
- `bot_openid`：机器人自己的 openid（@ 替换删掉自己）；
  `nickname_map`：openid → 昵称，@ 占位符改昵称显示，未知
  显示 `@某人`。
- `proactive_groups`：已确认能主动发言的群。
- `admin_ids`：主人/管理员 openid（`/B站解析 开/关/状态`）。
- `bilibili_auto_parse`：B站链接自动解析，**默认关**；显式
  `/B站解析 链接` 才解析，失败回失败说明（见 COMMON.md）。
- `keywords` / `core_path` / `delivery_log` /
  `bilibili_switch_file`：同其他适配器。

## 说明

- 官方给的是 openid 不是真 QQ 号；拿 member_openid 当稳定
  身份传核心（签到记账、运势种子按它记，改昵称不串号）。
- 引用/附件透传核心的 `RUIMIAO_CONTEXT`：引用正文从
  `msg_elements` 的 103 元素解析为 `quoted_text`（连同
  `quoted_name`/`has_quote`/`quoted_ref_idx`），上层拼
  「[引用 某人：原文]」先认引用再答；查不到原文明说看不到。
- 引用图片官方不带原图：入站图按群/发送者/时间存本地索引，
  机器人自己发的图也要登记（上传时存副本、发送成功按群记
  outbound+配文），引用时按消息ID/配文/被引者（含机器人自己）
  匹配，引用没带作者时同群最近一张低置信候选并标注，猜不到
  明说看不到请直接发图，不串群。
- QQ 表情正文是 `<faceType=…,faceId="…",ext="…">` 占位符：
  type6 是自定义表情/表情包，图本身走 attachments 下载存索引
  并标 `is_face`；系统表情 ext 里有名字。占位符转可读文本
  （`[自定义表情]`/`[表情:名字]`），引用表情时优先匹配表情图，
  「把某人整成这个样子」这类说法也触发引用图推测。
- 怼人粗筛守卫：目标说「AI…」先看对象，明确 @ 别人、引用
  别人、或点名别的 AI（如 DeepSeek 娘）且没提机器人/主人时
  不入队怼人，避免把说别人 AI 的话误判成骂机器人；没带对象
  或提了机器人/主人的照常入队精准判断。
- 字段以[官方文档](https://bot.q.qq.com/wiki/)最新版为准；
  本适配器未在真实开放平台账号上全量真机验证（自测为离线
  纯逻辑），上线前请在自己的机器人上逐项试：webhook 校验、
  WS 网关、被动回复、发图、主动发言。

## 完整桥（bridge.mjs，WebSocket 网关）

需要 Node 18+（用到全局 WebSocket/fetch）。用法：

1. `cp config.example.json config.json`，填 `app_id` / `app_secret`；
   `owner_openid` 填主人自己的 member/user openid（主人专属操作
   只认它），`owner_name` 是文案里对主人的称呼。凭证不要提交。
2. 开放平台开通群聊+单聊场景；群里把机器人消息范围设为
   「获取群内全部消息」后，裸指令不用 @、不用斜杠即可触发；
   要真禁言需群主把机器人设为群管理员；到点提醒等主动发言
   需开启「机器人主动在群聊内发言」。
3. `node bridge.mjs` 常驻运行（建议 systemd 托管，崩溃自重启）。

已实现并实测：

- 指令秒回核心（裸指令/斜杠/关键词），带图结果走官方文件上传；
  自由对话入队 `queue/pending/*.json`，由智能体读后用
  `node send.mjs --type group|c2c --target <openid> --content <回复> --msg-id <id>`
  回复。有人 @ 机器人必回复的口径在智能体侧执行。
- @ 判断用事件 `mentions[]` 的 `is_you` 标记（全量消息事件里
  content 的 @ token 与 READY 的 bot id 不一致，不能靠它判断）；
  @ 目标昵称从 mentions 取。群聊 @ 用户标签只在 Markdown
  消息（msg_type=2）里渲染，纯文本会原样露出标签。
- 闷砖真禁言：官方 `restrict_chat_setting` 接口（需机器人为
  群管理员，只能禁普通成员）；敲中管理员失败只影响那一次，
  不缓存为「全群不支持」；执行成功后文案纠正为真禁言。
  楼上判定按最近发言者历史，启动时从本地记录恢复，重启不丢。
- 提醒：群里/私聊发「2分钟后提醒我喝水」「明天8点提醒我开会」
  「过1分钟让我喝水」，立刻回「收到」，到点主动 @ 提醒；
  「我的提醒」查看、「取消提醒」取消。状态存本地 reminders.json。
- 偷井盖：发「偷井盖」每人 10 分钟 CD，2 分钟后从窗口内
  说过话的人里随机挑一个真禁言 1 秒~10 分钟并 @ 他
  「你掉进井里了」；紧急解禁由主人发「解禁 @某人」或偷的
  人发「还井盖」，其他人不能解禁。状态存本地 well.json。
- 断线重连带请求超时（15 秒），避免重连假死；群消息上下文
  只存本地 recent.jsonl（私有，勿提交），供智能体看上下文。

权限说明：涉及群管禁言/解禁、主动发言、定时推送，均为
按群开启的官方权限；机器人没管理员或目标是管理员时如实
提示失败原因，不冒充已执行。

## 夺舍（锐喵CQ）与看门狗

- `possession/server.mjs`：最小 OneBot v11 HTTP 后端（127.0.0.1:5700，
  token 放 `possession/token.txt`，0600），供锐喵CQ 以机器人身份收发；
  虚拟联系人「<机器人名>管理」支持 菜单/状态/日志。规格见
  `adapters/onebot/POSSESSION.md`。
- `possession/tunnel.sh`：pinggy 免费 ssh 隧道穿 HTTP CONNECT 代理
  （`connect_proxy.py` 取自 `adapters/onebot/tunnel/`，需拷到同目录），
  主人私聊 `/夺舍 开|开 持续|关|状态` 控制，地址与口令只回主人私聊。
  单次约 60 分钟过期。
- `health.py` + `watchdog/wake.sh`：配合 `tools/watchdog/` 主/备巡检，
  health 看网关真实连接状态；报警经 WATCHDOG_WAKE_CMD 发主人 QQ 私聊。
- `names.json`（可选，照 `names.example.json`）：官方接口 username
  为纯 QQ 号时的人工名字对照，不入库。
