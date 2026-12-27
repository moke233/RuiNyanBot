# RuiNyanBot（锐喵）

跨 QQ / Telegram / Discord 的群机器人，秒回指令 + AI 对话。
重点两块：**米哈游四款**与**创作工具**。

- **原神 / 崩坏：星穹铁道 / 绝区零 / 崩坏三**：四款兑换码巡查、
  推送与自动兑换（通知跟随最后查看状态的地方）、米游社签到与
  私人便签、角色攻略/材料/别名本地秒回、抽卡模拟与期望；
  原神/星铁另有 UID 面板卡图、双爆分、深渊/幻想真境剧诗与
  图库。绝区零面板、崩坏三战绩、伤害计算、装备评分、抽卡
  记录在后续批次，未做的如实标、不会冒充已完成。
- **创作工具**：本地唱歌+编曲（可切换音源、工程/MIDI 按需发）、
  动态漫现编分镜、生图/生视频、互动剧情、语音朗读与语音回复，
  加音效/环境音合成、转文字/字幕/压缩视频、OCR/文档转换/
  图片处理/图表等本地轻量工具。

菜单目录 288 条指令（四语别名等价），batch1-5 玩法、群管、
经济等都在仓里。

四类模式，按「谁当大脑」分。共同点：本地掌握身份/记忆/群规矩/
账本/权限并负责执行与拍板，模型只是被本地标签喂上下文、出主意
的可替换大脑，换模型不换本体。生图/生视频/语音等生成能力另按
provider 分档混搭，不改变对话大脑属于哪一类：

- **智能体**：交给 Muse 这类 AI agent 驱动，功能最全。秒回
  指令走本地核心先受理，自由对话、上下文发挥、现编歌词、扒谱
  还原、生图、查资料、维护仓库由 agent 在后面完善。交接方法、
  人设口径文件见 [`agent/`](agent/README.md)。
- **半智能体（官方 API）**：官方 API 原生接入当大脑（自填 `base_url` + key +
  模型名）。API 有 system 角色，规则直接下发，不用催眠；本地
  仍用标签喂上下文、用动作标记协议接结果并解析校验兜底。
  按量计费，稳定性按官方接口走。见
  [`providers/README.md`](providers/README.md)。
- **半智能体（cookie 网页版）**：cookie 网页版当大脑。网页版没有 system 角色，靠
  催眠词模板把身份/规矩/动作标记协议喂进去，本地解析校验
  兜底。能用免费档，但 cookie 会过期、可能被风控，默认关、
  标实验。见 [`providers/README.md`](providers/README.md)。
- **纯本地**：没有 AI 大脑，纯程序运行。不是离线——QQ官方 /
  Telegram / Discord / OneBot / NoneBot 等平台照接，兑换码
  巡检等联网功能照常；只是聊天与判断走本地确定性规则/模板/
  数据，拉下来就能跑。效果可差一截但功能完整，零模型成本、
  最稳；现场生成类可另接 API 兜底（自填 key，默认关）。

> **现状（如实标注）**：秒回核心与 batch 玩法能直接跑（下方示例
> 指令原样实测过，含无参子菜单）；QQ官方（webhook+WS 网关）/
> Telegram / Discord / OneBot（HTTP/正向 WS/反向 WS）/ NoneBot /
> Webhook 适配器配置好就能用，未真机验证的路径在各适配器 README
> 里如实标了。微信接入未通、默认关，不声称已通。音源/音色库/
> 图库真图等授权或大文件不打包本体，给获取方式与目录（见
> `core/music.md`、`data/gallery/`）；熊坑布局成品图+Excel 随仓
> 分发（GitHub 文本通道带 `.b64` 版、安装时解码，Gitee 带二进制）。

## 功能一览

核心指令（`/`、`#` 前缀、粘连参数如 `/材料芙宁娜`，或直接发
指令词都可以；完整 285 条发 `/菜单` 按分类看）：

