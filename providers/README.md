# providers：四类模式与 provider 接口层

现场生成、需要「大脑」的功能（聊天、生图、生视频、语音）抽象成
provider 接口层：智能体 / 半智能体（官方 API）/ 半智能体（cookie 网页版）/ 纯本地四类，菜单指令不变。**按能力分档、可混搭**：对话、生图、生视频、
语音各选各的（比如对话走官方 API、生图走 cookie 站点、语音走本地）；
生图走单独的生图 provider，不走语言 API，cookie 站点生图可带参考图。

## 架构口径（别反过来）

本地掌握身份、记忆、群规矩、账本、权限，负责执行与拍板；
模型只是被本地标签喂上下文、出主意的可替换大脑。换模型不换本体：
认人靠本地稳定身份打的标签（`base.format_tagged_message`），
动作靠本地解析校验（`action_parse.py`），账本和权限永远在本地。
key / cookie 只存本地私有配置，不进仓（见
[docs/private-overlay.md](../docs/private-overlay.md)）。

## 四类模式能力对比

半智能体分官方 API 与 cookie 网页版两类写，与智能体、纯本地合称四类。

| 能力 | 智能体 | 半智能体（官方 API） | 半智能体（cookie 网页版） | 纯本地 |
|---|---|---|---|---|
| 聊天 | 完整，上下文理解最强 | 强，system 角色下发规则+身份标签 | 强，靠催眠词+身份标签 | 模板/规则接话（core/templates.py），不闲聊 |
| 认人 | 本地标签+记忆 | 本地标签（id后4+角色） | 本地标签（同左） | 本地身份种子/账本，认人不靠模型 |
| 无@插话 | 本地预筛后临场判断 | 本地预筛收紧后喂模型判断回/不回，本地更严阈值拍板（prompts/ambient-judge-spec.md） | 同左，且限频更严防吵防刷 | 本地规则：喊名字/@/短跟问才回模板 |
| 兑换码推送文案 | 临场写，本地仍逐字校验码 | 本地喂码/游戏/群类型，模型只润色文案，码逐字校验不过回退本地模板（prompts/push-copy-spec.md） | 同左 | 本地模板直发（core/templates.py） |
| 怼人判断 | 结合上下文临场判断 | 本地粗筛后喂模型判断真骂/阴阳，目标名单与冷却本地管（prompts/diss-judge-spec.md） | 同左 | 本地规则粗筛+模板回怼（core/templates.py） |
| 唱歌 | 现编歌词+逐字音符，本地渲染 | 动作标记带逐字音符表，本地解析渲染 | 同左（催眠词规格见 prompts/sing-spec.md） | 本地风格模板旋律+本地音源渲染 |
| 编曲 | 现编音轨表，本地渲染 | 动作标记带音轨表 | 同左（prompts/arrange-spec.md） | 本地风格模板编曲 |
| 生图 | 自身能力，可贴参考图临场判断 | 单独生图 provider（API） | cookie 站点生图，可带参考图上传 | 外接 API 兜底（自填 key）或不开 |
| 点唱还原 | 找谱/凭记忆还原原旋律并明说 | 靠模型记忆写原旋律音符，还原不了明说模板版 | 同左 | 模板旋律整活版，明说不冒充原曲 |
| 工具 | 可调用本地工具链 | 无 function calling，靠动作标记模拟 | 同左 | 本地指令全套（core/ 秒回核心） |
| 成本 | 智能体额度 | 按 token 计费，自选服务商 | 网页版额度，通常免费但限频 | 零外部成本（外接 API 除外） |
| 稳定性 | 高 | 高（官方接口） | 低：接口会变、cookie 过期、风控/封号风险，默认关 | 最高（平台/巡检联网照常） |

智能体模式也可按需**手动**切 cookie/API provider（如生视频额度紧
切网页版、对话省额度切另一家），默认不切；切了之后失败要回退并
如实说明（`base.FallbackChatProvider`），风控类失败停下不硬冲。

## 文件

