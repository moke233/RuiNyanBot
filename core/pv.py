#!/usr/bin/env python3
"""唱歌 PV (2026-12-26): 唱歌存档 + 动态漫镜头语言, 无 Galgame 对话框。

入口 (sing.py 转发): /唱歌 PV [歌名] [PV字幕|卡拉OK|普通字幕|无字幕] [横屏|竖屏] [角色 <名>] (默认竖屏9:16, 横屏16:9; 素材复用只重合成)
  角色默认锐喵立绘差分; 换角色查图库/头像库存/存档生图参考, 无库存明说降级回锐喵。
  无歌名=最近一首存档; 字幕默认 PV字幕。
点唱带 PV: /唱歌 带伴奏 PV 主题 -> 唱完音频先发, PV 补发 (sing.py job 标记)。
时间轴: 存档 score.json 音符时值 (本地档); 无 score 按歌词行均分时长估算。
副歌: 重复歌词行自动识别, 高潮镜头推近+粒子加密+暖色辉光。
素材: 存档 pv_assets/key*.{webp,png,jpg} 优先复用 (智能体生图补 3-6 张存这里,
  生图提示词二选一: 纯场景无角色, 或锐喵本人融入画面; 带其他角色主体的
  关键图也可按需求当画面主体用, 但不再叠贴锐喵, 纯场景才贴/融入,
  主体判定见 asset_subject / pv_assets/manifest.json 标注,
  换字幕只重合成不重生); 没有则现成素材降级 (动态漫背景+锐喵立绘),
  回复明说降级。纯本地无生图 provider 时走降级版, 不冒充生图素材。
合成: PIL 逐帧 (Ken Burns 推拉/横移+交叉淡化+余烬粒子) -> ffmpeg 合音频。
  构图以关键图大画面为主, 角色按段落半身/特写/剪影/不出现, 不贴整身小图。
  无对话层/说话人框, 只有歌词字幕三档: pv(大字排版)/karaoke(逐字变色)/plain(整句底栏)。
"""
import json, math, os, random, re, subprocess, sys
from fractions import Fraction

# 仓库版: core/pv.py, 数据在仓库根 data/ (QQ_DATA_DIR 可覆盖)
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.environ.get("QQ_DATA_DIR") or os.path.join(BASE, "data")
ARCHIVE_DIR = os.path.join(DATA, "sing_archive")
ASSET_DIR = os.path.join(DATA, "motion_comic_assets")
FONT_CANDIDATES = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]
W, H, FPS = 720, 1280, 24  # 默认竖屏; render_pv 按 aspect 改
ASPECTS = {"portrait": (720, 1280, "竖屏9:16"),
           "landscape": (1280, 720, "横屏16:9")}
_ASPECT_WORDS = [("landscape", r"横屏|横版|16\s*[:：/]\s*9|landscape"),
                 ("portrait", r"竖屏|竖版|9\s*[:：/]\s*16|portrait")]

# 素材过滤 (2026-12-26 主人定): 带虚线/参考线的三视图人设图不作素材,
# 只用透明立绘差分/定妆图。文件名命中 turnaround/sheet/三视图/人设图等
# 直接排除; 从三视图抠出的立绘带横穿身体的透明缝 (参考线位置整行透明),
# 内容检测一并排除, 免得换个名字又混进来。
_DASHED_NAME = re.compile(
    r"ruimiao[_-](?:front|side|back)\b|turnaround|reference[-_ ]?sheet|character[-_ ]?sheet|"
    r"model[-_ ]?sheet|sprite[-_ ]?sheet|三视图|人设图|设定图|虚线|dashed",
    re.I)
_dashed_cache = {}


def is_dashed_sheet(path):
    """带虚线参考线的三视图人设图 (或从中抠出的立绘) 返回 True。"""
    if not path:
        return False
    if _DASHED_NAME.search(os.path.basename(str(path))):
        return True
    if path in _dashed_cache:
        return _dashed_cache[path]
    bad = False
    try:
        from PIL import Image
        im = Image.open(path)
        if im.mode in ("RGBA", "LA") or "transparency" in im.info:
            a = im.convert("RGBA").getchannel("A")
            w, h = a.size
            if w > 40 and h > 120:
                px = a.load()
                cov = [sum(1 for x in range(w) if px[x, y] > 128) / w
                       for y in range(h)]
                slits = [y for y in range(5, h - 5)
                         if cov[y] < 0.02 and cov[y - 3] > 0.3
                         and cov[y + 3] > 0.3]
                bad = len(slits) >= 2
    except Exception:
        bad = False
    _dashed_cache[path] = bad
    return bad


def clean_assets(paths):
    """素材池过滤: 排除虚线三视图人设图, 只留差分/定妆/场景图。"""
    return [p for p in paths if p and not is_dashed_sheet(p)]


SUB_MODES = {"pv": "PV字幕", "karaoke": "卡拉OK字幕",
             "plain": "普通字幕", "none": "无字幕"}  # 默认 PV字幕
