#!/usr/bin/env python3
"""像素画/ASCII + 图片滤镜 + 表情包 + GIF文字弹跳
(2026-12-22 本地轻量清单第三批)。

/像素画 [名字|粗|细|ascii]: 头像/图片转像素风 (QQ 官方拿不到头像,
  用本地头像库存按名字查, 或带图/引用图发; TG/DC 可 @人用对方头像),
  ascii 模式出字符画文本。
/滤镜 胶片|漫画网点|故障|老照片|随机: 给图片套滤镜 (Pillow 本地)。
/表情包 文字: 图片加字 (上/下/中间), 没图做文字卡; /表情包 拼图
  多图拼格, /表情包 九宫格 单图切九宫格。
/动图 [抖动|彩虹] 文字: GIF 文字弹跳表情。

用法: 带图发指令、先发指令再发图 (10 分钟追问, 参数先存本地),
或先发图再喊指令 (QQ 用同群同一人最近一张, 30 分钟内, 回复注明)。
纯本地 Pillow, 秒回不进队列; 纯本地/非智能体模式可直接用。
所有人可用, 每人冷却 10 秒 (指定的人不受限)。
只认桥接已下载到本地的附件路径, 不认参数里的路径。
"""
import argparse, colorsys, fcntl, hashlib, io, json, math, os, random, re
import sys, time, urllib.request, uuid
from datetime import datetime
from zoneinfo import ZoneInfo

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root
_CORE_DIR = os.path.dirname(os.path.abspath(__file__))
if _CORE_DIR not in sys.path:
    sys.path.insert(0, _CORE_DIR)  # 兄弟脚本同在 core/
DATA = os.environ.get("QQ_DATA_DIR") or os.path.join(BASE, "data")
STATE_PATH = os.environ.get("IMAGE_TOOLS_STATE_PATH") or os.path.join(
    DATA, "image_tools_state.json")
ARCHIVE_DIR = os.environ.get("IMAGE_TOOLS_ARCHIVE_DIR") or os.path.join(
    DATA, "image_tools_archive")
GROUP_IMAGES = os.path.join(DATA, "group_images.jsonl")
AVATAR_INDEX = os.environ.get("AVATAR_INDEX_PATH") or os.path.join(
    DATA, "reference", "avatar_index.json")
TZ = ZoneInfo("Asia/Shanghai")
COOLDOWN_SECS = 10
MAX_INPUT_BYTES = 20 * 1024 * 1024
RECENT_IMAGE_SECS = 1800
FONT_CANDIDATES = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}

