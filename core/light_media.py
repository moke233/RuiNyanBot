#!/usr/bin/env python3
"""本地轻量清单第四批+剩余项·媒体/生产力线 (2026-12-22)。

同步秒回 (文件走 file_path/image_path, 三桥投递):
/OCR [表格] 带图        tesseract 本地提字 (中英; 表格出 csv)
/文档转换 pdf|docx|xlsx|txt|csv|md|html 带文件 (LibreOffice 本地)
/文档转换 合并|拆分|提表格 带文件 (pdf 合并拆分/提文字, docx/xlsx 合并提表)
/图片处理 压缩 [500KB|宽度800] | 去背景 | 证件照 [一寸|二寸|蓝底|红底|白底]
/文件整理 带多个文件    去重+重命名打包 zip
异步音频 (等待提示+语音条/音频队列, 同 sfx/media_tools 投递):
/鼓机 [BPM] [流行|摇滚|电子|爵士|8bit]  本地合成鼓点循环
/节拍器 [BPM] [拍数]    咔哒声节拍
/合唱 [主题/歌词]       双音源一人一句+和声 (本地唱歌引擎)
/电台剧 [主题]          TTS 多角色+音效背景音短剧
/变声 机器人|回声|电话|大叔|萝莉|怪兽 带语音/音频 (ffmpeg 滤镜)
/音频剪辑 截取 0:05 0:20 | 拼接 | 响度 | 降噪 | 转mp3 带音频
/调音器 带音频          基频检测报音名 (autocorrelation)

只认桥接已下载附件路径, 不认参数里的路径。所有人可用, 冷却防刷。
纯本地/非智能体模式可用 (电台剧 TTS 走本地配置的 tts 命令,
缺失时回剧本文案明说)。
"""
import argparse, csv, fcntl, hashlib, io, json, math, os, random, re
import shutil, struct, subprocess, sys, time, uuid, wave, zipfile
from datetime import datetime
from zoneinfo import ZoneInfo

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root
_CORE_DIR = os.path.dirname(os.path.abspath(__file__))
if _CORE_DIR not in sys.path:
    sys.path.insert(0, _CORE_DIR)  # 兄弟脚本同在 core/
DATA = os.environ.get("QQ_DATA_DIR") or os.path.join(BASE, "data")
STATE_PATH = os.environ.get("LIGHT_MEDIA_STATE_PATH") or os.path.join(
    DATA, "light_media_state.json")
ARCHIVE_DIR = os.environ.get("LIGHT_MEDIA_ARCHIVE_DIR") or os.path.join(
    DATA, "light_media_archive")
JOBS_DIR = os.path.join(DATA, "light_media_jobs")
GROUP_IMAGES = os.path.join(DATA, "group_images.jsonl")
GROUP_MEDIA = os.path.join(DATA, "group_media.jsonl")
TZ = ZoneInfo("Asia/Shanghai")
MAX_INPUT_BYTES = 50 * 1024 * 1024
COOLDOWN_SECS = 15
QUEUE_MAX_WAITING = 3
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}
AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".opus", ".flac",
              ".amr", ".silk"}
DOC_EXTS = {".pdf", ".docx", ".doc", ".xlsx", ".xls", ".pptx", ".ppt",
            ".txt", ".md", ".csv", ".tsv", ".html", ".htm", ".odt",
            ".ods", ".odp", ".rtf"}
FONT_CANDIDATES = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]