| 指令 | 说明 |
|---|---|
| `/菜单` | 功能菜单可见 284 条（目录 285 条，隐藏转发指令不进菜单；分类展开/搜索；创作三级菜单（音乐/语音/图像视频/处理工具），文案并入整活；开头说明可自由对话、指令只是快捷方式） |
| `/材料 [角色名]` | 无参=今日能刷材料，带角色=该角色材料（认别名，如王小美=甘雨） |
| `/攻略 角色名`（不带游戏名跨四款对，撞名追问；也可带游戏名） | 角色攻略/材料（本地数据） |
| `/面板 UID [角色]`、`/面板 星铁 UID` | 展柜面板，带角色出卡图（需联网 + Pillow） |
| `/兑换码 [原神\|星铁\|绝区零\|崩坏三\|无尽\|寒霜]` | 按群路由展示；巡检/推送/自动兑换见 `core/codes_watch.py` 与守护进程 `tools/codes_daemon.py` |
| `/运势` `/吃什么` `/塔罗` `/算卦` `/海龟汤` | 娱乐（稳定身份种子，同人同日不变） |
| `/签到` `/余额` `/打工` `/排行` `/轮盘` `/21点` `/抽卡` | 金币经济与小游戏（整活债豁免口径见 `core/README.md`） |
| `/闷砖` 一套 | 7 档砖、敲人禁言、偷抢反噬、合成、埋砖、护砖符，见 [`core/brick.md`](core/brick.md) |
| `/唱歌` `/编曲` | 本地音源唱歌（默认纯干声）/现编纯音乐/带伴奏，菜单看 `/音乐`；`/唱歌编曲` 隐藏转发（无参直达音乐菜单），见 [`core/music.md`](core/music.md) |
| `/音效` `/环境音` | 本地合成梗音效/8bit/警报/恐怖与雨声/海浪/篝火/深夜电台等环境音，纯合成无素材，见 [`core/music.md`](core/music.md) |
| `/转文字` `/字幕` `/压缩视频` | 本地 Whisper 转稿/出字幕文件（可硬字幕烧 mp4）、ffmpeg 压视频/截 GIF，先发指令再发文件，见 [`core/media-tools.md`](core/media-tools.md) |
| `/像素画` `/滤镜` `/表情包` `/动图` | 头像转像素风/ASCII 字符画、胶片/漫画网点/故障/老照片滤镜、加字/拼图/九宫格表情包、GIF 文字弹跳，Pillow 本地秒回，见 [`core/image-tools.md`](core/image-tools.md) |
| `/OCR` `/文档转换` `/图片处理` `/图表` `/二维码识别` `/小工具` `/单位换算` | 本地轻量工具：图片提字、PDF/Word/Excel 互转合并拆分、压缩/去背景/证件照、数据图表、二维码识别、密码/哈希/时间戳等小工具、单位换算，见 [`core/light-tools.md`](core/light-tools.md) |
| `/鼓机` `/节拍器` `/合唱` `/电台剧` `/变声` `/音频剪辑` `/调音器` | 本地音频：鼓点循环、节拍器、双音源合唱、多角色电台剧（需 TTS 命令）、变声、音频剪辑、测音高，见 [`core/light-tools.md`](core/light-tools.md) |
| `/对联` `/打油诗` `/随机生成` `/文字冒险` `/背单词` `/猜歌 听音` | 本地词库/状态机：对联、打油诗、随机生成器、多结局文字冒险、单词卡导出 Anki、听音猜歌，见 [`core/light-tools.md`](core/light-tools.md) |
| `/动态漫` | 本地动态漫：任意主题现编剧本分镜+立绘分层动作+镜头推拉+TTS 配音字幕音效，`/动态漫 雨天借伞`；`/动态漫 工程` 导出可再编辑分镜（真漫剧后续另做，`/漫剧` 只指引），见 [`core/motion_comic.md`](core/motion_comic.md) |
| `/生图` `/生视频` | 生成图片/短视频，无参二级子菜单+追问、带参直接做（provider 分档，限额见生成设置） |
| `/说` `/语音回` | 朗读 / 语音回复（异步指令，不触发没响应误报） |
| `/熊坑` `/熔炉` `/活动` `/玩家查询` `/联盟查询` | 寒霜/无尽：布局成品图、熔炉估算、活动日历、玩家/联盟查询 |
| `/自动兑换` | 原神+星铁+绝区零+崩坏三自动兑换/米游社签到登记（cookie 三路登记，四款正式巡查；签到/便签四款）；寒霜+无尽按群分游戏登记 |
| batch1-5 玩法 | 棋牌/派对/经济/订阅/工具/看氛围等，菜单里按分类看，脚本在 `core/batch*.py` |

四类模式能力对比：

| 功能 | 智能体 | 半智能体（官方 API） | 半智能体（cookie 网页版） | 纯本地 |
|---|---|---|---|---|
| 秒回指令（285 条） | ✅ 本地核心 | ✅ 本地核心 | ✅ 本地核心 | ✅ 本地核心 |
| 聊天/上下文 | ✅ agent 思考 | ✅ 官方 API+本地标签 | ✅ 网页版+催眠词/本地标签 | ⚠️ 模板库随机抽（`core/templates.py`） |
| 认人 | ✅ | ✅ 本地身份标签协议 | ✅ 本地身份标签协议 | ✅ 本地账号标识 |
| 无@插话 | ✅ 上下文判断 | ⚠️ 本地预筛收紧防吵 | ⚠️ 本地预筛收紧防吵 | ⚠️ 关键词/模板，默认克制 |
| 唱歌/编曲 | ✅ 现编词曲+本地渲染 | ✅ 逐字音符表协议+本地渲染 | ✅ 逐字音符表协议+本地渲染 | ✅ 本地模板旋律+渲染（需装引擎） |
| 生图/生视频 | ✅ agent 能力 | ✅ 生图 provider（可带参考图） | ⚠️ 看网页版能力/provider 混搭 | ⚠️ 外接 API 兜底（自填 key） |
| 点唱还原 | ✅ 找谱/凭记忆明说 | ⚠️ 大脑给音符表、本地校验 | ⚠️ 大脑给音符表、本地校验 | ⚠️ 模板旋律整活版明说 |
| 工具/联网查资料 | ✅ | ⚠️ 提示词模拟指令解析 | ⚠️ 提示词模拟指令解析 | ⚠️ 本地数据+定期抓取 |
| 兑换码巡检/推送 | ✅ 守护进程+有新码唤醒 | ✅ 同左 | ✅ 同左 | ✅ 守护进程模板直发 |
| 成本 | agent 额度 | API 按量计费 | cookie 免费档 | 零模型成本（自备机器） |
| 稳定性 | 高 | 高（官方接口） | cookie 有过期/风控风险（标实验） | 最高 |

秒回口径：固定数据、规则表、模板和用户状态都存本地，指令直接
填入返回，不临时抓网页；本地没有的先查对应来源，查到就发并补进
本地，下次秒回；实在查不到才说查过了没有。游戏日界为凌晨 4 点，
与签到/连签统一。

<details>
<summary><b>专属功能：怼人（上层逻辑，模板 + 口径）</b></summary>