| 文件 | 内容 |
|---|---|
| `base.py` | 接口（Chat/Media/Voice）、按能力选择、回退、限频、身份标签 |
| `openai_compat.py` | 官方 API 档：OpenAI 兼容适配器（base_url+key+模型名自填，豆包火山方舟/元宝腾讯混元/DeepSeek/千问等可换，纯标准库 urllib） |
| `cookie_web.py` | cookie 网页版档：通用框架（每站一个适配器、默认关、限频、风控停下、会话复用）+ 豆包/Kimi/DeepSeek/千问/元宝适配器（实验、默认关，cookie 本地私有填；五站真测状态见下表） |
| `media.py` | 生图/生视频抓取闭环骨架：提交→轮询→下载转存本地→交桥接发群，不甩临时链接；可带参考图 |
| `action_parse.py` | 动作标记本地解析校验与兜底（整句一音展开、缺文字补等待提示、格式错当纯聊天）；判断类专用解析：怼人 `parse_diss_reply`（名单/冷却校验）、无 @ `parse_ambient_judge`（更严阈值拍板）、推送文案 `validate_push_copy`（码逐字校验）/ `polish_push_copy_or_fallback`（不过回退本地模板） |
| `ambient.py` | 无 @ 插话本地预筛（收紧防吵）+ 异步指令名单 |
| `prompts/` | 催眠词模板（见下表，均带正反例与发出前自检） |

### prompts/ 催眠词模板索引

| 文件 | 内容 |
|---|---|
| `prompts/system-prompt.md` | 身份标签协议 + 动作标记协议总纲（半智能体催眠词总纲） |
| `prompts/sing-spec.md` | 唱歌逐字音符表 `[[action:sing]]` |
| `prompts/arrange-spec.md` | 编曲音轨表 `[[action:arrange]]` |
| `prompts/image-spec.md` | 生图 prompt `[[action:image]]` |
| `prompts/video-spec.md` | 生视频 prompt `[[action:video]]`（动作/镜头运动、duration/aspect、抓取闭环引用 media.py） |
| `prompts/push-copy-spec.md` | 推送文案润色（兑换码等）：模型只润色、码逐字保留，本地校验不过回退模板；称呼按游戏、前瞻分条 |
| `prompts/diss-judge-spec.md` | 怼人判断 `[[action:diss target=… form=…]]` / 不怼：真骂阴阳才怼，名单与冷却本地管 |
| `prompts/ambient-judge-spec.md` | 无 @ 判断 `[[judge:ambient verdict=… confidence=…]]`：只回回/不回+理由，本地更严阈值拍板 |
| `config.example.json` | 状态化配置模板（只装 brain/auto_switch/fallback_order/upload_enabled/display，不装凭证），复制为本地 `config.json` |
| `api.example.txt` | 官方 API 文件模板，复制为 `api.<name>.txt` 填三项（key 只存本地） |

## 费用、限流与风险（如实说清）

- 官方 API：按所选服务商计价（token/次），429 以
  `kind=rate_limited` 抛出，上层退避或回退，不要猛重试。
- cookie 网页版：实验性质，默认关。接口随时变、cookie 会过期、
  账号有风控/封号风险；用可牺牲小号、低频（框架默认间隔 8 秒），
  遇验证码/风控立刻停下人工确认，不绕过。
- 生图/生视频外接：通常按次或额度计费，生成设置（谁能用/冷却/
  每日上限）由上层统一管（core/generation-settings.md），
  本层只管抓取闭环；成品先下载转存本地再发群，链接过期重试
  拿新链接，实在不行如实报错不装成功。
- 全部骨架离线可测、未绑死任何一家；真接哪家，按该家当前接口
  改字段映射后自行验证，再打开 enabled。

## 官方 API 真测状态

| 服务商 | 状态 | 说明 |
|---|---|---|
| 智谱 BigModel（glm-4-flash） | 已验证通过，免费推荐 | OpenAI 兼容，`base_url=https://open.bigmodel.cn/api/paas/v4`、`model=glm-4-flash`；key 在控制台（open.bigmodel.cn/console）右上角菜单→API Key→标准 API Key 生成，只存本地。真测回复与唱歌动作块都正常；免费模型偏弱、能用，正式用可换同平台更强模型或别家 |

