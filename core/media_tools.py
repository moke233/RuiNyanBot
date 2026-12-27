#!/usr/bin/env python3
"""语音转文字 + 字幕生成 + 视频压缩/GIF (2026-12-22 本地轻量清单第二批)。

/转文字 [中文|日语|英语|自动]: 语音/音频/视频转稿, 本地 Whisper 小模型
  (faster-whisper base int8, CPU 跑, 不花积分不上传)。
/字幕 [srt|vtt|txt] [语言] [硬字幕]: 视频/音频出字幕文件, 硬字幕另出
  烧录好的 mp4。
/压缩视频 [目标MB|720p|480p|GIF 起始秒 时长秒]: ffmpeg 本地压大小/截 GIF,
  发群投稿前压一压。

用法: 先发指令再把音频/视频发我 (10 分钟追问), 或带附件发指令,
或引用一条音频/视频发指令 (QQ 官方引用不带附件, 用同群你最近发的
一条, 30 分钟内)。纯本地/非智能体模式可直接用: 模型与依赖获取方式
见 core/media-tools.md, 不打包大模型本体。
所有人可用, 每人冷却 60 秒 (指定的人不受限), 全局单任务串行队列
(CPU 有限, 转写/转码不并行抢), 等待满 3 个婉拒。投递复用 sing.py
的 QQ/TG/DC 通道。
"""
import argparse, fcntl, json, os, re, shutil, subprocess, sys, time
import uuid, wave
from datetime import datetime
from zoneinfo import ZoneInfo

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root
_CORE_DIR = os.path.dirname(os.path.abspath(__file__))
if _CORE_DIR not in sys.path:
    sys.path.insert(0, _CORE_DIR)  # 兄弟脚本同在 core/
DATA = os.environ.get("QQ_DATA_DIR") or os.path.join(BASE, "data")
STATE_PATH = os.environ.get("MEDIA_TOOLS_STATE_PATH") or os.path.join(
    DATA, "media_tools_state.json")
JOBS_DIR = os.path.join(DATA, "media_tools_jobs")
ARCHIVE_DIR = os.environ.get("MEDIA_TOOLS_ARCHIVE_DIR") or os.path.join(
    DATA, "media_tools_archive")
GROUP_MEDIA = os.path.join(DATA, "group_media.jsonl")
TZ = ZoneInfo("Asia/Shanghai")
COOLDOWN_SECS = 60
QUEUE_MAX_WAITING = 3
MAX_INPUT_BYTES = 50 * 1024 * 1024
MAX_ASR_SECS = 600          # 转文字/字幕最长 10 分钟
MAX_COMPRESS_SECS = 1800    # 压缩/GIF 源最长 30 分钟
RECENT_MEDIA_SECS = 1800    # QQ 同群最近媒体兜底窗口
# 模型: faster-whisper base int8 (约 142MB)。获取:
#   pip install --target vendor faster-whisper
#   python3 -c "from huggingface_hub import snapshot_download; \
#     snapshot_download('Systran/faster-whisper-base', \
#       local_dir='data/models/faster-whisper-base')"
# 也可 WHISPER_MODEL_DIR 指到任意 faster-whisper 模型目录 (tiny 更快
# 更省, small 更准更慢); WHISPER_MODEL=tiny|base|small 时走 HF 缓存名。
# 授权: Whisper 权重 MIT (OpenAI), faster-whisper/CTranslate2 MIT。
MODEL_DIR = os.environ.get("WHISPER_MODEL_DIR") or os.path.join(
    DATA, "models", "faster-whisper-base")
MODEL_NAME = os.environ.get("WHISPER_MODEL") or "base"

AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".oga", ".opus",
              ".flac", ".amr", ".silk", ".wma", ".aiff", ".caf"}
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".flv", ".m4v",
              ".3gp", ".ts", ".wmv", ".gif"}