有人骂机器人或主人时稍微回怼一两句：目标发言命中骂词/指代词
先粗筛，再由 AI 结合上下文精准判断真骂才怼，带冷却防刷屏，
形式多数文字、偶尔语音、很少唱歌。设置走私信自然语言
（加/删目标、改关键词、开关），只有主人 + 信任名单可设置，
群里不露设置；主菜单「专属功能：/唱歌 /怼人设置」一行仅指定
的人私聊可见。配置模板见
[`examples/diss_config.example.json`](examples/diss_config.example.json)，
完整口径见 [`core/diss.md`](core/diss.md)。触发判断在上层：
智能体由 agent 按上下文精准判断，半智能体（官方 API / cookie 网页版）走大脑 provider，
纯本地用 `core/diss.py` 粗筛 + `core/templates.py` 模板兜底。

</details>

<details>
<summary><b>专属功能：生成设置 + 音源设置（限制/默认音源/回退音源）</b></summary>

消耗型生成按需软限制：每样可配谁能用（指定的人/所有人/关）、
每人冷却、每日上限（按人或按群）。唱歌分两档分别配：本地唱歌所有人可用、每人冷却 3 分钟，Suno 唱歌默认指定的人不限次（只说「唱歌」默认改本地档），
生视频所有人冷却 30 分钟每群每天 5 条、生图所有人不限；
指定的人默认不受限（菜单不显示这条）。私聊 `/生成设置`
看口径，主人自然语言改、信任名单只能看，群里不露。
配置模板见
[`examples/generation_settings.example.json`](examples/generation_settings.example.json)，
完整口径见 [`core/generation-settings.md`](core/generation-settings.md)。

音源同理：私聊 `/音源设置` 看默认音源与默认回退音源
（出厂默认绮萱、回退 CHiAKi、回退挑选 30 秒），主人自然语言改
（「默认音源改成 CHiAKi」「回退音源设为绮萱」），信任名单只能看。
默认可设非商用（没点名唱的歌索取音频/工程自动回退），回退只能选
可商用、设非商用拒绝不落盘。配置模板见
[`examples/sing_config.example.json`](examples/sing_config.example.json)，
口径见 [`core/music.md`](core/music.md)。

</details>

<details>
<summary><b>自动兑换：原神 + 星铁优先，寒霜 + 无尽随后</b></summary>

**原神/星铁**：新码推送后本地轻量脚本拿登记的米游社 cookie
直连官方兑换接口自动兑换，米游社签到同套。cookie 三路登记：
邮箱最推荐（展示邮箱自动跟随实际扫信账号、手填对不上就不展示，`mys_redeem.py check-mail --online` 自检，纯本地配置教程见 `core/auto-redeem.md`；绑定码防误绑，处理后删原信）、私信
可以发（带绑定码，提示平台可见）、群里千万别发（发了作废提醒
撤回）。登记时一并记邮箱，签到验证码先本地 OCR 识别，识别不到
把验证码图片发登记邮箱看图回字符，滑动/点选起临时链接页滑完
自动继续，群里 @ 提醒带游戏昵称+UID 后4防误绑，不接打码平台。
绝区零/崩坏三已正式巡查（与原神/星铁同规格：米游社官方帖+游戏公告+搜索+Wiki 补漏，前瞻一期通常 1 个码不套原铁三码节奏），登记时一并存角色、新码自动兑；签到/便签四款都有（有角色才签）。私人便签（树脂/开拓力等）只私聊本人看。默认关、自愿登记，
cookie 只存本地 0600 不进群不进仓，随时注销删除。

**寒霜/无尽**：新码推送后给登记过的人自动兑换，结果按通知地
分组发回。单游戏群 `/自动兑换` 直接登记该群游戏；兼顾两款的群
带游戏名（`/自动兑换 寒霜 ID 区号`、`/自动兑换 无尽 ID 王国`），
没带追问选哪个；私聊无参/查看四款（原神/星铁+寒霜+无尽）一起显示。寒霜 `/自动兑换` 回复会提 WhiteoutRedeem 与 WosTime 本身也能自动兑换、可直接去那边登记兑换。通知跟随：结果/验证码提醒按登记号分别发（私信号默认固定私信、各群号默认跟随各自登记群，不合并拽走；私信 `/自动兑换 跟随`/`/自动兑换 私信` 才统一该系全部号，群里 `/自动兑换 固定` 只固定当前通知在本群的号；状态全跟随时省略通知行）。完整口径见 [`core/auto-redeem.md`](core/auto-redeem.md)。

</details>

<details>
<summary><b>看门狗：桥接掉线自动恢复</b></summary>

每分钟巡检 QQ/Telegram/Discord 等桥接的真实连接状态（进程活着
≠ 在线，心跳会骗人），掉线自动重启，QQ 沙箱回落节流重试正式
环境，机器更换丢 systemd unit 时从 workspace 自愈重装。主看门狗
+ 备用巡检双层，持续掉线超过 10 分钟才喊人，防刷屏。脚本、
配置模板、systemd timer 和适配说明见
[`tools/watchdog/`](tools/watchdog/README.md)。

</details>

<details>
<summary><b>本地巡检：兑换码 / 股票 / 邮箱守护进程</b></summary>