TEXTS = {
    "zh": {
        "usage_ocr": "把图片发我就行（10分钟内有效），我提字。表格截图发 /OCR 表格，出 csv 文件。",
        "usage_doc": ("📄 文档转换（先发指令再发文件，或带文件发，10分钟内有效）\n"
                      "· 转格式：/文档转换 pdf（docx/xlsx/txt/csv/md/html 都行）\n"
                      "· 合并：多文件发 /文档转换 合并（pdf/docx/xlsx）\n"
                      "· 拆分：pdf 发 /文档转换 拆分（按页打包 zip）\n"
                      "· 提表格：/文档转换 提表格（docx/xlsx/pdf 提成 csv/xlsx）"),
        "usage_img": ("🖼️ 图片处理（带图发，或先发指令再发图，10分钟内有效）\n"
                      "· 压缩：/图片处理 压缩 500KB（或 宽度800）\n"
                      "· 去背景：/图片处理 去背景（纯色背景效果最好，出透明图）\n"
                      "· 证件照：/图片处理 证件照 一寸 蓝底（一寸/二寸，蓝/红/白底）"),
        "usage_tidy": "把多个文件发我就行（10分钟内有效），我去重、按顺序重命名打包 zip。",
        "usage_drums": ("🥁 鼓机（直接回就行，10分钟内有效）\n"
                        "· 120 流行（BPM 60-180，风格 流行/摇滚/电子/爵士/8bit）\n"
                        "· 不带参数随机来一段"),
        "usage_metro": "⏱️ 节拍器：/节拍器 120（BPM 40-240，可带拍数如 120 32）",
        "usage_chorus": ("🎶 合唱/二重唱（直接回主题或歌词就行，10分钟内有效）\n"
                         "· 比如「生日快乐」「歌词:第一句/第二句」\n"
                         "· 双音源一人一句，副歌合唱，本地渲染慢一点好了另发"),
        "usage_radio": ("📻 电台剧（直接回主题就行，10分钟内有效）\n"
                        "· 比如「深夜食堂」「太空站」；不带主题随机一集\n"
                        "· 多角色配音+音效背景音，好了另发"),
        "usage_voicechg": ("🎭 变声（带语音/音频发，或先发指令再发，10分钟内有效）\n"
                           "· 机器人 / 回声 / 电话 / 大叔 / 萝莉 / 怪兽"),
        "usage_audioedit": ("✂️ 音频剪辑（带音频发，或先发指令再发，10分钟内有效）\n"
                            "· 截取 0:05 0:20 · 拼接（多文件）· 响度（统一响度）\n"
                            "· 降噪 · 转mp3 / 转wav · 变速 1.5 · 淡入淡出"),
        "usage_tuner": "🎸 调音器：把一段单音音频/语音发我（10分钟内有效），我测音高报音名。",
        "need_file": "没拿到文件。把文件发我就行（10分钟内有效），或带文件再发一次指令。",
        "need_image": "没拿到图。把图发我就行（10分钟内有效）。",
        "need_audio": "没拿到音频。把语音/音频发我就行（10分钟内有效）。",
        "too_big": "文件太大了（{mb}MB，上限50MB），压一下再发我。",
        "fail": "这个没做成，稍后再试。",
        "cooldown": "刚做过一个啦，歇会儿，{secs}秒后再喊我。",
        "busy": "前面排队的人有点多，稍后再喊我。",
        "accepted": "好，正在做，慢一点，好了另发。",
        "queued": "好，排队中（前面 {pos} 个），好了另发。",
        "ocr_done": "🔤 提字好了：\n{text}",
        "ocr_table_done": "🔤 表格提好了（{n}行，csv 文件发你）",
        "ocr_empty": "这张图里没认出文字，换一张清晰点的试试。",
        "doc_done": "📄 转换好了：{name}",
        "img_done": "🖼️ 处理好了{note}",
        "tidy_done": "🗂️ 整理好了：{n} 个文件（去重删了 {dup} 个），zip 发你",
        "audio_done": "🎧 好了：{title}",
        "tuner_done": "🎸 测到基频约 {hz:.1f}Hz，最接近 {note}（偏差 {cents:+.0f} 音分）",
        "tuner_fail": "这段没测出稳定音高，录一段单音（哼唱/乐器单音）再试。",
        "send_fail": "做好了但没发出去（多半是群里没开机器人主动发言），再 @ 我一次试试。",
    },
    "zh-tw": {
        "usage_ocr": "把圖片發我就行（10分鐘內有效），我提字。表格截圖發 /OCR 表格，出 csv 檔案。",
        "usage_doc": ("📄 文件轉換（先發指令再發檔案，或帶檔案發，10分鐘內有效）\n"
                      "· 轉格式：/文件轉換 pdf（docx/xlsx/txt/csv/md/html 都行）\n"
                      "· 合併：多檔案發 /文件轉換 合併（pdf/docx/xlsx）\n"
                      "· 拆分：pdf 發 /文件轉換 拆分（按頁打包 zip）\n"
                      "· 提表格：/文件轉換 提表格（docx/xlsx/pdf 提成 csv/xlsx）"),
        "usage_img": ("🖼️ 圖片處理（帶圖發，或先發指令再發圖，10分鐘內有效）\n"
                      "· 壓縮：/圖片處理 壓縮 500KB（或 寬度800）\n"
                      "· 去背景：/圖片處理 去背景（純色背景效果最好，出透明圖）\n"
                      "· 證件照：/圖片處理 證件照 一寸 藍底（一寸/二寸，藍/紅/白底）"),
        "usage_tidy": "把多個檔案發我就行（10分鐘內有效），我去重、按順序重命名打包 zip。",
        "usage_drums": ("🥁 鼓機（直接回就行，10分鐘內有效）\n"
                        "· 120 流行（BPM 60-180，風格 流行/搖滾/電子/爵士/8bit）\n"
                        "· 不帶參數隨機來一段"),
        "usage_metro": "⏱️ 節拍器：/節拍器 120（BPM 40-240，可帶拍數如 120 32）",
        "usage_chorus": ("🎶 合唱/二重唱（直接回主題或歌詞就行，10分鐘內有效）\n"
                         "· 比如「生日快樂」「歌詞:第一句/第二句」\n"
                         "· 雙音源一人一句，副歌合唱，本地渲染慢一點好了另發"),
        "usage_radio": ("📻 電台劇（直接回主題就行，10分鐘內有效）\n"
                        "· 比如「深夜食堂」「太空站」；不帶主題隨機一集\n"
                        "· 多角色配音+音效背景音，好了另發"),
        "usage_voicechg": ("🎭 變聲（帶語音/音訊發，或先發指令再發，10分鐘內有效）\n"
                           "· 機器人 / 回聲 / 電話 / 大叔 / 蘿莉 / 怪獸"),
        "usage_audioedit": ("✂️ 音訊剪輯（帶音訊發，或先發指令再發，10分鐘內有效）\n"
                            "· 截取 0:05 0:20 · 拼接（多檔案）· 響度（統一響度）\n"
                            "· 降噪 · 轉mp3 / 轉wav · 變速 1.5 · 淡入淡出"),
        "usage_tuner": "🎸 調音器：把一段單音音訊/語音發我（10分鐘內有效），我測音高報音名。",
        "need_file": "沒拿到檔案。把檔案發我就行（10分鐘內有效），或帶檔案再發一次指令。",
        "need_image": "沒拿到圖。把圖發我就行（10分鐘內有效）。",
        "need_audio": "沒拿到音訊。把語音/音訊發我就行（10分鐘內有效）。",
        "too_big": "檔案太大了（{mb}MB，上限50MB），壓一下再發我。",
        "fail": "這個沒做成，稍後再試。",
        "cooldown": "剛做過一個啦，歇會兒，{secs}秒後再喊我。",
        "busy": "前面排隊的人有點多，稍後再喊我。",
        "accepted": "好，正在做，慢一點，好了另發。",
        "queued": "好，排隊中（前面 {pos} 個），好了另發。",
        "ocr_done": "🔤 提字好了：\n{text}",
        "ocr_table_done": "🔤 表格提好了（{n}行，csv 檔案發你）",
        "ocr_empty": "這張圖裡沒認出文字，換一張清晰點的試試。",
        "doc_done": "📄 轉換好了：{name}",
        "img_done": "🖼️ 處理好了{note}",
        "tidy_done": "🗂️ 整理好了：{n} 個檔案（去重刪了 {dup} 個），zip 發你",
        "audio_done": "🎧 好了：{title}",
        "tuner_done": "🎸 測到基頻約 {hz:.1f}Hz，最接近 {note}（偏差 {cents:+.0f} 音分）",
        "tuner_fail": "這段沒測出穩定音高，錄一段單音（哼唱/樂器單音）再試。",
        "send_fail": "做好了但沒發出去（多半是群裡沒開機器人主動發言），再 @ 我一次試試。",
    },
    "ja": {
        "usage_ocr": "画像を送ってね（10分以内有効）、文字を読み取るよ。表のスクショは /OCR 表 で csv 出力。",
        "usage_doc": ("📄 文書変換（先にコマンドしてからファイル送信、10分以内有効）\n"
                      "· 変換：/文書変換 pdf（docx/xlsx/txt/csv/md/html 可）\n"
                      "· 結合：複数ファイルで /文書変換 結合（pdf/docx/xlsx）\n"
                      "· 分割：pdf で /文書変換 分割（ページ別 zip）\n"
                      "· 表抽出：/文書変換 表抽出（csv/xlsx へ）"),
        "usage_img": ("🖼️ 画像処理（画像付き、または先にコマンドしてから画像送信）\n"
                      "· 圧縮：/画像処理 圧縮 500KB（幅800 も可）\n"
                      "· 背景削除：/画像処理 背景削除（単色背景が一番きれい）\n"
                      "· 証明写真：/画像処理 証明写真 一寸 青背景"),
        "usage_tidy": "複数ファイルを送ってね（10分以内有効）、重複削除して名前を整えて zip にするよ。",
        "usage_drums": ("🥁 ドラムマシン（そのまま返信してね、10分以内有効）\n"
                        "· 120 ポップ（BPM 60-180、ポップ/ロック/エレクトロ/ジャズ/8bit）\n"
                        "· パラメータなしでランダム"),
        "usage_metro": "⏱️ メトロノーム：/メトロノーム 120（BPM 40-240、拍数指定可 120 32）",
        "usage_chorus": ("🎶 合唱（テーマや歌詞を送ってね、10分以内有効）\n"
                         "· 例：「誕生日」「歌詞:一行目/二行目」\n"
                         "· 2音源で掛け合い、サビは合唱。少し遅いのでできたら別送"),
        "usage_radio": ("📻 ラジオドラマ（テーマを送ってね、10分以内有効）\n"
                        "· 例：「深夜食堂」「宇宙ステーション」、なしでランダム\n"
                        "· 多役ボイス+効果音、できたら別送"),
        "usage_voicechg": ("🎭 ボイスチェンジャー（ボイス/音声付きで送ってね）\n"
                           "· ロボット / エコー / 電話 / おじさん / ロリ / モンスター"),
        "usage_audioedit": ("✂️ 音声編集（音声付きで送ってね、10分以内有効）\n"
                            "· 切り取り 0:05 0:20 · 結合（複数）· 音量統一\n"
                            "· ノイズ除去 · mp3変換 / wav変換 · 速度 1.5 · フェード"),
        "usage_tuner": "🎸 チューナー：単音の音声を送ってね（10分以内有効）、音名を判定するよ。",
        "need_file": "ファイルが届いてないよ。送ってね（10分以内有効）。",
        "need_image": "画像が届いてないよ。送ってね（10分以内有効）。",
        "need_audio": "音声が届いてないよ。ボイス/音声を送ってね（10分以内有効）。",
        "too_big": "ファイルが大きすぎる（{mb}MB、上限50MB）。",
        "fail": "できなかった、少し待ってまた試してね。",
        "cooldown": "さっき作ったばかり、{secs}秒待ってね。",
        "busy": "順番待ちが多いので、少し待ってね。",
        "accepted": "了解、作ってるよ。少し遅いのでできたら別送するね。",
        "queued": "了解、順番待ち中（前に{pos}件）、できたら別送するね。",
        "ocr_done": "🔤 読み取れたよ：\n{text}",
        "ocr_table_done": "🔤 表を抽出したよ（{n}行、csv ファイル送るね）",
        "ocr_empty": "文字を読み取れなかった。鮮明な画像で試してね。",
        "doc_done": "📄 変換できた：{name}",
        "img_done": "🖼️ 処理できた{note}",
        "tidy_done": "🗂️ 整理できた：{n}ファイル（重複{dup}件削除）、zip 送るね",
        "audio_done": "🎧 できた：{title}",
        "tuner_done": "🎸 基本周波数 約{hz:.1f}Hz、一番近いのは {note}（{cents:+.0f}セント）",
        "tuner_fail": "安定した音高が取れなかった。単音で録り直してね。",
        "send_fail": "できたけど送れなかった。もう一度 @ してね。",
    },
    "en": {
        "usage_ocr": "Send me the image (valid 10 min) and I'll extract the text. For tables: /ocr table for a csv file.",
        "usage_doc": ("📄 Document converter (command first, then file; valid 10 min)\n"
                      "· Convert: /doc-convert pdf (docx/xlsx/txt/csv/md/html)\n"
                      "· Merge: multiple files + /doc-convert merge (pdf/docx/xlsx)\n"
                      "· Split: pdf + /doc-convert split (pages as zip)\n"
                      "· Tables: /doc-convert tables (to csv/xlsx)"),
        "usage_img": ("🖼️ Image processing (attach image, or command first then image)\n"
                      "· Compress: /imgproc compress 500KB (or width800)\n"
                      "· Remove background: /imgproc remove-bg (solid bg works best)\n"
                      "· ID photo: /imgproc id-photo 1inch blue"),
        "usage_tidy": "Send multiple files (valid 10 min) and I'll dedupe, rename in order, and zip them.",
        "usage_drums": ("🥁 Drum machine (just reply, valid 10 min)\n"
                        "· 120 pop (BPM 60-180; pop/rock/electronic/jazz/8bit)\n"
                        "· No params = random loop"),
        "usage_metro": "⏱️ Metronome: /metronome 120 (BPM 40-240, beats optional: 120 32)",
        "usage_chorus": ("🎶 Chorus/duet (reply with a theme or lyrics, valid 10 min)\n"
                         "· e.g. \"birthday\" or \"lyrics:line one/line two\"\n"
                         "· Two voicebanks trade lines, chorus together; sent when ready"),
        "usage_radio": ("📻 Radio drama (reply with a theme, valid 10 min)\n"
                        "· e.g. \"late-night diner\", \"space station\"; none = random\n"
                        "· Multi-role voices + sfx bed; sent when ready"),
        "usage_voicechg": ("🎭 Voice changer (attach voice/audio, valid 10 min)\n"
                           "· robot / echo / phone / uncle / loli / monster"),
        "usage_audioedit": ("✂️ Audio editor (attach audio, valid 10 min)\n"
                            "· trim 0:05 0:20 · join (multiple) · loudness\n"
                            "· denoise · to-mp3 / to-wav · speed 1.5 · fade"),
        "usage_tuner": "🎸 Tuner: send a single-note audio/voice (valid 10 min) and I'll name the pitch.",
        "need_file": "No file yet. Send it (valid 10 min) or attach it to the command.",
        "need_image": "No image yet. Send it (valid 10 min).",
        "need_audio": "No audio yet. Send a voice/audio file (valid 10 min).",
        "too_big": "File too big ({mb}MB, max 50MB) — shrink and resend.",
        "fail": "That didn't work out — try again later.",
        "cooldown": "Just made one — try again in {secs}s.",
        "busy": "Queue is full — try again in a bit.",
        "accepted": "On it — a bit slow, sent when ready.",
        "queued": "Queued ({pos} ahead) — sent when ready.",
        "ocr_done": "🔤 Extracted text:\n{text}",
        "ocr_table_done": "🔤 Table extracted ({n} rows, csv attached)",
        "ocr_empty": "No text recognized — try a sharper image.",
        "doc_done": "📄 Converted: {name}",
        "img_done": "🖼️ Done{note}",
        "tidy_done": "🗂️ Tidied: {n} files ({dup} duplicates removed), zip attached",
        "audio_done": "🎧 Ready: {title}",
        "tuner_done": "🎸 Fundamental ≈ {hz:.1f}Hz, closest {note} ({cents:+.0f} cents)",
        "tuner_fail": "No stable pitch found — record a single note and retry.",
        "send_fail": "Ready but couldn't send — @ me again.",
    },
}
CMD_OF = {"ocr": "OCR", "doc": "文档转换", "imgproc": "图片处理",
          "tidy": "文件整理", "drums": "鼓机", "metronome": "节拍器",
          "chorus": "合唱", "radio": "电台剧", "voicechg": "变声",
          "audioedit": "音频剪辑", "tuner": "调音器"}
HELP_WORDS = ("", "帮助", "說明", "说明", "help", "ヘルプ", "菜单", "選單",
              "列表", "list")


def lang_of(ctx):
    try:
        import sing
        lang = sing.lang_of(ctx)
    except Exception:
        lang = ctx.get("trigger_lang") or ctx.get("menu_lang") or "zh"
    return lang if lang in TEXTS else "zh"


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


def result(text, image_path=None, file_path=None, prompt_cmd=None, **extra):
    out = {"ok": True, "text": text}
    if image_path:
        out["image_path"] = image_path
    if file_path:
        out["file_path"] = file_path
    if prompt_cmd:
        out["prompt_cmd"] = prompt_cmd
    out.update(extra)
    return out


def out_dir(job_id=None):
    d = os.path.join(ARCHIVE_DIR, job_id or uuid.uuid4().hex[:12])
    os.makedirs(d, exist_ok=True)
    return d


def _prune_archive(keep=100):
    try:
        dirs = sorted((os.path.join(ARCHIVE_DIR, d)
                       for d in os.listdir(ARCHIVE_DIR)),
                      key=os.path.getmtime)
        for p in dirs[:-keep]:
            shutil.rmtree(p, ignore_errors=True)
    except Exception:
        pass


def pick_attachments(ctx, exts=None):
    out = []
    for key in ("attachments", "quoted_attachments"):
        for a in ctx.get(key) or []:
            if isinstance(a, dict) and a.get("path") \
                    and os.path.isfile(a["path"]):
                out.append((a["path"], a.get("filename")
                            or os.path.basename(a["path"])))
            elif isinstance(a, str) and os.path.isfile(a):
                out.append((a, os.path.basename(a)))
    if ctx.get("image_path") and os.path.isfile(ctx["image_path"]):
        out.append((ctx["image_path"], os.path.basename(ctx["image_path"])))
    if ctx.get("media_path") and os.path.isfile(ctx["media_path"]):
        out.append((ctx["media_path"], ctx.get("media_name")
                    or os.path.basename(ctx["media_path"])))
    seen, uniq = set(), []
    for p, n in out:
        if p in seen:
            continue
        if exts and os.path.splitext(n)[1].lower() not in exts:
            continue
        seen.add(p)
        uniq.append((p, n))
    return uniq


def recent_own(ctx, index_path, exts, limit=1):
    """QQ 同群同一人最近发的文件 (ambient 索引), 30 分钟内。"""
    if str(ctx.get("platform") or "qq").lower() != "qq" \
            or not ctx.get("group_key") or not ctx.get("uid"):
        return []
    try:
        rows = [json.loads(x) for x in open(index_path, encoding="utf-8")
                if x.strip()]
    except Exception:
        return []
    now = time.time()
    mine = [r for r in rows
            if r.get("group_openid") == ctx["group_key"]
            and r.get("sender_uid") == ctx["uid"]
            and now - float(r.get("at") or 0) <= 1800
            and r.get("path") and os.path.isfile(r["path"])
            and os.path.splitext(r.get("filename") or r["path"])[1].lower()
            in exts]
    mine.sort(key=lambda x: float(x.get("at") or 0), reverse=True)
    return [(r["path"], r.get("filename") or os.path.basename(r["path"]))
            for r in mine[:limit]]


