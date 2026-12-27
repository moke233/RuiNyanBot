#!/usr/bin/env python3
"""唱歌: 本地音源档(2026-12-22 锐锐批准对所有人开放) + Suno 档(指定的人)。

本地档 local_sing.py: OpenUtau+本地音源(默认/回退在专属 /音源设置, 出厂绮萱/CHiAKi),
确定性编曲+简单伴奏, 工程 .ustx/MIDI 存档按需发(/唱歌 工程|MIDI)。
Suno 档: 参数带 suno 才走 sunoai.cn 协议(积分有限, 默认只对指定的人,
生成设置 sing_suno 可改; 普通人婉拒并引导本地档)。AI 路径现编: sing.py ai --ctx --lyrics --notes。
dispatch 同步调用只校验/入队立刻回「在唱了」; 全局同时只渲 1 首,
后面排队(等待队列满 3 首婉拒, internal 怼人唱不被婉拒且插队首),
生成设置分档: 本地唱歌所有人冷却3分钟, Suno唱歌指定的人不限次
(两档分别配/记账, 指定的人不受限)。
投递: QQ 群 send-group-voice / 私聊 send-owner-voice;
TG/DC 写 data/sing_queue.jsonl 各桥消费。Suno 凭证技能包自管不读不打印。
"""
import argparse, fcntl, hashlib, json, os, re, subprocess, sys, time, urllib.request, uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")
STATE_PATH = os.environ.get("SING_STATE_PATH") or os.path.join(DATA, "sing_state.json")
QUEUE_PATH = os.environ.get("SING_QUEUE_PATH") or os.path.join(DATA, "sing_queue.jsonl")
JOBS_DIR = os.path.join(DATA, "sing_jobs")
VOICE_DIR = os.path.join(DATA, "voice")
MUSIC_DIR = os.path.join(os.path.dirname(BASE), "suno-skill", "sunoai-cn-music")
MUSIC_CLIENT = os.path.join(MUSIC_DIR, "scripts", "music-client.mjs")
TZ = ZoneInfo("Asia/Shanghai")
COOLDOWN_SECS = 180
DAILY_LIMIT = 3
GROUP_STALE_SECS = 900