巡检本地化，守护进程常驻、没事不唤醒智能体：兑换码平时每
5 分钟、前瞻直播每 1 分钟蹲守，有新码才唤醒润色推送，源连续
失败 3 轮报最后成功时间；股票交易时段每 1 分钟本地查价、时段外
休眠，触发才唤醒提醒不替下单；邮箱每日查一次（申诉回复、cookie
登记、验证码回信共用同一邮箱框架，不限单一用途）。巡检三项全专属：
订阅页/群菜单/搜索不露，私聊指定的人在专属菜单（`/专属功能`）
看三项状态与开关；`/兑换码巡检` `/股票巡检` `/邮箱巡检` 直达指令
保留、权限不变，指定的人可加 `开|关`。寒霜兑换码源：
WoSTools/WhiteoutRedeem/WosTime 实测有效单源先推，
buffbuff/GamesRadar 互校。菜单/面板可切 Yunzai 式图片排版：专属
`/显示模式 菜单 图片|文本`、`/显示模式 面板 图片|文本`
（旧名 `/图片模式` 同义；指定的人私聊看、主人改，默认文本，
本地 Pillow 渲染秒出，渲染不了自动退回文本，图片菜单只发图
不带额外文字免得气泡拉宽；面板同理（图片模式只发图、文本模式
只发文字，深渊/全部角色/角色详细卡同口径），面板图左上头像
优先玩家自己的游戏头像（Enka 头像字段，下载缓存），拿不到退回
锐喵头像/占位；纯本地只需 Pillow，头像图缺失画占位；
菜单图片显示覆盖主菜单与子菜单——分类/子分类/搜索/AI助手/
专属功能/设置页/生图生视频子菜单/订阅页（列表/状态/可加）
同走图片，按文本菜单真实内容
渲染；改设置确认、带地址类结果仍文本免得没法复制。主菜单图按
群类型显隐（acg 群不露寒霜/无尽、wos 群不露原神/星铁、unknown
两类都不露、mixed/私聊都露），平台/权限/语言跟文本版一致。
菜单分类「原神/星铁」与 `/攻略` 指令分开：`/原神`、`/星铁`
无参直达该分类页，带参按查攻略，`/菜单 攻略` 旧名保留）。
抄作业默认全关，填私有配置才开。见 `tools/` 各守护进程说明。
群游戏类型：管理员群内 `/群类型 米哈游|寒霜|兼顾|未定` 设置（存 `data/group_kinds.json`，也可直接改配置文件），默认未定（unknown）不推码；菜单显隐与兑换码推送按类型走。

</details>

## 快速开始

先选路线：**路线 A 纯本地**（无 AI 大脑、纯程序，配置好就能用）、
**路线 B 半智能体（官方 API）**（官方 API 原生接入当大脑）、
**路线 C 半智能体（cookie 网页版）**（cookie 网页版当大脑，靠催眠词，标实验）或
**路线 D 智能体**（交给 AI agent 驱动，功能最全）。

### 路线 A：纯本地

1. clone 本仓，跑安装与自检（自动装能自动的依赖、解码成品
   素材，授权/大文件给手动清单；自检认文件不认来源）：
   ```bash
   python3 tools/install.py --dry-run   # 先看将装什么
   python3 tools/install.py
   python3 tools/selfcheck.py           # 缺什么如实列明
   ```
2. 选一个适配器（见下「各平台接入」），复制其
   `config.example.json` 为 `config.json` 填好机器人凭证与批准群
   （未批准群直接无视，生产环境白名单必填）。
3. 按适配器 README 启动；指令自动走本地核心秒回。真实配置与
   状态放私有覆盖目录，见 [`docs/private-overlay.md`](docs/private-overlay.md)
   （含教搭自己的私有覆盖仓）。
4. 先用单次调用验证核心（见下方命令），再接真实群。

### 路线 B：半智能体（官方 API）

在路线 A 基础上配 `providers/config.json`（复制
`providers/config.example.json`）：对话大脑填官方 API 的
`api_key` + `base_url` + `model` 三项并打开 `enabled`，
`api_key` 填了就优先走官方 API，`provider`/`site` 保持模板
默认不用改、不用 paste.txt；规则走 system 角色直接下发，
不用催眠；生图/生视频/语音按能力分档选 provider，可混搭。
key 只存本地私有配置不进仓。想零成本先试，推荐智谱 BigModel
免费档（已真测通：回复+唱歌动作块都正常）：
`base_url=https://open.bigmodel.cn/api/paas/v4`、`model=glm-4-flash`，
key 在控制台 API Key 页生成；免费模型偏弱、能用，正式用可换更强的。

### 路线 C：半智能体（cookie 网页版）

同样在路线 A 基础上配 `providers/config.json`，对话大脑选
cookie 网页版：没有 system 角色，靠催眠词模板喂身份/规矩/
动作标记协议。默认关、标实验，有 cookie 过期与封号/风控
风险，建议小号低频试；cookie 只存本地私有配置不进仓。
填完可先一发真测再接整套：
`python3 providers/cookie_web.py --probe "你好"`（只发一条、
cookie 不回显，填法见 [`providers/README.md`](providers/README.md)）。
五站真测状态：Kimi/DeepSeek 已验证通过（大肥鱼也能当大脑了，
PoW 本地求解+会话复用）；豆包实验不稳定（时间线：2026-12-24 真机两次通过、
全通过前文+动作块，当时能用，不是一开始就不能用；
2026-12-25/26 多次 invalid/限流，字段补齐、新号首发、
冷却后仍失败，现退化为实验单发、多轮不可用。原因
未实锤，可能签名/风控变严或试错降分，只能说可能
这样。默认 template text_only 新鲜 cURL单发，别连发
试错，优先 DeepSeek/Kimi 或官方 API 档）；千问/元宝实验不可用
（WAF/QIMEI 签名绑死，已真测），明细见 providers/README 状态表。