def save_pending(ctx, kind, arg):
    def fn(state):
        pend = state.setdefault("pending", {})
        pend[f"{ctx.get('platform')}:{ctx.get('group_key')}:{ctx.get('uid')}"] = {
            "kind": kind, "arg": arg or "", "at": time.time()}
        for k in [k for k, v in pend.items()
                  if time.time() - float(v.get("at") or 0) > 900]:
            del pend[k]
    with_state(fn)


def take_pending(ctx, kind):
    def fn(state):
        pend = state.get("pending") or {}
        rec = pend.get(
            f"{ctx.get('platform')}:{ctx.get('group_key')}:{ctx.get('uid')}")
        if rec and rec.get("kind") == kind:
            pend.pop(f"{ctx.get('platform')}:{ctx.get('group_key')}"
                     f":{ctx.get('uid')}", None)
            return rec
        return None
    rec = with_state(fn)
    if rec and time.time() - float(rec.get("at") or 0) <= 900:
        return rec
    return None


def _check_size(ctx, T, path):
    size = os.path.getsize(path)
    if size > MAX_INPUT_BYTES:
        return result(T["too_big"].format(mb=f"{size / 1048576:.0f}"))
    return None


# ---------------- OCR ----------------
def ocr_image(path, table=False):
    """tesseract 本地 OCR。返回 (text, rows_or_None)。"""
    tess = shutil.which("tesseract")
    if not tess:
        raise RuntimeError("tesseract missing")
    langs = "chi_sim+eng"
    try:
        out = subprocess.run([tess, "--list-langs"], capture_output=True,
                             text=True, timeout=15)
        avail = set(out.stdout.split())
        picked = [x for x in ("chi_sim", "jpn", "eng") if x in avail]
        if picked:
            langs = "+".join(picked)
    except Exception:
        pass
    # 预处理: 放大到宽>=1600 + 灰度, 提升小字识别
    work = path
    tmp = None
    try:
        from PIL import Image
        img = Image.open(path)
        if img.mode not in ("L", "RGB"):
            img = img.convert("RGB")
        if img.size[0] < 1600:
            scale = min(3.0, 1600 / max(1, img.size[0]))
            img = img.resize((int(img.size[0] * scale),
                              int(img.size[1] * scale)),
                             Image.LANCZOS)
        tmp = os.path.join(out_dir(), "ocr_input.png")
        img.convert("L").save(tmp)
        work = tmp
    except Exception:
        pass
    if table:
        r = subprocess.run([tess, work, "stdout", "-l", langs,
                            "--psm", "6", "tsv"],
                           capture_output=True, text=True, timeout=120)
        rows = {}
        for line in r.stdout.splitlines()[1:]:
            cols = line.split("\t")
            if len(cols) < 12 or not cols[11].strip():
                continue
            try:
                conf = float(cols[10])
            except ValueError:
                conf = -1
            if conf < 30:
                continue
            key = (cols[2], cols[3], cols[4])  # block, par, line
            rows.setdefault(key, []).append((int(cols[6]), cols[11].strip()))
        table_rows = []
        for key in sorted(rows):
            words = [w for _, w in sorted(rows[key])]
            table_rows.append(words)
        text = "\n".join(" ".join(r) for r in table_rows)
        return text, table_rows
    r = subprocess.run([tess, work, "stdout", "-l", langs, "--psm", "6"],
                       capture_output=True, text=True, timeout=120)
    text = re.sub(r"\n{3,}", "\n\n", (r.stdout or "").strip())
    # 中文之间误插的空格去掉 (保留英文词间空格)
    text = re.sub(r"(?<=[一-鿿])\s+(?=[一-鿿])", "", text)
    return text, None