TEXTS = {
    "zh": {
        "usage_transcribe": ("把语音/音频/视频发我就行（10分钟内有效），我本地转成文字。\n"
                             "· 可带语言：/转文字 日语、/转文字 英语，不写默认中文\n"
                             "· 也可以先发文件，再发 /转文字（用你最近发的那条）\n"
                             "· 最长10分钟，本地 Whisper 小模型转，不上传"),
        "usage_subtitle": ("把视频/音频发我就行（10分钟内有效），我出字幕文件。\n"
                           "· 默认 srt；/字幕 vtt、/字幕 txt 换格式\n"
                           "· /字幕 硬字幕 另外烧一版带字幕的 mp4\n"
                           "· 可带语言：/字幕 日语，不写默认中文；最长10分钟"),
        "usage_compress": ("把视频发我就行（10分钟内有效），我本地压大小。\n"
                           "· /压缩视频 10MB 压到指定大小（不写默认10MB）\n"
                           "· /压缩视频 720p / 480p 按分辨率压\n"
                           "· /压缩视频 GIF 0 5 从0秒截5秒做 GIF\n"
                           "· 也可以先发视频，再发 /压缩视频（用你最近发的那条）"),
        "accepted": "🎧 收到，本地处理中，稍等一下，好了发你~",
        "queued": "🎧 排上了，前面还有{pos}个，处理完发你~",
        "cooldown": "刚处理过一个啦，歇会儿，{secs}秒后再喊我。",
        "busy": "前面排了3个啦，CPU 处理不过来，稍等一下再点。",
        "no_media": "没拿到文件。先发 /{cmd} 再把音频/视频发我，或者带附件发指令。",
        "bad_type": "这个文件我处理不了（{name}）。转文字/字幕要音频或视频，压缩视频要视频。",
        "too_big": "文件太大了（{mb}MB，上限50MB），截短一点再发我。",
        "too_long": "太长了（{dur}，上限{limit}），截短一点再发我。",
        "no_audio": "这个视频里没有音轨，转不出文字/字幕。",
        "no_speech": "听完了，没听出说话声（可能是纯音乐/静音），没生成文字。",
        "model_missing": "本地转写模型还没装好（faster-whisper base），找主人看一下 media-tools 说明。",
        "ffmpeg_missing": "本地 ffmpeg 没装好，找主人看一下。",
        "fail": "这个没处理成，生成出错了，稍后再试。",
        "done_transcribe": "📝 转好了（{dur}，本地 Whisper）：\n{text}",
        "done_transcribe_file": "📝 转好了（{dur}，太长发文件了），开头是：\n{text}",
        "done_subtitle": "🎬 字幕好了（{fmt}，{n}条，{dur}），文件发你了。",
        "done_burn": "🎬 硬字幕版也烧好了，mp4 一并发你。",
        "done_compress": "🎬 压好了：{before} → {after}（{dur}），文件发你了。",
        "done_gif": "🎞️ GIF 截好了（{dur}，{after}），发你了。",
        "already_small": "这个视频本来就只有{after}，不用压啦。想截 GIF 发 /压缩视频 GIF 0 5。",
        "send_fail": "处理好了但文件没发出去（多半是群里没开机器人主动发言），再 @ 我一次试试。",
        "recent_note": "（用的是你最近发的那条：{name}）",
    },
    "zh-tw": {
        "usage_transcribe": ("把語音/音訊/影片發我就行（10分鐘內有效），我本地轉成文字。\n"
                             "· 可帶語言：/轉文字 日語、/轉文字 英語，不寫預設中文\n"
                             "· 也可以先發檔案，再發 /轉文字（用你最近發的那條）\n"
                             "· 最長10分鐘，本地 Whisper 小模型轉，不上傳"),
        "usage_subtitle": ("把影片/音訊發我就行（10分鐘內有效），我出字幕檔。\n"
                           "· 預設 srt；/字幕 vtt、/字幕 txt 換格式\n"
                           "· /字幕 硬字幕 另外燒一版帶字幕的 mp4\n"
                           "· 可帶語言：/字幕 日語，不寫預設中文；最長10分鐘"),
        "usage_compress": ("把影片發我就行（10分鐘內有效），我本地壓大小。\n"
                           "· /壓縮影片 10MB 壓到指定大小（不寫預設10MB）\n"
                           "· /壓縮影片 720p / 480p 按解析度壓\n"
                           "· /壓縮影片 GIF 0 5 從0秒截5秒做 GIF\n"
                           "· 也可以先發影片，再發 /壓縮影片（用你最近發的那條）"),
        "accepted": "🎧 收到，本地處理中，稍等一下，好了發你~",
        "queued": "🎧 排上了，前面還有{pos}個，處理完發你~",
        "cooldown": "剛處理過一個啦，歇會兒，{secs}秒後再喊我。",
        "busy": "前面排了3個啦，CPU 處理不過來，稍等一下再點。",
        "no_media": "沒拿到檔案。先發 /{cmd} 再把音訊/影片發我，或者帶附件發指令。",
        "bad_type": "這個檔案我處理不了（{name}）。轉文字/字幕要音訊或影片，壓縮影片要影片。",
        "too_big": "檔案太大了（{mb}MB，上限50MB），截短一點再發我。",
        "too_long": "太長了（{dur}，上限{limit}），截短一點再發我。",
        "no_audio": "這個影片裡沒有音軌，轉不出文字/字幕。",
        "no_speech": "聽完了，沒聽出說話聲（可能是純音樂/靜音），沒生成文字。",
        "model_missing": "本地轉寫模型還沒裝好（faster-whisper base），找主人看一下 media-tools 說明。",
        "ffmpeg_missing": "本地 ffmpeg 沒裝好，找主人看一下。",
        "fail": "這個沒處理成，生成出錯了，稍後再試。",
        "done_transcribe": "📝 轉好了（{dur}，本地 Whisper）：\n{text}",
        "done_transcribe_file": "📝 轉好了（{dur}，太長發檔案了），開頭是：\n{text}",
        "done_subtitle": "🎬 字幕好了（{fmt}，{n}條，{dur}），檔案發你了。",
        "done_burn": "🎬 硬字幕版也燒好了，mp4 一併發你。",
        "done_compress": "🎬 壓好了：{before} → {after}（{dur}），檔案發你了。",
        "done_gif": "🎞️ GIF 截好了（{dur}，{after}），發你了。",
        "already_small": "這個影片本來就只有{after}，不用壓啦。想截 GIF 發 /壓縮影片 GIF 0 5。",
        "send_fail": "處理好了但檔案沒發出去，再 @ 我一次試試。",
        "recent_note": "（用的是你最近發的那條：{name}）",
    },
    "ja": {
        "usage_transcribe": ("ボイス/音声/動画を送ってね（10分以内有効）、ローカルで文字起こしするよ。\n"
                             "· 言語指定可：/文字起こし 日本語、/文字起こし 英語（既定は中国語）\n"
                             "· 先にファイルを送ってから /文字起こし でもOK（直近のを使う）\n"
                             "· 最大10分、ローカルWhisper小モデル、アップロードなし"),
        "usage_subtitle": ("動画/音声を送ってね（10分以内有効）、字幕ファイルを作るよ。\n"
                           "· 既定srt；/字幕作成 vtt、/字幕作成 txt で形式変更\n"
                           "· /字幕作成 焼き付け で字幕入りmp4も作る\n"
                           "· 言語指定可：/字幕作成 日本語（既定は中国語）；最大10分"),
        "usage_compress": ("動画を送ってね（10分以内有効）、ローカルで圧縮するよ。\n"
                           "· /動画圧縮 10MB 指定サイズに（既定10MB）\n"
                           "· /動画圧縮 720p / 480p 解像度指定\n"
                           "· /動画圧縮 GIF 0 5 0秒から5秒GIF\n"
                           "· 先に動画を送ってから /動画圧縮 でもOK（直近のを使う）"),
        "accepted": "🎧 受け取った、ローカル処理中。少し待ってね~",
        "queued": "🎧 並んだよ、前に{pos}個。終わったら送るね~",
        "cooldown": "さっき処理したばかり、{secs}秒待ってね。",
        "busy": "3個並んでるから少し待ってね。",
        "no_media": "ファイルが届いてない。先に /{cmd} してから音声/動画を送ってね。",
        "bad_type": "このファイルは処理できない（{name}）。文字起こし/字幕は音声か動画、圧縮は動画でね。",
        "too_big": "ファイルが大きすぎ（{mb}MB、上限50MB）。短くして送ってね。",
        "too_long": "長すぎ（{dur}、上限{limit}）。短くして送ってね。",
        "no_audio": "この動画には音声トラックがないよ。",
        "no_speech": "聞いたけど話し声がなかった（音楽/無音かも）。",
        "model_missing": "ローカル文字起こしモデル未導入（faster-whisper base）。管理人さんに確認してね。",
        "ffmpeg_missing": "ローカルffmpegが未導入みたい。管理人さんに確認してね。",
        "fail": "処理できなかった、生成でエラーみたい。後でまた試してね。",
        "done_transcribe": "📝 文字起こし完了（{dur}、ローカルWhisper）：\n{text}",
        "done_transcribe_file": "📝 文字起こし完了（{dur}、長いのでファイルで）、冒頭：\n{text}",
        "done_subtitle": "🎬 字幕できた（{fmt}、{n}件、{dur}）、ファイル送ったよ。",
        "done_burn": "🎬 焼き付け版mp4も一緒に送ったよ。",
        "done_compress": "🎬 圧縮完了：{before} → {after}（{dur}）、ファイル送ったよ。",
        "done_gif": "🎞️ GIFできた（{dur}、{after}）、送ったよ。",
        "already_small": "この動画はもともと{after}しかないから圧縮不要だよ。GIFなら /動画圧縮 GIF 0 5。",
        "send_fail": "処理はできたけどファイルが送れなかった。もう一度@してね。",
        "recent_note": "（直近に送ったのを使った：{name}）",
    },
    "en": {
        "usage_transcribe": ("Send me a voice/audio/video (valid 10 min) and I'll transcribe it locally.\n"
                             "· Language optional: /transcribe japanese, /transcribe english (default Chinese)\n"
                             "· Or send the file first, then /transcribe (uses your latest)\n"
                             "· Max 10 min, local Whisper small model, nothing uploaded"),
        "usage_subtitle": ("Send me a video/audio (valid 10 min) and I'll make a subtitle file.\n"
                           "· Default srt; /subtitle vtt or /subtitle txt to change format\n"
                           "· /subtitle burn also renders an mp4 with burned-in subtitles\n"
                           "· Language optional: /subtitle japanese (default Chinese); max 10 min"),
        "usage_compress": ("Send me a video (valid 10 min) and I'll compress it locally.\n"
                           "· /compress-video 10MB to a target size (default 10MB)\n"
                           "· /compress-video 720p / 480p by resolution\n"
                           "· /compress-video GIF 0 5 for a 5s GIF from 0s\n"
                           "· Or send the video first, then /compress-video (uses your latest)"),
        "accepted": "🎧 Got it, processing locally — hang on~",
        "queued": "🎧 Queued, {pos} ahead. I'll send it when done~",
        "cooldown": "Just did one — try again in {secs}s.",
        "busy": "Three already queued — try again in a bit.",
        "no_media": "No file received. Send /{cmd} first, then the audio/video, or attach it to the command.",
        "bad_type": "I can't process that file ({name}). Transcribe/subtitle need audio or video; compress needs video.",
        "too_big": "File too big ({mb}MB, max 50MB) — trim it and resend.",
        "too_long": "Too long ({dur}, max {limit}) — trim it and resend.",
        "no_audio": "That video has no audio track to transcribe.",
        "no_speech": "Listened through — no speech heard (music/silence?), nothing generated.",
        "model_missing": "Local transcription model isn't installed yet (faster-whisper base) — ask the owner to check the media-tools notes.",
        "ffmpeg_missing": "Local ffmpeg isn't installed — ask the owner to check.",
        "fail": "That one didn't work out — generation error. Try later.",
        "done_transcribe": "📝 Transcribed ({dur}, local Whisper):\n{text}",
        "done_transcribe_file": "📝 Transcribed ({dur}, sent as file), starts with:\n{text}",
        "done_subtitle": "🎬 Subtitles ready ({fmt}, {n} cues, {dur}) — file sent.",
        "done_burn": "🎬 Burned-in mp4 sent too.",
        "done_compress": "🎬 Compressed: {before} → {after} ({dur}) — file sent.",
        "done_gif": "🎞️ GIF ready ({dur}, {after}) — sent.",
        "already_small": "That video is already only {after} — no need to compress. For a GIF: /compress-video GIF 0 5.",
        "send_fail": "Processed but the file couldn't be sent — @ me again.",
        "recent_note": "(used your latest file: {name})",
    },
}