### 路线 D：智能体

1. 把本仓 clone 到你的 AI agent（如 Muse）工作区。
2. 让 agent 先读本 README 与 [`agent/README.md`](agent/README.md)，
   按其中说明复制并填写 `persona.md`（人设口径）与
   `AGENT.md`（渠道、批准群、路由）。
3. agent 负责接渠道、双通道分工（指令秒回 / 闲聊思考）、
   定时巡检与仓库维护；你只需确认关键操作。

### 核心验证（各路线通用）

环境：Python 3.10+（用了 `zoneinfo`、`fcntl`；Windows 无 fcntl
需自行去掉 economy/gacha/soup/brick 里的文件锁）。面板卡图渲染需要
Pillow（`pip install Pillow`），其余纯标准库。

```bash
git clone <本仓地址> RuiNyanBot && cd RuiNyanBot

# 单次调用，输出一行 JSON {ok, text, image_path?}
python3 core/ruimiao_plugin.py "/菜单" --name 昵称 --user-id 123456
python3 core/ruimiao_plugin.py "/材料 芙宁娜" --name 昵称 --user-id 123456
python3 core/ruimiao_plugin.py "#签到" --name 昵称 --user-id 123456
python3 core/ruimiao_plugin.py "/抽闷砖" --name 阿明 --user-id u1 --group g1
python3 core/ruimiao_plugin.py "/我的闷砖" --name 阿明 --user-id u1 --group g1
python3 core/ruimiao_plugin.py "/敲闷砖" --name 阿明 --user-id u1 --group g1 --target-id u2 --target-name 阿珍
python3 core/ruimiao_plugin.py "/生图" --name 昵称 --user-id 123456
python3 core/ruimiao_plugin.py "/唱歌编曲" --name 昵称 --user-id 123456

# 常驻模式（接框架推荐），stdin/stdout 逐行 JSON
python3 core/ruimiao_plugin.py --serve
# 输入: {"text":"/运势","name":"昵称","user_id":"123456","group":"群名"}
# 输出: {"ok":true,"text":"🔮 ..."}
```

`--user-id` / `user_id` 请传**稳定身份**（QQ 号、openid、平台用户
id 等）：运势种子、签到记账、抽卡垫抽都按它记，改昵称不重抽、
不串号；不传则退化为按昵称记。`group` 用于海龟汤按群开局。

状态文件首次运行自动创建在 `data/` 下（金币、垫抽、海龟汤对局等），
含用户数据，已被 .gitignore 挡住，不要提交。

## 各平台接入

共同逻辑：提取纯文本（@ 占位符改昵称显示、机器人自己的删掉、
未知保留 @某人）→ 只转发 `/`、`#` 指令或配置的关键词 → 调核心
→ 发回文本/图片/语音。引用附件透传、多图不拼图、慢任务等待
提示、投递不重不丢、B站链接自动解析默认关、异步指令不误报
「没响应」等共享口径见 [`adapters/COMMON.md`](adapters/COMMON.md)。
每个适配器目录有自己的 README 与
`config.example.json`（复制为 `config.json` 改占位符；真凭证不要
提交进仓库，config.json 已被 .gitignore 挡住）。

先看模式对照，选对再点开对应平台照步骤做：

| 平台 | 模式 | 支持情况 |
|---|---|---|
| go-cqhttp | HTTP 上报 | ✅ 支持，推荐（通用） |
| go-cqhttp | get_updates 长轮询 | ✅ 支持，go-cqhttp 专有，不用公网地址 |
| go-cqhttp | 正向 WebSocket | ✅ 支持（`adapters/onebot/ws/`） |
| go-cqhttp / NapCat | 反向 WebSocket | ✅ 支持（`adapters/onebot/reverse-ws/`，真寻式反向连入） |
| NapCat / Gensokyo | 正向 WebSocket | ✅ 支持，推荐 |
| NapCat / Gensokyo | HTTP 上报 | ✅ 支持 |
| QQ 官方机器人 | webhook 回调 | ✅ 支持，需公网 HTTPS 回调地址 |
| QQ 官方机器人 | WebSocket 网关 | ✅ 支持（需 websockets 库） |
| Telegram | 长轮询（getUpdates） | ✅ 支持，不用公网 |
| Discord | 网关（discord.py） | ✅ 支持，需开 Message Content Intent |
| NoneBot2 | 插件形态 | ✅ 可直接用（`adapters/nonebot/`） |
| NoneBot2 第三方插件 | 兼容层（按需加装、默认关） | ✅ 规格+骨架（`adapters/nonebot-compat/`） |
| 通用系统 | Webhook POST JSON | ✅ 可直接用 |

<details>
<summary><b>go-cqhttp / NapCat / Gensokyo（OneBot v11）</b></summary>

模式 A：HTTP 上报（推荐，通用）

1. 先把 go-cqhttp / NapCat 跑起来，记下它的 HTTP API 地址
   （如 `http://127.0.0.1:5700`）和 access_token。
   预期：浏览器或 curl 访问该地址有响应。
2. 配置适配器：
   ```bash
   cd adapters/onebot/http
   cp config.example.json config.json
   # 改 config.json：api_base 填上一步地址，access_token 填令牌
   ```
3. 启动适配器：`python3 forward_onebot.py`
   预期：终端打印监听地址（默认 `127.0.0.1:5701`），不报错退出。