def cmd_ocr(ctx, arg):
    lang, T = lang_of(ctx), TEXTS[lang_of(ctx)]
    a = (arg or "").strip()
    atts = pick_attachments(ctx, IMAGE_EXTS) \
        or recent_own(ctx, GROUP_IMAGES, IMAGE_EXTS)
    if not atts:
        save_pending(ctx, "ocr", a)
        return result(T["usage_ocr"], prompt_cmd=CMD_OF["ocr"])
    if not a:
        rec = take_pending(ctx, "ocr")
        if rec:
            a = rec.get("arg") or ""
    bad = _check_size(ctx, T, atts[0][0])
    if bad:
        return bad
    table = bool(re.search(r"表格|表|csv|table", a, re.I))
    try:
        text, rows = ocr_image(atts[0][0], table=table)
    except Exception:
        return result(T["fail"])
    if table and rows:
        path = os.path.join(out_dir(), "ocr-表格.csv")
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            csv.writer(f).writerows(rows)
        os.chmod(path, 0o600)
        return result(T["ocr_table_done"].format(n=len(rows)),
                      file_path=path)
    if not text:
        return result(T["ocr_empty"], prompt_cmd=CMD_OF["ocr"])
    if len(text) > 3000:
        path = os.path.join(out_dir(), "ocr-提字.txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write(text + "\n")
        os.chmod(path, 0o600)
        return result(T["ocr_done"].format(text=text[:500] + "…"),
                      file_path=path)
    return result(T["ocr_done"].format(text=text))


# ---------------- 文档转换 ----------------
DOC_TARGETS = {"pdf": "pdf", "docx": "docx", "word": "docx",
               "xlsx": "xlsx", "excel": "xlsx", "txt": "txt",
               "text": "txt", "csv": "csv", "md": "md",
               "markdown": "md", "html": "html", "pptx": "pptx",
               "odt": "odt", "ods": "ods"}


def _libreoffice_convert(path, target, work):
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        raise RuntimeError("libreoffice missing")
    profile = os.path.join(work, "lo_profile")
    r = subprocess.run(
        [soffice, "--headless", "--norestore",
         f"-env:UserInstallation=file://{profile}",
         "--convert-to", target, "--outdir", work, path],
        capture_output=True, text=True, timeout=180)
    stem = os.path.splitext(os.path.basename(path))[0]
    out = os.path.join(work, f"{stem}.{target}")
    if r.returncode != 0 or not os.path.isfile(out):
        # LibreOffice 有时改名, 找 work 里同扩展新文件
        cands = [os.path.join(work, x) for x in os.listdir(work)
                 if x.lower().endswith("." + target)]
        if not cands:
            raise RuntimeError(f"convert fail {(r.stderr or '')[-200:]}")
        out = max(cands, key=os.path.getmtime)
    return out


def _pdf_text(path):
    pdftotext = shutil.which("pdftotext")
    if pdftotext:
        r = subprocess.run([pdftotext, "-layout", path, "-"],
                           capture_output=True, text=True, timeout=120)
        if r.returncode == 0 and r.stdout.strip():
            # 去掉 \f 等控制字符, 否则写 docx/xlsx 会 XML 报错
            return "".join(c for c in r.stdout
                           if c in "\n\t" or ord(c) >= 32)
    # 扫描版 pdf: 渲染前几页 OCR
    pdftoppm = shutil.which("pdftoppm")
    if not pdftoppm:
        return ""
    work = out_dir()
    subprocess.run([pdftoppm, "-png", "-r", "200", "-f", "1", "-l", "5",
                    path, os.path.join(work, "page")],
                   capture_output=True, timeout=180)
    texts = []
    for name in sorted(os.listdir(work)):
        if name.endswith(".png"):
            t, _ = ocr_image(os.path.join(work, name))
            if t:
                texts.append(t)
    return "\n\n".join(texts)


def _docx_tables(path):
    import docx
    doc = docx.Document(path)
    tables = []
    for t in doc.tables:
        rows = [[c.text.strip() for c in row.cells] for row in t.rows]
        if rows:
            tables.append(rows)
    return tables


def _xlsx_rows(path):
    import openpyxl
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    sheets = {}
    for ws in wb.worksheets:
        rows = [["" if c is None else str(c) for c in row]
                for row in ws.iter_rows(values_only=True)]
        rows = [r for r in rows if any(x.strip() for x in r)]
        if rows:
            sheets[ws.title] = rows
    wb.close()
    return sheets


def doc_convert(path, filename, target, work):
    ext = os.path.splitext(filename)[1].lower().lstrip(".")
    stem = re.sub(r"[^\w\-]+", "_",
                  os.path.splitext(filename)[0])[:40] or "doc"
    if ext == target:
        return None, "same"
    # txt/md -> pdf/docx: 先经 html 或纯文本构造
    if ext in ("txt", "md") and target in ("pdf", "docx", "html"):
        text = open(path, encoding="utf-8", errors="replace").read()
        if target == "html":
            esc = (text.replace("&", "&amp;").replace("<", "&lt;")
                   .replace(">", "&gt;"))
            out = os.path.join(work, f"{stem}.html")
            with open(out, "w", encoding="utf-8") as f:
                f.write(f"<!DOCTYPE html><html><head><meta charset=utf-8>"
                        f"<title>{stem}</title></head><body><pre>{esc}"
                        f"</pre></body></html>")
            return out, None
        if target == "docx":
            import docx
            doc = docx.Document()
            for para in text.split("\n"):
                if para.startswith("# "):
                    doc.add_heading(para[2:], level=1)
                elif para.startswith("## "):
                    doc.add_heading(para[3:], level=2)
                else:
                    doc.add_paragraph(para)
            out = os.path.join(work, f"{stem}.docx")
            doc.save(out)
            return out, None
        # txt -> pdf via libreoffice (先写 .txt 副本)
        src = os.path.join(work, f"{stem}.txt")
        shutil.copy(path, src)
        return _libreoffice_convert(src, "pdf", work), None
    if ext == "pdf" and target == "txt":
        text = _pdf_text(path)
        if not text.strip():
            return None, "empty"
        out = os.path.join(work, f"{stem}.txt")
        with open(out, "w", encoding="utf-8") as f:
            f.write(text)
        return out, None
    if ext == "pdf" and target in ("docx", "xlsx", "csv", "md", "html"):
        text = _pdf_text(path)
        if not text.strip():
            return None, "empty"
        if target == "docx":
            import docx
            doc = docx.Document()
            for para in text.split("\n"):
                doc.add_paragraph(para)
            out = os.path.join(work, f"{stem}.docx")
            doc.save(out)
            return out, None
        if target in ("md", "html"):
            out = os.path.join(work, f"{stem}.{target}")
            with open(out, "w", encoding="utf-8") as f:
                if target == "html":
                    esc = (text.replace("&", "&amp;").replace("<", "&lt;")
                           .replace(">", "&gt;"))
                    f.write(f"<!DOCTYPE html><meta charset=utf-8>"
                            f"<pre>{esc}</pre>")
                else:
                    f.write(text)
            return out, None
        # pdf -> xlsx/csv: 按行拆列 (多空格分隔)
        rows = []
        for line in text.splitlines():
            if not line.strip():
                continue
            rows.append(re.split(r"\s{2,}|\t", line.strip()))
        if target == "csv":
            out = os.path.join(work, f"{stem}.csv")
            with open(out, "w", encoding="utf-8-sig", newline="") as f:
                csv.writer(f).writerows(rows)
            return out, None
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        for row in rows:
            ws.append(row)
        out = os.path.join(work, f"{stem}.xlsx")
        wb.save(out)
        return out, None
    if ext in ("docx", "doc") and target == "txt":
        if ext == "docx":
            import docx
            doc = docx.Document(path)
            text = "\n".join(p.text for p in doc.paragraphs)
            for t in doc.tables:
                for row in t.rows:
                    text += "\n" + "\t".join(c.text for c in row.cells)
            out = os.path.join(work, f"{stem}.txt")
            with open(out, "w", encoding="utf-8") as f:
                f.write(text + "\n")
            return out, None
    if ext in ("xlsx", "xls") and target in ("csv", "txt", "md"):
        sheets = _xlsx_rows(path) if ext == "xlsx" else {}
        if sheets:
            rows = next(iter(sheets.values()))
            out = os.path.join(work, f"{stem}.{target}")
            with open(out, "w", encoding="utf-8-sig", newline="") as f:
                if target == "csv":
                    csv.writer(f).writerows(rows)
                elif target == "md":
                    for i, row in enumerate(rows):
                        f.write("| " + " | ".join(row) + " |\n")
                        if i == 0:
                            f.write("|" + "---|" * len(row) + "\n")
                else:
                    for row in rows:
                        f.write("\t".join(row) + "\n")
            return out, None
    if ext == "csv" and target == "xlsx":
        import openpyxl
        with open(path, encoding="utf-8-sig", errors="replace") as f:
            rows = list(csv.reader(f))
        wb = openpyxl.Workbook()
        ws = wb.active
        for row in rows:
            ws.append(row)
        out = os.path.join(work, f"{stem}.xlsx")
        wb.save(out)
        return out, None
    # 其余走 LibreOffice (docx<->pdf, xlsx->pdf, pptx->pdf, html->pdf...)
    src = os.path.join(work, os.path.basename(filename))
    if os.path.abspath(src) != os.path.abspath(path):
        shutil.copy(path, src)
    return _libreoffice_convert(src, target, work), None


def doc_merge(atts, work):
    exts = {os.path.splitext(n)[1].lower() for _, n in atts}
    if exts == {".pdf"}:
        pdfunite = shutil.which("pdfunite")
        out = os.path.join(work, "合并.pdf")
        if pdfunite:
            r = subprocess.run([pdfunite] + [p for p, _ in atts] + [out],
                               capture_output=True, text=True, timeout=180)
            if r.returncode == 0 and os.path.isfile(out):
                return out
        raise RuntimeError("pdf merge fail")
    if exts <= {".docx"}:
        import docx
        base = docx.Document(atts[0][0])
        for path, _ in atts[1:]:
            other = docx.Document(path)
            base.add_page_break()
            for para in other.paragraphs:
                base.add_paragraph(para.text, style=para.style)
            for t in other.tables:
                nt = base.add_table(rows=0, cols=len(t.columns))
                for row in t.rows:
                    cells = nt.add_row().cells
                    for i, c in enumerate(row.cells):
                        cells[i].text = c.text
        out = os.path.join(work, "合并.docx")
        base.save(out)
        return out
    if exts <= {".xlsx"}:
        import openpyxl
        wb = openpyxl.Workbook()
        wb.remove(wb.active)
        for path, name in atts:
            sheets = _xlsx_rows(path)
            for title, rows in sheets.items():
                ws = wb.create_sheet(
                    title=f"{os.path.splitext(name)[0][:20]}-{title}"[:31])
                for row in rows:
                    ws.append(row)
        out = os.path.join(work, "合并.xlsx")
        wb.save(out)
        return out
    if exts <= {".txt", ".md"}:
        out = os.path.join(work, "合并.txt")
        with open(out, "w", encoding="utf-8") as f:
            for path, name in atts:
                f.write(f"\n===== {name} =====\n")
                f.write(open(path, encoding="utf-8",
                             errors="replace").read())
        return out
    raise RuntimeError("merge types")


def doc_split_pdf(path, work):
    pdfseparate = shutil.which("pdfseparate")
    if not pdfseparate:
        raise RuntimeError("pdfseparate missing")
    pattern = os.path.join(work, "page-%d.pdf")
    r = subprocess.run([pdfseparate, path, pattern],
                       capture_output=True, text=True, timeout=180)
    pages = sorted([x for x in os.listdir(work)
                    if x.startswith("page-") and x.endswith(".pdf")],
                   key=lambda x: int(re.search(r"\d+", x).group()))
    if r.returncode != 0 or not pages:
        raise RuntimeError("split fail")
    out = os.path.join(work, "拆分.zip")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for i, name in enumerate(pages, 1):
            z.write(os.path.join(work, name), f"第{i}页.pdf")
    return out, len(pages)


def doc_tables(path, filename, work):
    ext = os.path.splitext(filename)[1].lower()
    stem = re.sub(r"[^\w\-]+", "_",
                  os.path.splitext(filename)[0])[:40] or "doc"
    if ext == ".docx":
        tables = _docx_tables(path)
        if not tables:
            return None, 0
        import openpyxl
        wb = openpyxl.Workbook()
        wb.remove(wb.active)
        for i, rows in enumerate(tables, 1):
            ws = wb.create_sheet(title=f"表{i}")
            for row in rows:
                ws.append(row)
        out = os.path.join(work, f"{stem}-表格.xlsx")
        wb.save(out)
        return out, len(tables)
    if ext == ".xlsx":
        sheets = _xlsx_rows(path)
        if not sheets:
            return None, 0
        out = os.path.join(work, f"{stem}-表格.zip")
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            for title, rows in sheets.items():
                buf = io.StringIO()
                csv.writer(buf).writerows(rows)
                z.writestr(f"{title}.csv", buf.getvalue())
        return out, len(sheets)
    if ext == ".pdf":
        text = _pdf_text(path)
        rows = [re.split(r"\s{2,}|\t", line.strip())
                for line in text.splitlines() if line.strip()]
        rows = [r for r in rows if len(r) >= 2]
        if not rows:
            return None, 0
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        for row in rows:
            ws.append(row)
        out = os.path.join(work, f"{stem}-表格.xlsx")
        wb.save(out)
        return out, 1
    if ext == ".csv":
        return path, 1
    return None, 0


def cmd_doc(ctx, arg):
    lang, T = lang_of(ctx), TEXTS[lang_of(ctx)]
    a = (arg or "").strip()
    atts = pick_attachments(ctx, DOC_EXTS)
    if not atts:
        save_pending(ctx, "doc", a)
        return result(T["usage_doc"], prompt_cmd=CMD_OF["doc"])
    if not a:
        rec = take_pending(ctx, "doc")
        if rec:
            a = rec.get("arg") or ""
    for p, _ in atts:
        bad = _check_size(ctx, T, p)
        if bad:
            return bad
    low = a.lower()
    work = out_dir()
    try:
        if re.search(r"合并|合併|結合|merge", low):
            if len(atts) < 2:
                return result("合并要至少两个文件，一起发我就行（同类型 pdf/docx/xlsx）。",
                              prompt_cmd=CMD_OF["doc"])
            out = doc_merge(atts, work)
            return result(T["doc_done"].format(
                name=f"{os.path.basename(out)}（{len(atts)}个文件）"),
                file_path=out)
        if re.search(r"拆分|分割|split", low):
            if not atts[0][1].lower().endswith(".pdf"):
                return result("拆分目前只做 pdf 按页拆。发 pdf 文件我来拆。",
                              prompt_cmd=CMD_OF["doc"])
            out, n = doc_split_pdf(atts[0][0], work)
            return result(T["doc_done"].format(name=f"拆分.zip（{n}页）"),
                          file_path=out)
        if re.search(r"提表格|表格|表抽出|tables?", low):
            out, n = doc_tables(atts[0][0], atts[0][1], work)
            if not out:
                return result("这个文件里没找到表格（docx/xlsx/pdf 才行）。",
                              prompt_cmd=CMD_OF["doc"])
            return result(T["doc_done"].format(
                name=f"{os.path.basename(out)}（{n}张表）"), file_path=out)
        target = None
        for word, tgt in DOC_TARGETS.items():
            if re.search(rf"(?<![a-z]){word}(?![a-z])", low):
                target = tgt
                break
        if not target:
            # 没说目标格式: 按源格式给常用目标
            ext = os.path.splitext(atts[0][1])[1].lower()
            target = {".docx": "pdf", ".xlsx": "pdf", ".pdf": "docx",
                      ".pptx": "pdf", ".txt": "pdf", ".csv": "xlsx",
                      ".md": "pdf"}.get(ext, "pdf")
        out, err = doc_convert(atts[0][0], atts[0][1], target, work)
        if err == "same":
            return result(f"它已经是 {target} 了，不用转。换个目标格式比如 pdf/docx/xlsx。",
                          prompt_cmd=CMD_OF["doc"])
        if err == "empty" or not out:
            return result("这个文件里没提取到文字（可能是扫描版且识别不到），换个文件试试。",
                          prompt_cmd=CMD_OF["doc"])
        os.chmod(out, 0o600)
        return result(T["doc_done"].format(name=os.path.basename(out)),
                      file_path=out)
    except subprocess.TimeoutExpired:
        return result("转换超时了，文件可能太大或太复杂，拆小点再试。")
    except Exception:
        return result(T["fail"] + "（支持 pdf/docx/xlsx/pptx/txt/csv/md/html 互转）")


# ---------------- 图片处理 ----------------
def img_compress(path, arg, work):
    from PIL import Image, ImageOps
    img = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
    orig_size = os.path.getsize(path)
    m = re.search(r"宽度?\s*(\d{2,5})|width\s*(\d{2,5})|(\d{2,5})\s*px",
                  arg, re.I)
    if m:
        w = int(next(g for g in m.groups() if g))
        if img.size[0] > w:
            img = img.resize((w, int(img.size[1] * w / img.size[0])),
                             Image.LANCZOS)
        out = os.path.join(work, "压缩.jpg")
        img.save(out, "JPEG", quality=88, optimize=True)
        return out, f"（宽{w}px，{orig_size // 1024}KB→{os.path.getsize(out) // 1024}KB）"
    m = re.search(r"(\d+(?:\.\d+)?)\s*(kb|mb|k|m)\b", arg, re.I)
    target = None
    if m:
        target = float(m.group(1)) * (1024 if m.group(2).lower() in ("kb", "k")
                                       else 1024 * 1024)
    if not target:
        target = min(orig_size * 0.5, 500 * 1024)
    out = os.path.join(work, "压缩.jpg")
    cur = img
    for attempt in range(12):
        for q in (88, 80, 72, 64, 56, 48, 40):
            buf = io.BytesIO()
            cur.save(buf, "JPEG", quality=q, optimize=True)
            if buf.tell() <= target or q == 40 and attempt == 11:
                with open(out, "wb") as f:
                    f.write(buf.getvalue())
                return out, (f"（{orig_size // 1024}KB→"
                             f"{os.path.getsize(out) // 1024}KB）")
        cur = cur.resize((int(cur.size[0] * 0.85),
                          int(cur.size[1] * 0.85)), Image.LANCZOS)
    return out, ""


def img_remove_bg(path, work):
    """纯色背景去背: 从四边 flood fill 相似色 -> 透明, 边缘羽化。
    复杂背景效果有限, 文案明说。"""
    from PIL import Image, ImageFilter
    img = Image.open(path).convert("RGB")
    if max(img.size) > 1600:
        img.thumbnail((1600, 1600), Image.LANCZOS)
    w, h = img.size
    px = img.load()
    corners = [px[0, 0], px[w - 1, 0], px[0, h - 1], px[w - 1, h - 1]]
    bg = tuple(sorted(c[i] for c in corners)[1] for i in range(3))

    def dist(c):
        return sum((a - b) ** 2 for a, b in zip(c, bg)) ** 0.5
    # flood fill from borders through bg-like pixels
    from collections import deque
    seen = bytearray(w * h)
    q = deque()
    for x in range(w):
        q.append((x, 0))
        q.append((x, h - 1))
    for y in range(h):
        q.append((0, y))
        q.append((w - 1, y))
    tol = 42
    while q:
        x, y = q.popleft()
        idx = y * w + x
        if seen[idx] or dist(px[x, y]) > tol:
            continue
        seen[idx] = 1
        if x > 0:
            q.append((x - 1, y))
        if x < w - 1:
            q.append((x + 1, y))
        if y > 0:
            q.append((x, y - 1))
        if y < h - 1:
            q.append((x, y + 1))
    alpha = Image.new("L", (w, h), 255)
    apx = alpha.load()
    removed = 0
    for y in range(h):
        for x in range(w):
            if seen[y * w + x]:
                apx[x, y] = 0
                removed += 1
            else:
                d = dist(px[x, y])
                if d < tol * 1.8:  # 边缘半透明羽化
                    apx[x, y] = int(255 * min(1, d / (tol * 1.8)))
    alpha = alpha.filter(ImageFilter.GaussianBlur(1))
    out_img = img.convert("RGBA")
    out_img.putalpha(alpha)
    out = os.path.join(work, "去背景.png")
    out_img.save(out)
    pct = removed * 100 // max(1, w * h)
    return out, f"（去掉了约{pct}%背景，纯色背景效果最好）"


ID_PHOTO_SIZES = {"一寸": (295, 413), "1寸": (295, 413),
                  "二寸": (413, 579), "2寸": (413, 579),
                  "小一寸": (260, 378), "大一寸": (390, 567)}
ID_BG = {"蓝底": (67, 142, 219), "藍底": (67, 142, 219),
         "蓝": (67, 142, 219), "青": (67, 142, 219),
         "红底": (255, 0, 0), "紅底": (255, 0, 0), "红": (255, 0, 0),
         "白底": (255, 255, 255), "白": (255, 255, 255)}


def img_id_photo(path, arg, work):
    from PIL import Image, ImageOps
    size = (295, 413)
    size_name = "一寸"
    for k, v in ID_PHOTO_SIZES.items():
        if k in arg:
            size, size_name = v, k
            break
    bg = (67, 142, 219)
    bg_name = "蓝底"
    for k, v in ID_BG.items():
        if k in arg:
            bg, bg_name = v, k
            break
    img = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
    # 先去背景再换底色 (纯色背景时); 去不干净则直接裁剪
    try:
        nobg_path, _ = img_remove_bg(path, work)
        nobg = Image.open(nobg_path).convert("RGBA")
        canvas = Image.new("RGB", nobg.size, bg)
        canvas.paste(nobg, mask=nobg.split()[3])
        img = canvas
    except Exception:
        pass
    # 中心裁剪到证件照比例 (人脸居中假设, 文案明说)
    tw, th = size
    ratio = tw / th
    w, h = img.size
    if w / h > ratio:
        nw = int(h * ratio)
        x0 = (w - nw) // 2
        img = img.crop((x0, 0, x0 + nw, h))
    else:
        nh = int(w / ratio)
        y0 = max(0, int((h - nh) * 0.25))  # 人脸偏上, 裁剪偏上
        img = img.crop((0, y0, w, y0 + nh))
    img = img.resize(size, Image.LANCZOS)
    out = os.path.join(work, f"证件照-{size_name}.jpg")
    img.save(out, "JPEG", quality=95)
    # 排版版: 5寸相纸 8 张一寸
    sheet = Image.new("RGB", (1500, 1050), (255, 255, 255))
    cols = 1500 // (tw + 20)
    rows = 1050 // (th + 20)
    for r in range(rows):
        for c in range(cols):
            sheet.paste(img, (10 + c * (tw + 20), 10 + r * (th + 20)))
    sheet_path = os.path.join(work, f"证件照-{size_name}-排版.jpg")
    sheet.save(sheet_path, "JPEG", quality=95)
    return out, sheet_path, f"（{size_name} {tw}×{th} {bg_name}，人脸居中裁剪；排版版另发）"


def cmd_imgproc(ctx, arg):
    lang, T = lang_of(ctx), TEXTS[lang_of(ctx)]
    a = (arg or "").strip()
    atts = pick_attachments(ctx, IMAGE_EXTS) \
        or recent_own(ctx, GROUP_IMAGES, IMAGE_EXTS)
    if not atts:
        save_pending(ctx, "imgproc", a)
        return result(T["usage_img"], prompt_cmd=CMD_OF["imgproc"])
    if not a:
        rec = take_pending(ctx, "imgproc")
        if rec:
            a = rec.get("arg") or ""
    bad = _check_size(ctx, T, atts[0][0])
    if bad:
        return bad
    work = out_dir()
    try:
        if re.search(r"去背景|去背|抠图|背景削除|remove-?bg", a, re.I):
            out, note = img_remove_bg(atts[0][0], work)
            return result(T["img_done"].format(note=note), image_path=out)
        if re.search(r"证件照|證件照|証明写真|id-?photo", a, re.I):
            out, sheet, note = img_id_photo(atts[0][0], a, work)
            r = result(T["img_done"].format(note=note), image_path=out)
            r["file_path"] = sheet
            return r
        # 默认压缩
        out, note = img_compress(atts[0][0], a, work)
        return result(T["img_done"].format(note=note), image_path=out)
    except Exception:
        return result(T["fail"])


# ---------------- 文件整理 ----------------
def cmd_tidy(ctx, arg):
    lang, T = lang_of(ctx), TEXTS[lang_of(ctx)]
    atts = pick_attachments(ctx)
    if not atts:
        save_pending(ctx, "tidy", arg or "")
        return result(T["usage_tidy"], prompt_cmd=CMD_OF["tidy"])
    seen, kept, dup = set(), [], 0
    for path, name in atts:
        bad = _check_size(ctx, T, path)
        if bad:
            return bad
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        digest = h.hexdigest()
        if digest in seen:
            dup += 1
            continue
        seen.add(digest)
        kept.append((path, name))
    work = out_dir()
    out = os.path.join(work, "整理好的文件.zip")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for i, (path, name) in enumerate(kept, 1):
            ext = os.path.splitext(name)[1].lower()
            stem = re.sub(r"[^\w\-]+", "_",
                          os.path.splitext(name)[0])[:30] or "file"
            z.write(path, f"{i:02d}_{stem}{ext}")
    os.chmod(out, 0o600)
    return result(T["tidy_done"].format(n=len(kept), dup=dup),
                  file_path=out)


# ---------------- 音频合成 (鼓机/节拍器/旋律) ----------------
SR = 44100


def _write_wav(samples, path):
    peak = max(0.01, max(abs(s) for s in samples)) if samples else 1
    gain = min(1.0, 0.9 / peak)
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(struct.pack(
            f"<{len(samples)}h",
            *[int(max(-1, min(1, s * gain)) * 32767) for s in samples]))


def _to_mp3(wav_path):
    if not shutil.which("ffmpeg"):
        return wav_path
    mp3 = wav_path[:-4] + ".mp3"
    r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", wav_path,
                        "-codec:a", "libmp3lame", "-b:a", "160k", mp3],
                       capture_output=True, timeout=120)
    if r.returncode == 0 and os.path.isfile(mp3):
        os.chmod(mp3, 0o600)
        return mp3
    return wav_path


