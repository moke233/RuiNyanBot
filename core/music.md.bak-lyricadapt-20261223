# 本地唱歌 + 编曲 + 音效/环境音（core/music）

本地音源唱歌、现编纯音乐编曲、音效/环境音合成、朗读/语音回的语音条投递。纯本地
（非智能体）模式拉下来装好引擎就能跑；智能体/半智能体模式在上面
现编歌词、扒谱还原、按上下文发挥，指令与菜单不变。

| 文件 | 功能 |
|---|---|
| `sing.py` | /唱歌 入口：校验、冷却/队列、等待提示、投递、工程/MIDI 按需发；`ai` 子命令接现编歌词+音符 |
| `local_sing.py` | 本地渲染：OpenUtau + 音源，6 套旋律风格、伴奏混音、存档、复用上一首人声 |
| `arrange.py` | /编曲：FluidSynth + SoundFont 现编纯音乐，6 套风格、可选主音色、MIDI 存档 |
| `desc_title.py` | 描述处理：摘修饰词调速度/情绪、标题凝练（共享模块） |
| `phoneme_map.py` | 跨语种近音映射：中↔日↔英逐音节映射、多音字词典、带歌词工程导出 |
| `sfx.py` | /音效 梗音效/8bit/警报/恐怖 + /环境音 雨声/海浪/篝火/深夜电台，纯标准库合成无素材 |
| `voice_cmd.py` | /说 原样朗读、/语音回 语音回复（TTS + 投递） |
| `voice_silk.py` | 任意音频 → QQ 语音条 silk（ffmpeg + pilk） |

依赖同仓 `core/generation_gate.py`（生成设置：谁能用/冷却/每日上限、
指定的人判定）。脚本 `BASE` 指仓库根，数据在 `data/`，兄弟脚本同在
`core/` 平铺互引。引擎目录按仓库位置推导，不依赖 `HOME`
（桥接 daemon 环境可能无 HOME，`expanduser` 会落错目录）。

## 目录放法与环境变量

音源/音色库本体不入仓（体积与授权），按下表放好或用环境变量指过去。
自检认文件不认来源：链接过期时手动下好放到指定目录即可，不必改代码。

```
engines/
  singing-prototype/        # SINGING_ENGINE_DIR（旧名 SING_ENGINE_DIR 兼容）
    ou/OpenUtau.Cli         # OpenUtau CLI
    ou/Singers/Chiaki/      # CHiAKi 音源（CLI 包内含）
    singers/qixuan/         # 绮萱 Qixuan（默认音源）
    singers/reika/          # 三色零歌（可选）
    singers/ayaka/          # 三色彩歌（可选）
  music-arrange/            # ARRANGE_ENGINE_DIR
    soundfonts/FluidR3_GM.sf2
    vendor/mido/            # pip install --target engines/music-arrange/vendor mido
  suno-skill/sunoai-cn-music/   # SUNO_SKILL_DIR（可选，Suno 档）
    scripts/music-client.mjs
vendor/pilk/                # pip install --target vendor pilk（仓库根执行）
data/
  phoneme/char_pinyin.json  # 跨语种映射字表（见下）
  sing_archive/ arrange_archive/   # 工程存档（运行时生成，0600）
  sing_queue.jsonl          # TG/DC 投递队列，各桥消费
```

| 环境变量 | 作用 | 默认 |
|---|---|---|
| `SINGING_ENGINE_DIR` | 唱歌引擎/音源目录 | `engines/singing-prototype/` |
| `ARRANGE_ENGINE_DIR` | 编曲引擎目录 | `engines/music-arrange/` |
| `ARRANGE_SOUNDFONT` | 指定 SoundFont 文件 | 引擎 `soundfonts/` 下第一个 .sf2/.sf3，再退系统路径 |
| `SUNO_SKILL_DIR` | Suno 引擎（指 `sunoai-cn-music/` 本身或含它的根目录） | `engines/suno-skill/sunoai-cn-music/` |
| `QQ_BRIDGE_CMD` | QQ 投递桥接 CLI（如 `adapters/qq/bridge.mjs`，.mjs/.js 自动用 node 跑；也可填可执行文件或带参数命令） | 未配 = 纯本地无桥接，QQ 投递如实失败记日志，不装成功 |
| `TTS_CMD` / `TTS_VOICE` | 朗读 TTS 命令 / 声线 ID（私有配置填，不入仓） | `tts` / 空（服务默认声线；注意有些服务 default 是男声，别默认串男声） |
| `QQ_DATA_DIR` | 数据目录 | `data/` |