4. 在 go-cqhttp / NapCat 配置里把 HTTP 上报（post）地址指到
   `http://127.0.0.1:5701/`，重启 OneBot 实现。
5. 群里发 `/菜单`。预期：机器人回菜单文本；发 `/材料 芙宁娜`
   回材料。没反应看 FAQ「指令没反应」。

模式 B：get_updates 长轮询（仅 go-cqhttp，NapCat/Gensokyo 无此接口）

1. 同模式 A 第 1、2 步配好 `api_base` / `access_token`。
2. 启动：`python3 forward_onebot.py --poll`
   预期：不用配上报地址，适配器主动拉事件。
3. 群里发 `/菜单` 验证，同上。

模式 C：正向 WebSocket（NapCat / Gensokyo 推荐，go-cqhttp 也可）

1. 在 NapCat / Gensokyo 里开正向 WS 服务，记下地址
   （如 `ws://127.0.0.1:3001`）和 access_token。
2. 配置并启动：
   ```bash
   cd adapters/onebot/ws
   cp config.example.json config.json
   # 改 config.json：ws_url、access_token
   python3 forward_onebot_ws.py
   ```
   预期：连接成功，断线会自动重连。
3. 群里发 `/菜单` 验证。

模式 D：反向 WebSocket（go-cqhttp / NapCat 反向连入，真寻
ZhenxunBot 基于 NoneBot2 常用此模式）：本机起 WS 服务端等
OneBot 实现连进来，见 `adapters/onebot/reverse-ws/README.md`
两边配置示例。

回复带图时用 CQ 图片码 `file://` 发送，OneBot 进程需能读到该路径。
细节见 `adapters/onebot/` 各子目录 README。

夺舍（主人用锐喵CQ 以机器人身份说话）是反方向：锐喵CQ 当
客户端、桥接当 OneBot 服务端。有真 go-cqhttp 时锐喵CQ 直接连
它；QQ 官方机器人等桥接用仓内夺舍后端参考实现
`adapters/onebot/possession_backend.mjs`（`get_updates` 长轮询、
发送、头像、ID 映射、虚拟联系人管理窗口、只绑 localhost），
规格见 [adapters/onebot/POSSESSION.md](adapters/onebot/POSSESSION.md)。
夺舍支持 QQ/Telegram/Discord 多平台（子频道各映射一个会话、
同名带服务器前缀区分）：`/夺舍 dc|tg|合并` 按目标平台临时开一次，
关隧道后回默认平台，永久改默认须明说 `/夺舍 默认 dc`。只给主人
本人、默认关，token 与隧道地址不进群不进仓。

</details>

<details>
<summary><b>QQ 官方机器人（webhook 回调 / WebSocket 网关）</b></summary>

