#!/usr/bin/env python3
"""唱歌: 本地音源档(2026-12-22 项目口径对所有人开放) + Suno 档(指定的人)。

本地档 local_sing.py: OpenUtau+本地音源(默认/回退在专属 /音源设置, 出厂绮萱/CHiAKi),
确定性编曲+简单伴奏, 工程 .ustx/MIDI 存档按需发(/唱歌 工程|MIDI)。
Suno 档: 参数带 suno 才走 sunoai.cn 协议(积分有限, 只对指定的人,
普通人婉拒并引导本地档)。AI 路径现编: sing.py ai --ctx --lyrics --notes。
dispatch 同步调用只校验/入队立刻回「在唱了」; 全局同时只渲 1 首,
后面排队(等待队列满 3 首婉拒, internal 怼人唱不被婉拒且插队首),
每人冷却 3 分钟(生成设置 sing, 指定的人不受限)。
投递: QQ 群 send-group-voice / 私聊 send-owner-voice;
TG/DC 写 data/sing_queue.jsonl 各桥消费。Suno 凭证由引擎自管不读不打印。
仓库版路径: BASE=仓库根, 数据在 data/; QQ 投递走环境变量
QQ_BRIDGE_CMD 指向桥接 CLI(纯本地没配桥接时如实失败); Suno 引擎
SUNO_SKILL_DIR 或 engines/suno-skill/。详见 core/music.md。
"""
import argparse, fcntl, hashlib, json, os, re, subprocess, sys, time, urllib.request, uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root
_CORE_DIR = os.path.dirname(os.path.abspath(__file__))
if _CORE_DIR not in sys.path:
    sys.path.insert(0, _CORE_DIR)  # 兄弟脚本同在 core/
DATA = os.environ.get("QQ_DATA_DIR") or os.path.join(BASE, "data")
STATE_PATH = os.environ.get("SING_STATE_PATH") or os.path.join(DATA, "sing_state.json")
QUEUE_PATH = os.environ.get("SING_QUEUE_PATH") or os.path.join(DATA, "sing_queue.jsonl")
JOBS_DIR = os.path.join(DATA, "sing_jobs")
VOICE_DIR = os.path.join(DATA, "voice")
# Suno 档引擎(可选, 只给指定的人): 环境变量 SUNO_SKILL_DIR 优先
# (可指 sunoai-cn-music 目录本身, 或含它的 skill 根目录), 默认
# engines/suno-skill/sunoai-cn-music。凭证由该引擎自管, 不入仓;
# 引擎不在位时如实报错, 不装成功。引擎目录按仓库位置推导, 不依赖 HOME。
def _suno_music_dir():
    env = os.environ.get("SUNO_SKILL_DIR")
    if env:
        if os.path.exists(os.path.join(env, "scripts", "music-client.mjs")):
            return env
        sub = os.path.join(env, "sunoai-cn-music")
        if os.path.exists(os.path.join(sub, "scripts", "music-client.mjs")):
            return sub
        return env
    return os.path.join(BASE, "engines", "suno-skill", "sunoai-cn-music")

MUSIC_DIR = _suno_music_dir()
MUSIC_CLIENT = os.path.join(MUSIC_DIR, "scripts", "music-client.mjs")
TZ = ZoneInfo("Asia/Shanghai")
COOLDOWN_SECS = 180
DAILY_LIMIT = 3
GROUP_STALE_SECS = 900

TEXTS = {
    "zh": {
        "usage": ("想听我唱什么？直接回我就行（10分钟内有效）：\n"
                  "· 回主题，比如「怼人」「生日快乐」\n"
                  "· 回歌名，比如「东风破」，我用原旋律唱标志性段落\n"
                  "· 回「歌词:xxx」唱你给的词\n"
                  "· 可带风格：中国风/儿歌/抒情/摇滚/古风/流行，比如「古风 江南」\n"
                  "· 可换音源：绮萱/CHiAKi/三色零歌/三色彩歌，不写默认{default_voice}\n"
                  "· 想带伴奏就说「带伴奏」，比如「带伴奏 古风 江南」\n"
                  "唱完想要工程发 /唱歌 工程，要 MIDI 发 /唱歌 MIDI，要音频文件发 /唱歌 音频（带伴奏的会问你要干声/伴奏/混音）\n"
                  "· 跨语种映射（特殊需求）加明确参数：比如「生日快乐 日语音源」「歌词:xxx 中文音源」；唱完拿映射工程发 /唱歌 工程 日语（或中文）\n"
                  "直接 @我喊唱歌也行，那我就随意发挥啦"),
        "denied": "Suno 完整编曲版暂时只给指定的人点哦，本地音源版所有人都能点，直接 /唱歌 主题 就行。",
        "accepted": "🎤 在唱了，稍等一下，好了发语音条~\n歌词：{lyrics}",
        "cooldown": "刚唱过啦，嗓子歇会儿，{mins}分钟后再喊我唱。",
        "daily": "今天已经唱满3次啦，明天再来点歌吧。",
        "busy": "前面排了3首啦，嗓子排不过来，稍等几分钟再点。",
        "queued": "🎤 排上了，前面还有{pos}首，唱完发语音条~\n歌词：{lyrics}",
        "done": "🎵《{title}》唱好啦",
        "voice_fail": "🎵《{title}》唱好了，但语音条没发出去（多半是群里没开机器人主动发言）。歌词：{lyrics}",
        "fail": "这首没唱成，生成出错了，稍后再试。",
        "credits": "唱歌的积分不够了，找主人处理一下再唱。",
        "auth": "唱歌的授权过期了，找主人重新授权一下再唱。",
        "unknown": "提交结果没确认下来，怕重复扣积分就不重发了，稍后再点一次。",
        "sensitive": "歌词被审核拦了，换了说法也没过，换个主题试试。",
    },
    "zh-tw": {
        "usage": ("想聽我唱什麼？直接回我就行（10分鐘內有效）：\n"
                  "· 回主題，比如「生日快樂」\n"
                  "· 回歌名，我用原旋律唱標誌性段落\n"
                  "· 回「歌詞:xxx」唱你給的詞\n"
                  "· 可帶風格：中國風/兒歌/抒情/搖滾/古風/流行\n"
                  "· 可換音源：綺萱/CHiAKi/三色零歌/三色彩歌，不寫預設{default_voice}\n"
                  "· 想帶伴奏就說「帶伴奏」，比如「帶伴奏 古風 江南」\n"
                  "唱完想要工程發 /唱歌 工程，要 MIDI 發 /唱歌 MIDI，要音頻檔案發 /唱歌 音頻（帶伴奏的會問你要乾聲/伴奏/混音）\n"
                  "· 跨語種映射（特殊需求）加明確參數：比如「生日快樂 日語音源」「歌詞:xxx 中文音源」；唱完拿映射工程發 /唱歌 工程 日語（或中文）\n"
                  "直接 @我喊唱歌也行，那我就隨意發揮啦"),
        "denied": "Suno 完整編曲版暫時只給指定的人點哦，本地音源版所有人都能點，直接 /唱歌 主題 就行。",
        "accepted": "🎤 在唱了，稍等一下，好了發語音條~\n歌詞：{lyrics}",
        "cooldown": "剛唱過啦，嗓子歇會兒，{mins}分鐘後再喊我唱。",
        "daily": "今天已經唱滿3次啦，明天再來點歌吧。",
        "busy": "前面排了3首啦，稍等幾分鐘再點。",
        "queued": "🎤 排上了，前面還有{pos}首，唱完發語音條~\n歌詞：{lyrics}",
        "done": "🎵《{title}》唱好啦",
        "voice_fail": "🎵《{title}》唱好了，但語音條沒發出去（多半是群裡沒開機器人主動發言）。歌詞：{lyrics}",
        "fail": "這首沒唱成，生成出錯了，稍後再試。",
        "credits": "唱歌的積分不夠了，找主人處理一下再唱。",
        "auth": "唱歌的授權過期了，找主人重新授權一下再唱。",
        "unknown": "提交結果沒確認下來，怕重複扣積分就不重發了，稍後再點一次。",
        "sensitive": "歌詞被審核攔了，換了說法也沒過，換個主題試試。",
    },
    "ja": {
        "usage": ("何を歌ってほしい？そのまま返信してね（10分以内有効）：\n"
                  "· テーマを送ってね、例「誕生日」\n"
                  "· 曲名を送ってくれたら原曲のメロディでサビを歌うよ\n"
                  "· 「歌詞:〜」で送ってくれた歌詞でも歌えるよ\n"
                  "· スタイル指定可：中国風/童謡/バラード/ロック/古風/ポップ\n"
                  "· 音源切替可：绮萱Qixuan/CHiAKi/三色零歌/三色彩歌、書かなければ{default_voice}\n"
                  "· 伴奏付きがよければ「伴奏付き」って言ってね、例「伴奏付き 古風」\n"
                  "プロジェクトは /歌う 工程、MIDIは /歌う MIDI、音声ファイルは /歌う 音声ファイル（伴奏付きはボーカル/伴奏/ミックスを聞くよ）\n"
                  "· クロス言語（特殊）は明示パラメータで：例「誕生日 中国語音源」「歌詞:〜 日本語音源」；出力は /歌う 工程 中国語（日本語も可）\n"
                  "そのまま@して頼んでもOK、そのときは自由に歌うよ"),
        "denied": "Suno版は指定の人だけだよ。ローカル音源版はみんなリクエストできるから /歌う テーマ でどうぞ。",
        "accepted": "🎤 歌ってるよ、少し待ってね。できたらボイスで送る~\n歌詞：{lyrics}",
        "cooldown": "さっき歌ったばかり、喉を休ませて。{mins}分後にまた呼んでね。",
        "daily": "今日はもう3回歌ったよ、明日またリクエストしてね。",
        "busy": "3曲並んでるから少し待ってね。",
        "queued": "🎤 並んだよ、前に{pos}曲。できたらボイスで送る~\n歌詞：{lyrics}",
        "done": "🎵《{title}》歌えたよ",
        "voice_fail": "🎵《{title}》歌えたけどボイスが送れなかった。歌詞：{lyrics}",
        "fail": "この曲は歌えなかった、生成でエラーみたい。後でまた試してね。",
        "credits": "歌うためのポイントが足りないみたい、管理人さんに相談してね。",
        "auth": "歌うための認証が切れてるみたい、管理人さんに再認証をお願いしてね。",
        "unknown": "送信結果が確認できなかった。二重にポイントを引かれないよう再送はしないよ、後でもう一度どうぞ。",
        "sensitive": "歌詞が審査で止められちゃった、言い換えてもダメだった。テーマを変えてみて。",
    },
    "en": {
        "usage": ("What should I sing? Just reply (valid for 10 min):\n"
                  "· A theme, e.g. \"birthday\"\n"
                  "· A song title — I'll sing the signature part with the original melody\n"
                  "· \"lyrics:xxx\" and I'll sing your words\n"
                  "· Optional style: chinese/kids/ballad/rock/gufeng/pop\n"
                  "· Optional voicebank: Qixuan/CHiAKi/Reika/Ayaka — omit for {default_voice}\n"
                  "· Want accompaniment? Say \"with accompaniment\", e.g. \"with accompaniment gufeng\"\n"
                  "Project file: /sing project, MIDI: /sing midi, audio file: /sing audio (with accompaniment I will ask vocal/instrumental/mix)\n"
                  "· Cross-language (special): add an explicit tag, e.g. \"birthday japanese voicebank\", \"lyrics:xxx chinese voicebank\"; mapped project: /sing project japanese (or chinese)\n"
                  "Or just @ me and ask — then I'll improvise freely"),
        "denied": "The Suno full-arrangement version is for designated people only; the local voicebank version is open to everyone — just /sing <theme>.",
        "accepted": "🎤 Singing now, hang on — voice message when it's ready~\nLyrics: {lyrics}",
        "cooldown": "Just sang one, let my throat rest. Try again in {mins} min.",
        "daily": "That's 3 songs today already — request again tomorrow.",
        "busy": "Three songs already queued — try again in a few minutes.",
        "queued": "🎤 Queued, {pos} song(s) ahead. Voice message when ready~\nLyrics: {lyrics}",
        "done": "🎵 \"{title}\" is ready",
        "voice_fail": "🎵 \"{title}\" is done but the voice message couldn't be sent. Lyrics: {lyrics}",
        "fail": "That one didn't work out — generation error. Try later.",
        "credits": "Not enough singing credits — ask the owner to top up.",
        "auth": "The singing authorization expired — ask the owner to re-authorize.",
        "unknown": "Submission result unconfirmed; not resending to avoid double-charging. Try again later.",
        "sensitive": "Lyrics were blocked by review even after rewording; try another theme.",
    },
}