系统依赖：`ffmpeg`/`ffprobe`（转码混音）、`fluidsynth`（编曲渲染，
也可放引擎 `bin/fluidsynth`）、Node（Suno 档与 .mjs 桥接时）。

## 音源/音色库获取与授权

- **绮萱 Qixuan v2.7.0（默认音源，DiffSinger 中/日/英）**：
  GitHub `yqzhishen/qixuan-diffsinger` releases 下
  `Qixuan_v2.7.0_DiffSinger_OpenUtau.zip`，解到
  `engines/singing-prototype/singers/qixuan/`。
  授权：声库**可商用、利润不计额度**（投稿/发行/广告收益均可），
  公开平台须在明显位置署名「绮萱」+「DiffSinger」并标注 AI 合成
  （脚本完成文案自动标「音源：绮萱 (DiffSinger)，AI合成」）；
  禁血腥暴力色情人身攻击、政治/宗教宣传、拿合成人声训练/蒸馏、
  改模型权重。人物形象图单独授权、**不可商用**，别拿来当封面。
  **声码器坑**：包内不带声码器，官方指定社区声码器
  `pc_nsf_hifigan_44.1k_hop512_128bin_2025.02` 权重是
  CC BY-NC-SA **非商用**，整条链商用不干净。干净链做法：把
  CHiAKi 自带声码器 `chiaki_vocoder_2026.12.2`（Apache-2.0，
  含权重）的 `dsvocoder/` 拷进绮萱目录，`dsconfig.yaml` 里
  `vocoder:` 改成 `chiaki_vocoder_2026.12.2`（参数同为
  44.1k/hop512/128bin，已实测中/日/英可渲）。这种改版只本地用、
  不要再分发。原默认浅律 Asaritsu 非商用已移除，点名浅律自动
  用当前默认音源；默认/回退音源在专属私聊 `/音源设置` 维护
  （`core/voice_settings.py` + `data/sing_config.json`，出厂默认
  绮萱、回退 CHiAKi，示例 `examples/sing_config.example.json`）：
  指定的人可看、只有主人能改，私聊自然语言改（「默认音源改成
  CHiAKi」「回退音源设为绮萱」）。默认可设非商用（没点名唱的歌
  索取音频/工程走回退），回退只能选可商用、设非商用拒绝不落盘；
  配置手填无效回退自动改用第一个可商用不随机。索取音频时给
  30 秒挑选可商用音源，超时按默认回退音源重渲；工程只改音源名
  不重渲。默认音源未装时脚本自动退已装可商用音源，不整首失败。
- **CHiAKi（可选音源，DiffSinger）**：OpenUtau-Chiaki CLI 包内含。
  GitHub `chiakich/OpenUtau-chiaki` releases 下
  `OpenUtau-Chiaki-cli-linux-x64.tar.gz`，解到
  `engines/singing-prototype/ou/`（解压加 `--no-same-owner`）。
  该 CLI 包只有 DiffSinger、缺 UTAU 渲染器 `libworldline.so`，
  从上游 OpenUtau（GitHub `openutau/OpenUtau`）linux-x64 包里抽
  这一个文件补进 `ou/`，三色家 UTAU 音源才渲得出。
  授权：免费，作品可商用/贩售/广告收益，**须标 credit
  `Vocal: CHiAKi (DiffSinger)`**（脚本完成文案自动带）；音源本身
  不可单独再分发/贩售，分享贴官方下载页；立绘不可用在周边。
  CHiAKi 多语言（中/日/英 phonemizer 按歌词语言自动选）。
- **三色零歌 / 三色彩歌（UTAU 中文 CVVC，可选）**：官网
  `harujpg.wixsite.com/sanshoku` 配布所下载，解到
  `engines/singing-prototype/singers/reika/`、`singers/ayaka/`。
  授权：**免费非商用**；作品公开时尽量在易确认处标音源名（脚本
  自动标）；音源文件不可无联系再分发/贩售；商业活动相关用途须
  事前联系作者；禁止改音源做新角色、政治/宗教/诽谤用途。
  三色家只有中文 phonemizer，日英歌词请用绮萱或 CHiAKi。