_SUB_WORDS = [
    ("none", r"无字幕|沒字幕|没字幕|关闭字幕|關閉字幕|no\s*subtitles?"),
    ("karaoke", r"卡拉\s*(?:OK|ＯＫ|ok)|karaoke|逐字"),
    ("plain", r"普通字幕|普通|plain|整句"),
    ("pv", r"PV字幕|pv字幕|大字"),
]


def parse_pv_arg(arg):
    """认 PV 入口: 返回 (歌名或'', 字幕档, 角色名, 画幅) 或 None。
    形如 PV / PV 歌名 / PV 卡拉OK / PV 歌名 普通字幕 角色 芙宁娜 / 歌名 PV。
    角色默认锐喵。"""
    a = (arg or "").strip()
    m = re.search(r"(?<![A-Za-z])PV(?![A-Za-z])|ＰＶ|pv(?![A-Za-z])", a)
    if not m:
        return None
    rest = (a[:m.start()] + " " + a[m.end():]).strip(" ，,、:：")
    role = "锐喵"
    rm = re.search(r"角色\s*[:：]?\s*(\S+)", rest)
    if rm:
        role = rm.group(1).strip(" ，,、")
        rest = (rest[:rm.start()] + " " + rest[rm.end():]).strip(" ，,、")
    aspect = "portrait"
    for name, pat in _ASPECT_WORDS:
        mm = re.search(pat, rest, re.I)
        if mm:
            aspect = name
            rest = (rest[:mm.start()] + " " + rest[mm.end():]).strip(" ，,、")
            break
    mode = "pv"
    for name, pat in _SUB_WORDS:
        mm = re.search(pat, rest, re.I)
        if mm:
            mode = name
            rest = (rest[:mm.start()] + " " + rest[mm.end():]).strip(" ，,、")
            break
    return rest, mode, role, aspect


def strip_pv_flag(arg):
    """点唱带 PV: 返回 (去掉 PV 的参数, 字幕档或 None)。"""
    got = parse_pv_arg(arg)
    if not got:
        return arg, None, "锐喵", "portrait"
    return got


def find_archive(title=""):
    """按歌名找存档 (精确>包含>最近); 返回 (dir, meta) 或 (None, None)。"""
    idx = os.path.join(ARCHIVE_DIR, "index.jsonl")
    rows = []
    if os.path.isfile(idx):
        for line in open(idx, encoding="utf-8"):
            try:
                rows.append(json.loads(line))
            except Exception:
                pass
    rows = [r for r in rows if os.path.isfile(
        os.path.join(ARCHIVE_DIR, r.get("id", ""), "meta.json"))]
    if not rows:
        return None, None
    pick = None
    if title:
        t = re.sub(r"\s+", "", title)
        for r in reversed(rows):
            if re.sub(r"\s+", "", r.get("title", "")) == t:
                pick = r; break
        if not pick:
            for r in reversed(rows):
                if t in re.sub(r"\s+", "", r.get("title", "")):
                    pick = r; break
        if not pick:
            return None, None
    else:
        pick = rows[-1]
    d = os.path.join(ARCHIVE_DIR, pick["id"])
    meta = json.load(open(os.path.join(d, "meta.json"), encoding="utf-8"))
    return d, meta


def timeline(archive_dir, meta):
    """歌词行时间轴: [{text,start,end,chars:[(ch,start,end)],chorus}]。
    score.json 音符时值优先; 带伴奏有 4 拍前奏偏移 (local_sing adelay)。"""
    bpm = float(meta.get("bpm") or 120)
    beat = 60.0 / bpm
    offset = 4 * beat if meta.get("accompaniment") else 0.0
    lines = []
    score_path = os.path.join(archive_dir, "score.json")
    if os.path.isfile(score_path):
        try:
            score = json.load(open(score_path, encoding="utf-8"))
            t, cur = offset, []
            for note in score.get("notes") or []:
                ch, dur = note[0], float(Fraction(str(note[2]))) * 4 * beat
                if ch in ("SP", "AP", "R"):
                    if cur:
                        lines.append(cur); cur = []
                else:
                    cur.append((ch, t, t + dur))
                t += dur
            if cur:
                lines.append(cur)
        except Exception:
            lines = []
    if not lines:  # 无谱面: 歌词按空格/标点分行均分 (Suno 等)
        text = (meta.get("lyrics") or "").strip()
        parts = [p for p in re.split(r"[\s，。！？、；：,.!?;]+", text) if p]
        total = float(meta.get("duration") or 30)
        span = max(1.0, (total - offset)) / max(1, len(parts))
        for i, p in enumerate(parts):
            s = offset + i * span
            step = span / max(1, len(p))
            lines.append([(c, s + j * step, s + (j + 1) * step)
                          for j, c in enumerate(p)])
    out = []
    counts = {}
    for cur in lines:
        text = "".join(c for c, _, _ in cur)
        counts[text] = counts.get(text, 0) + 1
    for cur in lines:
        text = "".join(c for c, _, _ in cur)
        out.append({"text": text, "start": cur[0][1], "end": cur[-1][2],
                    "chars": cur, "chorus": counts.get(text, 0) > 1})
    return out


def audio_path(archive_dir, meta):
    for name in ("song.mp3", "accompaniment.mp3", "vocal.mp3"):
        p = os.path.join(archive_dir, name)
        if os.path.isfile(p):
            return p
    f = (meta.get("files") or {}).get("mp3")
    return f if f and os.path.isfile(f) else None