def lang_of(ctx):
    # 按对方语言: owner在Discord例外日文; TG原生命令名被迫英文不算英文证据
    if ctx.get("is_owner") and str(ctx.get("platform") or "").lower() == "dc":
        return "ja"
    trigger = ctx.get("trigger_lang")
    if trigger in ("zh", "zh-tw", "ja"):
        return trigger
    if str(ctx.get("platform") or "").lower() == "tg":
        lang = ctx.get("menu_lang") or "zh"
        return lang if lang in TEXTS else "zh"
    if trigger == "en":
        return "en"
    lang = ctx.get("menu_lang") or trigger or "zh"
    return lang if lang in TEXTS else "zh"

# 慢任务超时说明(2026-12-22 项目口径): 只对不确定能主动发言的 QQ 群
# (proactive=no/unknown) 的等待提示加——被动回复窗口 60 分钟, 生成
# 太久结果可能发不出, 先说清超过一小时没出来就重新 @。能主动发言的
# 群、私聊、TG/DC 不加。唱歌/编曲共用同一句, 桥接层其它慢任务
# (生图/生视频等)也应同步同一句。
WAIT_TIMEOUT_NOTES = {
    "zh": "要是等太久还没发出来，就是回复窗口过了，再 @ 我一下就行。",
    "zh-tw": "要是等太久還沒發出來，就是回覆窗口過了，再 @ 我一下就行。",
    "ja": "しばらく待っても出てこなかったら返信期限切れだから、もう一度@してね。",
    "en": "If it takes too long and nothing shows up, the reply window has closed — just @ me again.",
}

def wait_timeout_note(ctx, lang, group_kind=None):
    """不确定能主动发言的 QQ 群返回超时说明, 其余返回空串。"""
    if str(ctx.get("platform") or "qq").lower() != "qq":
        return ""
    kind = group_kind or ctx.get("group_kind") or ""
    if kind == "c2c" or str(ctx.get("group_key") or "").startswith("c2c:"):
        return ""
    if (ctx.get("proactive") or "unknown") == "ok":
        return ""
    return WAIT_TIMEOUT_NOTES.get(lang, WAIT_TIMEOUT_NOTES["zh"])

def with_wait_timeout_note(text, ctx, lang, group_kind=None):
    note = wait_timeout_note(ctx, lang, group_kind)
    if not note or note in text:
        return text
    return f"{text}\n{note}"

def today():
    return (datetime.now(TZ) - timedelta(hours=4)).strftime("%Y-%m-%d")

def with_state(fn):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    fd = os.open(STATE_PATH + ".lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            state = json.load(open(STATE_PATH, encoding="utf-8"))
        except Exception:
            state = {}
        result = fn(state)
        tmp = f"{STATE_PATH}.tmp.{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False)
        os.chmod(tmp, 0o600)
        os.replace(tmp, STATE_PATH)
        return result
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)

# ---------------- 歌词/风格 ----------------
STYLE_RULES = [
    (r"摇滚|搖滾|rock", "萌系少女摇滚 带电吉他伴奏 短歌"),
    (r"说唱|rap|嘻哈", "可爱少女说唱 轻快节拍 短歌"),
    (r"古风|古風", "古风少女清唱 笛子轻伴奏 短歌"),
    (r"抒情|抒情版|ballad", "温柔抒情钢琴伴奏 少女声 短歌"),
    (r"儿歌|兒歌", "童趣儿歌 少女声 轻快伴奏 短歌"),
    (r"带伴奏|帶伴奏|有伴奏|伴奏版|伴奏付き|with accompaniment", "萌系二次元少女流行歌 带轻快伴奏 短歌"),
    (r"ロック", "萌系少女摇滚 带电吉他伴奏 短歌"),
]
DEFAULT_STYLE = "萌系二次元少女清唱 a cappella 无伴奏 短歌"

# ---------------- 跨语种明确本地参数 (2026-12-22 项目口径) ----------------
# 纯本地模式没有「直接跟我说」: 斜杠参数里带明确音源语种词就本地
# 解析 target_lang 走近音映射, 不进 AI 队列; 智能体模式 @ 自由发挥
# 仍可自然语言提。正常唱歌不带这类词=不映射, 默认口径不变。
CROSS_LANG_RULES = [
    ("ja", r"(?:用|換|换)?\s*(?:日语音源|日語音源|日文音源|日本語の音源|"
           r"日本語音源|japanese voicebank|ja voicebank|假名工程|"
           r"仮名プロジェクト|kana project|用日语唱|用日語唱|日本語で歌)"
           r"\s*(?:版|唱)?"),
    ("zh", r"(?:用|換|换)?\s*(?:中文音源|中国語音源|中國語音源|汉语音源|"
           r"漢語音源|chinese voicebank|zh voicebank|拼音工程|"
           r"pinyin project|用中文唱|中国語で歌)\s*(?:版|唱)?"),
    ("en", r"(?:用|換|换)?\s*(?:英文音源|英语音源|英語音源|"
           r"english voicebank|en voicebank)\s*(?:版|唱)?"),
]
_ARCHIVE_LANG_WORDS = [
    ("ja", r"日语|日語|日文|日本語|假名|仮名|kana|japanese|ja"),
    ("zh", r"中文|中国語|中國語|汉语|漢語|拼音|pinyin|chinese|zh"),
    ("en", r"英文|英语|英語|english|en"),
]
CROSS_LANG_NOTES = {
    "zh": {"ja": "（日语音源近音映射，口音会带一点日语味）",
           "zh": "（中文音源近音映射）", "en": "（英文音源近音映射）"},
    "zh-tw": {"ja": "（日語音源近音映射，口音會帶一點日語味）",
              "zh": "（中文音源近音映射）", "en": "（英文音源近音映射）"},
    "ja": {"ja": "（日本語音源・近音マッピング）",
           "zh": "（中国語音源・近音マッピング）",
           "en": "（英語音源・近音マッピング）"},
    "en": {"ja": "(Japanese voicebank, near-sound mapping)",
           "zh": "(Chinese voicebank, near-sound mapping)",
           "en": "(English voicebank, near-sound mapping)"},
}

def parse_cross_lang(arg):
    """摘明确跨语种参数, 返回 (target_lang|None, 剩余参数)。"""
    arg = arg or ""
    for target, pat in CROSS_LANG_RULES:
        m = re.search(pat, arg, re.I)
        if m:
            rest = (arg[:m.start()] + " " + arg[m.end():]).strip(" ，,、")
            return target, re.sub(r"\s+", " ", rest)
    return None, arg

def parse_archive_arg(arg):
    """工程/MIDI 导出参数: (kind, target_lang|None) 或 None。
    认 工程|プロジェクト|project|ustx|midi|mid, 可带语种词任意序:
    工程 日语 / 日语工程 / 工程 ja / midi 中文 / 工程 日本語。"""
    a = (arg or "").strip()
    m = re.search(r"工程|プロジェクト|project|ustx|midi|mid", a, re.I)
    if not m:
        return None
    kind = "midi" if m.group(0).lower() in ("midi", "mid") else "ustx"
    rest = (a[:m.start()] + " " + a[m.end():]).strip()
    rest = re.sub(r"^(?:发|發|send)\s*", "", rest, flags=re.I).strip()
    if not rest:
        return kind, None
    for target, pat in _ARCHIVE_LANG_WORDS:
        if re.fullmatch(pat, rest, re.I):
            return kind, target
    return None