CMD_OF = {"transcribe": "转文字", "subtitle": "字幕", "compress": "压缩视频"}
LANG_WORDS = [
    ("zh", r"中文|汉语|漢語|普通话|中国語|chinese|\bzh\b"),
    ("ja", r"日语|日文|日本语|日本語|japanese|\bja\b"),
    ("en", r"英语|英文|英語|english|\ben\b"),
    (None, r"自动|自動|auto|自動検出"),
]


def lang_of(ctx):
    import sing
    lang = sing.lang_of(ctx)
    return lang if lang in TEXTS else "zh"


def fmt_dur(sec):
    sec = int(round(sec or 0))
    if sec < 60:
        return f"{sec}秒"
    return f"{sec // 60}分{sec % 60:02d}秒" if sec % 60 else f"{sec // 60}分钟"


def fmt_size(n):
    n = float(n or 0)
    if n < 1024 * 1024:
        return f"{n / 1024:.0f}KB"
    return f"{n / 1024 / 1024:.1f}MB"


# ---------------- 参数解析 ----------------
def parse_arg(kind, arg):
    """返回 opts dict。语言默认中文 (群里以中文为主), 自动=Whisper 检测。"""
    a = (arg or "").strip()
    opts = {"lang": "zh", "fmt": "srt", "burn": False,
            "target_mb": None, "height": None, "gif": None}
    for code, pat in LANG_WORDS:
        if re.search(pat, a, re.I):
            opts["lang"] = code
            break
    if kind == "subtitle":
        m = re.search(r"\b(srt|vtt|txt)\b", a, re.I)
        if m:
            opts["fmt"] = m.group(1).lower()
        if re.search(r"硬字幕|燒錄|烧录|焼き付け|burn", a, re.I):
            opts["burn"] = True
    if kind == "compress":
        m = re.search(r"gif\s*(\d+(?:\.\d+)?)?\s*[-~]?\s*(\d+(?:\.\d+)?)?",
                      a, re.I)
        if m and re.search(r"gif|动图|動圖", a, re.I):
            start = float(m.group(1)) if m.group(1) else 0.0
            dur = float(m.group(2)) if m.group(2) else 5.0
            opts["gif"] = {"start": max(0.0, start),
                           "dur": min(15.0, max(1.0, dur))}
        m = re.search(r"(\d+(?:\.\d+)?)\s*(?:mb|m|兆|メガ)", a, re.I)
        if m:
            opts["target_mb"] = min(100.0, max(0.5, float(m.group(1))))
        m = re.search(r"(1080|720|480|360)\s*p", a, re.I)
        if m:
            opts["height"] = int(m.group(1))
        if opts["target_mb"] is None and not opts["height"] \
                and not opts["gif"]:
            opts["target_mb"] = 10.0
    return opts