填法：三项存 `providers/api.zhipu.txt`（模板 `api.example.txt`，
备用 `api.zhipu.2.txt`），`config.json` 只存状态、`brain` 设
`api:zhipu`（或 `/大脑 智谱` 切换写回）。旧 config 的
`capabilities.chat` api_key 三项会被自动迁移成 `api.zhipu.txt`
并从 config 移除。`python providers/cookie_web.py --probe "你好"`
启动行报「官方 API 档」就是走对了。智谱链接与可复制值也可发
`/大脑帮助 智谱` 看文字版。

## cookie 五站真测状态

状态以本地真 cookie 实测为准，没测过的不冒充通过：

<table>
<thead><tr><th width="14%" style="white-space:nowrap">站点</th><th width="22%" style="white-space:nowrap">状态</th><th>说明</th></tr></thead>
<tbody>
<tr><td>豆包</td><td style="white-space:nowrap"><strong>实验不稳定</strong></td><td>新鲜 cURL单发曾通、多轮未解；12-24 曾全通过，后多次失败，详见下节</td></tr>
<tr><td>Kimi</td><td style="white-space:nowrap">已验证通过</td><td>会话复用落盘，access 过期自动 refresh 续命</td></tr>
<tr><td>DeepSeek</td><td style="white-space:nowrap">已验证通过</td><td>大肥鱼也能当大脑了：PoW 本地求解、会话复用，催眠词完整动作块验通</td></tr>
<tr><td>千问</td><td style="white-space:nowrap">实验不可用</td><td>国内/国际版均 WAF punish/captcha 拦死，见下节</td></tr>
<tr><td>元宝</td><td style="white-space:nowrap">实验不可用</td><td>QIMEI 动态签名绑指纹，三路对照均 400，见下节</td></tr>
</tbody>
</table>

## 豆包：实验不稳定

不能当稳定大脑。默认 template text_only 单发
（`doubao_mode` 留空或 `"template"`，cURL模板只换末条文本，
id/时间/query/headers 全原样，只发一发、失败不自动重试）。

- **证据**（2026-12-26 真机）：verbatim 原样重放通；
  text_only 单发通、回复 306 字，是证据最强模式。
  同套 id 连发被服务端去重重放（去重检测会报错不报成功）；
  换整套 id、只轮换 unique_key、legacy 自构造新建 body
  都失败（710020202 / 710022002 / 710022004）。
  legacy 与 unique_key 轮换只作显式实验/诊断，不作默认。
- **时间线**（只写事实）：2026-12-24 真机两次通过、
  全通过（前文+完整动作块），当时能用，不是一开始就不能用；
  2026-12-25/26 多次 invalid/限流，字段补齐、新号首发、
  冷却后仍失败，现退化为实验单发、多轮不可用。
  原因未实锤：可能签名/风控变严，也可能连发试错降分，
  或 `a_bogus`/`msToken` 逐请求绑定、换 body/query/id 即失效，
  只能说可能这样，不直接断定站点变严。
- **用法**：可牺牲小号低频单发；现有会话刚发一条，
  F12 过滤 `completion` 复制新鲜 cURL覆盖 `paste.txt` 后立刻
  只跑一条。本地限速冷却落盘 `providers/doubao_state.local.json`
  （不进仓，默认间隔 60 秒、限流冷却 600 秒，期内不真发，
  别删文件绕冷却）。不要连发试错、不要多号轮换；
  遇限流/去重立刻停、冷却至少 10 分钟，急用切
  DeepSeek/Kimi 或官方 API 档兜底。
  推荐追问块已过滤，会话 id 以 ACK 为准落盘；
  网页/App 历史同步不追求。

最小变量对照诊断只在确需定位时跑（每路只发一发、
间隔至少 60 秒，遇限流立刻停）：

