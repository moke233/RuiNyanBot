#!/usr/bin/env python3
"""本地轻量清单第四批+剩余项·文字/工具线 (2026-12-22)。

/小工具 密码|哈希|时间戳|进制|颜色|UUID|JSON|去重|字数|正则
/单位换算 1公里 | 100美元 | 计算 1+2*3 (汇率离线表, 非实时)
/图表 柱状 苹果3 香蕉5 (折线/柱状/饼图, 也可带 csv/xlsx 附件)
/二维码识别 带图 (纯 Python 解码, 正面清晰图; 生成走 /二维码)
/条码 内容 (Code128 条码图)
/对联 [上联] /打油诗 [主题] (藏头诗走已有 /藏头诗)
/随机生成 名字|设定|剧情|网名|队名
/文字冒险 开局|选 <n>|状态|结束 (本地状态机, 多结局)
/背单词 [日语|英语] [今日|随机|导出 20] (Anki .apkg + tsv)
/猜歌听音 由 dispatch 转入: 听音开局|听音猜 <歌名>|听音提示|听音结束
  (旋律合成在 light_media 异步队列, 本文件管题库与判定状态)

纯本地: 标准库 + Pillow(图表/条码)。秒回不进 AI 队列;
纯本地/非智能体模式可直接用。只认桥接已下载的附件路径。
"""
import argparse, base64, colorsys, csv, fcntl, hashlib, io, json, math
import os, random, re, secrets, sqlite3, string, sys, time, uuid, zipfile
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root
_CORE_DIR = os.path.dirname(os.path.abspath(__file__))
if _CORE_DIR not in sys.path:
    sys.path.insert(0, _CORE_DIR)  # 兄弟脚本同在 core/
DATA = os.environ.get("QQ_DATA_DIR") or os.path.join(BASE, "data")
STATE_PATH = os.environ.get("LIGHT_TOOLS_STATE_PATH") or os.path.join(
    DATA, "light_tools_state.json")
ARCHIVE_DIR = os.environ.get("LIGHT_TOOLS_ARCHIVE_DIR") or os.path.join(
    DATA, "light_tools_archive")
TZ = ZoneInfo("Asia/Shanghai")
FONT_CANDIDATES = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]
HELP_WORDS = ("", "帮助", "說明", "说明", "help", "ヘルプ", "菜单", "選單",
              "列表", "list")

TEXTS = {
    "zh": {
        "usage_tools": ("🧰 小工具（直接回子指令就行，10分钟内有效）\n"
                        "· 密码 16（生成强密码）· 哈希 文本（md5/sha256）\n"
                        "· 时间戳 1735689600 或 时间戳 现在\n"
                        "· 进制 255 / 进制 0xff · 颜色 #ff8800\n"
                        "· UUID · JSON {\"a\":1} · 去重 文本（按行/空格）\n"
                        "· 字数 文本 · 正则 \\d+ 文本123"),
        "usage_unit": ("📐 单位换算（直接回就行，10分钟内有效）\n"
                       "· 1公里 / 100磅 / 36.5摄氏度 / 2GB / 60英里每小时\n"
                       "· 100美元 / 10000日元（汇率离线表，非实时，仅供参考）\n"
                       "· 计算 1+2*3（计算器）"),
        "usage_chart": ("📊 数据图表（直接回数据就行，10分钟内有效）\n"
                        "· 柱状 苹果3 香蕉5 橙子2（折线/柱状/饼图）\n"
                        "· 也可以带 csv/xlsx 文件发 /图表 柱状"),
        "usage_qrdec": "把二维码图片发我就行（10分钟内有效），我识别内容。正面清晰的图效果最好，斜拍/模糊可能认不出。",
        "usage_barcode": "想生成什么条码？直接回内容就行（10分钟内有效），比如一串数字或英文。",
        "usage_couplet": "🧧 对联：/对联 直接来一副；给上联我对下联，比如 /对联 春风送暖入屠苏",
        "usage_doggerel": "🐶 打油诗：/打油诗 主题，比如 /打油诗 上班；不带主题随机来一首。",
        "usage_random": ("🎲 随机生成（直接回类型就行，10分钟内有效）\n"
                         "· 名字 / 网名 / 队名 / 设定 / 剧情 / 全部"),
        "usage_adv": "🗺️ 文字冒险：/文字冒险 开局 开始，/文字冒险 选 1 做选择，状态/结束 随时查。",
        "usage_vocab": ("📚 背单词（直接回就行，10分钟内有效）\n"
                        "· 日语 / 英语（随机一张卡）· 日语 今日（今日5词）\n"
                        "· 导出 日语 20（Anki卡包.apkg+tsv文件）"),
        "fail": "这个没做成，稍后再试。",
        "need_image": "没拿到图。把二维码图片发我就行（10分钟内有效）。",
        "qr_fail": "这张图里没认出二维码（斜拍/模糊/遮挡都可能）。换一张正面清晰的试试。",
        "chart_done": "📊 {kind}好了（{n}个数据）",
        "barcode_done": "🏷️ 条码好了：{text}",
        "vocab_export_done": "📚 {lang}单词卡包好了（{n}张，.apkg导入Anki，tsv也能导入）",
    },
    "zh-tw": {
        "usage_tools": ("🧰 小工具（直接回子指令就行，10分鐘內有效）\n"
                        "· 密碼 16（生成強密碼）· 雜湊 文本（md5/sha256）\n"
                        "· 時間戳 1735689600 或 時間戳 現在\n"
                        "· 進制 255 / 進制 0xff · 顏色 #ff8800\n"
                        "· UUID · JSON {\"a\":1} · 去重 文本（按行/空格）\n"
                        "· 字數 文本 · 正則 \\d+ 文本123"),
        "usage_unit": ("📐 單位換算（直接回就行，10分鐘內有效）\n"
                       "· 1公里 / 100磅 / 36.5攝氏度 / 2GB / 60英里每小時\n"
                       "· 100美元 / 10000日圓（匯率離線表，非即時，僅供參考）\n"
                       "· 計算 1+2*3（計算器）"),
        "usage_chart": ("📊 資料圖表（直接回資料就行，10分鐘內有效）\n"
                        "· 柱狀 蘋果3 香蕉5 柳橙2（折線/柱狀/圓餅圖）\n"
                        "· 也可以帶 csv/xlsx 檔案發 /圖表 柱狀"),
        "usage_qrdec": "把二維碼圖片發我就行（10分鐘內有效），我識別內容。正面清晰的圖效果最好，斜拍/模糊可能認不出。",
        "usage_barcode": "想生成什麼條碼？直接回內容就行（10分鐘內有效），比如一串數字或英文。",
        "usage_couplet": "🧧 對聯：/對聯 直接來一副；給上聯我對下聯，比如 /對聯 春風送暖入屠蘇",
        "usage_doggerel": "🐶 打油詩：/打油詩 主題，比如 /打油詩 上班；不帶主題隨機來一首。",
        "usage_random": ("🎲 隨機生成（直接回類型就行，10分鐘內有效）\n"
                         "· 名字 / 網名 / 隊名 / 設定 / 劇情 / 全部"),
        "usage_adv": "🗺️ 文字冒險：/文字冒險 開局 開始，/文字冒險 選 1 做選擇，狀態/結束 隨時查。",
        "usage_vocab": ("📚 背單詞（直接回就行，10分鐘內有效）\n"
                        "· 日語 / 英語（隨機一張卡）· 日語 今日（今日5詞）\n"
                        "· 匯出 日語 20（Anki卡包.apkg+tsv檔案）"),
        "fail": "這個沒做成，稍後再試。",
        "need_image": "沒拿到圖。把二維碼圖片發我就行（10分鐘內有效）。",
        "qr_fail": "這張圖裡沒認出二維碼（斜拍/模糊/遮擋都可能）。換一張正面清晰的試試。",
        "chart_done": "📊 {kind}好了（{n}個資料）",
        "barcode_done": "🏷️ 條碼好了：{text}",
        "vocab_export_done": "📚 {lang}單詞卡包好了（{n}張，.apkg匯入Anki，tsv也能匯入）",
    },
    "ja": {
        "usage_tools": ("🧰 小道具（サブコマンドをそのまま送ってね、10分以内有効）\n"
                        "· パスワード 16 · ハッシュ 文字列（md5/sha256）\n"
                        "· タイムスタンプ 1735689600 / タイムスタンプ 現在\n"
                        "· 進数 255 / 進数 0xff · 色 #ff8800\n"
                        "· UUID · JSON {\"a\":1} · 重複削除 文字列\n"
                        "· 文字数 文字列 · 正規表現 \\d+ abc123"),
        "usage_unit": ("📐 単位換算（そのまま送ってね、10分以内有効）\n"
                       "· 1km / 100ポンド / 36.5度 / 2GB\n"
                       "· 100ドル / 10000円（為替はオフライン表、参考値）\n"
                       "· 計算 1+2*3"),
        "usage_chart": ("📊 グラフ（データをそのまま送ってね、10分以内有効）\n"
                        "· 棒グラフ りんご3 バナナ5 みかん2（折れ線/棒/円）\n"
                        "· csv/xlsx ファイル付きで /グラフ 棒グラフ もOK"),
        "usage_qrdec": "QRコードの画像を送ってね（10分以内有効）、内容を読み取るよ。正面で鮮明な画像が一番確実。",
        "usage_barcode": "バーコードの内容を送ってね（10分以内有効）、数字や英字でOK。",
        "usage_couplet": "🧧 対聯：/対聯 で一組出すよ。上聯をくれたら下聯を付ける（例：/対聯 春风送暖入屠苏）",
        "usage_doggerel": "🐶 打油詩：/打油詩 テーマ（例：/打油詩 仕事）、テーマなしでランダム。",
        "usage_random": ("🎲 ランダム生成（種類を送ってね、10分以内有効）\n"
                         "· 名前 / ネット名 / チーム名 / 設定 / あらすじ / 全部"),
        "usage_adv": "🗺️ テキストアドベンチャー：/文字冒険 開始 でスタート、/文字冒険 選ぶ 1 で選択、状態/終了 も可。",
        "usage_vocab": ("📚 単語カード（そのまま送ってね、10分以内有効）\n"
                        "· 日本語 / 英語（ランダム1枚）· 日本語 今日（今日の5語）\n"
                        "· 書き出し 日本語 20（Anki .apkg + tsv）"),
        "fail": "できなかった、少し待ってまた試してね。",
        "need_image": "画像が届いてないよ。QRコードの画像を送ってね（10分以内有効）。",
        "qr_fail": "この画像からQRコードを読み取れなかった。正面で鮮明な画像で試してね。",
        "chart_done": "📊 {kind}できた（データ{n}件）",
        "barcode_done": "🏷️ バーコードできた：{text}",
        "vocab_export_done": "📚 {lang}単語カードできた（{n}枚、.apkgはAnkiへ、tsvも可）",
    },
    "en": {
        "usage_tools": ("🧰 Small tools (just reply with a subcommand, valid 10 min)\n"
                        "· password 16 · hash <text> (md5/sha256)\n"
                        "· timestamp 1735689600 / timestamp now\n"
                        "· radix 255 / radix 0xff · color #ff8800\n"
                        "· uuid · json {\"a\":1} · dedup <text>\n"
                        "· count <text> · regex \\d+ abc123"),
        "usage_unit": ("📐 Unit converter (just reply, valid 10 min)\n"
                       "· 1km / 100lb / 36.5C / 2GB / 60mph\n"
                       "· 100USD / 10000JPY (offline rates, reference only)\n"
                       "· calc 1+2*3"),
        "usage_chart": ("📊 Chart (just reply with data, valid 10 min)\n"
                        "· bar apple3 banana5 orange2 (line/bar/pie)\n"
                        "· or attach a csv/xlsx and send /chart bar"),
        "usage_qrdec": "Send me the QR code image (valid 10 min) and I'll decode it. A straight, sharp image works best.",
        "usage_barcode": "What should the barcode say? Just reply with the content (valid 10 min).",
        "usage_couplet": "🧧 Couplet: /couplet for a pair, or give the first line and I'll match it.",
        "usage_doggerel": "🐶 Doggerel: /doggerel <topic>, e.g. /doggerel work; no topic = random.",
        "usage_random": ("🎲 Random generator (just reply with a type, valid 10 min)\n"
                         "· name / nickname / team / setting / plot / all"),
        "usage_adv": "🗺️ Text adventure: /text-adventure start, /text-adventure choose 1, status/end anytime.",
        "usage_vocab": ("📚 Vocab cards (just reply, valid 10 min)\n"
                        "· japanese / english (random card) · japanese today (5 words)\n"
                        "· export japanese 20 (Anki .apkg + tsv)"),
        "fail": "That didn't work out — try again later.",
        "need_image": "No image yet. Send the QR code image (valid 10 min).",
        "qr_fail": "Couldn't decode a QR code from that image. Try a straight, sharp one.",
        "chart_done": "📊 {kind} ready ({n} data points)",
        "barcode_done": "🏷️ Barcode ready: {text}",
        "vocab_export_done": "📚 {lang} vocab deck ready ({n} cards, .apkg for Anki, tsv too)",
    },
}
CMD_OF = {"tools": "小工具", "unit": "单位换算", "chart": "图表",
          "qrdec": "二维码识别", "barcode": "条码", "couplet": "对联",
          "doggerel": "打油诗", "random": "随机生成", "adventure": "文字冒险",
          "vocab": "背单词", "songguess": "猜歌"}


def lang_of(ctx):
    try:
        import sing
        lang = sing.lang_of(ctx)
    except Exception:
        lang = ctx.get("trigger_lang") or ctx.get("menu_lang") or "zh"
    return lang if lang in TEXTS else "zh"


def get_font(size, bold=True):
    from PIL import ImageFont
    for p in FONT_CANDIDATES:
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                continue
    return ImageFont.load_default()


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


def _scope(ctx):
    return f"{ctx.get('platform')}:{ctx.get('group_key')}"


def save_out(data_bytes, name):
    os.makedirs(ARCHIVE_DIR, exist_ok=True)
    path = os.path.join(ARCHIVE_DIR, name)
    with open(path, "wb") as f:
        f.write(data_bytes)
    os.chmod(path, 0o600)
    # 滚动保留最近 200 个成品
    try:
        files = sorted((os.path.join(ARCHIVE_DIR, x)
                        for x in os.listdir(ARCHIVE_DIR)),
                       key=os.path.getmtime)
        for p in files[:-200]:
            os.remove(p)
    except Exception:
        pass
    return path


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


def pick_attachments(ctx):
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
        if p not in seen:
            seen.add(p)
            uniq.append((p, n))
    return uniq


# ---------------- 小工具集 ----------------
def _sub_split(arg, words):
    """arg 首词命中子指令别名表则拆 (key, rest), 否则 (None, arg)。"""
    a = (arg or "").strip()
    low = a.lower()
    best = None
    for key, aliases in words.items():
        for al in aliases:
            if low == al.lower() or low.startswith(al.lower() + " ") \
                    or low.startswith(al.lower() + ":") \
                    or low.startswith(al.lower() + "："):
                if best is None or len(al) > len(best[1]):
                    best = (key, al)
    if not best:
        return None, a
    rest = a[len(best[1]):].strip(" :：")
    return best[0], rest


