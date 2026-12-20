# QQ 官方机器人适配器（最小骨架）

走 QQ 官方机器人开放平台（q.qq.com）的 webhook 回调 + HTTP API，
纯标准库。只做指令转发：群里 @ 机器人发 `/`、`#` 指令或关键词，
调核心 `core/ruimiao_plugin.py` 后被动回复。

本目录有两条路线：

- `forward_qq_official.py`：最小骨架（webhook，只转发指令）。
- `bridge.mjs` + `qq.mjs` + `send.mjs`：完整桥（Node，官方
  WebSocket 网关，无需公网回调），实测于真实 QQ 群，见下节。

## 用法

1. 在 q.qq.com 建机器人，拿到 AppID / AppSecret，开通群聊场景。
2. `cp config.example.json config.json`，填 `app_id` / `app_secret`
   （也可以设环境变量 `QQ_BOT_APP_ID` / `QQ_BOT_APP_SECRET`）。
   **凭证不要提交到仓库**（config.json 已被 .gitignore 挡住）。
3. `python3 forward_qq_official.py`，把监听端口用反向代理/隧道
   暴露成公网 HTTPS，填到开放平台的回调地址。
   不想暴露端口的，改走官方 WebSocket 网关：事件结构相同，
   把收事件那段换掉即可，转发逻辑不用动。

## 配置项

- `app_id` / `app_secret`：开放平台凭证。
- `listen_host` / `listen_port`：webhook 监听地址。
- `core_path`：核心入口路径，留空用 `../../core/ruimiao_plugin.py`。
- `keywords`：不加斜杠也触发的指令词。
- `group_whitelist`：只服务这些群的 group_openid，空 = 全部。

## 说明

- 官方给的是 openid 不是真 QQ 号，骨架直接拿 member_openid 当
  稳定身份传给核心（签到记账、运势种子都按它记，改昵称不串号）。
- 被动回复带触发消息的 `msg_id`；主动发言要群主在机器人资料卡
  开启对应权限，骨架里没做。
- 回复带图（面板卡图等）需要先走官方文件上传接口拿到 media 再发，
  骨架只发文字，按需补。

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