```bash
python providers/cookie_web.py --probe-doubao-diag "你好"
```

判读：诊断是模板路对照（正常路默认就是 template
text_only 单发）；①只换文本 id
全原样通且回复对题=模板单发可用（多轮仍有去重
重放风险）；②只换文本+只轮换 unique_key（显式降级）
通而①不通，才考虑显式开 `doubao_mode="uk_only"`，
且该路多发均曾限流、撞限流立刻停；③保留全部原参数
换文本+换整套 id；④原文本只换 id 通而换文本不通=
签名绑请求体文本，发不了新问题；四路都不通=把形状行
发回维护者。诊断先打模板形状（只报键名/类型/长度，
不报值），输出可整段发回维护者。

## 千问 / 元宝：实验不可用（已真测）

两站都是签名绑请求/指纹、本地无法可靠生成，代码保留标不可用，
别反复试，走半智能体（官方 API）档（千问走通义、元宝走腾讯混元）：

- **千问**：国内站 qianwen.com 与国际版 chat.qwen.ai 均已真测，
  WAF punish/captcha 拦死（去签名/带签名/原样重放三路对照均不通）。
- **元宝**：`api/chat` 强制 QIMEI 动态签名，cURL body 模板法
  三路对照（去签名/带签名/原样重放）均 HTTP 400。

想自己复核判读，千问/元宝各有三路对照诊断（cURL复制完立刻跑，
签名放久过期；③原样重放会把原话再发一遍，介意先开新会话发一句）：

```bash
# 千问：qianwen.com 过滤 chat 复制 cURL，或 chat.qwen.ai 过滤 completions
python providers/cookie_web.py --probe-qwen-diag "你好"
# 元宝：过滤 api/chat，复制对话 id 那个请求cURL
python providers/cookie_web.py --probe-yuanbao-diag "你好"
```

判读：①或②通就把对应 `qwen_mode` / `yuanbao_mode`
（`unsigned` / `signed`）写进 config 固定；③通而①②不通=
签名绑请求体，发不了新问题；三条都不通=签名过期或指纹对不上。
本仓不绕过/伪造签名，诊断输出不含 cookie/签名值。

## cookie 档一发真测（填完 cookie 只发一条验证）

适配器默认关。想自己验一站通不通，不用先把整套接起来，三步：

1. 复制模板为本地私有配置（不进仓）：

   ```bash
   cp providers/config.example.json providers/config.json
   ```