def audio_duration(path, fallback=30.0):
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                            "format=duration", "-of", "csv=p=0", path],
                           capture_output=True, text=True, timeout=30)
        return float(r.stdout.strip())
    except Exception:
        return fallback


def asset_subject(path):
    """关键图主体判定: character(自带角色主体)/scene(纯场景)/ruimiao(锐喵已融入)。
    顺序: pv_assets/manifest.json 标注 > 文件名提示 (_scene/_char/_ruimiao)
    > 本地背景 bg_* 为纯场景 > key* 生图默认按带角色主体处理 (宁可不贴,
    不双角色叠贴)。带角色的关键图不弃用, 按需求当画面主体, 只是不贴锐喵;
    纯场景才按段落贴/融入锐喵; 锐喵已融入画面的也不再贴。"""
    if not path:
        return "scene"
    base = os.path.basename(str(path))
    man = os.path.join(os.path.dirname(str(path)), "manifest.json")
    if os.path.isfile(man):
        try:
            table = json.load(open(man, encoding="utf-8"))
            v = table.get(base) or {}
            subj = v.get("subject") if isinstance(v, dict) else v
            if subj in ("character", "scene", "ruimiao"):
                return subj
        except Exception:
            pass
    low = base.lower()
    if re.search(r"[_-]scene\b|纯场景|无角色", low):
        return "scene"
    if re.search(r"[_-]ruimiao\b", low):
        return "ruimiao"
    if re.search(r"[_-](?:char|character)\b", low):
        return "character"
    if low.startswith("bg_"):
        return "scene"
    if re.match(r"key\d+", low):
        return "character"
    return "scene"


def collect_assets(archive_dir):
    """素材: 存档 pv_assets/key* 优先 (生图补齐存这里复用);
    没有 -> 现成素材降级 (动态漫背景), 返回 (paths, degraded)。"""
    d = os.path.join(archive_dir, "pv_assets")
    keys = []
    if os.path.isdir(d):
        keys = sorted(os.path.join(d, f) for f in os.listdir(d)
                      if re.match(r"key\d+\.(webp|png|jpe?g)$", f, re.I))
    keys = clean_assets(keys)
    if keys:
        return keys, False
    bgs = [os.path.join(ASSET_DIR, f) for f in
           ("bg_riverside.jpg", "bg_street.jpg", "bg_classroom.jpg",
            "bg_bedroom.jpg")]
    bgs = clean_assets([p for p in bgs if os.path.isfile(p)])
    return bgs, True


def _font(size):
    from PIL import ImageFont
    for fp in FONT_CANDIDATES:
        if os.path.isfile(fp):
            try:
                return ImageFont.truetype(fp, size)
            except Exception:
                pass
    return ImageFont.load_default()


def _cover(img, w, h):
    from PIL import Image
    s = max(w / img.width, h / img.height)
    img = img.resize((int(img.width * s) + 1, int(img.height * s) + 1),
                     Image.LANCZOS)
    x, y = (img.width - w) // 2, (img.height - h) // 2
    return img.crop((x, y, x + w, y + h))


def _ken_burns(img, t01, chorus, seed):
    """镜头: 主歌慢推+横移, 副歌推得更狠; 裁切窗插值。"""
    from PIL import Image
    zoom0, zoom1 = (1.02, 1.22) if chorus else (1.0, 1.10)
    z = zoom0 + (zoom1 - zoom0) * t01
    cw, ch = int(W / z), int(H / z)
    drift = (seed % 3 - 1) * 0.03
    cx = 0.5 + drift * (t01 - 0.5) * 2
    cy = 0.46 - 0.03 * t01
    x = int(max(0, min(img.width - cw, cx * img.width - cw / 2)))
    y = int(max(0, min(img.height - ch, cy * img.height - ch / 2)))
    return img.crop((x, y, x + cw, y + ch)).resize((W, H), Image.LANCZOS)


def _particles(draw, t, chorus, rng_points):
    n = 90 if chorus else 45
    for i in range(n):
        px, py, sp, sz = rng_points[i % len(rng_points)]
        y = (py - t * sp) % 1.0
        x = (px + 0.02 * math.sin(t * 1.3 + i)) % 1.0
        a = int(90 + 120 * abs(math.sin(t * 2 + i * 1.7)))
        r = sz * (2.2 if chorus else 1.6)
        draw.ellipse([x * W - r, y * H - r, x * W + r, y * H + r],
                     fill=(255, 190, 110, a))


def _text_center(draw, text, y, font, fill, stroke=3):
    bbox = draw.textbbox((0, 0), text, font=font, stroke_width=stroke)
    x = (W - (bbox[2] - bbox[0])) // 2 - bbox[0]
    draw.text((x, y), text, font=font, fill=fill,
              stroke_width=stroke, stroke_fill=(10, 10, 18, 220))