def _kick(dur=0.25, punch=1.0):
    n = int(dur * SR)
    out, phase = [], 0.0
    for i in range(n):
        t = i / SR
        f = 45 + 105 * math.exp(-t * 28)
        phase += 2 * math.pi * f / SR
        out.append(math.sin(phase) * math.exp(-t * 14) * punch)
    return out


def _snare(dur=0.18, rng=None, body=190):
    rng = rng or random.Random(1)
    n = int(dur * SR)
    return [(rng.uniform(-1, 1) * 0.7
             + math.sin(2 * math.pi * body * i / SR) * 0.4)
            * math.exp(-i / SR * 26) for i in range(n)]


def _hat(dur=0.05, open_hat=False, rng=None):
    rng = rng or random.Random(2)
    if open_hat:
        dur = 0.3
    n = int(dur * SR)
    out, prev = [], 0.0
    for i in range(n):
        noise = rng.uniform(-1, 1)
        hp = noise - prev  # 简单高通
        prev = noise
        out.append(hp * 0.35 * math.exp(-i / SR * (10 if open_hat else 70)))
    return out


def _clap(rng=None):
    rng = rng or random.Random(3)
    n = int(0.25 * SR)
    out = []
    for i in range(n):
        t = i / SR
        env = sum(math.exp(-abs(t - c) * 90) for c in (0, 0.012, 0.024))
        env += math.exp(-t * 18) * 0.6
        out.append(rng.uniform(-1, 1) * min(1, env) * 0.5)
    return out


DRUM_PATTERNS = {  # 16 步: K=底鼓 S=军鼓 H=踩镲 O=开镲 C=拍手
    "pop": ["K...S...K...S...", "H.H.H.H.H.H.H.H."],
    "rock": ["K...S..KK...S...", "H.H.H.HOH.H.H.H."],
    "electronic": ["K...K...K...K...", "..H...H...H...H.", "....C.......C..."],
    "jazz": ["K.....K...K.....", "....S.......S...", "H..H..H.H..H..H."],
    "8bit": ["K..K..K.K..K..K.", "....S.......S...", "HHHHHHHHHHHHHHHH"],
}
DRUM_STYLES = {
    "pop": ["流行", "ポップ", "pop"],
    "rock": ["摇滚", "搖滾", "ロック", "rock"],
    "electronic": ["电子", "電子", "エレクトロ", "electronic", "edm", "夜店"],
    "jazz": ["爵士", "ジャズ", "jazz"],
    "8bit": ["8bit", "芯片", "チップチューン", "chiptune"],
}


def render_drums(bpm, style, bars, work):
    rng = random.Random(f"drums|{bpm}|{style}")
    step_dur = 60 / bpm / 4
    total = int(step_dur * 16 * bars * SR) + SR // 2
    buf = [0.0] * total
    sounds = {"K": _kick(), "S": _snare(rng=rng), "H": _hat(rng=rng),
              "O": _hat(open_hat=True, rng=rng), "C": _clap(rng)}
    if style == "8bit":
        sounds["K"] = [s * 0.9 for s in _kick(punch=0.8)]
    for bar in range(bars):
        for track in DRUM_PATTERNS[style]:
            for step, ch in enumerate(track):
                if ch == ".":
                    continue
                # 爵士/流行加一点人性化力度变化
                vel = rng.uniform(0.88, 1.0)
                start = int((bar * 16 + step) * step_dur * SR)
                snd = sounds[ch]
                for i, s in enumerate(snd):
                    if start + i < total:
                        buf[start + i] += s * vel
    wav_path = os.path.join(work, f"drums_{style}_{bpm}.wav")
    _write_wav(buf, wav_path)
    return _to_mp3(wav_path)


def render_metronome(bpm, beats, work):
    beat_dur = 60 / bpm
    total = int(beat_dur * beats * SR) + SR // 4
    buf = [0.0] * total
    for b in range(beats):
        freq = 1568 if b % 4 == 0 else 1046
        start = int(b * beat_dur * SR)
        for i in range(int(0.07 * SR)):
            t = i / SR
            buf[start + i] += math.sin(2 * math.pi * freq * t) \
                * math.exp(-t * 45) * 0.8
    wav_path = os.path.join(work, f"metronome_{bpm}.wav")
    _write_wav(buf, wav_path)
    return _to_mp3(wav_path)