2. 改 `capabilities.chat` 段，只动三处：`provider` 是
   `"cookie_web"`，`site` 填 `doubao` / `kimi` /
   `deepseek` / `qwen` / `yuanbao` 之一，`enabled` 改 `true`，剩下cURL 粘贴。示例里内置的
   `api_key`/`base_url`/`model` 是官方 API 档用的，cookie 档留空
   （切 API 档填法见上「官方 API 真测状态」）。

   豆包模式/限流/去重口径见上「豆包：实验不稳定」，此处不重复。
   种子/已存 section/index 落盘 `doubao_session.local.json`；
   想开新会话删该文件，或加 `"reuse_session": false`。

   **换账号测试**：已存会话文件只有一个槽位、不分账号；
   新号cURL是已有会话（带不同 `conversation_id`）时
   种子优先、不会串号，新号cURL是新会话时脚本也不会
   把旧号已存注入模板。但最干净还是换号前先删（或
   改名备份）`providers/doubao_session.local.json`，
   `paste.txt` 用新号现有会话刚发的 `completion` cURL
   覆盖，并确认 `config.json` 里没手动留旧号的
   `bot_id`/`conversation_id`/`section_id`（cURL抽到
   的会覆盖，抽不到时旧值会残留）；启动行应是
   `session=复用cURL种子会话` 或`新建后保存复用`，
   若显示`复用已存会话`说明还在用旧号会话，先停下
   删已存文件再测。换号只为隔离限流状态验证一发，
   别多号轮换连发绕限流。

   **Kimi 全新弄直接走控制台 token 对，不用先去「网络」页
   过滤 `chat` 复制 `Chat` 请求：**

   1. 浏览器登录 Kimi 网页版，按 F12 切到「控制台」
      （第一次往控制台粘贴，浏览器可能先让你手打
      `allow pasting` 回车才许粘，照做一次就行）。
   2. 粘下面这一行回车，剪贴板里就是 token 对 JSON：

      ```js
      copy(JSON.stringify({access_token:localStorage.getItem('access_token'),refresh_token:localStorage.getItem('refresh_token')}))
      ```

   3. 把剪贴板cURL贴进 `providers/paste.txt` **覆盖**保存
      （不是追加；config 里不用填 paste），然后直接跳到
      第 3 步跑 probe。启动行 `auth=认到了`、`refresh=认到了`
      就是带上了；token 对里本来没有 cookie，启动时那句
      「paste 没拆出 cookie」的注意行可以不管。
   4. 之后不用再复制：access JWT 只活约 15 分钟，过期回 401
      时会自动用 refresh_token 换新 token 对、存到
      `providers/kimi_token.local.json`（不进仓）并重试一次，
      直到 refresh 也过期（约 90 天）才按上面重新复制一次；
      不想自动刷新在 `capabilities.chat` 里加
      `"auto_refresh": false`。token 对只贴本地文件、
      不要发给任何人。
   5. 会话默认复用、不每次新建：响应里的 `chat.id` 存到
      `providers/kimi_session.local.json`（不进仓），之后每次
      probe/调用都带 `chat_id` 续聊同一个会话，启动行
      `session=复用已存会话`；第一次或删掉那个文件后是
      `session=新建后保存复用`（新建这一个、以后复用它）。
      想开新会话就删 `kimi_session.local.json`，或加
      `"reuse_session": false` 每次新建不落盘。

   Kimi 兜底路（控制台拿不到 token 对时才用）：F12「网络」页
   过滤 `chat` 找名字叫 `Chat` 的请求，右键「复制为 cURL」
   cURL贴 `paste.txt`——鉴权靠它的 `Authorization: Bearer`
   JWT 加 cookie 里 `kimi-auth` 同一个值，自动拆好；只贴
   普通 cookie 会回 HTTP 401 `unauthenticated`。这条路没有
   refresh_token，约 15 分钟过期就得重新复制，所以全新弄
   优先上面的控制台 token 对。也可以在 `capabilities.chat`
   里单独填 `"refresh_token"`。

   DeepSeek 走「网络」页：过滤 `completion` 复制发消息的
   请求cURL贴 `paste.txt`（`site` 填 `deepseek`），
   `Authorization` userToken 和 cookie 自动拆，启动行
   `auth=认到了，pow=本地求解` 就是对的；cURL里的旧
   `X-Ds-Pow-Response` 不用管、会被丢弃，每发 completion
   前自动新拿 PoW 挑战本地解（纯 Python 约十几秒，probe
   会慢一会儿不是卡死），不用自己填 PoW。回
   `INVALID_POW_RESPONSE` 多半是旧版没本地求解，拉最新再跑；
   还回就把启动行+响应摘要发回来（不含 cookie/token）。
   会话默认复用、不每次新建：`chat_session_id` 和
   `parent_message_id` 存到
   `providers/deepseek_session.local.json`（不进仓），之后
   每次 probe/调用续聊同一会话，启动行
   `session=复用已存会话`；第一次或删掉那个文件后是
   `session=新建后保存复用`。已存会话失效（回 4xx 或抽不到
   回复）会自动清掉新建重试一次并提示。想开新会话就删
   `deepseek_session.local.json`，或加
   `"reuse_session": false` 每次新建不落盘。probe 还会打
   `probe：形状 …` 诊断行（只有事件名/键名/p/o/长度，
   不含正文和 cookie）：回复抽不全时把形状行整段发回，
   就能定位 patch 形状。

   其他站（豆包等）：浏览器登录网页版发一句话，F12「网络」页
   找到发消息的请求（豆包过滤 `completion`），右键「复制为 cURL」
   cURL存进 `paste.txt` 覆盖保存，复制完立刻跑（签名参数会过期）。
   cookie、原请求 query、请求体里的 `bot_id`/`agentId`、浏览器
   `User-Agent`、各站签名头、`Authorization` 都自动拆好，不用逐个抄；
   只贴 Cookie 头、只贴 URL、PowerShell `Invoke-WebRequest`、fetch
   cURL也认，cmd 的 `^"` 转义、记事本 UTF-16 保存也认。旧字段
   `cookie`/`extra_query`/`extra_headers`/`auth_token` 仍可单独填，
   粘贴解析出的值优先。`paste.txt` 已在 .gitignore 里不进仓，
   config 里旧 `paste` 没留空也不怕，`paste.txt` 最新cURL优先覆盖。