def _ext(path):
    return os.path.splitext(str(path or ""))[1].lower()


def pick_media(ctx, kind):
    """ctx 里的桥接已下载附件优先 (当前消息 > 引用), QQ 再退同群最近
    同一人发的音视频。返回 (path, filename, recent_bool) 或 (None,..)。
    只认桥接给的本地路径, 不认参数里的路径 (防群友指任意文件)。"""
    want_video = kind == "compress"
    cands = []
    if ctx.get("media_path"):
        cands.append({"path": ctx["media_path"],
                      "filename": ctx.get("media_name")})
    for key in ("attachments", "quoted_attachments"):
        for a in ctx.get(key) or []:
            if isinstance(a, dict) and a.get("path"):
                cands.append(a)
            elif isinstance(a, str) and a:
                cands.append({"path": a})
    for a in cands:
        p = a["path"]
        if not os.path.isfile(p):
            continue
        e = _ext(a.get("filename") or p)
        if want_video and e not in VIDEO_EXTS:
            continue
        if not want_video and e not in AUDIO_EXTS | VIDEO_EXTS:
            continue
        return p, a.get("filename") or os.path.basename(p), False
    # QQ: 同群同一人最近发的音视频 (ambient 索引, qq.mjs 写)
    if str(ctx.get("platform") or "qq").lower() == "qq" \
            and ctx.get("group_key") and ctx.get("uid"):
        try:
            rows = [json.loads(x) for x in
                    open(GROUP_MEDIA, encoding="utf-8") if x.strip()]
        except Exception:
            rows = []
        now = time.time()
        mine = [r for r in rows
                if r.get("group_openid") == ctx["group_key"]
                and r.get("sender_uid") == ctx["uid"]
                and now - float(r.get("at") or 0) <= RECENT_MEDIA_SECS
                and r.get("path") and os.path.isfile(r["path"])
                and (not want_video or _ext(r.get("filename")
                                            or r["path"]) in VIDEO_EXTS)]
        if mine:
            r = max(mine, key=lambda x: float(x.get("at") or 0))
            return r["path"], r.get("filename") or os.path.basename(
                r["path"]), True
    return None, None, False


# ---------------- 状态/队列 (串行单 worker) ----------------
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


def probe(path):
    """ffprobe: {duration, has_audio, has_video, width, height} 或 None。"""
    ff = shutil.which("ffprobe")
    if not ff:
        return None
    try:
        out = subprocess.run(
            [ff, "-v", "error", "-show_entries",
             "format=duration:stream=codec_type,width,height",
             "-of", "json", path],
            capture_output=True, text=True, timeout=30)
        d = json.loads(out.stdout)
    except Exception:
        return None
    streams = d.get("streams") or []
    v = next((s for s in streams if s.get("codec_type") == "video"), {})
    return {
        "duration": float((d.get("format") or {}).get("duration") or 0),
        "has_audio": any(s.get("codec_type") == "audio" for s in streams),
        "has_video": bool(v),
        "width": int(v.get("width") or 0),
        "height": int(v.get("height") or 0),
    }


def model_ready():
    if os.path.isfile(os.path.join(MODEL_DIR, "model.bin")):
        return True
    # WHISPER_MODEL 名模式靠 HF 缓存, 有 faster-whisper 包就算可试
    return bool(os.environ.get("WHISPER_MODEL"))