def render_melody(notes, work, bpm=112):
    """notes: [(midi, beats)] 正弦+泛音合成 (猜歌听音)。"""
    beat = 60 / bpm
    total_dur = sum(b for _, b in notes) * beat + 0.4
    buf = [0.0] * int(total_dur * SR)
    pos = 0.0
    for midi, beats in notes:
        freq = 440 * 2 ** ((midi - 69) / 12)
        dur = beats * beat
        start = int(pos * SR)
        n = int(dur * SR)
        for i in range(n):
            t = i / SR
            env = min(1, t * 40) * math.exp(-t * 1.2)
            buf[start + i] += (math.sin(2 * math.pi * freq * t)
                               + 0.35 * math.sin(4 * math.pi * freq * t)
                               + 0.12 * math.sin(6 * math.pi * freq * t)) \
                * env * 0.55
        pos += dur
    wav_path = os.path.join(work, "melody.wav")
    _write_wav(buf, wav_path)
    return _to_mp3(wav_path)


# ---------------- ffmpeg 音频处理 ----------------
def _ffmpeg(args, timeout=300):
    r = subprocess.run(["ffmpeg", "-y", "-v", "error", *args],
                       capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg {(r.stderr or '')[-250:]}")
    return r


VOICE_FX = {
    "robot": ["机器人", "機器人", "ロボット", "robot"],
    "echo": ["回声", "回聲", "エコー", "echo", "混响"],
    "phone": ["电话", "電話", "phone", "对讲机"],
    "uncle": ["大叔", "おじさん", "uncle", "低沉", "男声"],
    "loli": ["萝莉", "蘿莉", "ロリ", "loli", "少女", "女声"],
    "monster": ["怪兽", "怪獸", "モンスター", "monster", "恶魔"],
}
VOICE_FILTERS = {
    "robot": "afftfilt=real='hypot(re,im)*sin(0)':imag='hypot(re,im)*cos(0)':win_size=512:overlap=0.75,aresample=44100",
    "echo": "aecho=0.8:0.85:60|180:0.35|0.25",
    "phone": "highpass=f=400,lowpass=f=3400,aresample=8000,aresample=44100,volume=1.4",
    "uncle": "asetrate=44100*0.78,aresample=44100,atempo=1.12,bass=g=4",
    "loli": "asetrate=44100*1.32,aresample=44100,atempo=0.86,treble=g=3",
    "monster": "asetrate=44100*0.62,aresample=44100,atempo=1.25,aecho=0.7:0.7:90:0.35,bass=g=6",
}


def _parse_time(s):
    s = s.strip()
    if ":" in s:
        parts = s.split(":")
        try:
            return sum(float(p) * 60 ** (len(parts) - 1 - i)
                       for i, p in enumerate(parts))
        except ValueError:
            return None
    m = re.match(r"^(\d+(?:\.\d+)?)(s|秒)?$", s)
    return float(m.group(1)) if m else None


def process_audioedit(atts, arg, work):
    a = arg or ""
    out = os.path.join(work, "剪辑.mp3")
    if re.search(r"拼接|合并|結合|join|concat", a, re.I):
        if len(atts) < 2:
            raise ValueError("join needs 2+")
        list_path = os.path.join(work, "concat.txt")
        wavs = []
        for i, (p, _) in enumerate(atts):
            w = os.path.join(work, f"part{i}.wav")
            _ffmpeg(["-i", p, "-ar", "44100", "-ac", "2", w])
            wavs.append(w)
        with open(list_path, "w", encoding="utf-8") as f:
            for w in wavs:
                f.write(f"file '{w}'\n")
        _ffmpeg(["-f", "concat", "-safe", "0", "-i", list_path,
                 "-codec:a", "libmp3lame", "-b:a", "160k", out])
        return out, f"拼接 {len(atts)} 段"
    path = atts[0][0]
    if re.search(r"截取|切り取り|trim|cut", a, re.I):
        times = re.findall(r"\d+:\d{2}(?::\d{2})?|\d+(?:\.\d+)?\s*(?:s|秒)",
                           a)
        nums = [_parse_time(t) for t in times]
        nums = [n for n in nums if n is not None]
        if len(nums) >= 2:
            start, end = nums[0], nums[1]
            _ffmpeg(["-ss", str(start), "-to", str(end), "-i", path,
                     "-codec:a", "libmp3lame", "-b:a", "160k", out])
            return out, f"截取 {start:g}s-{end:g}s"
        if len(nums) == 1:
            _ffmpeg(["-ss", str(nums[0]), "-i", path,
                     "-codec:a", "libmp3lame", "-b:a", "160k", out])
            return out, f"从 {nums[0]:g}s 截到尾"
        raise ValueError("trim times")
    if re.search(r"响度|響度|音量統一|音量统一|loudness|normalize", a, re.I):
        _ffmpeg(["-i", path, "-af", "loudnorm=I=-14:TP=-1.5:LRA=11",
                 "-codec:a", "libmp3lame", "-b:a", "160k", out])
        return out, "响度统一"
    if re.search(r"降噪|ノイズ除去|denoise", a, re.I):
        _ffmpeg(["-i", path, "-af",
                 "highpass=f=80,afftdn=nf=-25,loudnorm=I=-14:TP=-1.5",
                 "-codec:a", "libmp3lame", "-b:a", "160k", out])
        return out, "降噪"
    if re.search(r"转wav|轉wav|wav変換|to-?wav", a, re.I):
        out = os.path.join(work, "剪辑.wav")
        _ffmpeg(["-i", path, "-ar", "44100", out])
        return out, "转 wav"
    m = re.search(r"(?:变速|變速|速度|speed)\s*(\d+(?:\.\d+)?)", a, re.I)
    if m:
        speed = max(0.5, min(2.0, float(m.group(1))))
        _ffmpeg(["-i", path, "-af", f"atempo={speed}",
                 "-codec:a", "libmp3lame", "-b:a", "160k", out])
        return out, f"变速 {speed}x"
    if re.search(r"淡入淡出|フェード|fade", a, re.I):
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "csv=p=0", path], capture_output=True, text=True,
            timeout=30)
        dur = float(probe.stdout.strip() or 10)
        fade_out_start = max(0, dur - 2)
        _ffmpeg(["-i", path, "-af",
                 f"afade=t=in:st=0:d=1.5,afade=t=out:st={fade_out_start}:d=2",
                 "-codec:a", "libmp3lame", "-b:a", "160k", out])
        return out, "淡入淡出"
    # 默认转 mp3
    _ffmpeg(["-i", path, "-codec:a", "libmp3lame", "-b:a", "160k", out])
    return out, "转 mp3"