3. 只发一发看回复（cookie 不回显；enabled 没开、没填 cookie、
   site 写错都在发请求前报错，不会乱发）：

   ```bash
   python3 providers/cookie_web.py --probe "你好，请只回一句：收到"
   # 配置不在默认位置时：--config 路径
   ```

> Windows 上 `python3` 没输出就换 `python`（Store 别名可能静默退出），例如 `python providers/cookie_web.py --probe "你好"`。正常会先打 `probe：读配置 …`，没这行就是 Python 本身没跑起来。

   多行催眠词不要往命令行里多行粘贴（Windows 会把每一行当一条命令）。把整段存成文件再用 `--probe-file` 读：仓库带了一份唱歌动作标记示例，复制改名就能测：

   ```bat
   copy providers\probe-prompt.example.txt providers\prompt.txt
   python providers/cookie_web.py --probe-file providers/prompt.txt
   ```

   `providers/prompt.txt` 已在 .gitignore 里，不进仓；自己写多行 prompt 也是存这个文件（记事本存的 BOM 也认）。回复里标记前有一句话、末尾有完整的 `[[action:sing]]...[[/action]]`（含 title/tempo/style/chords/notes 逐字音符），就是催眠词动作标记验通；只有标记没前文、或 notes 格式乱，就是半通过。豆包回复是 SSE 增量下发（`STREAM_CHUNK` 补丁片段 + `CHUNK_DELTA` 裸片段），适配器按序拼接、完整消息快照只补尾不重复拼，长回复不会只剩一片。

   启动先打认到哪几项（site/enabled/cookie/bot_id 等，只报头名
   不回显值）；填了却报没认到 cookie 时，报错会说清
   是 paste 没拆出 cookie、还是填错段（要填 `capabilities.chat`，
   不是 image 段）、还是改错文件（改 `config.json` 不是
   `config.example.json`）。回复打出来就是这站当前能通；发完还会打响应状态和前 200 字脱敏摘要（`probe：HTTP 200，响应前200字（脱敏）：…`，不含 cookie），抽不到回复时靠它看站点到底回了什么。报错会写停在哪一步（没配置 /
   默认关 / 风控 / 过期 / 抽不到回复），遇风控或过期停下人工确认，
   不要连发重试。测完把 `enabled` 改回 `false` 并删掉 `paste.txt`，真要用再开，
   建议可牺牲小号、低频。

## 大脑切换与凭证管理（专属菜单）

API 也多份管理：`api.<name>.txt`（如 `api.zhipu.txt`、
`api.deepseek.txt`，备用 `api.zhipu.2.txt` 显示「官方 API · 智谱2」），
每份含 api_key/base_url/model 三项（任意顺序，key=value/JSON/裸 key），
已知平台（智谱/DeepSeek/Kimi/千问/OpenAI）只发 key 自动补
base_url+默认 model 并明说补了什么，缺项追问补发合并、超时取消，
扫描与 cookie 站并列进菜单切换，切换写回 config；状态只显示模型名
与 key 有无打码不露 key；`/上传API zhipu` 传 txt 或直接发三项文本自动命名，
删除二次确认。`.gitignore` 挡 `api*.txt`。

