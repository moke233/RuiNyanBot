#!/usr/bin/env python3
"""QQ 锐喵第二批 整活模块 batch2_fun.py

纯本地秒回。状态与 batch2_games.py 共用 data/batch2/games_state.json
（0600，flock + 原子写）。生成图 data/batch2/img/，图片生成用 PIL
（环境无 jieba/wordcloud，词云分词与排版纯本地实现）。
自测隔离：BATCH2_STATE_PATH / BATCH2_IMG_DIR / BATCH2_GALLERY_DIR /
BATCH2_CHATLOG_QQ 可覆盖路径。

CLI 契约（同 batch1）：python3 batch2_fun.py <sub> --ctx '<json>' --arg '<参数>'
ctx: platform, group_key, group_kind, uid, name, raw_id, rule_break,
     mentions[{uid,name,bot,raw_id,avatar_path?,avatar_url?}], prev_speakers,
     image_path（本条消息带的图）, avatar_path/avatar_url（发送者头像，桥能给才有）,
     recent_messages[{uid,name,text}]（桥能给的群公开记录，可选）
输出一行 JSON {ok:true,text,image_path?,action?} 或 {ok:false,error}。

sub 与中文指令映射（协调者接 dispatch）：
  petpet       petpet表情包 [摸头|爬|贴贴|看扁|抱抱|戳戳|举高高|揉脸] [@人]
               头像来源：mentions/ctx 的 avatar_path/avatar_url 或本条 image_path；
               都拿不到用昵称字图兜底（文案会明说）。生成 GIF。
  grass        草图（图库草图分类随机发；暂无分类时明说并拿现有图库图降级）
  wordcloud    词云 [退出|加入|状态]（群公开记录生成词云图，退出后不统计本人）
  speaker_rank 发言榜 [文本]（群记录排行图/文）
  repeat_check 复读打断（桥对每条群消息调用，arg=消息文本；不打断时
               {ok:true,text:"",repeat:{count,distinct,action:"none"}} 桥不要发空消息；
               打断时 text 为打断文案、action={type:"repeat_break"}。
               顺带把公开消息聚合进词云/发言榜统计：只存词频与发言计数，
               不存原文；退出统计的人不采集。）
  pat          拍一拍 [@人] [摸头|抱抱|戳戳|贴贴] / 拍一拍 状态（好感联动计数）

词云/发言榜数据源：QQ 读 data/chatlog.jsonl 里本群公开记录
（group_openid=group_key，优先 qq-group-context 全量记录避免与 qq-group 重复计数）；
TG/DC 的 chatlog 没有群 id，不能混私聊记录，改用 repeat_check 采集的本群聚合统计
（桥接上 repeat_check 后开始积累）；ctx.recent_messages 若桥提供则优先用它。
"""
import argparse, fcntl, hashlib, io, json, math, os, random, re, sys, time
import urllib.request
from collections import Counter
from datetime import datetime
from zoneinfo import ZoneInfo

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root
STATE_PATH = os.environ.get("BATCH2_STATE_PATH") or os.path.join(BASE, "data", "batch2", "games_state.json")
LOCK_PATH = STATE_PATH + ".lock"
IMG_DIR = os.environ.get("BATCH2_IMG_DIR") or os.path.join(BASE, "data", "batch2", "img")
GALLERY = os.environ.get("BATCH2_GALLERY_DIR") or os.path.join(BASE, "data", "gallery")
CHATLOG_QQ = os.environ.get("BATCH2_CHATLOG_QQ") or os.path.join(BASE, "data", "chatlog.jsonl")
FONT_CANDIDATES = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]

def emit(obj):
    print(json.dumps(obj, ensure_ascii=False))
    sys.exit(0)

def ok(text, **extra):
    return {"ok": True, "text": text, **extra}

def err(msg):
    return {"ok": False, "error": msg}

def today_str():
    from datetime import timedelta as _td
    return (datetime.now(ZoneInfo("Asia/Shanghai")) - _td(hours=4)).strftime("%Y-%m-%d")  # 4点日界