def cmd_media(ctx, kind, arg):
    lang = lang_of(ctx)
    T = TEXTS[lang]
    group_kind = ctx.get("group_kind") or "group"
    path, filename, recent = pick_media(ctx, kind)
    if not path:
        # 无文件: 存待处理参数 (桥接追问状态只存指令名), 回用法+追问;
        # 下一条媒体消息由桥接带 media_path 重新 dispatch 到这里。
        def save_pending(state):
            pend = state.setdefault("pending", {})
            pend[f"{ctx.get('platform')}:{ctx.get('group_key')}:"
                 f"{ctx.get('uid')}"] = {
                     "kind": kind, "arg": arg or "", "at": time.time()}
            # 顺手清过期 pending, 防无限涨
            for k in [k for k, v in pend.items()
                      if time.time() - float(v.get("at") or 0) > 900]:
                del pend[k]
        with_state(save_pending)
        return {"ok": True, "text": T[f"usage_{kind}"],
                "prompt_cmd": CMD_OF[kind]}
    # 有文件但参数空: 用追问时存的参数 (如 /压缩视频 GIF 后发视频)
    if not (arg or "").strip():
        def take_pending(state):
            pend = state.get("pending") or {}
            rec = pend.pop(f"{ctx.get('platform')}:{ctx.get('group_key')}"
                           f":{ctx.get('uid')}", None)
            return rec
        rec = with_state(take_pending)
        if rec and rec.get("kind") == kind \
                and time.time() - float(rec.get("at") or 0) <= 900:
            arg = rec.get("arg") or ""
    opts = parse_arg(kind, arg)
    size = os.path.getsize(path)
    if size > MAX_INPUT_BYTES:
        return {"ok": True, "text": T["too_big"].format(
            mb=f"{size / 1024 / 1024:.0f}")}
    if not shutil.which("ffmpeg"):
        return {"ok": True, "text": T["ffmpeg_missing"]}
    info = probe(path)
    if not info or not info["duration"]:
        return {"ok": True, "text": T["bad_type"].format(name=filename)}
    if kind in ("transcribe", "subtitle"):
        if not info["has_audio"]:
            return {"ok": True, "text": T["no_audio"]}
        if not model_ready():
            return {"ok": True, "text": T["model_missing"]}
        if info["duration"] > MAX_ASR_SECS:
            return {"ok": True, "text": T["too_long"].format(
                dur=fmt_dur(info["duration"]),
                limit=fmt_dur(MAX_ASR_SECS))}
    else:
        if not info["has_video"]:
            return {"ok": True, "text": T["bad_type"].format(name=filename)}
        if info["duration"] > MAX_COMPRESS_SECS:
            return {"ok": True, "text": T["too_long"].format(
                dur=fmt_dur(info["duration"]),
                limit=fmt_dur(MAX_COMPRESS_SECS))}
        if not opts["gif"] and opts["target_mb"] \
                and size <= opts["target_mb"] * 1024 * 1024 \
                and not opts["height"]:
            return {"ok": True, "text": T["already_small"].format(
                after=fmt_size(size))}
    designated = bool(ctx.get("rule_break"))
    job = {
        "id": uuid.uuid4().hex[:12], "kind": kind, "opts": opts,
        "path": path, "filename": filename, "recent": recent,
        "duration": info["duration"], "size": size,
        "platform": str(ctx.get("platform") or "qq").lower(),
        "group_key": ctx.get("group_key") or "",
        "group_kind": group_kind, "uid": ctx.get("uid") or "",
        "name": ctx.get("name") or "", "lang": lang,
        "is_owner": bool(ctx.get("is_owner")),
        "msg_id": ctx.get("msg_id"),
        "proactive": ctx.get("proactive"),
        "at": time.time(),
    }

    def enqueue(state):
        users = state.setdefault("users", {})
        now = time.time()
        last = float((users.get(job["uid"]) or {}).get("last") or 0)
        if not designated and now - last < COOLDOWN_SECS:
            return ("cooldown", int(COOLDOWN_SECS - (now - last)) + 1)
        q = state.setdefault("queue", [])
        running = state.get("running") or {}
        if not designated and len(q) >= QUEUE_MAX_WAITING:
            return ("full", len(q))
        q.append(job["id"])
        users[job["uid"]] = {"last": now}
        ahead = (1 if running.get("job") else 0) + q.index(job["id"])
        return ("ok", ahead)

    verdict, val = with_state(enqueue)
    if verdict == "cooldown":
        return {"ok": True, "text": T["cooldown"].format(secs=val)}
    if verdict == "full":
        return {"ok": True, "text": T["busy"]}
    os.makedirs(JOBS_DIR, exist_ok=True)
    job_path = os.path.join(JOBS_DIR, f"{job['id']}.json")
    with open(job_path, "w", encoding="utf-8") as f:
        json.dump(job, f, ensure_ascii=False)
    os.chmod(job_path, 0o600)
    accepted = T["queued"].format(pos=val) if val else T["accepted"]
    if recent:
        accepted += "\n" + T["recent_note"].format(name=filename)
    import sing as _sing
    accepted = _sing.with_wait_timeout_note(accepted, ctx, lang, group_kind)
    if os.environ.get("MEDIA_TOOLS_NO_SPAWN"):
        return {"ok": True, "text": accepted, "media_job": job["id"],
                "kind": kind, "ahead": val}
    spawn_worker()
    return {"ok": True, "text": accepted, "media_job": job["id"],
            "kind": kind, "ahead": val}