def detect_pitch(path):
    """autocorrelation 基频检测, 返回 Hz 或 None。"""
    work = out_dir()
    wav_path = os.path.join(work, "tuner.wav")
    _ffmpeg(["-i", path, "-vn", "-ar", "16000", "-ac", "1",
             "-c:a", "pcm_s16le", wav_path], timeout=120)
    with wave.open(wav_path) as w:
        frames = w.readframes(w.getnframes())
        rate = w.getframerate()
    samples = struct.unpack(f"<{len(frames) // 2}h", frames)
    # 取中间最响的 1 秒
    win = rate
    if len(samples) > win:
        best_i, best_e = 0, -1
        for i in range(0, len(samples) - win, win // 2):
            e = sum(s * s for s in samples[i:i + win:16])
            if e > best_e:
                best_e, best_i = e, i
        samples = samples[best_i:best_i + win]
    if not samples or max(abs(s) for s in samples) < 300:
        return None
    mean = sum(samples) / len(samples)
    x = [s - mean for s in samples]
    # YIN 简化版: 差分函数
    min_period = int(rate / 1000)   # 1000Hz
    max_period = int(rate / 60)     # 60Hz
    diffs = []
    for tau in range(max_period + 1):
        if tau == 0:
            diffs.append(0.0)
            continue
        s = 0.0
        for i in range(0, len(x) - tau, 2):
            d = x[i] - x[i + tau]
            s += d * d
        diffs.append(s)
    # 累积均值归一化
    cmnd = [1.0]
    running = 0.0
    for tau in range(1, max_period + 1):
        running += diffs[tau]
        cmnd.append(diffs[tau] * tau / running if running else 1.0)
    tau = min_period
    while tau < max_period:
        if cmnd[tau] < 0.15:
            while tau + 1 <= max_period and cmnd[tau + 1] < cmnd[tau]:
                tau += 1
            # 抛物线插值
            if 0 < tau < max_period:
                a_, b_, c_ = cmnd[tau - 1], cmnd[tau], cmnd[tau + 1]
                shift = 0.5 * (a_ - c_) / (a_ - 2 * b_ + c_) \
                    if (a_ - 2 * b_ + c_) else 0
                return rate / (tau + shift)
            return rate / tau
        tau += 1
    return None


# ---------------- 合唱 / 电台剧 ----------------
CHORUS_LYRICS = {
    "生日": ["祝你生日快乐", "祝你生日快乐", "祝你幸福安康", "祝你生日快乐"],
    "生日快乐": ["祝你生日快乐", "祝你生日快乐", "祝你幸福安康", "祝你生日快乐"],
    "加油": ["今天也要加油呀", "把烦恼都抛开吧", "一步一步往前走",
             "阳光就在前方呀"],
    "晚安": ["月亮爬上窗台", "星星眨着眼睛", "晚安做个好梦",
             "明天见啦朋友"],
    "春天": ["春风吹过山岗", "花儿开满小巷", "我们手牵着手",
             "一起走向远方"],
}


def render_chorus(arg, work, job_id):
    """双音源一人一句 + 最后一句合唱。返回 (mp3, title, credit)。"""
    import local_sing
    a = (arg or "").strip()
    title = "合唱"
    lines = None
    m = re.match(r"^(?:歌词|歌詞|lyrics)[:：]\s*(.+)$", a, re.I | re.S)
    if m:
        lines = [x.strip() for x in re.split(r"[/\n]+", m.group(1))
                 if x.strip()]
        title = "合唱·自备歌词"
    else:
        for key, preset in CHORUS_LYRICS.items():
            if key in a:
                lines, title = preset, f"合唱·{key}"
                break
    if not lines:
        theme = a or "朋友"
        lines = [f"{theme}呀{theme}", "我们一起唱首歌",
                 "你一句来我一句", "合唱最快乐"]
        title = f"合唱·{theme[:10]}"
    lines = lines[:6]
    voices = ["chiaki", "reika"]
    parts = []
    for i, line in enumerate(lines):
        voice = voices[i % 2]
        job = {"id": f"{job_id}-{i}", "title": title, "lyrics": line,
               "voice": voice, "lang": "zh"}
        mp3, meta = local_sing.render(job)
        parts.append(mp3)
    # 最后一句双声合唱: 另一音源再唱一遍混音
    last_voice = voices[len(lines) % 2]
    job = {"id": f"{job_id}-last", "title": title, "lyrics": lines[-1],
           "voice": last_voice, "lang": "zh"}
    last_mp3, _ = local_sing.render(job)
    # 拼接: 前 n-1 句顺序, 最后一句双轨混音
    mixed_last = os.path.join(work, "chorus_last.mp3")
    _ffmpeg(["-i", parts[-1], "-i", last_mp3, "-filter_complex",
             "[0:a][1:a]amix=inputs=2:duration=longest:normalize=0,"
             "loudnorm=I=-14:TP=-1.5[out]", "-map", "[out]",
             "-codec:a", "libmp3lame", "-b:a", "192k", mixed_last],
            timeout=180)
    seq = parts[:-1] + [mixed_last]
    list_path = os.path.join(work, "chorus_concat.txt")
    with open(list_path, "w", encoding="utf-8") as f:
        for p in seq:
            f.write(f"file '{os.path.abspath(p)}'\n")
    out = os.path.join(work, "chorus.mp3")
    _ffmpeg(["-f", "concat", "-safe", "0", "-i", list_path,
             "-codec:a", "libmp3lame", "-b:a", "192k", out], timeout=180)
    credit = "Vocal: CHiAKi + 三色零歌"
    return out, title, credit


RADIO_SCRIPTS = {
    "深夜食堂": [
        ("旁白", "深夜十一点，小巷深处的食堂还亮着灯。"),
        ("老板", "欢迎光临，今天想吃点什么？"),
        ("客人", "老板，来一碗热汤面，多放葱花。"),
        ("老板", "好嘞。看你脸色不好，加班了？"),
        ("客人", "是啊，不过闻到这香味，疲惫都散了。"),
        ("旁白", "热气升腾里，城市的夜晚变得温柔起来。"),
    ],
    "太空站": [
        ("旁白", "空间站里，警报声突然响起。"),
        ("队长", "全体注意，太阳风暴将在十分钟后到达！"),
        ("工程师", "护盾充能中，还需要三分钟。"),
        ("队长", "稳住，我们一定能撑过去。"),
        ("工程师", "护盾展开成功！风暴过去了。"),
        ("旁白", "舷窗外，地球依然蔚蓝而安静。"),
    ],
    "校园": [
        ("旁白", "放学后的教室，夕阳洒在课桌上。"),
        ("小葵", "明天就是学园祭了，节目还没排好怎么办？"),
        ("阿哲", "别慌，我们今晚加练，一定来得及。"),
        ("小葵", "你总是这么可靠，谢谢你。"),
        ("阿哲", "因为答应过你，要一起站上舞台啊。"),
        ("旁白", "少年少女的约定，在晚风里轻轻摇晃。"),
    ],
    "侦探": [
        ("旁白", "雨夜，老宅的书房里传来一声闷响。"),
        ("侦探", "门是从里面锁上的，但窗户开着。"),
        ("助手", "难道凶手是从窗户逃走的？"),
        ("侦探", "不，窗台的灰尘没有脚印。凶手还在这个房间里。"),
        ("助手", "什么？！那岂不是……"),
        ("旁白", "闪电划破夜空，所有人的目光都转向了管家。"),
    ],
}
RADIO_PITCH = {"旁白": 1.0, "老板": 0.82, "客人": 1.12, "队长": 0.9,
               "工程师": 1.15, "小葵": 1.25, "阿哲": 0.95, "侦探": 0.88,
               "助手": 1.18}


def render_radio(arg, work):
    """TTS 多角色 (变调区分) + 环境音底。TTS 缺失抛 RuntimeError。"""
    a = (arg or "").strip()
    script, title = None, "电台剧"
    for key, preset in RADIO_SCRIPTS.items():
        if key in a:
            script, title = preset, f"电台剧·{key}"
            break
    if not script:
        theme = a or "小镇故事"
        script = [
            ("旁白", f"今天的故事，发生在{theme}。"),
            ("客人", "你好，我是第一次来这里。"),
            ("老板", "欢迎欢迎，坐下慢慢聊。"),
            ("客人", "这里的氛围真让人安心。"),
            ("老板", "那就常来，把这里当自己家。"),
            ("旁白", f"{theme}的故事，还在继续。"),
        ]
        title = f"电台剧·{theme[:10]}"
    tts = os.environ.get("TTS_CMD") or "tts"
    voice = os.environ.get("TTS_VOICE") or ""  # 私有配置填声线 ID
    if not (os.path.isfile(tts) or shutil.which(tts)):
        raise RuntimeError("tts missing")
    parts = []
    for i, (role, line) in enumerate(script):
        raw = os.path.join(work, f"radio_{i}.mp3")
        cmd = [tts, "speak", "--language", "zh", "--text-stdin",
               "--output", raw]
        if voice:
            cmd[2:2] = ["--voice", voice]
        r = subprocess.run(cmd,
                           input=line, capture_output=True, text=True,
                           timeout=180)
        if r.returncode != 0 or not os.path.isfile(raw) \
                or os.path.getsize(raw) < 1024:
            raise RuntimeError("tts fail")
        pitch = RADIO_PITCH.get(role, 1.0)
        if abs(pitch - 1.0) > 0.01:
            shifted = os.path.join(work, f"radio_{i}_p.wav")
            _ffmpeg(["-i", raw, "-af",
                     f"asetrate=44100*{pitch},aresample=44100,"
                     f"atempo={1 / pitch:.3f}", shifted], timeout=120)
            parts.append(shifted)
        else:
            wav = os.path.join(work, f"radio_{i}.wav")
            _ffmpeg(["-i", raw, "-ar", "44100", wav], timeout=120)
            parts.append(wav)
        # 句间停顿
        pause = os.path.join(work, f"pause_{i}.wav")
        _ffmpeg(["-f", "lavfi", "-i",
                 "anullsrc=r=44100:cl=mono", "-t", "0.35", pause],
                timeout=60)
        parts.append(pause)
    list_path = os.path.join(work, "radio_concat.txt")
    with open(list_path, "w", encoding="utf-8") as f:
        for p in parts:
            f.write(f"file '{os.path.abspath(p)}'\n")
    voice_track = os.path.join(work, "radio_voice.wav")
    _ffmpeg(["-f", "concat", "-safe", "0", "-i", list_path,
             "-ar", "44100", voice_track], timeout=180)
    # 环境音底 (深夜电台氛围, 低音量)
    out = os.path.join(work, "radio.mp3")
    try:
        import sfx
        amb_path, _ = sfx.render_audio("ambient", "radio", 30,
                                       title, work)
        _ffmpeg(["-i", voice_track, "-stream_loop", "-1", "-i", amb_path,
                 "-filter_complex",
                 "[1:a]volume=0.12[bg];[0:a][bg]amix=inputs=2:"
                 "duration=first:normalize=0,loudnorm=I=-14:TP=-1.5[out]",
                 "-map", "[out]", "-codec:a", "libmp3lame",
                 "-b:a", "160k", out], timeout=180)
    except Exception:
        _ffmpeg(["-i", voice_track, "-codec:a", "libmp3lame",
                 "-b:a", "160k", out], timeout=180)
    script_text = "\n".join(f"{r}：{l}" for r, l in script)
    return out, title, script_text


# ---------------- 异步音频队列 ----------------
def enqueue_audio(ctx, kind, payload):
    """kind: drums/metronome/chorus/radio/voicechg/audioedit/melody。
    payload 含 arg/title/atts 等。返回 accepted dict。"""
    lang, T = lang_of(ctx), TEXTS[lang_of(ctx)]
    uid = str(ctx.get("uid") or ctx.get("raw_id") or "anon")
    designated = bool(ctx.get("rule_break") or ctx.get("is_owner"))
    now = time.time()
    group_kind = ctx.get("group_kind") or (
        "c2c" if not ctx.get("group_key")
        or str(ctx.get("group_key")).startswith("c2c:") else "group")
    job = {"id": uuid.uuid4().hex[:12], "kind": kind, "payload": payload,
           "uid": uid, "platform": str(ctx.get("platform") or "qq").lower(),
           "group_key": ctx.get("group_key") or "",
           "group_kind": group_kind, "is_owner": bool(ctx.get("is_owner")),
           "msg_id": ctx.get("msg_id") or "",
           "proactive": ctx.get("proactive") or "unknown",
           "lang": lang, "name": ctx.get("name") or "", "at": now}

    def enqueue(state):
        users = state.setdefault("users", {})
        last = float((users.get(uid) or {}).get("last") or 0)
        if not designated and now - last < COOLDOWN_SECS:
            return ("cooldown", int(COOLDOWN_SECS - (now - last)) + 1)
        q = state.setdefault("queue", [])
        running = state.get("running") or {}
        if running.get("job") and now - float(running.get("at") or 0) > 900:
            state["running"] = {}
            running = {}
        if not designated and len(q) >= QUEUE_MAX_WAITING:
            return ("full", len(q))
        q.append(job["id"])
        users[uid] = {"last": now}
        ahead = (1 if running.get("job") else 0) + q.index(job["id"])
        return ("ok", ahead)
    verdict, val = with_state(enqueue)
    if verdict == "cooldown":
        return result(T["cooldown"].format(secs=val))
    if verdict == "full":
        return result(T["busy"])
    os.makedirs(JOBS_DIR, exist_ok=True)
    job_path = os.path.join(JOBS_DIR, f"{job['id']}.json")
    with open(job_path, "w", encoding="utf-8") as f:
        json.dump(job, f, ensure_ascii=False)
    os.chmod(job_path, 0o600)
    accepted = T["queued"].format(pos=val) if val else T["accepted"]
    try:
        import sing as _sing
        accepted = _sing.with_wait_timeout_note(accepted, ctx, lang,
                                                group_kind)
    except Exception:
        pass
    if os.environ.get("LIGHT_MEDIA_NO_SPAWN"):
        return result(accepted, light_job=job["id"], kind=kind, ahead=val)
    spawn_worker()
    return result(accepted, light_job=job["id"], kind=kind, ahead=val)


def spawn_worker():
    os.makedirs(DATA, exist_ok=True)
    logf = open(os.path.join(DATA, "light_media_worker.log"), "a",
                encoding="utf-8")
    subprocess.Popen([sys.executable, os.path.abspath(__file__),
                      "queue-worker"],
                     stdin=subprocess.DEVNULL, stdout=logf, stderr=logf,
                     start_new_session=True, cwd=BASE)


def log(*a):
    print(datetime.now(TZ).strftime("%m-%d %H:%M:%S"), *a, flush=True)


def process_job(job):
    """返回 (done_text, audio_path)。"""
    T = TEXTS[job["lang"]]
    kind, payload = job["kind"], job.get("payload") or {}
    work = out_dir(job["id"])
    if kind == "drums":
        path = render_drums(payload["bpm"], payload["style"],
                            payload.get("bars", 4), work)
        title = f"鼓机 {payload['bpm']}BPM {payload['style']}"
        return T["audio_done"].format(title=title), path
    if kind == "metronome":
        path = render_metronome(payload["bpm"], payload["beats"], work)
        return T["audio_done"].format(
            title=f"节拍器 {payload['bpm']}BPM ×{payload['beats']}拍"), path
    if kind == "melody":
        path = render_melody([tuple(n) for n in payload["notes"]], work)
        return "🎵 旋律来了，听完猜歌名：/猜歌 听音猜 <歌名>", path
    if kind == "chorus":
        path, title, credit = render_chorus(payload.get("arg", ""), work,
                                            job["id"])
        return f"🎶 {title} 好了（{credit}）", path
    if kind == "radio":
        path, title, script_text = render_radio(payload.get("arg", ""), work)
        return f"📻 {title} 好了\n{script_text}", path
    if kind == "voicechg":
        fx = payload["fx"]
        out = os.path.join(work, f"变声-{fx}.mp3")
        _ffmpeg(["-i", payload["path"], "-af", VOICE_FILTERS[fx],
                 "-codec:a", "libmp3lame", "-b:a", "160k", out],
                timeout=300)
        return T["audio_done"].format(title=f"变声·{fx}"), out
    if kind == "audioedit":
        atts = [(p, os.path.basename(p)) for p in payload["paths"]]
        out, note = process_audioedit(atts, payload.get("arg", ""), work)
        return T["audio_done"].format(title=f"音频剪辑·{note}"), out
    raise RuntimeError(f"unknown kind {kind}")


def deliver(job, text, audio_path):
    import sing
    if job["platform"] != "qq":
        sing.queue_entry(job, text, audio_path)
        return True
    if job["group_kind"] == "c2c":
        if not job["is_owner"]:
            log(job["id"], "qq c2c non-owner, cannot deliver")
            return False
        if text:
            sing.qq_cli(["notify-owner"], stdin_text=text)
        return sing.qq_cli(["send-owner-voice", "--file", audio_path])
    group = job["group_key"]
    proactive = job.get("proactive") == "ok"
    ok = False
    if proactive:
        if text:
            sing.qq_cli(["send-group", group], stdin_text=text)
        ok = sing.qq_cli(["send-group-voice", group, "--file", audio_path])
    if not ok and job.get("msg_id"):
        if text and not proactive:
            sing.qq_cli(["send-group-reply", group, job["msg_id"]],
                        stdin_text=text)
        ok = sing.qq_cli(["send-group-voice-reply", group, job["msg_id"],
                          "--file", audio_path])
    if not ok:
        fail = TEXTS[job["lang"]]["send_fail"]
        if job.get("msg_id"):
            sing.qq_cli(["send-group-reply", group, job["msg_id"]],
                        stdin_text=fail)
        elif proactive:
            sing.qq_cli(["send-group", group], stdin_text=fail)
    return ok


def deliver_fail(job):
    text = TEXTS[job["lang"]]["fail"]
    try:
        import sing
        if job["platform"] != "qq":
            sing.queue_entry(job, text, None)
        elif job["group_kind"] == "c2c":
            if job["is_owner"]:
                sing.qq_cli(["notify-owner"], stdin_text=text)
        elif job.get("msg_id"):
            sing.qq_cli(["send-group-reply", job["group_key"],
                         job["msg_id"]], stdin_text=text)
        elif job.get("proactive") == "ok":
            sing.qq_cli(["send-group", job["group_key"]], stdin_text=text)
    except Exception:
        pass


def run_job(job):
    try:
        text, path = process_job(job)
        log(job["id"], job["kind"], "rendered", path)
        _prune_archive()
        return deliver(job, text, path)
    except Exception as e:
        log(job["id"], "worker exception", type(e).__name__, str(e)[:300])
        deliver_fail(job)
        return False


def queue_worker():
    while True:
        def claim(state):
            running = state.get("running") or {}
            now = time.time()
            if running.get("job") and now - float(
                    running.get("at") or 0) < 900:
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
        log(job_id, "start", job.get("kind"))
        delivered = run_job(job)
        with_state(lambda s: s.update({"running": {}}))
        log(job_id, "done delivered=", delivered)


# ---------------- 音频指令入口 ----------------
def _match_word(arg, table):
    low = (arg or "").lower()
    best, best_len = None, 0
    for key, aliases in table.items():
        for al in aliases:
            if al.lower() in low and len(al) > best_len:
                best, best_len = key, len(al)
    return best


def cmd_drums(ctx, arg):
    lang, T = lang_of(ctx), TEXTS[lang_of(ctx)]
    a = (arg or "").strip()
    if a.lower() in ("帮助", "說明", "说明", "help", "ヘルプ"):
        return result(T["usage_drums"], prompt_cmd=CMD_OF["drums"])
    bpm = 120
    m = re.search(r"\d{2,3}", a)
    if m:
        bpm = max(60, min(180, int(m.group())))
    style = _match_word(a, DRUM_STYLES) or "pop"
    if not a:
        rng = random.Random(f"drums|{ctx.get('uid')}|{time.time()}")
        bpm = rng.choice([90, 100, 110, 120, 128, 140])
        style = rng.choice(list(DRUM_PATTERNS))
    return enqueue_audio(ctx, "drums",
                         {"bpm": bpm, "style": style, "bars": 4})


def cmd_metronome(ctx, arg):
    lang, T = lang_of(ctx), TEXTS[lang_of(ctx)]
    a = (arg or "").strip()
    nums = [int(x) for x in re.findall(r"\d{1,3}", a)]
    if not nums:
        return result(T["usage_metro"], prompt_cmd=CMD_OF["metronome"])
    bpm = max(40, min(240, nums[0]))
    beats = max(4, min(64, nums[1])) if len(nums) > 1 else 32
    return enqueue_audio(ctx, "metronome", {"bpm": bpm, "beats": beats})


def cmd_chorus(ctx, arg):
    lang, T = lang_of(ctx), TEXTS[lang_of(ctx)]
    a = (arg or "").strip()
    if a.lower() in ("帮助", "說明", "说明", "help", "ヘルプ", ""):
        return result(T["usage_chorus"], prompt_cmd=CMD_OF["chorus"])
    return enqueue_audio(ctx, "chorus", {"arg": a[:200]})


def cmd_radio(ctx, arg):
    lang, T = lang_of(ctx), TEXTS[lang_of(ctx)]
    a = (arg or "").strip()
    if a.lower() in ("帮助", "說明", "说明", "help", "ヘルプ", ""):
        return result(T["usage_radio"], prompt_cmd=CMD_OF["radio"])
    return enqueue_audio(ctx, "radio", {"arg": a[:60]})


def _pick_audio(ctx):
    atts = pick_attachments(ctx, AUDIO_EXTS)
    if not atts:
        atts = recent_own(ctx, GROUP_MEDIA, AUDIO_EXTS, limit=4)
    return atts


def cmd_voicechg(ctx, arg):
    lang, T = lang_of(ctx), TEXTS[lang_of(ctx)]
    a = (arg or "").strip()
    atts = _pick_audio(ctx)
    fx = _match_word(a, VOICE_FX)
    if not atts:
        save_pending(ctx, "voicechg", a)
        return result(T["usage_voicechg"], prompt_cmd=CMD_OF["voicechg"])
    if not fx:
        rec = take_pending(ctx, "voicechg")
        if rec:
            fx = _match_word(rec.get("arg", ""), VOICE_FX)
    if not fx:
        return result(T["usage_voicechg"], prompt_cmd=CMD_OF["voicechg"])
    bad = _check_size(ctx, T, atts[0][0])
    if bad:
        return bad
    return enqueue_audio(ctx, "voicechg",
                         {"fx": fx, "path": atts[0][0]})


def cmd_audioedit(ctx, arg):
    lang, T = lang_of(ctx), TEXTS[lang_of(ctx)]
    a = (arg or "").strip()
    atts = _pick_audio(ctx)
    if not atts:
        save_pending(ctx, "audioedit", a)
        return result(T["usage_audioedit"], prompt_cmd=CMD_OF["audioedit"])
    if not a:
        rec = take_pending(ctx, "audioedit")
        if rec:
            a = rec.get("arg") or ""
    for p, _ in atts:
        bad = _check_size(ctx, T, p)
        if bad:
            return bad
    return enqueue_audio(ctx, "audioedit",
                         {"arg": a, "paths": [p for p, _ in atts]})


NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A",
              "A#", "B"]