def parse_ctx(raw):
    try:
        ctx = json.loads(raw) if raw else {}
    except Exception:
        emit(err("--ctx 不是合法 JSON。"))
    if not isinstance(ctx, dict):
        emit(err("--ctx 必须是 JSON 对象。"))
    ctx.setdefault("platform", "qq")
    ctx.setdefault("group_key", "default")
    ctx.setdefault("group_kind", "unknown")
    ctx.setdefault("uid", "")
    ctx.setdefault("name", "群友")
    ctx.setdefault("rule_break", False)
    ctx.setdefault("mentions", [])
    ctx.setdefault("prev_speakers", [])
    ctx["platform"] = {"telegram": "tg", "discord": "dc", "weixin": "wechat"}.get(
        str(ctx["platform"]).lower(), str(ctx["platform"]).lower())
    ctx["uid"] = str(ctx["uid"] or ctx["name"])
    ctx["name"] = str(ctx["name"] or "群友")[:64]
    ctx["group_key"] = str(ctx["group_key"])
    ctx["rule_break"] = bool(ctx["rule_break"])
    if not isinstance(ctx["mentions"], list):
        ctx["mentions"] = []
    if not isinstance(ctx["prev_speakers"], list):
        ctx["prev_speakers"] = []
    return ctx

def gkey(ctx):
    return "%s:%s" % (ctx["platform"], ctx["group_key"])

def load_state():
    if not os.path.exists(STATE_PATH):
        return {}
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            s = json.load(f)
    except Exception:
        emit(err("状态文件损坏，暂时玩不了，请联系主人处理。"))
    return s if isinstance(s, dict) else {}

def save_state(state):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    tmp = "%s.tmp.%d" % (STATE_PATH, os.getpid())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.chmod(tmp, 0o600)
    os.replace(tmp, STATE_PATH)
    os.chmod(STATE_PATH, 0o600)

def get_font(size):
    try:
        from PIL import ImageFont
    except Exception:
        return None
    for p in FONT_CANDIDATES:
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                continue
    return None

def img_path(prefix, ext="png"):
    os.makedirs(IMG_DIR, exist_ok=True)
    h = hashlib.sha256(("%s|%s|%s" % (prefix, time.time(), random.random())).encode()).hexdigest()[:10]
    return os.path.join(IMG_DIR, "%s_%s.%s" % (prefix, h, ext))

def cooldown_left(state, ctx, kind, seconds, per_group=False):
    if ctx["rule_break"]:
        return 0
    key = "%s|%s" % (kind, gkey(ctx)) + ("" if per_group else "|%s" % ctx["uid"])
    last = state.setdefault("cooldowns", {}).get(key, 0)
    remain = seconds - (time.time() - last)
    return int(remain) + 1 if remain > 0 else 0

def stamp_cooldown(state, ctx, kind, per_group=False):
    key = "%s|%s" % (kind, gkey(ctx)) + ("" if per_group else "|%s" % ctx["uid"])
    state.setdefault("cooldowns", {})[key] = time.time()

def target_of(ctx):
    for m in ctx.get("mentions") or []:
        if isinstance(m, dict) and not m.get("bot"):
            return m
    return None

# ------------------------------------------------------------------ petpet
PETPET_TYPES = {
    "摸头": "摸摸头", "爬": "爬爬爬", "贴贴": "贴贴", "看扁": "看扁你",
    "抱抱": "抱抱", "戳戳": "戳戳脸", "举高高": "举高高", "揉脸": "揉揉脸",
}
PETPET_ALIAS = {"摸": "摸头", "petpet": "摸头", "贴": "贴贴", "扁": "看扁",
                "抱": "抱抱", "戳": "戳戳", "举高": "举高高", "揉": "揉脸", "爬行": "爬"}

def _load_avatar(ctx, target):
    try:
        from PIL import Image
    except Exception:
        return None, "无PIL"
    candidates = []
    if target:
        candidates += [target.get("avatar_path"), target.get("avatar_url")]
    candidates += [ctx.get("image_path"), ctx.get("avatar_path"), ctx.get("avatar_url")]
    for src in candidates:
        if not src or not isinstance(src, str):
            continue
        try:
            if src.startswith(("http://", "https://")):
                req = urllib.request.Request(src, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=3) as resp:
                    data = resp.read(2 * 1024 * 1024)
                im = Image.open(io.BytesIO(data)).convert("RGBA")
            elif os.path.isfile(src):
                im = Image.open(src).convert("RGBA")
            else:
                continue
            if min(im.size) < 16:
                continue
            return im, "头像"
        except Exception:
            continue
    return None, "昵称字图"