def spawn_worker():
    os.makedirs(DATA, exist_ok=True)
    logf = open(os.path.join(DATA, "media_tools_worker.log"), "a",
                encoding="utf-8")
    subprocess.Popen([sys.executable, os.path.abspath(__file__),
                      "queue-worker"],
                     stdin=subprocess.DEVNULL, stdout=logf, stderr=logf,
                     start_new_session=True, cwd=_CORE_DIR)


# ---------------- 处理 ----------------
def log(*a):
    print(datetime.now(TZ).strftime("%m-%d %H:%M:%S"), *a, flush=True)


def _ffmpeg(args, timeout=900):
    r = subprocess.run(["ffmpeg", "-y", "-v", "error", *args],
                       capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg rc={r.returncode} "
                           f"{(r.stderr or '')[-300:]}")
    return r


def transcribe_segments(path, lang, work_dir):
    """ffmpeg 解 16k 单声道 wav -> faster-whisper int8 CPU。
    返回 [{start,end,text}], 检测语言。模型进程内加载一次。"""
    wav = os.path.join(work_dir, "audio16k.wav")
    _ffmpeg(["-i", path, "-vn", "-ar", "16000", "-ac", "1",
             "-c:a", "pcm_s16le", wav], timeout=300)
    vendor = os.path.join(BASE, "vendor")
    if os.path.isdir(vendor) and vendor not in sys.path:
        sys.path.insert(0, vendor)
    import numpy as np
    from faster_whisper import WhisperModel
    with wave.open(wav) as w:
        frames = w.readframes(w.getnframes())
    audio = np.frombuffer(frames, dtype=np.int16).astype(
        np.float32) / 32768.0
    model_ref = MODEL_DIR if os.path.isfile(
        os.path.join(MODEL_DIR, "model.bin")) else MODEL_NAME
    model = WhisperModel(model_ref, device="cpu", compute_type="int8",
                         cpu_threads=2)
    prompts = {"zh": "以下是普通话的句子。",
               "ja": "以下は日本語の文です。",
               "en": None}
    segs, info = model.transcribe(
        audio, language=lang, beam_size=1, vad_filter=True,
        initial_prompt=prompts.get(lang) if lang else None)
    out = [{"start": float(s.start), "end": float(s.end),
            "text": s.text.strip()} for s in segs if s.text.strip()]
    return split_segments(out), getattr(info, "language", lang)


def split_segments(segs):
    """长句按标点拆字幕条 (时间按字数比例分), 一条不超约 6 秒/24 字,
    不然整段一条字幕没法看。"""
    out = []
    for s in segs:
        text = s["text"]
        if s["end"] - s["start"] <= 6 and len(text) <= 24:
            out.append(s)
            continue
        parts = [p for p in re.split(r"(?<=[。！？!?；;，,、])", text) if p]
        if len(parts) <= 1:
            out.append(s)
            continue
        total = sum(len(p) for p in parts) or 1
        t = s["start"]
        for p in parts:
            dur = (s["end"] - s["start"]) * len(p) / total
            out.append({"start": t, "end": t + dur, "text": p.strip()})
            t += dur
    return [s for s in out if s["text"]]


def _ts(sec, fmt):
    sec = max(0.0, float(sec))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    sep = "," if fmt == "srt" else "."
    return f"{int(h):02d}:{int(m):02d}:{s:06.3f}".replace(".", sep)


def render_subtitle(segs, fmt):
    if fmt == "txt":
        return "\n".join(s["text"] for s in segs) + "\n"
    lines = []
    if fmt == "vtt":
        lines.append("WEBVTT\n")
    for i, s in enumerate(segs, 1):
        if fmt == "srt":
            lines.append(str(i))
        lines.append(f"{_ts(s['start'], fmt)} --> {_ts(s['end'], fmt)}")
        lines.append(s["text"])
        lines.append("")
    return "\n".join(lines)


def compress_video(path, opts, info, out_path):
    """目标大小走 ABR 码率控制 (超了自动降码率重压一次), 分辨率走
    CRF。返回实际大小。"""
    dur = info["duration"]
    height = opts.get("height")
    scale = (f"scale=-2:min(ih\\,{height})" if height else None)
    if opts.get("target_mb") and not height:
        target = opts["target_mb"] * 1024 * 1024
        for attempt in range(2):
            total_bps = target * 8 / dur * (0.92 if attempt == 0 else 0.78)
            audio_bps = 96000 if total_bps > 400000 else 64000
            video_bps = max(80000, int(total_bps - audio_bps))
            # 码率太低先降分辨率, 不然糊成马赛克还大
            cap = (1080 if video_bps >= 2500000 else
                   720 if video_bps >= 1000000 else
                   480 if video_bps >= 450000 else 360)
            vf = f"scale=-2:min(ih\\,{cap})"
            _ffmpeg(["-i", path, "-vf", vf, "-c:v", "libx264",
                     "-preset", "veryfast", "-threads", "2",
                     "-b:v", str(video_bps),
                     "-maxrate", str(int(video_bps * 1.2)),
                     "-bufsize", str(int(video_bps * 2)),
                     "-c:a", "aac", "-b:a", str(audio_bps),
                     "-movflags", "+faststart", out_path])
            if os.path.getsize(out_path) <= target * 1.1:
                break
    else:
        args = ["-i", path]
        if scale:
            args += ["-vf", scale]
        args += ["-c:v", "libx264", "-preset", "veryfast", "-threads", "2",
                 "-crf", "26", "-c:a", "aac", "-b:a", "96k",
                 "-movflags", "+faststart", out_path]
        _ffmpeg(args)
    return os.path.getsize(out_path)