- **Fluid R3 GM SoundFont（编曲音色库）**：Debian/Ubuntu
  `apt install fluidsynth fluid-soundfont-gm` 后把
  `/usr/share/sounds/sf2/FluidR3_GM.sf2` 复制到引擎
  `soundfonts/`（或直接用系统路径/`ARRANGE_SOUNDFONT` 指过去）。
  授权 **MIT**（Frank Wen），可自由使用/复制/分发含商用渲染音频，
  副本保留版权声明。`mido`（写 MIDI）：
  `pip install --target engines/music-arrange/vendor mido`。
- **pilk（QQ 语音条 silk 编码）**：在仓库根执行
  `pip install --target vendor pilk`。`voice_silk.py` 启动自检：
  pilk/ffmpeg 缺失时输出 JSON 如实报错并指明装法，
  **不归因于「群里没开主动发言」**——语音条发不出先查本地依赖。
- **跨语种字表** `data/phoneme/char_pinyin.json`：格式
  `{"字": "无声调拼音", ...}`（参考实现 44440 字）。可用拼音库
  （如 pypinyin）批量生成，或由 Unihan `kMandarin` 转换；多音字
  靠 `phoneme_map.py` 内置 100 词常用多音词词典长词优先纠正，
  词典外取字表首读。字表缺失时 zh→ja 映射退化（覆盖率看
  `phoneme_map.py` 输出的 coverage），先补字表再用跨语种功能。

## 行为口径（已实装，改前先读）

### /唱歌

- 本地档**对所有人开放**，默认绮萱 Qixuan **纯干声**（不用伴奏）；
  可切 CHiAKi/三色零歌/三色彩歌（`/唱歌 CHiAKi 主题` 等）；6 套旋律风格（中国风小调/欢快儿歌/
  抒情慢歌/摇滚快歌/古风/流行副歌）按主题情绪自动选或指定，
  同风格内弧线/节奏/拖腔由种子组合，不套同一条旋律。
- 每人冷却 3 分钟（生成设置可配）、全局单渲、等待队列满 3 首
  婉拒；**指定的人不受冷却/队列限制**，internal（机器人主动唱）
  不受拦且插队首。长歌词不截断照唱；随意发挥约 20–40 秒完整一段。
- **带伴奏**是显式选项（`/唱歌 带伴奏 主题`）：编曲引擎按同风格/
  同调/同速出伴奏轨混音（1 小节前奏、人声压过伴奏），引擎缺失
  退回合成伴奏不让整首失败；不说带伴奏就是纯干声。
- **Suno 档**（参数带 `suno`）完整编曲，**只给指定的人**，
  普通人婉拒并引导本地档；凭证由 Suno 引擎自管、不入仓，
  引擎不在位如实报错。提交结果不明时不重提（防重复扣积分）。
- 无参进二级子菜单 + 10 分钟追问（追问状态由调度层按群+发送者
  存）；追问只回风格/音色/音源/「带伴奏」没给主题也直接随意
  发挥受理，不重发子菜单；真无参才进子菜单。直接 @ 喊唱歌
  随意发挥不追问（调度层口径）。
- 工程存档 `data/sing_archive/<job>/`（score.json/song.ustx/
  song.mid/song.mp3/meta.json）；`/唱歌 工程|MIDI` 按需发最近一首，
  发送文件名按实情命名（如 `锐喵MIDI_歌名.mid`），不挂 VOCALOID。
  跨语种映射工程 `/唱歌 工程 日语|中文` 本地生成近音版再发。

### 点唱已有歌 / 梗歌（旋律还原）

- 点唱已有歌曲：先找 **MIDI/UST/简谱扒原旋律**，用
  `sing.py ai --lyrics <词> --notes '[["字","E4","1/4"],...]'`
  传原旋律唱**标志性段落**（副歌一小段），不现编小调顶替、
  不拒绝原歌词。梗歌（如「鸡你太美」这类）同理：必须 `--notes`
  传原旋律唱标志段落，不许套风格模板旋律只换歌词。
- 找不到谱：凭记忆还原并**在等待提示里明说**；没真传 notes
  不许写「凭记忆还原」；实在还原不了，明说这是模板旋律整活版，
  不冒充原曲。找谱与措辞在调度/AI 层，脚本只认 notes 是否真传。
- 渠道现状如实标注：MIDI/UST/简谱扒谱靠上层（智能体/人工）找谱
  后传 notes，纯本地不自动找谱；凭记忆还原是智能体能力；
  用户发音频转写扒谱**未内置、未实测**，不要声称能用。

### 追加版本复用上一首