cURL一站一份：`paste.<site>.txt`（如 `paste.doubao.txt`），备用份
`paste.<site>.2.txt` 菜单显示「cookie · 豆包2」，`.3` 豆包3；扫描自动
生成菜单项。`session.<site>.local.json` / `state.<site>.local.json`
统一命名（旧 `doubao_session.local.json` 等自动迁移）。旧 `paste.txt`
兜底兼容、会提示改名。优先级：`--paste` 显式 > config 选中的
`paste_file` > `paste.<site>.txt` > `paste.txt`。文件名站点与cURL
认出的站点不一致直接报错防串站。`.gitignore` 挡 `paste*.txt` 与
`*.local.json`。

主人私信 `/大脑` 显示菜单（智能体 / 官方 API 智谱 / cookie 各站含
备用 / 纯本地），回复编号或 `/大脑 deepseek`、`/大脑 豆包2` 切换，
写回状态化 `config.json` 的 `brain`（只装状态不装凭证），
写失败不切换。`fallback_order` 扫描到新 paste/api 文件自动追加
同类末尾、文件删了自动清理残留、已排顺序不动。
群里指令生效但不显示菜单、结果私信确认，别人发安静吞掉（认账号
不认昵称）；群里 `/大脑` 只回五站状态表，`/大脑帮助` 出图片版总览
（各站过滤词/存文件步骤/智谱概览，无凭证群里可显示），
智谱、Kimi 单独文字子命令：`/大脑帮助 智谱` 出控制台链接与
base_url/model 可复制值，`/大脑帮助 Kimi` 出控制台命令（含手打 `allow pasting` 解除粘贴限制）。图片菜单复制规则：凡含链接/控制台命令/需复制指令示例，图片底部提示文字子命令（/菜单 文字、/订阅 文字等），无复制需求不加。大脑菜单、五站状态表与大脑帮助跟随
`/显示模式 菜单 图片` 出图片版（只发图不附文字、当前项高亮、
状态靠右、自动切换与兜底顺序入图，编号与文本版一致仍可回复
切换），渲染失败自动退文本。

凭证管理（主人私信）：`/上传Cookie <平台>` 没带平台追问，之后发任意
名 txt，或直接把 cURL/fetch/请求头/token 对文本发过来（API 同理
直接发三项文本），校验站点一致自动命名 `paste.<site>[.N].txt`、旧份备份，
不一致拒收。**上传默认关**：cURL 含 cookie，经私信传文件/文本凭证会过
聊天服务器，确认风险后在 config 把 `upload_enabled` 打开才可用，
仅主人私信。`/删除凭证` 白名单列文件选编号二次确认，删正在用的
自动切回智能体。`/凭证状态` 看每份更新时间与认出哪家，`/测大脑`
当前站一条 probe 限频。

自动切换（按需开，默认关）：主人私信 `/自动切换 开` 后，当前大脑
限流/过期/连续失败达阈值自动切兜底顺序下一家（默认智能体 > 智谱
API > DeepSeek > Kimi > 豆包 > 纯本地，`/自动切换 顺序 ...` 可调），
冷却结束自动切回首选；失败计数+最小驻留防抖，切换私信通知主人、
群里不刷屏，手动切换优先于自动。开关与顺序写回 config。

取 cookie：豆包 F12 过滤 `completion` 复制 cURL；DeepSeek 同样过滤
`completion`；Kimi 控制台 copy token 对；千问过滤 `completions`
（实验不可用）；元宝实验不可用。智谱 API：open.bigmodel.cn 控制台
右上角 API Key → 标准 API Key，config 填 api_key（只填本地不发
聊天）/ base_url / model 三项。细节发 `/大脑帮助` 看原样。

## 自测（全部离线，不联网、不登录任何站）

```bash
python3 providers/base.py --selftest
python3 providers/openai_compat.py --selftest
python3 providers/cookie_web.py --selftest
python3 providers/brain_menu.py --selftest
python3 providers/media.py --selftest
python3 providers/action_parse.py --selftest
python3 providers/ambient.py --selftest
python3 core/templates.py --selftest
```