TOOL_WORDS = {
    "password": ["密码", "密碼", "パスワード", "password", "passwd", "pwd"],
    "hash": ["哈希", "雜湊", "ハッシュ", "hash", "md5", "sha256", "sha1"],
    "timestamp": ["时间戳", "時間戳", "タイムスタンプ", "timestamp", "ts"],
    "radix": ["进制", "進制", "進数", "radix", "base"],
    "color": ["颜色", "顏色", "色", "color", "colour"],
    "uuid": ["uuid", "guid"],
    "json": ["json"],
    "dedup": ["去重", "重複削除", "dedup", "dedupe"],
    "count": ["字数", "字數", "文字数", "count", "wc"],
    "regex": ["正则", "正則", "正規表現", "regex", "regexp"],
}


def cmd_tools(ctx, arg):
    lang, T = lang_of(ctx), TEXTS[lang_of(ctx)]
    if (arg or "").strip().lower() in HELP_WORDS:
        return result(T["usage_tools"], prompt_cmd=CMD_OF["tools"])
    key, rest = _sub_split(arg, TOOL_WORDS)
    if not key:
        return result(T["usage_tools"], prompt_cmd=CMD_OF["tools"])
    try:
        if key == "password":
            n = 16
            m = re.search(r"\d+", rest)
            if m:
                n = max(6, min(64, int(m.group())))
            alphabet = string.ascii_letters + string.digits + "!@#$%^&*"
            while True:
                pw = "".join(secrets.choice(alphabet) for _ in range(n))
                if (any(c.islower() for c in pw) and any(c.isupper() for c in pw)
                        and any(c.isdigit() for c in pw)):
                    break
            return result(f"🔐 {pw}\n（{n}位，本地随机生成；别发群里给别人看哦）"
                          if lang.startswith("zh") else f"🔐 {pw}")
        if key == "hash":
            if not rest:
                return result("哈希什么文本？比如 /小工具 哈希 hello",
                              prompt_cmd=CMD_OF["tools"])
            b = rest.encode()
            return result("🔑 哈希\nmd5: %s\nsha1: %s\nsha256: %s" % (
                hashlib.md5(b).hexdigest(), hashlib.sha1(b).hexdigest(),
                hashlib.sha256(b).hexdigest()))
        if key == "timestamp":
            now = int(time.time())
            if not rest or rest in ("现在", "現在", "現在時刻", "now"):
                dt = datetime.fromtimestamp(now, TZ)
                return result(f"🕐 现在时间戳 {now}\n{dt:%Y-%m-%d %H:%M:%S} (UTC+8)\n"
                              f"毫秒 {now * 1000}")
            if re.fullmatch(r"\d{9,13}", rest):
                v = int(rest)
                sec = v / 1000 if len(rest) > 10 else v
                dt = datetime.fromtimestamp(sec, TZ)
                utc = datetime.fromtimestamp(sec, ZoneInfo("UTC"))
                return result(f"🕐 {rest} =\n{dt:%Y-%m-%d %H:%M:%S} (UTC+8)\n"
                              f"{utc:%Y-%m-%d %H:%M:%S} UTC")
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d",
                        "%Y/%m/%d %H:%M:%S", "%Y/%m/%d"):
                try:
                    dt = datetime.strptime(rest, fmt).replace(tzinfo=TZ)
                    return result(f"🕐 {rest} (UTC+8) =\n时间戳 {int(dt.timestamp())}\n"
                                  f"毫秒 {int(dt.timestamp() * 1000)}")
                except ValueError:
                    continue
            return result("时间戳格式没认出来。给秒/毫秒数字，或 2026-12-22 20:00 这种。",
                          prompt_cmd=CMD_OF["tools"])
        if key == "radix":
            if not rest:
                return result("进制转换给个数字，比如 /小工具 进制 255 或 进制 0xff",
                              prompt_cmd=CMD_OF["tools"])
            s = rest.strip().lower().replace("_", "")
            try:
                if s.startswith("0x"):
                    v = int(s, 16)
                elif s.startswith("0b"):
                    v = int(s, 2)
                elif s.startswith("0o"):
                    v = int(s, 8)
                elif re.fullmatch(r"[0-9a-f]+h", s):
                    v = int(s[:-1], 16)
                else:
                    v = int(s, 10)
            except ValueError:
                return result(f"「{rest}」不是认得的数字（十进制/0x/0b/0o）。",
                              prompt_cmd=CMD_OF["tools"])
            return result(f"🔢 {v}\n二进制 0b{v:b}\n八进制 0o{v:o}\n"
                          f"十六进制 0x{v:x}（大写 0X{v:X}）")
        if key == "color":
            if not rest:
                return result("颜色给 #ff8800 或 rgb(255,136,0) 或 hsl(32,100%,50%)",
                              prompt_cmd=CMD_OF["tools"])
            rgb = None
            m = re.fullmatch(r"#?([0-9a-fA-F]{6})", rest.strip())
            m3 = re.fullmatch(r"#?([0-9a-fA-F]{3})", rest.strip())
            mrgb = re.fullmatch(r"rgb\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)",
                                rest.strip(), re.I)
            mhsl = re.fullmatch(
                r"hsl\(\s*(\d+(?:\.\d+)?)\s*,\s*(\d+(?:\.\d+)?)%\s*,"
                r"\s*(\d+(?:\.\d+)?)%\s*\)", rest.strip(), re.I)
            if m:
                h = m.group(1)
                rgb = tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))
            elif m3:
                rgb = tuple(int(c * 2, 16) for c in m3.group(1))
            elif mrgb:
                rgb = tuple(min(255, int(x)) for x in mrgb.groups())
            elif mhsl:
                hh, ss, ll = (float(x) for x in mhsl.groups())
                r, g, b = colorsys.hls_to_rgb(hh / 360, ll / 100, ss / 100)
                rgb = (round(r * 255), round(g * 255), round(b * 255))
            if not rgb:
                return result("颜色格式没认出来。给 #ff8800 / rgb(255,136,0) / hsl(32,100%,50%)",
                              prompt_cmd=CMD_OF["tools"])
            r, g, b = rgb
            hh, ll, ss = colorsys.rgb_to_hls(r / 255, g / 255, b / 255)
            # 出一张色卡图
            try:
                from PIL import Image, ImageDraw
                img = Image.new("RGB", (480, 300), rgb)
                d = ImageDraw.Draw(img)
                lum = 0.299 * r + 0.587 * g + 0.114 * b
                fg = (0, 0, 0) if lum > 150 else (255, 255, 255)
                d.text((24, 220), f"#{r:02X}{g:02X}{b:02X}",
                       font=get_font(44), fill=fg)
                buf = io.BytesIO()
                img.save(buf, "PNG")
                path = save_out(buf.getvalue(),
                                f"color_{r:02x}{g:02x}{b:02x}.png")
            except Exception:
                path = None
            return result(
                f"🎨 #{r:02X}{g:02X}{b:02X}\nrgb({r}, {g}, {b})\n"
                f"hsl({hh * 360:.0f}, {ss * 100:.0f}%, {ll * 100:.0f}%)",
                image_path=path)
        if key == "uuid":
            n = 1
            m = re.search(r"\d+", rest)
            if m:
                n = max(1, min(10, int(m.group())))
            return result("🆔\n" + "\n".join(str(uuid.uuid4())
                                             for _ in range(n)))
        if key == "json":
            if not rest:
                return result('JSON 给内容，比如 /小工具 JSON {"a":1}',
                              prompt_cmd=CMD_OF["tools"])
            try:
                obj = json.loads(rest)
            except Exception as e:
                return result(f"JSON 解析失败：{e}", prompt_cmd=CMD_OF["tools"])
            pretty = json.dumps(obj, ensure_ascii=False, indent=2)
            if len(pretty) > 3500:
                path = save_out(pretty.encode(), "formatted.json")
                return result(f"🧾 JSON 格式化好了（{len(pretty)}字，文件发你）",
                              file_path=path)
            return result(f"🧾\n```json\n{pretty}\n```")
        if key == "dedup":
            if not rest:
                return result("去重给文本，按行或空格分隔都行。",
                              prompt_cmd=CMD_OF["tools"])
            if "\n" in rest:
                items = [x.strip() for x in rest.splitlines() if x.strip()]
                sep = "\n"
            else:
                items = re.split(r"[\s,，、;；]+", rest.strip())
                items = [x for x in items if x]
                sep = " "
            seen, uniq = set(), []
            for x in items:
                if x not in seen:
                    seen.add(x)
                    uniq.append(x)
            return result(f"🧹 去重 {len(items)} → {len(uniq)}\n"
                          + sep.join(uniq)[:3500])
        if key == "count":
            if not rest:
                return result("字数给文本，比如 /小工具 字数 今天也要加油",
                              prompt_cmd=CMD_OF["tools"])
            cjk = len(re.findall(r"[一-鿿぀-ヿ]", rest))
            words = len(re.findall(r"[A-Za-z]+(?:'[A-Za-z]+)?", rest))
            lines = rest.count("\n") + 1
            return result(f"🔢 总字符 {len(rest)}（不含空格 "
                          f"{len(re.sub(r' ', '', rest))}）\n汉字/假名 {cjk} · "
                          f"英文词 {words} · 行 {lines}")
        if key == "regex":
            parts = rest.split(None, 1)
            if len(parts) < 2:
                return result("正则用法：/小工具 正则 \\d+ abc123def456",
                              prompt_cmd=CMD_OF["tools"])
            pat, text = parts
            try:
                ms = list(re.finditer(pat, text))
            except re.error as e:
                return result(f"正则写错了：{e}", prompt_cmd=CMD_OF["tools"])
            if not ms:
                return result(f"🔍 /{pat}/ 在文本里没匹配到。")
            lines = [f"🔍 /{pat}/ 匹配 {len(ms)} 处："]
            for mm in ms[:20]:
                lines.append(f"· [{mm.start()}:{mm.end()}] {mm.group(0)!r}"
                             + (f" 分组={mm.groups()}" if mm.groups() else ""))
            return result("\n".join(lines))
    except Exception:
        return result(T["fail"])
    return result(T["usage_tools"], prompt_cmd=CMD_OF["tools"])


# ---------------- 单位换算 + 计算器 ----------------
# 汇率离线参考表 (2026-12 整理, 非实时): 1 单位外币 = X 人民币
FX_RATES = {"USD": 7.18, "EUR": 7.72, "JPY": 0.0465, "GBP": 9.12,
            "HKD": 0.92, "TWD": 0.221, "KRW": 0.0051, "AUD": 4.66,
            "CAD": 5.12, "CHF": 8.05, "SGD": 5.34, "THB": 0.208}
FX_NAMES = {"美元": "USD", "美金": "USD", "欧元": "EUR", "日元": "JPY",
            "日圆": "JPY", "英镑": "GBP", "港币": "HKD", "港元": "HKD",
            "台币": "TWD", "新台币": "TWD", "韩元": "KRW", "韩币": "KRW",
            "澳元": "AUD", "加元": "CAD", "瑞郎": "CHF", "新加坡元": "SGD",
            "泰铢": "THB", "人民币": "CNY", "元": "CNY", "块钱": "CNY",
            "ドル": "USD", "ユーロ": "EUR", "円": "JPY", "ポンド": "GBP",
            "usd": "USD", "eur": "EUR", "jpy": "JPY", "gbp": "GBP",
            "hkd": "HKD", "twd": "TWD", "krw": "KRW", "aud": "AUD",
            "cad": "CAD", "chf": "CHF", "sgd": "SGD", "thb": "THB",
            "cny": "CNY", "rmb": "CNY", "$": "USD", "¥": "JPY"}
# 单位表: 类别 -> {别名: (基准倍率, 显示名)} 基准: 米/千克/平方米/升/米每秒/字节/秒
UNIT_TABLE = {
    "length": {"毫米": (0.001, "毫米"), "mm": (0.001, "mm"),
               "厘米": (0.01, "厘米"), "cm": (0.01, "cm"),
               "分米": (0.1, "分米"), "米": (1, "米"), "m": (1, "m"),
               "公里": (1000, "公里"), "千米": (1000, "千米"),
               "km": (1000, "km"), "英寸": (0.0254, "英寸"),
               "inch": (0.0254, "inch"), "in": (0.0254, "in"),
               "英尺": (0.3048, "英尺"), "ft": (0.3048, "ft"),
               "码": (0.9144, "码"), "yard": (0.9144, "yard"),
               "英里": (1609.344, "英里"), "mile": (1609.344, "mile"),
               "mi": (1609.344, "mi"), "海里": (1852, "海里"),
               "里": (500, "里"), "丈": (10 / 3, "丈"), "尺": (1 / 3, "尺"),
               "寸": (1 / 30, "寸"), "km/h": None},
    "mass": {"毫克": (1e-6, "毫克"), "mg": (1e-6, "mg"),
             "克": (0.001, "克"), "g": (0.001, "g"),
             "千克": (1, "千克"), "公斤": (1, "公斤"), "kg": (1, "kg"),
             "吨": (1000, "吨"), "t": (1000, "t"),
             "磅": (0.45359237, "磅"), "lb": (0.45359237, "lb"),
             "lbs": (0.45359237, "lb"), "ポンド": (0.45359237, "ポンド"),
             "盎司": (0.0283495, "盎司"), "oz": (0.0283495, "oz"),
             "斤": (0.5, "斤"), "两": (0.05, "两")},
    "area": {"平方米": (1, "平方米"), "㎡": (1, "㎡"), "m2": (1, "m²"),
             "平方公里": (1e6, "平方公里"), "km2": (1e6, "km²"),
             "公顷": (10000, "公顷"), "亩": (2000 / 3, "亩"),
             "平方英尺": (0.092903, "平方英尺"), "坪": (3.30579, "坪")},
    "volume": {"毫升": (0.001, "毫升"), "ml": (0.001, "mL"),
               "升": (1, "升"), "l": (1, "L"), "立方米": (1000, "立方米"),
               "加仑": (3.78541, "加仑"), "gal": (3.78541, "gal")},
    "speed": {"米每秒": (1, "米/秒"), "m/s": (1, "m/s"),
              "公里每小时": (1000 / 3600, "公里/小时"),
              "km/h": (1000 / 3600, "km/h"), "kmh": (1000 / 3600, "km/h"),
              "英里每小时": (0.44704, "英里/小时"), "mph": (0.44704, "mph"),
              "节": (0.514444, "节")},
    "data": {"b": (1, "B"), "kb": (1024, "KB"), "mb": (1024 ** 2, "MB"),
             "gb": (1024 ** 3, "GB"), "tb": (1024 ** 4, "TB"),
             "字节": (1, "字节")},
    "time": {"毫秒": (0.001, "毫秒"), "ms": (0.001, "ms"),
             "秒": (1, "秒"), "s": (1, "s"), "分钟": (60, "分钟"),
             "分": (60, "分钟"), "min": (60, "min"),
             "小时": (3600, "小时"), "h": (3600, "h"),
             "天": (86400, "天"), "日": (86400, "天")},
}
UNIT_TABLE["length"].pop("km/h", None)
UNIT_SHOW = {  # 换算结果展示的常用单位 (类别 -> 别名列表)
    "length": ["毫米", "厘米", "米", "公里", "英寸", "英尺", "英里"],
    "mass": ["克", "千克", "斤", "磅", "吨"],
    "area": ["平方米", "亩", "公顷", "平方公里"],
    "volume": ["毫升", "升", "立方米", "加仑"],
    "speed": ["米每秒", "公里每小时", "英里每小时"],
    "data": ["kb", "mb", "gb", "tb"],
    "time": ["秒", "分钟", "小时", "天"],
}