- 上一首干声、追加「带伴奏版」且没给新主题：复用存档人声轨
  直接叠伴奏，不重编词曲、不重渲人声、不重发歌词。
- 上一首带伴奏、追加「纯干声版」：直接发存档人声轨。
- 同配置重唱（两次都带/都不带伴奏）或带新主题：全新生成。
- 上一首是 Suno 版/没唱过/存档被清（无存档人声）：明说
  「没有可复用的存档人声，这首全新生成」，不假装同一首。
- 用户说「不复用/重新唱/刚才没还原」等纠正：强制全新生成
  （`_no_reuse` 判定），优先于复用判定，不要只传带伴奏触发复用。
- 提示条数：新歌三条（等待提示带歌词、完成提示带歌名/音源、
  语音条）；复用版两条（等待提示已带歌名/版本说明 + 语音条，
  不再发完成提示）。没开主动发言的被动回复群同样补完成提示，
  与能主动发言群对齐（被动回复名额够用）。
- 等待提示超时说明只加「不确定能主动发言的 QQ 群」，文案
  「要是等太久还没发出来，就是回复窗口过了，再 @ 我一下就行」，
  不写「超过一小时」吓人；能主动发言的群/私聊/TG/DC 不加。

### 人名/术语展示与发音分离

- 人名/昵称/游戏术语在歌词、标题、回复里**展示原样**（多人、
  直接打字不 @ 也认，不翻译、不音译改名），只在演唱发音层
  映射近音：`--pron-map '{"taro":"たろう","小明":"しゃおみん"}'`
  显式映射优先，没给的按语种自动兜底；`--display-lyrics` 传
  展示版歌词（与 `--notes` 同用时 notes 里写发音）。存档保留
  原名版歌词 + render 版。
- 歌词里的人名按触发者给的名字原样进主题，不预置任何真人
  专属歌词模板。主题词先核对是不是成员昵称：像食物/物品的词
  也可能是群友昵称，是人就把歌词核心落在人身上，字面意象只
  点缀（调度/AI 层口径）。
- 主题核心事件在歌词里写明谁对谁做了什么、主客不含糊；游戏
  术语用目标语言官方表记，不直译拼读；没明说的头衔不擅自升格。
- 日语歌词必须**纯假名**（汉字+假名混写会 phoneme_errors）；
  助词按读音唱：は→わ、へ→え、を→お，展示仍写原字，词内は
  （はくしゅ/のはしゃ）与笑声あはは不误改；外来小假名
  てぃ/でぃ 唱不出，渲染层兜底换 てい/でい，展示不动。
- 跨语种映射走**明确本地参数**（纯本地没有「直接跟我说」）：
  `/唱歌 主题 日语音源|中文音源`、`/唱歌 工程 日语|中文`，
  本地解析不走 AI；正常唱歌默认口径不变，映射只特殊需求。
  近音不是原音，口音限制如实说明（见 `phoneme_map.py` 头注）。

### /编曲

- FluidSynth + MIDI 现编纯音乐，6 套风格（中国风/抒情/摇滚/
  电子/爵士/8bit），可选主音色（钢琴/弦乐/吉他/合成器），
  按主题情绪自动选风格，种子=主题+风格哈希可复现，约 30–60 秒。
- 冷却 3 分钟、独立单渲队列（等待满 3 首婉拒）不堵唱歌，
  指定的人不受限；无参子菜单+追问、只回风格/音色没主题也
  随意发挥；`/编曲 MIDI` 按需发最近一首存档。
- 描述不是主题时 `desc_title.py` 本地规则处理：摘情绪/速度
  修饰词调 BPM/风格倾向（修饰词不进标题），剩余描述凝练成
  标题（明确主题/歌名原样保留、没主题《即兴小曲》）。标题
  不盲截字数：完整短分句整句用、太长只在自然边界凝练，
  拉丁/日文人名原样不截一半；纯歌词（没给主题）从整首歌词
  找反复出现的副歌/钩子句当标题，不拿首句截字凑怪名。

### /说、/语音回

- `/说 <文字>`（`/说话` 别名）原样朗读，限 100 字、每人冷却
  60 秒（owner/指定的人不受限），对所有人开放；无参进追问。
- `/语音回 <问题>` 等同 @ 提问但语音回复，桥接层在发送路径
  拦截转语音条；自然说「用语音回我」也触发（调度层）。