def make_gif(path, gif, out_path, work_dir):
    palette = os.path.join(work_dir, "palette.png")
    vf = "fps=12,scale=480:-1:flags=lanczos"
    base = ["-ss", str(gif["start"]), "-t", str(gif["dur"]), "-i", path]
    _ffmpeg([*base, "-vf", vf + ",palettegen", palette], timeout=300)
    _ffmpeg([*base, "-i", palette, "-lavfi",
             vf + " [x]; [x][1:v] paletteuse", out_path], timeout=300)
    return os.path.getsize(out_path)


def burn_subtitles(path, srt_path, out_path):
    # subtitles 滤镜路径要转义冒号/引号; srt 放同目录用相对名最稳
    cwd = os.path.dirname(os.path.abspath(srt_path))
    rel = os.path.basename(srt_path)
    style = ("FontName=Noto Sans CJK SC,FontSize=18,PrimaryColour=&HFFFFFF,"
             "OutlineColour=&H80000000,BorderStyle=1,Outline=2,"
             "MarginV=24")
    r = subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", os.path.abspath(path),
         "-vf", f"subtitles={rel}:force_style='{style}'",
         "-c:v", "libx264", "-preset", "veryfast", "-threads", "2",
         "-crf", "23", "-c:a", "aac", "-b:a", "96k",
         "-movflags", "+faststart", os.path.abspath(out_path)],
        capture_output=True, text=True, timeout=900, cwd=cwd)
    if r.returncode != 0:
        raise RuntimeError(f"burn rc={r.returncode} "
                           f"{(r.stderr or '')[-300:]}")
    return os.path.getsize(out_path)


def process_job(job):
    """返回 (done_text, [file_paths]) 或抛 MediaError(kind)。"""
    T = TEXTS[job["lang"]]
    kind, opts = job["kind"], job["opts"]
    out_dir = os.path.join(ARCHIVE_DIR, job["id"])
    os.makedirs(out_dir, exist_ok=True)
    stem = re.sub(r"[^\w\-]+", "_",
                  os.path.splitext(job["filename"] or "media")[0])[:40] \
        or "media"
    info = probe(job["path"]) or {"duration": job["duration"]}
    if kind in ("transcribe", "subtitle"):
        segs, detected = transcribe_segments(
            job["path"], opts.get("lang"), out_dir)
        if not segs:
            raise MediaError("no_speech")
        if kind == "transcribe":
            text = "\n".join(s["text"] for s in segs)
            if len(text) <= 1500:
                return T["done_transcribe"].format(
                    dur=fmt_dur(job["duration"]), text=text), []
            txt = os.path.join(out_dir, f"{stem}-转文字.txt")
            with open(txt, "w", encoding="utf-8") as f:
                f.write(text + "\n")
            return T["done_transcribe_file"].format(
                dur=fmt_dur(job["duration"]), text=text[:300] + "…"), [txt]
        fmt = opts.get("fmt") or "srt"
        sub = os.path.join(out_dir, f"{stem}-字幕.{fmt}")
        with open(sub, "w", encoding="utf-8") as f:
            f.write(render_subtitle(segs, fmt))
        files = [sub]
        done = T["done_subtitle"].format(
            fmt=fmt, n=len(segs), dur=fmt_dur(job["duration"]))
        if opts.get("burn"):
            srt = sub if fmt == "srt" else os.path.join(
                out_dir, f"{stem}-字幕.srt")
            if fmt != "srt":
                with open(srt, "w", encoding="utf-8") as f:
                    f.write(render_subtitle(segs, "srt"))
            burned = os.path.join(out_dir, f"{stem}-硬字幕.mp4")
            burn_subtitles(job["path"], srt, burned)
            files.append(burned)
            done += "\n" + T["done_burn"]
        return done, files
    # compress
    if opts.get("gif"):
        gif_path = os.path.join(out_dir, f"{stem}.gif")
        size = make_gif(job["path"], opts["gif"], gif_path, out_dir)
        return T["done_gif"].format(
            dur=fmt_dur(opts["gif"]["dur"]), after=fmt_size(size)), [gif_path]
    out_path = os.path.join(out_dir, f"{stem}-压缩.mp4")
    size = compress_video(job["path"], opts, info, out_path)
    return T["done_compress"].format(
        before=fmt_size(job["size"]), after=fmt_size(size),
        dur=fmt_dur(job["duration"])), [out_path]


class MediaError(Exception):
    pass


# ---------------- 投递 ----------------
def deliver(job, text, files):
    import sing
    T = TEXTS[job["lang"]]
    if job["platform"] != "qq":
        job.setdefault("title", job.get("filename") or job["kind"])
        sing.queue_entry(job, text, None,
                         file_path=files[0] if files else None)
        for extra in files[1:]:
            sing.queue_entry(job, "", None, file_path=extra)
        return True
    if job["group_kind"] == "c2c":
        if not job["is_owner"]:
            log(job["id"], "qq c2c non-owner, cannot deliver")
            return False
        sing.qq_cli(["notify-owner"], stdin_text=text)
        ok = True
        for f in files:
            ok = sing.qq_cli(["send-owner-file", "--file", f],
                             stdin_text=os.path.basename(f)) and ok
        return ok
    group = job["group_key"]
    proactive = job.get("proactive") == "ok"
    if not files:
        if proactive:
            return sing.qq_cli(["send-group", group], stdin_text=text)
        if job.get("msg_id"):
            return sing.qq_cli(["send-group-reply", group, job["msg_id"]],
                               stdin_text=text)
        return sing.qq_cli(["send-group", group], stdin_text=text)
    ok = True
    if proactive:
        sing.qq_cli(["send-group", group], stdin_text=text)
        for f in files:
            if f.lower().endswith(".gif") \
                    and os.path.getsize(f) <= 10 * 1024 * 1024:
                sent = sing.qq_cli(["send-group-image", group,
                                    "--file", f], stdin_text="")
                if not sent:
                    sent = sing.qq_cli(["send-group-file", group,
                                        "--file", f],
                                       stdin_text=os.path.basename(f))
            else:
                sent = sing.qq_cli(["send-group-file", group, "--file", f],
                                   stdin_text=os.path.basename(f))
            ok = sent and ok
    elif job.get("msg_id"):
        # 被动回复: 第一个文件带完成文案, 其余只带文件名 (名额够用)
        for i, f in enumerate(files):
            sent = sing.qq_cli(
                ["send-group-file-reply", group, job["msg_id"],
                 "--file", f],
                stdin_text=text if i == 0 else os.path.basename(f))
            ok = sent and ok
    else:
        ok = False
    if not ok:
        fail = T["send_fail"]
        if job.get("msg_id"):
            sing.qq_cli(["send-group-reply", group, job["msg_id"]],
                        stdin_text=fail)
        elif proactive:
            sing.qq_cli(["send-group", group], stdin_text=fail)
    return ok