def _draw_subtitle(frame, line, t, mode, title):
    if mode == "none":  # 无字幕档: 全程无文字, 含歌名卡
        return
    from PIL import Image, ImageDraw
    d = ImageDraw.Draw(frame, "RGBA")
    if line is None:  # 前奏/尾奏: 歌名卡
        _text_center(d, f"《{title}》", int(H * 0.40), _font(52),
                     (255, 240, 210, 255), stroke=4)
        _text_center(d, "PV", int(H * 0.40) + 84, _font(34),
                     (255, 205, 120, 235), stroke=3)
        return
    text = line["text"]
    if mode == "pv":
        size = 64 if line["chorus"] else 56
        font = _font(size)
        while size > 30 and d.textlength(text, font=font) > W * 0.92:
            size -= 4; font = _font(size)
        y = int(H * (0.72 if line["chorus"] else 0.76))
        # 淡入
        a = min(1.0, max(0.0, (t - line["start"]) / 0.25))
        fill = (255, 225, 160, int(255 * a)) if line["chorus"] \
            else (255, 255, 255, int(255 * a))
        _text_center(d, text, y, font, fill, stroke=4)
    elif mode == "karaoke":
        font = _font(46)
        while d.textlength(text, font=font) > W * 0.94 and font.size > 26:
            font = _font(font.size - 4)
        total = d.textlength(text, font=font)
        x = (W - total) / 2
        y = int(H * 0.86)
        d.rectangle([0, y - 18, W, y + 78], fill=(12, 12, 20, 150))
        for ch, s, e in line["chars"]:
            done = t >= e
            cur = s <= t < e
            fill = (255, 205, 90, 255) if (done or cur) else (240, 240, 240, 255)
            d.text((x, y), ch, font=font, fill=fill,
                   stroke_width=2, stroke_fill=(10, 10, 18, 220))
            x += d.textlength(ch, font=font)
    else:  # plain 整句底栏, 无说话人框
        font = _font(42)
        while d.textlength(text, font=font) > W * 0.92 and font.size > 24:
            font = _font(font.size - 4)
        y = int(H * 0.875)
        d.rectangle([0, y - 16, W, y + 72], fill=(12, 12, 20, 165))
        _text_center(d, text, y, font, (255, 255, 255, 255), stroke=2)


_SPRITE_SETS = {
    # 只用透明差分; ruimiao_front 是三视图抠图带参考线, 不作素材
    "锐喵": ["expr_happy.png", "expr_proud.png", "expr_thinking.png",
             "expr_surprised.png", "expr_shy.png"],
    "飛龍在天": ["cp_feilong_happy.png", "cp_feilong_proud.png",
                 "cp_feilong_angry.png", "cp_feilong_thinking.png"],
    "调戏闺蜜": ["cp_tiaoxi_neutral.png", "cp_tiaoxi_happy.png",
                 "cp_tiaoxi_proud.png", "cp_tiaoxi_thinking.png"],
}
_ROLE_ALIASES = {"飞龙在天": "飛龍在天", "飛龍": "飛龍在天", "飞龙": "飛龍在天",
                 "大叔": "飛龍在天", "闺蜜": "调戏闺蜜", "ruimiao": "锐喵"}


def resolve_role(role, archive_dir):
    """角色素材解析: 返回 dict(kind, name, sprites/gallery/avatar, note)。
    顺序: 存档生图参考 role_<名>* > 内置透明差分(锐喵/CP) > 图库立绘
    > 头像库存(徽章降级) > 无库存降级回锐喵并明说。"""
    name = _ROLE_ALIASES.get((role or "锐喵").strip(), (role or "锐喵").strip())
    d = os.path.join(archive_dir, "pv_assets")
    if os.path.isdir(d):
        refs = clean_assets(sorted(
            os.path.join(d, f) for f in os.listdir(d)
            if f.startswith(f"role_{name}") and
            re.search(r"\.(webp|png|jpe?g)$", f, re.I)))
        if refs:
            return {"kind": "gallery", "name": name, "images": refs,
                    "note": f"角色{name}用存档生图参考图"}
    if name in _SPRITE_SETS:
        sprites = [os.path.join(ASSET_DIR, f) for f in _SPRITE_SETS[name]]
        sprites = clean_assets([p for p in sprites if os.path.isfile(p)])
        if sprites:
            return {"kind": "sprites", "name": name, "sprites": sprites,
                    "note": f"角色{name}立绘差分"}
    gal = os.path.join(DATA, "gallery")
    if os.path.isdir(gal):
        cands = [x for x in os.listdir(gal)
                 if x == name or x.endswith("·" + name) or name in x]
        cands.sort(key=lambda x: (x != name, len(x)))
        for c in cands:
            cd = os.path.join(gal, c)
            if os.path.isdir(cd):
                imgs = clean_assets(sorted(
                    os.path.join(cd, f) for f in os.listdir(cd)
                    if re.search(r"\.(webp|png|jpe?g)$", f, re.I)))
                if imgs:
                    return {"kind": "gallery", "name": name,
                            "images": imgs[:6],
                            "note": f"角色{name}用图库立绘（{c}）"}
    idx = os.path.join(DATA, "reference", "avatar_index.json")
    if os.path.isfile(idx):
        try:
            table = json.load(open(idx, encoding="utf-8"))
        except Exception:
            table = {}
        for k, v in table.items():
            names = [k] + list(v.get("aliases") or [])
            if name in names or any(name in n for n in names):
                f = v.get("master") or v.get("file") or ""
                p = f if os.path.isabs(f) else os.path.join(os.path.dirname(DATA), f)
                if os.path.isfile(p) and not is_dashed_sheet(p):
                    return {"kind": "avatar", "name": name, "avatar": p,
                            "note": f"角色{name}只有头像库存，PV 里用头像徽章降级"
                                    "（不是立绘差分；发一张立绘/参考图可升级）"}
    sprites = [os.path.join(ASSET_DIR, f) for f in _SPRITE_SETS["锐喵"]]
    return {"kind": "sprites", "name": "锐喵",
            "sprites": clean_assets([p for p in sprites if os.path.isfile(p)]),
            "note": f"角色{name}本地没库存（图库/头像都没有），降级回锐喵立绘"}