- 朗读按要读文本的实际语言发音（中文读中文），判不出才用
  频道语言兜底；回复语言按对方语言，明确要求某语言优先。
- 投递：QQ 群语音条/私聊语音（走 `QQ_BRIDGE_CMD`，主动发言
  未确认时被动回复原消息降级）；TG/DC 写 `data/sing_queue.jsonl`
  各桥消费。投递不重不丢：状态不确定先核查是否送达，确认
  没送达才重发。

## /音效 与 /环境音（本地轻量，纯合成无素材）

- `/音效 <名字>`：跳跃/金币/升级/失败/激光（8bit）、叮/心跳/
  爆炸/警报/恐怖/滑哨/敲门，可「随机」；无参子菜单+10分钟追问
  直接回名字。纯标准库合成（22050Hz 单声道），有 ffmpeg 转
  mp3、没有发 wav；不依赖唱歌/编曲引擎，纯本地模式拉下来
  就能跑。
- `/环境音 <名字> [秒数]`：雨声/雷雨/海浪/篝火/溪流/森林/
  虫鸣/风声/深夜电台（lofi 和弦垫+黑胶噼啪），默认 30 秒、
  可带 10-60 秒，全部噪声整形/振荡器合成、无音频素材。
  种子=名字+请求者+时间，同名每次略有不同。
- 所有人可用，每人冷却 30 秒（指定的人不受限），独立单渲
  队列等待满 3 个婉拒，不堵唱歌/编曲；60 秒环境音合成约
  3-5 秒 CPU（异步 worker，不堵秒回通道）。
- 四语别名等价：简体 `/音效` `/环境音`、繁体 `/音效` `/環境音`、
  日文 `/効果音` `/環境音`（Discord）、英文 `/sfx` `/ambience`
  （Telegram 原生命令）；参数名四语都认（跳跃/ジャンプ/jump、
  雨声/雨/rain 等），菜单示例原样可触发。

## 菜单口径

- 一级菜单只放简洁行 `/唱歌编曲`，二级子菜单再详细介绍
  （风格/音源/带伴奏/工程/跨语种参数、冷却与限额）；
  `/唱歌编曲` 是真指令（无参子菜单+追问，带参按线索转发
  唱歌/编曲）。
- 四语别名等价：简体 `/唱歌` `/编曲`、繁体 `/唱歌` `/編曲`、
  日文 `/歌う` `/編曲`（Discord）、英文 `/sing` `/arrange`
  （Telegram 原生命令）；别名语言不能冒充对方语言，回复语言
  按对方语言判定。
- 子菜单写清：斜杠指令模板填词快（参数明确、本地解析），
  直接 @ 自由发挥更对梗图/上下文（智能体模式）；纯本地模式
  没有 @ 自由发挥，跨语种等特殊需求走明确参数。
- 慢任务先发等待提示（唱歌等待提示带歌词），好了另发；
  生成设置限额（谁能用/冷却/每日上限）在子菜单如实写，
  指定的人默认不受限这条不占菜单长度。

## 自检（离线，不真渲长歌）

```bash
python3 -m py_compile core/sing.py core/arrange.py core/local_sing.py \
  core/desc_title.py core/phoneme_map.py core/voice_cmd.py core/voice_silk.py
python3 core/sing.py --help
python3 core/sing.py cmd --ctx '{}' --arg ''        # 无参子菜单文案+prompt_cmd
python3 core/arrange.py cmd --ctx '{}' --arg ''     # 无参子菜单文案+prompt_cmd
python3 core/sfx.py sfx --ctx '{}' --arg ''         # 音效子菜单文案+prompt_cmd
python3 core/sfx.py render --arg 'sfx 跳跃' --out /tmp/sfx-test      # 直渲验证
python3 core/sfx.py render --arg 'ambient 雨声 10' --out /tmp/sfx-test
python3 core/voice_cmd.py say --ctx '{}' --arg ''   # 追问文案
python3 core/phoneme_map.py --lyrics '银行行长去长城' --from zh --to ja
python3 core/voice_silk.py in.mp3 out.silk          # pilk 缺失应 JSON 报错指明装法
```

缺什么如实报什么：引擎/音源/音色库/mido/pilk/TTS/桥接缺失都有
明确报错与装法，不装成功、不归因主动发言。状态/存档路径可用
`QQ_DATA_DIR`、`SING_STATE_PATH`、`ARRANGE_STATE_PATH` 等环境
变量指到临时目录做隔离测试，别污染正式 `data/`。