TEXTS = {
    "zh": {
        "usage_pixel": ("把头像/图片发我就行（10分钟内有效），我转像素风。\n"
                        "· 也可以 /像素画 名字（本地存过头像的群友）、@群友发 /像素画\n"
                        "· 粗细：/像素画 粗、/像素画 细；字符画：/像素画 ascii"),
        "usage_filter": ("想套哪个滤镜？回名字就行，再把图发我（10分钟内有效）：\n"
                         "· 胶片 / 漫画网点 / 故障 / 老照片 / 随机\n"
                         "· 也可以带图直接发 /滤镜 胶片"),
        "usage_meme": ("想做啥表情包？直接回文字就行（10分钟内有效）：\n"
                       "· 加字：带图发 /表情包 今天也要加油（可加 上/中间，默认下）\n"
                       "· 没图回文字，我做文字卡；拼图：多图发 /表情包 拼图\n"
                       "· 九宫格：单图发 /表情包 九宫格；动图发 /动图 加油"),
        "usage_bounce": ("想让哪句话弹跳？直接回文字就行（10分钟内有效）：\n"
                         "· 比如「加油」「冲冲冲」；/动图 抖动 文字 是抖动版\n"
                         "· /动图 彩虹 文字 是彩虹变色版"),
        "need_image": "没拿到图。把图发我就行（10分钟内有效），或者带图再发一次指令。",
        "no_avatar": "本地没存「{name}」的头像（QQ官方机器人拿不到头像）。把他的头像保存发我一张就行（10分钟内有效），我转像素风。",
        "unknown_filter": "「{arg}」这个滤镜我还没有。有的：胶片/漫画网点/故障/老照片/随机，回一个再发图。",
        "cooldown": "刚做过一张啦，歇会儿，{secs}秒后再喊我。",
        "bad_image": "这张图我打不开（{name}），换一张 jpg/png 发我试试。",
        "too_big": "图太大了（{mb}MB，上限20MB），压一下再发我。",
        "pillow_missing": "本地 Pillow 没装好，找主人看一下 image-tools 说明。",
        "fail": "这张没做成，生成出错了，稍后再试。",
        "done_pixel": "🎨 像素画好了（{cells}格）",
        "done_ascii": "🎨 字符画好了：\n```\n{art}\n```",
        "done_filter": "🎞️ {name}滤镜好了",
        "done_meme": "🖼️ 表情包好了",
        "done_collage": "🖼️ 拼好了（{n}张）",
        "done_nine": "🖼️ 九宫格切好了",
        "done_bounce": "🎞️ 动图好了：{text}",
        "recent_note": "（用的是你最近发的那张图）",
        "filter_names": {"film": "胶片", "halftone": "漫画网点",
                         "glitch": "故障", "old": "老照片"},
    },
    "zh-tw": {
        "usage_pixel": ("把頭像/圖片發我就行（10分鐘內有效），我轉像素風。\n"
                        "· 也可以 /像素畫 名字（本地存過頭像的群友）、@群友發 /像素畫\n"
                        "· 粗細：/像素畫 粗、/像素畫 細；字符畫：/像素畫 ascii"),
        "usage_filter": ("想套哪個濾鏡？回名字就行，再把圖發我（10分鐘內有效）：\n"
                         "· 膠片 / 漫畫網點 / 故障 / 老照片 / 隨機\n"
                         "· 也可以帶圖直接發 /濾鏡 膠片"),
        "usage_meme": ("想做啥表情包？直接回文字就行（10分鐘內有效）：\n"
                       "· 加字：帶圖發 /表情包 今天也要加油（可加 上/中間，預設下）\n"
                       "· 沒圖回文字，我做文字卡；拼圖：多圖發 /表情包 拼圖\n"
                       "· 九宮格：單圖發 /表情包 九宮格；動圖發 /動圖 加油"),
        "usage_bounce": ("想讓哪句話彈跳？直接回文字就行（10分鐘內有效）：\n"
                         "· 比如「加油」「衝衝衝」；/動圖 抖動 文字 是抖動版\n"
                         "· /動圖 彩虹 文字 是彩虹變色版"),
        "need_image": "沒拿到圖。把圖發我就行（10分鐘內有效），或者帶圖再發一次指令。",
        "no_avatar": "本地沒存「{name}」的頭像（QQ官方機器人拿不到頭像）。把他的頭像保存發我一張就行（10分鐘內有效），我轉像素風。",
        "unknown_filter": "「{arg}」這個濾鏡我還沒有。有的：膠片/漫畫網點/故障/老照片/隨機，回一個再發圖。",
        "cooldown": "剛做過一張啦，歇會兒，{secs}秒後再喊我。",
        "bad_image": "這張圖我打不開（{name}），換一張 jpg/png 發我試試。",
        "too_big": "圖太大了（{mb}MB，上限20MB），壓一下再發我。",
        "pillow_missing": "本地 Pillow 沒裝好，找主人看一下 image-tools 說明。",
        "fail": "這張沒做成，生成出錯了，稍後再試。",
        "done_pixel": "🎨 像素畫好了（{cells}格）",
        "done_ascii": "🎨 字符畫好了：\n```\n{art}\n```",
        "done_filter": "🎞️ {name}濾鏡好了",
        "done_meme": "🖼️ 表情包好了",
        "done_collage": "🖼️ 拼好了（{n}張）",
        "done_nine": "🖼️ 九宮格切好了",
        "done_bounce": "🎞️ 動圖好了：{text}",
        "recent_note": "（用的是你最近發的那張圖）",
        "filter_names": {"film": "膠片", "halftone": "漫畫網點",
                         "glitch": "故障", "old": "老照片"},
    },
    "ja": {
        "usage_pixel": ("アイコン/画像を送ってね（10分以内有効）、ドット絵にするよ。\n"
                        "· /ドット絵 名前（保存済みアイコン）や @メンバー で /ドット絵 もOK\n"
                        "· 粗さ：/ドット絵 粗い、/ドット絵 細かい；文字絵：/ドット絵 ascii"),
        "usage_filter": ("どのフィルターにする？名前を送ってから画像を送ってね（10分以内有効）：\n"
                         "· フィルム / 漫画ドット / グリッチ / 古い写真 / ランダム\n"
                         "· 画像付きで /フィルター フィルム でもOK"),
        "usage_meme": ("どんなスタンプにする？文字をそのまま送ってね（10分以内有効）：\n"
                       "· 文字入れ：画像付きで /スタンプ作成 今日もがんばろう（上/真ん中指定可、既定は下）\n"
                       "· 画像なしなら文字カード；コラージュ：複数画像で /スタンプ作成 コラージュ\n"
                       "· 9分割：1枚で /スタンプ作成 9分割；動く文字は /文字アニメ がんばれ"),
        "usage_bounce": ("どの言葉を跳ねさせる？文字をそのまま送ってね（10分以内有効）：\n"
                         "· 例「がんばれ」；/文字アニメ 震える 文字 は震える版\n"
                         "· /文字アニメ 虹 文字 は虹色版"),
        "need_image": "画像が届いてない。画像を送ってね（10分以内有効）。",
        "no_avatar": "「{name}」のアイコンは保存されてないや。アイコン画像を1枚送ってね（10分以内有効）、ドット絵にするよ。",
        "unknown_filter": "「{arg}」フィルターはまだないや。あるのは：フィルム/漫画ドット/グリッチ/古い写真/ランダム。",
        "cooldown": "さっき作ったばかり、{secs}秒待ってね。",
        "bad_image": "この画像は開けなかった（{name}）。jpg/pngで送り直してね。",
        "too_big": "画像が大きすぎ（{mb}MB、上限20MB）。小さくして送ってね。",
        "pillow_missing": "ローカルPillowが未導入みたい。管理人さんに確認してね。",
        "fail": "作れなかった、生成でエラーみたい。後でまた試してね。",
        "done_pixel": "🎨 ドット絵できた（{cells}マス）",
        "done_ascii": "🎨 文字絵できた：\n```\n{art}\n```",
        "done_filter": "🎞️ {name}フィルターできた",
        "done_meme": "🖼️ スタンプできた",
        "done_collage": "🖼️ コラージュできた（{n}枚）",
        "done_nine": "🖼️ 9分割できた",
        "done_bounce": "🎞️ 文字アニメできた：{text}",
        "recent_note": "（直近に送った画像を使った）",
        "filter_names": {"film": "フィルム", "halftone": "漫画ドット",
                         "glitch": "グリッチ", "old": "古い写真"},
    },
    "en": {
        "usage_pixel": ("Send me an avatar/image (valid 10 min) and I'll pixelate it.\n"
                        "· Or /pixel <name> (stored avatars), or @ someone with /pixel\n"
                        "· Size: /pixel coarse, /pixel fine; ASCII art: /pixel ascii"),
        "usage_filter": ("Which filter? Reply with a name, then send the image (valid 10 min):\n"
                         "· film / halftone / glitch / old photo / random\n"
                         "· Or attach an image: /filter film"),
        "usage_meme": ("What meme? Just reply with text (valid 10 min):\n"
                       "· Caption: attach an image, /meme keep going today (top/middle ok, default bottom)\n"
                       "· No image = text card; collage: multiple images + /meme collage\n"
                       "· Nine-grid: one image + /meme nine; animated text: /bounce go go"),
        "usage_bounce": ("Which words should bounce? Just reply with text (valid 10 min):\n"
                         "· e.g. \"go go\"; /bounce shake <text> shakes\n"
                         "· /bounce rainbow <text> cycles colors"),
        "need_image": "No image received. Send me the image (valid 10 min), or resend the command with it attached.",
        "no_avatar": "I don't have \"{name}\"'s avatar stored. Send me their avatar image (valid 10 min) and I'll pixelate it.",
        "unknown_filter": "I don't have a \"{arg}\" filter yet. Available: film/halftone/glitch/old photo/random.",
        "cooldown": "Just made one — try again in {secs}s.",
        "bad_image": "I couldn't open that image ({name}) — try a jpg/png.",
        "too_big": "Image too big ({mb}MB, max 20MB) — shrink it and resend.",
        "pillow_missing": "Local Pillow isn't installed — ask the owner to check the image-tools notes.",
        "fail": "That one didn't work out — generation error. Try later.",
        "done_pixel": "🎨 Pixel art ready ({cells} cells)",
        "done_ascii": "🎨 ASCII art ready:\n```\n{art}\n```",
        "done_filter": "🎞️ {name} filter ready",
        "done_meme": "🖼️ Meme ready",
        "done_collage": "🖼️ Collage ready ({n} images)",
        "done_nine": "🖼️ Nine-grid ready",
        "done_bounce": "🎞️ Bounce GIF ready: {text}",
        "recent_note": "(used the image you just sent)",
        "filter_names": {"film": "Film", "halftone": "Halftone",
                         "glitch": "Glitch", "old": "Old photo"},
    },
}
CMD_OF = {"pixel": "像素画", "filter": "滤镜", "meme": "表情包",
          "bounce": "动图"}