# 纯本地素材池: 意象关键词 -> 现成背景/程序化色板 (无生图时匹配, 不冒充生图)
_LOCAL_POOL = [
    (r"江湖|河|海|水|月|桥|桃花|樱", "bg_riverside.jpg", ((24, 42, 78), (238, 170, 190))),
    (r"街|城|市|霓虹|雨夜|都市", "bg_street.jpg", ((18, 24, 52), (90, 120, 200))),
    (r"教室|学校|青春|毕业|课", "bg_classroom.jpg", ((70, 90, 130), (250, 220, 170))),
    (r"夜|梦|星|旌旗|战|王|穹|乾坤|灰", None, ((10, 16, 44), (120, 60, 90))),
    (r"雪|冬|冰", None, ((40, 70, 120), (230, 240, 255))),
    (r"春|花|桃|樱|暖", None, ((90, 60, 110), (255, 190, 200))),
    (r"秋|枫|落叶|黄昏", None, ((60, 40, 70), (240, 160, 90))),
]


def local_asset_pool(meta, n=4):
    """纯本地选素材: 歌名/歌词意象匹配现成背景, 不够程序化渐变补齐。
    返回 (paths, palettes, matched_words)。"""
    text = (meta.get("title") or "") + (meta.get("lyrics") or "")
    paths, palettes, matched = [], [], []
    for pat, bg, pal in _LOCAL_POOL:
        m = re.search(pat, text)
        if m:
            matched.append(m.group(0))
            if bg:
                p = os.path.join(ASSET_DIR, bg)
                if os.path.isfile(p) and p not in paths \
                        and not is_dashed_sheet(p):
                    paths.append(p)
            palettes.append(pal)
    # 兜底色板轮换补满分镜数
    fallback = [((16, 24, 56), (110, 80, 140)), ((30, 50, 90), (200, 140, 120)),
                ((24, 36, 72), (90, 160, 190)), ((44, 30, 70), (230, 170, 110))]
    i = 0
    while len(paths) + len(palettes) < n:
        palettes.append(fallback[i % len(fallback)]); i += 1
    return paths, palettes, matched


def _gradient_img(top, bottom):
    from PIL import Image
    img = Image.new("RGB", (int(W * 1.25), int(H * 1.25)))
    px = img.load()
    h = img.height
    for y in range(0, h, 4):
        t = y / max(1, h - 1)
        c = tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3))
        for yy in range(y, min(h, y + 4)):
            for x in range(0, img.width, 8):
                for dx in range(8):
                    if x + dx < img.width:
                        px[x + dx, yy] = c
    return img



# 构图 (2026-12-26 主人定): PV 以关键图大画面为主, 不默认整身小图贴前景。
# 角色按歌词段落选呈现: 副歌/燃向=半身, 抒情内省=特写,
# 夜/孤/影=剪影, 其余段落多不出现, 让关键图自己说话。
def composition_for(line, idx):
    """返回 none|half|closeup|silhouette。line=None 为歌名卡。"""
    if line is None:
        return "none"
    text = line.get("text") or ""
    if line.get("chorus") or re.search(r"燃|为王|战|绝不|破穹|镇守", text):
        return "half"
    if re.search(r"夜|孤|影|灰|残|长夜", text):
        return "silhouette"
    if re.search(r"心|梦|念|泪|笑|想|爱", text):
        return "closeup"
    return ("none", "half", "none", "closeup")[idx % 4]


def _sprite_variant(im, kind, aspect):
    """整身差分裁成半身/特写/剪影大图; 不返回整身小图。"""
    from PIL import Image
    bbox = im.getchannel("A").getbbox() or (0, 0, im.width, im.height)
    x0, y0, x1, y1 = bbox
    frac = {"half": 0.60, "silhouette": 0.60, "closeup": 0.36}[kind]
    crop = im.crop((x0, y0, x1, y0 + int((y1 - y0) * frac)))
    if kind == "silhouette":
        alpha = crop.getchannel("A").point(lambda a: int(a * 0.82))
        crop = Image.new("RGBA", crop.size, (12, 16, 34, 0))
        crop.putalpha(alpha)
    target_h = int(H * (0.92 if aspect == "landscape" else
                        (0.58 if kind == "closeup" else 0.66)))
    scale = target_h / max(1, crop.height)
    # 宽度封顶, 免得特写糊满屏; 超宽按宽缩
    max_w = int(W * (0.46 if aspect == "landscape" else 0.82))
    if crop.width * scale > max_w:
        scale = max_w / crop.width
    return crop.resize((max(1, int(crop.width * scale)),
                        max(1, int(crop.height * scale))), Image.LANCZOS)