# ---------------- 音频文件索取 (2026-12-23 主人定) ----------------
# 默认发语音条; 索取音频走工程/MIDI 那套: /唱歌 音频 [干声|伴奏|混音]。
# 带伴奏没说形态就追问三选一(prompt_cmd 带空格, 各桥拼回
# /唱歌 音频 <答案>); 没伴奏不追问直接发干声。旧存档浅律非商用索取音频
# 自动回退 CHiAKi 重渲并提示(伴奏轨无音源问题不回退)。
_AUDIO_WORDS = r"音频文件|音頻檔案|音频|音頻|原音频|音声ファイル|オーディオ|mp3|wav|audio"
_AUDIO_FORMS = [
    ("vocal", r"干声|乾聲|纯人声|純人聲|人声|人聲|ボーカル|vocal|dry"),
    ("accompaniment", r"伴奏轨|伴奏軌|伴奏|カラオケ|instrumental|accompaniment"),
    ("mix", r"混音|完整版|成品|ミックス|mix|full"),
]

def parse_audio_request(arg):
    """音频索取: 返回 (form, picked_voice, pick_invalid) 或 False。
    picked_voice=索取时挑的回退音源(可商用才有效, 挑了非商用标
    pick_invalid 后按配置/第一个可商用走, 不随机)。"""
    a = (arg or "").strip()
    if not re.search(_AUDIO_WORDS, a, re.I):
        return False
    rest = re.sub(_AUDIO_WORDS, " ", a, flags=re.I)
    import local_sing
    picked, invalid = None, False
    for key, v in local_sing.VOICES.items():
        m = re.search(r"(?:用|换)?\s*(?:" + v["aliases"] + r")\s*(?:音源|唱|版)?",
                      rest, re.I)
        if m:
            picked, invalid = key, not v.get("commercial")
            rest = (rest[:m.start()] + " " + rest[m.end():])
            break
    if picked is None and re.search(r"浅律|淺律|asaritsu", rest, re.I):
        picked, invalid = "asaritsu", True
        rest = re.sub(r"(?:用|换)?\s*(?:浅律|淺律|asaritsu)\s*(?:音源|唱|版)?",
                      " ", rest, flags=re.I)
    rest = re.sub(r"^(?:发|發|给我|給我|要|send)\s*", "", rest.strip(), flags=re.I)
    rest = rest.strip(" ，,、的了啊呀吧版个来再")
    if not rest:
        return None, picked, invalid
    for form, pat in _AUDIO_FORMS:
        if re.fullmatch(pat, rest, re.I):
            return form, picked, invalid
    return False

def parse_audio_arg(arg):
    """音频索取参数: 返回 form(vocal/accompaniment/mix/None=没说形态)
    或 False(不是音频索取)。认 音频 [形态] / [形态] 音频 / 音频文件。"""
    a = (arg or "").strip()
    if not re.search(_AUDIO_WORDS, a, re.I):
        return False
    rest = re.sub(_AUDIO_WORDS, " ", a, flags=re.I)
    rest = re.sub(r"^(?:发|發|给我|給我|要|send)\s*", "", rest.strip(), flags=re.I)
    rest = rest.strip(" ，,、的了啊呀吧版个来再")
    if not rest:
        return None
    for form, pat in _AUDIO_FORMS:
        if re.fullmatch(pat, rest, re.I):
            return form
    return False

AUDIO_TEXTS = {
    "zh": {"ask": "这首带伴奏，要哪种音频？直接回我就行：干声 / 伴奏 / 混音（10分钟内有效）",
           "fallback": "这首歌的音源是非商用的，索取音频我换可商用音源 {voice} 重渲，稍等一下，好了发文件~",
           "fallback_done": "（原音源非商用，已换可商用音源 {voice} 重渲）",
           "pick": "这首歌的音源是非商用的，索取音频要换可商用音源重渲。{secs}秒内回我音源名挑选（{options}），不回就按配置用 {config_voice}。",
           "pick_invalid": "你挑的那个音源非商用/不可用，不能拿来回退，我按可商用的 {voice} 走了。\n",
           "config_invalid": "配置里写的回退音源非商用/不可用，我改用可商用的 {voice}。\n",
           "vocal": "干声", "accompaniment": "伴奏", "mix": "混音",
           "no_acc": "这首没带伴奏，只有干声，先发干声给你。"},
    "zh-tw": {"ask": "這首帶伴奏，要哪種音頻？直接回我就行：乾聲 / 伴奏 / 混音（10分鐘內有效）",
              "fallback": "這首歌的音源是非商用的，索取音頻我換可商用音源 {voice} 重渲，稍等一下，好了發檔案~",
              "fallback_done": "（原音源非商用，已換可商用音源 {voice} 重渲）",
              "pick": "這首歌的音源是非商用的，索取音頻要換可商用音源重渲。{secs}秒內回我音源名挑選（{options}），不回就按配置用 {config_voice}。",
              "pick_invalid": "你挑的那個音源非商用/不可用，我按可商用的 {voice} 走了。\n",
              "config_invalid": "配置裡的回退音源非商用/不可用，我改用可商用的 {voice}。\n",
              "vocal": "乾聲", "accompaniment": "伴奏", "mix": "混音",
              "no_acc": "這首沒帶伴奏，只有乾聲，先發乾聲給你。"},
    "ja": {"ask": "伴奏付きの曲だよ。どの音声ファイルがいい？そのまま返信してね：ボーカル / 伴奏 / ミックス（10分以内有効）",
           "fallback": "この曲の音源は非商用だから、音声ファイルは商用可の {voice} で歌い直してるよ。できたらファイルで送るね~",
           "fallback_done": "（原音源は非商用なので商用可の {voice} で歌い直したよ）",
           "pick": "この曲の音源は非商用だから商用可の音源で歌い直すよ。{secs}秒以内に音源名を返信して選んでね（{options}）。返信がなければ設定の {config_voice} でいくよ。",
           "pick_invalid": "選んだ音源は非商用/使えないから、商用可の {voice} でいくね。\n",
           "config_invalid": "設定のフォールバック音源は非商用/使えないから、商用可の {voice} に変えたよ。\n",
           "vocal": "ボーカル", "accompaniment": "伴奏", "mix": "ミックス",
           "no_acc": "伴奏なしの曲だからボーカルだけ送るね。"},
    "en": {"ask": "That song has accompaniment — which audio do you want? Just reply: vocal / instrumental / mix (valid 10 min)",
           "fallback": "This song used a non-commercial voicebank, so I am re-rendering the audio with commercial-use {voice}. File coming when ready~",
           "fallback_done": "(non-commercial original, re-rendered with commercial-use {voice})",
           "pick": "This song used a non-commercial voicebank. Reply with a commercial voicebank within {secs}s to pick ({options}); no reply means the configured {config_voice}.",
           "pick_invalid": "That pick is non-commercial/unavailable, using commercial {voice} instead.\n",
           "config_invalid": "Configured fallback voice is non-commercial/unavailable, using commercial {voice}.\n",
           "vocal": "vocal", "accompaniment": "instrumental", "mix": "mix",
           "no_acc": "No accompaniment on that one, sending the vocal."},
}

def _send_file_to_ctx(ctx, path, text, title=""):
    """存档文件投递(QQ 文件/TG·DC 队列), 工程/MIDI/音频共用。"""
    platform = str(ctx.get("platform") or "qq").lower()
    group_key = str(ctx.get("group_key") or "")
    group_kind = ctx.get("group_kind") or "group"
    if os.environ.get("SING_NO_SPAWN"):
        return {"ok": True, "text": text, "archive_file": path}
    if platform == "qq":
        if group_kind == "c2c":
            if not ctx.get("is_owner"):
                return {"ok": True, "text": "私聊发文件暂时只支持主人，群里喊我发就行。"}
            ok = qq_cli(["send-owner-file", "--file", path], stdin_text=text)
        elif ctx.get("proactive") == "ok":
            ok = qq_cli(["send-group-file", group_key, "--file", path], stdin_text=text)
        elif ctx.get("msg_id"):
            ok = qq_cli(["send-group-file-reply", group_key, ctx["msg_id"],
                         "--file", path], stdin_text=text)
        else:
            ok = False
        return {"ok": True, "text": "" if ok else "文件没发出去，稍后再喊我一次。"}
    job = {"id": uuid.uuid4().hex[:12], "platform": platform,
           "group_key": group_key, "group_kind": group_kind, "title": title}
    queue_entry(job, text, None, file_path=path)
    return {"ok": True, "text": ""}

def _fallback_pending_path(ctx, meta, form):
    raw = "|".join([str(ctx.get("platform") or "qq"),
                    str(ctx.get("group_key") or ""),
                    str(ctx.get("uid") or ctx.get("raw_id") or "anon"),
                    str(meta.get("id") or ""), form])
    key = hashlib.sha256(raw.encode()).hexdigest()[:24]
    return os.path.join(DATA, "sing_fallback_pending", key + ".json")