HELP_WORDS = ("", "帮助", "說明", "说明", "help", "ヘルプ", "菜单", "選單",
              "列表", "list")

FILTER_ALIASES = [
    ("film", ("胶片", "膠片", "フィルム", "film", "复古胶片", "电影感")),
    ("halftone", ("漫画网点", "漫畫網點", "网点", "網點", "漫画ドット",
                  "ドット", "halftone", "漫画", "漫畫")),
    ("glitch", ("故障", "グリッチ", "glitch", "故障风", "rgb偏移")),
    ("old", ("老照片", "古い写真", "old photo", "old", "怀旧", "懷舊",
             " sepia", "复古")),
]


def lang_of(ctx):
    try:
        import sing
        lang = sing.lang_of(ctx)
    except Exception:
        lang = ctx.get("trigger_lang") or ctx.get("menu_lang") or "zh"
    return lang if lang in TEXTS else "zh"


def get_font(size):
    from PIL import ImageFont
    for p in FONT_CANDIDATES:
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                continue
    return ImageFont.load_default()


# ---------------- 状态 (冷却 + 追问待处理) ----------------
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


def _pend_key(ctx):
    return f"{ctx.get('platform')}:{ctx.get('group_key')}:{ctx.get('uid')}"


def save_pending(ctx, kind, arg, images):
    def fn(state):
        pend = state.setdefault("pending", {})
        pend[_pend_key(ctx)] = {"kind": kind, "arg": arg or "",
                                "images": images or [], "at": time.time()}
        for k in [k for k, v in pend.items()
                  if time.time() - float(v.get("at") or 0) > 900]:
            del pend[k]
    with_state(fn)


def take_pending(ctx, kind):
    def fn(state):
        pend = state.get("pending") or {}
        rec = pend.get(_pend_key(ctx))
        if rec and rec.get("kind") == kind:
            pend.pop(_pend_key(ctx), None)
            return rec
        return None
    rec = with_state(fn)
    if rec and time.time() - float(rec.get("at") or 0) <= 900:
        return rec
    return None


def cooldown_left(ctx):
    if ctx.get("rule_break") or ctx.get("is_owner"):
        return 0
    uid = str(ctx.get("uid") or "anon")
    now = time.time()

    def fn(state):
        users = state.setdefault("users", {})
        last = float((users.get(uid) or {}).get("last") or 0)
        if now - last < COOLDOWN_SECS:
            return int(COOLDOWN_SECS - (now - last)) + 1
        users[uid] = {"last": now}
        if len(users) > 500:  # 顺手清旧, 防无限涨
            for k in sorted(users, key=lambda k: users[k].get("last", 0))[:200]:
                users.pop(k, None)
        return 0
    return with_state(fn)


# ---------------- 取图 ----------------
def _ext(path):
    return os.path.splitext(str(path or ""))[1].lower()


def pick_images(ctx):
    """桥接已下载附件 (当前 > 引用) 里的图片路径列表, 去重保序。"""
    out = []

    def add(p, name=None):
        if not p or not isinstance(p, str) or not os.path.isfile(p):
            return
        if _ext(name or p) not in IMAGE_EXTS:
            return
        if p not in out:
            out.append(p)

    for key in ("attachments", "quoted_attachments"):
        for a in ctx.get(key) or []:
            if isinstance(a, dict):
                add(a.get("path"), a.get("filename"))
            elif isinstance(a, str):
                add(a)
    add(ctx.get("image_path"))
    add(ctx.get("media_path"), ctx.get("media_name"))
    return out


def recent_own_images(ctx, limit=1):
    """QQ: 同群同一人最近发的图 (group_images 索引), 30 分钟内。"""
    if str(ctx.get("platform") or "qq").lower() != "qq" \
            or not ctx.get("group_key") or not ctx.get("uid"):
        return []
    try:
        rows = [json.loads(x) for x in open(GROUP_IMAGES, encoding="utf-8")
                if x.strip()]
    except Exception:
        return []
    now = time.time()
    mine = [r for r in rows
            if r.get("group_openid") == ctx["group_key"]
            and r.get("sender_uid") == ctx["uid"]
            and now - float(r.get("at") or 0) <= RECENT_IMAGE_SECS
            and r.get("path") and os.path.isfile(r["path"])
            and _ext(r.get("filename") or r["path"]) in IMAGE_EXTS]
    mine.sort(key=lambda x: float(x.get("at") or 0), reverse=True)
    out = []
    for r in mine:
        if r["path"] not in out:
            out.append(r["path"])
        if len(out) >= limit:
            break
    return out