def cmd_tuner(ctx, arg):
    lang, T = lang_of(ctx), TEXTS[lang_of(ctx)]
    atts = _pick_audio(ctx)
    if not atts:
        save_pending(ctx, "tuner", arg or "")
        return result(T["usage_tuner"], prompt_cmd=CMD_OF["tuner"])
    bad = _check_size(ctx, T, atts[0][0])
    if bad:
        return bad
    try:
        hz = detect_pitch(atts[0][0])
    except Exception:
        hz = None
    if not hz:
        return result(T["tuner_fail"], prompt_cmd=CMD_OF["tuner"])
    midi = 69 + 12 * math.log2(hz / 440)
    nearest = round(midi)
    cents = (midi - nearest) * 100
    note = f"{NOTE_NAMES[nearest % 12]}{nearest // 12 - 1}"
    return result(T["tuner_done"].format(hz=hz, note=note, cents=cents))


HANDLERS = {"ocr": cmd_ocr, "doc": cmd_doc, "imgproc": cmd_imgproc,
            "tidy": cmd_tidy, "drums": cmd_drums,
            "metronome": cmd_metronome, "chorus": cmd_chorus,
            "radio": cmd_radio, "voicechg": cmd_voicechg,
            "audioedit": cmd_audioedit, "tuner": cmd_tuner}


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
    if a.sub == "selfcheck":
        checks = {"ffmpeg": bool(shutil.which("ffmpeg")),
                  "tesseract": bool(shutil.which("tesseract")),
                  "libreoffice": bool(shutil.which("soffice")
                                      or shutil.which("libreoffice")),
                  "pdftotext": bool(shutil.which("pdftotext")),
                  "pdfunite": bool(shutil.which("pdfunite")),
                  "pdfseparate": bool(shutil.which("pdfseparate"))}
        try:
            import PIL  # noqa
            checks["pillow"] = True
        except Exception:
            checks["pillow"] = False
        for mod in ("docx", "openpyxl"):
            try:
                __import__(mod)
                checks[mod] = True
            except Exception:
                checks[mod] = False
        print(json.dumps({"ok": all(checks.values()), "checks": checks},
                         ensure_ascii=False))
        return
    if a.sub == "process":
        # 本地直测: process --arg 'ocr /path/a.png' / 'doc pdf /path/a.docx'
        #           process --arg 'drums 120 pop' / 'tuner /path/a.wav'
        parts = a.arg.strip().split()
        sub = parts[0] if parts else ""
        ctx = {"platform": "qq", "group_key": "test", "uid": "test",
               "name": "测试", "menu_lang": "zh", "rule_break": True}
        os.environ["LIGHT_MEDIA_NO_SPAWN"] = "1"
        if sub in ("ocr", "imgproc", "tuner", "voicechg", "audioedit",
                   "tidy", "doc"):
            paths = [x for x in parts[1:] if os.path.isfile(x)]
            rest = " ".join(x for x in parts[1:] if not os.path.isfile(x))
            ctx["attachments"] = [{"path": p,
                                   "filename": os.path.basename(p)}
                                  for p in paths]
            if sub not in HANDLERS:
                print(json.dumps({"ok": False, "error": "unknown"},
                                 ensure_ascii=False))
                return
            r = HANDLERS[sub](ctx, rest)
            # 异步类直测: 同步跑 job
            if r.get("light_job"):
                job = json.load(open(os.path.join(
                    JOBS_DIR, f"{r['light_job']}.json"), encoding="utf-8"))
                text, path = process_job(job)
                r = {"ok": True, "text": text, "audio_path": path,
                     "size": os.path.getsize(path)}
            print(json.dumps(r, ensure_ascii=False))
            return
        if sub in ("drums", "metronome", "chorus", "radio"):
            r = HANDLERS[sub](ctx, " ".join(parts[1:]))
            if r.get("light_job"):
                job = json.load(open(os.path.join(
                    JOBS_DIR, f"{r['light_job']}.json"), encoding="utf-8"))
                text, path = process_job(job)
                r = {"ok": True, "text": text, "audio_path": path,
                     "size": os.path.getsize(path)}
            print(json.dumps(r, ensure_ascii=False))
            return
        print(json.dumps({"ok": False, "error": "unknown sub"},
                         ensure_ascii=False))
        return
    if a.sub in HANDLERS:
        ctx = json.loads(a.ctx)
        try:
            print(json.dumps(HANDLERS[a.sub](ctx, a.arg),
                             ensure_ascii=False))
        except Exception as e:
            print(json.dumps({"ok": True,
                              "text": TEXTS[lang_of(ctx)]["fail"]},
                             ensure_ascii=False))
            print(f"light_media {a.sub} error: {type(e).__name__} {e}",
                  file=sys.stderr)
        return
    print(json.dumps({"ok": False, "error": "unknown sub"},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