def _set_pending(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.chmod(path, 0o600)

def send_audio(ctx, form, lang, picked_voice=None, pick_invalid=False):
    """发最近一首的音频文件。form=None 且带伴奏 -> 追问三形态。"""
    import local_sing
    A = AUDIO_TEXTS.get(lang, AUDIO_TEXTS["zh"])
    uid = str(ctx.get("uid") or ctx.get("raw_id") or "anon")
    platform = str(ctx.get("platform") or "qq").lower()
    group_key = str(ctx.get("group_key") or "")
    meta = local_sing.latest_archive(uid, group_key, platform)
    if not meta:
        return {"ok": True, "text": "还没有存档的歌，先 /唱歌 点一首，唱完再来拿音频。"}
    has_acc = bool(meta.get("accompaniment"))
    if form is None and has_acc:
        return {"ok": True, "text": A["ask"], "prompt_cmd": "唱歌 音频"}
    note = ""
    if not has_acc:
        if form == "accompaniment":
            note = A["no_acc"] + "\n"
        form = "vocal"
    title = meta.get("title") or ""
    # 非商用回退(2026-12-23): 配置可指定回退音源并校验可商用;
    # 索取时给30秒(配置 fallback_pick_seconds)挑选, 超时按配置走。
    if form in ("vocal", "mix") and local_sing.needs_fallback(meta):
        cfg_voice, cfg_invalid = local_sing.resolve_fallback_voice()
        options = local_sing.commercial_voices()
        if picked_voice is None and len(options) > 1:
            secs = local_sing.fallback_pick_seconds()
            ppath = _fallback_pending_path(ctx, meta, form)
            _set_pending(ppath, {"status": "pending",
                                 "deadline": time.time() + secs,
                                 "voice": cfg_voice})
            opt_names = "/".join(local_sing.VOICES[k]["name"] for k in options)
            text = note + A["pick"].format(
                secs=secs, options=opt_names,
                config_voice=local_sing.VOICES[cfg_voice]["name"])
            if cfg_invalid:
                text = A["config_invalid"].format(
                    voice=local_sing.VOICES[cfg_voice]["name"]) + text
            form_zh = {"vocal": "干声", "mix": "混音"}[form]
            if os.environ.get("SING_NO_SPAWN"):
                return {"ok": True, "text": text,
                        "prompt_cmd": f"唱歌 音频 {form_zh}",
                        "audio_fallback_pick_pending": True, "form": form,
                        "meta_id": meta["id"], "pick_seconds": secs,
                        "config_voice": cfg_voice, "options": options}
            req = {"ctx": ctx, "meta_id": meta["id"], "form": form,
                   "lang": lang, "voice": cfg_voice,
                   "pending_path": ppath, "delay_until": time.time() + secs}
            os.makedirs(JOBS_DIR, exist_ok=True)
            req_path = os.path.join(JOBS_DIR, f"audio-fb-{uuid.uuid4().hex[:12]}.json")
            with open(req_path, "w", encoding="utf-8") as f:
                json.dump(req, f, ensure_ascii=False)
            os.chmod(req_path, 0o600)
            logf = open(os.path.join(DATA, "sing_worker.log"), "a", encoding="utf-8")
            subprocess.Popen([sys.executable, os.path.abspath(__file__),
                              "audio-fallback", req_path],
                             stdin=subprocess.DEVNULL, stdout=logf, stderr=logf,
                             start_new_session=True, cwd=BASE)
            return {"ok": True, "text": text,
                    "prompt_cmd": f"唱歌 音频 {form_zh}"}
        # 已挑选(或只有一个可商用): 取消待挑选, 立刻按挑的/配置走
        ppath = _fallback_pending_path(ctx, meta, form)
        if os.path.exists(ppath):
            _set_pending(ppath, {"status": "picked", "voice": picked_voice})
        voice_key, resolved_invalid = local_sing.resolve_fallback_voice(picked_voice)
        voice = local_sing.VOICES[voice_key]
        warn = ""
        if pick_invalid or (picked_voice and resolved_invalid):
            warn = A["pick_invalid"].format(voice=voice["name"])
        elif cfg_invalid and not picked_voice:
            warn = A["config_invalid"].format(voice=voice["name"])
        cached = local_sing.fallback_audio_path(meta, form, voice_key)
        text = (f"🎵《{title}》{A[form]}音频，{voice['credit']}。"
                f"{A['fallback_done'].format(voice=voice['name'])}")
        if cached:
            return _send_file_to_ctx(ctx, cached, note + warn + text, title)
        if os.environ.get("SING_NO_SPAWN"):
            return {"ok": True,
                    "text": note + warn + A["fallback"].format(voice=voice["name"]),
                    "audio_fallback_pending": True, "form": form,
                    "meta_id": meta["id"], "voice": voice_key}
        req = {"ctx": ctx, "meta_id": meta["id"], "form": form,
               "lang": lang, "voice": voice_key}
        os.makedirs(JOBS_DIR, exist_ok=True)
        req_path = os.path.join(JOBS_DIR, f"audio-fb-{uuid.uuid4().hex[:12]}.json")
        with open(req_path, "w", encoding="utf-8") as f:
            json.dump(req, f, ensure_ascii=False)
        os.chmod(req_path, 0o600)
        logf = open(os.path.join(DATA, "sing_worker.log"), "a", encoding="utf-8")
        subprocess.Popen([sys.executable, os.path.abspath(__file__),
                          "audio-fallback", req_path],
                         stdin=subprocess.DEVNULL, stdout=logf, stderr=logf,
                         start_new_session=True, cwd=BASE)
        return {"ok": True,
                "text": note + warn + A["fallback"].format(voice=voice["name"])}
    # 原音源直接发: 干声/伴奏 wav 转 mp3 缓存, 混音用存档 mp3
    adir = os.path.dirname((meta.get("files") or {}).get("mp3") or "")
    if form == "mix":
        path = (meta.get("files") or {}).get("mp3")
    else:
        wav = os.path.join(adir, "vocal-trim.wav" if form == "vocal"
                           else "accompaniment.wav")
        path = os.path.join(adir, "vocal.mp3" if form == "vocal"
                            else "accompaniment.mp3")
        if not os.path.exists(path):
            if not os.path.exists(wav):
                path = (meta.get("files") or {}).get("mp3")
            else:
                subprocess.run(["ffmpeg", "-y", "-i", wav, "-codec:a",
                                "libmp3lame", "-b:a", "192k", path],
                               capture_output=True, timeout=120)
                if os.path.exists(path):
                    os.chmod(path, 0o600)
    if not path or not os.path.exists(path):
        return {"ok": True, "text": f"《{title}》的{A[form]}音频没找到，可能被清掉了。"}
    text = (f"🎵《{title}》{A[form]}音频" if form == "accompaniment"
            else f"🎵《{title}》{A[form]}音频，{meta.get('credit') or ''}")
    return _send_file_to_ctx(ctx, path, note + text, title)

def audio_fallback_worker(req_path):
    """后台: CHiAKi 重渲后发音频文件(回退提示在索取时已发)。"""
    try:
        req = json.load(open(req_path, encoding="utf-8"))
    finally:
        try: os.remove(req_path)
        except Exception: pass
    import local_sing
    ctx, form, lang = req["ctx"], req["form"], req.get("lang") or "zh"
    A = AUDIO_TEXTS.get(lang, AUDIO_TEXTS["zh"])
    # 挑选窗口: 等到 deadline, 期间被挑走就安静退出(挑选侧已投递)
    delay_until = float(req.get("delay_until") or 0)
    if delay_until > time.time():
        time.sleep(delay_until - time.time())
        ppath = req.get("pending_path") or ""
        try:
            st = json.load(open(ppath, encoding="utf-8"))
        except Exception:
            st = {}
        if st.get("status") != "pending":
            return
        _set_pending(ppath, {"status": "timeout", "voice": req.get("voice")})
    meta = json.load(open(os.path.join(
        local_sing.ARCHIVE_DIR, req["meta_id"], "meta.json"), encoding="utf-8"))
    try:
        path = local_sing.render_fallback_audio(meta, form, req.get("voice"))
    except Exception as e:
        log("audio fallback fail", req["meta_id"], type(e).__name__, str(e)[:160])
        return
    voice_key, _ = local_sing.resolve_fallback_voice(req.get("voice"))
    voice = local_sing.VOICES[voice_key]
    text = (f"🎵《{meta.get('title')}》{A[form]}音频好了，"
            f"{voice['credit']}。{A['fallback_done'].format(voice=voice['name'])}")
    _send_file_to_ctx(ctx, path, text, meta.get("title") or "")

def parse_arg(arg, strip_style=True):
    """返回 (lyrics_or_None, theme, style, gender)。
    strip_style=False(本地档): 风格词已由 local_sing 摘过, 剩下的
    抒情/欢快等留给描述修饰词处理, 不被 Suno 风格表抢摘。"""
    arg = (arg or "").strip()
    gender = 2
    if re.search(r"男声|男聲|男の子|male voice", arg):
        gender = 1
        arg = re.sub(r"男声版?|男聲版?|male voice", "", arg).strip()
    style = DEFAULT_STYLE
    if strip_style:
        for pat, st in STYLE_RULES:
            if re.search(pat, arg, re.I):
                style = st
                arg = re.sub(f"(?:{pat})版?", "", arg, flags=re.I).strip(" ，,、")
                break
    m = re.match(r"^(?:歌词|歌詞|lyrics)\s*[:：]\s*(.+)$", arg, re.I | re.S)
    if m:
        return m.group(1).strip(), "", style, gender  # 不截断: 长歌词照唱(Suno提交时再截)
    return None, arg.strip(" ，,、"), style, gender

def make_lyrics(theme, lang, desc=None, title=None):
    """主题现编歌词: 主歌+副歌完整一段(约20-40秒), 不再四句打发。
    desc=描述原文(描述句时按画面写进歌词, 标题另行凝练)。"""
    t = theme.strip()
    if desc and len(desc.strip()) >= 7 and lang == "zh" \
            and not re.search(r"生日|birthday", desc, re.I):
        d = desc.strip().rstrip("，。！？")
        name = (title or t).strip()
        return (f"{d}，风把心事吹远。{name}在心里，慢慢亮起来。"
                f"锐喵唱给你听，烦恼都走远。啦啦啦啦啦，陪你走过这一段，喵呜！")
    # 歌词里的人名按触发者给的名字原样进主题({t}), 不预置任何
    # 真人专属歌词模板; 怼人/夸人等语境由主题本身决定。
    if re.search(r"生日|birthday|誕生日", t, re.I):
        return ("生日快乐呀，今天你最大。蜡烛吹一吹，愿望都开花。"
                "锐喵唱给你听，笑容别落下。岁岁有今朝，年年都顺遂，"
                "好运排着队，统统跟你回家，啦啦啦！")
    if lang == "ja":
        return (f"{t}、{t}、今日も元気だね。锐喵が歌うよ、笑顔になってね。"
                f"{t}の歌、風に乗せて届けよう。みんなで手拍子、にゃんにゃんにゃん！")
    if lang == "en":
        return (f"Singing about {t}, la la la today. RuiMiao sings for you, smile and sway. "
                f"Clap your hands and sing along, {t} in my song, all day long!")
    templates = [
        ("{t}呀{t}，今天真热闹。锐喵唱一首，烦恼都跑掉。"
         "风儿轻轻吹，云儿慢慢飘。跟着节奏摇，好运跟你走，喵呜喵呜！"),
        ("说起{t}，眼睛亮晶晶。锐喵哼着歌，心情像晴天。"
         "啦啦啦啦啦，唱给{t}听。烦恼丢一边，快乐不打烊，喵呜！"),
        ("{t}别发愁，听我唱一首。节奏轻轻摇，好运跟你走。"
         "月亮爬上来，星星眨眼睛。锐喵的歌声，陪你到天明，啦啦啦！"),
        ("啦啦{t}，风儿轻轻吹。锐喵的歌声，陪你到天黑。"
         "{t}呀{t}，不要皱眉头。唱完这一首，明天更顺溜，喵呜！"),
    ]
    idx = int(hashlib.sha256(t.encode()).hexdigest(), 16) % len(templates)
    return templates[idx].format(t=t[:20])

def desensitize(lyrics):
    """Suno 敏感词重试前的歌词改写钩子。公开版不预置任何真人名
    替换表, 原样返回(调用方见无变化就不再重试); 需要的人在私有
    配置里按自己的名单实现替换, 名单不入公开仓。"""
    return lyrics

def render_lyrics_of(lyrics, lang, pron_map=None):
    """展示歌词与演唱发音分离 (2026-12-22 项目口径): 人名/昵称在
    展示歌词里原样保留 (taro 就是 taro、小明就是小明, 不翻译
    不音译改名), 只在实际演唱时映射成目标语种 phonemizer 能唱的
    近音。pron_map={"taro":"たろう","小明":"しゃおみん"}
    显式指定优先; 没给的按语种自动兜底: 日语歌词里的拉丁名走
    罗马字转假名、汉字名走拼音近音转假名; 中文歌词里的假名走
    拼音近音; 英文歌词里的汉字/假名走拼音/罗马字。"""
    out = lyrics or ""
    _held = []
    for name in sorted((pron_map or {}), key=len, reverse=True):
        if name and name in out:
            out = out.replace(name, f"\ue000{len(_held)}\ue001")
            _held.append(str(pron_map[name]))
    try:
        import phoneme_map as pm
    except Exception:
        for i, pron in enumerate(_held):
            out = out.replace(f"\ue000{i}\ue001", pron)
        return out
    if lang == "ja":
        out = re.sub(r"[A-Za-z]+",
                     lambda m: pm.romaji_to_kana(m.group(0)), out)
        out = "".join(pm.zh_char_to_kana(c) or "" if "\u4e00" <= c <= "\u9fff"
                      else c for c in out)
        # 助词读音 (2026-12-22 项目口径): は作助词读 wa 不是 ha,
        # へ作助词读 e, を读 o。phonemizer 按字面唱 ha, 渲染层先换
        # 成读音假名, 展示歌词仍写 は/へ/を。词内は不误改: 句首、
        # 前面是助词(のではくしゅ/のはしゃ)或は本身时保留 ha。
        _chars = list(out)
        _orig = list(out)
        for _i, _c in enumerate(_orig):
            if _c == "を":
                _chars[_i] = "お"
            elif _c in ("は", "へ"):
                _prev = _orig[_i - 1] if _i else ""
                _next = _orig[_i + 1] if _i + 1 < len(_orig) else ""
                if (_prev and _next != "は"
                        and _prev not in "。、！？\n のにをがもとではへ"):
                    _chars[_i] = "わ" if _c == "は" else "え"
        out = "".join(_chars)
        # 外来小假名组合兜底 (2026-12-22 实测):
        # みるくてぃー 的 てぃ 让 CHiAKi 日语 phonemizer 报
        # phoneme_errors 整首渲不出, 当时靠改歌词重唱。渲染层
        # 先把已知唱不出的 てぃ/でぃ 换成普通假名近音 てい/でい,
        # 展示歌词不动。只换实测同族, 不乱动 ふぁ 等未证伪组合。
        out = (out.replace("てぃ", "てい").replace("でぃ", "でい")
                  .replace("ティ", "テイ").replace("ディ", "デイ"))
    elif lang in ("zh", "zh-tw"):
        out = re.sub(r"[\u3040-\u30ff]+",
                     lambda m: " ".join(
                         pm.kana_token_to_pinyin(t)
                         for t in re.findall(r".[ゃゅょャュョ]?", m.group(0))),
                     out)
    elif lang == "en":
        out = "".join((pm.char_pinyin(c) or "") + " "
                      if "\u4e00" <= c <= "\u9fff" else c for c in out)
        out = re.sub(r"[\u3040-\u30ff]+",
                     lambda m: "".join(pm.kana_to_romaji(m.group(0))), out)
    for i, pron in enumerate(_held):
        out = out.replace(f"\ue000{i}\ue001", pron)
    return out

# ---------------- 指令入口(同步秒回) ----------------
QUEUE_MAX_WAITING = 3  # 等待队列上限(不含正在渲的1首), internal 不受限

def _designated(ctx):
    import generation_gate as gg
    return gg.is_designated(ctx.get("uid"), ctx)

def cmd_sing(ctx, arg, notes=None, pron_map=None, display_lyrics=None):
    lang = lang_of(ctx)
    T = TEXTS[lang]
    arg = (arg or "").strip()
    uid = str(ctx.get("uid") or ctx.get("raw_id") or "anon")
    platform = str(ctx.get("platform") or "qq").lower()
    group_key = str(ctx.get("group_key") or "")
    # 工程/MIDI 按需发送: /唱歌 工程|MIDI [日语|中文] (不吃冷却不入队;
    # 带语种=导出对应语种近音映射工程, 本地生成不走 AI)
    _audio_req = parse_audio_request(arg)
    if _audio_req is not False:
        return send_audio(ctx, _audio_req[0], lang,
                          picked_voice=_audio_req[1],
                          pick_invalid=_audio_req[2])
    _arch = parse_archive_arg(arg)
    if _arch:
        return send_archive(ctx, _arch[0], lang, target_lang=_arch[1])
    # 引擎: 带 suno 走 Suno 档(指定的人), 其余本地档(所有人)
    engine = "local"
    if re.search(r"suno", arg, re.I):
        engine = "suno"
        arg = re.sub(r"suno\s*(?:版|档)?", "", arg, flags=re.I).strip(" ，,、")
    # 跨语种明确参数: 带日语音源/中文音源等本地解析 target_lang,
    # 强制本地档映射渲染+导出, 不走 needs_ai; 不带=正常唱歌不映射。
    target_lang, arg = parse_cross_lang(arg)
    if target_lang:
        engine = "local"
    # 结合模式(2026-12-22项目口径): 带伴奏显式选项, 默认纯干声。
    # /唱歌 带伴奏 主题 或自然语言「带伴奏唱」; Suno档本身完整编曲不叠。
    accompaniment = False
    if engine == "local" and re.search(
            r"带伴奏|帶伴奏|有伴奏|伴奏版|伴奏付き|with accompaniment", arg, re.I):
        accompaniment = True
        arg = re.sub(r"带伴奏|帶伴奏|有伴奏|伴奏版|伴奏付き|with accompaniment",
                     "", arg, flags=re.I).strip(" ，,、")
    # 纯干声追加版 (2026-12-22 项目口径): 上一首带伴奏时说干声版,
    # 复用上一首人声轨直接发, 不重唱。
    dry_request = False
    if engine == "local" and re.search(
            r"纯干声|干声版|不要伴奏|伴奏なし|伴奏無し|no accompaniment",
            arg, re.I):
        dry_request = True
        accompaniment = False
        arg = re.sub(r"纯干声|干声版|不要伴奏|伴奏なし|伴奏無し|no accompaniment",
                     "", arg, flags=re.I).strip(" ，,、")
    import local_sing
    _arg_before_voice = arg
    voice, arg = local_sing.parse_voice(arg)
    _voice_explicit = arg != _arg_before_voice
    local_style, styled_arg = local_sing.parse_style(arg)
    _style_explicit = styled_arg != arg
    if engine == "local":
        arg = styled_arg  # Suno 档保留风格词给 parse_arg 的 Suno 风格表
    designated = _designated(ctx)
    if engine == "suno" and not designated and not ctx.get("internal"):
        return {"ok": True, "text": T["denied"]}
    lyrics, theme, style, gender = parse_arg(arg, strip_style=(engine == "suno"))
    if notes and not lyrics:
        lyrics = "".join(n[0] for n in notes)
    if display_lyrics:
        lyrics = display_lyrics  # 展示版人名原样; notes 里是演唱发音
    # 伴奏加减法复用 (2026-12-22 项目口径): 没给新主题/歌词、只追加
    # 带伴奏版或纯干声版, 且上一首配置不同 -> 复用上一首人声叠/去
    # 伴奏, 不重编词曲不重渲人声, 等待提示不重发歌词。同配置重唱
    # (两次都带/都不带伴奏) 不复用, 那是新歌全新生成。
    reuse_meta = None
    _no_reuse = bool(re.search(r"不复用|不要复用|别复用|重新唱|重唱|没还原|没有还原|重新来一首|全新", arg or ""))
    if (engine == "local" and not notes and not lyrics and not _no_reuse
            and (accompaniment or dry_request)
            and re.fullmatch(r"[\s，,、的了啊呀吧版个来再上一首刚才这首歌]*",
                             theme or "")):
        _meta = local_sing.latest_archive(uid, group_key, platform)
        if _meta and bool(_meta.get("accompaniment")) != accompaniment:
            reuse_meta = _meta
            lyrics = _meta.get("lyrics") or ""
            theme = ""
    # 追加版本但没有可复用的存档人声(上一首是 Suno 版/没唱过/
    # 存档被清): 明说全新生成, 不假装复用同一首。
    _append_fresh_note = ""
    if (engine == "local" and not notes and not lyrics and not _no_reuse
            and reuse_meta is None and (accompaniment or dry_request)
            and re.fullmatch(r"[\s，,、的了啊呀吧版个来再上一首刚才这首歌]*",
                             theme or "")):
        _any_meta = local_sing.latest_archive(uid, group_key, platform)
        if _any_meta and bool(_any_meta.get("accompaniment")) == accompaniment:
            _v = "带伴奏" if accompaniment else "纯干声"
            _append_fresh_note = {
                "zh": f"上一首已经是{_v}版了，这首全新生成~\n",
                "zh-tw": f"上一首已經是{_v}版了，這首全新生成~\n",
                "ja": "前の曲はもうその版だから、新しく作るね~\n",
                "en": "The last song is already that version — generating a fresh one~\n",
            }.get(lang, "")
        else:
            _append_fresh_note = {
                "zh": "没有可复用的存档人声，这首全新生成~\n",
                "zh-tw": "沒有可復用的存檔人聲，這首全新生成~\n",
                "ja": "再利用できるボーカルデータがないから、新しく作るね~\n",
                "en": "No archived vocal to reuse — generating a fresh one~\n",
            }.get(lang, "")
    # 描述处理(2026-12-22 最优解): 修饰词调速/情绪, 描述凝练标题,
    # 明确主题/歌名原样, 描述原文作歌词素材不上书名号。
    # 只给风格/音源/带伴奏没给主题(/唱歌 古风、追问只回「三色零歌」
    # 或「带伴奏」): 随意发挥直接唱, 不要重发子菜单(2026-12-22 项目口径)。
    import desc_title
    _style_mood = {"erge": "cheerful", "rock": "fiery",
                   "shuqing": "lyrical"}.get(local_style) \
        if _style_explicit else None
    if theme:
        info = desc_title.analyze(theme, default_title="好心情",
                                  default_theme="好心情",
                                  style_mood=_style_mood)
    elif not lyrics and (_voice_explicit or _style_explicit or accompaniment
                         or target_lang or engine == "suno" or gender == 1):
        info = desc_title.analyze("", default_title="好心情",
                                  default_theme="好心情",
                                  style_mood=_style_mood)
    else:
        info = None
    if not lyrics and info is None:
        import local_sing as _ls_usage
        return {"ok": True,
                "text": T["usage"].format(
                    default_voice=_ls_usage.VOICES[_ls_usage.default_voice()]["name"]),
                "prompt_cmd": "唱歌"}
    desc = theme
    bpm_delta, moods = 0, []
    if info is not None:
        theme = info["theme"]
        bpm_delta, moods = info["bpm_delta"], info["moods"]
        # 没显式风格且自动选没命中情绪词时, 描述情绪决定风格倾向
        if not _style_explicit and moods and engine == "local":
            _hits = sum(len(re.findall(local_sing.STYLES[k]["auto"],
                                       desc, re.I))
                        for k in local_sing.STYLE_KEYS)
            _mood_style = {"sad": "shuqing", "lonely": "shuqing",
                           "calm": "shuqing", "lyrical": "shuqing",
                           "gentle": "shuqing", "romantic": "shuqing",
                           "dreamy": "shuqing", "slow": "shuqing",
                           "cheerful": "erge", "lively": "erge",
                           "cute": "erge", "fiery": "rock",
                           "tense": "rock", "fast": "rock"}.get(moods[0])
            if _mood_style and not _hits:
                local_style = _mood_style
        if engine == "suno" and moods:
            _mood_cn = {"cheerful": "欢快", "fast": "快节奏", "slow": "慢节奏",
                        "lyrical": "抒情", "sad": "忧伤", "calm": "安静",
                        "lively": "热闹", "fiery": "燃", "gentle": "温柔",
                        "relaxed": "舒缓", "cute": "可爱", "lonely": "孤独",
                        "romantic": "浪漫", "dreamy": "梦幻",
                        "tense": "紧张", "steady": "沉稳"}
            style = (style + " " + " ".join(
                _mood_cn.get(m, m) for m in moods)).strip()
    if not lyrics:
        lyrics = make_lyrics(theme, lang,
                             desc=desc if info and not info["explicit"]
                             else None,
                             title=info["title"] if info else None)
    # 生成设置门禁: 唱歌所有人/冷却3分钟(配置), 指定的人不受限,
    # internal=锐喵主动唱(怼人)不受拦。
    gate_res = None
    if not ctx.get("internal"):
        import generation_gate as gg
        gate_res = gg.gate("sing", uid, group_key, platform, designated)
        if not gate_res.get("allowed"):
            if lang == "zh":
                return {"ok": True, "text": gate_res.get("text") or T["busy"]}
            reason = gate_res.get("reason")
            if reason == "cooldown":
                return {"ok": True, "text": T["cooldown"].format(
                    mins=gate_res.get("retry_after_min") or 1)}
            if reason == "daily":
                return {"ok": True, "text": T["daily"]}
            return {"ok": True, "text": gate_res.get("text") or T["busy"]}
    # 本地档歌词不截断(长需求照唱); Suno 档 parse_arg 已截200
    # 标题用描述分析的凝练名/明确主题原名, 不再拼「小调」后缀;
    # 纯歌词从整首找副歌/钩子句当标题, 不拿首句截字凑怪名。
    if reuse_meta is not None:
        title = reuse_meta.get("title") or "小调"
    elif info is not None:
        title = info["title"]
    else:
        title = desc_title.title_from_lyrics(lyrics) \
            if (lyrics or "").strip() else "小调"
    group_kind = ctx.get("group_kind") or ("c2c" if not group_key or group_key.startswith("c2c:") else "group")
    job_id = uuid.uuid4().hex[:12]
    now = time.time()
    job = {"id": job_id, "uid": uid, "platform": platform, "group_key": group_key,
           "group_kind": group_kind, "is_owner": bool(ctx.get("is_owner")),
           "msg_id": ctx.get("msg_id") or "", "proactive": ctx.get("proactive") or "unknown",
           "lang": lang, "title": title[:29], "lyrics": lyrics,
           "render_lyrics": render_lyrics_of(lyrics, lang, pron_map),
           "pron_map": pron_map or {}, "style": style[:50],
           "gender": gender, "name": ctx.get("name") or "", "at": now,
           "engine": engine, "voice": voice, "voice_explicit": _voice_explicit,
           "notes": notes,
           "theme": theme, "desc": desc, "moods": moods,
           "bpm_delta": bpm_delta if not notes else 0,
           "local_style": local_style, "bpm": (ctx.get("bpm") or None),
           "accompaniment": accompaniment or bool(ctx.get("accompaniment")),
           "target_lang": target_lang,
           "reuse_from": (reuse_meta or {}).get("id") or "",
           "internal": bool(ctx.get("internal"))}

    def enqueue(state):
        q = state.setdefault("queue", [])
        running = state.get("running") or {}
        # 清掉死掉的 running(>20分钟没动静视为 worker 已死)
        if running.get("job") and now - float(running.get("at") or 0) > 1200:
            state["running"] = {}
            running = {}
        waiting = [j for j in q if j.get("id") != job_id]
        if not ctx.get("internal") and not designated and len(waiting) >= QUEUE_MAX_WAITING:
            return ("full", len(waiting))
        if ctx.get("internal"):
            q.insert(0, job)  # 怼人唱插队首, 不打断正在渲的
        else:
            q.append(job)
        state["queue"] = q
        ahead = (1 if running.get("job") else 0) + \
            next(i for i, j in enumerate(q) if j["id"] == job_id)
        return ("ok", ahead)

    verdict, ahead = with_state(enqueue)
    if verdict == "full":
        return {"ok": True, "text": T["busy"]}
    if gate_res is not None:
        import generation_gate as gg
        gg.record_only("sing", uid, group_key, platform, designated)
    os.makedirs(JOBS_DIR, exist_ok=True)
    job_path = os.path.join(JOBS_DIR, f"{job_id}.json")
    with open(job_path, "w", encoding="utf-8") as f:
        json.dump(job, f, ensure_ascii=False)
    os.chmod(job_path, 0o600)
    if reuse_meta is not None:
        # 复用版不重发歌词, 只说一句在做加减法
        if lang == "ja":
            accepted = ("🎤 伴奏付き版にするね、少し待ってて~"
                        if accompaniment else
                        "🎤 伴奏なし版にするね、少し待ってて~")
        elif lang == "en":
            accepted = ("🎤 Adding accompaniment to the last song, "
                        "one moment~" if accompaniment else
                        "🎤 Sending the dry vocal version, one moment~")
        else:
            accepted = (f"🎤 好，上一首《{title}》叠上伴奏就来~"
                        if accompaniment else
                        f"🎤 好，上一首《{title}》的纯干声版就来~")
        if ahead:
            accepted += f"（前面还有 {ahead} 首排队）" if lang == "zh" else ""
    elif ahead:
        accepted = T["queued"].format(pos=ahead, lyrics=lyrics)
    else:
        accepted = T["accepted"].format(lyrics=lyrics)
    # 2026-12-22 项目口径: 不能主动发言的群也发等待提示(被动回复占1次,
    # 结果预留1次), 不再清空 accepted; 同日补超时说明(只 proactive
    # !=ok 的 QQ 群, 见 wait_timeout_note)。
    if _append_fresh_note:
        accepted = _append_fresh_note + accepted
    if target_lang:
        accepted += "\n" + CROSS_LANG_NOTES[lang][target_lang]
    accepted = with_wait_timeout_note(accepted, ctx, lang, group_kind)
    if os.environ.get("SING_NO_SPAWN"):
        return {"ok": True, "text": accepted, "sing_job": job_id, "ahead": ahead}
    spawn_worker()
    return {"ok": True, "text": accepted, "sing_job": job_id, "ahead": ahead}

def spawn_worker():
    """拉起队列 worker(已在跑的会自己发现 running 退出/接力)。"""
    logf = open(os.path.join(DATA, "sing_worker.log"), "a", encoding="utf-8")
    subprocess.Popen([sys.executable, os.path.abspath(__file__), "queue-worker"],
                     stdin=subprocess.DEVNULL, stdout=logf, stderr=logf,
                     start_new_session=True, cwd=BASE)

def send_archive(ctx, kind, lang, target_lang=None):
    """发最近一首的工程 .ustx / MIDI。QQ 走 send-*-file, TG/DC 走队列。
    target_lang 指定语种时本地生成近音映射版工程再发 (已有映射文件
    直接用, 没有就按存档 score.json 原歌词现生成并回写 meta)。"""
    import local_sing
    uid = str(ctx.get("uid") or ctx.get("raw_id") or "anon")
    platform = str(ctx.get("platform") or "qq").lower()
    group_key = str(ctx.get("group_key") or "")
    meta = local_sing.latest_archive(uid, group_key, platform)
    label = "MIDI" if kind == "midi" else "工程文件(.ustx)"
    if not meta:
        return {"ok": True, "text": "还没有存档的歌，先 /唱歌 点一首，唱完再来拿工程。"}
    files = meta.get("files") or {}
    path = files.get(kind)
    lang_label = ""
    if target_lang:
        lang_label = {"ja": "日语版", "zh": "中文版",
                      "en": "英文版"}[target_lang]
        src_lang = meta.get("lang") or "zh"
        if target_lang == src_lang:
            pass  # 本来就是这个语种, 发原工程
        else:
            mapped = (files.get("mapped") or {}).get(target_lang) or {}
            path = mapped.get(kind) or mapped.get("ustx") or mapped.get("midi")
            if not path or not os.path.exists(path):
                base_file = files.get("ustx") or files.get("midi") or ""
                adir = os.path.dirname(base_file)
                try:
                    score = json.load(open(os.path.join(adir, "score.json"),
                                           encoding="utf-8"))
                    voice = local_sing.VOICES.get(meta.get("voice") or "",
                                                  local_sing.VOICES["chiaki"])
                    cli = os.path.join(local_sing.ENGINE_DIR, "ou",
                                       "OpenUtau.Cli")
                    out = local_sing.export_mapped(
                        score["notes"], int(meta.get("bpm") or score.get("bpm") or 120),
                        adir, src_lang, target_lang, voice=voice, cli=cli)
                except Exception:
                    return {"ok": True, "text": f"《{meta.get('title')}》的{lang_label}工程没生成出来，稍后再喊我一次。"}
                path = out.get(kind) or out.get("ustx") or out.get("midi")
                files.setdefault("mapped", {})[target_lang] = out
                meta["files"] = files
                try:
                    mp = os.path.join(adir, "meta.json")
                    with open(mp, "w", encoding="utf-8") as f:
                        json.dump(meta, f, ensure_ascii=False)
                    os.chmod(mp, 0o600)
                except Exception:
                    pass
            if path and path.endswith(".mid"):
                label = "MIDI"
    if not path or not os.path.exists(path):
        return {"ok": True, "text": f"《{meta.get('title')}》的{label}没找到，可能被清掉了。"}
    # 工程回退(2026-12-23): 旧存档浅律非商用, 索取 .ustx 只改音源名为
    # CHiAKi(+休止 SP->R)直接发, 不重渲; MIDI 无音源不回退。
    fb_note = ""
    fb_voice = None
    if kind == "ustx" and path.endswith(".ustx") and local_sing.needs_fallback(meta):
        try:
            fb_key, fb_invalid = local_sing.resolve_fallback_voice()
            fb_voice = local_sing.VOICES[fb_key]
            path = local_sing.fallback_project(meta, path, fb_key)
            fb_note = f"（原音源非商用，工程音源已改成可商用 {fb_voice['name']}）"
            if fb_invalid:
                fb_note += "（配置的回退音源不可用，已改用第一个可商用）"
        except Exception:
            fb_voice = None
    if fb_note and fb_voice:
        text = f"🎼《{meta.get('title')}》的{lang_label}{label}，音源 {fb_voice['name']}。{fb_voice['credit']}。{fb_note}"
    else:
        text = f"🎼《{meta.get('title')}》的{lang_label}{label}，音源 {meta.get('voice_name')}。{meta.get('credit')}"
    r = _send_file_to_ctx(ctx, path, text, meta.get("title") or "")
    if os.environ.get("SING_NO_SPAWN"):
        r["target_lang"] = target_lang
    return r

# ---------------- worker(后台生成+投递) ----------------
def log(*a):
    print(datetime.now(TZ).strftime("%m-%d %H:%M:%S"), *a, flush=True)

def music_client(*args, timeout=90):
    if not os.path.exists(MUSIC_CLIENT):
        return {"status": "error", "error": "suno_engine_missing",
                "message": "Suno 引擎不在位: 配 SUNO_SKILL_DIR 或把引擎放到 "
                           "engines/suno-skill/sunoai-cn-music/ (见 core/music.md)"}
    out = subprocess.run(["node", MUSIC_CLIENT, *args], cwd=MUSIC_DIR,
                         capture_output=True, text=True, timeout=timeout)
    try:
        return json.loads(out.stdout.strip())
    except Exception:
        pass
    try:
        return json.loads(out.stdout.strip().split("\n")[-1])
    except Exception:
        return {"status": "error", "error": "bad_output",
                "message": (out.stdout or out.stderr or "")[-200:]}

def classify_error(r):
    code = str(r.get("error") or "")
    msg = str(r.get("message") or "")
    blob = code + " " + msg
    if "insufficient_credits" in blob or "no_gift_score" in blob or "积分不足" in blob:
        return "credits"
    if any(k in blob for k in ("authorization_required", "nologin", "membership",
                                "vip_expire", "no_open_vip", "permission_context")):
        return "auth"
    if "result_unknown" in blob:
        return "unknown"
    if any(k in blob for k in ("敏感", "审核", "拒绝", "content", "sensitive")):
        return "sensitive"
    return "fail"

def generate_once(job, lyrics):
    """返回 (audio_url, duration) 或 (None, err_kind)。result_unknown 不重提。"""
    payload = {"name": job["title"], "mode": "3", "lyrics_text": lyrics,
               "style": job["style"], "gender": job["gender"]}
    pf = os.path.join(JOBS_DIR, f"{job['id']}-song.json")
    with open(pf, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    os.chmod(pf, 0o600)
    r = music_client("generate", pf, timeout=120)
    if r.get("status") != "ok":
        kind = classify_error(r)
        if r.get("error") == "bad_output":
            kind = "unknown"  # 可能已提交扣费, 不重提
        log(job["id"], "generate error", kind, str(r.get("message") or "")[:120])
        if kind == "unknown" and r.get("request_id"):
            # 只查原请求, 绝不新编号重提
            for _ in range(24):
                time.sleep(5)
                q = music_client("request-status", str(r["request_id"]), timeout=60)
                items = (q.get("data") or {}).get("item_list") or []
                got = pick_done(items)
                if got:
                    return got, None
                if items and all(x.get("status") == 3 for x in items):
                    return None, "fail"
            return None, "unknown"
        return None, kind
    items = (r.get("data") or {}).get("item_list") or []
    ids = [str(x["id"]) for x in items if x.get("id")]
    if not ids:
        return None, "fail"
    log(job["id"], "submitted", ",".join(ids))
    deadline = time.time() + 600
    while time.time() < deadline:
        time.sleep(5)
        q = music_client("task", ",".join(ids), timeout=60)
        items = (q.get("data") or {}).get("item_list") or []
        got = pick_done(items)
        if got:
            return got, None
        if items and all(x.get("status") == 3 for x in items):
            err = " ".join(str(x.get("show_error") or "") for x in items)
            log(job["id"], "task failed", err[:120])
            if any(k in err for k in ("敏感", "审核", "拒绝")):
                return None, "sensitive"
            return None, "fail"
    return None, "fail"

def pick_done(items):
    for x in items:
        if x.get("status") == 2 and x.get("down_status") == 1 and x.get("audio_url"):
            return x["audio_url"], x.get("duration")
    return None

def download(url, dest):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=60) as resp, open(dest, "wb") as f:
        while True:
            chunk = resp.read(65536)
            if not chunk:
                break
            f.write(chunk)
    return os.path.getsize(dest)

def queue_entry(job, text, audio_path=None, file_path=None):
    entry = {"id": job["id"], "platform": job["platform"], "group_key": job["group_key"],
             "group_kind": job.get("group_kind") or "group",
             "text": text, "audio_path": audio_path, "file_path": file_path,
             "kind": "file" if file_path else "sing",
             "title": job["title"], "status": "pending", "at": time.time()}
    fd = os.open(QUEUE_PATH + ".lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        with open(QUEUE_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        os.chmod(QUEUE_PATH, 0o600)
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _qq_bridge_argv():
    """QQ 投递桥接 CLI 命令前缀: 环境变量 QQ_BRIDGE_CMD 指向桥接本体
    (如 adapters/qq/bridge.mjs, .mjs/.js 自动用 node 跑; 也可填可执行文件
    或带参数的命令)。纯本地模式没配桥接时返回 None, 投递如实失败,
    不装成功。"""
    import shlex
    parts = shlex.split(os.environ.get("QQ_BRIDGE_CMD") or "")
    if not parts:
        return None
    if len(parts) == 1 and parts[0].endswith((".mjs", ".js")):
        return ["node", parts[0]]
    return parts

def qq_cli_status(args, stdin_text=None):
    """返回 sent/uncertain/failed。uncertain=网络异常服务端可能已收。
    没配 QQ_BRIDGE_CMD(纯本地模式)直接 failed 并记日志, 不装成功。"""
    argv = _qq_bridge_argv()
    if not argv:
        log("qq", args[0], "failed QQ_BRIDGE_CMD 未配置(纯本地模式无桥接)")
        return "failed"
    try:
        out = subprocess.run([*argv, *args],
                             input=stdin_text, capture_output=True, text=True, timeout=120)
    except Exception as e:
        log("qq", args[0], "uncertain", type(e).__name__)
        return "uncertain"
    body = out.stdout or ""
    if '"sent"' in body:
        log("qq", args[0], "ok")
        return "sent"
    if "send_uncertain" in body:
        log("qq", args[0], "uncertain", body[-160:])
        return "uncertain"
    log("qq", args[0], f"fail {(body or out.stderr or '')[-160:]}")
    return "failed"

def qq_cli(args, stdin_text=None):
    return qq_cli_status(args, stdin_text) == "sent"

def _qq_verify_voice_sent(group_key, since):
    """核查 sent_messages.jsonl: since 后该群有语音类成功记录即已送达。"""
    try:
        lines = open(os.path.join(DATA, "sent_messages.jsonl"),
                     encoding="utf-8").read().split("\n")[-200:]
    except Exception:
        return False
    for line in reversed(lines):
        try: r = json.loads(line)
        except Exception: continue
        if r.get("group_openid") == group_key and float(r.get("at") or 0) >= since - 5:
            return True
    return False

def qq_voice_deliver(args, group_key):
    """语音投递: 尽量不发重也不要丢。uncertain 先核查送达记录,
    等 45 秒再查, 确认没送达才重试一次, 仍不确定记日志按已受理
    返回 True 不再发失败文案刷屏(2026-12-22项目口径)。"""
    import time as _t
    since = _t.time()
    st = qq_cli_status(args)
    if st == "sent":
        return True
    if st == "failed":
        return False
    if _qq_verify_voice_sent(group_key, since):
        log("qq voice uncertain but verified sent")
        return True
    _t.sleep(45)
    if _qq_verify_voice_sent(group_key, since):
        log("qq voice uncertain but verified sent after wait")
        return True
    st = qq_cli_status(args)
    if st == "sent":
        return True
    if st == "uncertain":
        log("qq voice retry still uncertain, keep as accepted")
        return True
    return False

def deliver(job, audio_path, lyrics):
    T = TEXTS[job["lang"]]
    done = T["done"].format(title=job["title"])
    if job.get("reuse_from"):
        # 复用版标明版本, 免得和上一首完成提示一模一样像重复发
        _v = {"zh": "（带伴奏版）" if job.get("accompaniment") else "（纯干声版）",
              "zh-tw": "（帶伴奏版）" if job.get("accompaniment") else "（純干聲版）",
              "ja": "（伴奏付き版）" if job.get("accompaniment") else "（伴奏なし版）",
              "en": " (with accompaniment)" if job.get("accompaniment") else " (dry vocal)"}
        done += _v.get(job["lang"], _v["zh"])
    if job.get("credit"):
        done += f"（{job['credit']}）"
    if job["platform"] == "qq":
        if job["group_kind"] == "c2c":
            if not job["is_owner"]:
                log(job["id"], "qq c2c non-owner, cannot deliver")
                return False
            qq_cli(["notify-owner"], stdin_text=done)
            return qq_cli(["send-owner-voice", "--file", audio_path])
        # 主动发言未确认: 直接被动回复原消息; 已确认 ok 但主动失败也降级被动
        if job.get("proactive") != "ok" and job.get("msg_id"):
            # 被动群也补完成提示与主动群对齐 (2026-12-22 项目口径):
            # 等待+完成+语音共占 3 次被动回复名额 (上限 5), 够用。
            # 复用版仍不发完成提示 (等待提示已说明版本)。
            if not job.get("reuse_from"):
                qq_cli(["send-group-reply", job["group_key"], job["msg_id"]],
                       stdin_text=done)
            if qq_voice_deliver(["send-group-voice-reply", job["group_key"], job["msg_id"],
                       "--file", audio_path], job["group_key"]):
                return True
            return qq_cli(["send-group-reply", job["group_key"], job["msg_id"]],
                          stdin_text=T["voice_fail"].format(title=job["title"], lyrics=lyrics))
        # 复用版不单独发完成提示 (2026-12-22 项目口径):
        # 等待提示已说明版本, 直接发语音即可。
        if not job.get("reuse_from"):
            qq_cli(["send-group", job["group_key"]], stdin_text=done)
        if qq_voice_deliver(["send-group-voice", job["group_key"], "--file", audio_path],
                            job["group_key"]):
            return True
        if job.get("msg_id") and qq_voice_deliver(
                ["send-group-voice-reply", job["group_key"], job["msg_id"],
                 "--file", audio_path], job["group_key"]):
            return True
        fail_text = T["voice_fail"].format(title=job["title"], lyrics=lyrics)
        if job.get("msg_id"):
            qq_cli(["send-group-reply", job["group_key"], job["msg_id"]], stdin_text=fail_text)
        else:
            qq_cli(["send-group", job["group_key"]], stdin_text=fail_text)
        return False
    queue_entry(job, done, audio_path)
    return True

def deliver_fail(job, kind):
    T = TEXTS[job["lang"]]
    if kind in ("credits", "auth", "unknown", "sensitive"):
        text = T[kind]
    else:
        text = {"zh": "这首没唱成，生成出错了，稍后再试。",
                "zh-tw": "這首沒唱成，生成出錯了，稍後再試。",
                "ja": "この曲は歌えなかった、生成でエラーみたい。後でまた試してね。",
                "en": "That one didn't work out — generation error. Try later."}[job["lang"]]
    # 失败提示去重: 连着重试失败时同群同文案 10 分钟只发一次。
    def _fail_dedupe(state):
        seen = state.setdefault("fail_notice", {})
        key = f"{job['platform']}:{job['group_key']}:{text}"
        now = time.time()
        if now - float(seen.get(key) or 0) < 600:
            return True
        seen[key] = now
        for k in [k for k, v in seen.items() if now - float(v or 0) > 3600]:
            del seen[k]
        return False
    try:
        if with_state(_fail_dedupe):
            log(job["id"], "fail notice deduped")
            return
    except Exception:
        pass
    if job["platform"] == "qq":
        if job["group_kind"] == "c2c":
            if job["is_owner"]:
                qq_cli(["notify-owner"], stdin_text=text)
        elif job.get("proactive") != "ok" and job.get("msg_id"):
            qq_cli(["send-group-reply", job["group_key"], job["msg_id"]], stdin_text=text)
        else:
            if not qq_cli(["send-group", job["group_key"]], stdin_text=text) and job.get("msg_id"):
                qq_cli(["send-group-reply", job["group_key"], job["msg_id"]], stdin_text=text)
    else:
        queue_entry(job, text, None)

def finish_job(job, delivered):
    # 慢任务条目清理: 投递走主动发送不带 reply id, 队列条目不清会被
    # slow_reclaimed 无限回收重派。成功/失败文案都已发, 任务已结案,
    # 按 msg_id dismiss(桥接 dismiss 须放行 slow/slow_reclaimed 条目)。
    if job.get("platform") == "qq" and job.get("msg_id"):
        try:
            qq_cli_status(["dismiss", "--reply-to", job["msg_id"]])
        except Exception:
            pass
    def upd(state):
        groups = state.setdefault("groups", {})
        gkey = f"{job['platform']}:{job['group_key']}"
        if (groups.get(gkey) or {}).get("job") == job["id"]:
            del groups[gkey]
        if (state.get("running") or {}).get("job") == job["id"]:
            state["running"] = {}
        if not delivered:  # 没唱成不扣次数(冷却保留防连点)
            u = (state.get("users") or {}).get(job["uid"]) or {}
            if u.get("day") == today() and int(u.get("count") or 0) > 0:
                u["count"] = int(u["count"]) - 1
    with_state(upd)

def run_job(job):
    delivered = False
    try:
        if job.get("engine") == "suno":
            lyrics = job["lyrics"][:200]
            got, kind = generate_once(job, lyrics)
            if not got and kind == "sensitive":
                lyrics2 = desensitize(lyrics)
                if lyrics2 != lyrics:
                    log(job["id"], "sensitive, retry desensitized")
                    lyrics = lyrics2
                    got, kind = generate_once(job, lyrics)
            if not got:
                deliver_fail(job, kind or "fail")
                return False
            url, duration = got
            os.makedirs(VOICE_DIR, exist_ok=True)
            dest = os.path.join(VOICE_DIR, f"sing-{job['id']}.mp3")
            size = download(url, dest)
            log(job["id"], "downloaded", size, "duration", duration)
            if size < 10240:
                deliver_fail(job, "fail")
                return False
            return deliver(job, dest, lyrics)
        # 本地档
        import local_sing
        if job.get("reuse_from"):
            _src = json.load(open(os.path.join(
                local_sing.ARCHIVE_DIR, job["reuse_from"], "meta.json"),
                encoding="utf-8"))
            dest, meta = local_sing.render_reuse(job, _src)
            # 复用渲染只要几秒, 等频道 worker 的等待提示先落地,
            # 免得完成提示跑到等待提示前面 (2026-12-22 实测顺序乱)
            time.sleep(10)
        else:
            dest, meta = local_sing.render(job, notes=job.get("notes"))
        job["credit"] = meta["credit"]
        log(job["id"], "local rendered", meta["voice"], meta["duration"], "s")
        return deliver(job, dest, job["lyrics"])
    except Exception as e:
        log(job["id"], "worker exception", type(e).__name__, str(e)[:200])
        try:
            deliver_fail(job, "fail")
        except Exception:
            pass
        return False

def queue_worker():
    """全局单渲队列: 抢 running 标记, 逐首处理; 抢不到就退出(已有人在跑)。"""
    while True:
        def claim(state):
            running = state.get("running") or {}
            now = time.time()
            if running.get("job") and now - float(running.get("at") or 0) < 1200:
                return None
            q = state.get("queue") or []
            if not q:
                state["running"] = {}
                return None
            job = q.pop(0)
            state["queue"] = q
            state["running"] = {"job": job["id"], "at": now}
            return job
        job = with_state(claim)
        if not job:
            return
        log(job["id"], "start", job.get("engine"), job.get("voice"))
        delivered = run_job(job)
        finish_job(job, delivered)
        log(job["id"], "done delivered=", delivered)

def worker(job_path):
    """兼容旧调用: 单 job 直跑。"""
    job = json.load(open(job_path, encoding="utf-8"))
    delivered = run_job(job)
    finish_job(job, delivered)

def main():
    p = argparse.ArgumentParser()
    p.add_argument("sub")
    p.add_argument("job", nargs="?", default="")
    p.add_argument("--ctx", default="{}")
    p.add_argument("--arg", default="")
    p.add_argument("--lyrics", default="")
    p.add_argument("--notes", default="")
    p.add_argument("--pron-map", default="",
                   help='人名发音映射 JSON, 如 {"taro":"たろう","小明":"しゃおみん"};'
                        "展示歌词人名原样, 只演唱时用映射发音")
    p.add_argument("--display-lyrics", default="",
                   help="展示版歌词(人名原样); 与 --notes 同用时 notes 写发音")
    p.add_argument("--bpm", type=int, default=0)
    a = p.parse_args()
    if a.sub == "worker":
        worker(a.job)
        return
    if a.sub == "queue-worker":
        queue_worker()
        return
    if a.sub == "audio-fallback":
        audio_fallback_worker(a.job)
        return
    if a.sub == "cmd":
        ctx = json.loads(a.ctx)
        print(json.dumps(cmd_sing(ctx, a.arg), ensure_ascii=False))
        return
    if a.sub == "ai":
        # AI 路径现编歌词+音符: --lyrics 歌词 --notes '[["字","E4","1/4"],...]'
        ctx = json.loads(a.ctx)
        if a.bpm:
            ctx["bpm"] = a.bpm
        notes = json.loads(a.notes) if a.notes else None
        pron_map = json.loads(a.pron_map) if a.pron_map else None
        arg = f"歌词:{a.lyrics}" if a.lyrics else a.arg
        print(json.dumps(cmd_sing(ctx, arg, notes=notes, pron_map=pron_map,
                                  display_lyrics=a.display_lyrics or None),
                         ensure_ascii=False))
        return
    print(json.dumps({"ok": False, "error": "unknown sub"}, ensure_ascii=False))

if __name__ == "__main__":
    main()