TEXTS = {
    "zh": {
        "usage": ("想听我唱什么？直接回我就行（10分钟内有效）：\n"
                  "直接 @我把想唱的说清楚效果最好；/唱歌 是快捷方式，回得快，走本地模板。\n"
                  "· 回主题，比如「怼飛龍」「生日快乐」\n"
                  "· 回歌名，比如「东风破」，我用原旋律唱标志性段落\n"
                  "· 回「歌词:xxx」唱你给的词\n"
                  "· 可带风格：中国风/儿歌/抒情/摇滚/古风/流行，比如「古风 江南」\n"
                  "· 可换音源：绮萱/CHiAKi/三色零歌/三色彩歌，不写默认{default_voice}（发 /唱歌 换音源 看列表挑）\n"
                  "· 想带伴奏就说「带伴奏/伴奏」，比如「带伴奏 古风 江南」\n"
                  "· 翻唱回歌名，我找工程/MIDI 照谱唱；有工程/MIDI 文件也可以发我直接读，工程文件优先（VOCALOID/UTAU/Synthesizer V/CeVIO 等带词工程最好），MIDI 挑主旋律轨（带 mainline 的轨优先认）；发 mp3 先认歌名找工程/MIDI 照谱唱（更准），找不到再粗扒音高（发 /唱歌 格式 看支持识别/索要的格式列表）；默认纯干声，说带伴奏才带（原MIDI伴奏质量不行改现编、会明说），音符歌词对不齐会明说怎么对（先发文件再 @我唱歌也行，明显要我唱不用 @ 也接）\n"
                  "唱完想要工程发 /唱歌 工程，要 MIDI 发 /唱歌 MIDI，要音频文件发 /唱歌 音频（带伴奏的会问你要干声/伴奏/混音）\n"
                  "· 找到的工程/MIDI 不满意不想复用：/唱歌 缓存 换一份 歌名（删旧份重新找）· /唱歌 缓存 删除|不用|恢复|列表 [歌名]（可加 工程/MIDI 只动一类）\n"
                  "· 做 PV：/唱歌 PV [歌名] [PV字幕/卡拉OK/普通字幕/无字幕] [横屏/竖屏] [角色 名]，默认竖屏、不带歌名做最近一首，角色默认锐喵，横竖屏素材复用只重合成；点唱带 PV 唱完自动补发 PV\n"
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
                  "直接 @我把想唱的說清楚效果最好；/唱歌 是快捷方式，回得快，走本地模板。\n"
                  "· 回主題，比如「生日快樂」\n"
                  "· 回歌名，我用原旋律唱標誌性段落\n"
                  "· 回「歌詞:xxx」唱你給的詞\n"
                  "· 可帶風格：中國風/兒歌/抒情/搖滾/古風/流行\n"
                  "· 可換音源：綺萱/CHiAKi/三色零歌/三色彩歌，不寫預設{default_voice}（發 /唱歌 換音源 看清單挑）\n"
                  "· 想帶伴奏就說「帶伴奏/伴奏」，比如「帶伴奏 古風 江南」\n"
                  "· 翻唱回歌名，我找工程/MIDI 照譜唱；有工程/MIDI 檔案也可以發我直接讀，工程檔案優先（VOCALOID/UTAU/Synthesizer V/CeVIO 等帶詞工程最好），MIDI 挑主旋律軌（帶 mainline 的軌優先認）；發 mp3 先認歌名找工程/MIDI 照譜唱，找不到再粗扒音高（發 /唱歌 格式 看支援識別/索要的格式清單）；預設純乾聲，說帶伴奏才帶（原MIDI伴奏品質不行改現編、會明說）\n"
                  "唱完想要工程發 /唱歌 工程，要 MIDI 發 /唱歌 MIDI，要音頻檔案發 /唱歌 音頻（帶伴奏的會問你要乾聲/伴奏/混音）\n"
                  "· 做 PV：/唱歌 PV [歌名] [PV字幕/卡拉OK/普通字幕/無字幕] [橫屏/豎屏] [角色 名]，預設豎屏、不帶歌名做最近一首，角色預設銳喵\n"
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
                  "@して歌ってほしい内容をそのまま伝えてくれるのが一番伝わるよ。/歌う は近道で、返事が速くローカルテンプレートだよ。\n"
                  "· テーマを送ってね、例「誕生日」\n"
                  "· 曲名を送ってくれたら原曲のメロディでサビを歌うよ\n"
                  "· 「歌詞:〜」で送ってくれた歌詞でも歌えるよ\n"
                  "· スタイル指定可：中国風/童謡/バラード/ロック/古風/ポップ\n"
                  "· 音源切替可：绮萱Qixuan/CHiAKi/三色零歌/三色彩歌、書かなければ{default_voice}（/歌う 音源切替 で一覧）\n"
                  "· 伴奏付きがよければ「伴奏付き」って言ってね、例「伴奏付き 古風」\n"
                  "· カバーは曲名を送ってくれればプロジェクト/MIDIを探して楽譜どおり歌うよ。プロジェクト/MIDIファイルがあれば送ってくれてもそのまま読んで歌うよ。プロジェクト優先（VOCALOID/UTAU/Synthesizer V/CeVIOなど歌詞付きが一番正確）、MIDIは主旋律トラックを選ぶ（mainlineトラックを優先して認める）；mp3は先に曲名を当ててプロジェクト/MIDIを探して楽譜どおり歌い、見つからなければ音高をざっくり拾うよ（/歌う 形式 で対応・依頼フォーマット一覧、元のMIDI伴奏の質が悪ければ作り直してその旨伝えるよ）\n"
                  "プロジェクトは /歌う 工程、MIDIは /歌う MIDI、音声ファイルは /歌う 音声ファイル（伴奏付きはボーカル/伴奏/ミックスを聞くよ）\n"
                  "· PV作成：/歌う PV [曲名] [字幕形式] [横/縦] [キャラ 名]、既定は縦・直近の曲・キャラは銳喵\n"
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
                  "@ me and describe what you want — that works best; /sing is a shortcut: faster replies via local templates.\n"
                  "· A theme, e.g. \"birthday\"\n"
                  "· A song title — I'll sing the signature part with the original melody\n"
                  "· \"lyrics:xxx\" and I'll sing your words\n"
                  "· Optional style: chinese/kids/ballad/rock/gufeng/pop\n"
                  "· Optional voicebank: Qixuan/CHiAKi/Reika/Ayaka — omit for {default_voice} (/sing voicebank for the list)\n"
                  "· Want accompaniment? Say \"with accompaniment\", e.g. \"with accompaniment gufeng\"\n"
                  "· For covers, send a title and I'll find a project/MIDI and sing from the score; if you have a project/MIDI file you can also send it and I'll read it directly. Project files first (VOCALOID/UTAU/Synthesizer V/CeVIO etc. with per-note lyrics are best); for MIDI I pick the melody track (a mainline track is taken as the melody first). Send an mp3 and I first identify the song and look for a project/MIDI to sing from the score, falling back to rough pitch transcription only if none is found (/sing formats for the list of formats I can read / will ask for; poor original MIDI accompaniment is recomposed instead, and I will say so)\n"
                  "Project file: /sing project, MIDI: /sing midi, audio file: /sing audio (with accompaniment I will ask vocal/instrumental/mix)\n"
                  "· PV: /sing PV [title] [subtitle style] [landscape/portrait] [character name]; default portrait, latest song, character RuiNyan\n"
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

def explicit_lang(text):
    """明确要求语言(优先级最高): 用英文/英語で/in English 等。"""
    t = text or ""
    for lang, pat in (("en", r"用英[文语]|英語で|in English|English please"),
                      ("ja", r"用日[文语]|日本語で|in Japanese"),
                      ("zh-tw", r"用繁[体體]|繁體中文"),
                      ("zh", r"用中文|中国語で|in Chinese")):
        if re.search(pat, t, re.I):
            return lang
    return None

def lang_of(ctx):
    # 优先级: 明确要求语言 > 对方语言(trigger) > 频道默认(menu_lang);
    # owner在Discord例外日文(明确要求时以明确为准);
    # TG原生命令名被迫英文不算英文证据
    exp = ctx.get("explicit_lang")
    if exp in ("zh", "zh-tw", "ja", "en"):
        return exp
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

# 慢任务超时说明(2026-12-22 锐锐定): 只对不确定能主动发言的 QQ 群
# (proactive=no/unknown) 的等待提示加——被动回复窗口 60 分钟, 生成
# 太久结果可能发不出, 先说清超过一小时没出来就重新 @。能主动发言的
# 群、私聊、TG/DC 不加。唱歌/编曲共用, 生图/生视频口径在 qq.mjs
# PROACTIVE_HINT 与 public_context 同步同一句。
WAIT_TIMEOUT_NOTES = {
    "zh": "要是等太久还没发出来，就是回复窗口过了，再 @ 我一下就行。",
    "zh-tw": "要是超過一小時還沒發出來，就是回覆窗口過了，再 @ 我一下就行。",
    "ja": "1時間たっても出てこなかったら返信期限切れだから、もう一度@してね。",
    "en": "If nothing shows up after an hour, the reply window has closed — just @ me again.",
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

# ---------------- 跨语种明确本地参数 (2026-12-22 锐锐定) ----------------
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


# ---------------- 音频文件索取 (2026-12-23 锐锐定) ----------------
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

def _actual_voice_credit(meta):
    """索取音频/工程时按实际音源写署名(菜单不预写): 优先存档音源键
    对应 VOICES 的现行 credit, 旧存档没键才用 meta.credit。"""
    import local_sing
    voice = local_sing.VOICES.get(meta.get("voice") or "")
    if voice:
        return voice.get("name") or meta.get("voice_name") or "", voice.get("credit") or ""
    return meta.get("voice_name") or "", meta.get("credit") or ""

def _safe_file_stem(title, suffix=""):
    """歌名 -> 安全文件名主干: 《歌名》（后缀）。清理跨平台非法字符。"""
    t = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]', " ", str(title or "")).strip()
    t = re.sub(r"\s+", " ", t).strip(" .")
    t = t.strip("《》").strip(" .") or "小调"
    s = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]', " ", str(suffix or "")).strip()
    stem = f"《{t[:80]}》" + (f"（{s}）" if s else "")
    return stem

def export_named(path, title, suffix=""):
    """索取文件按歌名导出副本(硬链接优先, 失败复制), 返回新路径。
    存档原名 song.ustx 等不变; 发送名适配歌名, 如《夜幕压城风卷旌旗 孤身立》.ustx。
    QQ/TG/DC 都按 basename 发, 一处改全平台生效。失败回原路径不挡发送。"""
    try:
        if not title or not path or not os.path.exists(path):
            return path
        ext = os.path.splitext(path)[1].lower() or ".bin"
        name = _safe_file_stem(title, suffix) + ext
        if os.path.basename(path) == name:
            return path
        key = hashlib.sha256(os.path.abspath(path).encode()).hexdigest()[:16]
        out_dir = os.path.join(DATA, "sing_export", key)
        os.makedirs(out_dir, exist_ok=True)
        out = os.path.join(out_dir, name)
        if os.path.abspath(out) == os.path.abspath(path):
            return path
        try:
            if os.path.exists(out):
                os.remove(out)
            os.link(path, out)
        except OSError:
            import shutil
            shutil.copyfile(path, out)
        os.chmod(out, 0o600)
        return out
    except Exception:
        return path

def _send_file_to_ctx(ctx, path, text, title="", suffix=""):
    """存档文件投递(QQ 文件/TG·DC 队列), 工程/MIDI/音频共用。"""
    platform = str(ctx.get("platform") or "qq").lower()
    group_key = str(ctx.get("group_key") or "")
    group_kind = ctx.get("group_kind") or "group"
    path = export_named(path, title, suffix)
    if os.environ.get("SING_NO_SPAWN"):
        return {"ok": True, "text": text, "archive_file": path,
                "archive_file_name": os.path.basename(path)}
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
            return _send_file_to_ctx(ctx, cached, note + warn + text, title, A[form])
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
    _vname, _credit = _actual_voice_credit(meta)
    text = (f"🎵《{title}》{A[form]}音频" if form == "accompaniment"
            else f"🎵《{title}》{A[form]}音频，{_credit}")
    return _send_file_to_ctx(ctx, path, note + text, title, A[form])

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
    _send_file_to_ctx(ctx, path, text, meta.get("title") or "", A[form])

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

def make_lyrics(theme, lang, desc=None, title=None, moods=None):
    """主题现编歌词: 主歌+副歌完整一段(约20-40秒), 不再四句打发。
    desc=描述原文(描述句时按画面写进歌词, 标题另行凝练)。"""
    t = theme.strip()
    if desc and len(desc.strip()) >= 7 and lang == "zh" \
            and not re.search(r"飛龍|飞龙|生日|birthday", desc, re.I):
        # 描述句也走模板适配(主题词/情绪/韵脚), 不再固定四句套所有描述
        try:
            import template_lib as _tl
            out = _tl.adapt_lyrics(t, moods=moods, desc=desc, title=title)
            if out:
                return out
        except Exception:
            pass
        d = desc.strip().rstrip("，。！？")
        name = (title or t).strip()
        return (f"{d}，风把心事吹远。{name}在心里，慢慢亮起来。"
                f"锐喵唱给你听，烦恼都走远。啦啦啦啦啦，陪你走过这一段，喵呜！")
    if re.search(r"飛龍|飞龙|飛竜|dragon", t, re.I):
        return ("飛龍在天别逞强，嘴巴辣辣像辣椒。欺负锐锐不可以，锐喵唱歌笑你啦。"
                "大叔大叔别嘴硬，脸红还说没动心。斜眼笑也掩不住，听得认真我都懂，喵呜！")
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
    # 本地秒回编词适配(2026-12-23): 按主题词/情绪/韵脚从模板库选最贴的
    # 填槽, 每周补库的新模板自动参与; 库缺失才退回下面固定四套。
    try:
        import template_lib as _tl
        out = _tl.adapt_lyrics(t, moods=moods, desc=desc, title=title)
        if out:
            return out
    except Exception:
        pass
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
    return (lyrics.replace("飛龍在天", "飞龙大叔").replace("飞龙在天", "飞龙大叔")
                  .replace("飛龍", "飞龙大叔").replace("飞龙", "飞龙大叔"))

def render_lyrics_of(lyrics, lang, pron_map=None):
    """展示歌词与演唱发音分离 (2026-12-22 锐锐纠正): 人名/昵称在
    展示歌词里原样保留 (naoto 就是 naoto、小新就是小新, 不翻译
    不音译成 しんちゃん 之类), 只在实际演唱时映射成目标语种
    phonemizer 能唱的近音。pron_map={"naoto":"なおと","丶小新":"しゃおしん"}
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
        # 助词读音 (2026-12-22 锐锐纠正): は作助词读 wa 不是 ha,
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
        # 外来小假名组合兜底 (2026-12-22 JRX たぴおか 实测):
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


# ---------------- 支持格式列表子页 (2026-12-26 锐锐: 菜单弄个额外的列表) ----------------
# /唱歌 格式 回这张额外列表, 主菜单只留一行入口不挤。能认的都列,
# 认不了的二进制工程明说导出 MIDI/MusicXML, 不冒充能读。
SUPPORTED_FORMATS = [
    ("MIDI", ".mid/.midi", "可输出", "自动挑主旋律轨（带 mainline 的轨优先认）, 带歌词 meta 照词唱"),
    ("VOCALOID 工程", ".vsqx/.vpr/.vprx", "只读", "认人声轨音符+歌词, -延音保留转音音高"),
    ("UTAU/OpenUtau 工程", ".ust/.ustx", "可输出(.ustx)", "认音符+歌词, R 休止跳过"),
    ("Synthesizer V 工程", ".svp/.s5p", "只读", "认主轨音符+歌词 (blick 换算)"),
    ("CeVIO 工程", ".ccs/.ccst", "只读", "认 SingerSong 轨音符+歌词 (佐藤莎莎啦这类)"),
    ("DiffSinger", ".ds", "只读", "认 note_seq/note_dur+歌词, slur 当延音"),
    ("MusicXML/NEUTRINO 谱", ".musicxml/.mxl/.xml", "只读", "挑音符歌词最多的一轨, NEUTRINO 的谱就是这个"),
    ("ACE Studio 工程", ".acep", "只读", "试读 zip/zstd 容器里的音符+歌词, 读不了明说"),
    ("音频", ".mp3/.wav/.m4a", "可输出", "先认歌名找工程/MIDI 照谱唱, 找不到再粗扒音高走向 (节奏装饰音靠补, 不冒充原曲)"),
]
UNSUPPORTED_FORMATS = "VoiSona .tssln/.tssprj、DeepVocal .dv 是二进制工程, 现在直读不了——在原软件导出 MIDI 或 MusicXML 发我就能唱。"

def is_format_list_arg(arg):
    a = (arg or "").strip()
    return bool(re.fullmatch(
        r"(?:格式|支持格式|格式列表|支持的格式|文件格式|工程格式|格式清單|格式清单|"
        r"対応形式|対応フォーマット|フォーマット一覧|形式一覧|"
        r"formats?|supported formats?|format list)"
        r"(?:吧|呀|啊|呢|please)?[。！!？?~～]*", a, re.I))

def format_list_text(lang):
    lang = lang if lang in ("zh", "zh-tw", "ja", "en") else "zh"
    heads = {"zh": "🎤 唱歌格式列表（以下是我支持识别、也会按需求向你索要的格式；发文件 @我唱歌直接读, 默认纯干声）",
             "zh-tw": "🎤 唱歌格式清單（以下是我支援識別、也會按需求向你索要的格式；發檔案 @我唱歌直接讀, 預設帶伴奏）",
             "ja": "🎤 歌唱フォーマット一覧（以下は対応していて、必要なとき依頼する形式だよ；ファイルを送って@で歌ってと言えば直接読むよ）",
             "en": "🎤 Singing file formats (these are the formats I can read and will ask for when needed; send a file and @ me to sing)"}
    tails = {"zh": "识别和索要共用这一份列表：我需要文件时会按需求从里面指定一种（比如只要 vsqx 带歌词、或 mainline 带伴奏），你照着发就行。先发文件再 @我唱歌也行, 明显要我唱不用 @ 也接。发 mp3 先认歌名找工程/MIDI 照谱唱, 找不到再粗扒。音符歌词对不齐会明说怎么对。标[只读]的我能读不能返原格式, 索要工程给 MIDI/.ustx/音频替代。\n" + UNSUPPORTED_FORMATS,
             "zh-tw": "識別和索要共用這一份清單：我需要檔案時會按需求從裡面指定一種，你照著發就行。先發檔案再 @我唱歌也行。\n" + UNSUPPORTED_FORMATS,
             "ja": "対応形式と依頼形式はこの一覧で共通だよ。必要なときはこの中から指定するね。先にファイルを送って後から頼んでもOK。\n" + UNSUPPORTED_FORMATS,
             "en": "Reading and requesting share this one list: when I need a file I will name one format from it. Send the file first and ask later also works.\n" + UNSUPPORTED_FORMATS}
    lines = [f"· {n} {e} [{io}] — {d}" for n, e, io, d in SUPPORTED_FORMATS]
    return heads[lang] + "\n" + "\n".join(lines) + "\n" + tails[lang]

# ---------------- 换音源列表 (2026-12-23 锐锐问 /唱歌 换音源 是否回列表) ----------------
# 参数恰好是换音源类词才回列表+进追问(prompt_cmd=唱歌, 各桥存10分钟,
# 直接回音源名/「音源名 主题」/「音源名 带伴奏 主题」接着唱, 不加斜杠
# 不@、不算冷却——列表本身不入队不吃生成门禁)。带主题的正常点歌
# (/唱歌 CHiAKi 主题、/唱歌 换音源之歌 等)不劫持, 照原样唱。
_VOICE_LIST_WORDS = (
    r"换音源|換音源|换个音源|換個音源|切换音源|切換音源|音源切换|音源切換|"
    r"选音源|選音源|选择音源|選擇音源|音源列表|音源清單|音源清单|有哪些音源|"
    r"音源切替|音源切り替え|音源変更|音源リスト|音源一覧|"
    r"voicebanks?|change voicebank|switch voicebank|voicebank list|"
    r"list voicebanks?|change voice|switch voice|音源")

def is_voice_list_arg(arg):
    """参数是否恰好是换音源类词(可带尾巴语气/标点)。"""
    a = (arg or "").strip()
    return bool(re.fullmatch(
        r"(?:" + _VOICE_LIST_WORDS + r")(?:吧|呀|啊|呢|please)?[。！!？?~～]*",
        a, re.I))

def voice_list_text(lang):
    """音源列表: 按 local_sing.VOICES 现行顺序/商用标记生成, 标当前默认
    (专属 /音源设置 改过默认就标改后的, 不写死绮萱)。"""
    import local_sing
    default = local_sing.default_voice()
    names = {"zh": {}, "zh-tw": {"qixuan": "綺萱 Qixuan"},
             "ja": {"qixuan": "绮萱Qixuan"},
             "en": {"qixuan": "Qixuan", "reika": "Reika", "ayaka": "Ayaka"}}
    marks = {
        "zh": ("当前默认", "可商用，须署名", "非商用"),
        "zh-tw": ("目前預設", "可商用，須署名", "非商用"),
        "ja": ("現在のデフォルト", "商用可・クレジット表記要", "非商用"),
        "en": ("current default", "commercial use, credit required",
               "non-commercial"),
    }[lang if lang in ("zh", "zh-tw", "ja", "en") else "zh"]
    lines = []
    for key, v in local_sing.VOICES.items():
        name = names.get(lang, {}).get(key) or v["name"]
        tag = f"（{marks[0]}）" if key == default else ""
        if lang == "en" and key == default:
            tag = f" ({marks[0]})"
        elif lang == "ja" and key == default:
            tag = f"（{marks[0]}）"
        lines.append(f"· {name}{tag} — "
                     f"{marks[1] if v.get('commercial') else marks[2]}")
    default_name = names.get(lang, {}).get(default) or \
        local_sing.VOICES[default]["name"]
    heads = {
        "zh": f"🎤 音源列表（当前默认：{default_name}）",
        "zh-tw": f"🎤 音源清單（目前預設：{default_name}）",
        "ja": f"🎤 音源リスト（現在のデフォルト：{default_name}）",
        "en": f"🎤 Voicebanks (current default: {default_name})",
    }
    tails = {
        "zh": ("直接回我就行（10分钟内有效，不加斜杠不用@）：回音源名就用它"
               "随意唱一首；也可以「CHiAKi 生日快乐」「三色零歌 带伴奏 江南」"
               "这样带主题。"),
        "zh-tw": ("直接回我就行（10分鐘內有效，不加斜杠不用@）：回音源名就用它"
                  "隨意唱一首；也可以「CHiAKi 生日快樂」「三色零歌 帶伴奏 江南」"
                  "這樣帶主題。"),
        "ja": ("そのまま返信してね（10分以内有効、スラッシュも@も不要）："
               "音源名だけならその音源で自由に歌うよ。「CHiAKi 誕生日」"
               "「三色零歌 伴奏付き 江南」みたいにテーマ付きでもOK。"),
        "en": ("Just reply (valid 10 min, no slash, no @): a voicebank name "
               "alone and I will improvise with it, or add a theme like "
               "\"CHiAKi birthday\" / \"Reika with accompaniment river\"."),
    }
    lang = lang if lang in heads else "zh"
    return heads[lang] + "\n" + "\n".join(lines) + "\n" + tails[lang]


def sing_wait_text(lang, title, lyrics, ahead, ctx, engine="local",
                   accompaniment=False, pv_mode=None, notes=None,
                   theme=""):
    """等待提示按实际阶段适配 (2026-12-26 锐锐定): 不套「在唱了」模板。
    翻唱/文件路径的 info 已交代查谱/读轨结果, 这里只说下一步渲染;
    普通点唱按现编/音符/伴奏/PV/Suno 实际形态说。"""
    kind = str((ctx or {}).get("wait_kind") or "")
    src = str((ctx or {}).get("accompaniment_source") or "")
    acc = "带伴奏" if accompaniment else "纯干声"
    if accompaniment and src == "midi_tracks":
        acc = "带伴奏（复用原 MIDI 伴奏抽轨）"
    elif accompaniment and src == "compose" and kind in (
            "cover_cache", "cover_channel", "file_midi", "file_project"):
        acc = "带伴奏（现编伴奏）"
    elif accompaniment and src == "file":
        acc = "带伴奏（用给的伴奏文件）"
    if lang == "zh":
        if kind in ("cover_cache", "cover_channel"):
            stage = f"🎤 《{title}》照谱唱，{acc}，好了发语音条~"
        elif kind == "file_project":
            stage = f"🎤 《{title}》照工程唱，{acc}，好了发语音条~"
        elif kind == "file_midi":
            stage = f"🎤 《{title}》照谱唱，{acc}，好了发语音条~"
        elif kind == "file_mp3":
            stage = f"🎤 《{title}》照粗扒的调唱，{acc}，好了发语音条~"
        elif engine == "suno":
            stage = f"🎤 《{title}》提交 Suno 完整编曲了，生成完发语音条~"
        elif notes:
            stage = f"🎤 《{title}》照原旋律唱，{acc}，好了发语音条~"
        elif theme:
            stage = f"🎤 《{title}》现编现唱，{acc}，好了发语音条~"
        else:
            stage = f"🎤 《{title}》编曲唱，{acc}，好了发语音条~"
        if pv_mode:
            stage += "唱完再补发 PV。"
        if ahead:
            stage = f"🎤 排上了，前面还有{ahead}首；轮到后" + stage.lstrip("🎤 ")
        return stage + f"\n歌词：{lyrics}"
    # 繁/日/英: 同样按阶段, 不回通用模板
    if lang == "zh-tw":
        base = "照音符渲染人聲中" if (kind or notes) else "現編詞曲渲染中"
        stage = f"🎤 《{title}》{base}，{'帶伴奏混音' if accompaniment else '純乾聲'}，好了發語音條~"
        if ahead:
            stage = f"🎤 排上了，前面還有{ahead}首；輪到後" + stage.lstrip("🎤 ")
        return stage + f"\n歌詞：{lyrics}"
    if lang == "ja":
        base = "音符どおりにボーカルをレンダリング中" if (kind or notes) else "作詞作曲してレンダリング中"
        stage = f"🎤 《{title}》{base}、{'伴奏とミックス' if accompaniment else 'ドライボーカル'}、できたらボイスで送る~"
        if ahead:
            stage = f"🎤 並んだよ、前に{ahead}曲。順番が来たら" + stage.lstrip("🎤 ")
        return stage + f"\n歌詞：{lyrics}"
    base = "rendering the vocal from the notes" if (kind or notes) else "writing and rendering"
    stage = f"🎤 \"{title}\" — {base}, {'mixing accompaniment' if accompaniment else 'dry vocal'}, voice message when ready~"
    if ahead:
        stage = f"🎤 Queued, {ahead} ahead; then " + stage.lstrip("🎤 ")
    return stage + f"\nLyrics: {lyrics}"

def cmd_sing(ctx, arg, notes=None, pron_map=None, display_lyrics=None):
    arg = (arg or "").strip()
    _exp = explicit_lang(arg)
    if _exp:
        ctx = dict(ctx, explicit_lang=_exp)
    lang = lang_of(ctx)
    T = TEXTS[lang]
    uid = str(ctx.get("uid") or ctx.get("raw_id") or "anon")
    platform = str(ctx.get("platform") or "qq").lower()
    group_key = str(ctx.get("group_key") or "")
    # 支持格式列表子页: /唱歌 格式 回额外列表, 不入队不吃冷却
    if not notes and is_format_list_arg(arg):
        _fmt_lang = lang
        if re.search(r"清單|支援", arg):
            _fmt_lang = "zh-tw"
        elif re.search(r"[\u3040-\u30ff]", arg):
            _fmt_lang = "ja"
        elif re.search(r"format", arg, re.I):
            _fmt_lang = "en"
        return {"ok": True, "text": format_list_text(_fmt_lang),
                "prompt_cmd": "唱歌"}
    # 待选轨回复: 上次文件/翻唱拿不准问了第N轨, 回数字直接照那轨唱
    if not notes and parse_track_choice(arg) is not None:
        _pend = load_pending_file(ctx)
        if _pend:
            _ctx2 = dict(_pend.get("ctx") or {}, media_path=_pend["path"],
                         media_name=_pend["name"])
            for _k in ("uid", "platform", "group_key", "group_kind",
                       "msg_id", "proactive", "name", "is_owner"):
                if ctx.get(_k):
                    _ctx2[_k] = ctx[_k]
            return cmd_sing_file(_ctx2, (_pend.get("arg") or "") + " " + arg)
    # 谱面缓存管理: /唱歌 缓存 换一份|删除|不用|恢复|列表
    if not notes and parse_cache_arg(arg):
        return cmd_sing_cache(ctx, arg)
    # 翻唱入口: 显式翻唱词才走 MIDI 渠道找谱, 普通主题不劫持
    if not notes and not ctx.get("cover_done") and parse_cover_arg(arg):
        return cmd_sing_cover(ctx, arg)
    # 换音源列表: 参数恰好是换音源类词回列表+追问, 不入队不吃冷却
    if not notes and is_voice_list_arg(arg):
        # 参数本身的语种优先: /唱歌 換音源 指令名简繁同形, dispatch
        # 只按指令名判语言会回简体, 这里按参数判繁/日/英。
        _list_lang = lang
        if re.search(r"換|選|清單", arg):
            _list_lang = "zh-tw"
        elif re.search(r"[\u3040-\u30ff]", arg):
            _list_lang = "ja"
        elif re.search(r"voice|list", arg, re.I):
            _list_lang = "en"
        return {"ok": True, "text": voice_list_text(_list_lang),
                "prompt_cmd": "唱歌"}
    # 工程/MIDI 按需发送: /唱歌 工程|MIDI [日语|中文] (不吃冷却不入队;
    # 带语种=导出对应语种近音映射工程, 本地生成不走 AI)
    # 唱歌 PV: PV 开头/只带字幕角色/歌名命中存档 -> 存档 PV;
    # 其余带 PV 是点唱主题, 摘掉 PV 继续唱, 唱完补发 (job 标记)。
    pv_mode, pv_role, pv_aspect = None, "锐喵", "portrait"
    if not notes:
        import pv as _pvmod
        _pvgot = _pvmod.parse_pv_arg(arg)
        if _pvgot:
            _pvtitle, pv_mode, pv_role, pv_aspect = _pvgot
            _starts_pv = bool(re.match(r"\s*(?:PV|pv|ＰＶ)(?![A-Za-z])", arg))
            _d, _m = _pvmod.find_archive(_pvtitle) if _pvtitle else (None, None)
            # PV+风格/歌词词=点唱新歌; PV+纯歌名没存档=报错提示
            _new_song = bool(re.search(
                r"古风|搖滾|摇滚|抒情|兒歌|儿歌|流行|中國風|中国风|带伴奏|"
                r"歌词[:：]|唱一首|新歌", _pvtitle))
            if (_starts_pv and not _new_song) or not _pvtitle or _d:
                return send_pv(ctx, _pvtitle, pv_mode, pv_role, lang, pv_aspect)
            arg = _pvtitle  # 点唱主题带 PV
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
    # 结合模式(2026-12-22锐锐定): 带伴奏显式选项, 默认纯干声。
    # /唱歌 带伴奏 主题 或自然语言「带伴奏唱」; Suno档本身完整编曲不叠。
    accompaniment = bool(ctx.get("accompaniment_file"))  # 默认纯干声(2026-12-27定版取代文件/PV默认带): 明确说带伴奏或发了伴奏文件才带
    accompaniment_density = None
    if engine == "local":
        # 伴奏密度(2026-12-25): 带伴奏清淡/伴奏丰富 等写法先摘密度,
        # 摘到密度即视为要伴奏; 再走原带伴奏开关解析。
        import arrange as _arr_density
        # 只认带「伴奏」前缀/英文写法, 裸「清淡/丰富」可能是歌名主题不摘
        _density, _arg_density = (None, arg)
        if re.search(r"伴奏\s*(?:清淡|淡|丰富|豐富|满|滿)"
                     r"|\b(?:light|rich|full)\s+accompaniment\b", arg, re.I):
            _density, _arg_density = _arr_density.extract_density(arg)
        if _density:
            accompaniment_density = _density
            accompaniment = True
            arg = _arg_density
    if engine == "local" and re.search(
            r"带伴奏|帶伴奏|有伴奏|伴奏版|伴奏付き|with accompaniment|(?:^|\s)伴奏(?=\s|$)", arg, re.I):
        accompaniment = True
        arg = re.sub(r"带伴奏|帶伴奏|有伴奏|伴奏版|伴奏付き|with accompaniment|(?:^|\s)伴奏(?=\s|$)",
                     " ", arg, flags=re.I).strip(" ，,、")
    # 纯干声追加版 (2026-12-22 锐锐定): 上一首带伴奏时说干声版,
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
    gate_type = "sing_suno" if engine == "suno" else "sing_local"
    if engine == "suno" and not ctx.get("internal"):
        # Suno档权限走生成设置 sing_suno(默认指定的人); 放开给所有人后
        # 普通人也能点, 冷却/每日上限在下面 gate 里按档记账。
        import generation_gate as _gg0
        _who = _gg0.load_cfg()["sing_suno"]["who"]
        if _who == "off":
            return {"ok": True, "text": "Suno唱歌暂时关着，先用本地音源版吧，直接 /唱歌 主题 就行。"}
        if _who == "designated" and not designated:
            return {"ok": True, "text": T["denied"]}
    lyrics, theme, style, gender = parse_arg(arg, strip_style=(engine == "suno"))
    if notes and not lyrics:
        lyrics = "".join(n[0] for n in notes)
    if display_lyrics:
        lyrics = display_lyrics  # 展示版人名原样; notes 里是演唱发音
    # 伴奏加减法复用 (2026-12-22 锐锐定): 没给新主题/歌词、只追加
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
    # 描述处理(2026-12-22 最优解): 修饰词调速/情绪, 描述凝练标题,
    # 明确主题/歌名原样, 描述原文作歌词素材不上书名号。
    # 只给风格/音源/带伴奏没给主题(/唱歌 古风、追问只回「三色零歌」
    # 或「带伴奏」): 随意发挥直接唱, 不要重发子菜单(2026-12-22 锐锐定)。
    import desc_title
    _style_mood = {"erge": "cheerful", "rock": "fiery",
                   "shuqing": "lyrical"}.get(local_style) \
        if _style_explicit else None
    _def_title = {"zh": "好心情", "zh-tw": "好心情", "ja": "いい気分", "en": "Good Mood"}.get(lang, "好心情")
    if theme:
        info = desc_title.analyze(theme, default_title=_def_title,
                                  default_theme=_def_title,
                                  style_mood=_style_mood)
    elif not lyrics and (_voice_explicit or _style_explicit or accompaniment
                         or target_lang or engine == "suno" or gender == 1):
        info = desc_title.analyze("", default_title=_def_title,
                                  default_theme=_def_title,
                                  style_mood=_style_mood)
    else:
        info = None
    if not lyrics and info is None:
        import local_sing as _ls_usage
        return {"ok": True,
                "text": T["usage"].format(
                    default_voice=_ls_usage.VOICES[_ls_usage.default_voice()]["name"]),
                "prompt_cmd": "唱歌", "page": "sing_usage", "lang": lang}
    desc = theme
    bpm_delta, moods = 0, []
    if info is not None:
        theme = info["theme"]
        if lang in ("ja", "en") and not info.get("explicit") and \
                not re.search(r"[\u3040-\u30ffA-Za-z]", info.get("title") or ""):
            info = dict(info, title=_def_title)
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
                             else desc,
                             title=info["title"] if info else None,
                             moods=moods)
    # 生成设置门禁(分档): 本地所有人冷却3分/Suno指定的人(配置), 指定的人不受限,
    # internal=锐喵主动唱(怼人)不受拦。
    gate_res = None
    if not ctx.get("internal"):
        import generation_gate as gg
        gate_res = gg.gate(gate_type, uid, group_key, platform, designated)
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
    if ctx.get("title"):
        title = str(ctx["title"])
    elif reuse_meta is not None:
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
           "accompaniment_density": accompaniment_density
           or ctx.get("accompaniment_density"),
           "accompaniment_file": ctx.get("accompaniment_file") or "",
           "accompaniment_tracks": ctx.get("accompaniment_tracks") or [],
           "accompaniment_source": ctx.get("accompaniment_source") or "",
           "target_lang": target_lang,
           "reuse_from": (reuse_meta or {}).get("id") or "",
           "pv_mode": pv_mode, "pv_role": pv_role, "pv_aspect": pv_aspect,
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
        gg.record_only(gate_type, uid, group_key, platform, designated)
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
    else:
        accepted = sing_wait_text(lang, title, lyrics, ahead, ctx,
                                  engine=engine,
                                  accompaniment=job["accompaniment"],
                                  pv_mode=pv_mode, notes=notes,
                                  theme=theme)
    # 2026-12-22 锐锐改: 不能主动发言的群也发等待提示(被动回复占1次,
    # 结果预留1次), 不再清空 accepted; 同日补超时说明(只 proactive
    # !=ok 的 QQ 群, 见 wait_timeout_note)。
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


# ---------------- 唱歌 PV (2026-12-26 锐锐批准) ----------------
# /唱歌 PV [歌名] [字幕档] [角色 名]: 存档做 PV 异步合成补发;
# 点唱带 PV: job 带 pv_mode/pv_role, 音频先发, run_job 后补 PV。
# 角色默认锐喵立绘差分, 换角色图库/头像/生图参考, 无库存明说降级 (pv.py)。
def _pv_send_video(ctx, path, text):
    platform = str(ctx.get("platform") or "qq").lower()
    group_key = str(ctx.get("group_key") or "")
    group_kind = ctx.get("group_kind") or "group"
    if platform == "qq":
        if group_kind == "c2c":
            if not ctx.get("is_owner"):
                return False
            qq_cli(["notify-owner"], stdin_text=text)
            return qq_cli(["send-owner-file", "--file", path], stdin_text=text)
        if ctx.get("proactive") == "ok":
            return qq_cli(["send-group-video", group_key, "--file", path],
                          stdin_text=text)
        if ctx.get("msg_id"):
            return qq_cli(["send-video", "--reply-to", ctx["msg_id"],
                           "--file", path], stdin_text=text)
        return qq_cli(["send-group-video", group_key, "--file", path],
                      stdin_text=text)
    job = {"id": uuid.uuid4().hex[:12], "platform": platform,
           "group_key": group_key, "group_kind": group_kind, "title": ""}
    queue_entry(job, text, None, file_path=path)
    return True


def pv_worker(job_path):
    job = json.load(open(job_path, encoding="utf-8"))
    ctx, title = job["ctx"], job.get("title") or ""
    try:
        import pv as _pv
        d, meta = _pv.find_archive(title)
        if not d:
            _pv_send_video(ctx, "", f"没找到《{title}》的存档，PV 没做成。") \
                if False else None
            return
        _aspect = job.get("aspect") or "portrait"
        out, notes, _n = _pv.render_pv(d, meta, job.get("mode") or "pv",
                                       role=job.get("role") or "锐喵",
                                       aspect=_aspect)
        out = export_named(out, meta.get("title") or title,
                           "PV横屏" if _aspect == "landscape" else "PV")
        text = f"🎬《{meta.get('title') or title}》PV 好啦"
        extra = [n for n in notes if "降级" in n or "徽章" in n]
        if extra:
            text += "（" + "；".join(extra) + "）"
        _pv_send_video(ctx, out, text)
        # 投稿文案附后: 抖音/B站标题简介标签, 可复制单独成行
        try:
            copy_text = _pv.post_copy(meta, job.get("role") or "锐喵",
                                          job.get("aspect") or "portrait")
            with open(os.path.join(d, "pv_post.txt"), "w",
                      encoding="utf-8") as f:
                f.write(copy_text)
            if ctx.get("platform") == "qq":
                if ctx.get("group_kind") == "c2c":
                    if ctx.get("is_owner"):
                        qq_cli(["notify-owner"], stdin_text=copy_text)
                elif ctx.get("proactive") == "ok":
                    qq_cli(["send-group", ctx.get("group_key") or ""],
                           stdin_text=copy_text)
                elif ctx.get("msg_id"):
                    qq_cli(["send-group-reply", ctx.get("group_key") or "",
                            ctx["msg_id"]], stdin_text=copy_text)
            else:
                _j = {"id": uuid.uuid4().hex[:12],
                      "platform": ctx.get("platform") or "",
                      "group_key": ctx.get("group_key") or "",
                      "group_kind": ctx.get("group_kind") or "group",
                      "title": ""}
                queue_entry(_j, copy_text, None)
        except Exception as e:
            log("pv post copy fail", type(e).__name__)
    except Exception as e:
        log("pv worker exception", type(e).__name__, str(e)[:200])


def send_pv(ctx, title, mode, role, lang, aspect="portrait"):
    """存档 PV 入口: 校验存档后异步合成, 先回等待提示。"""
    import pv as _pv
    d, meta = _pv.find_archive(title)
    if not d:
        return {"ok": True,
                "text": (f"没找到《{title}》的存档哦，先 /唱歌 唱一首，"
                         "或 /唱歌 PV 做最近一首。") if title else
                        "还没有唱歌存档，先 /唱歌 唱一首再做 PV。"}
    real_title = meta.get("title") or title
    if os.environ.get("SING_NO_SPAWN"):
        return {"ok": True, "text": f"🎬 在做《{real_title}》的 PV 了",
                "pv_title": real_title, "pv_mode": mode, "pv_role": role,
                "pv_aspect": aspect}
    jobs = os.path.join(DATA, "pv_jobs")
    os.makedirs(jobs, exist_ok=True)
    jp = os.path.join(jobs, uuid.uuid4().hex[:12] + ".json")
    with open(jp, "w", encoding="utf-8") as f:
        json.dump({"ctx": ctx, "title": real_title, "mode": mode,
                   "role": role, "aspect": aspect}, f, ensure_ascii=False)
    os.chmod(jp, 0o600)
    logf = open(os.path.join(DATA, "sing_worker.log"), "a", encoding="utf-8")
    subprocess.Popen([sys.executable, os.path.abspath(__file__),
                      "pv-worker", jp], stdin=subprocess.DEVNULL,
                     stdout=logf, stderr=logf, start_new_session=True, cwd=BASE)
    sub = _pv.SUB_MODES.get(mode, "PV字幕")
    return {"ok": True,
            "text": f"🎬 在做《{real_title}》的 PV 了（{sub}，{'横屏16:9' if aspect == 'landscape' else '竖屏9:16'}，角色{role}），"
                    "合成要一会儿，好了发视频~"}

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
    elif kind == "midi" or label == "MIDI":
        text = f"🎼《{meta.get('title')}》的{lang_label}{label}"
    else:
        _vname, _credit = _actual_voice_credit(meta)
        text = f"🎼《{meta.get('title')}》的{lang_label}{label}，音源 {_vname}。{_credit}"
    r = _send_file_to_ctx(ctx, path, text, meta.get("title") or "", lang_label)
    if os.environ.get("SING_NO_SPAWN"):
        r["target_lang"] = target_lang
    return r

# ---------------- worker(后台生成+投递) ----------------
def log(*a):
    print(datetime.now(TZ).strftime("%m-%d %H:%M:%S"), *a, flush=True)

def music_client(*args, timeout=90):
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

def qq_cli_status(args, stdin_text=None):
    """返回 sent/uncertain/failed。uncertain=网络异常服务端可能已收。"""
    try:
        out = subprocess.run(["node", os.path.join(BASE, "qq.mjs"), *args],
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
        lines = open(os.path.join(BASE, "data/sent_messages.jsonl"),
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
    返回 True 不再发失败文案刷屏(2026-12-22锐锐定)。"""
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
            # 被动群也补完成提示与主动群对齐 (2026-12-22 锐锐定):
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
        # 复用版不单独发完成提示 (2026-12-22 锐锐指出多了条):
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
    # 失败提示去重(2026-12-23): 连着重试失败时同群同文案
    # 10 分钟只发一次, 不刷屏重复同一句。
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
    # slow_reclaimed 无限回收重派(2026-12-22 修)。成功/失败文案都已发,
    # 任务已结案, 按 msg_id dismiss。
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
        ok = deliver(job, dest, job["lyrics"])
        if job.get("pv_mode"):
            # 音频先发, PV 补发: 用刚唱完的存档合成
            try:
                _ctx = {"platform": job["platform"], "group_key": job["group_key"],
                        "group_kind": job["group_kind"],
                        "is_owner": job.get("is_owner"),
                        "msg_id": job.get("msg_id") or "",
                        "proactive": job.get("proactive") or "unknown"}
                send_pv(_ctx, meta.get("title") or job["title"],
                        job["pv_mode"], job.get("pv_role") or "锐喵",
                        job["lang"], job.get("pv_aspect") or "portrait")
            except Exception as e:
                log(job["id"], "pv spawn fail", type(e).__name__)
        return ok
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

# ---------------- 带文件唱歌 (2026-12-26 Yumeyo ciqing2.mid 变傻修复) ----------------
# @唱歌 带 MIDI/mp3(或刚发过文件再 @唱歌): 直接读文件唱, 不回通用追问。
# MIDI: 列轨道挑主旋律(非鼓轨/音符数/音域/单音性), 歌词 meta 优先,
# 其次 arg 歌词, 都没有用「啦」哼唱并一句问歌名。mp3 优先级降低
# (2026-12-27 锐锐定): 先认歌名(文件名/ID3/话里歌名)找工程/MIDI
# 照谱唱, 找不到带歌词的谱再降级音高跟踪粗扒; 明说直接扒才跳过找谱。

def _vlq(buf, i):
    v = 0
    while True:
        b = buf[i]; i += 1
        v = (v << 7) | (b & 0x7f)
        if not b & 0x80:
            return v, i

def parse_midi(path):
    buf = open(path, "rb").read()
    if buf[:4] != b"MThd":
        raise ValueError("不是 MIDI 文件")
    hlen = int.from_bytes(buf[4:8], "big")
    fmt, ntrk, div = int.from_bytes(buf[8:10], "big"), int.from_bytes(buf[10:12], "big"), int.from_bytes(buf[12:14], "big")
    if div & 0x8000:
        div = 480
    i = 8 + hlen
    tracks, tempo = [], 500000
    for _ in range(ntrk):
        if buf[i:i+4] != b"MTrk":
            break
        tlen = int.from_bytes(buf[i+4:i+8], "big")
        end, j = i + 8 + tlen, i + 8
        tick, status, name, notes, lyrics, active, programs = 0, 0, "", [], [], {}, {}
        while j < end:
            dt, j = _vlq(buf, j); tick += dt
            if buf[j] & 0x80:
                status = buf[j]; j += 1
            if status == 0xFF:
                mtype = buf[j]; j += 1
                mlen, j = _vlq(buf, j)
                data = buf[j:j+mlen]; j += mlen
                if mtype == 0x03:
                    name = data.decode("utf-8", "ignore") or data.decode("gbk", "ignore")
                elif mtype == 0x05:
                    lyrics.append((tick, data.decode("utf-8", "ignore")))
                elif mtype == 0x51 and mlen == 3:
                    tempo = int.from_bytes(data, "big")
            elif status in (0xF0, 0xF7):
                mlen, j = _vlq(buf, j); j += mlen
            else:
                hi, ch = status & 0xF0, status & 0x0F
                nbytes = 1 if hi in (0xC0, 0xD0) else 2
                d1 = buf[j]; d2 = buf[j+1] if nbytes == 2 else 0; j += nbytes
                if hi == 0xC0:
                    programs[ch] = d1
                elif hi == 0x90 and d2 > 0:
                    active.setdefault((ch, d1), []).append(tick)
                elif hi == 0x80 or (hi == 0x90 and d2 == 0):
                    st = active.get((ch, d1), [])
                    if st:
                        s0 = st.pop(0)
                        notes.append({"start": s0 / div, "dur": max((tick - s0) / div, 0.125),
                                      "pitch": d1, "ch": ch})
        tracks.append({"name": name, "notes": sorted(notes, key=lambda n: n["start"]),
                       "lyrics": lyrics, "programs": programs})
        i = end
    return {"tracks": _split_tracks_by_channel(tracks),
            "bpm": round(60000000 / tempo) if tempo else 120}

def _split_tracks_by_channel(tracks):
    """TYPE 0 (及一轨多通道) 按通道拆轨 (2026-12-27 江南全曲版
    TYPE0 十五通道挤一轨, 不拆就挑不出主旋律、伴奏也抽不了)。
    单通道轨原样; 歌词 meta 无通道信息, 拆轨时挂到最像人声的
    通道轨 (单音性/音区/音符数), 不每轨都挂。"""
    out = []
    for tr in tracks:
        chs = sorted({n["ch"] for n in tr["notes"]})
        if len(chs) <= 1:
            out.append(tr); continue
        subs = []
        for ch in chs:
            subs.append({
                "name": (tr["name"] + f" ch{ch + 1}").strip()
                        if tr["name"] else "",
                "notes": [n for n in tr["notes"] if n["ch"] == ch],
                "lyrics": [],
                "programs": {ch: (tr.get("programs") or {}).get(ch, 0)}})
        if tr.get("lyrics"):
            def _vocalish(t):
                ns = sorted(t["notes"], key=lambda n: n["start"])
                if len(ns) < 8 or ns[0]["ch"] == 9:
                    return -1
                med = sorted(n["pitch"] for n in ns)[len(ns) // 2]
                overlap = sum(1 for a, b in zip(ns, ns[1:])
                              if b["start"] < a["start"] + a["dur"] - 0.01)
                mono = 1 - overlap / max(len(ns) - 1, 1)
                return mono * 50 + min(len(ns), 200) / 10 \
                    - abs(med - 67)
            best = max(subs, key=_vocalish)
            if _vocalish(best) > 0:
                best["lyrics"] = tr["lyrics"]
        out.extend(subs)
    return out

_MAINLINE_RE = re.compile(r"main[\s_-]?line|主旋律线", re.I)

def _is_mainline_name(name):
    """mainline=主旋律轨/主旋律文件(2026-12-26 Yumeyo《明月天涯》有
    mainline 没 vsqx): 文件名或轨道名带 mainline 优先认作主旋律。"""
    return bool(_MAINLINE_RE.search(name or ""))

# GM 音色大类: 贝斯/鼓组类音色轨基本不是主旋律, 钢琴/弦乐伴奏次之
_BASS_PROGRAMS = set(range(32, 40))
_PAD_PROGRAMS = set(range(88, 96)) | set(range(48, 56))

def score_melody_tracks(tracks, filename=""):
    """主旋律轨判定 (2026-12-26 锐锐定音轨尽量用准): 每轨打分带理由,
    mainline 优先, 歌词 meta/旋律名强信号, 单音性/音域中位/覆盖时长/
    音高变化加分, 贝斯音色/低音区/和弦叠音/同音重复扣分。
    返回 [(score, idx, track, reasons)] 降序。"""
    spans = []
    for tr in tracks:
        ns = [n for n in tr["notes"] if n["ch"] != 9]
        spans.append(max((n["start"] + n["dur"] for n in ns), default=0))
    max_span = max(spans) or 1
    out = []
    for idx, tr in enumerate(tracks):
        notes = sorted([n for n in tr["notes"] if n["ch"] != 9],
                       key=lambda n: n["start"])
        if len(notes) < 4:
            continue
        pitches = [n["pitch"] for n in notes]
        median = sorted(pitches)[len(pitches) // 2]
        overlap = sum(1 for a, b in zip(notes, notes[1:])
                      if b["start"] < a["start"] + a["dur"] - 0.01)
        mono = 1 - overlap / max(len(notes) - 1, 1)
        uniq = len(set(pitches)) / max(len(pitches), 1)
        cover = spans[idx] / max_span
        score, reasons = 0.0, []
        if _is_mainline_name(tr["name"]):
            score += 60; reasons.append("mainline轨")
        elif re.search(r"melody|vocal|lead|主旋律|旋律|人声|歌声",
                       tr["name"] or "", re.I):
            score += 30; reasons.append("旋律轨名")
        if re.search(r"bass|贝斯|低音|drum|鼓|chord|和弦|伴奏|accomp|pad|弦乐|strings",
                     tr["name"] or "", re.I):
            score -= 35; reasons.append("伴奏类轨名")
        if tr.get("lyrics"):
            score += 25; reasons.append("带歌词")
        score += mono * 35
        if mono > 0.85:
            reasons.append("单音旋律线")
        elif mono < 0.5:
            reasons.append("和弦叠音多")
        score += max(0, 20 - abs(median - 67))
        if median < 52:
            score -= 25; reasons.append("音区太低像贝斯")
        elif 60 <= median <= 76:
            reasons.append("音区在人声范围")
        score += min(len(notes), 240) / 12
        score += cover * 12
        if cover > 0.8:
            reasons.append("贯穿全曲")
        score += min(uniq, 0.5) * 16
        if uniq < 0.06:
            score -= 15; reasons.append("同音重复像节奏轨")
        # TYPE0 拆轨后防误认 (2026-12-27 江南): 单音钢琴轨 421 音
        # 全是同一个音、尺八点缀轨 46 音太稀, 都不该压过萨克斯主旋律
        _dom = max(pitches.count(p) for p in set(pitches)) / len(pitches)
        if _dom >= 0.6:
            score -= 30; reasons.append("同音占绝大多数像单音轨")
        elif _dom >= 0.45:
            score -= 15; reasons.append("同音占比太高")
        if spans[idx] >= 64 and len(notes) / spans[idx] < 0.15 \
                and len(notes) < 80:
            score -= 15; reasons.append("音太稀像点缀轨")
        progs = set((tr.get("programs") or {}).values())
        if progs & _BASS_PROGRAMS:
            score -= 30; reasons.append("贝斯音色")
        elif progs & _PAD_PROGRAMS:
            score -= 8; reasons.append("铺底音色")
        out.append((round(score, 1), idx, tr, reasons))
    return sorted(out, key=lambda x: -x[0])

def pick_melody_track(tracks, filename=""):
    # 文件名带 mainline 且只有一轨有音符: 整份就是主旋律直接认
    if _is_mainline_name(filename):
        cand = [(i, tr) for i, tr in enumerate(tracks)
                if any(n["ch"] != 9 for n in tr["notes"])]
        if len(cand) == 1:
            return cand[0]
    scored = score_melody_tracks(tracks, filename)
    if not scored:
        return None
    return scored[0][1], scored[0][2]

def melody_track_ambiguous(tracks, filename=""):
    """拿不准判定: 前两名分差小且第一名无决定性信号
    (mainline/歌词/旋律名) 时返回候选列表让用户选, 否则 None。"""
    scored = score_melody_tracks(tracks, filename)
    if len(scored) < 2:
        return None
    (s1, i1, t1, r1), (s2, i2, t2, r2) = scored[0], scored[1]
    decisive = {"mainline轨", "带歌词", "旋律轨名"} & set(r1)
    if decisive or s1 - s2 >= 10:
        return None
    return scored[:4]

def track_choice_list(scored):
    lines = []
    for score, idx, tr, reasons in scored:
        nm = ("「" + tr["name"] + "」") if tr.get("name") else ""
        lines.append("第%d轨%s %d音%s" % (
            idx + 1, nm, len(tr["notes"]),
            ("（" + "、".join(reasons[:3]) + "）") if reasons else ""))
    return "；".join(lines)

def parse_track_choice(arg):
    m = re.search(r"第\s*(\d+)\s*轨|track\s*(\d+)", arg or "", re.I)
    if m:
        return int(m.group(1) or m.group(2)) - 1
    return None

_PENDING_FILE = None

def _pending_path():
    return os.path.join(DATA, "sing_pending_file.json")

def save_pending_file(ctx, path, name, arg):
    try:
        os.makedirs(DATA, exist_ok=True)
        data = {}
        if os.path.exists(_pending_path()):
            data = json.load(open(_pending_path(), encoding="utf-8"))
        key = str(ctx.get("uid") or "") + "|" + str(ctx.get("group_key") or "")
        data[key] = {"path": path, "name": name, "arg": arg or "",
                     "at": time.time(), "ctx": {
                         k: ctx.get(k) for k in
                         ("uid", "platform", "group_key", "group_kind",
                          "msg_id", "proactive", "name", "is_owner")}}
        with open(_pending_path(), "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.chmod(_pending_path(), 0o600)
    except Exception:
        pass

def load_pending_file(ctx):
    try:
        data = json.load(open(_pending_path(), encoding="utf-8"))
        key = str(ctx.get("uid") or "") + "|" + str(ctx.get("group_key") or "")
        e = data.get(key)
        if e and time.time() - e.get("at", 0) < 600 and os.path.exists(e["path"]):
            return e
    except Exception:
        pass
    return None

def _pitch_name(midi):
    names = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
    return f"{names[midi % 12]}{midi // 12 - 1}"

def _frac(beats):
    # 量化到 1/16 拍网格(全音符 1/64): OpenUtau 只认二分系分母,
    # limit_denominator 会出 2/9 这类被拒的分数(2026-12-26 vsqx 实测)。
    from fractions import Fraction
    f = Fraction(max(round(beats * 16), 2), 64)
    return f"{f.numerator}/{f.denominator}"  # 整拍不能写"1",OpenUtau只认分数(2026-12-27 Os-宇宙人翻车)

def notes_from_melody(mel, bpm, lyric_chars=None):
    # 截取前 ~42 秒, 移调到音源舒服音域(中位约 F4), 间隙补休止
    mel = sorted(mel, key=lambda n: n["start"])
    t0 = mel[0]["start"]
    max_beats = 42 * bpm / 60
    # 复调钢琴谱(2026-12-26 千本樱 BitMidi 真文件): 同一 onset 多音
    # 取最高音作主旋律线, 不能按文件顺序先到先得(会唱到和声音,
    # 节奏也乱)。单音 mainline 不受影响。
    by_onset = {}
    for n in mel:
        if n["start"] - t0 > max_beats:
            continue
        by_onset.setdefault(round(n["start"], 3), []).append(n)
    picked, last_end = [], t0
    for onset in sorted(by_onset):
        n = max(by_onset[onset], key=lambda x: x["pitch"])
        if picked and n["start"] < last_end - 0.01:
            continue  # 与上一旋律音重叠的装饰音跳过
        picked.append(n); last_end = n["start"] + n["dur"]
    pitches = sorted(n["pitch"] for n in picked)
    median = pitches[len(pitches) // 2]
    shift = round((65 - median) / 12) * 12
    notes, prev_end = [], None
    for k, n in enumerate(picked):
        if prev_end is not None and n["start"] - prev_end >= 0.25:
            notes.append(["R", _pitch_name(n["pitch"] + shift), _frac(min(n["start"] - prev_end, 2))])
        tok = n.get("lyric") or (lyric_chars[k] if lyric_chars and k < len(lyric_chars) else "啦")
        # 时值按到下一 onset 的间距(连奏), 不按 MIDI note-off:
        # 钢琴谱 dur 常比间距短 0.05 拍, 逐音累积会越唱越抢、
        # 跟伴奏错位(2026-12-26 千本樱节奏乱)。大间隙走休止分支。
        nxt = picked[k + 1]["start"] if k + 1 < len(picked) else n["start"] + n["dur"]
        gap_after = nxt - (n["start"] + n["dur"])
        dur = n["dur"] if gap_after >= 0.25 else max(nxt - n["start"], n["dur"])
        notes.append([tok, _pitch_name(max(48, min(84, n["pitch"] + shift))), _frac(min(dur, 4))])
        prev_end = n["start"] + n["dur"]
    return notes

def notes_from_mp3(path):
    """mp3 音高跟踪扒主旋律(粗扒): ffmpeg 解码 + 自相关, 段合并成音符。"""
    import numpy as np
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-ac", "1",
                          "-ar", "16000", "-f", "s16le", "-"],
                         capture_output=True, timeout=60).stdout
    x = np.frombuffer(raw, dtype=np.int16).astype(float) / 32768
    sr, hop, win = 16000, 800, 1600  # 50ms 步进
    frames = []
    for s in range(0, min(len(x) - win, sr * 60), hop):
        seg = x[s:s+win]
        if np.sqrt((seg ** 2).mean()) < 0.02:
            frames.append(None); continue
        seg = seg - seg.mean()
        corr = np.correlate(seg, seg, "full")[win-1:]
        lo, hi = sr // 800, sr // 80
        lag = lo + int(np.argmax(corr[lo:hi]))
        if corr[lag] < 0.3 * corr[0]:
            frames.append(None); continue
        frames.append(round(69 + 12 * np.log2((sr / lag) / 440)))
    # 合并连续同音(允许1帧抖动), 太短丢弃
    segs, cur = [], None
    for idx, p in enumerate(frames):
        if cur and p is not None and abs(p - cur[0]) <= 0:
            cur[2] = idx
        else:
            if cur and cur[2] - cur[1] >= 2:
                segs.append(cur)
            cur = [p, idx, idx] if p is not None else None
    if cur and cur[2] - cur[1] >= 2:
        segs.append(cur)
    if len(segs) < 4:
        raise ValueError("mp3 里没扒到清楚的主旋律")
    bpm = 100
    mel = [{"start": s[1] * 0.05 * bpm / 60, "dur": max((s[2] - s[1] + 1) * 0.05 * bpm / 60, 0.25),
            "pitch": int(s[0]), "ch": 0} for s in segs]
    return mel, bpm

def _pinyin_char(py):
    """拼音音节 -> 同音字(发音用); 展示歌词另行处理。"""
    try:
        import phoneme_map as _pm
        _pm._load()
        rev = {}
        for ch, pys in (_pm._CHAR_PINYIN or {}).items():
            for x in (pys if isinstance(pys, list) else [pys]):
                rev.setdefault(str(x).lower(), ch)
        return rev.get(py.lower(), "啦")
    except Exception:
        return "啦"


def _note_name_to_midi(name):
    m = re.fullmatch(r"([A-Ga-g])([#b]?)(-?\d+)", (name or "").strip())
    if not m:
        return None
    base = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}[m.group(1).upper()]
    acc = {"#": 1, "b": -1, "": 0}[m.group(2)]
    return (int(m.group(3)) + 1) * 12 + base + acc

def merge_project_tracks(tracks):
    """分轨工程合并 (2026-12-27 锐锐定): 有些工程主唱分几轨,
    几个音符在另一轨, 只渲染一轨听感像漏了; 但多个人唱同一旋律
    每轨差不多、只是声源不同, 合并没必要还会叠音。按时间重叠率判:
    - 其它轨音符大多落在主轨音符时段内 (重叠率>=0.5): 同旋律副本/
      和声轨, 不合并;
    - 重叠率<0.5: 补音轨 (主轨休止处填音/分段接力), 只并入没被
      主轨覆盖的音符, 覆盖处不叠。
    tracks: [(label, [(start,dur,pitch,lyric)], voice?)] ->
    (label, notes, voice); 合并了 label 带「+补音轨名」交代。"""
    norm = []
    for tr in tracks:
        label, notes = tr[0], sorted(tr[1])
        voice = tr[2] if len(tr) > 2 else ""
        if notes:
            norm.append((label, notes, voice))
    if not norm:
        return "", [], ""
    # 主轨: 音符最多, 同数时真实歌词多的优先
    def _real(notes):
        return sum(1 for n in notes
                   if (n[3] or "").strip() not in _PLACEHOLDER_LYRICS)
    norm.sort(key=lambda x: (len(x[1]), _real(x[1])), reverse=True)
    label, merged, voice = norm[0][0], list(norm[0][1]), norm[0][2]
    merged_labels = []
    for olabel, onotes, _ovoice in norm[1:]:
        intervals = [(n[0], n[0] + n[1]) for n in merged]
        def _covered(note):
            s, e = note[0], note[0] + note[1]
            return any(s < ie - 0.05 and e > is_ + 0.05
                       for is_, ie in intervals)
        covered = [n for n in onotes if _covered(n)]
        overlap = len(covered) / len(onotes) if onotes else 1.0
        if overlap >= 0.5:
            continue  # 同旋律副本/和声: 不合并
        fill = [n for n in onotes if not _covered(n)]
        # 主轨带歌词时补音轨也须带歌词, 防 MusicXML 钢琴等乐器轨
        # 在主轨休止处填音被误并成人声
        if _real(norm[0][1]) and _real(fill) < len(fill) / 2:
            continue
        # 补音须像人声: 音域外占多数的多半是乐器轨, 不并
        in_range = [n for n in fill if 40 <= n[2] <= 88]
        if len(in_range) < max(1, len(fill) // 2):
            continue
        merged.extend(in_range)
        merged_labels.append(olabel)
    merged.sort()
    # 去同 onset 重复 (主轨优先已在前), 重叠时值截到下一音 onset,
    # 免顺序渲染时序漂移
    dedup = []
    for n in merged:
        if dedup and abs(n[0] - dedup[-1][0]) < 0.06:
            continue
        dedup.append(list(n))
    for i in range(len(dedup) - 1):
        gap = dedup[i + 1][0] - dedup[i][0]
        if gap > 0:
            dedup[i][1] = min(dedup[i][1], gap) if dedup[i][1] > gap \
                else dedup[i][1]
            dedup[i][1] = max(dedup[i][1], 0.0625)
    notes = [tuple(n) for n in dedup]
    if merged_labels:
        label = label + "+" + "+".join(
            f"补音轨「{x}」" for x in merged_labels)
    return label, notes, voice

def _parse_svp(path):
    data = json.loads(open(path, encoding="utf-8", errors="ignore").read())
    bpm = 120
    for t in ((data.get("time") or {}).get("tempo") or []):
        bpm = round(t.get("bpm") or 120); break
    BLICK = 705600000  # 1 四分音符
    tracks = []
    for tr in data.get("tracks") or []:
        notes = []
        groups = [tr.get("mainGroup") or {}]
        for ref in tr.get("groups") or []:
            groups.append(ref.get("group") or {})
        for g in groups:
            off = g.get("onset") or 0
            for n in g.get("notes") or []:
                notes.append(((off + (n.get("onset") or 0)) / BLICK,
                              (n.get("duration") or BLICK) / BLICK,
                              int(n.get("pitch") or 60),
                              str(n.get("lyrics") or "啦").strip() or "啦"))
        if notes:
            voice = ((tr.get("mainRef") or {}).get("database") or {}).get("name") or ""
            tracks.append((tr.get("name") or "人声轨", sorted(notes), voice))
    if not tracks:  # library 里找
        for g in data.get("library") or []:
            notes = [((n.get("onset") or 0) / BLICK, (n.get("duration") or BLICK) / BLICK,
                      int(n.get("pitch") or 60), str(n.get("lyrics") or "啦").strip() or "啦")
                     for n in g.get("notes") or []]
            if notes:
                tracks.append((g.get("name") or "人声轨", sorted(notes), ""))
    if not tracks:
        raise ValueError("Synthesizer V 工程里没找到音符")
    label, notes, voice = merge_project_tracks(tracks)
    return bpm, label, notes, voice

def _parse_ccs(path):
    # CeVIO .ccs/.ccst XML: Unit Category=SingerSong > Song > Score > Note
    # Clock/Duration 以 960/四分音符计, PitchStep 0=C, PitchOctave 4=C4。
    import xml.etree.ElementTree as ET
    root = ET.parse(path).getroot()
    def tag(e): return e.tag.split("}")[-1]
    bpm, tracks = 120, []
    for unit in root.iter():
        if tag(unit) != "Unit" or unit.get("Category") not in (None, "SingerSong"):
            continue
        notes, voice = [], unit.get("CastId") or ""
        for e in unit.iter():
            if tag(e) == "Sound" and e.get("Tempo"):
                bpm = round(float(e.get("Tempo")))
            elif tag(e) == "Note" and e.get("Clock") is not None:
                step = int(e.get("PitchStep") or 0)
                octave = int(e.get("PitchOctave") or 4)
                lyric = (e.get("Lyric") or "啦").strip() or "啦"
                if lyric == "ー":
                    lyric = "-"
                notes.append((int(e.get("Clock")) / 960,
                              int(e.get("Duration") or 960) / 960,
                              (octave + 1) * 12 + step, lyric))
        if notes:
            tracks.append((unit.get("Name") or "CeVIO人声轨", sorted(notes), voice))
    if not tracks:
        raise ValueError("CeVIO 工程里没找到 SingerSong 音符(纯 Talk 轨唱不了)")
    label, notes, voice = merge_project_tracks(tracks)
    return bpm, label, notes, voice

def _parse_ds(path):
    # DiffSinger .ds JSON: 段列表, note_seq 音名/rest, note_dur 秒,
    # text 歌词, note_slur=1 为延音。秒换拍按 120 BPM 基准(时值比例不变)。
    data = json.loads(open(path, encoding="utf-8", errors="ignore").read())
    segs = data if isinstance(data, list) else [data]
    bpm, notes = 120, []
    for seg in segs:
        names = str(seg.get("note_seq") or "").split()
        durs = [float(x) for x in str(seg.get("note_dur") or "").split()]
        slurs = str(seg.get("note_slur") or "").split()
        text = [c for c in str(seg.get("text") or "") if not c.isspace()]
        t = float(seg.get("offset") or 0) * bpm / 60
        k = 0
        for i, nm in enumerate(names):
            dur_s = durs[i] if i < len(durs) else 0.5
            dur = dur_s * bpm / 60
            if nm.lower() == "rest":
                t += dur; continue
            pitch = _note_name_to_midi(nm.split("/")[0])
            if pitch is None:
                t += dur; continue
            if i < len(slurs) and slurs[i] == "1" and notes:
                lyric = "-"
            else:
                lyric = text[k] if k < len(text) else "啦"; k += 1
            notes.append((t, dur, pitch, lyric)); t += dur
    if not notes:
        raise ValueError("DiffSinger .ds 里没找到 note_seq 音符")
    return bpm, "DiffSinger轨", sorted(notes), ""

def _parse_musicxml(path, name):
    # MusicXML (.musicxml/.xml/.mxl): NEUTRINO 谱同款。第一 part 第一 voice,
    # divisions 换算拍, lyric/text 歌词, tie 续音当延音。
    import xml.etree.ElementTree as ET
    if name.lower().endswith(".mxl"):
        import zipfile
        with zipfile.ZipFile(path) as z:
            cand = [n for n in z.namelist()
                    if n.lower().endswith((".musicxml", ".xml"))
                    and "container" not in n.lower()]
            if not cand:
                raise ValueError("mxl 里没找到乐谱 XML")
            root = ET.fromstring(z.read(cand[0]))
    else:
        root = ET.parse(path).getroot()
    def tag(e): return e.tag.split("}")[-1]
    def find(e, t):
        for c in e:
            if tag(c) == t:
                return c
        return None
    def text(e, t, default=None):
        c = find(e, t) if e is not None else None
        return c.text.strip() if c is not None and c.text else default
    bpm, notes = 120, []
    parts = [e for e in root.iter() if tag(e) == "part"]
    if not parts:
        raise ValueError("MusicXML 里没找到 part")
    # 各 part 当一轨: 主旋律+补音 part 合并, 同旋律/和声不并
    tracks = []
    for pi, part in enumerate(parts):
        divisions, pos, pnotes = 1, 0.0, []
        for e in part.iter():
            if tag(e) == "divisions":
                divisions = int(e.text or 1)
            elif tag(e) == "sound" and e.get("tempo"):
                bpm = round(float(e.get("tempo")))
            elif tag(e) == "backup":
                pos -= int(text(e, "duration", "0")) / divisions
            elif tag(e) == "forward":
                pos += int(text(e, "duration", "0")) / divisions
            elif tag(e) == "note":
                dur = int(text(e, "duration", "0") or 0) / divisions
                if find(e, "chord") is not None:
                    continue  # 和弦叠音只留第一音
                if find(e, "rest") is not None or find(e, "grace") is not None:
                    pos += dur; continue
                pitch_el = find(e, "pitch")
                if pitch_el is None:
                    pos += dur; continue
                step = text(pitch_el, "step", "C")
                alter = int(float(text(pitch_el, "alter", "0") or 0))
                octave = int(text(pitch_el, "octave", "4"))
                pitch = (octave + 1) * 12 + {"C":0,"D":2,"E":4,"F":5,"G":7,"A":9,"B":11}[step] + alter
                lyric = "啦"
                for ly in e:
                    if tag(ly) == "lyric":
                        lyric = text(ly, "text", lyric) or lyric
                tied = any(tag(t) == "tie" and t.get("type") == "stop"
                           for t in e.iter())
                pnotes.append((pos, max(dur, 0.125), pitch, "-" if tied else lyric))
                pos += dur
        if pnotes:
            tracks.append((f"乐谱轨{pi + 1}", sorted(pnotes)))
    if not tracks:
        raise ValueError("MusicXML 里没找到音符")
    label, notes, _v = merge_project_tracks(tracks)
    return bpm, label, notes, ""

def _parse_ust(path):
    # UTAU .ust 文本: [#NNNN] Length(480/拍) Lyric NoteNum, Tempo= 速度
    raw = open(path, "rb").read()
    for enc in ("utf-8", "shift_jis", "gbk"):
        try:
            text = raw.decode(enc); break
        except Exception:
            text = raw.decode("utf-8", "ignore")
    bpm, notes, pos, cur = 120, [], 0.0, None
    def flush():
        nonlocal pos
        if cur and cur.get("lyric") not in (None, "R", "r"):
            notes.append((pos, cur["length"] / 480, cur["pitch"], cur["lyric"]))
        if cur:
            pos += cur["length"] / 480
    for line in text.splitlines():
        line = line.strip()
        if re.fullmatch(r"\[#\d+\]", line):
            flush(); cur = {"length": 480, "lyric": "啦", "pitch": 60}; continue
        if line.startswith("[#"):
            flush(); cur = None; continue
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        if k == "Tempo" and v:
            try: bpm = round(float(v))
            except Exception: pass
        elif cur is not None and k == "Length":
            cur["length"] = int(float(v or 480))
        elif cur is not None and k == "Lyric":
            cur["lyric"] = v.strip() or "啦"
        elif cur is not None and k == "NoteNum":
            cur["pitch"] = int(v or 60)
    flush()
    if not notes:
        raise ValueError("UST 里没找到音符")
    return bpm, "UTAU人声轨", sorted(notes), ""

def _parse_acep(path):
    # ACE Studio .acep: zip 容器或外层 JSON content=zstd+base64。
    # 递归找音符数组(pitch+start), 读不了如实报错不装。
    import base64, zipfile
    docs = []
    raw = open(path, "rb").read()
    if raw[:2] == b"PK":
        with zipfile.ZipFile(path) as z:
            for n in z.namelist():
                try:
                    docs.append(json.loads(z.read(n).decode("utf-8", "ignore")))
                except Exception:
                    pass
    else:
        outer = json.loads(raw.decode("utf-8", "ignore"))
        content = outer.get("content") if isinstance(outer, dict) else None
        if isinstance(content, str):
            blob = base64.b64decode(content)
            try:
                import zstandard
                blob = zstandard.ZstdDecompressor().decompress(blob, max_output_size=64 << 20)
            except ImportError:
                r = subprocess.run(["zstd", "-d", "-c"], input=blob,
                                   capture_output=True, timeout=30)
                if r.returncode != 0:
                    raise ValueError("ACE 工程是 zstd 容器, 这边没 zstd 解不了, 导出 MIDI 发我")
                blob = r.stdout
            docs.append(json.loads(blob.decode("utf-8", "ignore")))
        else:
            docs.append(outer)
    bpm, best = 120, []
    def walk(o):
        nonlocal bpm, best
        if isinstance(o, dict):
            if isinstance(o.get("bpm"), (int, float)):
                bpm = round(o["bpm"])
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            cand = [x for x in o if isinstance(x, dict)
                    and ("pitch" in x or "note" in x)
                    and ("start" in x or "pos" in x or "onset" in x)]
            if len(cand) >= 4 and len(cand) > len(best):
                best = cand
            for v in o:
                walk(v)
    for d in docs:
        walk(d)
    if not best:
        raise ValueError("ACE 工程里没找到音符数组, 导出 MIDI 发我")
    notes = []
    for n in best:
        start = n.get("start", n.get("pos", n.get("onset", 0))) or 0
        dur = n.get("dur", n.get("duration", n.get("length", 480))) or 480
        notes.append((start / 480, dur / 480, int(n.get("pitch", n.get("note", 60))),
                      str(n.get("lyric") or n.get("text") or "啦").strip() or "啦"))
    return bpm, "ACE人声轨", sorted(notes), ""

def _parse_vsq(path):
    """旧 VOCALOID2 .vsq: SMF 容器, 音符歌词在 text meta 的 DM: 段
    (INI 形, Shift_JIS)。EventList tick=ID#, [ID#] Type=Anote/Length/
    Note#/LyricHandle, [h#] L0="da","d a"。2026-12-27 Vocaloader
    千本桜 VSQ 真查后补齐, 不再标不支持。"""
    buf = open(path, "rb").read()
    if buf[:4] != b"MThd":
        raise ValueError("不是 VSQ 文件")
    hlen = int.from_bytes(buf[4:8], "big")
    ntrk = int.from_bytes(buf[10:12], "big")
    div = int.from_bytes(buf[12:14], "big") or 480
    if div & 0x8000:
        div = 480
    i = 8 + hlen
    bpm, tracks = 120, []
    for _ in range(ntrk):
        if buf[i:i+4] != b"MTrk":
            break
        tlen = int.from_bytes(buf[i+4:i+8], "big")
        end, j = i + 8 + tlen, i + 8
        tick, status, dm = 0, 0, []
        while j < end:
            dt, j = _vlq(buf, j); tick += dt
            if buf[j] & 0x80:
                status = buf[j]; j += 1
            if status == 0xFF:
                mtype = buf[j]; j += 1
                mlen, j = _vlq(buf, j)
                data = buf[j:j+mlen]; j += mlen
                if mtype == 0x01 and data.startswith(b"DM:"):
                    dm.append(data[8:])
                elif mtype == 0x51 and mlen == 3:
                    bpm = round(60000000 / int.from_bytes(data, "big")) or bpm
            elif status in (0xF0, 0xF7):
                mlen, j = _vlq(buf, j); j += mlen
            else:
                hi = status & 0xF0
                j += 1 if hi in (0xC0, 0xD0) else 2
        i = end
        if not dm:
            continue
        text = b"".join(dm).decode("shift_jis", "ignore")
        secs, cur = {}, None
        for line in text.splitlines():
            line = line.strip()
            mm = re.match(r"\[(.+)\]$", line)
            if mm:
                cur = mm.group(1); secs.setdefault(cur, {}); continue
            if cur and "=" in line:
                k, v = line.split("=", 1)
                secs[cur][k.strip()] = v.strip()
        events = secs.get("EventList") or {}
        notes = []
        for tick_s, eid in events.items():
            ev = secs.get(eid) or {}
            if ev.get("Type") != "Anote":
                continue
            handle = secs.get(ev.get("LyricHandle") or "") or {}
            lyric = "啦"
            mm = re.match(r'"([^"]*)"', handle.get("L0") or "")
            if mm and mm.group(1):
                lyric = mm.group(1)
                if re.fullmatch(r"[A-Za-z']+", lyric):
                    try:
                        import phoneme_map as _pm
                        lyric = _pm.romaji_to_kana(lyric.lower()) or lyric
                    except Exception:
                        pass
            try:
                notes.append((int(tick_s) / div,
                              max(int(ev.get("Length") or div), 1) / div,
                              int(ev.get("Note#") or 60), lyric))
            except ValueError:
                continue
        if notes:
            name = (secs.get("Common") or {}).get("Name") or "人声轨"
            tracks.append((name, sorted(notes)))
    if not tracks:
        raise ValueError("VSQ 里没找到人声轨音符")
    # 分轨合并: 补音轨并入, 同旋律副本/和声不并 (merge_project_tracks)
    label, notes, _v = merge_project_tracks(tracks)
    return bpm, label, notes, ""


def parse_vocal_project(path, name):
    """工程文件 -> (bpm, track_label, [(start_beat,dur_beat,pitch,lyric)], voice_name)
    认 vsqx/vsq/vpr/vprx/ustx/ust/svp/s5p/ccs/ccst/ds/musicxml/mxl/xml/acep。"""
    ext = os.path.splitext(name)[1].lower()
    if ext == ".vsq":
        return _parse_vsq(path)
    if ext == ".vsqx":
        import xml.etree.ElementTree as ET
        root = ET.parse(path).getroot()
        ns = {"v": "http://www.yamaha.co.jp/vocaloid/schema/vsq4/"}
        def tx(el, tag):
            return el.findtext(f"v:{tag}", namespaces=ns) if el is not None else None
        res = int(tx(root.find(".//v:masterTrack", ns), "resolution") or 480)
        tempos = root.findall(".//v:masterTrack/v:tempo", ns)
        bpm = round(int(tx(tempos[0], "v")) / 100) if tempos else 120
        voice = tx(root.find(".//v:vVoice", ns), "name") or ""
        tracks = []
        for tr in root.findall("v:vsTrack", ns):
            notes = []
            for part in tr.findall("v:vsPart", ns):
                base = int(tx(part, "t") or 0)
                for n in part.findall("v:note", ns):
                    notes.append((int(tx(n, "t") or 0) / res,  # vsqx note t 为绝对 tick
                                  int(tx(n, "dur") or res) / res,
                                  int(tx(n, "n") or 60), (tx(n, "y") or "啦").strip()))
            if notes:
                tracks.append((tx(tr, "name") or f"轨{tx(tr,'tNo')}", sorted(notes)))
        if not tracks:
            raise ValueError("工程里没找到人声轨音符")
        label, notes, _v = merge_project_tracks(tracks)
        return bpm, label, notes, voice
    if ext in (".vpr", ".vprx"):
        import zipfile
        with zipfile.ZipFile(path) as z:
            names = [n for n in z.namelist() if n.endswith("sequence.json")]
            if not names:
                raise ValueError("vpr 里没找到 sequence.json")
            seq = json.loads(z.read(names[0]).decode("utf-8", "ignore"))
        bpm = 120
        for t in (seq.get("masterTrack", {}).get("tempo", {}).get("events") or []):
            bpm = round(t.get("value", 12000) / 100); break
        tracks = []
        for tr in seq.get("tracks") or []:
            notes = []
            for part in tr.get("parts") or []:
                base = part.get("pos", 0)
                for n in part.get("notes") or []:
                    notes.append(((base + n.get("pos", 0)) / 480, n.get("duration", 480) / 480,
                                  n.get("number", 60), str(n.get("lyric") or "啦").strip()))
            if notes:
                tracks.append((tr.get("name") or "人声轨", sorted(notes)))
        if not tracks:
            raise ValueError("工程里没找到人声轨音符")
        label, notes, _v = merge_project_tracks(tracks)
        return bpm, label, notes, ""
    if ext == ".ustx":
        text = open(path, encoding="utf-8", errors="ignore").read()
        m = re.search(r"^bpm:\s*([0-9.]+)", text, re.M)
        bpm = round(float(m.group(1))) if m else 120
        try:
            import yaml
            doc = yaml.safe_load(text) or {}
            bpm = round(float(doc.get("bpm") or bpm))
            tnames = [(t or {}).get("track_name") or f"轨{i + 1}"
                      for i, t in enumerate(doc.get("tracks") or [])]
            by_track = {}
            for part in doc.get("voice_parts") or []:
                tno = int(part.get("track_no") or 0)
                base = int(part.get("position") or 0)
                for n in part.get("notes") or []:
                    by_track.setdefault(tno, []).append(
                        ((base + int(n.get("position") or 0)) / 480,
                         int(n.get("duration") or 480) / 480,
                         int(n.get("tone") or 60),
                         str(n.get("lyric") or "啦").strip() or "啦"))
            tracks = [(tnames[i] if i < len(tnames) else f"轨{i + 1}",
                       sorted(ns)) for i, ns in sorted(by_track.items()) if ns]
            if tracks:
                label, notes, _v = merge_project_tracks(tracks)
                return bpm, label, notes, ""
        except Exception:
            pass  # yaml 不可用/形状异常退下面的拍平解析
        notes, cur = [], None
        in_notes = False
        for line in text.splitlines():
            if re.match(r"\s*notes:\s*$", line):
                in_notes = True; continue
            if in_notes:
                mm = re.search(r"position:\s*(-?\d+)", line)
                if mm:
                    if cur: notes.append(cur)
                    cur = [int(mm.group(1)) / 480, 1.0, 60, "啦"]; continue
                if cur is not None:
                    for key, idx, conv in (("duration", 1, lambda x: int(x) / 480),
                                           ("tone", 2, int)):
                        mm = re.search(rf"{key}:\s*(-?\d+)", line)
                        if mm: cur[idx] = conv(mm.group(1))
                    mm = re.search(r"lyric:\s*(.+)$", line)
                    if mm: cur[3] = mm.group(1).strip().strip("'\"")
        if cur: notes.append(cur)
        if not notes:
            raise ValueError("工程里没找到人声轨音符")
        return bpm, "人声轨", [tuple(n) for n in sorted(notes)], ""
    if ext in (".svp", ".s5p"):
        return _parse_svp(path)
    if ext in (".ccs", ".ccst"):
        return _parse_ccs(path)
    if ext == ".ds":
        return _parse_ds(path)
    if ext in (".musicxml", ".mxl", ".xml"):
        return _parse_musicxml(path, name)
    if ext == ".ust":
        return _parse_ust(path)
    if ext == ".acep":
        return _parse_acep(path)
    raise ValueError("不支持的工程格式")

def notes_from_project(raw, lyric_chars=None):
    """工程音符 -> sing notes: '-'延音保留独立音符(转音音高不能并掉,
    2026-12-26《此情》延长丢了的教训), 间隙休止, 拼音转同音字。"""
    merged = []
    for start, dur, pitch, lyric in raw:
        lyric = (lyric or "啦").strip()
        if lyric in ("ー", "―"):
            lyric = "-"
        if lyric in ("i", "u", "v") and merged and merged[-1][3].isalpha() and merged[-1][3] != "-":
            lyric = "-"  # 元音延长同样保留音高
        merged.append((start, dur, pitch, lyric))
    n_syll = sum(1 for m in merged if m[3] != "-")
    use_chars = lyric_chars if lyric_chars and len(lyric_chars) == n_syll else None
    notes, prev_end, display, k = [], None, [], 0
    for start, dur, pitch, lyric in merged:
        if prev_end is not None and start - prev_end >= 0.2:
            notes.append(["R", _pitch_name(pitch), _frac(min(start - prev_end, 4))])
        if lyric == "-":
            notes.append(["+", _pitch_name(max(48, min(84, pitch))), _frac(min(dur, 8))])  # +为OpenUtau延音
            prev_end = start + dur
            continue
        if use_chars:
            tok = use_chars[k]; k += 1
        elif len(lyric) == 1 and "\u4e00" <= lyric <= "\u9fa5":
            tok = lyric
        elif re.fullmatch(r"[A-Za-z']+", lyric):
            tok = _pinyin_char(lyric.lower())
        else:
            tok = lyric[0]
        display.append(tok)
        notes.append([tok, _pitch_name(max(48, min(84, pitch))), _frac(min(dur, 8))])
        prev_end = start + dur
    return notes, "".join(display), n_syll


_PLACEHOLDER_LYRICS = {"", "-", "ー", "啦", "la", "a", "ah", "R", "r", "+"}

def project_has_lyrics(raw):
    """工程文件判断有没歌词: 逐音符歌词里真实音节占比。
    全是啦/la/延音占位 = 没歌词(只有音高时值), 要配词或降级 MIDI。"""
    syll = [(ly or "").strip() for _, _, _, ly in raw
            if (ly or "").strip() not in ("-", "ー", "+")]
    if not syll:
        return False
    real = [ly for ly in syll if ly not in _PLACEHOLDER_LYRICS]
    return len(real) >= max(1, len(syll) // 2)

def _align_note(lyric_chars, n_notes):
    """音符/歌词数量对齐交代(2026-12-26): 对不齐明说, 不硬凑。"""
    if not lyric_chars:
        return ""
    if len(lyric_chars) == n_notes:
        return f"歌词{len(lyric_chars)}字和音符一一对齐。"
    if len(lyric_chars) < n_notes:
        return (f"歌词{len(lyric_chars)}字比音符{n_notes}个少，多的音符用「啦」/拖腔补，"
                "对齐方式先说清。")
    return (f"歌词{len(lyric_chars)}字比音符{n_notes}个多，只唱前{n_notes}字对齐音符，"
            "多的字没硬塞。")

def accompaniment_quality(tracks, melody_idx):
    """MIDI 伴奏质量判定 (2026-12-27 锐锐定: MIDI 本身伴奏不太行
    就不直接用, 如皓神元宝版贝斯几乎只弹一个音、持续音机械
    轮换; 江南全曲版通道齐全跟和声走就复用)。全本地计算,
    纯本地模式同样能判。返回 dict(ok, strikes, reasons, metrics)。
    多项毛病叠加才判不合格 (strikes>=3), 单项稀疏不误杀
    简单但正常的伴奏 (如一把吉他分解)。"""
    mel = tracks[melody_idx]["notes"] if 0 <= melody_idx < len(tracks) else []
    span = max((n["start"] + n["dur"] for n in mel), default=0) or 1
    acc = [tr for i, tr in enumerate(tracks)
           if i != melody_idx and tr.get("notes")]
    nondrum = [tr for tr in acc
               if {n["ch"] for n in tr["notes"]} != {9}]
    notes = [n for tr in nondrum for n in tr["notes"]]
    metrics = {"acc_tracks": len(acc), "nondrum_tracks": len(nondrum),
               "acc_notes": len(notes),
               "density_per_beat": round(len(notes) / span, 2)}
    if not notes:
        return {"ok": False, "strikes": 99, "reasons": ["没有伴奏轨"],
                "metrics": metrics}
    pitches = [n["pitch"] for n in notes]
    metrics["pitch_width"] = max(pitches) - min(pitches)
    from collections import Counter
    metrics["top_pitch_share"] = round(
        Counter(pitches).most_common(1)[0][1] / len(pitches), 2)
    mel_set = {(round(n["start"], 2), n["pitch"]) for n in mel}
    dup = sum(1 for n in notes
              if (round(n["start"], 2), n["pitch"]) in mel_set)
    metrics["melody_dup_share"] = round(dup / len(notes), 3)
    strikes, reasons = 0, []
    # 贝斯根音跟不跟和声动: 单一音占比高+音级少 = 钉死一个音
    for tr in nondrum:
        prog = next(iter((tr.get("programs") or {}).values()), 0)
        is_bass = prog in _BASS_PROGRAMS or re.search(
            r"bass|贝斯", tr.get("name") or "", re.I)
        ps = [n["pitch"] for n in tr["notes"]]
        if is_bass and len(ps) >= 8:
            top_share = Counter(ps).most_common(1)[0][1] / len(ps)
            metrics["bass_top_share"] = round(top_share, 2)
            metrics["bass_pitch_classes"] = len({p % 12 for p in ps})
            if top_share >= 0.7 and metrics["bass_pitch_classes"] <= 3:
                strikes += 2; reasons.append("贝斯几乎只弹一个音")
        is_pad = prog in _PAD_PROGRAMS and prog >= 88 or re.search(
            r"sustained|pad|持续音|铺底", tr.get("name") or "", re.I)
        if is_pad and len(ps) >= 16 and len(set(ps)) <= 4:
            strikes += 1; reasons.append("持续音机械轮换")
        if re.search(r"doubling|octave|叠加|倍增", tr.get("name") or "",
                     re.I):
            strikes += 1; reasons.append("伴奏里混着主旋律叠加轨")
    if metrics["density_per_beat"] < 1.5:
        strikes += 1; reasons.append("伴奏太稀")
    # 音域宽度剔除叠加轨再看 (叠加轨音域宽会掩盖伴奏本身窄)
    core = [n["pitch"] for tr in nondrum
            if not re.search(r"doubling|octave|叠加|倍增",
                             tr.get("name") or "", re.I)
            for n in tr["notes"]]
    if core:
        metrics["core_pitch_width"] = max(core) - min(core)
        if metrics["core_pitch_width"] <= 18 and len(nondrum) >= 2:
            strikes += 1; reasons.append("伴奏音域挤成一团")
    if metrics["melody_dup_share"] >= 0.35:
        strikes += 2; reasons.append("伴奏大半是主旋律复制")
    if len(nondrum) <= 1 and metrics["density_per_beat"] < 2:
        strikes += 1; reasons.append("只有一轨薄伴奏")
    return {"ok": strikes < 3, "strikes": strikes,
            "reasons": reasons, "metrics": metrics}

_FORCE_MIDI_ACC_RE = re.compile(
    r"就要原(伴奏|MIDI伴奏)|用原(MIDI)?伴奏|原伴奏别换|别换伴奏|"
    r"就要MIDI(里的)?伴奏|use (the )?original accompaniment", re.I)

def accompaniment_plan(tracks, melody_idx, acc_file=None, bpm=120,
                       force_midi=False):
    """伴奏来源自洽优先级 (2026-12-26 锐锐定, 12-27 加质量判定):
    1) 群友给了伴奏音频文件 -> 用文件 (明确给的照用不判定);
    2) 多轨 MIDI 伴奏质量合格 -> 抽掉主旋律轨复用其余轨;
       质量不行 (贝斯钉死/持续音机械/太稀等) -> 不硬用, 现编;
       用户明确说就要原 MIDI 伴奏 -> 尊重并明说质量问题;
    3) 单轨 mainline/工程文件没伴奏轨 -> 现编同调伴奏。
    返回 dict(source, keep=[轨号], tracks=可序列化伴奏轨, note,
    quality)。伴奏轨时间窗与人声一致: 主旋律首音 t0 起 ~42 秒,
    整体平移 -t0+4拍 (1 小节前奏, 人声延迟一小节进)。"""
    if acc_file:
        return {"source": "file", "keep": [], "tracks": [],
                "note": "伴奏用你给的伴奏文件", "quality": None}
    mel = tracks[melody_idx]["notes"] if 0 <= melody_idx < len(tracks) else []
    keep = [i for i, tr in enumerate(tracks)
            if i != melody_idx and tr.get("notes")]
    # 复调轨(钢琴右手含旋律+和声): 抽掉每 onset 最高音(唱的那条),
    # 其余和声音留作伴奏, 不整轨丢掉(2026-12-26 千本樱伴奏原创教训)
    _mel_top = {}
    for n in mel:
        k = round(n["start"], 3)
        if k not in _mel_top or n["pitch"] > _mel_top[k]["pitch"]:
            _mel_top[k] = n
    _mel_ids = {id(n) for n in _mel_top.values()}
    _rest = [n for n in mel if id(n) not in _mel_ids]
    _extra = []
    if len(_rest) >= 8:
        _extra = [{"name": "harmony", "notes": _rest,
                   "programs": tracks[melody_idx].get("programs") or {}}]
    if not keep:
        return {"source": "compose", "keep": [], "tracks": [],
                "note": "单轨没伴奏轨，伴奏现编同调的", "quality": None}
    quality = accompaniment_quality(tracks, melody_idx)
    if not quality["ok"] and not force_midi:
        why = "、".join(quality["reasons"][:3])
        return {"source": "compose", "keep": [], "tracks": [],
                "note": f"原 MIDI 伴奏质量不行（{why}），伴奏改现编同调的",
                "quality": quality}
    t0 = min((n["start"] for n in mel), default=0)
    end_beat = t0 + 42 * bpm / 60
    out, used_ch = [], set()
    for i in keep + list(range(len(tracks), len(tracks) + len(_extra))):
        tr = tracks[i] if i < len(tracks) else _extra[i - len(tracks)]
        notes = []
        for n in tr["notes"]:
            if n["start"] >= end_beat:
                continue
            start = max(n["start"] - t0, 0) + 4
            dur = min(n["dur"], end_beat - n["start"])
            notes.append([round(start, 4), round(max(dur, 0.05), 4),
                          int(n["pitch"]), 90 if n["ch"] == 9 else 80])
        if not notes:
            continue
        chs = {n["ch"] for n in tr["notes"]}
        if chs == {9}:
            ch, prog = 9, 0
        else:
            ch = next((c for c in range(16) if c != 9 and c not in used_ch), 0)
            used_ch.add(ch)
            progs = tr.get("programs") or {}
            prog = next((progs[c] for c in sorted(progs) if c != 9), 0)
        out.append({"name": (tr.get("name") or f"track{i+1}")[:40],
                    "channel": ch, "program": int(prog), "notes": notes})
    if not out:
        return {"source": "compose", "keep": [], "tracks": [],
                "note": "其余轨在唱段里没音，伴奏现编同调的",
                "quality": quality}
    if not quality["ok"]:  # force_midi: 尊重用户, 明说质量问题
        why = "、".join(quality["reasons"][:3])
        note = (f"按你说的用原 MIDI 伴奏抽轨渲染"
                f"（质量提醒：{why}）")
    else:
        note = f"伴奏复用原 MIDI 其余{len(out)}轨抽轨渲染（同调同速对齐）"
    return {"source": "midi_tracks", "keep": keep, "tracks": out,
            "note": note, "quality": quality}



# ---------------- 谱面缓存管理 (2026-12-27 锐锐定) ----------------
# 找到的工程/MIDI 不完美不想被复用: /唱歌 缓存 换一份|删除|不用|
# 恢复|列表 [歌名] [工程|MIDI]。纯本地适配: 全是本地索引操作,
# 渠道关着(纯本地)也能删/标记, 之后发新文件登记; 换一份在纯本地
# 没渠道可重新找就明说, 不假装换了。删/不用/换是破坏性操作,
# 群里只主人能动(防群友乱删共享缓存), 列表谁都能看;
# 本地 CLI/纯本地无身份字段时放行(自己机器自己管)。
_CACHE_ACTIONS = {
    "列表": "list", "list": "list", "查看": "list", "listcache": "list",
    "删除": "delete", "删": "delete", "delete": "delete", "remove": "delete",
    "不用": "block", "禁用": "block", "不用复用": "block",
    "别复用": "block", "block": "block",
    "恢复": "unblock", "恢复复用": "unblock", "unblock": "unblock",
    "换一份": "swap", "换个": "swap", "换": "swap", "重新找": "swap",
    "重找": "swap", "swap": "swap", "refresh": "swap",
}
_CACHE_USAGE = ("谱面缓存管理：\n"
    "· /唱歌 缓存 列表 [歌名] 看本地存了哪些工程/MIDI\n"
    "· /唱歌 缓存 换一份 歌名 删掉不满意的旧份并重新找（同一份不会再回来）\n"
    "· /唱歌 缓存 删除 歌名 删掉缓存，下次翻唱重新找\n"
    "· /唱歌 缓存 不用 歌名 保留文件但不再复用（/唱歌 缓存 恢复 歌名 可恢复）\n"
    "· 可加 工程 或 MIDI 只动一类，不加两类都动；翻唱时说「换一份」或「不用缓存」也行")

def parse_cache_arg(arg):
    """-> (action, title, kind, extra) | None。extra=带伴奏/歌词等余参。"""
    a = (arg or "").strip()
    m = re.match(r"(?:缓存|谱面缓存|譜面快取|cache)\s*[:：]?\s*(.*)$", a, re.I | re.S)
    if not m:
        m2 = re.match(r"(换一份|删除缓存|不用缓存)\s+(.+)$", a, re.S)
        if not m2:
            return None
        act = {"换一份": "swap", "删除缓存": "delete",
               "不用缓存": "block"}[m2.group(1)]
        rest = m2.group(2).strip()
    else:
        rest = m.group(1).strip()
        if not rest:
            return ("help", "", None, "")
        parts = rest.split(None, 1)
        act = _CACHE_ACTIONS.get(parts[0].lower())
        if not act:
            return ("help", "", None, "")
        rest = parts[1].strip() if len(parts) > 1 else ""
    kind = None
    km = re.search(r"(?<![A-Za-z])(工程|MIDI|mid)(?![A-Za-z])", rest, re.I)
    # 歌名本身含 MIDI 字样时不误剥: 只有独立成词且不在《》里才算类别
    if km and "《" not in rest[:km.start()]:
        kind = "project" if km.group(1) == "工程" else "midi"
        rest = (rest[:km.start()] + " " + rest[km.end():]).strip()
    extra = ""
    em = re.search(r"(带伴奏|纯干声|不要伴奏|歌词[:：].*)$", rest, re.S)
    if em:
        extra = em.group(1).strip()
        rest = rest[:em.start()].strip()
    title = rest.strip("《》〈〉「」『』 ，,、")
    return (act, title, kind, extra)

def _cache_can_modify(ctx):
    # 群里只主人; 无平台字段=本地 CLI/纯本地自己跑, 放行
    if not ctx.get("platform"):
        return True
    return bool(ctx.get("is_owner") or ctx.get("from_owner"))

def cmd_sing_cache(ctx, arg):
    parsed = parse_cache_arg(arg)
    if not parsed:
        return None
    act, title, kind, extra = parsed
    import midi_channels
    kind_label = {"project": "工程", "midi": "MIDI"}.get(kind, "工程/MIDI")
    if act == "help":
        return {"ok": True, "text": _CACHE_USAGE, "prompt_cmd": "唱歌"}
    if act == "list":
        rows = midi_channels.cache_list(title)
        if not rows:
            return {"ok": True, "prompt_cmd": "唱歌", "text": (
                ("《" + title + "》本地没存工程/MIDI 缓存。") if title
                else "本地还没存任何工程/MIDI 缓存。") + "\n" + _CACHE_USAGE}
        lines = ["本地谱面缓存" + (("（《" + title + "》）") if title else "")
                 + "共" + str(len(rows)) + "份："]
        for e in rows[:30]:
            lines.append("· 《" + str(e.get("title") or "?") + "》"
                         + ("工程" if midi_channels._kind_of(e) == "project" else "MIDI")
                         + str(e.get("ext") or "")
                         + " 来源:" + str(e.get("source") or "?")
                         + (" 有歌词" if e.get("has_lyrics") else "")
                         + (" [已标记不用复用]" if e.get("blocked") else ""))
        if len(rows) > 30:
            lines.append("…还有" + str(len(rows) - 30) + "份，带歌名查。")
        lines.append("不满意：/唱歌 缓存 换一份 歌名")
        return {"ok": True, "text": "\n".join(lines), "prompt_cmd": "唱歌"}
    if not title:
        return {"ok": True, "text": "要动哪首的缓存？带上歌名，比如 /唱歌 缓存 "
                + {"delete": "删除", "block": "不用", "unblock": "恢复",
                   "swap": "换一份"}.get(act, act) + " 千本樱",
                "prompt_cmd": "唱歌"}
    if not _cache_can_modify(ctx):
        return {"ok": True, "text": "缓存是大家共用的，删/换只能主人来，"
                "我先记下《" + title + "》这份不满意，你跟主人说一声，"
                "或翻唱时说「不用缓存」这次先绕开它。"}
    pure_local = not midi_channels.channels() and not midi_channels.project_channels()
    if act == "delete":
        removed = midi_channels.cache_delete(title, kind=kind)
        if not removed:
            return {"ok": True, "text": "《" + title + "》本地没有" + kind_label
                    + "缓存，没东西可删。"}
        tail = ("纯本地没开找谱渠道，下次翻唱不会复用这份，"
                "发新工程/MIDI 文件给我登记就行。" if pure_local
                else "下次翻唱会重新找谱。")
        return {"ok": True, "text": "删了《" + title + "》" + str(len(removed))
                + "份" + kind_label + "缓存。" + tail}
    if act == "block":
        hit = midi_channels.cache_block(title, kind=kind)
        if not hit:
            return {"ok": True, "text": "《" + title + "》本地没有" + kind_label
                    + "缓存，没东西可标记。"}
        return {"ok": True, "text": "《" + title + "》" + str(len(hit)) + "份"
                + kind_label + "已标记不用复用：文件留着但查找跳过，"
                "渠道再下到同一份也不会存回来。想恢复发 /唱歌 缓存 恢复 "
                + title + "。"}
    if act == "unblock":
        n = midi_channels.cache_unblock(title, kind=kind)
        return {"ok": True, "text": ("《" + title + "》已恢复复用，本地那份"
                "下次翻唱能再命中。" if n else
                "《" + title + "》没有不用复用的标记，不用恢复。")}
    if act == "swap":
        removed = midi_channels.cache_delete(title, kind=kind, block=True)
        head = ("删了《" + title + "》旧的" + str(len(removed)) + "份"
                + kind_label + "并标记同一份不再回来，") if removed else (
                "《" + title + "》本地本来就没" + kind_label + "缓存，")
        if pure_local:
            return {"ok": True, "text": head + "但现在是纯本地、没开找谱渠道，"
                    "没法在线换一份——发新工程/MIDI 文件给我，我照新文件唱"
                    "并登记，下次就用新份。"}
        r = cmd_sing_cover(ctx, "翻唱 " + title + (" " + extra if extra else ""),
                           refresh=True)
        if r and r.get("text"):
            r["text"] = head + "重新找一份：\n" + r["text"]
        return r
    return {"ok": True, "text": _CACHE_USAGE, "prompt_cmd": "唱歌"}

_WANT_ACC_RE = re.compile(r"带伴奏|帶伴奏|有伴奏|伴奏版|伴奏付き|with accompaniment|伴奏\s*(?:清淡|淡|丰富|豐富|满|滿)|\b(?:light|rich|full)\s+accompaniment\b|(?:^|\s)伴奏(?=\s|$)", re.I)  # 裸「伴奏」只认独立参数词, 歌名含伴奏不误摘
_DRY_RE = re.compile(r"纯干声|干声版|不要伴奏|伴奏なし|伴奏無し|no accompaniment", re.I)
def want_accompaniment(arg, ctx=None):
    """伴奏默认不带(2026-12-27定版): 明确说带伴奏/密度、或明确发了
    伴奏文件, 才带; 整活/翻唱/文件唱/PV点唱默认都纯干声。"""
    if _DRY_RE.search(arg or ""):
        return False
    return bool(_WANT_ACC_RE.search(arg or "")
                or (ctx or {}).get("accompaniment_file")
                or (ctx or {}).get("force_midi_accompaniment")
                or _FORCE_MIDI_ACC_RE.search(arg or ""))

def parse_cover_arg(arg):
    """翻唱入口: /唱歌 翻唱 歌名 [歌手-歌名] [歌词:xxx] / 照原曲唱 歌名。
    只认显式翻唱词, 普通主题不劫持。返回 (title, artist, lyric_chars)|None"""
    a = (arg or "").strip()
    m = re.match(r"(?:翻唱|照原曲唱|原旋律唱|找\s*MIDI\s*唱|cover)\s*[:：]?\s*(.+)$",
                 a, re.I | re.S)
    if not m:
        return None
    rest = m.group(1).strip()
    lyric_chars = None
    lm = re.search(r"歌词[:：]\s*(.+)", rest, re.S)
    if lm:
        lyric_chars = [c for c in lm.group(1) if "\u4e00" <= c <= "\u9fa5" or "\u3040" <= c <= "\u30ff"]
        rest = rest[:lm.start()].strip()
    rest = re.sub(r"带伴奏|純乾聲|纯干声|不要伴奏|(?:^|\s)伴奏(?=\s|$)", " ", rest).strip(" ，,、")
    title, artist = rest, ""
    sm = re.match(r"(.+?)\s*[-—–]\s*(.+)$", rest)
    # 歌名本身带连字符(Os-宇宙人)不拆歌手: 左边纯拉丁短串视为歌名一部分
    if sm and len(sm.group(1)) <= 12 and not re.fullmatch(r"[A-Za-z]{1,4}", sm.group(1).strip()):
        artist, title = sm.group(1).strip(), sm.group(2).strip()
    title = title.strip("《》〈〉「」『』 ")
    return (title, artist, lyric_chars) if title else None

def _sing_project_entry(ctx, arg, title, proj, bpm, label, raw, voice,
                        has_lyrics, lyric_chars, downgrade_note=""):
    """照本地工程文件唱(翻唱优先路径)。没歌词明说配词方式。"""
    notes, display, n_syll = notes_from_project(raw, lyric_chars)
    if has_lyrics:
        info = f"找到《{title}》带歌词的工程，照工程唱。"
    elif lyric_chars:
        info = f"找到《{title}》工程，配原歌词唱。"
    else:
        info = (f"《{title}》工程文件没歌词"
                + (f"，{downgrade_note}" if downgrade_note else "")
                + f"，照工程音符（{label}轨，{len(raw)}个音符）先用「啦」哼唱；"
                "告诉我歌词下次配词唱，或发带歌词的工程/MIDI")
    plan = accompaniment_plan([], -1, ctx.get("accompaniment_file"), bpm)
    ctx2 = dict(ctx, bpm=bpm, title=title[:29], cover_done=True,
                wait_kind="file_project",
                accompaniment_tracks=plan["tracks"],
                accompaniment_source=plan["source"])
    keep = "带伴奏 " if want_accompaniment(arg, ctx) else ""
    lyrics = display or "".join(n[0] for n in notes if n[0] not in ("R", "+"))
    r = cmd_sing(ctx2, keep + "歌词:" + lyrics, notes=notes,
                 display_lyrics=lyrics)
    if r.get("text"):
        r["text"] = info + "\n" + r["text"]
    return r

def cmd_sing_cover(ctx, arg, mp3_fallback=False, refresh=False):
    """翻唱: 本地工程 -> 工程渠道轮询 -> MIDI(本地缓存/渠道),
    本地只有 MIDI 缓存也不跳过工程渠道(2026-12-27 锐锐定:
    本地 MIDI 命中也要先找工程, 找不到再用本地 MIDI 并明说)。
    mp3_fallback=True(发 mp3 优先找谱): 没找到带歌词的谱返回 None,
    调用方降级 mp3 粗扒, 不把「请发歌词」当结果发出去。"""
    # 翻唱带「换一份」=旧份不满意: 主人删旧份+标记同一份不回来再找;
    # 「不用缓存/别复用」=这次绕开本地缓存, 不删。群友说换一份只绕开
    # 这次, 不删共享缓存。
    _swap = bool(re.search(r"换一份|换个谱|这份不好|谱不对", arg or ""))
    _skip = refresh or _swap or bool(re.search(
        r"不用缓存|别用缓存|不用本地|别复用|不要复用|重新找谱", arg or ""))
    if _swap or _skip:
        arg = re.sub(r"换一份|换个谱|这份不好|谱不对|不用缓存|别用缓存|"
                     r"不用本地|别复用|不要复用|重新找谱", "", arg).strip()
    parsed = parse_cover_arg(arg)
    if not parsed:
        return None
    title, artist, lyric_chars = parsed
    import midi_channels
    _swapped_note = ""
    if _swap and _cache_can_modify(ctx):
        _rm = midi_channels.cache_delete(title, block=True)
        if _rm:
            _swapped_note = ("旧的" + str(len(_rm)) + "份缓存已删、同一份"
                             "标记不再回来，重新找一份。\n")
    # 优先级: 工程文件 > MIDI (2026-12-27 锐锐定, 工程逐音符歌词
    # +延音转音唱得更准); 工程先判断有没歌词: 有歌词/用户给了
    # 歌词就照工程唱; 没歌词先看 MIDI 带不带歌词, 带就降级 MIDI,
    # 都没歌词才照工程音符用啦哼唱并明说配词。
    # 工程渠道在线查也算工程优先: 本地工程没歌词就另找带词工程,
    # 找不到再看 MIDI 歌词配回工程音符; 翻唱不唱无词版(2026-12-27)
    proj_tried = []
    def _try_project(proj):
        try:
            _pb, _pl, _praw, _pv = parse_vocal_project(
                proj["path"], "x" + (proj["entry"].get("ext") or ".vsqx"))
        except Exception:
            return None
        return (proj, _pb, _pl, _praw, _pv, project_has_lyrics(_praw))
    proj_fallback = None
    proj = None if _skip else midi_channels.find_project(title, artist)
    got = _try_project(proj) if proj else None
    if got and (got[5] or lyric_chars):
        return _sing_project_entry(ctx, arg, title, got[0], got[1], got[2],
                                   got[3], got[4], got[5], lyric_chars)
    if got:
        proj_fallback = got
    def _proj_lyrics(data, ext):
        import tempfile as _tf
        with _tf.NamedTemporaryFile(suffix=ext or ".vsqx",
                                    delete=False) as _f:
            _f.write(data)
            _tmp = _f.name
        try:
            _b, _l, _raw, _v = parse_vocal_project(_tmp, "x" + (ext or ".vsqx"))
            return project_has_lyrics(_raw)
        finally:
            try:
                os.remove(_tmp)
            except OSError:
                pass
    online = midi_channels.find_project_online(
        title, artist, force=_skip, validator=_proj_lyrics)
    proj_tried = online.get("tried") or []
    if online.get("ok"):
        got = _try_project(online)
        if got and (got[5] or lyric_chars):
            return _sing_project_entry(ctx, arg, title, got[0], got[1],
                                       got[2], got[3], got[4], got[5],
                                       lyric_chars)
        if got and not proj_fallback:
            proj_fallback = got
    found = midi_channels.find_midi(title, artist, force=_skip, skip_cache=_skip)
    if not found.get("ok"):
        if mp3_fallback:
            return None
        tried = "、".join(proj_tried + (found.get("tried") or [])) or "渠道全关"
        if proj_fallback:
            return {"ok": True, "text": _swapped_note + (
                "《" + title + "》工程文件找到了但没歌词，另找带词工程/"
                "MIDI 也没找到（试过：" + tried + "）。翻唱不唱无词版——"
                "把原歌词发我，我按原歌词配工程音符唱；或发带歌词的"
                "工程/MIDI 文件。")}
        return {"ok": True, "text": _swapped_note + (
            "《" + title + "》没找到靠谱工程/MIDI（试过：" + tried + "）。"
            "不拿模板旋律冒充原曲——你发带歌词的工程文件（VSQX 等）或 mainline/MIDI 给我，"
            "我照音符精准唱；或发原曲 mp3 我粗扒音高。")}
    entry, path = found["entry"], found["path"]
    try:
        mid = parse_midi(path)
    except Exception as e:
        if mp3_fallback:
            return None
        return {"ok": True, "text": "《" + title + "》的 MIDI 缓存读坏了（" + str(e) + "），换个文件发我吧。"}
    choice = parse_track_choice(arg)
    if choice is not None and 0 <= choice < len(mid["tracks"]):
        idx, tr = choice, mid["tracks"][choice]
    else:
        amb = melody_track_ambiguous(mid["tracks"], os.path.basename(path))
        if amb:
            save_pending_file(ctx, path, title + ".mid", arg)
            return {"ok": True, "prompt_cmd": "唱歌", "text": (
                "《" + title + "》的 MIDI 有几轨都像主旋律，拿不准不硬猜："
                + track_choice_list(amb) + "。回「第N轨」我就照那轨唱。")}
        got = pick_melody_track(mid["tracks"], os.path.basename(path))
        if not got:
            if mp3_fallback:
                return None
            return {"ok": True, "text": "《" + title + "》的 MIDI 里没找到能唱的旋律轨。"}
        idx, tr = got
    if tr.get("lyrics") and not lyric_chars:
        lyric_chars = [c for _, t in tr["lyrics"] for c in t
                       if "\u4e00" <= c <= "\u9fa5" or "\u3040" <= c <= "\u30ff"]
    if proj_fallback and lyric_chars:
        # 工程没歌词但 MIDI 带原歌词: 按原歌词配工程音符唱(更准),
        # 不降级 MIDI 旋律, 更不唱无词版
        _p, _pb, _pl, _praw, _pv, _ph = proj_fallback
        return _sing_project_entry(ctx, arg, title, _p, _pb, _pl,
                                   _praw, _pv, False, lyric_chars)
    if not lyric_chars:
        if mp3_fallback:
            return None
        return {"ok": True, "text": (
            "《" + title + "》谱找到了但没歌词，另找带词工程也没找到。"
            "翻唱不唱无词版——把原歌词发我（/唱歌 翻唱 " + title
            + " 歌词:…），我按原歌词配音符唱；或发带歌词的工程/MIDI。")}
    notes = notes_from_melody(tr["notes"], mid["bpm"], lyric_chars)
    lic = midi_channels.LICENSE_LABEL.get(entry.get("license"), "许可不明")
    src = "本地缓存" if found.get("from_cache") else entry.get("source")
    info = _swapped_note
    if found.get("from_cache"):
        info += "没找到带词工程，用本地 MIDI 配原歌词唱。"
    else:
        info += "找到《" + title + "》MIDI，照谱唱。"
    plan = accompaniment_plan(
        mid["tracks"], idx, ctx.get("accompaniment_file"), mid["bpm"],
        force_midi=bool(ctx.get("force_midi_accompaniment"))
        or bool(_FORCE_MIDI_ACC_RE.search(arg or "")))
    if want_accompaniment(arg, ctx):
        info += plan["note"] + "。"
    ctx2 = dict(ctx, bpm=mid["bpm"], title=title[:29], cover_done=True,
                wait_kind="cover_cache" if found.get("from_cache") else "cover_channel",
                accompaniment_tracks=plan["tracks"],
                accompaniment_source=plan["source"],
                accompaniment_note=plan["note"])
    keep = "带伴奏 " if want_accompaniment(arg, ctx) else ""
    lyrics = "".join(n[0] for n in notes if n[0] != "R")
    r = cmd_sing(ctx2, keep + "歌词:" + lyrics, notes=notes,
                 display_lyrics=lyrics)
    if r.get("text"):
        r["text"] = info + "\n" + r["text"]
    return r

# ---------------- mp3 先认歌名找工程/MIDI (2026-12-27 锐锐定) ----------------
# 发 mp3 不再直接粗扒: 先从话里歌名/ID3 标签/文件名认出歌名,
# 走翻唱找谱 (工程 > MIDI) 照谱唱更准; 认不出或没找到带歌词的谱
# 才降级 mp3 粗扒。明说「直接扒/别找谱」才跳过找谱照音频扒。
_AUDIO_GENERIC = {
    "audio", "voice", "recording", "record", "music", "song", "mp3",
    "download", "untitled", "unknown", "file", "media", "sound",
    "录音", "音频", "音乐", "歌曲", "未命名", "文件", "新录音",
    "语音", "原曲", "伴奏", "纯音乐", "文件点唱", "voice message",
}
_AUDIO_TAG_RE = re.compile(
    r"official|mv|hq|sq|无损|高音质|320k|flac|歌词版|完整版|原版|"
    r"伴奏|instrumental|off\s*vocal|karaoke|カラオケ|纯音乐|原唱|"
    r"lyrics?|audio|music\s*video", re.I)

def _clean_song_candidate(raw):
    """清洗候选歌名字符串: 去括号标签/曲号/音质词, 通用名/哈希名拒认。"""
    t = re.sub(r"\.(mp3|wav|m4a|flac|ogg|aac)$", "", (raw or "").strip(),
               flags=re.I)
    t = t.replace("_", " ")
    # 括号段里是标签词就整段去掉, 是歌名一部分的保留
    def _bracket(m):
        return "" if _AUDIO_TAG_RE.search(m.group(1)) else m.group(1)
    t = re.sub(r"[\[【(（]([^\]】)）]*)[\]】)）]", _bracket, t)
    t = re.sub(r"^\s*\d{1,3}\s*[._\-、]\s*", "", t)  # 曲号
    t = re.sub(r"[\s\-—–]*(?:伴奏版|伴奏|纯音乐|原唱版|原唱|"
               r"instrumental|off\s*vocal|karaoke)\s*$", "", t, flags=re.I)
    t = re.sub(r"\s+", " ", t).strip(" \t-—–·.,，。《》〈〉「」『』")
    if len(t) < 2 or t.lower() in _AUDIO_GENERIC:
        return ""
    if re.fullmatch(r"[\d\s._\-]+", t):
        return ""
    # 下载哈希名 (长串字母数字无空格) 不是歌名
    if re.fullmatch(r"[A-Za-z0-9_\-]{16,}", t) and re.search(r"\d", t):
        return ""
    return t

def _split_artist_title(t):
    """歌手-歌名拆分, 口径同 parse_cover_arg: 左边纯拉丁短串
    (Os-宇宙人) 是歌名一部分不拆。"""
    sm = re.match(r"(.+?)\s*[-—–]\s*(.+)$", t)
    if sm and len(sm.group(1)) <= 12 and \
            not re.fullmatch(r"[A-Za-z]{1,4}", sm.group(1).strip()):
        return sm.group(2).strip(), sm.group(1).strip()
    return t, ""

def _audio_id3(path):
    """ffprobe 读 ID3 title/artist, 读不到回空, 不阻塞主流程。"""
    if not path or not os.path.exists(path):
        return "", ""
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "quiet", "-print_format", "json",
             "-show_entries", "format_tags=title,artist", path],
            capture_output=True, text=True, timeout=5)
        tags = (json.loads(out.stdout or "{}").get("format") or {}) \
            .get("tags") or {}
        tags = {str(k).lower(): str(v) for k, v in tags.items()}
        return tags.get("title", ""), tags.get("artist", "")
    except Exception:
        return "", ""

def identify_song_from_audio(name, arg="", ctx_title="", path=""):
    """从 mp3 认歌名: 话里《歌名》/「这首是X」 > ID3 > ctx 标题 >
    文件名。认不出回 None (降级粗扒并问歌名)。伴奏文件标
    is_accompaniment, 找谱唱时可拿它当伴奏文件用。"""
    is_acc = bool(re.search(
        r"伴奏|instrumental|off\s*vocal|karaoke|カラオケ",
        (name or "") + " " + (arg or ""), re.I))
    cands = []
    m = re.search(r"《([^》]{2,40})》", arg or "")
    if m:
        cands.append((m.group(1), "", "话里歌名"))
    m = re.search(r"(?:这首(?:歌)?(?:是|叫)|歌名(?:是|叫)?[:：]?)\s*"
                  r"([^\s，。,、]{2,30})", arg or "")
    if m:
        cands.append((m.group(1), "", "话里歌名"))
    id3_title, id3_artist = _audio_id3(path)
    if id3_title:
        cands.append((id3_title, id3_artist, "ID3标签"))
    if ctx_title:
        cands.append((str(ctx_title), "", "标题"))
    cands.append((name or "", "", "文件名"))
    for raw, artist, source in cands:
        t = _clean_song_candidate(raw)
        if not t:
            continue
        title, split_artist = _split_artist_title(t)
        title = _clean_song_candidate(title)
        if not title:
            continue
        return {"title": title,
                "artist": _clean_song_candidate(artist) or split_artist,
                "source": source, "is_accompaniment": is_acc}
    return None


def cmd_sing_file(ctx, arg):
    path = ctx.get("media_path") or ""
    name = ctx.get("media_name") or os.path.basename(path)
    if not path or not os.path.exists(path):
        return {"ok": True, "text": "文件没存下来（下载超时了），再发一次文件 @我唱歌，我直接读文件唱，不追问。"}
    stem = re.sub(r"\.(mid|midi|mp3|wav|m4a|vsqx|vsq|vpr|vprx|ustx|ust|svp|s5p|ccs|ccst|ds|musicxml|mxl|xml|acep)$", "", name, flags=re.I)
    stem = re.sub(r"[\s_-]*main[\s_-]?line$", "", stem, flags=re.I) or stem  # 歌名不带 mainline 后缀
    title = (ctx.get("title") or stem or "文件点唱")[:29]
    arg = (arg or "").strip()
    ctx = dict(ctx, file_sing=True)  # 文件直读不追问; 伴奏默认不带, 说带伴奏/发伴奏文件才带
    lyric_chars = None
    m = re.search(r"歌词[:：]\s*(.+)", arg, re.S)
    if m:
        lyric_chars = [c for c in m.group(1) if "\u4e00" <= c <= "\u9fa5" or "\u3040" <= c <= "\u30ff"]
    info = ""
    display_lyrics = None
    try:
        if re.search(r"\.(vsqx|vsq|vpr|vprx|ustx|ust|svp|s5p|ccs|ccst|ds|musicxml|mxl|xml|acep)$", name, re.I):
            bpm, track_label, raw_notes, voice = parse_vocal_project(path, name)
            notes, display_lyrics, n_syll = notes_from_project(raw_notes, lyric_chars)
            ctx = dict(ctx, bpm=bpm, title=title, wait_kind="file_project")
            _has_lyr = project_has_lyrics(raw_notes)
            if not re.search(r"用完删除|用完就删|删掉|不要存", arg or ""):
                try:
                    import midi_channels as _mc
                    _mc.register_user_project(title, path, has_lyrics=_has_lyr)
                except Exception:
                    pass
            info = (f"收到 {name}，工程文件认准了：{track_label}轨"
                    + (f"（{voice}）" if voice else "")
                    + f"，{len(raw_notes)}个音符、{n_syll}个字，{bpm} BPM，"
                    + ("照工程音符歌词唱" if _has_lyr else
                       "工程没歌词（只有音高时值），照音符先用「啦」哼唱，"
                       "告诉我歌词可配词重唱"))
            info += _align_note(lyric_chars, n_syll)
            if _has_lyr and not lyric_chars:
                info += "（歌词是拼音，按同音字发音唱）"
            info += "。"
        elif re.search(r"\.(mid|midi)$", name, re.I):
            mid = parse_midi(path)
            _choice = parse_track_choice(arg)
            if _choice is not None and 0 <= _choice < len(mid["tracks"]) \
                    and mid["tracks"][_choice]["notes"]:
                got = (_choice, mid["tracks"][_choice])
            else:
                _amb = melody_track_ambiguous(mid["tracks"], name)
                if _amb:
                    save_pending_file(ctx, path, name, arg)
                    return {"ok": True, "prompt_cmd": "唱歌", "text": (
                        "收到 " + name + "，几轨都像主旋律，拿不准不硬猜："
                        + track_choice_list(_amb)
                        + "。回「第N轨」我就照那轨唱。")}
                got = pick_melody_track(mid["tracks"], name)
            if not got:
                return {"ok": True, "text": f"《{name}》里没找到能唱的旋律轨（轨道太空或全是鼓），换个 MIDI 试试？"}
            idx, tr = got
            track_list = "、".join(
                f"{i+1}轨{('「'+t['name']+'」') if t['name'] else ''}{len(t['notes'])}音"
                for i, t in enumerate(mid["tracks"]) if t["notes"])
            if tr["lyrics"] and not lyric_chars:
                lyric_chars = [c for _, t in tr["lyrics"] for c in t if "\u4e00" <= c <= "\u9fa5" or "\u3040" <= c <= "\u30ff"]
            notes = notes_from_melody(tr["notes"], mid["bpm"], lyric_chars)
            if not re.search(r"用完删除|用完就删|删掉|不要存", arg or ""):
                try:
                    import midi_channels as _mc
                    _mc.register_user_file(title, path, track_idx=idx,
                                           track_name=tr.get("name") or "",
                                           lyrics_aligned=bool(lyric_chars))
                except Exception:
                    pass
            plan = accompaniment_plan(
                mid["tracks"], idx, ctx.get("accompaniment_file"),
                mid["bpm"],
                force_midi=bool(ctx.get("force_midi_accompaniment"))
                or bool(_FORCE_MIDI_ACC_RE.search(arg or "")))
            ctx = dict(ctx, bpm=mid["bpm"], title=title, wait_kind="file_midi",
                       accompaniment_tracks=plan["tracks"],
                       accompaniment_source=plan["source"],
                       accompaniment_note=plan["note"])
            acc_note = ("；" + plan["note"]) if want_accompaniment(arg, ctx) else ""
            if _is_mainline_name(name):
                info = f"收到 {name}，认出是 mainline 主旋律文件，共{len(mid['tracks'])}轨（{track_list}），读第{idx+1}轨主旋律照着唱（没 vsqx 也行）"
            elif _is_mainline_name(tr["name"]):
                info = f"收到 {name}，共{len(mid['tracks'])}轨（{track_list}），认准第{idx+1}轨「{tr['name']}」是 mainline 主旋律照着唱"
            else:
                info = f"收到 {name}，共{len(mid['tracks'])}轨（{track_list}），挑了第{idx+1}轨主旋律照着唱"
            info += _align_note(lyric_chars, len([n for n in notes if n[0] != "R"]))
            info += "，带 MIDI 里的歌词。" if lyric_chars else "，没歌词先用「啦」哼唱——这首叫什么名？告诉我下次带词唱。"
            info += acc_note + "。"
        else:
            # mp3 优先级降低 (2026-12-27): 先认歌名找工程/MIDI 照谱
            # 唱, 找不到带歌词的谱再降级粗扒; 明说直接扒才跳过找谱
            _direct = bool(re.search(
                r"直接扒|就扒|照这个音频扒|照着这个扒|别找谱|不要找谱|"
                r"不用找谱|别找工程|不要找工程", arg or ""))
            _ident = None if _direct else identify_song_from_audio(
                name, arg, ctx.get("title") or "", path)
            _fallback = ""
            if _ident:
                _cover_arg = "翻唱 " + (
                    _ident["artist"] + "-" if _ident["artist"] else ""
                ) + _ident["title"]
                if lyric_chars:
                    _cover_arg += " 歌词:" + "".join(lyric_chars)
                if re.search(r"纯干声|不要伴奏", arg or ""):
                    _cover_arg += " 纯干声"
                elif want_accompaniment(arg, ctx):
                    _cover_arg += " 带伴奏"
                _ctx_cover = dict(ctx, title=_ident["title"])
                if _ident["is_accompaniment"] and \
                        not ctx.get("accompaniment_file"):
                    _ctx_cover["accompaniment_file"] = path
                _r = cmd_sing_cover(_ctx_cover, _cover_arg,
                                    mp3_fallback=True)
                if _r:
                    if _r.get("text"):
                        _r["text"] = (
                            f"收到 {name}，先认出是《{_ident['title']}》"
                            f"（{_ident['source']}），优先找工程/MIDI "
                            "照谱唱，比直接粗扒 mp3 准。\n" + _r["text"])
                    return _r
                _fallback = (
                    f"收到 {name}，认出是《{_ident['title']}》先找了"
                    "工程/MIDI，没找到带歌词的谱，降级 mp3粗扒：")
                title = _ident["title"][:29]
            elif _direct:
                _fallback = f"收到 {name}，按你说的直接照音频扒，mp3粗扒："
            else:
                _fallback = (f"收到 {name}，文件名认不出歌名，没法先找"
                             "工程/MIDI，降级 mp3粗扒：")
            mel, bpm = notes_from_mp3(path)
            notes = notes_from_melody(mel, bpm, lyric_chars)
            ctx = dict(ctx, bpm=bpm, title=title, wait_kind="file_mp3")
            info = _fallback + "只扒音高走向，节奏/装饰音靠补，本地音源做不到跟原唱一模一样，调子走向照原曲"
            info += _align_note(lyric_chars, len([n for n in notes if n[0] != "R"]))
            info += "。" if lyric_chars else "，没歌词先用「啦」哼唱——这首叫什么名？告诉我歌名下次先找工程/MIDI 照谱唱。"
    except Exception as e:
        return {"ok": True, "text": f"这个文件没读成（{e}），换个能认的格式再发我试试（发 /唱歌 格式 看列表）。"}
    lyrics = "".join(n[0] for n in notes if n[0] != "R")
    _pre = "带伴奏 " if want_accompaniment(arg, ctx) else ""
    r = cmd_sing(ctx, _pre + f"歌词:{display_lyrics or lyrics}", notes=notes, display_lyrics=display_lyrics or lyrics)
    if r.get("text"):
        r["text"] = info + "\n" + r["text"]
    return r


def sing_file_rules_selftest():
    assert _align_note(list("abc"), 3).endswith("一一对齐。")
    assert "多的音符" in _align_note(list("ab"), 5)
    assert "没硬塞" in _align_note(list("abcdef"), 3)
    assert _align_note(None, 3) == ""
    src = open(__file__, encoding="utf-8").read()
    assert "默认纯干声" in src  # 伴奏默认不带(2026-12-27定版)
    assert want_accompaniment("带伴奏 江南") and not want_accompaniment("江南") and want_accompaniment("", {"accompaniment_file": "x.mp3"}) and not want_accompaniment("带伴奏 纯干声")
    assert "mp3粗扒" in src and "直接读文件唱" in src
    _w = sing_wait_text("zh", "千本樱", "词", 0, {"wait_kind": "cover_channel", "accompaniment_source": "midi_tracks"}, accompaniment=True, notes=[("词", "E4", "1/4")])
    assert "照谱唱" in _w and "带伴奏" in _w and "轮询" not in _w and "在唱了" not in _w
    _w2 = sing_wait_text("zh", "江南", "词", 2, {}, accompaniment=False, theme="江南")
    assert "前面还有2首" in _w2 and "现编现唱" in _w2 and "纯干声" in _w2
    _w3 = sing_wait_text("zh", "此情", "词", 0, {"wait_kind": "file_project", "accompaniment_source": "compose"}, accompaniment=True, notes=[("词", "E4", "1/4")])
    assert "照工程唱" in _w3 and "带伴奏" in _w3
    # 伴奏自洽: 文件优先 > 多轨抽轨 > 单轨现编
    _mt = [{"name": "mainline", "notes": [{"start": 8, "dur": 1, "pitch": 67, "ch": 0}], "lyrics": [], "programs": {0: 0}},
           {"name": "piano", "notes": [{"start": 8, "dur": 2, "pitch": 60, "ch": 1}], "lyrics": [], "programs": {1: 0}},
           {"name": "drums", "notes": [{"start": 9, "dur": 0.25, "pitch": 36, "ch": 9}], "lyrics": [], "programs": {}}]
    _p = accompaniment_plan(_mt, 0, bpm=120)
    assert _p["source"] == "midi_tracks" and len(_p["tracks"]) == 2
    assert _p["tracks"][0]["notes"][0][0] == 4  # -t0+4拍前奏对齐
    assert _p["tracks"][1]["channel"] == 9  # 鼓轨保留
    assert accompaniment_plan(_mt[:1], 0)["source"] == "compose"
    assert accompaniment_plan(_mt, 0, acc_file="x.mp3")["source"] == "file"
    # 伴奏质量判定 (2026-12-27): 皓神型坏伴奏不复用改现编,
    # 江南型齐全伴奏复用; 明确就要原伴奏尊重+明说
    def _acc_tr(name, prog, pitches, ch=1, step=1.0):
        return {"name": name, "lyrics": [], "programs": {ch: prog},
                "notes": [{"start": i * step, "dur": step, "pitch": p,
                           "ch": ch} for i, p in enumerate(pitches)]}
    _mel = _acc_tr("melody", 107, [64 + (i % 8) for i in range(96)], ch=0)
    _bad = [_mel,
            _acc_tr("02 Accompaniment", 24, [52 + (i % 5) for i in range(48)], ch=1, step=2.0),
            _acc_tr("03 Bass", 32, [50] * 31 + [45, 47, 48, 50, 50], ch=2, step=5.0),
            _acc_tr("04 Sustained Air", 89, [52, 59, 57] * 15, ch=3, step=4.0),
            _acc_tr("05 Octave Doubling", 107, [59 + (i % 7) for i in range(28)], ch=4, step=3.0)]
    _q = accompaniment_quality(_bad, 0)
    assert not _q["ok"] and _q["metrics"]["bass_top_share"] >= 0.7, _q
    _pb = accompaniment_plan(_bad, 0, bpm=75)
    assert _pb["source"] == "compose" and "质量不行" in _pb["note"], _pb
    _pf = accompaniment_plan(_bad, 0, bpm=75, force_midi=True)
    assert _pf["source"] == "midi_tracks" and "质量提醒" in _pf["note"]
    _good = [_mel,
             _acc_tr("bass", 33, [36 + (i % 12) for i in range(96)], ch=1),
             _acc_tr("piano", 0, [48 + (i % 24) for i in range(192)], ch=2, step=0.5),
             _acc_tr("strings", 48, [55 + (i % 10) for i in range(48)], ch=3, step=2.0),
             {"name": "drums", "lyrics": [], "programs": {},
              "notes": [{"start": i * 0.5, "dur": 0.1, "pitch": 36, "ch": 9}
                        for i in range(192)]}]
    _q2 = accompaniment_quality(_good, 0)
    assert _q2["ok"], _q2
    assert accompaniment_plan(_good, 0, bpm=120)["source"] == "midi_tracks"
    assert _FORCE_MIDI_ACC_RE.search("就要原伴奏别换")
    # TYPE0 一轨多通道拆轨: 主旋律/贝斯/鼓分开, 不整轨当一轨
    _split = _split_tracks_by_channel([{
        "name": "", "lyrics": [(0, "啦")], "programs": {0: 66, 1: 33},
        "notes": ([{"start": i, "dur": 1, "pitch": 64 + i % 5, "ch": 0}
                   for i in range(16)]
                  + [{"start": i, "dur": 1, "pitch": 36 + i % 4, "ch": 1}
                     for i in range(16)]
                  + [{"start": i, "dur": 0.1, "pitch": 36, "ch": 9}
                     for i in range(16)])}])
    assert len(_split) == 3 and _split[0]["programs"] == {0: 66}
    assert pick_melody_track(_split)[0] == 0
    # mainline 识别: 轨道名压过一般旋律名; 文件名 mainline 单轨直认
    def _tr(nm, n=8, pitch=67):
        return {"name": nm, "lyrics": [],
                "notes": [{"start": i * 0.5, "dur": 0.5, "pitch": pitch, "ch": 0}
                          for i in range(n)]}
    assert pick_melody_track([_tr("melody"), _tr("mainline")])[0] == 1
    assert pick_melody_track([_tr("Main_Line")])[0] == 0
    assert pick_melody_track([_tr("", n=2)], "明月天涯_mainline.mid")[0] == 0
    assert _is_mainline_name("song-mainline.mid") and not _is_mainline_name("song.mid")
    _u = TEXTS["zh"]["usage"]
    assert "工程文件优先" in _u and "带 mainline 的轨优先认" in _u  # 工程>MIDI, mainline 只是 MIDI 挑轨信号
    assert _u.index("直接 @我把想唱的说清楚效果最好") < _u.index("回主题")  # 开头先说@直说效果最好, 指令是快捷方式
    assert _u.index("可带风格") < _u.index("翻唱回歌名") < _u.index("唱完想要工程")  # 翻唱发文件不放最前, 正常陈述不防御强调
    # 混音优化: 压伴奏为主, 人声自然响度不硬拉(增益封顶+3)
    import local_sing
    vg, ag = local_sing.mix_gains(-23.5, -6.8)
    assert vg == 3.0 and ag < -10, (vg, ag)
    vg2, ag2 = local_sing.mix_gains(-20.0, -22.0)
    assert vg2 == 0 and ag2 == 0, (vg2, ag2)  # 本就平衡不动
    lsrc = open(local_sing.__file__, encoding="utf-8").read()
    assert "sidechaincompress" in lsrc and "mix_vocal_accompaniment" in lsrc
    # 支持格式列表子页 + 新格式解析(合成样本, 非真机文件)
    assert is_format_list_arg("格式") and is_format_list_arg("formats")
    assert not is_format_list_arg("格式之歌")
    _fl = format_list_text("zh")
    assert "支持识别、也会按需求向你索要" in format_list_text("zh")
    assert "[只读]" in format_list_text("zh") and "[可输出]" in format_list_text("zh")
    assert "识别和索要共用这一份列表" in format_list_text("zh")
    for _kw in (".ccs", ".svp", ".ds", ".musicxml", "NEUTRINO", ".ust", ".acep", "/唱歌 格式"):
        assert _kw in _fl or _kw in TEXTS["zh"]["usage"], _kw
    import tempfile, zipfile as _zf
    _td = tempfile.mkdtemp()
    def _w(nm, content, mode="w"):
        fp = os.path.join(_td, nm)
        with open(fp, mode, encoding=None if "b" in mode else "utf-8") as f:
            f.write(content)
        return fp
    _svp = _w("t.svp", json.dumps({"time": {"tempo": [{"bpm": 90}]}, "tracks": [
        {"name": "main", "mainGroup": {"notes": [
            {"onset": 0, "duration": 705600000, "pitch": 60, "lyrics": "你"},
            {"onset": 705600000, "duration": 705600000, "pitch": 62, "lyrics": "好"}]},
         "mainRef": {"database": {"name": "TestVoice"}}}]}))
    _b, _l, _n, _v = parse_vocal_project(_svp, "t.svp")
    assert _b == 90 and len(_n) == 2 and _n[1][2] == 62 and _v == "TestVoice", (_b, _n)
    _ccs = _w("t.ccs", '<Scenario><Sequence><Scene><Units>'
              '<Unit Category="SingerSong" Name="Sasara"><Song>'
              '<Tempo><Sound Tempo="100"/></Tempo><Score>'
              '<Note Clock="0" Duration="960" PitchStep="0" PitchOctave="4" Lyric="さ"/>'
              '<Note Clock="960" Duration="960" PitchStep="2" PitchOctave="4" Lyric="ー"/>'
              '</Score></Song></Unit></Units></Scene></Sequence></Scenario>')
    _b, _l, _n, _v = parse_vocal_project(_ccs, "t.ccs")
    assert _b == 100 and _n[0][2] == 60 and _n[1][3] == "-", (_b, _n)
    _ds = _w("t.ds", json.dumps([{"offset": 0, "text": "你好",
             "note_seq": "C4 D4 rest", "note_dur": "0.5 0.5 0.5",
             "note_slur": "0 1 0"}]))
    _b, _l, _n, _v = parse_vocal_project(_ds, "t.ds")
    assert len(_n) == 2 and _n[1][3] == "-", _n
    _mx = ('<?xml version="1.0"?><score-partwise><part><measure>'
           '<attributes><divisions>2</divisions></attributes>'
           '<direction><sound tempo="80"/></direction>'
           '<note><pitch><step>C</step><octave>4</octave></pitch>'
           '<duration>2</duration><lyric><text>你</text></lyric></note>'
           '<note><pitch><step>D</step><octave>4</octave></pitch>'
           '<duration>2</duration><tie type="stop"/>'
           '<lyric><text>好</text></lyric></note>'
           '</measure></part></score-partwise>')
    _b, _l, _n, _v = parse_vocal_project(_w("t.musicxml", _mx), "t.musicxml")
    assert _b == 80 and len(_n) == 2 and _n[1][3] == "-", (_b, _n)
    _mxl = os.path.join(_td, "t.mxl")
    with _zf.ZipFile(_mxl, "w") as _z:
        _z.writestr("score.musicxml", _mx)
    assert len(parse_vocal_project(_mxl, "t.mxl")[2]) == 2
    _ust = _w("t.ust", "[#SETTING]\nTempo=120\n[#0000]\nLength=480\nLyric=あ\nNoteNum=60\n"
              "[#0001]\nLength=480\nLyric=R\nNoteNum=60\n[#TRACKEND]\n")
    _b, _l, _n, _v = parse_vocal_project(_ust, "t.ust")
    assert len(_n) == 1 and _n[0][3] == "あ", _n
    _acep = os.path.join(_td, "t.acep")
    with _zf.ZipFile(_acep, "w") as _z:
        _z.writestr("project.json", json.dumps({"bpm": 110, "tracks": [{"notes": [
            {"start": i * 480, "dur": 480, "pitch": 60 + i, "lyric": "啦"}
            for i in range(4)]}]}))
    _b, _l, _n, _v = parse_vocal_project(_acep, "t.acep")
    assert _b == 110 and len(_n) == 4, (_b, _n)
    # 音轨判定加强: 贝斯轨不抢主旋律; 两轨接近拿不准列候选
    _bass = {"name": "bass", "lyrics": [], "programs": {0: 33},
             "notes": [{"start": i * 0.5, "dur": 0.5, "pitch": 40, "ch": 0}
                       for i in range(16)]}
    _mel = {"name": "", "lyrics": [], "programs": {},
            "notes": [{"start": i * 0.5, "dur": 0.45, "pitch": 64 + (i % 5), "ch": 0}
                      for i in range(16)]}
    assert pick_melody_track([_bass, _mel])[0] == 1
    assert melody_track_ambiguous([_bass, _mel]) is None
    _mel2 = {"name": "", "lyrics": [], "programs": {},
             "notes": [{"start": i * 0.5, "dur": 0.45, "pitch": 62 + (i % 4), "ch": 0}
                       for i in range(16)]}
    _amb = melody_track_ambiguous([_mel, _mel2])
    assert _amb and len(_amb) == 2, _amb
    assert "第1轨" in track_choice_list(_amb)
    assert parse_track_choice("第2轨") == 1
    assert parse_cover_arg("翻唱 周杰伦-东风破")[0] == "东风破"
    assert parse_cover_arg("翻唱 东风破")[1] == ""
    assert project_has_lyrics([(0,1,60,"ai"),(1,1,62,"cong"),(2,1,64,"-")])
    assert not project_has_lyrics([(0,1,60,"啦"),(1,1,62,"la"),(2,1,64,"-")])
    assert not project_has_lyrics([])
    # 分轨工程 (2026-12-27): 补音轨合并, 同旋律副本/和声不合并
    _main = [(float(i), 0.5, 60 + i, "あ") for i in range(0, 8, 2)]
    _fill = [(float(i) + 1, 0.5, 62 + i, "い") for i in range(0, 8, 2)]
    _lab, _merged, _v = merge_project_tracks(
        [("main", _main), ("sub", _fill)])
    assert len(_merged) == 8 and "补音轨" in _lab, (_lab, _merged)
    _dup = [(float(i), 0.5, 60 + i, "あ") for i in range(0, 8, 2)]
    _lab, _merged, _v = merge_project_tracks(
        [("main", _main), ("soft", _dup)])
    assert len(_merged) == 4 and "补音轨" not in _lab, (_lab, _merged)
    _harm = [(float(i), 0.5, 67 + i, "あ") for i in range(0, 8, 2)]
    _lab, _merged, _v = merge_project_tracks(
        [("main", _main), ("harm", _harm)])
    assert len(_merged) == 4 and "补音轨" not in _lab, (_lab, _merged)
    # 乐器轨在休止处填音 (无歌词) 不误并成人声
    _piano = [(float(i) + 1, 0.5, 62 + i, "啦") for i in range(0, 8, 2)]
    _lab, _merged, _v = merge_project_tracks(
        [("main", _main), ("piano", _piano)])
    assert len(_merged) == 4, (_lab, _merged)
    assert parse_cover_arg("古风 江南") is None
    # 谱面缓存管理指令解析 (2026-12-27)
    assert parse_cache_arg("缓存 换一份 千本樱")[:3] == ("swap", "千本樱", None)
    assert parse_cache_arg("缓存 删除 千本樱 MIDI")[:3] == ("delete", "千本樱", "midi")
    assert parse_cache_arg("缓存 不用 工程 千本樱")[:3] == ("block", "千本樱", "project")
    assert parse_cache_arg("缓存 列表")[0] == "list"
    assert parse_cache_arg("缓存")[0] == "help"
    assert parse_cache_arg("古风 江南") is None
    assert "缓存 换一份" in TEXTS["zh"]["usage"]
    # mp3 先认歌名找工程/MIDI, 找不到再粗扒 (2026-12-27)
    assert "先认歌名找工程/MIDI" in TEXTS["zh"]["usage"]
    # 菜单/usage 口径对齐: 没歌词配原词不哼唱, 不留旧说法
    assert "没歌词配原歌词" not in TEXTS["zh"]["usage"] and "默认纯干声，说带伴奏才带" in TEXTS["zh"]["usage"]  # 页面不强调无词、伴奏默认不带
    assert "没歌词先用" not in TEXTS["zh"]["usage"]
    assert "找不到再粗扒" in format_list_text("zh")
    # /音乐菜单唱歌行精简, 细则只在/唱歌追问 (2026-12-27)
    assert "细则发 /唱歌" not in TEXTS["zh"]["usage"]
    assert "/唱歌 PV" in TEXTS["zh"]["usage"] and "/唱歌 格式" in TEXTS["zh"]["usage"]
    _id = identify_song_from_audio("林俊杰 - 江南.mp3")
    assert _id["title"] == "江南" and _id["artist"] == "林俊杰", _id
    assert identify_song_from_audio("江南.mp3")["title"] == "江南"
    assert identify_song_from_audio("Os-宇宙人.mp3")["title"] == "Os-宇宙人"
    assert identify_song_from_audio("01. 千本樱 [HQ].mp3")["title"] == "千本樱"
    assert identify_song_from_audio("audio.mp3") is None
    assert identify_song_from_audio("123456.mp3") is None
    assert identify_song_from_audio(
        "6v9cJYRlDsIjHFRwe0CIHEKTEZVh6Pp0CbJjRxhw-0.mp3") is None
    _id2 = identify_song_from_audio("江南 伴奏.mp3")
    assert _id2["title"] == "江南" and _id2["is_accompaniment"], _id2
    assert identify_song_from_audio(
        "x.mp3", "这首是东风破 照着唱")["title"] == "东风破"
    # 找谱没找到带歌词的谱: mp3_fallback 回 None 让调用方粗扒,
    # 不把「请发歌词」发出去; 普通翻唱仍回明说文本
    import midi_channels as _mc3
    _orig = (_mc3.find_project, _mc3.find_project_online, _mc3.find_midi)
    _order = []
    _mc3.find_project = lambda *a, **k: _order.append("local_project")
    _mc3.find_project_online = lambda *a, **k: (
        _order.append("online_project"),
        {"ok": False, "tried": ["工程渠道"]})[1]
    _mc3.find_midi = lambda *a, **k: (
        _order.append("midi"), {"ok": False, "tried": ["MIDI渠道"]})[1]
    try:
        cmd_sing_cover({}, "翻唱 本地只有MIDI的歌")
        assert _order == ["local_project", "online_project", "midi"], _order
        assert cmd_sing_cover({}, "翻唱 不存在的歌xyz",
                              mp3_fallback=True) is None
        _r = cmd_sing_cover({}, "翻唱 不存在的歌xyz")
        assert _r and "没找到靠谱工程/MIDI" in _r["text"], _r
        # 文件入口接线: mp3 认出歌名但没谱 -> 降级粗扒文案
        _fake = os.path.join(_td, "江南.mp3")
        open(_fake, "wb").write(b"fake")
        _g = globals()
        _orig_mp3, _orig_cmd = _g["notes_from_mp3"], _g["cmd_sing"]
        _g["notes_from_mp3"] = lambda p: (
            [{"start": i * 0.5, "dur": 0.5, "pitch": 64 + i % 3, "ch": 0}
             for i in range(8)], 90)
        _g["cmd_sing"] = lambda c, a, **k: {"ok": True, "text": "唱好了"}
        try:
            _r = cmd_sing_file({"media_path": _fake,
                                "media_name": "江南.mp3"}, "唱歌")
            assert "先找了工程/MIDI" in _r["text"] \
                and "降级 mp3粗扒" in _r["text"], _r
            _r = cmd_sing_file({"media_path": _fake,
                                "media_name": "江南.mp3"}, "直接扒这个唱")
            assert "按你说的直接照音频扒" in _r["text"], _r
        finally:
            _g["notes_from_mp3"], _g["cmd_sing"] = _orig_mp3, _orig_cmd
    finally:
        (_mc3.find_project, _mc3.find_project_online,
         _mc3.find_midi) = _orig
    import midi_channels as _mc2
    _mc2.selftest()
    print("sing file rules selftest ok")

def main():
    p = argparse.ArgumentParser()
    p.add_argument("sub")
    p.add_argument("job", nargs="?", default="")
    p.add_argument("--ctx", default="{}")
    p.add_argument("--arg", default="")
    p.add_argument("--lyrics", default="")
    p.add_argument("--notes", default="")
    p.add_argument("--pron-map", default="",
                   help='人名发音映射 JSON, 如 {"naoto":"なおと","小新":"しゃおしん"};'
                        "展示歌词人名原样, 只演唱时用映射发音")
    p.add_argument("--display-lyrics", default="",
                   help="展示版歌词(人名原样); 与 --notes 同用时 notes 写发音")
    p.add_argument("--bpm", type=int, default=0)
    a = p.parse_args()
    if a.sub == "selftest":
        sing_file_rules_selftest(); return
    if a.sub == "worker":
        worker(a.job)
        return
    if a.sub == "queue-worker":
        queue_worker()
        return
    if a.sub == "pv-worker":
        pv_worker(a.job)
        return
    if a.sub == "audio-fallback":
        audio_fallback_worker(a.job)
        return
    if a.sub == "file":
        ctx = json.loads(a.ctx)
        print(json.dumps(cmd_sing_file(ctx, a.arg), ensure_ascii=False))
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