def _fmt_num(v):
    if v == 0:
        return "0"
    if abs(v) >= 1e12 or abs(v) < 1e-4:
        return f"{v:.4g}"
    s = f"{v:.6f}".rstrip("0").rstrip(".")
    return s


def _safe_calc(expr):
    """安全计算器: 只认数字与 + - * / % ^ ( ) . 和 pi/e/sqrt。"""
    e = expr.replace("×", "*").replace("÷", "/").replace("＾", "^") \
            .replace("（", "(").replace("）", ")").replace(",", "")
    if not re.fullmatch(r"[0-9+\-*/%^().\s a-zA-Z]+", e):
        raise ValueError("bad chars")
    e = re.sub(r"\bpi\b", str(math.pi), e, flags=re.I)
    e = re.sub(r"\be\b", str(math.e), e)
    e = e.replace("^", "**")
    # sqrt(x) -> (x)**0.5 的简单替换 (只认一层括号内无嵌套的常见写法)
    e = re.sub(r"sqrt\s*\(([^()]*)\)", r"((\1)**0.5)", e, flags=re.I)
    if re.search(r"[A-Za-z]", e):
        raise ValueError("bad name")
    if "**" in e and re.search(r"\*\*\s*-?\d{3,}", e):
        raise ValueError("exp too big")
    return eval(e, {"__builtins__": {}}, {})  # 已白名单过滤


def cmd_unit(ctx, arg):
    lang, T = lang_of(ctx), TEXTS[lang_of(ctx)]
    a = (arg or "").strip()
    if a.lower() in HELP_WORDS:
        return result(T["usage_unit"], prompt_cmd=CMD_OF["unit"])
    m = re.match(r"^(计算|計算|計算する|calc|calculator)\s*[:：]?\s*(.+)$",
                 a, re.I | re.S)
    if m:
        try:
            v = _safe_calc(m.group(2))
            return result(f"🧮 {m.group(2).strip()} = {_fmt_num(float(v))}")
        except Exception:
            return result("这个式子我算不了，只认 + - * / % ^ ( ) 和 pi/e/sqrt。",
                          prompt_cmd=CMD_OF["unit"])
    # 温度
    m = re.match(r"^(-?\d+(?:\.\d+)?)\s*(摄氏度|攝氏度|°c|c|度|华氏度|華氏度|°f|f|开尔文|k)$",
                 a, re.I)
    if m:
        v, u = float(m.group(1)), m.group(2).lower()
        if u in ("华氏度", "華氏度", "°f", "f"):
            c = (v - 32) * 5 / 9
        elif u in ("开尔文", "k"):
            c = v - 273.15
        else:
            c = v
        return result(f"🌡️ {_fmt_num(c)}°C = {_fmt_num(c * 9 / 5 + 32)}°F "
                      f"= {_fmt_num(c + 273.15)}K")
    # 货币
    m = re.match(r"^(\d+(?:\.\d+)?)\s*(\S+?)(?:\s*(?:换|換|兑|兌|to|->|→)\s*(\S+))?$",
                 a, re.I)
    if m and (m.group(2).lower() in FX_NAMES or m.group(2) in FX_NAMES):
        v = float(m.group(1))
        src = FX_NAMES.get(m.group(2)) or FX_NAMES[m.group(2).lower()]
        src_rate = 1.0 if src == "CNY" else FX_RATES[src]
        cny = v * src_rate
        dst_name = m.group(3)
        if dst_name and (dst_name in FX_NAMES
                         or dst_name.lower() in FX_NAMES):
            dst = FX_NAMES.get(dst_name) or FX_NAMES[dst_name.lower()]
            dst_rate = 1.0 if dst == "CNY" else FX_RATES[dst]
            return result(f"💱 {v:g} {src} ≈ {_fmt_num(cny / dst_rate)} {dst}\n"
                          "（汇率离线参考表，非实时，实际以银行/支付平台为准）")
        lines = [f"💱 {v:g} {src} ≈ {_fmt_num(cny)} 人民币"]
        for code in ("USD", "JPY", "EUR", "HKD"):
            if code != src:
                lines.append(f"≈ {_fmt_num(cny / FX_RATES[code])} {code}")
        lines.append("（汇率离线参考表，非实时）")
        return result("\n".join(lines))
    # 通用单位: 数值+单位 [换 目标单位]
    m = re.match(r"^(\d+(?:\.\d+)?)\s*([^\d\s]+?)(?:\s*(?:换|換|to|->|→)\s*(\S+))?$",
                 a)
    if m:
        v, unit, dst = float(m.group(1)), m.group(2), m.group(3)
        for cat, table in UNIT_TABLE.items():
            key = unit if unit in table else unit.lower()
            if key not in table:
                continue
            base = v * table[key][0]
            if dst:
                dkey = dst if dst in table else dst.lower()
                if dkey in table:
                    return result(f"📐 {v:g} {table[key][1]} = "
                                  f"{_fmt_num(base / table[dkey][0])} "
                                  f"{table[dkey][1]}")
                return result(f"「{dst}」和「{unit}」不是一类单位，换不了。",
                              prompt_cmd=CMD_OF["unit"])
            lines = [f"📐 {v:g} {table[key][1]} ="]
            for show in UNIT_SHOW[cat]:
                if show == key:
                    continue
                lines.append(f"· {_fmt_num(base / table[show][0])} "
                             f"{table[show][1]}")
            return result("\n".join(lines))
    # 纯算式兜底
    if re.fullmatch(r"[0-9+\-*/%^().\s]+", a) and re.search(r"[+\-*/%^]", a):
        try:
            return result(f"🧮 {a} = {_fmt_num(float(_safe_calc(a)))}")
        except Exception:
            pass
    return result(T["usage_unit"], prompt_cmd=CMD_OF["unit"])


# ---------------- 数据图表 ----------------
CHART_KINDS = {
    "bar": ["柱状", "柱狀", "柱状图", "棒グラフ", "棒", "bar"],
    "line": ["折线", "折線", "折线图", "折れ線", "line"],
    "pie": ["饼图", "餅圖", "饼", "円グラフ", "円", "pie"],
}
CHART_COLORS = [(66, 135, 245), (245, 124, 66), (66, 199, 120),
                (245, 66, 110), (155, 89, 245), (245, 197, 66),
                (66, 214, 245), (140, 160, 180), (120, 200, 90),
                (230, 110, 180)]


def parse_chart_data(text):
    """'苹果3 香蕉5' / '苹果:3,香蕉:5' / '3 5 2' -> [(label, value)]"""
    items = []
    for tok in re.split(r"[\s,，、;；]+", (text or "").strip()):
        if not tok:
            continue
        m = re.match(r"^(.+?)[:：=]?(-?\d+(?:\.\d+)?)$", tok)
        if not m:
            continue
        label = m.group(1).strip(" :：=") or f"#{len(items) + 1}"
        items.append((label, float(m.group(2))))
    return items[:30]


def chart_data_from_file(path, filename):
    ext = os.path.splitext(filename or path)[1].lower()
    rows = []
    if ext == ".csv" or ext == ".tsv":
        with open(path, encoding="utf-8-sig", errors="replace") as f:
            delim = "\t" if ext == ".tsv" else ","
            rows = list(csv.reader(f, delimiter=delim))
    elif ext in (".xlsx", ".xlsm"):
        import openpyxl
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        ws = wb.active
        rows = [[c for c in row] for row in ws.iter_rows(values_only=True)]
        wb.close()
    items = []
    for row in rows:
        if not row:
            continue
        label, val = None, None
        for c in row:
            num = None
            if isinstance(c, (int, float)):
                num = float(c)
            elif c is not None:
                try:
                    num = float(str(c).strip().replace(",", ""))
                except ValueError:
                    num = None
            if num is not None and val is None and label is not None:
                val = num
            elif c is not None and str(c).strip() and label is None:
                label = str(c).strip()
            elif num is not None and val is None:
                val = num
        if val is not None:
            items.append((label or f"#{len(items) + 1}", val))
    return items[:30]


def render_chart(kind, items, title=""):
    from PIL import Image, ImageDraw
    W, H = 1000, 640
    img = Image.new("RGB", (W, H), (255, 255, 255))
    d = ImageDraw.Draw(img)
    font_t = get_font(34)
    font = get_font(26)
    font_s = get_font(22)
    if title:
        d.text((40, 24), title[:30], font=font_t, fill=(40, 40, 40))
    top = 90 if title else 50
    labels = [x[0] for x in items]
    vals = [x[1] for x in items]
    if kind == "pie":
        total = sum(max(0, v) for v in vals) or 1
        cx, cy, r = 320, (H + top) // 2, 220
        start = -90
        for i, (label, v) in enumerate(items):
            sweep = 360 * max(0, v) / total
            d.pieslice([cx - r, cy - r, cx + r, cy + r], start,
                       start + sweep, fill=CHART_COLORS[i % len(CHART_COLORS)],
                       outline=(255, 255, 255), width=3)
            start += sweep
            ly = top + 20 + i * 40
            d.rectangle([620, ly, 648, ly + 28],
                        fill=CHART_COLORS[i % len(CHART_COLORS)])
            pct = max(0, v) / total * 100
            d.text((660, ly), f"{label} {_fmt_num(v)} ({pct:.1f}%)",
                   font=font, fill=(40, 40, 40))
    else:
        left, right, bottom = 90, W - 50, H - 90
        vmax = max(vals + [0])
        vmin = min(vals + [0])
        span = (vmax - vmin) or 1
        # 网格线 + y 轴刻度
        for i in range(6):
            yv = vmin + span * i / 5
            y = bottom - (bottom - top) * i / 5
            d.line([left, y, right, y], fill=(230, 230, 230))
            d.text((10, y - 13), _fmt_num(round(yv, 2)), font=font_s,
                   fill=(120, 120, 120))
        zero_y = bottom - (0 - vmin) / span * (bottom - top)
        d.line([left, zero_y, right, zero_y], fill=(160, 160, 160), width=2)
        n = len(items)
        slot = (right - left) / max(1, n)
        pts = []
        for i, (label, v) in enumerate(items):
            x = left + slot * (i + 0.5)
            y = bottom - (v - vmin) / span * (bottom - top)
            pts.append((x, y))
            if kind == "bar":
                bw = min(90, slot * 0.62)
                d.rectangle([x - bw / 2, min(y, zero_y), x + bw / 2,
                             max(y, zero_y)],
                            fill=CHART_COLORS[i % len(CHART_COLORS)])
            d.text((x, y - 36), _fmt_num(v), font=font_s,
                   fill=(40, 40, 40), anchor="ma")
            d.text((x, bottom + 12), label[:8], font=font,
                   fill=(40, 40, 40), anchor="ma")
        if kind == "line":
            if len(pts) > 1:
                d.line(pts, fill=CHART_COLORS[0], width=5, joint="curve")
            for x, y in pts:
                d.ellipse([x - 8, y - 8, x + 8, y + 8],
                          fill=CHART_COLORS[0], outline=(255, 255, 255),
                          width=3)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def cmd_chart(ctx, arg):
    lang, T = lang_of(ctx), TEXTS[lang_of(ctx)]
    a = (arg or "").strip()
    kind, rest = _sub_split(a, CHART_KINDS)
    kind = kind or "bar"
    title = ""
    m = re.search(r"(?:标题|標題|タイトル|title)[:：]\s*(\S+)", rest)
    if m:
        title = m.group(1)
        rest = rest.replace(m.group(0), "").strip()
    items = parse_chart_data(rest) if rest else []
    if not items:
        for path, name in pick_attachments(ctx):
            if os.path.splitext(name)[1].lower() in (".csv", ".tsv",
                                                      ".xlsx", ".xlsm"):
                try:
                    items = chart_data_from_file(path, name)
                    title = title or os.path.splitext(name)[0]
                except Exception:
                    items = []
                break
    if not items:
        if a.lower() in HELP_WORDS or not rest:
            return result(T["usage_chart"], prompt_cmd=CMD_OF["chart"])
        return result(T["usage_chart"], prompt_cmd=CMD_OF["chart"])
    if kind == "pie" and any(v < 0 for _, v in items):
        return result("饼图不能有负数，换柱状图吧：/图表 柱状 " + rest,
                      prompt_cmd=CMD_OF["chart"])
    try:
        png = render_chart(kind, items, title)
    except Exception:
        return result(T["fail"])
    path = save_out(png, f"chart_{kind}_{int(time.time())}.png")
    kind_name = {"bar": "柱状图", "line": "折线图", "pie": "饼图"}[kind]
    if lang == "ja":
        kind_name = {"bar": "棒グラフ", "line": "折れ線グラフ",
                     "pie": "円グラフ"}[kind]
    elif lang == "en":
        kind_name = {"bar": "Bar chart", "line": "Line chart",
                     "pie": "Pie chart"}[kind]
    return result(T["chart_done"].format(kind=kind_name, n=len(items)),
                  image_path=path, kind=kind, items=items)


# ---------------- 条码 EAN-13 / UPC-A ----------------
EAN_L = ["0001101", "0011001", "0010011", "0111101", "0100011",
         "0110001", "0101111", "0111011", "0110111", "0001011"]
EAN_G = ["0100111", "0110011", "0011011", "0100001", "0011101",
         "0111001", "0000101", "0010001", "0001001", "0010111"]
EAN_R = ["1110010", "1100110", "1101100", "1000010", "1011100",
         "1001110", "1010000", "1000100", "1001000", "1110100"]
EAN_PARITY = ["LLLLLL", "LLGLGG", "LLGGLG", "LLGGGL", "LGLLGG",
              "LGGLLG", "LGGGLL", "LGLGLG", "LGLGGL", "LGGLGL"]


def ean13_check(digits12):
    s = sum(int(d) * (1 if i % 2 == 0 else 3)
            for i, d in enumerate(digits12))
    return str((10 - s % 10) % 10)


def ean13_bits(digits13):
    first, left, right = digits13[0], digits13[1:7], digits13[7:]
    bits = "101"
    for d, p in zip(left, EAN_PARITY[int(first)]):
        bits += (EAN_L if p == "L" else EAN_G)[int(d)]
    bits += "01010"
    for d in right:
        bits += EAN_R[int(d)]
    return bits + "101"