def render_pv(archive_dir, meta, mode="pv", out_path=None, role="锐喵",
              aspect="portrait"):
    """合成 PV mp4; 返回 (out_path, notes, assets_used)。notes 含降级明说。"""
    from PIL import Image, ImageDraw
    global W, H
    aspect = aspect if aspect in ASPECTS else "portrait"
    W, H = ASPECTS[aspect][0], ASPECTS[aspect][1]
    lines = timeline(archive_dir, meta)
    audio = audio_path(archive_dir, meta)
    if not audio:
        raise FileNotFoundError("存档没有音频")
    dur = audio_duration(audio, float(meta.get("duration") or 30))
    assets, degraded = collect_assets(archive_dir)
    role_info = resolve_role(role, archive_dir)
    notes = [role_info["note"], f"画幅{ASPECTS[aspect][2]}，素材复用只重合成"]
    if role_info["kind"] == "gallery":
        assets = role_info["images"]  # 换角色: 图库/生图参考当分镜图
        degraded = False
    pool_palettes = []
    if degraded:
        pool_paths, pool_palettes, matched = local_asset_pool(meta)
        if pool_paths:
            assets = pool_paths
        notes.append("没有生图关键图，纯本地素材池降级合成"
                     + (f"（意象匹配：{'、'.join(matched)}）" if matched else ""))
    # 纯本地兜底: 素材池色板永远有图, 不因缺图失败
    # 每行分镜: 素材轮换, 副歌行优先靠后的高潮图 (key3 起)
    imgs = []  # (图, 主体) 主体=character/scene/ruimiao
    for p in assets:
        im = Image.open(p).convert("RGB")
        imgs.append((_cover(im, int(W * 1.25), int(H * 1.25)),
                     asset_subject(p)))
    for top, bottom in pool_palettes:
        imgs.append((_gradient_img(top, bottom), "scene"))
    if not imgs:
        imgs = [(_gradient_img((16, 24, 56), (110, 80, 140)), "scene")]
    _subj = [x[1] for x in imgs]
    if "character" in _subj:
        notes.append("关键图自带角色主体, 不叠贴锐喵")
    if "scene" in _subj and role_info["kind"] == "sprites":
        notes.append("纯场景段落按需求融入锐喵半身/特写/剪影")
    sprites = []
    if role_info["kind"] == "sprites":
        for sp in role_info["sprites"]:
            sprites.append(Image.open(sp).convert("RGBA"))
    _variant_cache = {}

    def variant(si, line, chorus):
        kind = composition_for(line, si)
        if kind == "none" or not sprites:
            return None
        src = sprites[(1 + si) % len(sprites)] if chorus \
            else sprites[si % len(sprites)]
        key = (id(src), kind, aspect)
        if key not in _variant_cache:
            _variant_cache[key] = _sprite_variant(src, kind, aspect)
        return _variant_cache[key]
    avatar = None
    if role_info["kind"] == "avatar":
        from PIL import ImageDraw as _ID
        av = _cover(Image.open(role_info["avatar"]).convert("RGB"), 220, 220)
        mask = Image.new("L", (220, 220), 0)
        _ID.Draw(mask).ellipse([0, 0, 220, 220], fill=255)
        avatar = Image.new("RGBA", (236, 236), (0, 0, 0, 0))
        _ID.Draw(avatar).ellipse([0, 0, 236, 236], fill=(255, 205, 120, 255))
        avatar.paste(av, (8, 8), mask)
    title = meta.get("title") or "无题"
    if not out_path:
        stem = re.sub(r'[\\/:*?"<>|《》\x00-\x1f]', " ", title).strip()[:80]
        out_path = os.path.join(archive_dir, f"《{stem}》（PV横屏）.mp4"
                                if aspect == "landscape" else f"《{stem}》（PV）.mp4")
    rng = random.Random(20261226)
    points = [(rng.random(), rng.random(), rng.uniform(0.015, 0.05),
               rng.uniform(0.8, 2.0)) for _ in range(120)]

    def shot_for(i, line):
        if line and line["chorus"] and len(imgs) >= 3:
            return imgs[2 + (i % max(1, len(imgs) - 2))] if len(imgs) > 3 \
                else imgs[2]
        return imgs[i % len(imgs)]

    # 分段: 前奏歌名卡 + 每行一镜 + 尾奏定格
    segs = []
    first = lines[0]["start"] if lines else dur
    if first > 0.3:
        segs.append((0.0, first, None, imgs[0], False))
    for i, ln in enumerate(lines):
        end = lines[i + 1]["start"] if i + 1 < len(lines) else min(dur, ln["end"] + 1.2)
        segs.append((ln["start"], max(end, ln["end"]), ln,
                     shot_for(i, ln), ln["chorus"]))
    if segs and segs[-1][1] < dur:
        s0, _, ln, im, ch = segs[-1]
        segs[-1] = (s0, dur, ln, im, ch)

    cmd = ["ffmpeg", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
           "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
           "-i", audio, "-map", "0:v", "-map", "1:a",
           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "23",
           "-preset", "medium", "-c:a", "aac", "-b:a", "160k",
           "-shortest", "-movflags", "+faststart", out_path]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    total_frames = int(dur * FPS)
    fade = 0.4
    try:
        for f in range(total_frames):
            t = f / FPS
            si = next((i for i, s in enumerate(segs) if s[0] <= t < s[1]),
                      len(segs) - 1)
            s0, s1, ln, (im, subj), chorus = segs[si]
            t01 = min(1.0, max(0.0, (t - s0) / max(0.1, s1 - s0)))
            frame = _ken_burns(im, t01, chorus, si)
            # 与下一镜交叉淡化
            if si + 1 < len(segs) and t > s1 - fade:
                ns = segs[si + 1]
                nf = _ken_burns(ns[3][0], 0.0, ns[4], si + 1)
                frame = Image.blend(frame, nf, (t - (s1 - fade)) / fade)
            frame = frame.convert("RGBA")
            # 关键图带角色主体/锐喵已融入: 不叠贴; 纯场景才融入
            sp = variant(si, ln, chorus) if subj == "scene" else None
            if sp is not None:
                # 半身/特写/剪影贴右下, 下沿出画, 不是整身小图
                bob = int(4 * math.sin(t * 2.2))
                frame.alpha_composite(
                    sp, (W - sp.width - int(W * 0.01),
                         H - sp.height + int(H * 0.04) + bob))
            if avatar is not None:
                frame.alpha_composite(avatar, (W - 256, int(H * 0.62)))
            if chorus:  # 高潮暖色辉光
                glow = Image.new("RGBA", (W, H), (255, 160, 60, 26))
                frame.alpha_composite(glow)
            d = ImageDraw.Draw(frame, "RGBA")
            _particles(d, t, chorus, points)
            # 暗角
            _draw_subtitle(frame, ln, t, mode, title)
            proc.stdin.write(frame.convert("RGB").tobytes())
    finally:
        proc.stdin.close()
        proc.wait(timeout=300)
    if proc.returncode != 0 or not os.path.isfile(out_path):
        raise RuntimeError("ffmpeg 合成失败")
    return out_path, notes, len(assets)