def _name_tile(name, size=240):
    from PIL import Image, ImageDraw
    seed = int(hashlib.sha256(name.encode()).hexdigest()[:6], 16)
    palette = [(255, 183, 140), (160, 210, 255), (190, 235, 190), (255, 200, 220),
               (220, 205, 255), (255, 230, 160)]
    bg = palette[seed % len(palette)]
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.ellipse([8, 8, size - 8, size - 8], fill=bg + (255,),
              outline=(255, 255, 255, 255), width=6)
    label = (name or "?")[:2]
    font = get_font(96 if len(label) == 1 else 80)
    if font:
        tw = d.textlength(label, font=font)
        d.text(((size - tw) / 2, size / 2 - 52), label, font=font, fill=(90, 60, 40, 255))
    return im

def _circle_avatar(im, size):
    from PIL import Image, ImageDraw
    im = im.convert("RGBA")
    w, h = im.size
    side = min(w, h)
    im = im.crop(((w - side) // 2, (h - side) // 2, (w + side) // 2, (h + side) // 2))
    im = im.resize((size, size))
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse([0, 0, size, size], fill=255)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(im, (0, 0), mask)
    return out

def _petpet_gif(avatar, sender_tile, kind, label):
    from PIL import Image, ImageDraw
    S = 240
    if avatar is not None:
        base = _circle_avatar(avatar, 170)
    else:
        base = _name_tile(label, 170)
    frames = []
    n = 10
    for i in range(n):
        t = i / n
        phase = math.sin(t * math.pi * 2)
        frame = Image.new("RGBA", (S, S), (255, 248, 238, 255))
        d = ImageDraw.Draw(frame)
        if kind == "摸头":
            squash = 1 - 0.16 * max(0, phase)
            w, h = 170, int(170 * squash)
            im = base.resize((w, h))
            x, y = (S - w) // 2, S - 30 - h
            frame.paste(im, (x, y), im)
            hy = y - 26 + int(14 * max(0, phase))
            d.ellipse([S // 2 - 52, hy, S // 2 + 52, hy + 44],
                      fill=(255, 214, 170, 255), outline=(220, 170, 120, 255), width=3)
            for fx in range(-36, 40, 18):
                d.ellipse([S // 2 + fx - 9, hy + 30, S // 2 + fx + 9, hy + 58],
                          fill=(255, 214, 170, 255), outline=(220, 170, 120, 255), width=2)
        elif kind == "爬":
            x = int(-40 + t * (S + 40))
            y = S - 130 + int(abs(math.sin(t * math.pi * 6)) * -8)
            im = base.resize((110, 110))
            frame.paste(im, (x, y), im)
            for lx in (18, 82):
                swing = int(math.sin(t * math.pi * 6 + lx) * 14)
                d.line([x + lx, y + 104, x + lx + swing, y + 132],
                       fill=(120, 90, 60, 255), width=8)
            d.line([0, S - 8, S, S - 8], fill=(200, 180, 150, 255), width=4)
        elif kind == "贴贴":
            gap = int(46 - 34 * (0.5 + 0.5 * phase))
            left = sender_tile.resize((118, 118))
            right = base.resize((118, 118))
            frame.paste(left, (S // 2 - gap - 118, 62), left)
            frame.paste(right, (S // 2 + gap, 62), right)
            if phase > 0.3:
                hx, hy = S // 2, 34
                d.polygon([(hx, hy + 26), (hx - 20, hy + 4), (hx - 8, hy - 10), (hx, hy),
                           (hx + 8, hy - 10), (hx + 20, hy + 4)], fill=(240, 90, 120, 255))
        elif kind == "看扁":
            h = int(170 * (0.32 + 0.1 * phase))
            im = base.resize((196, h))
            frame.paste(im, ((S - 196) // 2, S - 44 - h), im)
            d.line([16, S - 40, S - 16, S - 40], fill=(180, 160, 130, 255), width=4)
        elif kind == "抱抱":
            squeeze = 1 - 0.12 * max(0, phase)
            w = int(160 * squeeze)
            im = base.resize((w, 160))
            x, y = (S - w) // 2, 44
            frame.paste(im, (x, y), im)
            off = int(10 * max(0, phase))
            d.arc([x - 34 + off, y + 40, x + 50 + off, y + 150], 90, 270,
                  fill=(240, 150, 120, 255), width=13)
            d.arc([x + w - 50 - off, y + 40, x + w + 34 - off, y + 150], 270, 90,
                  fill=(240, 150, 120, 255), width=13)
        elif kind == "戳戳":
            shift = int(max(0, phase) * 16)
            im = base.resize((166, 166))
            frame.paste(im, (22 + shift, 40), im)
            fx = 196 - int(max(0, phase) * 30)
            d.rounded_rectangle([fx, 104, fx + 52, 128], radius=12,
                                fill=(255, 214, 170, 255), outline=(220, 170, 120, 255), width=3)
        elif kind == "举高高":
            lift = int((0.5 + 0.5 * phase) * 62)
            im = base.resize((138, 138))
            x, y = (S - 138) // 2, 66 - lift
            frame.paste(im, (x, y), im)
            d.line([x + 22, S - 6, x + 40, y + 128], fill=(240, 150, 120, 255), width=13)
            d.line([x + 116, S - 6, x + 98, y + 128], fill=(240, 150, 120, 255), width=13)
        else:
            w = int(170 * (1 - 0.18 * abs(phase)))
            im = base.resize((w, 170))
            x, y = (S - w) // 2, 42
            frame.paste(im, (x, y), im)
            off = int(12 * abs(phase))
            d.ellipse([x - 30 + off, y + 62, x + 16 + off, y + 116],
                      fill=(255, 214, 170, 255), outline=(220, 170, 120, 255), width=3)
            d.ellipse([x + w - 16 - off, y + 62, x + w + 30 - off, y + 116],
                      fill=(255, 214, 170, 255), outline=(220, 170, 120, 255), width=3)
        frames.append(frame.convert("RGB"))
    path = img_path("petpet", "gif")
    frames[0].save(path, save_all=True, append_images=frames[1:],
                   duration=85, loop=0, optimize=True)
    return path

def cmd_petpet(state, ctx, arg):
    arg = (arg or "").strip()
    wait = cooldown_left(state, ctx, "petpet", 5)
    if wait:
        return ok("🖼️ 表情包做太快啦，%d秒后再来。" % wait)
    kind = next((k for k in PETPET_TYPES if k in arg), None)
    if not kind:
        kind = next((v for a, v in PETPET_ALIAS.items() if a in arg), "摸头")
    tgt = target_of(ctx)
    if tgt:
        label = str(tgt.get("name") or "群友")
    else:
        rest = arg
        for k in list(PETPET_TYPES) + list(PETPET_ALIAS):
            rest = rest.replace(k, "")
        label = rest.strip(" @") or ctx["name"]
    avatar, source = _load_avatar(ctx, tgt)
    stamp_cooldown(state, ctx, "petpet")
    try:
        path = _petpet_gif(avatar, _name_tile(ctx["name"], 118), kind, label)
    except Exception as e:
        return err("表情包生成失败（%s），稍后再试。" % type(e).__name__)
    note = "" if source == "头像" else "（没拿到头像，用昵称字图做的）"
    return ok("🖼️ %s %s！%s可选：%s，比如 /petpet 爬 @群友。"
              % (PETPET_TYPES[kind], label, note, "/".join(PETPET_TYPES)),
              image_path=path)

# ------------------------------------------------------------------ 草图
GRASS_DIRS = ["草图", "草", "grass", "梗图", "meme"]

def _gallery_images(dirname):
    d = os.path.join(GALLERY, dirname)
    if not os.path.isdir(d):
        return []
    return [os.path.join(d, f) for f in os.listdir(d)
            if f.lower().endswith((".jpg", ".png", ".webp", ".gif"))]

def cmd_grass(state, ctx, arg):
    wait = cooldown_left(state, ctx, "grass", 10, per_group=True)
    if wait:
        return ok("🌿 草图发太快啦，%d秒后再来。" % wait)
    stamp_cooldown(state, ctx, "grass", per_group=True)
    for dirname in GRASS_DIRS:
        imgs = _gallery_images(dirname)
        if imgs:
            return ok("🌿 草", image_path=random.choice(imgs))
    all_imgs = []
    if os.path.isdir(GALLERY):
        for d in os.listdir(GALLERY):
            if os.path.isdir(os.path.join(GALLERY, d)):
                all_imgs += _gallery_images(d)
    if not all_imgs:
        return ok("🌿 图库现在是空的，草图分类也还没有，等图库补齐了再发。")
    return ok("🌿 图库暂无草图分类，先拿一张现有图库的图降级凑数（不是草图，别认错）。"
              "等草图进货了这里就发真草图。", image_path=random.choice(all_imgs))

# ------------------------------------------------------------------ 词云/发言榜数据源
STOP_BIGRAMS = set("""的了 是的 我是 你是 他是 她是 我们 你们 他们 这个 那个 什么 怎么 没有 不是
就是 还是 已经 可以 觉得 知道 现在 今天 明天 昨天 因为 所以 但是 如果 然后 还有 一下 一起
真的 哈哈 哈哈哈 啊啊 嗯嗯 哦哦 好的 好吧 是啊 对啊 吗的 了吗 呢的 的话 的人 的事 的时候
一个 一些 一样 一直 一定 一次 一天 一年 一点 一边 一共""".split())

def tokenize(text):
    words = []
    text = re.sub(r"https?://\S+", " ", text or "")
    text = re.sub(r"\[.*?\]", " ", text)
    for w in re.findall(r"[A-Za-z][A-Za-z0-9_]{1,}", text):
        words.append(w.lower())
    for run in re.findall(r"[一-鿿]{2,}", text):
        for n in (2,):  # 只用二字词组, 避免三字碎片污染词云
            for i in range(len(run) - n + 1):
                gram = run[i:i + n]
                if gram in STOP_BIGRAMS:
                    continue
                if any(s in gram for s in ("的", "了", "吗", "呢", "啊", "吧")):
                    continue
                words.append(gram)
    return words

def _optout_list(state, ctx):
    return state.setdefault("fun_optout", {}).setdefault(gkey(ctx), [])

def _is_optout(state, ctx, uid=None, name=None):
    for o in _optout_list(state, ctx):
        if uid and o.get("uid") == uid:
            return True
        if name and o.get("name") == name:
            return True
    return False

def _group_records(state, ctx):
    recent = ctx.get("recent_messages") or ctx.get("public_messages")
    if isinstance(recent, list) and recent:
        recs = [{"uid": str(r.get("uid") or r.get("name") or ""),
                 "name": str(r.get("name") or "群友"),
                 "text": str(r.get("text") or "")}
                for r in recent if isinstance(r, dict) and r.get("text")]
        return recs, "桥提供的群公开记录"
    if ctx["platform"] == "qq" and os.path.isfile(CHATLOG_QQ):
        rows = []
        try:
            with open(CHATLOG_QQ, encoding="utf-8", errors="ignore") as f:
                for line in f:
                    try:
                        d = json.loads(line)
                    except Exception:
                        continue
                    if (d.get("role") == "user"
                            and d.get("group_openid") == ctx["group_key"]
                            and d.get("text")):
                        rows.append(d)
        except OSError:
            rows = []
        context_rows = [d for d in rows if d.get("via") == "qq-group-context"]
        use = context_rows if context_rows else rows
        recs = [{"uid": "", "name": str(d.get("sender_name") or "群友"),
                 "text": str(d["text"])} for d in use]
        if recs:
            return recs, "本群公开聊天记录"
    stats = state.get("fun_stats", {}).get(gkey(ctx), {})
    recs = []
    for uid, rec in (stats.get("speakers") or {}).items():
        words = []
        for w, c in (rec.get("words") or {}).items():
            words += [w] * c
        recs.append({"uid": uid, "name": rec.get("name", "群友"),
                     "text": " ".join(words), "count": rec.get("count", 0),
                     "precounted": True})
    if recs:
        return recs, "本群公开消息聚合统计（repeat_check 采集）"
    return [], ""

def _word_counts(state, ctx):
    recs, source = _group_records(state, ctx)
    counter = Counter()
    speakers = Counter()
    for r in recs:
        if _is_optout(state, ctx, uid=r["uid"] or None, name=r["name"]):
            continue
        if r.get("precounted"):
            speakers[r["name"]] += r.get("count", 1)
            for w in r["text"].split():
                counter[w] += 1
        else:
            speakers[r["name"]] += 1
            counter.update(tokenize(r["text"]))
    for w in list(counter):
        if len(w) == 2:
            for tri, c in counter.items():
                if len(tri) == 3 and w in tri and c >= counter[w] * 0.9:
                    counter[w] = 0
                    break
    counter = Counter({w: c for w, c in counter.items() if c >= 2})
    return counter, speakers, source

def _wordcloud_image(counter):
    from PIL import Image, ImageDraw
    W, H = 1000, 640
    img = Image.new("RGB", (W, H), (255, 250, 240))
    d = ImageDraw.Draw(img)
    words = counter.most_common(60)
    if not words:
        return None
    max_c = words[0][1]
    palette = [(230, 110, 60), (70, 140, 200), (80, 175, 110), (200, 90, 150),
               (140, 110, 210), (220, 170, 50), (90, 180, 190), (120, 120, 130)]
    cell = 10
    occupied = set()
    rng = random.Random(42)
    for i, (word, c) in enumerate(words):
        size = int(24 + 64 * (c / max_c) ** 0.6)
        font = get_font(size)
        if not font:
            return None
        tw = d.textlength(word, font=font)
        th = size * 1.15
        for _try in range(300):
            if i == 0:
                x, y = (W - tw) / 2, (H - th) / 2
            else:
                angle = rng.uniform(0, math.pi * 2)
                radius = rng.uniform(0, 1) ** 0.6
                x = W / 2 + math.cos(angle) * radius * (W / 2 - tw / 2 - 16) - tw / 2
                y = H / 2 + math.sin(angle) * radius * (H / 2 - th / 2 - 16) - th / 2
            if x < 8 or y < 8 or x + tw > W - 8 or y + th > H - 8:
                continue
            cells = {(int((x + dx) // cell), int((y + dy) // cell))
                     for dx in range(0, int(tw), cell)
                     for dy in range(0, int(th), cell)}
            if cells & occupied:
                continue
            occupied |= cells
            d.text((x, y), word, font=font, fill=palette[i % len(palette)])
            break
    path = img_path("wordcloud")
    img.save(path, "PNG")
    return path

def cmd_wordcloud(state, ctx, arg):
    arg = (arg or "").strip()
    if arg in ("退出", "退出统计", "别统计我"):
        if not _is_optout(state, ctx, uid=ctx["uid"]):
            _optout_list(state, ctx).append({"uid": ctx["uid"], "name": ctx["name"]})
        stats = state.get("fun_stats", {}).get(gkey(ctx), {})
        (stats.get("speakers") or {}).pop(ctx["uid"], None)
        return ok("☁️ %s 已退出词云/发言榜统计，之后你的发言不采集、也不出现在榜里。"
                  "想回来 /词云 加入。" % ctx["name"])
    if arg in ("加入", "恢复统计"):
        lst = _optout_list(state, ctx)
        state["fun_optout"][gkey(ctx)] = [o for o in lst if o.get("uid") != ctx["uid"]]
        return ok("☁️ %s 已恢复统计。" % ctx["name"])
    if arg == "状态":
        out = _is_optout(state, ctx, uid=ctx["uid"])
        return ok("☁️ %s 当前%s词云统计里。/词云 生成，/词云 退出，/词云 加入。"
                  % (ctx["name"], "已退出" if out else "在"))
    wait = cooldown_left(state, ctx, "wordcloud", 30, per_group=True)
    if wait:
        return ok("☁️ 词云刚生成过，%d秒后再来。" % wait)
    counter, _speakers, source = _word_counts(state, ctx)
    if len(counter) < 8:
        extra = "" if source else "这边还没有可用的群记录数据源，桥接上复读检测后会开始积累。"
        return ok("☁️ 本群公开记录还太少，攒不出词云（已退出统计的人不算）。%s多聊一阵再来 /词云。"
                  % extra)
    stamp_cooldown(state, ctx, "wordcloud", per_group=True)
    try:
        path = _wordcloud_image(counter)
    except Exception:
        path = None
    top = "、".join("%s×%d" % (w, c) for w, c in counter.most_common(8))
    text = "☁️ 本群词云来啦（数据源：%s，已退出统计的人不算）。高频词：%s。" % (source, top)
    if path:
        return ok(text, image_path=path)
    return ok(text + "\n（图片生成失败，先看文字版）")

def cmd_speaker_rank(state, ctx, arg):
    arg = (arg or "").strip()
    _counter, speakers, source = _word_counts(state, ctx)
    if not speakers:
        extra = "" if source else "桥接上复读检测后会开始积累本群统计。"
        return ok("🏆 本群还没有可用的公开发言记录，排不了榜。%s" % extra)
    ranked = speakers.most_common(10)
    total = sum(speakers.values())
    lines = ["🏆 发言榜（%s，共%d条，已退出统计的人不算）：" % (source, total)]
    medals = ["🥇", "🥈", "🥉"]
    for i, (name, c) in enumerate(ranked):
        prefix = medals[i] if i < 3 else "%d." % (i + 1)
        lines.append("%s %s %d条" % (prefix, name, c))
    text = "\n".join(lines)
    if arg in ("文本", "文字", "text"):
        return ok(text)
    try:
        from PIL import Image, ImageDraw
        W, row_h = 760, 56
        H = 90 + row_h * len(ranked) + 24
        img = Image.new("RGB", (W, H), (255, 250, 240))
        d = ImageDraw.Draw(img)
        f_title, f_body = get_font(36), get_font(30)
        if not f_title or not f_body:
            return ok(text)
        d.text((36, 26), "发言榜", font=f_title, fill=(90, 60, 40))
        max_c = ranked[0][1]
        colors = [(245, 180, 60), (190, 195, 205), (220, 150, 100)]
        for i, (name, c) in enumerate(ranked):
            y = 90 + i * row_h
            d.text((36, y + 8), ("%d. %s" % (i + 1, name))[:14],
                   font=f_body, fill=(70, 55, 40))
            bar_w = int(300 * c / max_c)
            d.rounded_rectangle([330, y + 10, 330 + max(bar_w, 8), y + 38], radius=8,
                                fill=colors[i] if i < 3 else (150, 190, 220))
            d.text((344 + bar_w, y + 8), str(c), font=f_body, fill=(70, 55, 40))
        path = img_path("speakerrank")
        img.save(path, "PNG")
        return ok(text, image_path=path)
    except Exception:
        return ok(text)

# ------------------------------------------------------------------ 复读打断
REPEAT_BREAK_LINES = [
    "✋ 打断复读！已经五个人排队了，再复读下去要变成合唱团了，换个话题吧。",
    "✋ 停——复读到此为止。你们是商量好的吗？来聊点新的。",
    "✋ 打断！复读机也要休息一下。谁来起个新话题？",
    "✋ 复读五连了，我来当那个破坏队形的人。散了散了，聊正事。",
]

def _record_stats(state, ctx, text):
    if _is_optout(state, ctx, uid=ctx["uid"], name=ctx["name"]):
        return
    stats = state.setdefault("fun_stats", {}).setdefault(gkey(ctx), {"speakers": {}})
    rec = stats["speakers"].setdefault(ctx["uid"],
                                       {"name": ctx["name"], "count": 0, "words": {}})
    rec["name"] = ctx["name"]
    rec["count"] += 1
    words = rec.setdefault("words", {})
    for w in tokenize(text):
        words[w] = words.get(w, 0) + 1
    if len(words) > 2000:
        rec["words"] = dict(sorted(words.items(), key=lambda kv: -kv[1])[:1200])

def cmd_repeat_check(state, ctx, arg):
    text = (arg or ctx.get("text") or "").strip()
    none = {"ok": True, "text": "",
            "repeat": {"count": 0, "distinct": 0, "action": "none"}}
    if ctx.get("is_bot") or ctx.get("bot"):
        return none
    if not text or text.startswith("/") or len(text) < 2:
        return none
    _record_stats(state, ctx, text)
    norm = re.sub(r"\s+", "", text)
    h = hashlib.sha256(norm.encode()).hexdigest()[:16]
    streaks = state.setdefault("fun_repeat", {})
    streak = streaks.get(gkey(ctx))
    now = time.time()
    if not streak or streak.get("hash") != h or now - streak.get("last_at", 0) > 600:
        streaks[gkey(ctx)] = {"hash": h, "uids": [ctx["uid"]], "count": 1,
                              "broken": False, "last_at": now}
        return {"ok": True, "text": "",
                "repeat": {"count": 1, "distinct": 1, "action": "none"}}
    streak["count"] += 1
    streak["last_at"] = now
    if ctx["uid"] not in streak["uids"]:
        streak["uids"].append(ctx["uid"])
    distinct = len(streak["uids"])
    if distinct >= 5 and not streak["broken"]:
        streak["broken"] = True
        return {"ok": True, "text": random.choice(REPEAT_BREAK_LINES),
                "action": {"type": "repeat_break"},
                "repeat": {"count": streak["count"], "distinct": distinct,
                           "action": "break"}}
    return {"ok": True, "text": "",
            "repeat": {"count": streak["count"], "distinct": distinct,
                       "action": "none"}}

# ------------------------------------------------------------------ 拍一拍/摸头杀
PAT_TYPES = {"拍一拍": "拍了拍", "摸头": "摸了摸头", "抱抱": "抱了抱",
             "戳戳": "戳了戳", "贴贴": "贴了贴"}
PAT_REACTIONS = ["对方愣了一下，然后笑了。", "对方的呆毛晃了晃。",
                 "对方小声说了句「干嘛啦」。", "对方反手也拍了回来（精神上）。",
                 "空气里飘起一点点粉色泡泡。", "对方假装没反应，耳朵有点红。"]

def cmd_pat(state, ctx, arg):
    arg = (arg or "").strip()
    pats = state.setdefault("fun_pat", {}).setdefault(gkey(ctx), {})
    affection = state.setdefault("fun_affection", {})
    if arg in ("状态", "我的"):
        sent = sum(v["count"] for k, v in pats.items()
                   if k.startswith(ctx["uid"] + "->"))
        received = sum(v["count"] for k, v in pats.items()
                       if k.endswith("->" + ctx["uid"]))
        return ok("🫳 %s 在本群拍过别人%d次，被拍%d次，好感值%d。/拍一拍 @群友 继续互动。"
                  % (ctx["name"], sent, received, affection.get(ctx["uid"], 0)))
    kind = next((k for k in PAT_TYPES if k in arg), "拍一拍")
    tgt = target_of(ctx)
    if tgt:
        target = {"uid": str(tgt.get("uid") or tgt.get("name") or ""),
                  "name": str(tgt.get("name") or "群友")}
    elif "锐喵" in arg:
        target = {"uid": "bot:ruimiao", "name": "锐喵"}
    else:
        prev = next((p for p in ctx.get("prev_speakers") or []
                     if isinstance(p, dict) and str(p.get("uid")) != ctx["uid"]
                     and not p.get("bot")), None)
        if not prev:
            return ok("🫳 拍谁呀？/拍一拍 @群友，或者 /拍一拍 锐喵 拍我。")
        target = {"uid": str(prev.get("uid") or prev.get("name") or ""),
                  "name": str(prev.get("name") or "群友")}
    if target["uid"] == ctx["uid"]:
        return ok("🫳 自己拍自己？那我帮你拍一下，乖。")
    wait = cooldown_left(state, ctx, "pat", 10)
    if wait:
        return ok("🫳 拍太快啦，%d秒后再拍。" % wait)
    stamp_cooldown(state, ctx, "pat")
    key = "%s->%s" % (ctx["uid"], target["uid"])
    rec = pats.setdefault(key, {"count": 0, "day": today_str(), "day_count": 0,
                                "from_name": ctx["name"], "to_name": target["name"]})
    if rec.get("day") != today_str():
        rec.update({"day": today_str(), "day_count": 0})
    rec["count"] += 1
    rec["day_count"] += 1
    rec["from_name"], rec["to_name"] = ctx["name"], target["name"]
    gain = 0
    if rec["day_count"] <= 5 or ctx["rule_break"]:
        gain = 1
        affection[target["uid"]] = affection.get(target["uid"], 0) + 1
    milestone = ""
    if rec["count"] in (10, 50, 100, 200):
        milestone = "\n🎉 这是%s 第%d次%s%s，老熟人了！" % (
            ctx["name"], rec["count"], PAT_TYPES[kind], target["name"])
    cap_note = "" if gain else "（今天对同一个人好感已刷满，只计数不涨好感）"
    return ok("🫳 %s %s %s（第%d次）。%s好感+%d%s%s"
              % (ctx["name"], PAT_TYPES[kind], target["name"], rec["count"],
                 random.choice(PAT_REACTIONS), gain, cap_note, milestone))

COMMANDS = {
    "petpet": cmd_petpet, "grass": cmd_grass, "wordcloud": cmd_wordcloud,
    "speaker_rank": cmd_speaker_rank, "repeat_check": cmd_repeat_check,
    "pat": cmd_pat,
}

def main():
    p = argparse.ArgumentParser(description="QQ 锐喵第二批整活模块 batch2")
    p.add_argument("cmd", nargs="?", default="")
    p.add_argument("--ctx", default="{}")
    p.add_argument("--arg", default="")
    a, _unknown = p.parse_known_args()
    if a.cmd not in COMMANDS:
        emit(err("未知指令「%s」，可用：%s。" % (a.cmd, ", ".join(COMMANDS))))
    ctx = parse_ctx(a.ctx)
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    lock_fd = os.open(LOCK_PATH, os.O_WRONLY | os.O_CREAT, 0o600)
    with os.fdopen(lock_fd, "w") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        state = load_state()
        try:
            result = COMMANDS[a.cmd](state, ctx, a.arg or "")
        except Exception as exc:
            result = err("整活模块出错啦（%s），稍后再试。" % type(exc).__name__)
        save_state(state)
    emit(result)

if __name__ == "__main__":
    main()