def deliver_fail(job, key="fail"):
    text = TEXTS[job["lang"]].get(key) or TEXTS[job["lang"]]["fail"]
    return deliver(job, text, [])


def _prune_archive(keep=100):
    try:
        dirs = sorted((os.path.join(ARCHIVE_DIR, d)
                       for d in os.listdir(ARCHIVE_DIR)),
                      key=os.path.getmtime)
        for p in dirs[:-keep] if len(dirs) > keep else []:
            shutil.rmtree(p, ignore_errors=True)
    except Exception:
        pass


def run_job(job):
    try:
        text, files = process_job(job)
        log(job["id"], job["kind"], "processed", files)
        _prune_archive()
        return deliver(job, text, files)
    except MediaError as e:
        log(job["id"], "media error", str(e))
        try:
            deliver_fail(job, str(e))
        except Exception:
            pass
        return False
    except Exception as e:
        log(job["id"], "worker exception", type(e).__name__, str(e)[:300])
        try:
            deliver_fail(job)
        except Exception:
            pass
        return False


def queue_worker():
    while True:
        def claim(state):
            running = state.get("running") or {}
            now = time.time()
            if running.get("job") and now - float(
                    running.get("at") or 0) < 1800:
                return None
            q = state.get("queue") or []
            if not q:
                state["running"] = {}
                return None
            job_id = q.pop(0)
            state["running"] = {"job": job_id, "at": now}
            return job_id
        job_id = with_state(claim)
        if not job_id:
            return
        try:
            job = json.load(open(os.path.join(JOBS_DIR, f"{job_id}.json"),
                                 encoding="utf-8"))
        except Exception as e:
            log(job_id, "job file missing", e)
            with_state(lambda s: s.update({"running": {}}))
            continue
        log(job_id, "start", job.get("kind"), job.get("filename"))
        delivered = run_job(job)
        with_state(lambda s: s.update({"running": {}}))
        log(job_id, "done delivered=", delivered)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("sub")
    p.add_argument("--ctx", default="{}")
    p.add_argument("--arg", default="")
    p.add_argument("--out", default="")
    a = p.parse_args()
    if a.sub == "queue-worker":
        queue_worker()
        return
    if a.sub in ("transcribe", "subtitle", "compress"):
        ctx = json.loads(a.ctx)
        print(json.dumps(cmd_media(ctx, a.sub, a.arg), ensure_ascii=False))
        return
    if a.sub == "process":
        # 本地直测: process --arg 'transcribe /path/a.mp3 中文' --out dir
        #           process --arg 'subtitle /path/v.mp4 硬字幕'
        #           process --arg 'compress /path/v.mp4 1MB|GIF 0 3'
        parts = a.arg.strip().split(None, 2)
        kind = parts[0] if parts else ""
        path = parts[1] if len(parts) > 1 else ""
        rest = parts[2] if len(parts) > 2 else ""
        if kind not in CMD_OF or not os.path.isfile(path):
            print(json.dumps({"ok": False,
                              "error": "usage: process --arg "
                                       "'<transcribe|subtitle|compress> "
                                       "<path> [opts]'"},
                             ensure_ascii=False))
            return
        global ARCHIVE_DIR
        if a.out:
            ARCHIVE_DIR = a.out
        info = probe(path) or {}
        job = {"id": "localtest", "kind": kind,
               "opts": parse_arg(kind, rest), "path": path,
               "filename": os.path.basename(path),
               "duration": info.get("duration") or 0,
               "size": os.path.getsize(path), "lang": "zh"}
        try:
            text, files = process_job(job)
            print(json.dumps({"ok": True, "kind": kind, "text": text,
                              "files": files,
                              "sizes": [os.path.getsize(f) for f in files]},
                             ensure_ascii=False))
        except MediaError as e:
            print(json.dumps({"ok": False, "error": str(e)},
                             ensure_ascii=False))
        return
    if a.sub == "selfcheck":
        vendor = os.path.join(BASE, "vendor")
        if os.path.isdir(vendor) and vendor not in sys.path:
            sys.path.insert(0, vendor)
        checks = {"ffmpeg": bool(shutil.which("ffmpeg")),
                  "ffprobe": bool(shutil.which("ffprobe")),
                  "model": model_ready(), "model_dir": MODEL_DIR}
        try:
            import faster_whisper  # noqa
            checks["faster_whisper"] = True
        except Exception as e:
            checks["faster_whisper"] = False
            checks["faster_whisper_error"] = str(e)[:200]
        print(json.dumps({"ok": all(
            checks[k] for k in ("ffmpeg", "ffprobe", "model",
                                "faster_whisper")),
            "checks": checks}, ensure_ascii=False))
        return
    print(json.dumps({"ok": False, "error": "unknown sub"},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