_STYLE_TAGS = {"rock": ["摇滚", "燃向"], "guofeng": ["国风", "古风"],
               "gufeng": ["古风", "国风"], "shuqing": ["抒情"],
               "erge": ["儿歌"], "pop": ["流行"], "liuxing": ["流行"]}
_IMAGERY = ["夜幕", "旌旗", "星火", "长夜", "山河", "乾坤", "穹苍", "阴阳",
            "灰飞烟灭", "江湖", "桃花", "月光", "星空", "大海", "樱花",
            "雪", "雨", "风", "梦", "光", "王", "战", "城", "心"]


def post_copy(meta, role="锐喵", aspect="portrait"):
    """投稿文案: 抖音/B站标题/简介/标签, 歌名+歌词意象生成,
    含音源署名 (绮萱+DiffSinger+AI合成), 可复制项单独成行。"""
    title = meta.get("title") or "无题"
    lyrics = (meta.get("lyrics") or "").replace(" ", "")
    imagery = [w for w in _IMAGERY if w in lyrics or w in title][:4]
    style = meta.get("style") or ""
    style_name = meta.get("style_name") or ""
    tags = ["AI唱歌", "原创歌曲", "PV"]
    tags += _STYLE_TAGS.get(style, [])
    if style_name and style_name not in tags:
        tags.append(style_name.replace("快歌", ""))
    tags += imagery[:3]
    if role and role != "锐喵":
        tags.append(role)
    tags = list(dict.fromkeys(tags))[:8]
    hook = ""
    lines = [x for x in re.split(r"[\s，。！？、]+", meta.get("lyrics") or "") if x]
    # 副歌钩子: 重复行优先
    for x in lines:
        if lines.count(x) > 1:
            hook = x; break
    if not hook:
        for kw in ("燃", "为王", "绝不", "战"):
            hit = [x for x in lines if kw in x]
            if hit:
                hook = hit[-1]; break
    if not hook and lines:
        hook = max(lines, key=len)
    credit = meta.get("credit") or "音源：绮萱 (DiffSinger)，AI合成"
    if "绮萱" in credit and "DiffSinger" not in credit:
        credit += " (DiffSinger)"
    if "AI" not in credit:
        credit += "，AI合成"
    role_txt = f"{role}出镜，" if role else ""
    dy_title = f"《{title}》{hook}｜AI唱歌PV" if hook else f"《{title}》AI唱歌PV"
    dy_desc = (f"{role_txt}现编现唱的{style_name or '原创'}PV，歌词意象："
               f"{'、'.join(imagery) if imagery else title}。{credit}。")
    bili_title = f"【AI唱歌PV】《{title}》{hook}" if hook else f"【AI唱歌PV】《{title}》"
    bili_desc = (f"现编歌词+本地音源演唱+动态漫镜头合成的PV，无对话框纯歌词字幕。\n"
                 f"歌名：《{title}》\n{credit}。\n"
                 f"角色：{role}。歌词意象：{'、'.join(imagery) if imagery else '见歌词'}。")
    dy = ("【抖音·竖屏】\n标题：\n" + dy_title + "\n简介：\n" + dy_desc +
          "\n标签：\n" + " ".join("#" + t for t in tags))
    bili = ("【B站·横屏】\n标题：\n" + bili_title + "\n简介：\n" + bili_desc +
            "\n标签：\n" + ",".join(tags))
    # 竖屏抖音优先, 横屏B站优先; 另一平台文案仍附上可投
    body = (bili + "\n" + dy) if aspect == "landscape" else (dy + "\n" + bili)
    return ("📝 投稿文案（" + ASPECTS.get(aspect, ASPECTS["portrait"])[2] +
            "，可直接复制）\n" + body)