def render_barcode(digits13):
    from PIL import Image, ImageDraw
    bits = ean13_bits(digits13)
    scale, quiet = 4, 12
    W = (len(bits) + quiet * 2) * scale
    H = 260
    img = Image.new("RGB", (W, H), (255, 255, 255))
    d = ImageDraw.Draw(img)
    for i, b in enumerate(bits):
        if b == "1":
            guard = i < 3 or 45 <= i < 50 or i >= len(bits) - 3
            x = (quiet + i) * scale
            d.rectangle([x, 20, x + scale - 1, 200 if guard else 185],
                        fill=(0, 0, 0))
    font = get_font(36)
    text = f"{digits13[0]} {digits13[1:7]} {digits13[7:]}"
    d.text((W // 2, 212), text, font=font, fill=(0, 0, 0), anchor="ma")
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def cmd_barcode(ctx, arg):
    lang, T = lang_of(ctx), TEXTS[lang_of(ctx)]
    a = re.sub(r"[\s-]", "", (arg or "").strip())
    if not a or a.lower() in HELP_WORDS:
        return result(T["usage_barcode"], prompt_cmd=CMD_OF["barcode"])
    if not a.isdigit() or len(a) not in (11, 12, 13):
        return result("条码目前做 EAN-13/UPC-A，要 11-13 位数字（12位自动算校验位）。"
                      "任意文本发 /二维码 内容。", prompt_cmd=CMD_OF["barcode"])
    if len(a) == 11:  # UPC-A 补校验 -> 转 EAN-13 前加 0
        a = "0" + a
    if len(a) == 12:
        a = a + ean13_check(a)
    elif ean13_check(a[:12]) != a[12]:
        return result(f"校验位对不上：前12位算出来校验位是 {ean13_check(a[:12])}，"
                      f"你给的是 {a[12]}。发前12位我帮你补。",
                      prompt_cmd=CMD_OF["barcode"])
    try:
        png = render_barcode(a)
    except Exception:
        return result(T["fail"])
    path = save_out(png, f"barcode_{a}.png")
    return result(T["barcode_done"].format(text=a), image_path=path)


# ---------------- 二维码识别 (纯 Python 解码 v1-10) ----------------
# 正面/旋转/缩放的清晰图可解; 强透视/模糊/遮挡可能失败, 如实回失败。
QR_BLOCKS = {  # version -> EC -> (ec_per_block, [(blocks, data_cw), ...])
    1: {"L": (7, [(1, 19)]), "M": (10, [(1, 16)]), "Q": (13, [(1, 13)]),
        "H": (17, [(1, 9)])},
    2: {"L": (10, [(1, 34)]), "M": (16, [(1, 28)]), "Q": (22, [(1, 22)]),
        "H": (28, [(1, 16)])},
    3: {"L": (15, [(1, 55)]), "M": (26, [(1, 44)]), "Q": (18, [(2, 17)]),
        "H": (22, [(2, 13)])},
    4: {"L": (20, [(1, 80)]), "M": (18, [(2, 32)]), "Q": (26, [(2, 24)]),
        "H": (16, [(4, 9)])},
    5: {"L": (26, [(1, 108)]), "M": (24, [(2, 43)]),
        "Q": (18, [(2, 15), (2, 16)]), "H": (22, [(2, 11), (2, 12)])},
    6: {"L": (18, [(2, 68)]), "M": (16, [(4, 27)]), "Q": (24, [(4, 19)]),
        "H": (28, [(4, 15)])},
    7: {"L": (20, [(2, 78)]), "M": (18, [(4, 31)]),
        "Q": (18, [(2, 14), (4, 15)]), "H": (26, [(4, 13), (1, 14)])},
    8: {"L": (24, [(2, 97)]), "M": (22, [(2, 38), (2, 39)]),
        "Q": (22, [(4, 18), (2, 19)]), "H": (26, [(4, 14), (2, 15)])},
    9: {"L": (30, [(2, 116)]), "M": (22, [(3, 36), (2, 37)]),
        "Q": (20, [(4, 16), (4, 17)]), "H": (24, [(4, 12), (4, 13)])},
    10: {"L": (18, [(2, 68), (2, 69)]), "M": (26, [(4, 43), (1, 44)]),
         "Q": (24, [(6, 19), (2, 20)]), "H": (28, [(6, 15), (2, 16)])},
}
QR_ALIGN = {2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34],
            7: [6, 22, 38], 8: [6, 24, 42], 9: [6, 26, 46],
            10: [6, 28, 50]}

# GF(256) for Reed-Solomon
_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_x = 1
for _i in range(255):
    _GF_EXP[_i] = _x
    _GF_LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _GF_EXP[_i] = _GF_EXP[_i - 255]


def _gf_mul(a, b):
    return 0 if a == 0 or b == 0 else _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _gf_div(a, b):
    if b == 0:
        raise ZeroDivisionError
    return 0 if a == 0 else _GF_EXP[(_GF_LOG[a] - _GF_LOG[b]) % 255]


def _poly_eval(poly, x):
    y = 0
    for c in poly:
        y = _gf_mul(y, x) ^ c
    return y


def _poly_low_eval(poly, x):
    y = 0
    for c in reversed(poly):
        y = _gf_mul(y, x) ^ c
    return y


def rs_correct(msg, nsym):
    """msg: data+ec codewords; 返回纠正后 data 部分或 None。
    BM 求错误定位多项式 + Chien 找位置 + Forney 求幅值
    (生成多项式根 alpha^0..alpha^(nsym-1))。"""
    if nsym <= 0:
        return msg
    synd = [_poly_eval(msg, _GF_EXP[i]) for i in range(nsym)]
    if max(synd) == 0:
        return msg[:-nsym]
    # Berlekamp-Massey: Lambda(x) 系数低->高, Lambda[0]=1
    C, B, L, m, b = [1], [1], 0, 1, 1
    for n in range(nsym):
        d = synd[n]
        for i in range(1, L + 1):
            d ^= _gf_mul(C[i], synd[n - i])
        if d == 0:
            m += 1
            continue
        T = list(C)
        coef = _gf_div(d, b)
        if len(C) < len(B) + m:
            C += [0] * (len(B) + m - len(C))
        for i in range(len(B)):
            C[i + m] ^= _gf_mul(coef, B[i])
        if 2 * L <= n:
            L, B, b, m = n + 1 - L, T, d, 1
        else:
            m += 1
    lam = C[:L + 1]
    if L <= 0 or 2 * L > nsym:
        return None
    n = len(msg)
    pos = [p for p in range(n)
           if _poly_low_eval(lam, _GF_EXP[(-(n - 1 - p)) % 255]) == 0]
    if len(pos) != L:
        return None
    omega = [0] * nsym
    for i, sv in enumerate(synd):
        for j, lv in enumerate(lam):
            if i + j < nsym:
                omega[i + j] ^= _gf_mul(sv, lv)
    out = list(msg)
    for p in pos:
        e = n - 1 - p
        xinv = _GF_EXP[(-e) % 255]
        deriv, xp = 0, 1
        for i in range(1, len(lam)):
            if i % 2 == 1:
                deriv ^= _gf_mul(lam[i], xp)
            xp = _gf_mul(xp, xinv)
        if deriv == 0:
            return None
        mag = _gf_mul(_gf_div(_poly_low_eval(omega, xinv), deriv),
                      _GF_EXP[e % 255])
        out[p] ^= mag
    if max(_poly_eval(out, _GF_EXP[i]) for i in range(nsym)) != 0:
        return None
    return out[:-nsym]


def _poly_mul(p, q):
    r = [0] * (len(p) + len(q) - 1)
    for i, a in enumerate(p):
        for j, b in enumerate(q):
            r[i + j] ^= _gf_mul(a, b)
    return r


def _binarize(img):
    """PIL 灰度图 -> 二值 list[list[bool]] (True=黑), Otsu 阈值。"""
    w, h = img.size
    px = list(img.getdata())
    hist = [0] * 256
    for v in px:
        hist[v] += 1
    total = w * h
    sum_all = sum(i * hist[i] for i in range(256))
    sum_b, w_b, best, thr = 0, 0, -1, 127
    for i in range(256):
        w_b += hist[i]
        if w_b == 0:
            continue
        w_f = total - w_b
        if w_f == 0:
            break
        sum_b += i * hist[i]
        m_b, m_f = sum_b / w_b, (sum_all - sum_b) / w_f
        var = w_b * w_f * (m_b - m_f) ** 2
        if var > best:
            best, thr = var, i
    rows = []
    for y in range(h):
        rows.append([px[y * w + x] <= thr for x in range(w)])
    return rows


def _runs(line):
    runs = []
    cur, n = line[0], 1
    for v in line[1:]:
        if v == cur:
            n += 1
        else:
            runs.append((cur, n))
            cur, n = v, 1
    runs.append((cur, n))
    return runs


def _finder_candidates(rows):
    """扫描行找 1:1:3:1:1, 聚类返回 [(cx, cy, module, count)]。"""
    h, w = len(rows), len(rows[0])
    cands = []
    for y in range(h):
        runs = _runs(rows[y])
        pos = 0
        starts = []
        for _, n in runs:
            starts.append(pos)
            pos += n
        for i in range(len(runs) - 4):
            seg = runs[i:i + 5]
            if not (seg[0][0] and not seg[1][0] and seg[2][0]
                    and not seg[3][0] and seg[4][0]):
                continue
            total = sum(n for _, n in seg)
            if total < 7:
                continue
            module = total / 7
            if any(abs(seg[j][1] - module * (3 if j == 2 else 1))
                   > module * (1.6 if j == 2 else 0.9) for j in range(5)):
                continue
            cx = starts[i] + seg[0][1] + seg[1][1] + seg[2][1] / 2
            # 纵向校验
            col = [rows[yy][int(cx)] for yy in range(h)]
            cruns = _runs(col)
            cpos, ok, cy = 0, False, None
            for j in range(len(cruns) - 4):
                cseg = cruns[j:j + 5]
                if not (cseg[0][0] and not cseg[1][0] and cseg[2][0]
                        and not cseg[3][0] and cseg[4][0]):
                    cpos += cruns[j][1]
                    continue
                ctotal = sum(n for _, n in cseg)
                cmod = ctotal / 7
                center = cpos + cseg[0][1] + cseg[1][1] + cseg[2][1] / 2
                if abs(center - y) <= max(2, module) and \
                        abs(cmod - module) <= module * 0.6 and all(
                        abs(cseg[k][1] - cmod * (3 if k == 2 else 1))
                        <= cmod * (1.6 if k == 2 else 0.9) for k in range(5)):
                    ok, cy = True, center
                    break
                cpos += cruns[j][1]
            if not ok:
                continue
            # 聚类
            placed = False
            for c in cands:
                if abs(c[0] - cx) <= module * 1.5 and \
                        abs(c[1] - cy) <= module * 1.5:
                    n = c[3]
                    c[0] = (c[0] * n + cx) / (n + 1)
                    c[1] = (c[1] * n + cy) / (n + 1)
                    c[2] = (c[2] * n + module) / (n + 1)
                    c[3] = n + 1
                    placed = True
                    break
            if not placed:
                cands.append([cx, cy, module, 1])
    return [tuple(c) for c in cands if c[3] >= 2]


def _sample_grid(rows, tl, tr, bl, dim):
    """仿射变换采样 dim x dim 模块 (True=黑)。"""
    h, w = len(rows), len(rows[0])
    # 模块坐标: TL 中心 (3.5,3.5), TR (dim-3.5,3.5), BL (3.5,dim-3.5)
    span = dim - 7
    ux, uy = (tr[0] - tl[0]) / span, (tr[1] - tl[1]) / span
    vx, vy = (bl[0] - tl[0]) / span, (bl[1] - tl[1]) / span
    grid = []
    for my in range(dim):
        row = []
        for mx in range(dim):
            dx, dy = mx + 0.5 - 3.5, my + 0.5 - 3.5
            px = tl[0] + ux * dx + vx * dy
            py = tl[1] + uy * dx + vy * dy
            ix, iy = int(round(px)), int(round(py))
            if 0 <= ix < w and 0 <= iy < h:
                row.append(rows[iy][ix])
            else:
                row.append(False)
        grid.append(row)
    return grid


def _format_info(grid):
    """读格式信息, 返回 (ec_level, mask) 或 None。"""
    dim = len(grid)
    bits1 = []
    for i in range(6):
        bits1.append(grid[8][i])
    bits1.append(grid[8][7])
    bits1.append(grid[8][8])
    bits1.append(grid[7][8])
    for i in range(5, -1, -1):
        bits1.append(grid[i][8])
    bits2 = []
    for i in range(7):
        bits2.append(grid[dim - 1 - i][8])
    for i in range(8):
        bits2.append(grid[8][dim - 8 + i])
    ec_ind = {"L": 0b01, "M": 0b00, "Q": 0b11, "H": 0b10}
    best = None
    for ec, ind in ec_ind.items():
        for mask in range(8):
            data = (ind << 3) | mask
            rem = data
            for _ in range(10):
                rem = (rem << 1) ^ (0x537 if rem & 0x200 else 0)
            code = ((data << 10) | (rem & 0x3FF)) ^ 0x5412
            for bits in (bits1, bits2):
                val = 0
                for b in bits:
                    val = (val << 1) | (1 if b else 0)
                dist = bin(val ^ code).count("1")
                if best is None or dist < best[0]:
                    best = (dist, ec, mask)
    if best and best[0] <= 3:
        return best[1], best[2]
    return None


def _function_map(dim, version):
    """True = 功能模块 (不读数据)。"""
    f = [[False] * dim for _ in range(dim)]

    def mark(x, y):
        if 0 <= x < dim and 0 <= y < dim:
            f[y][x] = True
    for i in range(dim):
        mark(i, 6)
        mark(6, i)
    for cx, cy in ((3, 3), (dim - 4, 3), (3, dim - 4)):
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                mark(cx + dx, cy + dy)
    for i in range(9):
        mark(8, i)
        mark(i, 8)
    for i in range(8):
        mark(8, dim - 1 - i)
        mark(dim - 1 - i, 8)
    mark(8, dim - 8)
    centers = QR_ALIGN.get(version, [])
    for cy in centers:
        for cx in centers:
            if (cx, cy) in ((6, 6), (6, dim - 7), (dim - 7, 6)):
                continue
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    mark(cx + dx, cy + dy)
    if version >= 7:
        for i in range(6):
            for j in range(3):
                mark(dim - 11 + j, i)
                mark(i, dim - 11 + j)
    return f


def _mask_bit(mask, x, y):
    if mask == 0:
        return (x + y) % 2 == 0
    if mask == 1:
        return y % 2 == 0
    if mask == 2:
        return x % 3 == 0
    if mask == 3:
        return (x + y) % 3 == 0
    if mask == 4:
        return (y // 2 + x // 3) % 2 == 0
    if mask == 5:
        return (x * y) % 2 + (x * y) % 3 == 0
    if mask == 6:
        return ((x * y) % 2 + (x * y) % 3) % 2 == 0
    return ((x + y) % 2 + (x * y) % 3) % 2 == 0


def _read_codewords(grid, version, mask):
    dim = len(grid)
    fmap = _function_map(dim, version)
    bits = []
    x, upward = dim - 1, True
    while x > 0:
        if x == 6:
            x -= 1
        ys = range(dim - 1, -1, -1) if upward else range(dim)
        for y in ys:
            for xx in (x, x - 1):
                if not fmap[y][xx]:
                    b = grid[y][xx]
                    if _mask_bit(mask, xx, y):
                        b = not b
                    bits.append(1 if b else 0)
        x -= 2
        upward = not upward
    codewords = []
    for i in range(0, len(bits) - 7, 8):
        v = 0
        for b in bits[i:i + 8]:
            v = (v << 1) | b
        codewords.append(v)
    return codewords


def _parse_segments(data, version):
    bits = "".join(f"{b:08b}" for b in data)
    pos, out = 0, []

    def take(n):
        nonlocal pos
        if pos + n > len(bits):
            raise ValueError("eof")
        v = int(bits[pos:pos + n], 2) if n else 0
        pos += n
        return v
    alnum = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ $%*+-./:"
    while pos + 4 <= len(bits):
        mode = take(4)
        if mode == 0:
            break
        if mode == 1:  # numeric
            n = take(10 if version < 10 else 12)
            s = ""
            while n >= 3:
                s += f"{take(10):03d}"
                n -= 3
            if n == 2:
                s += f"{take(7):02d}"
            elif n == 1:
                s += str(take(4))
            out.append(s)
        elif mode == 2:  # alphanumeric
            n = take(9 if version < 10 else 11)
            s = ""
            while n >= 2:
                v = take(11)
                s += alnum[v // 45] + alnum[v % 45]
                n -= 2
            if n:
                s += alnum[take(6)]
            out.append(s)
        elif mode == 4:  # byte
            n = take(8 if version < 10 else 16)
            raw = bytes(take(8) for _ in range(n))
            try:
                out.append(raw.decode("utf-8"))
            except UnicodeDecodeError:
                out.append(raw.decode("gb18030", errors="replace"))
        elif mode == 7:  # ECI
            first = take(8)
            if first & 0x80:
                if first & 0xC0 == 0x80:
                    take(8)
                else:
                    take(16)
        elif mode == 8:  # kanji
            n = take(8 if version < 10 else 10)
            raw = bytearray()
            for _ in range(n):
                v = take(13)
                sj = (v // 0xC0) << 8 | (v % 0xC0)
                sj += 0x8140 if sj < 0x1F00 else 0xC140
                raw += bytes([sj >> 8, sj & 0xFF])
            out.append(bytes(raw).decode("shift_jis", errors="replace"))
        else:
            raise ValueError(f"mode {mode}")
    return "".join(out)


def _decode_grid(grid):
    dim = len(grid)
    version = (dim - 17) // 4
    if version < 1 or version > 10 or 17 + 4 * version != dim:
        return None
    fmt = _format_info(grid)
    if not fmt:
        return None
    ec, mask = fmt
    codewords = _read_codewords(grid, version, mask)
    ec_len, groups = QR_BLOCKS[version][ec]
    blocks = []
    for count, dcw in groups:
        blocks += [dcw] * count
    total_data = sum(blocks)
    if len(codewords) < total_data + ec_len * len(blocks):
        return None
    # 去交织
    data_blocks, idx = [], 0
    max_dcw = max(blocks)
    block_data = [[] for _ in blocks]
    for i in range(max_dcw):
        for bi, dcw in enumerate(blocks):
            if i < dcw:
                block_data[bi].append(codewords[idx])
                idx += 1
    block_ec = [[] for _ in blocks]
    for i in range(ec_len):
        for bi in range(len(blocks)):
            block_ec[bi].append(codewords[idx])
            idx += 1
    data = []
    for bi in range(len(blocks)):
        fixed = rs_correct(block_data[bi] + block_ec[bi], ec_len)
        if fixed is None:
            return None
        data += fixed
    try:
        text = _parse_segments(data, version)
    except Exception:
        return None
    return text or None


def decode_qr_image(path):
    """返回识别文本或 None。尝试正/反色与 EAN-13 条码。"""
    from PIL import Image
    img = Image.open(path).convert("L")
    if max(img.size) > 1400:
        img.thumbnail((1400, 1400))
    if min(img.size) < 200:
        img = img.resize((img.size[0] * 3, img.size[1] * 3),
                         Image.NEAREST)
    for invert in (False, True):
        rows = _binarize(img)
        if invert:
            rows = [[not v for v in r] for r in rows]
        cands = _finder_candidates(rows)
        # 按 count 排序取前 8 个组三元组
        cands.sort(key=lambda c: -c[3])
        cands = cands[:8]
        triples = []
        for i in range(len(cands)):
            for j in range(i + 1, len(cands)):
                for k in range(j + 1, len(cands)):
                    pts = [cands[i], cands[j], cands[k]]
                    ds = []
                    for a, b in ((0, 1), (1, 2), (0, 2)):
                        ds.append(((pts[a][0] - pts[b][0]) ** 2
                                   + (pts[a][1] - pts[b][1]) ** 2, a, b))
                    ds.sort()
                    (d1, _, _), (d2, _, _), (d3, a3, b3) = ds
                    if d1 <= 0 or abs(d1 - d2) > 0.35 * max(d1, d2):
                        continue
                    if abs(d3 - (d1 + d2)) > 0.35 * d3:
                        continue
                    tl_idx = ({0, 1, 2} - {a3, b3}).pop()
                    others = [x for x in range(3) if x != tl_idx]
                    tl = pts[tl_idx]
                    p, q = pts[others[0]], pts[others[1]]
                    cross = ((p[0] - tl[0]) * (q[1] - tl[1])
                             - (p[1] - tl[1]) * (q[0] - tl[0]))
                    # 图像坐标 y 向下: TR x BL 叉积为正
                    tr, bl = (p, q) if cross > 0 else (q, p)
                    module = sum(c[2] for c in pts) / 3
                    leg = math.sqrt(d1)
                    dim_est = leg / module + 7
                    version = round((dim_est - 17) / 4)
                    triples.append((tl, tr, bl, version, module))
        seen = set()
        for tl, tr, bl, version, module in triples:
            for v in (version, version - 1, version + 1):
                if v < 1 or v > 10 or (tl, tr, bl, v) in seen:
                    continue
                seen.add((tl, tr, bl, v))
                grid = _sample_grid(rows, tl, tr, bl, 17 + 4 * v)
                text = _decode_grid(grid)
                if text:
                    return text
                # 镜像图 (自拍翻转) 试转置
                grid_t = [list(r) for r in zip(*grid)]
                text = _decode_grid(grid_t)
                if text:
                    return text
    return _decode_ean13(img)


def _decode_ean13(img):
    rows = _binarize(img)
    h = len(rows)
    for y in range(h // 4, 3 * h // 4, max(1, h // 40)):
        line = rows[y]
        runs = _runs(line)
        # 找起始护栏 101: 黑白黑等宽
        pos = 0
        starts = []
        for _, n in runs:
            starts.append(pos)
            pos += n
        for i in range(len(runs) - 2):
            if not (runs[i][0] and not runs[i + 1][0] and runs[i + 2][0]):
                continue
            mod = (runs[i][1] + runs[i + 1][1] + runs[i + 2][1]) / 3
            if mod < 1.5:
                continue
            x0 = starts[i]
            bits = ""
            ok = True
            for k in range(95):
                x = int(x0 + (k + 0.5) * mod)
                if x >= len(line):
                    ok = False
                    break
                bits += "1" if line[x] else "0"
            if not ok or bits[:3] != "101" or bits[45:50] != "01010" \
                    or bits[-3:] != "101":
                continue
            left, parity = "", ""
            for d in range(6):
                seg = bits[3 + d * 7:10 + d * 7]
                if seg in EAN_L:
                    left += str(EAN_L.index(seg))
                    parity += "L"
                elif seg in EAN_G:
                    left += str(EAN_G.index(seg))
                    parity += "G"
                else:
                    ok = False
                    break
            if not ok or parity not in EAN_PARITY:
                continue
            right = ""
            for d in range(6):
                seg = bits[50 + d * 7:57 + d * 7]
                if seg not in EAN_R:
                    ok = False
                    break
                right += str(EAN_R.index(seg))
            if not ok:
                continue
            digits = str(EAN_PARITY.index(parity)) + left + right
            if ean13_check(digits[:12]) == digits[12]:
                return digits
    return None


def cmd_qrdec(ctx, arg):
    lang, T = lang_of(ctx), TEXTS[lang_of(ctx)]
    atts = [a for a in pick_attachments(ctx)
            if os.path.splitext(a[1])[1].lower()
            in (".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp")]
    if not atts:
        # QQ 最近图兜底
        try:
            import image_tools
            recent = image_tools.recent_own_images(ctx, limit=1)
            if recent:
                atts = [(recent[0], os.path.basename(recent[0]))]
        except Exception:
            pass
    if not atts:
        return result(T["usage_qrdec"], prompt_cmd=CMD_OF["qrdec"])
    try:
        text = decode_qr_image(atts[0][0])
    except Exception:
        text = None
    if not text:
        return result(T["qr_fail"], prompt_cmd=CMD_OF["qrdec"])
    return result(f"📱 识别到：\n{text[:3000]}")


# ---------------- 对联 / 打油诗 ----------------
COUPLETS = [
    ("春风送暖入屠苏", "瑞雪迎春满华堂", "迎春纳福"),
    ("海内存知己", "天涯若比邻", "友谊长存"),
    ("山重水复疑无路", "柳暗花明又一村", "别有洞天"),
    ("欲穷千里目", "更上一层楼", "登高望远"),
    ("春眠不觉晓", "处处闻啼鸟", "春意盎然"),
    ("明月松间照", "清泉石上流", "山居秋暝"),
    ("大漠孤烟直", "长河落日圆", "塞上风光"),
    ("竹外桃花三两枝", "春江水暖鸭先知", "春江晓景"),
    ("两个黄鹂鸣翠柳", "一行白鹭上青天", "春日江景"),
    ("接天莲叶无穷碧", "映日荷花别样红", "荷塘月色"),
    ("千山鸟飞绝", "万径人踪灭", "江雪独钓"),
    ("停车坐爱枫林晚", "霜叶红于二月花", "秋山红叶"),
    ("飞流直下三千尺", "疑是银河落九天", "庐山瀑布"),
    ("日照香炉生紫烟", "遥看瀑布挂前川", "望庐山"),
    ("天门中断楚江开", "碧水东流至此回", "天门山"),
    ("桃花潭水深千尺", "不及汪伦送我情", "赠汪伦"),
    ("故人西辞黄鹤楼", "烟花三月下扬州", "送孟浩然"),
    ("朝辞白帝彩云间", "千里江陵一日还", "早发白帝城"),
    ("独在异乡为异客", "每逢佳节倍思亲", "九月九日"),
    ("红豆生南国", "春来发几枝", "相思"),
    ("劝君更尽一杯酒", "西出阳关无故人", "送元二"),
    ("葡萄美酒夜光杯", "欲饮琵琶马上催", "凉州词"),
    ("黄沙百战穿金甲", "不破楼兰终不还", "从军行"),
    ("春风得意马蹄疾", "一日看尽长安花", "登科"),
    ("不识庐山真面目", "只缘身在此山中", "题西林壁"),
    ("山外青山楼外楼", "西湖歌舞几时休", "题临安邸"),
    ("人生自古谁无死", "留取丹心照汗青", "过零丁洋"),
    ("落红不是无情物", "化作春泥更护花", "己亥杂诗"),
    ("宝剑锋从磨砺出", "梅花香自苦寒来", "警世贤文"),
    ("书山有路勤为径", "学海无涯苦作舟", "劝学"),
    ("天行健君子以自强不息", "地势坤君子以厚德载物", "自强厚德"),
    ("福星高照全家福", "春光耀辉满堂春", "福满堂"),
    ("一帆风顺年年好", "万事如意步步高", "万事如意"),
    ("喜居宝地千年旺", "福照家门万事兴", "喜居宝地"),
    ("年年顺景财源广", "岁岁平安福寿多", "财源广进"),
    ("春临大地百花艳", "节至人间万象新", "万象更新"),
    ("和顺一门有百福", "平安二字值千金", "和顺平安"),
    ("一干二净除旧习", "五讲四美树新风", "除旧树新"),
    ("风调雨顺年丰稔", "国泰民安世太平", "国泰民安"),
    ("爆竹声声辞旧岁", "梅花点点报新春", "辞旧迎新"),
]
# 对下联模板: 按上联尾字/意象选句式, 长度对齐
COUPLET_TAILS = ["满庭芳", "入画来", "正当时", "乐无边", "喜盈门",
                 "福满堂", "春常在", "意绵长", "共团圆", "好时光"]
COUPLET_HEADS = ["月明风清", "花好月圆", "山清水秀", "鸟语花香",
                 "春和景明", "秋高气爽", "福星高照", "喜气盈门",
                 "年丰人寿", "国泰民安", "风调雨顺", "龙腾虎跃"]


def cmd_couplet(ctx, arg):
    lang, T = lang_of(ctx), TEXTS[lang_of(ctx)]
    a = re.sub(r"[\s，。！？、；：,.!?;]", "", (arg or "").strip())
    rng = random.Random(f"couplet|{a}|{time.time() // 60}")
    if not a or a.lower() in HELP_WORDS:
        up, down, banner = rng.choice(COUPLETS)
        return result(f"🧧 横批：{banner}\n上联：{up}\n下联：{down}")
    for up, down, banner in COUPLETS:
        if a == up:
            return result(f"🧧 横批：{banner}\n上联：{up}\n下联：{down}")
        if a == down:
            return result(f"🧧 横批：{banner}\n上联：{up}\n下联：{down}\n"
                          "（你给的是下联，我把上联也补上了）")
    # 模板对下联: 同字数拼句 (本地词库, 不是真对仗, 明说整活版)
    n = len(a)
    head = rng.choice(COUPLET_HEADS)
    tail = rng.choice(COUPLET_TAILS)
    if n <= 4:
        down = (head + tail)[:n]
    elif n <= 7:
        down = (head + tail)[:n] if len(head + tail) >= n else \
            (head + "人" + tail)[:n]
    else:
        down = (head + "万事兴" + tail + "福满堂" * 3)[:n]
    banner = rng.choice(["迎春纳福", "万事如意", "福满堂", "喜气盈门",
                         "吉祥如意"])
    return result(f"🧧 横批：{banner}\n上联：{a}\n下联：{down}\n"
                  "（本地词库整活版对仗，图一乐；藏头诗发 /藏头诗 关键词）")


DOGGEREL = {
    "上班": ["闹钟响了三遍整", "被窝封印解不开", "地铁挤成沙丁鱼",
             "工位一坐等下班"],
    "下班": ["五点五十九看表", "六点整点人已飘", "晚饭吃啥想一路",
             "回家躺平最逍遥"],
    "加班": ["月亮上班我上班", "月亮下班我加班", "键盘敲出火星子",
             "老板说句辛苦了"],
    "吃饭": ["民以食为天", "我以饭为先", "一碗不够再来碗",
             "减肥明天再说先"],
    "减肥": ["嘴上说着要减肥", "手里奶茶不停歇", "跑步三天歇五天",
             "体重稳如老狗先"],
    "睡觉": ["白天困得睁不开", "夜里精神抖擞来", "手机刷到两点半",
             "明早后悔又重来"],
    "下雨": ["出门没带伞", "雨点追着赶", "鞋子湿一半",
             "回家吹干算"],
    "猫": ["主子趴在键盘上", "尾巴扫过显示屏", "半夜跑酷三点整",
           "罐头一开就安静"],
    "狗": ["出门撒欢像脱缰", "回家累成一滩泥", "听见零食袋子响",
           "耳朵竖得比天高"],
    "学习": ["书本翻开第一页", "手机先刷半小时", "知识点看过就忘",
             "考试前夜最用功"],
    "游戏": ["开局说好只一把", "输了非要赢回来", "天亮才知一夜过",
             "队友问我睡不睡"],
    "钱": ["工资到账笑开花", "花呗一还心发慌", "月底吃土是常态",
           "下月一定存起来"],
    "天气": ["早上穿袄中午汗", "晚上又把外套穿", "天气预报看不懂",
             "出门全靠猜一猜"],
    "春天": ["春风吹绿了柳梢", "花粉也来凑热闹", "喷嚏打得震天响",
             "还是春天最美好"],
    "夏天": ["太阳晒得人发烫", "空调房里不想出", "西瓜冰镇切一半",
             "勺子挖着最过瘾"],
    "秋天": ["秋风一吹落叶飘", "奶茶要喝热的了", "贴秋膘的理由足",
             "火锅安排上桌来"],
    "冬天": ["被窝外面是远方", "起床全靠意志力", "热水袋抱怀里暖",
             "冬天就该吃火锅"],
}
DOGGEREL_GENERIC = [
    ["{t}这事真有趣", "说来话长慢慢提", "三言两语讲不清",
     "且听下回再分解"],
    ["今天聊聊{t}", "越聊越觉得有意思", "群友听了都点头",
     "锐喵作诗数第一"],
    ["{t}本是寻常事", "到了嘴边成段子", "平仄不讲究押韵",
     "开心就好别较真"],
    ["说起{t}笑开花", "日子过得乐哈哈", "打油诗里藏快乐",
     "看完记得夸夸我"],
]


def cmd_doggerel(ctx, arg):
    lang, T = lang_of(ctx), TEXTS[lang_of(ctx)]
    a = (arg or "").strip()
    rng = random.Random(f"doggerel|{a}|{time.time() // 30}")
    if not a or a.lower() in HELP_WORDS:
        topic = rng.choice(list(DOGGEREL))
        lines = DOGGEREL[topic]
        return result(f"🐶 打油诗·{topic}\n" + "\n".join(lines))
    for topic, lines in DOGGEREL.items():
        if topic in a:
            return result(f"🐶 打油诗·{topic}\n" + "\n".join(lines))
    lines = [x.format(t=a[:8]) for x in rng.choice(DOGGEREL_GENERIC)]
    return result(f"🐶 打油诗·{a[:12]}\n" + "\n".join(lines))


# ---------------- 随机生成器 ----------------
RAND_SURNAME = list("王李张刘陈杨黄赵吴周徐孙胡朱高林何郭马罗梁宋郑谢韩唐冯于董萧程曹袁邓许傅沈曾彭吕苏卢蒋蔡贾丁魏薛叶阎余潘杜戴夏钟汪田任姜范方石姚谭廖邹熊金陆郝孔白崔康毛邱秦江史顾侯邵孟龙万段雷钱汤尹黎易常武莫贺赖龚文")
RAND_GIVEN = ["子涵", "欣怡", "梓萱", "雨泽", "浩然", "一诺", "依诺", "欣妍",
              "宇轩", "浩宇", "子墨", "一鸣", "天宇", "子睿", "嘉豪", "子轩",
              "明哲", "思远", "若溪", "清扬", "听澜", "望舒", "扶光", "临渊",
              "归尘", "长安", "未央", "知夏", "晚晴", "初雪", "听雨", "观澜"]
RAND_NICK_A = ["夜", "星", "月", "风", "云", "雪", "雨", "枫", "樱", "猫",
               "橘", "柠", "桃", "莓", "茶", "糖", "盐", "冰", "火", "影"]
RAND_NICK_B = ["喵", "酱", "君", "桑", "子", "丸", "团", "包", "糕", "酥",
               "骑士", "旅人", "猎手", "法师", "刺客", "诗人", "画家", "歌者"]
RAND_TEAM_A = ["闪电", "烈焰", "寒冰", "雷霆", "星辰", "暗影", "光明", "狂风",
               "巨浪", "山岳", "苍穹", "深渊", "晨曦", "黄昏", "极光", "流星"]
RAND_TEAM_B = ["战队", "军团", "联盟", "小队", "骑士团", "公会", "俱乐部",
               "研究所", "事务所", "探险队"]
RAND_SETTING = [
    ("{who}是{place}的{job}，表面{face}，实际上{secret}。",
     ["少女", "少年", "大叔", "老奶奶", "机器人", "猫"],
     ["小镇", "浮空城", "深海都市", "魔法学院", "空间站", "江湖"],
     ["图书管理员", "赏金猎人", "占卜师", "厨师", "信使", "守夜人"],
     ["温柔无害", "冷酷无情", "整天摸鱼", "严肃认真", "笑眯眯"],
     ["能听懂动物说话", "是失落王国的继承人", "每晚都会变成猫",
      "藏着能改变时间的怀表", "是全镇最强的剑客", "其实是外星人"]),
]
RAND_PLOT = [
    "主角在{place}捡到{item}，从此被{enemy}追杀，关键时刻{ally}出手相助，"
    "最后发现{item}里藏着{twist}。",
    "{place}突然出现{item}，主角和{ally}组队调查，却发现{enemy}早已布下"
    "陷阱，真相是{twist}。",
    "为了寻找{item}，主角来到{place}，与{ally}结伴，躲过{enemy}的追捕，"
    "最终揭开{twist}的秘密。",
]
RAND_PLACE = ["雾气弥漫的小镇", "云端之上的城市", "沉没的古国遗迹",
              "樱花盛开的校园", "霓虹闪烁的夜市", "冰封千年的雪原"]
RAND_ITEM = ["一枚发光的钥匙", "一本会说话的书", "半块玉佩",
             "一只机械怀表", "一封没有署名的信", "一颗会发热的石头"]
RAND_ENEMY = ["神秘的黑衣组织", "贪婪的收藏家", "失控的机器人军团",
              "嫉妒心强的同门师兄", "来自异世界的魔王"]
RAND_ALLY = ["青梅竹马", "话痨的机器人伙伴", "神秘的老者",
             "会魔法的猫", "敌对势力的大小姐"]
RAND_TWIST = ["主角自己的身世", "一场跨越百年的约定", "世界重启的开关",
              "初代勇者的遗言", "一个温柔的谎言"]
RAND_WORDS = {
    "name": ["名字", "姓名", "人名", "名前", "name"],
    "nickname": ["网名", "網名", "昵称", "ネット名", "nickname", "nick"],
    "team": ["队名", "隊名", "战队名", "チーム名", "team"],
    "setting": ["设定", "設定", "人设", "设定集", "setting", "character"],
    "plot": ["剧情", "劇情", "故事", "梗概", "あらすじ", "plot", "story"],
    "all": ["全部", "全套", "全部生成", "全部生成する", "all"],
}


def _rand_one(kind, rng):
    if kind == "name":
        return rng.choice(RAND_SURNAME) + rng.choice(RAND_GIVEN)
    if kind == "nickname":
        return (rng.choice(RAND_NICK_A) + rng.choice(RAND_NICK_B)
                + rng.choice(["", "喵", "酱", "_", "·", "☆", ""]))
    if kind == "team":
        return rng.choice(RAND_TEAM_A) + rng.choice(RAND_TEAM_B)
    if kind == "setting":
        tpl, who, place, job, face, secret = RAND_SETTING[0]
        return tpl.format(who=rng.choice(who), place=rng.choice(place),
                          job=rng.choice(job), face=rng.choice(face),
                          secret=rng.choice(secret))
    if kind == "plot":
        return rng.choice(RAND_PLOT).format(
            place=rng.choice(RAND_PLACE), item=rng.choice(RAND_ITEM),
            enemy=rng.choice(RAND_ENEMY), ally=rng.choice(RAND_ALLY),
            twist=rng.choice(RAND_TWIST))
    return ""


def cmd_random(ctx, arg):
    lang, T = lang_of(ctx), TEXTS[lang_of(ctx)]
    a = (arg or "").strip()
    if a.lower() in HELP_WORDS:
        return result(T["usage_random"], prompt_cmd=CMD_OF["random"])
    key, rest = _sub_split(a, RAND_WORDS)
    if not key:
        key = "all"
    rng = random.Random(f"rand|{ctx.get('uid')}|{time.time()}")
    n = 5
    m = re.search(r"(\d+)\s*(个|個|つ)?\s*$", rest or a)
    if m:
        n = max(1, min(10, int(m.group(1))))
    labels = {"name": "名字", "nickname": "网名", "team": "队名",
              "setting": "设定", "plot": "剧情梗概"}
    if key == "all":
        lines = ["🎲 随机生成"]
        for k in ("name", "nickname", "team", "setting", "plot"):
            lines.append(f"· {labels[k]}：{_rand_one(k, rng)}")
        return result("\n".join(lines))
    if key in ("setting", "plot"):
        return result(f"🎲 {labels[key]}\n" + "\n".join(
            f"{i + 1}. {_rand_one(key, rng)}" for i in range(min(n, 3))))
    return result(f"🎲 {labels[key]}：" + "、".join(
        _rand_one(key, rng) for _ in range(n)))


# ---------------- 文字冒险 ----------------
# 节点: text / choices[(label, next, hp_delta, item)] / ending
ADVENTURE = {
    "start": {"text": "🌲 你在雾气弥漫的森林里醒来，口袋里只有一枚铜币和半块干粮。"
                      "前方有三条路：左边传来水声，中间是石板路，右边黑漆漆的。",
              "choices": [("往左走（水声）", "river", 0, None),
                          ("走中间石板路", "road", 0, None),
                          ("往右走（黑暗）", "dark", 0, None)]},
    "river": {"text": "🏞️ 一条小河挡住去路，河边有条小船，船夫在打盹。"
                      "河水看起来不深。",
              "choices": [("叫醒船夫（花1铜币）", "boat", 0, "boat_paid"),
                          ("自己蹚水过河", "wade", -1, None),
                          ("沿河往上游走", "upstream", 0, None)]},
    "boat": {"text": "⛵ 船夫收了铜币，慢悠悠划到对岸，还送你一条烤鱼。"
                     "「前面村子最近不太平，小心点。」",
             "choices": [("去村子", "village", 1, "烤鱼"),
                         ("问船夫村子的事", "boat_talk", 0, "烤鱼")]},
    "boat_talk": {"text": "🧓 船夫说：村里井水变苦了，老村长怀疑是山上矿洞漏了什么。"
                          "谁能查清，赏金一百。",
                  "choices": [("去村子接委托", "village", 0, None),
                              ("直接上山去矿洞", "mine_entry", 0, None)]},
    "wade": {"text": "💦 河水比想的深，你湿透了还呛了口水（体力-1），"
                     "但摸到河底一颗发光的石头。",
             "choices": [("收起石头去村子", "village", 0, "发光的石头"),
                         ("把石头扔回去", "village", 0, None)]},
    "upstream": {"text": "🌿 上游有个小瀑布，瀑布后似乎有个洞口，"
                         "洞口挂着串风铃。",
                 "choices": [("钻进瀑布后的洞", "cave", 0, None),
                             ("回河边坐船", "river", 0, None)]},
    "cave": {"text": "🔦 洞里是老猎人的藏身处，有干柴和一张地图，"
                     "地图标着矿洞深处有个宝箱。",
             "choices": [("拿地图去矿洞", "mine_entry", 0, "地图"),
                         ("在洞里休息（体力+2）", "cave_rest", 2, "地图")]},
    "cave_rest": {"text": "😴 你睡了个好觉，精神抖擞。",
                  "choices": [("出发去矿洞", "mine_entry", 0, None),
                              ("先去村子看看", "village", 0, None)]},
    "road": {"text": "🛤️ 石板路通向村子，路边有个倒下的路牌和一辆翻了的货车，"
                     "货物散了一地，没人看守。",
             "choices": [("扶起路牌看看", "sign", 0, None),
                         ("检查货车", "cart", 0, None),
                         ("直接进村", "village", 0, None)]},
    "sign": {"text": "🪧 路牌写着：左河右林，中路进村。背面刻着小字："
                     "「矿洞有宝，也有狼。」",
             "choices": [("进村", "village", 0, None),
                         ("去矿洞", "mine_entry", 0, None)]},
    "cart": {"text": "🛒 货车里是药材，你找到一瓶伤药。远处传来车主的喊声。",
             "choices": [("拿伤药赶紧进村", "village", 0, "伤药"),
                         ("等车主来帮忙", "cart_help", 0, None)]},
    "cart_help": {"text": "🙏 车主是个老药师，感谢你帮忙，送你一瓶伤药和"
                          "一包解毒粉。「矿洞的水有毒，带上这个。」",
                  "choices": [("进村", "village", 0, "伤药"),
                              ("去矿洞", "mine_entry", 0, "解毒粉")]},
    "dark": {"text": "🌑 右边的林子越来越黑，你听见狼嚎。脚下踢到个硬东西。",
             "choices": [("摸黑捡起来", "dark_item", 0, None),
                         ("点火把（烧掉半块干粮的油纸）", "dark_fire", 0, None),
                         ("退回岔路口", "start", 0, None)]},
    "dark_item": {"text": "🗡️ 是把生锈的短剑！狼嚎声近了。",
                  "choices": [("握紧短剑往前冲", "wolf", 0, "短剑"),
                              ("爬上树躲一躲", "tree", 0, "短剑")]},
    "dark_fire": {"text": "🔥 火光吓退了野兽，你发现林子里有条小路通向矿洞后门。",
                  "choices": [("走小路去矿洞", "mine_entry", 0, None),
                              ("回岔路走中间", "road", 0, None)]},
    "wolf": {"text": "🐺 一头狼扑过来！你挥剑逼退它，自己也被抓伤（体力-2）。"
                     "狼逃进林子深处。",
             "choices": [("追进林子", "forest_deep", 0, None),
                         ("退回岔路进村", "village", -2, None)]},
    "tree": {"text": "🌳 你在树上躲到狼群离开，看见远处村子的灯火和矿洞的方向。",
             "choices": [("下树去村子", "village", 0, None),
                         ("下树去矿洞", "mine_entry", 0, None)]},
    "forest_deep": {"text": "🌲 林子深处有个猎人小屋，猎人正在磨刀。"
                            "「矿洞里的狼王伤了我兄弟，你帮我报仇，宝箱分你一半。」",
                    "choices": [("答应，一起去矿洞", "mine_entry", 0, "猎人同行"),
                                ("婉拒，自己去村子", "village", 0, None)]},
    "village": {"text": "🏘️ 村子里人心惶惶。老村长说井水变苦，"
                        "谁查清原因赏金一百。村口有铁匠铺和药铺。",
                "choices": [("接委托去矿洞", "mine_entry", 0, None),
                            ("先去铁匠铺看看", "smith", 0, None),
                            ("在村里打听消息", "gossip", 0, None)]},
    "smith": {"text": "🔨 铁匠说矿洞深处有宝箱，但狼王守着。"
                      "他愿意用一顿饭换你帮忙试新打的剑。",
              "choices": [("试剑（得铁剑）去矿洞", "mine_entry", 0, "铁剑"),
                          ("婉拒，直接去矿洞", "mine_entry", 0, None)]},
    "gossip": {"text": "👂 村民说：矿洞以前是银矿，塌方后就封了。"
                       "最近夜里总听见洞里有动静，还有人看见发光的东西。",
               "choices": [("去矿洞", "mine_entry", 0, None),
                           ("等天亮再去（休息体力+1）", "mine_entry", 1, None)]},
    "mine_entry": {"text": "⛏️ 矿洞口黑漆漆的，洞壁渗着苦水，"
                           "地上有狼的脚印。洞口有两条岔道：左边有风，右边有水声。",
                   "choices": [("走左边（有风）", "mine_wind", 0, None),
                               ("走右边（水声）", "mine_water", 0, None)]},
    "mine_wind": {"text": "💨 风道通向一个大厅，宝箱就在中央，"
                          "但一头巨狼（狼王）趴在宝箱上打盹。",
                  "choices": [("悄悄摸过去开宝箱", "sneak", 0, None),
                              ("正面挑战狼王", "boss", 0, None),
                              ("用烤鱼/干粮引开它", "lure", 0, None)]},
    "mine_water": {"text": "💧 地下河边堆着生锈的矿车，水里泡着几桶不明液体，"
                           "井水变苦的源头就是它们！",
                   "choices": [("把桶搬出洞外（解决污染）", "clean", -1, "污染源头"),
                               ("先去大厅看宝箱", "mine_wind", 0, None)]},
    "clean": {"text": "🧹 你费了好大劲把毒桶搬出去封存（体力-1）。"
                      "井水很快会变清。现在去大厅吗？",
              "choices": [("去大厅开宝箱", "mine_wind", 0, None),
                          ("回村交差", "ending_good", 0, None)]},
    "sneak": {"text": "🤫 你屏住呼吸摸到宝箱边，锁是开的！里面是银币和一颗宝石。"
                      "但狼王的耳朵动了动……",
              "choices": [("抓起宝石就跑", "escape", 0, "宝石"),
                          ("连宝箱一起拖走", "boss", 0, None)]},
    "lure": {"text": "🐟 狼王被食物香气引开，你趁机打开宝箱：银币、宝石、"
                     "还有一张藏宝图碎片。",
             "choices": [("拿上东西撤退", "escape", 0, "宝石"),
                         ("看看藏宝图碎片", "map_piece", 0, "藏宝图碎片")]},
    "map_piece": {"text": "🗺️ 碎片上画着村子后山，标着「真正的宝藏在此」。"
                          "狼王吃完回来了！",
                  "choices": [("赶紧跑回村子", "escape", 0, None),
                              ("去后山挖宝", "ending_treasure", 0, None)]},
    "boss": {"text": "⚔️ 狼王扑来！一场恶战……（有武器/同伴/伤药会轻松些）",
             "choices": [("拼了！", "boss_fight", 0, None),
                         ("边打边退到洞口", "escape", -2, None)]},
    "boss_fight": {"text": "🏆 你击退了狼王，打开宝箱：银币、宝石、藏宝图碎片。",
                   "choices": [("回村交差", "ending_hero", 0, "宝石"),
                               ("去后山挖真正的宝藏", "ending_treasure", 0, None)]},
    "escape": {"text": "🏃 你连滚带爬逃出矿洞，狼嚎声渐渐远了。",
               "choices": [("回村子", "ending_good", 0, None),
                           ("去后山看看", "ending_treasure", 0, None)]},
    "ending_good": {"text": "🎉 结局·村庄的恩人：井水变清，老村长兑现赏金，"
                            "村民摆宴感谢你。你在村里住下，成了大家信赖的人。",
                    "ending": True},
    "ending_hero": {"text": "👑 结局·屠狼英雄：你带着宝箱和狼王的故事回村，"
                            "赏金加宝藏让你成了富翁，铁匠把你的剑挂在铺子门口。",
                    "ending": True},
    "ending_treasure": {"text": "💎 结局·真正的宝藏：后山挖出前代矿主的藏宝，"
                                "足够你下半生无忧。你留下一半修村子的井，"
                                "带着另一半去远方冒险了。",
                        "ending": True},
    "ending_dead": {"text": "💀 结局·倒在路上：体力耗尽，你晕倒在野外，"
                            "被路过的猎人救回村子。冒险暂时告一段落，"
                            "养好伤再来吧。",
                    "ending": True},
}
ADV_WORDS = {
    "start": ["开局", "開局", "開始", "开始", "start", "new", "重新开始", "重新開始"],
    "choose": ["选", "選", "选择", "選ぶ", "choose", "choice"],
    "status": ["状态", "狀態", "状態", "status"],
    "end": ["结束", "結束", "終了", "end", "quit"],
}


def _adv_render(sess):
    node = ADVENTURE[sess["node"]]
    lines = [node["text"],
             f"❤️ 体力 {sess['hp']} · 🎒 物品："
             + ("、".join(sess["items"]) or "无")]
    if node.get("ending"):
        lines.append("（/文字冒险 开局 再来一局）")
    else:
        for i, (label, _, _, _) in enumerate(node["choices"], 1):
            lines.append(f"{i}. {label}")
        lines.append("（/文字冒险 选 <编号>）")
    return "\n".join(lines)


def cmd_adventure(ctx, arg):
    lang, T = lang_of(ctx), TEXTS[lang_of(ctx)]
    a = (arg or "").strip()
    if a.lower() in HELP_WORDS:
        return result(T["usage_adv"], prompt_cmd=CMD_OF["adventure"])
    key, rest = _sub_split(a, ADV_WORDS)
    if not key and re.fullmatch(r"\d+", a):
        key, rest = "choose", a
    if not key:
        m = re.fullmatch(r"(?:选|選|選択|choose)\s*(\d+)", a, re.I)
        if m:
            key, rest = "choose", m.group(1)
    scope = _scope(ctx)

    def fn(state):
        adv = state.setdefault("adventure", {})
        sess = adv.get(scope)
        if key == "start" or (not sess and key in (None, "choose")):
            sess = {"node": "start", "hp": 5, "items": ["铜币", "干粮"],
                    "steps": 0, "at": time.time()}
            adv[scope] = sess
            return "🗺️ 文字冒险开局！\n" + _adv_render(sess)
        if not sess:
            return T["usage_adv"]
        if key == "status":
            return _adv_render(sess)
        if key == "end":
            adv.pop(scope, None)
            return "🗺️ 冒险结束。/文字冒险 开局 随时再来。"
        if key == "choose":
            node = ADVENTURE[sess["node"]]
            if node.get("ending"):
                return _adv_render(sess)
            m = re.search(r"\d+", rest or "")
            if not m or not (1 <= int(m.group()) <= len(node["choices"])):
                return "选几号？\n" + _adv_render(sess)
            label, nxt, dhp, item = node["choices"][int(m.group()) - 1]
            # 特殊判定: 引开狼王需要食物; 正面打需要武器/同伴否则重伤
            if sess["node"] == "mine_wind" and nxt == "lure" and not (
                    {"烤鱼", "干粮"} & set(sess["items"])):
                return ("你身上没吃的了，狼王不为所动。换个办法：\n"
                        + _adv_render(sess))
            if sess["node"] == "boss" and nxt == "boss_fight":
                armed = bool({"短剑", "铁剑", "猎人同行"} & set(sess["items"]))
                dhp = -1 if armed else -4
                if "伤药" in sess["items"]:
                    dhp += 2
                    sess["items"].remove("伤药")
            if item == "boat_paid":
                if "铜币" in sess["items"]:
                    sess["items"].remove("铜币")
            elif item and item not in sess["items"]:
                sess["items"].append(item)
            sess["hp"] += dhp
            sess["steps"] += 1
            sess["node"] = nxt
            if sess["hp"] <= 0 and not ADVENTURE[nxt].get("ending"):
                sess["node"] = "ending_dead"
            sess["at"] = time.time()
            return _adv_render(sess)
        return T["usage_adv"]
    return result(with_state(fn), prompt_cmd=CMD_OF["adventure"])


# ---------------- 背单词卡 ----------------
VOCAB_JA = [
    ("ありがとう", "arigatou", "谢谢"), ("おはよう", "ohayou", "早上好"),
    ("こんにちは", "konnichiwa", "你好（白天）"), ("すみません", "sumimasen", "不好意思/打扰了"),
    ("お願いします", "onegai shimasu", "拜托了"), ("大丈夫", "daijoubu", "没关系"),
    ("頑張って", "ganbatte", "加油"), ("美味しい", "oishii", "好吃"),
    ("可愛い", "kawaii", "可爱"), ("嬉しい", "ureshii", "高兴"),
    ("悲しい", "kanashii", "悲伤"), ("忙しい", "isogashii", "忙碌"),
    ("暑い", "atsui", "热（天气）"), ("寒い", "samui", "冷（天气）"),
    ("新しい", "atarashii", "新的"), ("古い", "furui", "旧的"),
    ("大きい", "ookii", "大的"), ("小さい", "chiisai", "小的"),
    ("高い", "takai", "高的/贵的"), ("安い", "yasui", "便宜的"),
    ("学校", "gakkou", "学校"), ("先生", "sensei", "老师"),
    ("友達", "tomodachi", "朋友"), ("家族", "kazoku", "家人"),
    ("電車", "densha", "电车"), ("飛行機", "hikouki", "飞机"),
    ("天気", "tenki", "天气"), ("雨", "ame", "雨"), ("雪", "yuki", "雪"),
    ("海", "umi", "海"), ("山", "yama", "山"), ("川", "kawa", "河"),
    ("桜", "sakura", "樱花"), ("猫", "neko", "猫"), ("犬", "inu", "狗"),
    ("鳥", "tori", "鸟"), ("魚", "sakana", "鱼"), ("肉", "niku", "肉"),
    ("野菜", "yasai", "蔬菜"), ("果物", "kudamono", "水果"),
    ("お茶", "ocha", "茶"), ("コーヒー", "koohii", "咖啡"),
    ("本", "hon", "书"), ("映画", "eiga", "电影"), ("音楽", "ongaku", "音乐"),
    ("ゲーム", "geemu", "游戏"), ("写真", "shashin", "照片"),
    ("旅行", "ryokou", "旅行"), ("仕事", "shigoto", "工作"),
    ("勉強", "benkyou", "学习"), ("運動", "undou", "运动"),
    ("今日", "kyou", "今天"), ("明日", "ashita", "明天"),
    ("昨日", "kinou", "昨天"), ("今", "ima", "现在"),
    ("ここ", "koko", "这里"), ("そこ", "soko", "那里"),
    ("誰", "dare", "谁"), ("何", "nani", "什么"),
    ("いつ", "itsu", "什么时候"), ("どこ", "doko", "哪里"),
    ("なぜ", "naze", "为什么"), ("どう", "dou", "怎样"),
    ("好き", "suki", "喜欢"), ("嫌い", "kirai", "讨厌"),
    ("上手", "jouzu", "擅长"), ("下手", "heta", "不擅长"),
    ("元気", "genki", "精神/健康"), ("静か", "shizuka", "安静"),
    ("賑やか", "nigiyaka", "热闹"), ("便利", "benri", "方便"),
    ("有名", "yuumei", "有名"), ("大切", "taisetsu", "重要/珍惜"),
]
VOCAB_EN = [
    ("apple", "/ˈæpl/", "苹果"), ("banana", "/bəˈnɑːnə/", "香蕉"),
    ("cat", "/kæt/", "猫"), ("dog", "/dɒɡ/", "狗"),
    ("book", "/bʊk/", "书"), ("school", "/skuːl/", "学校"),
    ("friend", "/frend/", "朋友"), ("family", "/ˈfæməli/", "家人"),
    ("water", "/ˈwɔːtə/", "水"), ("food", "/fuːd/", "食物"),
    ("music", "/ˈmjuːzɪk/", "音乐"), ("movie", "/ˈmuːvi/", "电影"),
    ("game", "/ɡeɪm/", "游戏"), ("travel", "/ˈtrævl/", "旅行"),
    ("work", "/wɜːk/", "工作"), ("study", "/ˈstʌdi/", "学习"),
    ("happy", "/ˈhæpi/", "快乐的"), ("sad", "/sæd/", "悲伤的"),
    ("big", "/bɪɡ/", "大的"), ("small", "/smɔːl/", "小的"),
    ("fast", "/fɑːst/", "快的"), ("slow", "/sləʊ/", "慢的"),
    ("hot", "/hɒt/", "热的"), ("cold", "/kəʊld/", "冷的"),
    ("new", "/njuː/", "新的"), ("old", "/əʊld/", "旧的/老的"),
    ("good", "/ɡʊd/", "好的"), ("bad", "/bæd/", "坏的"),
    ("beautiful", "/ˈbjuːtɪfl/", "美丽的"), ("cute", "/kjuːt/", "可爱的"),
    ("morning", "/ˈmɔːnɪŋ/", "早晨"), ("night", "/naɪt/", "夜晚"),
    ("today", "/təˈdeɪ/", "今天"), ("tomorrow", "/təˈmɒrəʊ/", "明天"),
    ("yesterday", "/ˈjestədeɪ/", "昨天"), ("now", "/naʊ/", "现在"),
    ("here", "/hɪə/", "这里"), ("there", "/ðeə/", "那里"),
    ("who", "/huː/", "谁"), ("what", "/wɒt/", "什么"),
    ("when", "/wen/", "什么时候"), ("where", "/weə/", "哪里"),
    ("why", "/waɪ/", "为什么"), ("how", "/haʊ/", "怎样"),
    ("like", "/laɪk/", "喜欢"), ("love", "/lʌv/", "爱"),
    ("want", "/wɒnt/", "想要"), ("need", "/niːd/", "需要"),
    ("go", "/ɡəʊ/", "去"), ("come", "/kʌm/", "来"),
    ("see", "/siː/", "看见"), ("hear", "/hɪə/", "听见"),
    ("speak", "/spiːk/", "说"), ("listen", "/ˈlɪsn/", "听"),
    ("read", "/riːd/", "读"), ("write", "/raɪt/", "写"),
    ("eat", "/iːt/", "吃"), ("drink", "/drɪŋk/", "喝"),
    ("sleep", "/sliːp/", "睡觉"), ("run", "/rʌn/", "跑"),
    ("walk", "/wɔːk/", "走"), ("play", "/pleɪ/", "玩"),
    ("sing", "/sɪŋ/", "唱歌"), ("dance", "/dɑːns/", "跳舞"),
    ("smile", "/smaɪl/", "微笑"), ("laugh", "/lɑːf/", "大笑"),
    ("dream", "/driːm/", "梦想/梦"), ("hope", "/həʊp/", "希望"),
    ("star", "/stɑː/", "星星"), ("moon", "/muːn/", "月亮"),
    ("sun", "/sʌn/", "太阳"), ("sky", "/skaɪ/", "天空"),
    ("sea", "/siː/", "海"), ("mountain", "/ˈmaʊntɪn/", "山"),
]


def make_apkg(words, deck_name):
    """最小 Anki .apkg: zip(collection.anki2 sqlite + media)。"""
    tmpdir = os.path.join(ARCHIVE_DIR, f"apkg_{uuid.uuid4().hex[:8]}")
    os.makedirs(tmpdir, exist_ok=True)
    db_path = os.path.join(tmpdir, "collection.anki2")
    con = sqlite3.connect(db_path)
    cur = con.cursor()
    cur.executescript("""
    CREATE TABLE col (id integer primary key, crt integer not null,
      mod integer not null, scm integer not null, ver integer not null,
      dty integer not null, usn integer not null, ls integer not null,
      conf text not null, models text not null, decks text not null,
      dconf text not null, tags text not null);
    CREATE TABLE notes (id integer primary key, guid text not null,
      mid integer not null, mod integer not null, usn integer not null,
      tags text not null, flds text not null, sfld integer not null,
      csum integer not null, flags integer not null, data text not null);
    CREATE TABLE cards (id integer primary key, nid integer not null,
      did integer not null, ord integer not null, mod integer not null,
      usn integer not null, type integer not null, queue integer not null,
      due integer not null, ivl integer not null, factor integer not null,
      reps integer not null, lapses integer not null, left integer not null,
      odue integer not null, odid integer not null, flags integer not null,
      data text not null);
    CREATE TABLE revlog (id integer primary key, cid integer not null,
      usn integer not null, ease integer not null, ivl integer not null,
      lastIvl integer not null, factor integer not null,
      time integer not null, type integer not null);
    CREATE TABLE graves (usn integer not null, oid integer not null,
      type integer not null);
    """)
    now_ms = int(time.time() * 1000)
    model_id = 1700000000001
    deck_id = 1700000000002
    models = {str(model_id): {
        "id": model_id, "name": "RuiNyan Vocab", "type": 0, "mod": now_ms // 1000,
        "usn": -1, "sortf": 0, "did": deck_id,
        "tmpls": [{"name": "Card 1", "ord": 0,
                   "qfmt": "{{Front}}", "afmt": "{{FrontSide}}<hr id=answer>{{Back}}",
                   "bqfmt": "", "bafmt": "", "did": None}],
        "flds": [{"name": "Front", "ord": 0, "sticky": False, "rtl": False,
                  "font": "Arial", "size": 20},
                 {"name": "Back", "ord": 1, "sticky": False, "rtl": False,
                  "font": "Arial", "size": 20}],
        "css": ".card{font-family:arial;font-size:20px;text-align:center;}",
        "latexPre": "", "latexPost": "", "req": [[0, "any", [0]]]}}
    decks = {str(deck_id): {"id": deck_id, "name": deck_name,
                            "mod": now_ms // 1000, "usn": -1, "lrnToday": [0, 0],
                            "revToday": [0, 0], "newToday": [0, 0],
                            "timeToday": [0, 0], "collapsed": False,
                            "browserCollapsed": False, "desc": "",
                            "dyn": 0, "conf": 1, "extendNew": 0,
                            "extendRev": 0}}
    cur.execute("INSERT INTO col VALUES (1,?,?,?,?,?,?,?,?,?,?,?,?)",
                (now_ms // 1000, now_ms, now_ms, 11, 0, 0, 0,
                 json.dumps({"nextPos": 1, "estTimes": True,
                             "activeDecks": [deck_id], "sortType": "noteFld",
                             "timeLim": 0, "sortBackwards": False,
                             "addToCur": True, "curDeck": deck_id,
                             "newBury": True, "newSpread": 0, "dueCounts": True,
                             "curModel": str(model_id), "collapseTime": 1200}),
                 json.dumps(models), json.dumps(decks),
                 json.dumps({"1": {"id": 1, "name": "Default", "replayq": True,
                                   "lapse": {"leechFails": 8, "minInt": 1,
                                             "delays": [10], "leechAction": 0,
                                             "mult": 0},
                                   "rev": {"perDay": 200, "fuzz": 0.05,
                                           "ivlFct": 1, "maxIvl": 36500,
                                           "ease4": 1.3, "bury": True,
                                           "minSpace": 1},
                                   "timer": 0, "maxTaken": 60, "usn": 0,
                                   "new": {"perDay": 20, "delays": [1, 10],
                                           "separate": True, "ints": [1, 4, 7],
                                           "initialFactor": 2500, "bury": True,
                                           "order": 1},
                                   "mod": 0, "autoplay": True}}),
                 json.dumps({})))
    for i, (word, reading, meaning) in enumerate(words):
        front = word
        back = f"{reading}<br>{meaning}"
        flds = front + "\x1f" + back
        csum = int(hashlib.sha1(front.encode()).hexdigest()[:8], 16)
        guid = base64.b64encode(hashlib.sha256(
            (deck_name + word).encode()).digest()[:8]).decode()[:10]
        nid = now_ms + i * 2
        cur.execute("INSERT INTO notes VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (nid, guid, model_id, now_ms // 1000, -1, "", flds,
                     front, csum, 0, ""))
        cur.execute("INSERT INTO cards VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,"
                    "?,?,?,?,?)",
                    (nid + 1, nid, deck_id, 0, now_ms // 1000, -1, 0, 0,
                     i + 1, 0, 0, 0, 0, 0, 0, 0, 0, ""))
    con.commit()
    con.close()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(db_path, "collection.anki2")
        z.writestr("media", "{}")
    try:
        os.remove(db_path)
        os.rmdir(tmpdir)
    except Exception:
        pass
    return buf.getvalue()


def cmd_vocab(ctx, arg):
    lang, T = lang_of(ctx), TEXTS[lang_of(ctx)]
    a = (arg or "").strip()
    if a.lower() in HELP_WORDS:
        return result(T["usage_vocab"], prompt_cmd=CMD_OF["vocab"])
    low = a.lower()
    which = "ja" if re.search(r"日语|日語|日本語|日文|japanese|ja\b", low) \
        else "en" if re.search(r"英语|英語|英文|english|en\b", low) else None
    words = VOCAB_JA if which == "ja" else VOCAB_EN
    lang_name = "日语" if which == "ja" else "英语"
    if re.search(r"导出|匯出|書き出し|export", low):
        if not which:
            which, words, lang_name = "ja", VOCAB_JA, "日语"
        m = re.search(r"\d+", a)
        n = max(5, min(len(words), int(m.group()) if m else 20))
        picked = words[:n]
        try:
            apkg = make_apkg(picked, f"锐喵{lang_name}单词")
            tsv = "\n".join(f"{w}\t{r} {m_}" for w, r, m_ in picked) + "\n"
            bundle = io.BytesIO()
            with zipfile.ZipFile(bundle, "w", zipfile.ZIP_DEFLATED) as z:
                z.writestr(f"ruimiao-{which}-vocab.apkg", apkg)
                z.writestr(f"ruimiao-{which}-vocab.tsv", tsv)
            path = save_out(bundle.getvalue(),
                            f"vocab_{which}_{n}.zip")
        except Exception:
            return result(T["fail"])
        return result(T["vocab_export_done"].format(lang=lang_name, n=n),
                      file_path=path)
    if not which:
        return result(T["usage_vocab"], prompt_cmd=CMD_OF["vocab"])
    if re.search(r"今日|今天|today", low):
        seed = int(datetime.now(TZ).strftime("%Y%m%d")) + (0 if which == "ja" else 7)
        rng = random.Random(seed)
        picked = rng.sample(words, 5)
        lines = [f"📚 {lang_name}今日5词"]
        for w, r, m_ in picked:
            lines.append(f"· {w}（{r}）— {m_}")
        lines.append("导出卡包：/背单词 导出 " + lang_name + " 20")
        return result("\n".join(lines))
    rng = random.Random(f"vocab|{ctx.get('uid')}|{time.time()}")
    w, r, m_ = rng.choice(words)
    return result(f"📚 {lang_name}单词卡\n{w}\n{r}\n{m_}\n"
                  "（再来一张发 /背单词 " + lang_name + "）")


# ---------------- 猜歌听音版 ----------------
# 公有领域旋律: [(midi, beats)] 主题句
SONG_MELODIES = {
    "小星星": [(60, 1), (60, 1), (67, 1), (67, 1), (69, 1), (69, 1), (67, 2),
               (65, 1), (65, 1), (64, 1), (64, 1), (62, 1), (62, 1), (60, 2)],
    "两只老虎": [(60, 1), (62, 1), (64, 1), (60, 1), (60, 1), (62, 1),
                 (64, 1), (60, 1), (64, 1), (65, 1), (67, 2)],
    "生日快乐": [(67, .75), (67, .25), (69, 1), (67, 1), (72, 1), (71, 2),
                 (67, .75), (67, .25), (69, 1), (67, 1), (74, 1), (72, 2)],
    "欢乐颂": [(64, 1), (64, 1), (65, 1), (67, 1), (67, 1), (65, 1),
               (64, 1), (62, 1), (60, 1), (60, 1), (62, 1), (64, 1),
               (64, 1.5), (62, .5), (62, 2)],
    "茉莉花": [(64, 1), (67, 1), (69, 1), (72, 1), (69, 1), (67, 1),
               (64, 2), (62, 1), (64, 1), (67, 2)],
    "铃儿响叮当": [(64, 1), (64, 1), (64, 2), (64, 1), (64, 1), (64, 2),
                   (64, 1), (67, 1), (60, 1.5), (62, .5), (64, 4)],
    "新年好": [(60, 1), (60, 1), (60, 1), (60, 1), (64, 1), (64, 1),
               (64, 2), (64, 1), (64, 1), (64, 1), (64, 1), (67, 1),
               (67, 1), (67, 2)],
    "粉刷匠": [(67, 1), (64, 1), (64, 1), (67, 1), (64, 1), (64, 1),
               (62, 1), (64, 1), (65, 1), (62, 2)],
    "找朋友": [(60, 1), (64, 1), (67, 1), (67, 1), (69, 1), (67, 1),
               (64, 2), (62, 1), (64, 1), (65, 1), (64, 2)],
    "洋娃娃和小熊跳舞": [(60, 1), (64, 1), (67, 1), (72, 1), (71, 1),
                         (69, 1), (67, 2), (69, 1), (67, 1), (65, 1),
                         (64, 2)],
}
SONG_ALIASES = {"小星星": ["小星星", "一闪一闪亮晶晶", "twinkle"],
                "两只老虎": ["两只老虎", "两只老虎跑得快"],
                "生日快乐": ["生日快乐", "生日歌", "happy birthday"],
                "欢乐颂": ["欢乐颂", "欢乐颂歌"],
                "茉莉花": ["茉莉花"],
                "铃儿响叮当": ["铃儿响叮当", "jingle bells"],
                "新年好": ["新年好", "新年快乐"],
                "粉刷匠": ["粉刷匠", "我是一个粉刷匠"],
                "找朋友": ["找朋友", "找呀找呀找朋友"],
                "洋娃娃和小熊跳舞": ["洋娃娃和小熊跳舞", "洋娃娃"]}


def cmd_songguess(ctx, arg):
    """听音版: arg 以 听音 开头 (dispatch 转入)。"""
    lang, T = lang_of(ctx), TEXTS[lang_of(ctx)]
    a = re.sub(r"^听音\s*", "", (arg or "").strip())
    scope = _scope(ctx)
    if a in ("", "开局", "開始", "开始", "start", "来一首", "出题"):
        rng = random.Random(f"song|{scope}|{time.time()}")
        title = rng.choice(list(SONG_MELODIES))

        def fn(state):
            state.setdefault("songguess", {})[scope] = {
                "title": title, "hints": 0, "at": time.time(),
                "scores": (state.get("songguess", {}).get(scope) or {})
                .get("scores", {})}
        with_state(fn)
        # 旋律合成走 light_media 异步队列
        try:
            import light_media
            accepted = light_media.enqueue_audio(
                ctx, "melody", {"title": title,
                                "notes": SONG_MELODIES[title]})
            text = accepted.get("text") or ""
        except Exception:
            text = ""
        return result("🎵 听音猜歌开局！旋律马上发，听完猜歌名："
                      "/猜歌 听音猜 <歌名>（提示：/猜歌 听音提示）"
                      + ("\n" + text if text else ""))
    if a.startswith(("猜", "guess")):
        guess = re.sub(r"^(猜|guess)\s*[:：]?\s*", "", a).strip().lower()

        def fn(state):
            sess = (state.get("songguess") or {}).get(scope)
            if not sess:
                return "还没开局。/猜歌 听音 开局。"
            title = sess["title"]
            if any(guess == al.lower() or al.lower() in guess
                   for al in SONG_ALIASES[title]):
                scores = sess.setdefault("scores", {})
                uid = str(ctx.get("uid") or "anon")
                scores[uid] = scores.get(uid, 0) + max(1, 3 - sess["hints"])
                state["songguess"].pop(scope, None)
                return (f"🎉 猜对啦！就是《{title}》"
                        f"（{ctx.get('name', '群友')} +{max(1, 3 - sess['hints'])}分）\n"
                        "/猜歌 听音 开局 再来一首")
            return "不对哦，再听听想想。/猜歌 听音提示 要线索。"
        return result(with_state(fn))
    if a in ("提示", "hint", "ヒント"):
        def fn(state):
            sess = (state.get("songguess") or {}).get(scope)
            if not sess:
                return "还没开局。/猜歌 听音 开局。"
            sess["hints"] += 1
            title = sess["title"]
            if sess["hints"] == 1:
                return f"💡 提示：歌名 {len(title)} 个字。"
            if sess["hints"] == 2:
                return f"💡 提示：第一个字是「{title[0]}」。"
            return f"💡 提示：歌名是「{title[0]}{'＊' * (len(title) - 2)}{title[-1]}」。"
        return result(with_state(fn))
    if a in ("结束", "結束", "終了", "end", "揭晓"):
        def fn(state):
            sess = (state.get("songguess") or {}).pop(scope, None)
            if not sess:
                return "还没开局。"
            return f"🎵 揭晓：是《{sess['title']}》。/猜歌 听音 开局 再来。"
        return result(with_state(fn))
    return result("🎵 听音猜歌：/猜歌 听音 开局 出题，/猜歌 听音猜 <歌名>，"
                  "/猜歌 听音提示，/猜歌 听音结束。文字版发 /猜歌 开局。")


HANDLERS = {"tools": cmd_tools, "unit": cmd_unit, "chart": cmd_chart,
            "qrdec": cmd_qrdec, "barcode": cmd_barcode,
            "couplet": cmd_couplet, "doggerel": cmd_doggerel,
            "random": cmd_random, "adventure": cmd_adventure,
            "vocab": cmd_vocab, "songguess": cmd_songguess}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("sub")
    p.add_argument("--ctx", default="{}")
    p.add_argument("--arg", default="")
    p.add_argument("--out", default="")
    a = p.parse_args()
    if a.sub == "selfcheck":
        checks = {}
        try:
            import PIL  # noqa
            checks["pillow"] = True
        except Exception:
            checks["pillow"] = False
        checks["vocab_ja"] = len(VOCAB_JA)
        checks["vocab_en"] = len(VOCAB_EN)
        checks["adventure_nodes"] = len(ADVENTURE)
        checks["songs"] = len(SONG_MELODIES)
        print(json.dumps({"ok": checks["pillow"], "checks": checks},
                         ensure_ascii=False))
        return
    if a.sub == "process":
        # 本地直测: process --arg 'qrdec /path/a.png' / 'chart 柱状 苹果3'
        parts = a.arg.strip().split(None, 1)
        sub = parts[0] if parts else ""
        rest = parts[1] if len(parts) > 1 else ""
        ctx = {"platform": "qq", "group_key": "test", "uid": "test",
               "name": "测试", "menu_lang": "zh"}
        if sub == "qrdec" and os.path.isfile(rest):
            ctx["attachments"] = [{"path": rest,
                                   "filename": os.path.basename(rest)}]
            rest = ""
        if sub not in HANDLERS:
            print(json.dumps({"ok": False, "error": "unknown sub"},
                             ensure_ascii=False))
            return
        print(json.dumps(HANDLERS[sub](ctx, rest), ensure_ascii=False))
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
            print(f"light_tools {a.sub} error: {type(e).__name__} {e}",
                  file=sys.stderr)
        return
    print(json.dumps({"ok": False, "error": "unknown sub"},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