1. 去 [q.qq.com](https://q.qq.com) 建机器人应用，拿到 AppID /
   AppSecret，开通群聊场景。预期：开放平台能看到应用。
2. 配置适配器：
   ```bash
   cd adapters/qq-official
   cp config.example.json config.json
   # 改 config.json：app_id、app_secret
   # 或设环境变量 QQ_BOT_APP_ID / QQ_BOT_APP_SECRET
   ```
3. 启动：`python3 forward_qq_official.py`
   预期：监听 `127.0.0.1:5703`。
4. 把监听端口用反向代理/隧道暴露成公网 HTTPS，填到开放平台的
   回调地址并通过验证。预期：平台回调验证通过。
   不想暴露端口的改走官方 WebSocket 网关：配置里切
   `mode: "websocket"`（需 `pip install websockets`，缺失如实报错）。
5. 群里 @机器人 发 `/菜单`。预期：被动回复菜单文本。
   没反应看 FAQ「指令没反应」。

已含：被动回复（msg_id+msg_seq 去重）、回复发图（上传拿
file_info 后 msg_type=7 带原 msg_id）、私聊、主动发言、撤回
自己消息、回调签名校验（Ed25519）。官方给的是 openid 不是真
QQ 号，拿 member_openid 当稳定身份。未真机验证路径见
`adapters/qq-official/README.md` 如实标注，部署前对照
[官方文档](https://bot.q.qq.com/wiki/)核一遍。

</details>

<details>
<summary><b>Telegram（长轮询）</b></summary>

1. 在 Telegram 找 @BotFather 建机器人，拿到 bot token。
   群里要收到普通消息，在 BotFather 关掉 Group Privacy；
   只用指令触发则不用关。
2. 配置并启动：
   ```bash
   cd adapters/telegram
   cp config.example.json config.json
   # 改 config.json：bot_token，或设环境变量 TELEGRAM_BOT_TOKEN
   python3 forward_telegram.py
   ```
   预期：长轮询启动，不用公网地址。
3. 把机器人拉进群，发 `/菜单`。预期：回菜单文本。
   没反应看 FAQ「指令没反应」。

已含：sendPhoto/sendVoice/sendDocument multipart、多图 album
（2-10 张不拼图）、引用消息透传、按钮回调透传、offset 落盘。
未真机验证路径见 `adapters/telegram/README.md`。

</details>

<details>
<summary><b>Discord（网关）</b></summary>

1. 在 Discord 开发者后台建应用/机器人，拿到 bot token，
   打开 **Message Content Intent**（不开读不到消息文本），
   用 OAuth2 URL 把机器人邀进服务器。
   预期：机器人出现在服务器成员列表。
2. 装依赖并启动：
   ```bash
   pip install discord.py
   cd adapters/discord
   cp config.example.json config.json
   # 改 config.json：bot_token，或设环境变量 DISCORD_BOT_TOKEN
   python3 forward_discord.py
   ```
   预期：机器人上线。
3. 频道里发 `/菜单`。预期：回菜单文本/图片。
   没反应看 FAQ「指令没反应」。

已含：引用附件并入、多图同条上限 10 不拼图、斜杠命令注册
示例（四语别名，默认关）、语音条 payload。未真机验证路径见
`adapters/discord/README.md`。

</details>

<details>
<summary><b>NoneBot2（插件形态）</b></summary>

1. 把 `adapters/nonebot/ruimiao_nonebot.py` 放进 NoneBot 项目
   插件目录（如 `src/plugins/`），确保能被 load_plugin 加载。
2. .env 配置核心路径（本目录留在包里时可不配）：
   ```ini
   RUIMIAO_CORE=/path/to/RuiNyanBot/core/ruimiao_plugin.py
   RUIMIAO_KEYWORDS=运势,签到,菜单
   ```
3. 启动 NoneBot，群里发 `/运势`。预期：回运势文本。

想装第三方 NoneBot 插件走兼容层（按需加装、默认关、独立进程
虚拟环境隔离、内置指令优先）：见
[`adapters/nonebot-compat/README.md`](adapters/nonebot-compat/README.md)。

</details>

<details>
<summary><b>通用 Webhook</b></summary>

1. 配置并启动：
   ```bash
   cd adapters/webhook
   cp config.example.json config.json
   python3 forward_webhook.py
   ```
   预期：监听 `127.0.0.1:5702`。
2. POST JSON 验证：
   ```bash
   curl -X POST http://127.0.0.1:5702/ -H 'Content-Type: application/json' \
     -d '{"text":"/运势","name":"昵称","user_id":"123","group":"群名"}'
   ```
   预期：响应回复 JSON `{ok,text,image_path?}`；请求带
   `reply_url` 时还会把回复 POST 回去。

字段映射、secret 校验见 `adapters/webhook/README.md`。

</details>

<details>
<summary><b>配置说明</b></summary>

核心本身无配置文件，靠参数与数据文件工作；可调项：

- 环境变量 `ECONOMY_STATE_PATH` / `GACHA_STATE_PATH` /
  `BRICK_STATE_PATH`：金币/抽卡/闷砖状态文件位置（默认 `data/` 下）。
- `data/codes_state.json` / `data/codes_routing.json`：兑换码
  状态与按群路由，格式见 `examples/`。巡检/推送跑守护进程
  `tools/codes_daemon.py`（平时 5 分钟、前瞻 1 分钟，没新码
  只写日志）；只蹲自己群需要的游戏，没有对应群的游戏就不蹲。
  主动推送被拒自动暂停该群，`codes_watch.py --resume-push` 恢复。
- 私有覆盖层：真实配置（群路由/信任名单/怼人目标/生成设置/
  定时口径）与状态放约定私有目录覆盖默认，见
  [`docs/private-overlay.md`](docs/private-overlay.md)。
- `data/wos_events.json` 的 `bear_anchor_utc`：填联盟上一次熊坑
  开坑时刻（ISO8601 UTC），活动日历才能推算下个熊坑；留空不推算。
- 适配器配置：各目录 `config.example.json`，字段说明见各自 README；
  凭证也可用环境变量注入（各 README 有写）。

</details>

## 数据更新

- 仓库本身：建议定期 pull 上游更新。智能体由 agent
  按实际情况检查（建议每周一次，先看最近提交，有相关
  实质变化才拉，没变化跳过），细节见 `agent/README.md`
  「定期 pull 更新」。半智能体（官方 API / cookie 网页版）/纯本地手动 `git pull`，
  或自设定时脚本拉取。各模式更新后都请原样实测示例
  指令（`/菜单`、`/材料 芙宁娜`、`#签到`）通过再启用，
  私人配置不要被覆盖，出问题回滚到 pull 前的版本。
- 角色数据：`python3 tools/sync_data.py` 从哔哩哔哩游戏 Wiki
  同步原神（124 角色）/星铁（94 角色）数据集与别名表，建议每周一次；
  `--check` 只看本地规模。同步保留运行时学到的别名，角色数异常
  跌幅拒绝覆盖。详见 `tools/README.md`、`data/README.md`。
- 寒霜/无尽活动与熔炉数据是手工核实的静态 JSON，来源与置信度
  写在文件内，更新时改文件即可。
- 熊坑布局成品图+Excel 随仓分发（`data/bear_layout/`，GitHub
  带 `.b64` 版安装解码、Gitee 带二进制）；图库真图版权归原作者
  不随仓，只带索引格式与占位示例图（`data/gallery/`）。

## 自定义

- **加指令**：功能脚本放 `core/` 输出一行 JSON
  `{ok, text, image_path?}`，在 `core/batch1_dispatch.py` 加路由，
  菜单目录 `data/batch1/menu_catalog.json` 加条目（四语别名、
  示例）；改完同步指令说明与实际返回，示例原样实测。
- **改文案/玩法数值**：运势、塔罗、吃什么等内容池在 `fun.py` /
  `fun2.py`；经济数值（签到奖励、打工收益、赔率）在 `economy.py`；
  抽卡概率模型在 `gacha.py`；闷砖档位/概率/冷却在 `brick.py`
  顶部常量，规则说明在 `core/brick.md`，改数值记得同步文档。
  概率类改动请保持可复算，别临场发挥。
- **别名**：`data/plugin/aliases.json` 可手工加；运行时学到的别名
  存在同一文件的 learned 段，同步不会冲掉。
- **接 AI 对话**：智能体见 `agent/`；半智能体（官方 API / cookie 网页版）配
  `providers/`；本地适配器只转发指令，其余消息走模板库或
  你的上层逻辑。核心 `--serve` 逐行 JSON 协议方便任何语言调用。
- **私有配置**：真实配置不要改在公开仓里，按
  [`docs/private-overlay.md`](docs/private-overlay.md) 搭私有覆盖仓。
- **发布前自检**：`python3 tools/scan_secrets.py` 扫疑似密钥与
  私人信息，命中逐个核查。

## FAQ

<details>
<summary>点开看常见问题</summary>

**指令没反应？**
先单独跑核心验证（快速开始的单次调用），核心有输出再查适配器：
凭证填对没、批准群/白名单是不是把群挡了、平台侧开关
（QQ 回调验证、TG Group Privacy、Discord Message Content
Intent、OneBot 上报地址）开对没。指令要带 `/`、`#` 前缀或
配置的关键词，普通闲聊不会触发。

**为什么指令要本地数据，不能现查 Wiki？**
秒回要快且稳：本地填表是毫秒级，现抓网页慢且容易被限流/改版
打挂。本地缺失时会自动查 Wiki 补齐并存回，之后就是秒回。

**签到/运势为什么换昵称没变？**
按稳定身份（user_id）记账和播种子，昵称只是展示。想按人区分
就传对 user_id；两个平台想共用钱包，在上层把同一人的 id 映射
成同一个稳定 id 再传进来。

**/兑换码 为什么是空的？**
先看路由配没配（`data/codes_routing.json`，格式见 `examples/`），
再看守护进程跑没跑（`tools/codes_daemon.py --once --dry-run`
干跑验证）。只蹲自己群需要的游戏，没有对应群的游戏就不蹲。
某群突然不推了多半是主动推送被拒自动暂停，确认能主动发言后
`python3 core/codes_watch.py --resume-push` 恢复。

**/熊坑 为什么说素材缺失？**
成品图随仓分发，GitHub clone 下来先跑 `python3 tools/install.py`
把 `.b64` 解码还原；还缺就按 `data/bear_layout/index.json`
文件名检查，或自己画一版（排布思路在该目录 README）。

**面板查不到/没图？**
面板走 Enka 公开接口读游戏内展柜：UID 要对、角色要放展柜并
打开详情展示；出卡图需要 Pillow。接口偶发不稳时先用缓存，
文案会明说。

**闷砖敲了人为什么没真禁言？**
核心只算判定和时长，返回 `action: {type:"mute",...}`，真禁言要
桥接层执行（平台要有禁言接口、机器人要有权限、目标不能免疫），
执行得了才传 `mute_supported: true`。没传时文案写「本来要禁言X」，
不冒充已执行。送/偷/抢/敲的目标要适配器把 @ 解析成 `mentions`
传进来，只传纯文本会提示没目标。细节见 `core/brick.md`。

**能在 Windows 跑吗？**
核心用了 `fcntl` 文件锁，Windows 需去掉 economy/gacha/soup/brick 里的
锁代码（单进程跑无影响）；其余标准库部分可直接跑。

</details>

## 复刻来源

<details>
<summary>点开看复刻来源与数据来源</summary>

锐喵的玩法大量参考了经典群机器人生态，**只参考逻辑与玩法规则，
不搬运任何项目代码**；实现均为本仓自写，概率模型、状态与冷却
按规则落到本地复刻，能做得更稳的地方（如稳定身份种子、防重抽/
防冒充、精确概率计算）用了更好的实现。

| 来源生态 | 参考的玩法/逻辑 |
|---|---|
| 酷Q / 华景 / 晨风 | 天选之人、我要自闭、猜拳押大小、成语接龙、修仙钓鱼、抢劫/监狱/红包等经典群玩法 |
| mirai | 群管、入群欢迎、敏感词处理思路 |
| Yunzai 喵喵 | 面板/材料/抽卡查询形态、`#` 指令前缀、本地数据集秒回 |
| NoneBot / 真寻 | 签到经济、娱乐指令、订阅推送形态 |
| Telegram / Discord 生态 | 狼人杀、棋类、按钮菜单等交互形态 |
| 原神工具站 | Enka 面板展示、抽卡期望计算 |
| 寒霜社区工具 | 熊坑布局、熔炉计算、玩家查询 |
| 原创 | 闷砖完整规则、自动兑换按登记来源分发结果、引用消息猜图 |

数据来源：角色材料/攻略同步自哔哩哔哩游戏 Wiki（原神站/星铁站）；
角色别名表参考喵喵插件别名数据整理；寒霜玩家查询类功能的上层
实现使用 Whiteout Stats API（key 自备，见 `core/wos_player.py`）；活动/熔炉
数据来自社区 Wiki 与工具站多源核实，来源链接写在数据文件内。
游戏名称、角色与素材版权归各自权利方所有，本仓仅作学习交流。

</details>

## 一起做

自己加了功能想合进来，欢迎提 Pull Request：Fork 本仓、
开分支、脱敏并原样实测示例，再向 `main` 提 PR，维护者
审核后合并。细则见 [CONTRIBUTING.md](CONTRIBUTING.md)。
提交入口只有 GitHub，Gitee 同名仓是同步镜像。

## 许可证

MIT，见 [LICENSE](LICENSE)。署名 KudouShinnyan。

## 支持作者

觉得有用可以请作者喝杯奶茶，不强求：[爱发电](https://afdian.com/a/RuiNyan)