def selftest():
    assert parse_pv_arg("PV") == ("", "pv", "锐喵", "portrait")
    assert parse_pv_arg("PV 横屏") == ("", "pv", "锐喵", "landscape")
    assert parse_pv_arg("PV 16:9 卡拉OK") == ("", "karaoke", "锐喵", "landscape")
    assert parse_pv_arg("PV 竖屏") == ("", "pv", "锐喵", "portrait")
    assert parse_pv_arg("PV 无字幕 横屏") == ("", "none", "锐喵", "landscape")
    assert SUB_MODES["pv"] == "PV字幕"  # 默认档
    assert parse_pv_arg("PV 夜幕 卡拉OK") == ("夜幕", "karaoke", "锐喵", "portrait")
    assert parse_pv_arg("PV 角色 芙宁娜") == ("", "pv", "芙宁娜", "portrait")
    assert parse_pv_arg("PV 夜幕 普通字幕 角色 飛龍") == ("夜幕", "plain", "飛龍", "portrait")
    assert parse_pv_arg("PV 普通字幕") == ("", "plain", "锐喵", "portrait")
    assert parse_pv_arg("古风 江南") is None
    d, meta = find_archive("夜幕压城风卷旌旗 孤身立")
    assert d, "样片存档不存在"
    lines = timeline(d, meta)
    assert len(lines) >= 8 and any(l["chorus"] for l in lines), lines
    assets, degraded = collect_assets(d)
    assert not any(is_dashed_sheet(p) for p in assets), assets
    for _n in ("ruimiao_front.png", "ruimiao_side.png", "ruimiao_back.png"):
        assert is_dashed_sheet("x/" + _n), "三视图抠图应被硬禁用"
        assert not os.path.isfile(os.path.join(ASSET_DIR, _n)), \
            "三视图抠图已移出素材目录"
    _expr = os.path.join(ASSET_DIR, "expr_happy.png")
    if os.path.isfile(_expr):
        assert not is_dashed_sheet(_expr), "干净差分不该误杀"
    assert is_dashed_sheet("x/ruimiao-turnaround.png")
    assert is_dashed_sheet("x/角色三视图.png")
    assert not is_dashed_sheet("x/expr_happy.png")
    assert composition_for(None, 0) == "none"
    assert composition_for({"text": "燃尽此身化吾为王", "chorus": True}, 0) == "half"
    assert composition_for({"text": "孤身立在天地之极", "chorus": False}, 1) == "silhouette"
    assert composition_for({"text": "心里有梦", "chorus": False}, 2) == "closeup"
    assert composition_for({"text": "山河倒转", "chorus": False}, 0) == "none"
    assert asset_subject("x/key1.webp") == "character"
    assert asset_subject("x/key1_scene.webp") == "scene"
    assert asset_subject("x/bg_street.jpg") == "scene"
    pc = post_copy(meta)
    assert "绮萱" in pc and "DiffSinger" in pc and "AI合成" in pc
    assert "【抖音·竖屏】" in pc and "【B站·横屏】" in pc
    assert post_copy(meta, aspect="landscape").index("【B站") < post_copy(meta, aspect="landscape").index("【抖音")
    print(pc)
    for r in ("锐喵", "芙宁娜", "不存在的角色xyz"):
        print("role", r, resolve_role(r, d)["kind"], resolve_role(r, d)["note"])
    print("selftest ok: lines", len(lines), "chorus",
          sum(l["chorus"] for l in lines), "assets", len(assets),
          "degraded", degraded)
    return True


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--selftest":
        selftest()
    elif len(sys.argv) > 2 and sys.argv[1] == "render":
        title = sys.argv[2]
        mode = sys.argv[3] if len(sys.argv) > 3 else "pv"
        role = sys.argv[4] if len(sys.argv) > 4 else "锐喵"
        aspect = sys.argv[5] if len(sys.argv) > 5 else "portrait"
        d, meta = find_archive(title)
        if not d:
            print("找不到存档:", title); sys.exit(1)
        out, notes, n = render_pv(d, meta, mode, role=role, aspect=aspect)
        print(out, f"assets={n}", "; ".join(notes))
        print(post_copy(meta, role, aspect))
    else:
        print(__doc__)