_TRAD2SIMP = str.maketrans({
    "與": "与", "夢": "梦", "飛": "飞", "龍": "龙",
    "櫻": "樱", "桜": "樱", "貓": "猫", "調": "调", "戲": "戏",
    "閨": "闺", "葉": "叶",
})


def _norm_avatar_name(name):
    """头像库存名字归一: 去@空格括号、英文小写、常见繁简异体统一。
    登记名和群里叫法不一致 (英文名/繁体昵称/群昵称) 时靠 aliases
    登记同一人, 查询侧归一兜底, 免得存了却查不到误报没存。"""
    s = str(name or "").strip().lstrip("@").lower().translate(_TRAD2SIMP)
    return re.sub(r"[\s【】\[\]()（）·・_-]+", "", s)


def avatar_from_index(name):
    """本地头像库存按名字/别名查 (QQ 拿不到头像时的库存口径)。
    索引不存在 (公开仓默认) 或查不到返回 None, 不猜。"""
    if not name:
        return None
    try:
        idx = json.load(open(AVATAR_INDEX, encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(idx, dict):
        return None
    want = _norm_avatar_name(name)
    if not want:
        return None
    for key, rec in idx.items():
        names = [_norm_avatar_name(n) for n in
                 [key] + list((rec or {}).get("aliases") or [])]
        if want in names or any(want in n for n in names if n):
            for field in ("master", "file"):
                rel = (rec or {}).get(field)
                if rel:
                    p = rel if os.path.isabs(rel) else os.path.join(BASE, rel)
                    if os.path.isfile(p):
                        return p
    return None


def load_image(path, cap=1600):
    from PIL import Image, ImageOps
    Image.MAX_IMAGE_PIXELS = 40_000_000
    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im)
        if getattr(im, "is_animated", False):
            im.seek(0)
        im = im.convert("RGBA")
    if max(im.size) > cap:
        im.thumbnail((cap, cap), Image.LANCZOS)
    return im


def load_avatar_source(ctx, name):
    """像素画取图: 附件 > @人头像 > 库存名字 > 发送者头像 > 最近图。
    返回 (image|None, source_note_key, recent_bool)。"""
    images = pick_images(ctx)
    if images:
        return load_image(images[0]), None, False
    for m in ctx.get("mentions") or []:
        if isinstance(m, dict) and not m.get("bot"):
            for src in (m.get("avatar_path"), m.get("avatar_url")):
                im = _load_maybe_url(src)
                if im is not None:
                    return im, None, False
    if name:
        p = avatar_from_index(name)
        if p:
            return load_image(p), None, False
        return None, "no_avatar", False
    sender = ctx.get("sender_avatar") or {}
    for src in (ctx.get("avatar_path"), ctx.get("avatar_url"),
                sender.get("avatar_path") if isinstance(sender, dict) else None,
                sender.get("avatar_url") if isinstance(sender, dict) else None):
        im = _load_maybe_url(src)
        if im is not None:
            return im, None, False
    recent = recent_own_images(ctx)
    if recent:
        return load_image(recent[0]), None, True
    return None, "need_image", False


def _load_maybe_url(src):
    if not src or not isinstance(src, str):
        return None
    try:
        if src.startswith(("http://", "https://")):
            req = urllib.request.Request(
                src, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=4) as resp:
                data = resp.read(4 * 1024 * 1024)
            from PIL import Image
            return Image.open(io.BytesIO(data)).convert("RGBA")
        if os.path.isfile(src):
            return load_image(src)
    except Exception:
        return None
    return None


# ---------------- 渲染: 像素画 / ASCII ----------------
def render_pixel(im, cells=48):
    from PIL import Image
    w, h = im.size
    cw = max(12, min(96, cells))
    ch = max(12, round(cw * h / max(1, w)))
    small = im.convert("RGB").resize((cw, ch), Image.BOX)
    small = small.quantize(colors=64, method=Image.MEDIANCUT).convert("RGB")
    out_w = 768
    out_h = max(64, round(out_w * ch / cw))
    return small.resize((out_w, out_h), Image.NEAREST), cw


def render_ascii(im, width=56):
    w, h = im.size
    rows = max(8, round(width * h / max(1, w) * 0.5))
    gray = im.convert("L").resize((width, rows))
    chars = " .:-=+*#%@"
    px = list(gray.getdata())
    lines = []
    for y in range(rows):
        line = "".join(chars[min(len(chars) - 1,
                                 (255 - px[y * width + x]) * len(chars) // 256)]
                       for x in range(width)).rstrip()
        lines.append(line)
    return "\n".join(lines)


# ---------------- 渲染: 滤镜 ----------------
def _vignette(im, strength=0.45):
    from PIL import Image, ImageDraw, ImageFilter
    w, h = im.size
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).ellipse([-w * 0.25, -h * 0.25, w * 1.25, h * 1.25],
                                 fill=255)
    mask = mask.filter(ImageFilter.GaussianBlur(max(w, h) // 8))
    dark = Image.new("RGB", (w, h), (0, 0, 0))
    return Image.composite(im, Image.blend(im, dark, strength), mask)


def _grain(im, amount=14, seed=0):
    from PIL import Image
    rng = random.Random(seed)
    w, h = im.size
    noise = Image.frombytes("L", (w, h),
                            bytes(rng.randrange(256) for _ in range(w * h)))
    noise = noise.point(lambda v: 128 + (v - 128) * amount // 64)
    return Image.blend(im, Image.merge("RGB", (noise, noise, noise)), 0.18)


def filter_film(im, seed=0):
    from PIL import Image, ImageEnhance
    out = im.convert("RGB")
    r, g, b = out.split()
    r = r.point(lambda v: min(255, int(v * 1.08 + 6)))
    b = b.point(lambda v: int(v * 0.88))
    out = ImageEnhance.Color(Image.merge("RGB", (r, g, b))).enhance(1.15)
    out = ImageEnhance.Contrast(out).enhance(1.08)
    out = out.point(lambda v: int(18 + v * 0.92))  # 抬黑, 胶片感
    out = _grain(out, 12, seed)
    return _vignette(out, 0.35)


def filter_halftone(im, seed=0):
    from PIL import Image, ImageDraw
    w, h = im.size
    cell = max(5, max(w, h) // 110)
    sw, sh = max(1, w // cell), max(1, h // cell)
    gray = im.convert("L").resize((sw, sh), Image.BOX)
    out = Image.new("RGB", (sw * cell, sh * cell), (252, 250, 244))
    d = ImageDraw.Draw(out)
    px = list(gray.getdata())
    for y in range(sh):
        for x in range(sw):
            dark = (1 - px[y * sw + x] / 255) ** 1.5
            if dark < 0.04:
                continue
            rad = cell * 0.62 * math.sqrt(dark)
            cx, cy = x * cell + cell / 2, y * cell + cell / 2
            d.ellipse([cx - rad, cy - rad, cx + rad, cy + rad],
                      fill=(28, 26, 30))
    return out


def filter_glitch(im, seed=0):
    from PIL import Image, ImageChops, ImageDraw
    rng = random.Random(seed)
    out = im.convert("RGB")
    w, h = out.size
    shift = max(4, w // 90)
    r, g, b = out.split()
    r = ImageChops.offset(r, shift, 0)
    b = ImageChops.offset(b, -shift, 0)
    out = Image.merge("RGB", (r, g, b))
    for _ in range(14):  # 横向切片错位
        y = rng.randrange(max(1, h - 8))
        sh = rng.randrange(3, max(5, h // 28))
        dx = rng.randrange(-w // 14, w // 14 + 1)
        strip = out.crop((0, y, w, min(h, y + sh)))
        out.paste(ImageChops.offset(strip, dx, 0), (0, y))
    d = ImageDraw.Draw(out, "RGBA")
    for y in range(0, h, 4):  # 扫描线
        d.line([(0, y), (w, y)], fill=(0, 0, 0, 36))
    for _ in range(5):  # 彩色噪条
        y = rng.randrange(h)
        d.rectangle([0, y, w, y + rng.randrange(2, 6)],
                    fill=(rng.randrange(256), rng.randrange(256),
                          rng.randrange(256), 90))
    return out


def filter_old(im, seed=0):
    from PIL import Image, ImageEnhance, ImageFilter
    rng = random.Random(seed)
    gray = im.convert("L")
    sepia = Image.merge("RGB", (
        gray.point(lambda v: min(255, int(v * 1.07 + 18))),
        gray.point(lambda v: min(255, int(v * 0.92 + 8))),
        gray.point(lambda v: int(v * 0.72))))
    out = ImageEnhance.Contrast(sepia).enhance(0.92)
    out = out.filter(ImageFilter.GaussianBlur(0.7))
    out = _grain(out, 16, seed + 7)
    out = _vignette(out, 0.5)
    from PIL import ImageDraw
    d = ImageDraw.Draw(out, "RGBA")
    w, h = out.size
    for _ in range(9):  # 划痕
        x = rng.randrange(w)
        d.line([(x, rng.randrange(h // 3)), (x + rng.randrange(-6, 7), h)],
               fill=(255, 250, 235, rng.randrange(30, 90)), width=1)
    border = max(10, max(w, h) // 36)
    framed = Image.new("RGB", (w + border * 2, h + border * 2),
                       (246, 241, 230))
    framed.paste(out, (border, border))
    return framed


FILTERS = {"film": filter_film, "halftone": filter_halftone,
           "glitch": filter_glitch, "old": filter_old}


def parse_filter(arg):
    a = (arg or "").strip().lower()
    if any(w in a for w in ("随机", "隨機", "ランダム", "random")):
        return "random"
    best, best_len = None, 0
    for key, aliases in FILTER_ALIASES:
        for alias in aliases:
            if alias.strip() and alias.strip() in a and len(alias) > best_len:
                best, best_len = key, len(alias)
    return best


# ---------------- 渲染: 表情包 ----------------
def _wrap_text(draw, text, font, max_w):
    lines, cur = [], ""
    for ch in text:
        if ch == "\n":
            lines.append(cur)
            cur = ""
            continue
        if cur and draw.textlength(cur + ch, font=font) > max_w:
            lines.append(cur)
            cur = ch
        else:
            cur += ch
    if cur:
        lines.append(cur)
    return lines or [""]


def _fit_font(draw, text, max_w, start=72, min_size=24):
    size = start
    while size > min_size:
        font = get_font(size)
        if all(draw.textlength(line, font=font) <= max_w
               for line in _wrap_text(draw, text, font, max_w)):
            return font, size
        size -= 6
    return get_font(min_size), min_size


def render_caption(im, text, pos="bottom"):
    from PIL import Image, ImageDraw
    base = im.convert("RGB")
    if base.width > 800:
        base.thumbnail((800, 800), Image.LANCZOS)
    w, h = base.size
    probe = ImageDraw.Draw(base)
    font, size = _fit_font(probe, text, w - 48, start=64)
    lines = _wrap_text(probe, text, font, w - 48)
    line_h = int(size * 1.25)
    if pos == "middle":
        d = ImageDraw.Draw(base)
        y = (h - line_h * len(lines)) // 2
        for line in lines:
            tw = d.textlength(line, font=font)
            d.text(((w - tw) / 2, y), line, font=font, fill=(255, 255, 255),
                   stroke_width=max(2, size // 12), stroke_fill=(20, 20, 20))
            y += line_h
        return base
    banner_h = line_h * len(lines) + 36
    out = Image.new("RGB", (w, h + banner_h), (255, 255, 255))
    out.paste(base, (0, banner_h if pos == "top" else 0))
    d = ImageDraw.Draw(out)
    y = 18 if pos == "top" else h + 18
    for line in lines:
        tw = d.textlength(line, font=font)
        d.text(((w - tw) / 2, y), line, font=font, fill=(25, 25, 28))
        y += line_h
    return out


def render_text_card(text):
    from PIL import Image, ImageDraw
    seed = int(hashlib.sha256(text.encode()).hexdigest()[:6], 16)
    hue = (seed % 360) / 360
    top = tuple(int(c * 255) for c in colorsys.hsv_to_rgb(hue, 0.45, 0.96))
    bot = tuple(int(c * 255) for c in
                colorsys.hsv_to_rgb((hue + 0.09) % 1, 0.62, 0.82))
    S = 800
    out = Image.new("RGB", (S, S), top)
    d = ImageDraw.Draw(out, "RGBA")
    for y in range(S):
        t = y / S
        d.line([(0, y), (S, y)],
               fill=tuple(int(top[i] + (bot[i] - top[i]) * t)
                          for i in range(3)) + (255,))
    rng = random.Random(seed)
    for _ in range(26):  # 装饰圆点
        x, y, r = rng.randrange(S), rng.randrange(S), rng.randrange(8, 42)
        d.ellipse([x - r, y - r, x + r, y + r], fill=(255, 255, 255, 42))
    font, size = _fit_font(d, text, S - 120, start=110, min_size=40)
    lines = _wrap_text(d, text, font, S - 120)
    line_h = int(size * 1.3)
    y = (S - line_h * len(lines)) // 2
    for line in lines:
        tw = d.textlength(line, font=font)
        d.text(((S - tw) / 2, y), line, font=font, fill=(255, 255, 255),
               stroke_width=max(3, size // 16),
               stroke_fill=tuple(int(c * 0.55) for c in bot))
        y += line_h
    return out


def _square_crop(im, size):
    from PIL import Image
    w, h = im.size
    side = min(w, h)
    return im.crop(((w - side) // 2, (h - side) // 2,
                    (w + side) // 2, (h + side) // 2)).resize(
                        (size, size), Image.LANCZOS)


def render_collage(images):
    from PIL import Image
    n = len(images)
    cols = math.ceil(math.sqrt(n))
    rows = math.ceil(n / cols)
    cell, gap = 400, 8
    out = Image.new("RGB", (cols * cell + gap * (cols + 1),
                            rows * cell + gap * (rows + 1)),
                    (255, 255, 255))
    for i, im in enumerate(images):
        x = gap + (i % cols) * (cell + gap)
        y = gap + (i // cols) * (cell + gap)
        out.paste(_square_crop(im.convert("RGB"), cell), (x, y))
    return out


def render_nine(im):
    from PIL import Image
    base = _square_crop(im.convert("RGB"), 900)
    cell, gap = 292, 6
    out = Image.new("RGB", (cell * 3 + gap * 4, cell * 3 + gap * 4),
                    (255, 255, 255))
    for i in range(9):
        sx, sy = (i % 3) * 300, (i // 3) * 300
        tile = base.crop((sx, sy, sx + 300, sy + 300)).resize(
            (cell, cell), Image.LANCZOS)
        out.paste(tile, (gap + (i % 3) * (cell + gap),
                         gap + (i // 3) * (cell + gap)))
    return out


# ---------------- 渲染: GIF 文字弹跳 ----------------
def render_bounce(text, mode="bounce"):
    from PIL import Image, ImageDraw
    S = 480
    seed = int(hashlib.sha256(text.encode()).hexdigest()[:6], 16)
    hue = (seed % 360) / 360
    bg = tuple(int(c * 255) for c in colorsys.hsv_to_rgb(hue, 0.22, 0.98))
    ink = tuple(int(c * 255) for c in
                colorsys.hsv_to_rgb((hue + 0.5) % 1, 0.72, 0.62))
    probe = ImageDraw.Draw(Image.new("RGB", (S, S)))
    font, size = _fit_font(probe, text, S - 70, start=104, min_size=36)
    lines = _wrap_text(probe, text, font, S - 70)[:3]
    line_h = int(size * 1.35)
    frames = []
    n_frames = 16
    for fi in range(n_frames):
        t = fi / n_frames
        frame = Image.new("RGB", (S, S), bg)
        d = ImageDraw.Draw(frame, "RGBA")
        rng = random.Random(seed + fi // 4)
        for _ in range(14):
            x, y, r = rng.randrange(S), rng.randrange(S), rng.randrange(5, 20)
            d.ellipse([x - r, y - r, x + r, y + r], fill=ink + (36,))
        total_h = line_h * len(lines)
        y0 = (S - total_h) // 2
        for li, line in enumerate(lines):
            widths = [d.textlength(ch, font=font) for ch in line]
            x = (S - sum(widths)) / 2
            for ci, ch in enumerate(line):
                if mode == "shake":
                    dx = random.Random(seed + fi * 31 + ci).randrange(-7, 8)
                    dy = random.Random(seed + fi * 17 + ci).randrange(-7, 8)
                else:
                    dx = 0
                    dy = -abs(math.sin(t * math.pi * 2 + ci * 0.55)) * size * 0.34
                if mode == "rainbow":
                    fill = tuple(int(c * 255) for c in colorsys.hsv_to_rgb(
                        (t + ci * 0.09) % 1, 0.78, 0.78))
                else:
                    fill = ink
                d.text((x + dx, y0 + li * line_h + dy), ch, font=font,
                       fill=fill, stroke_width=max(2, size // 18),
                       stroke_fill=(255, 255, 255))
                x += widths[ci]
        frames.append(frame)
    return frames


def save_image(im, kind, ext="png"):
    os.makedirs(ARCHIVE_DIR, exist_ok=True)
    path = os.path.join(ARCHIVE_DIR,
                        f"{kind}_{uuid.uuid4().hex[:10]}.{ext}")
    if ext == "gif":
        im[0].save(path, save_all=True, append_images=im[1:],
                   duration=70, loop=0, optimize=True)
    else:
        im.save(path)
    os.chmod(path, 0o600)
    _prune_archive()
    return path


def _prune_archive(keep=200):
    try:
        files = sorted((os.path.join(ARCHIVE_DIR, f)
                        for f in os.listdir(ARCHIVE_DIR)),
                       key=os.path.getmtime)
        for p in files[:-keep] if len(files) > keep else []:
            os.remove(p)
    except Exception:
        pass


# ---------------- 指令入口 (同步秒回) ----------------
def _result(text, image_path=None, prompt_cmd=None, **extra):
    out = {"ok": True, "text": text}
    if image_path:
        out["image_path"] = image_path
    if prompt_cmd:
        out["prompt_cmd"] = prompt_cmd
    out.update(extra)
    return out


def _check_size(paths, T):
    for p in paths:
        try:
            size = os.path.getsize(p)
        except OSError:
            continue
        if size > MAX_INPUT_BYTES:
            return T["too_big"].format(mb=f"{size / 1024 / 1024:.0f}")
    return None


def cmd_pixel(ctx, arg, T):
    a = (arg or "").strip()
    ascii_mode = bool(re.search(r"ascii|字符画|字符畫|文字絵|文字画", a, re.I))
    a = re.sub(r"ascii|字符画|字符畫|文字絵|文字画", "", a, flags=re.I).strip()
    cells = 48
    m = re.search(r"(粗|粗い|coarse|大颗粒)", a)
    if m:
        cells, a = 32, a.replace(m.group(1), "").strip()
    m = re.search(r"(细|細|細かい|fine|小颗粒)", a)
    if m:
        cells, a = 72, a.replace(m.group(1), "").strip()
    m = re.fullmatch(r"(\d{2})", a)
    if m:
        cells, a = int(m.group(1)), ""
    name = a.strip(" @") or None
    images = pick_images(ctx)
    if not images and not name and not (ctx.get("mentions") or []):
        rec = take_pending(ctx, "pixel")
        if rec and rec.get("arg"):
            return cmd_pixel(ctx, rec["arg"], T)
    too_big = _check_size(images, T)
    if too_big:
        return _result(too_big)
    try:
        im, miss, recent = load_avatar_source(ctx, name)
    except Exception:
        return _result(T["bad_image"].format(name=name or "image"))
    if im is None:
        save_pending(ctx, "pixel", arg or "", [])
        if miss == "no_avatar":
            return _result(T["no_avatar"].format(name=name),
                           prompt_cmd=CMD_OF["pixel"])
        return _result(T["usage_pixel"] if not arg else T["need_image"],
                       prompt_cmd=CMD_OF["pixel"])
    wait = cooldown_left(ctx)
    if wait:
        return _result(T["cooldown"].format(secs=wait))
    if ascii_mode:
        art = render_ascii(im)
        text = T["done_ascii"].format(art=art)
        if recent:
            text += "\n" + T["recent_note"]
        return _result(text, kind="pixel", mode="ascii")
    out, cw = render_pixel(im, cells)
    path = save_image(out, "pixel")
    text = T["done_pixel"].format(cells=cw)
    if recent:
        text += "\n" + T["recent_note"]
    return _result(text, image_path=path, kind="pixel", cells=cw)


def cmd_filter(ctx, arg, T):
    a = (arg or "").strip()
    images = pick_images(ctx)
    rec = take_pending(ctx, "filter")
    if rec:
        if not a and rec.get("arg"):
            a = rec["arg"]
        if not images and rec.get("images"):
            images = [p for p in rec["images"] if os.path.isfile(p)]
    style = parse_filter(a)
    if a and not style:
        save_pending(ctx, "filter", "", images)
        return _result(T["unknown_filter"].format(arg=a[:20]),
                       prompt_cmd=CMD_OF["filter"])
    if not style:
        save_pending(ctx, "filter", "", images)
        return _result(T["usage_filter"], prompt_cmd=CMD_OF["filter"])
    recent = False
    if not images:
        recent_imgs = recent_own_images(ctx)
        if recent_imgs:
            images, recent = recent_imgs, True
    if not images:
        save_pending(ctx, "filter", a, [])
        return _result(T["need_image"], prompt_cmd=CMD_OF["filter"])
    too_big = _check_size(images, T)
    if too_big:
        return _result(too_big)
    wait = cooldown_left(ctx)
    if wait:
        return _result(T["cooldown"].format(secs=wait))
    if style == "random":
        style = random.Random(f"{ctx.get('uid')}|{time.time()}").choice(
            list(FILTERS))
    try:
        im = load_image(images[0], cap=1024)
    except Exception:
        return _result(T["bad_image"].format(
            name=os.path.basename(images[0])))
    seed = int(hashlib.sha256(
        f"{style}|{ctx.get('uid')}|{time.time()}".encode()).hexdigest()[:8], 16)
    out = FILTERS[style](im, seed)
    path = save_image(out, f"filter_{style}")
    text = T["done_filter"].format(name=T["filter_names"][style])
    if recent:
        text += "\n" + T["recent_note"]
    return _result(text, image_path=path, kind="filter", style=style)


def cmd_meme(ctx, arg, T):
    a = (arg or "").strip()
    images = pick_images(ctx)
    rec = take_pending(ctx, "meme")
    if rec:
        if not a and rec.get("arg"):
            a = rec["arg"]
        if not images and rec.get("images"):
            images = [p for p in rec["images"] if os.path.isfile(p)]
    mode = "caption"
    if re.match(r"^(拼图|拼圖|コラージュ|collage)(\s|$)", a, re.I):
        mode, a = "collage", re.sub(r"^\S+\s*", "", a)
    elif re.match(r"^(九宫格|九宮格|9分割|nine|九格)(\s|$)", a, re.I):
        mode, a = "nine", re.sub(r"^\S+\s*", "", a)
    elif re.match(r"^(动图|動圖|弹跳|彈跳|文字アニメ|bounce)(\s|$)", a, re.I):
        return cmd_bounce(ctx, re.sub(r"^\S+\s*", "", a), T)
    pos = "bottom"
    m = re.match(r"^(上|上面|top|上部|真ん中|中间|中間|middle|下|下面|bottom|下部)"
                 r"[\s:：]+(.+)$", a, re.I | re.S)
    if m:
        pos = {"上": "top", "上面": "top", "top": "top", "上部": "top",
               "真ん中": "middle", "中间": "middle", "中間": "middle",
               "middle": "middle"}.get(m.group(1).lower(), "bottom")
        a = m.group(2).strip()
    text = a[:60]
    recent = False
    if mode in ("collage", "nine") and not images:
        recent_imgs = recent_own_images(ctx, limit=9 if mode == "collage" else 1)
        if recent_imgs:
            images, recent = recent_imgs, True
    if mode in ("collage", "nine") and not images:
        save_pending(ctx, "meme", arg or "", [])
        return _result(T["need_image"], prompt_cmd=CMD_OF["meme"])
    if mode == "caption" and not text:
        save_pending(ctx, "meme", "", images)
        return _result(T["usage_meme"], prompt_cmd=CMD_OF["meme"])
    too_big = _check_size(images, T)
    if too_big:
        return _result(too_big)
    wait = cooldown_left(ctx)
    if wait:
        return _result(T["cooldown"].format(secs=wait))
    try:
        if mode == "collage" and len(images) >= 2:
            out = render_collage([load_image(p, cap=800)
                                  for p in images[:9]])
            done = T["done_collage"].format(n=min(len(images), 9))
        elif mode in ("collage", "nine"):
            out = render_nine(load_image(images[0], cap=1200))
            done = T["done_nine"]
        elif images:
            out = render_caption(load_image(images[0], cap=1000), text, pos)
            done = T["done_meme"]
        else:
            out = render_text_card(text)
            done = T["done_meme"]
    except Exception:
        return _result(T["bad_image"].format(
            name=os.path.basename(images[0]) if images else "image"))
    path = save_image(out, "meme")
    if recent:
        done += "\n" + T["recent_note"]
    return _result(done, image_path=path, kind="meme", mode=mode)


def cmd_bounce(ctx, arg, T):
    a = (arg or "").strip()
    if not a:
        rec = take_pending(ctx, "bounce")
        if rec and rec.get("arg"):
            a = rec["arg"]
    mode = "bounce"
    m = re.match(r"^(抖动|抖動|震える|shake|彩虹|虹|rainbow)[\s:：]+(.+)$",
                 a, re.I | re.S)
    if m:
        mode = "shake" if m.group(1).lower() in (
            "抖动", "抖動", "震える", "shake") else "rainbow"
        a = m.group(2).strip()
    text = a[:24]
    if not text or text.lower() in HELP_WORDS:
        save_pending(ctx, "bounce", "", [])
        return _result(T["usage_bounce"], prompt_cmd=CMD_OF["bounce"])
    wait = cooldown_left(ctx)
    if wait:
        return _result(T["cooldown"].format(secs=wait))
    frames = render_bounce(text, mode)
    path = save_image(frames, "bounce", ext="gif")
    return _result(T["done_bounce"].format(text=text), image_path=path,
                   kind="bounce", mode=mode)


def cmd_image(ctx, kind, arg):
    lang = lang_of(ctx)
    T = TEXTS[lang]
    try:
        import PIL  # noqa
    except Exception:
        return _result(T["pillow_missing"])
    try:
        fn = {"pixel": cmd_pixel, "filter": cmd_filter,
              "meme": cmd_meme, "bounce": cmd_bounce}[kind]
        return fn(ctx, arg, T)
    except Exception as e:
        print(f"image_tools {kind} error: {type(e).__name__} {e}",
              file=sys.stderr)
        return _result(T["fail"])


def main():
    p = argparse.ArgumentParser()
    p.add_argument("sub")
    p.add_argument("--ctx", default="{}")
    p.add_argument("--arg", default="")
    p.add_argument("--out", default="")
    a = p.parse_args()
    if a.sub in CMD_OF:
        ctx = json.loads(a.ctx)
        print(json.dumps(cmd_image(ctx, a.sub, a.arg), ensure_ascii=False))
        return
    if a.sub == "process":
        # 本地直测: process --arg 'pixel /path/a.jpg [粗|ascii]'
        #           process --arg 'filter /path/a.jpg 胶片'
        #           process --arg 'meme /path/a.jpg 今天也要加油' (无图: meme - 文字)
        #           process --arg 'bounce 加油'
        global ARCHIVE_DIR
        if a.out:
            ARCHIVE_DIR = a.out
        parts = a.arg.strip().split(None, 2)
        kind = parts[0] if parts else ""
        if kind == "bounce":
            ctx = {"platform": "qq", "group_key": "localtest",
                   "uid": "localtest", "rule_break": True}
            r = cmd_image(ctx, "bounce", a.arg.strip()[len("bounce"):].strip())
            print(json.dumps(r, ensure_ascii=False))
            return
        if kind not in CMD_OF or len(parts) < 2:
            print(json.dumps({"ok": False, "error": "usage: process --arg "
                              "'<pixel|filter|meme|bounce> <path|-> [opts]'"},
                             ensure_ascii=False))
            return
        path, rest = parts[1], parts[2] if len(parts) > 2 else ""
        ctx = {"platform": "qq", "group_key": "localtest",
               "uid": "localtest", "rule_break": True,
               "attachments": ([{"path": path,
                                 "filename": os.path.basename(path)}]
                               if path != "-" and os.path.isfile(path)
                               else [])}
        r = cmd_image(ctx, kind, rest)
        print(json.dumps(r, ensure_ascii=False))
        return
    if a.sub == "selfcheck":
        checks = {}
        try:
            import PIL
            checks["pillow"] = PIL.__version__
        except Exception as e:
            checks["pillow"] = False
            checks["pillow_error"] = str(e)[:200]
        checks["font"] = next((p for p in FONT_CANDIDATES
                               if os.path.exists(p)), None)
        print(json.dumps({"ok": bool(checks["pillow"] and checks["font"]),
                          "checks": checks}, ensure_ascii=False))
        return
    print(json.dumps({"ok": False, "error": "unknown sub"},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
