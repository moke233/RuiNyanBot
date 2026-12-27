#!/usr/bin/env python3
"""显示模式 (2026-12-24): 菜单与面板图片/文本显示切换。

主指令 /显示模式，旧名 /图片模式 保留别名（内部文件名 image_mode.py 不变）。

专属切换: 指定的人(is_owner/rule_break)私聊可看, 只有主人能改;
群里/普通人不露。默认文本, 图片显示本地 Pillow 模板渲染秒出,
纯本地可兼容(只需 Pillow, 缺了自动退回文本不报错)。
头像用 2D 定妆图方形裁切(ImageOps.fit 只裁不拉伸), 不用三视图
母版(有参考虚线)。配置 data/display_mode.json(0600):
  {"menu": "text|image", "panel": "text|image"}
调用: image_mode.py show|get --ctx '<json>' --arg '<参数>'
      image_mode.py render-menu --ctx '<json>' --arg ''
      image_mode.py render-menu-page --ctx '<json>' --arg '<子菜单文本>'
      image_mode.py render-panel --ctx '<json>' --arg '<面板文本>'
菜单图片显示覆盖主菜单与子菜单(分类/子分类/搜索/AI助手/专属功能/设置页/生图子菜单, 2026-12-24):
子菜单图直接按文本菜单的真实内容渲染, 可见性/语言/权限与文本版一致,
不另维护一份目录逻辑。
输出一行 JSON {ok, text, image_path?, mode?}。
"""
import argparse
import fcntl
import hashlib
import json
import os
import re
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE) if os.path.basename(_HERE) == "core" else _HERE
DATA_DIR = os.environ.get("DISPLAY_MODE_DATA_DIR") or os.path.join(_ROOT, "data")
CONFIG_PATH = os.path.join(DATA_DIR, "display_mode.json")
OUT_DIR = os.path.join(DATA_DIR, "menu_image")
# 头像源: 本地运行版 data/reference/; 公开仓不带图, 缺失时画占位圆不报错
AVATAR_CANDIDATES = [
    os.path.join(_ROOT, "data", "reference", "ruimiao-2d-manju.webp"),
    os.path.join(_ROOT, "data", "reference", "ruimiao-avatar.webp"),
    os.path.join(_ROOT, "data", "reference", "ruimiao-avatar.png"),
]
CAT_COLORS = {
    "AI助手": (139, 92, 246), "创作": (236, 72, 153), "游戏": (59, 130, 246),
    "整活": (249, 115, 22), "经济": (202, 138, 4), "收集": (13, 148, 136),
    "查询": (13, 148, 136), "活动": (219, 39, 119), "攻略": (22, 163, 74),
    "寒霜": (14, 165, 233), "订阅": (124, 58, 237), "群功能": (100, 116, 139),
    "群管": (100, 116, 139), "平台独占": (71, 85, 105),
}
TARGETS = {"菜单": "menu", "menu": "menu", "メニュー": "menu", "菜單": "menu",
           "面板": "panel", "panel": "panel", "パネル": "panel"}
VALUES = {"图片": "image", "圖片": "image", "图": "image", "圖": "image",
          "image": "image", "画像": "image", "开": "image", "開啟": "image",
          "开启": "image", "on": "image",
          "文本": "text", "文字": "text", "纯文本": "text", "純文本": "text",
          "text": "text", "テキスト": "text", "关": "text", "關閉": "text",
          "关闭": "text", "off": "text"}


def emit(obj):
    print(json.dumps(obj, ensure_ascii=False))
    sys.exit(0)


def load_config():
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        data = {}
    return {k: (data.get(k) if data.get(k) in ("text", "image") else "text")
            for k in ("menu", "panel")}


def save_config(cfg):
    os.makedirs(DATA_DIR, exist_ok=True)
    handle = open(CONFIG_PATH + ".lock", "a+")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX)
        tmp = f"{CONFIG_PATH}.tmp.{os.getpid()}"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.chmod(tmp, 0o600)
        os.replace(tmp, CONFIG_PATH)
        os.chmod(CONFIG_PATH, 0o600)
    finally:
        fcntl.flock(handle, fcntl.LOCK_UN)
        handle.close()


def is_designated(ctx):
    return bool(ctx.get("is_owner") or ctx.get("rule_break")
                or ctx.get("from_owner"))


def show_text(cfg):
    label = {"image": "图片", "text": "文本"}
    return ("🖼 显示模式（专属，私聊设置；/图片模式 同义）\n"
            f"· 菜单：{label[cfg['menu']]}\n"
            f"· 面板：{label[cfg['panel']]}\n"
            "改法：/显示模式 菜单 图片｜/显示模式 菜单 文本｜"
            "/显示模式 面板 图片｜/显示模式 面板 文本\n"
            "图片显示本地渲染秒出，渲染不了自动退回文本。")


def cmd_show(ctx, arg):
    if (ctx.get("group_kind") or "") != "c2c":
        emit({"ok": True, "text": "这个在私聊里设置，群里不聊这个。"})
    if not is_designated(ctx):
        emit({"ok": True, "text": "这个暂时只给指定的人用哦。"})
    parts = (arg or "").strip().split()
    cfg = load_config()
    if not parts:
        emit({"ok": True, "text": show_text(cfg), "mode": cfg})
    target = TARGETS.get(parts[0].lower()) or TARGETS.get(parts[0])
    value = VALUES.get(parts[1].lower()) if len(parts) > 1 else None
    if target is None or value is None:
        emit({"ok": True, "text": "用法：/显示模式 菜单 图片|文本，或 /显示模式 面板 图片|文本；"
                                  "只发 /显示模式 看当前（/图片模式 同义）。"})
    if not ctx.get("is_owner") and not ctx.get("from_owner"):
        emit({"ok": True, "text": "显示模式只有主人能改，你可以看当前设置。\n"
                                  + show_text(cfg)})
    cfg[target] = value
    save_config(cfg)
    name = "菜单" if target == "menu" else "面板"
    emit({"ok": True,
          "text": f"好，{name}切到{'图片' if value == 'image' else '文本'}模式了。\n"
                  + show_text(cfg),
          "mode": cfg})


# ------------------------------------------------------------------ render
# 字体按语言选(2026-12-24): NotoSansCJK.ttc 是合集, 不指定 index
# 默认第 0 套是日文 JP, 中文会用日文字形个别字发怪。index:
# JP=0 KR=1 SC=2 TC=3 HK=4。英文走西文字体。本地持久目录
# data/fonts/ 放同名文件优先(字体不入仓, 获取: fonts.google.com/noto
# 下 Noto Sans CJK / Noto Sans, 或系统包 fonts-noto-cjk)。
_FONT_LANG = ["zh"]
_CJK_INDEX = {"ja": 0, "zh": 2, "zh-tw": 3}


def _set_font_lang(lang):
    _FONT_LANG[0] = lang if lang in ("zh", "zh-tw", "ja", "en") else "zh"


def _font(size, bold=False, lang=None):
    from PIL import ImageFont
    lang = lang or _FONT_LANG[0]
    w = "Bold" if bold else "Regular"
    font_dirs = [os.path.join(DATA_DIR, "fonts"),
                 "/usr/share/fonts/opentype/noto",
                 "/usr/share/fonts/truetype/noto",
                 "/usr/share/fonts/truetype/dejavu"]
    if lang == "en":
        names = [(f"NotoSans-{w}.ttf", 0), (f"DejaVuSans{'-Bold' if bold else ''}.ttf", 0),
                 (f"NotoSansCJK-{w}.ttc", 0)]
    else:
        names = [(f"NotoSansCJK-{w}.ttc", _CJK_INDEX.get(lang, 2)),
                 (f"NotoSans{'SC' if lang=='zh' else 'TC' if lang=='zh-tw' else 'JP'}-{w}.otf", 0),
                 (f"DejaVuSans{'-Bold' if bold else ''}.ttf", 0)]
    for name, index in names:
        for d in font_dirs:
            path = os.path.join(d, name)
            if os.path.exists(path):
                try:
                    return ImageFont.truetype(path, size, index=index)
                except Exception:
                    pass
    return ImageFont.load_default()


def _fetch_player_avatar(url):
    """玩家头像下载+缓存(2026-12-24): 面板图左上暂换玩家自己的头像
    (米游社/Enka 头像字段), 拿不到/下载失败回 None 退回锐喵头像。"""
    url = str(url or "")
    if not url.startswith("https://"):
        return None
    cache_dir = os.path.join(OUT_DIR, "avatar_cache")
    path = os.path.join(cache_dir,
                        hashlib.sha256(url.encode()).hexdigest()[:16] + ".png")
    if os.path.exists(path) and os.path.getsize(path) > 0:
        return path
    try:
        import urllib.request
        # Enka 用 urllib 读会截断(IncompleteRead): Range 断点续传补齐,
        # 不引入 requests 依赖; 缓存后只下一次。
        import http.client
        data, total = b"", None
        for _try in range(40):
            if total and len(data) >= total:
                break
            if len(data) > 2 * 1024 * 1024:
                return None
            try:
                req = urllib.request.Request(url, headers={
                    "User-Agent": "RuiNyanBot/1.0 (panel avatar)",
                    "Accept-Encoding": "identity",
                    "Range": f"bytes={len(data)}-"})
                with urllib.request.urlopen(req, timeout=8) as r:
                    cr = r.headers.get("Content-Range") or ""
                    if "/" in cr and cr.rsplit("/", 1)[1].isdigit():
                        total = int(cr.rsplit("/", 1)[1])
                    elif r.headers.get("Content-Length", "").isdigit():
                        total = len(data) + int(r.headers["Content-Length"])
                    chunk = r.read()
            except http.client.IncompleteRead as e:
                chunk = e.partial or b""
            except Exception:
                chunk = b""
            if not chunk:
                break
            data += chunk
        if total and len(data) < total:
            return None
        if not data or len(data) > 2 * 1024 * 1024:
            return None
        from PIL import Image
        import io
        Image.open(io.BytesIO(data)).verify()
        os.makedirs(cache_dir, exist_ok=True)
        tmp = path + f".tmp.{os.getpid()}"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
        return path
    except Exception:
        return None


def _avatar(size, override_path=None):
    """方形头像: ImageOps.fit 等比裁切, 绝不拉伸; 源图缺失回 None。
    override_path=玩家头像缓存, 优先用, 坏了退回锐喵头像。"""
    from PIL import Image, ImageOps
    if override_path and os.path.exists(override_path):
        try:
            im = Image.open(override_path).convert("RGBA")
            bg = Image.new("RGBA", im.size, (237, 233, 254, 255))
            bg.alpha_composite(im)
            return ImageOps.fit(bg.convert("RGB"), (size, size),
                                Image.LANCZOS)
        except Exception:
            pass
    for path in AVATAR_CANDIDATES:
        if os.path.exists(path):
            try:
                im = Image.open(path).convert("RGB")
                # 定妆图人物在中上部: 先裁人物区再 fit, 免得头像只剩背景
                w, h = im.size
                if h > w:  # 竖图裁上半人物区(方形)
                    side = int(w * 0.72)
                    left = int(w * 0.14)
                    top = int(h * 0.13)
                    im = im.crop((left, top, left + side, top + side))
                return ImageOps.fit(im, (size, size), Image.LANCZOS)
            except Exception:
                return None
    return None


def _rounded(draw, box, radius, **kw):
    draw.rounded_rectangle(box, radius=radius, **kw)


def render_card(title, subtitle, sections, footer, out_name):
    """sections: [(分类名, 颜色, [胶囊文字...])]; 本地模板渲染。"""
    from PIL import Image, ImageDraw
    W, pad = 1080, 44
    # 先量高: 头部 210 + 每节(标题46+胶囊行*58+间隔) + 页脚 84
    def pill_rows(items):
        rows, x = 1, pad + 28
        f = _font(30)
        from PIL import ImageDraw as _D
        probe = _D.Draw(Image.new("RGB", (10, 10)))
        for it in items:
            w = probe.textlength(it, font=f) + 44
            if x + w > W - pad - 28 and x > pad + 28:
                rows += 1
                x = pad + 28
            x += w + 14
        return rows
    heights = [62 + pill_rows(items) * 58 + 26 for _, _, items in sections]
    H = 44 + 196 + 24 + sum(heights) + 18 * max(0, len(sections) - 1) + 24 + 84 + 44
    img = Image.new("RGB", (W, H), (38, 32, 84))
    d = ImageDraw.Draw(img)
    for y in range(H):  # 深紫渐变底
        t = y / max(1, H)
        d.line([(0, y), (W, y)], fill=(int(38 + 30 * t), int(32 + 10 * t),
                                       int(84 + 40 * (1 - t))))
    # 头部白卡 + 头像(等比裁切不拉伸)
    _rounded(d, (pad, 44, W - pad, 240), 36, fill=(255, 255, 255))
    av = _avatar(140)
    if av is not None:
        mask = Image.new("L", (140, 140), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, 140, 140), radius=28,
                                               fill=255)
        img.paste(av, (pad + 28, 72), mask)
    else:
        _rounded(d, (pad + 28, 72, pad + 168, 212), 28, fill=(237, 233, 254))
        d.text((pad + 98, 142), "锐", font=_font(64, True),
               fill=(124, 58, 237), anchor="mm")
    d.text((pad + 196, 82), title, font=_font(58, True), fill=(30, 27, 75))
    d.text((pad + 198, 156), subtitle, font=_font(30), fill=(100, 116, 139))
    y = 264
    for (name, color, items), height in zip(sections, heights):
        _rounded(d, (pad, y, W - pad, y + height), 28, fill=(255, 255, 255))
        d.rounded_rectangle((pad, y, pad + 14, y + height), radius=7,
                            fill=color)
        tw = d.textlength(name, font=_font(34, True)) + 44
        _rounded(d, (pad + 28, y + 18, pad + 28 + tw, y + 72), 27, fill=color)
        d.text((pad + 28 + tw / 2, y + 45), name, font=_font(34, True),
               fill=(255, 255, 255), anchor="mm")
        x, py = pad + 28, y + 88
        for it in items:
            w = d.textlength(it, font=_font(30)) + 44
            if x + w > W - pad - 28 and x > pad + 28:
                x, py = pad + 28, py + 58
            _rounded(d, (x, py, x + w, py + 46), 23,
                     fill=tuple(min(255, c + 190) for c in color),
                     outline=color, width=2)
            d.text((x + w / 2, py + 23), it, font=_font(30), fill=color,
                   anchor="mm")
            x += w + 14
        y += height + 18
    _rounded(d, (pad, y + 6, W - pad, y + 90), 24, fill=(15, 23, 42))
    d.text((W / 2, y + 48), footer, font=_font(28), fill=(226, 232, 240),
           anchor="mm")
    os.makedirs(OUT_DIR, exist_ok=True)
    out = os.path.join(OUT_DIR, out_name)
    img.save(out, "PNG")
    return out


_CAT_LABELS = {
    "zh": {"AI助手": "AI助手", "创作": "创作", "游戏": "游戏", "整活": "整活",
           "经济": "经济", "收集": "收集", "查询": "查询", "活动": "活动",
           "攻略": "米哈游", "寒霜": "寒霜/无尽", "订阅": "订阅",
           "群功能": "群功能", "群管": "群管", "平台独占": "平台独占"},
    "zh-tw": {"AI助手": "AI助手", "创作": "創作", "游戏": "遊戲", "整活": "整活",
              "经济": "經濟", "收集": "收集", "查询": "查詢", "活动": "活動",
              "攻略": "米哈遊", "寒霜": "寒霜/無盡", "订阅": "訂閱",
              "群功能": "群功能", "群管": "群管", "平台独占": "平台獨佔"},
    "ja": {"AI助手": "AIアシスタント", "创作": "クリエイティブ",
           "游戏": "ゲーム", "整活": "ネタ", "经济": "経済",
           "收集": "コレクション", "查询": "調べもの", "活动": "イベント",
           "攻略": "miHoYo", "寒霜": "ホワサバ",
           "订阅": "購読", "群功能": "グループ機能",
           "群管": "モデレーション", "平台独占": "プラットフォーム限定"},
    "en": {"AI助手": "AI Assistant", "创作": "Creation", "游戏": "Games",
           "整活": "Fun", "经济": "Economy", "收集": "Collection",
           "查询": "Lookup", "活动": "Events",
           "攻略": "miHoYo", "寒霜": "Whiteout",
           "订阅": "Subscribe", "群功能": "Group",
           "群管": "Moderation", "平台独占": "Platform"},
}


def _menu_lang(ctx):
    lang = ctx.get("menu_lang") or ctx.get("trigger_lang") or \
        ("ja" if ctx.get("platform") == "dc" else "zh")
    return lang if lang in _CAT_LABELS else "zh"


def _cat_label(cat, ctx):
    """图片主菜单分类名与文本菜单一致(2026-12-24): 攻略类显示
    「原神/星铁」(与 /攻略 指令分开), 四语标签全对齐文本版。"""
    return _CAT_LABELS[_menu_lang(ctx)].get(cat, cat)


def _entry_visible(entry, ctx):
    """与 batch1_foundation.entry_visible 同口径: 图片主菜单按
    群类型/平台/权限显隐, 不另维护一份宽松逻辑。"""
    if entry.get("hidden") or entry.get("reserved"):
        return False
    if entry.get("perm") == "owner_or_trusted" and not is_designated(ctx):
        return False
    if entry.get("perm") == "admin" and not (
            ctx.get("is_owner") or ctx.get("is_admin") or ctx.get("rule_break")):
        return False
    if entry.get("perm") == "owner_private" and not (
            (ctx.get("group_kind") or "") == "c2c" and is_designated(ctx)):
        return False
    platform = ctx.get("platform") or "qq"
    if platform not in (entry.get("platforms") or []):
        return False
    kind = ctx.get("group_kind") or "unknown"
    if kind == "c2c":
        return True
    groups = entry.get("groups") or ["all"]
    if "opt-in" in groups:
        try:
            with open(os.path.join(DATA_DIR, "batch3", "tools_state.json"),
                      encoding="utf-8") as f:
                tools = json.load(f)
            switches = ((tools.get("niche") or {}).get("groups") or {}).get(
                str(ctx.get("group_key") or ""), {})
            return any(switches.values())
        except Exception:
            return False
    return "all" in groups or kind in groups or (
        kind == "mixed" and ("acg" in groups or "wos" in groups))


def _cmd_display(entry, lang):
    if lang == "ja" and entry.get("ja"):
        return "/" + entry["ja"]
    if lang == "en" and entry.get("en"):
        return "/" + entry["en"]
    if lang == "zh-tw" and entry.get("tw"):
        return "/" + entry["tw"]
    return "/" + entry["cmd"]


def render_menu(ctx):
    """按目录真实分类渲染主菜单图(分类一类一色, 指令胶囊)。

    显隐与文本菜单一致: acg 群不露寒霜/无尽, wos 群不露原神/星铁,
    unknown 两类都不露, mixed/c2c 都露; 平台/权限/预留同样过滤。
    """
    catalog_path = os.path.join(_ROOT, "data", "batch1", "menu_catalog.json")
    with open(catalog_path, encoding="utf-8") as f:
        catalog = json.load(f)
    kind = ctx.get("group_kind") or "unknown"
    lang = _menu_lang(ctx)
    _set_font_lang(lang)
    sections = []
    order = ["AI助手", "创作", "游戏", "整活", "经济", "收集", "查询",
             "活动", "攻略", "寒霜", "订阅", "群功能", "群管", "平台独占"]
    ai_items = {
        "zh": ["聊天答疑", "查攻略", "翻译润色", "生图", "改图", "看图"],
        "zh-tw": ["聊天答疑", "查攻略", "翻譯潤色", "生圖", "改圖", "看圖"],
        "ja": ["雑談・質問", "攻略調べ", "翻訳・推敲", "画像生成",
               "画像編集", "画像を見る"],
        "en": ["Chat & Q&A", "Game guides", "Translate", "Image gen",
               "Image edit", "Look at images"],
    }[lang]
    for cat in order:
        if kind == "acg" and cat == "寒霜":
            continue
        if kind == "wos" and cat == "攻略":
            continue
        if kind == "unknown" and cat in ("攻略", "寒霜"):
            continue
        if cat == "AI助手":
            items = ai_items
        else:
            items = [_cmd_display(e, lang) for e in catalog
                     if (e.get("category") == cat or cat in (e.get("also_categories") or []))
                     and _entry_visible(e, ctx)][:8]
        if items:
            sections.append((_cat_label(cat, ctx),
                             CAT_COLORS.get(cat, (100, 116, 139)), items))
    # 专属功能预览: 只对指定的人私聊展示, 与文本菜单同口径
    if kind == "c2c" and is_designated(ctx):
        ex = ["/怼人设置"]
        if ctx.get("from_owner") and (ctx.get("platform") or "qq") == "qq":
            ex.append("/夺舍")
        ex += ["/生成设置", "/音源设置", "/显示模式"]
        sections.append(({"ja": "専用機能", "en": "Exclusive",
                          "zh-tw": "專屬功能"}.get(lang, "专属功能"),
                         (124, 58, 237), ex))
    title, subtitle, footer = {
        "ja": ("锐喵メニュー", "コマンドを覚えなくても、@して聞いてね",
               "詳しくは /ゲーム　検索：/メニュー 探す <キーワード>"),
        "en": ("RuiNyan Menu", "No need to memorize, just @ me and ask",
               "Details: /games   Search: /menu search <keyword>"),
        "zh-tw": ("銳喵菜單", "記不住指令沒關係，@我問就行",
                  "看某類詳情：/遊戲　搜指令：/菜單 搜 <關鍵字>"),
    }.get(lang, ("锐喵菜单", "记不住指令没关系，@我问就行",
                 "看某类详情：/游戏　搜指令：/菜单 搜 <关键词>　复制指令：/菜单 文字"))
    digest = hashlib.sha256(json.dumps(
        ["fontlang1", kind, ctx.get("platform"), lang, is_designated(ctx),
         [(s[0], s[2]) for s in sections]],
        ensure_ascii=False).encode()).hexdigest()[:12]
    return render_card(title, subtitle, sections, footer,
                       f"menu-{digest}.png")


# ---------------------------------------------------------- 子菜单分类页
_EMOJI_RE = re.compile(
    "[\U0001F000-\U0001FAFF\u2300-\u23FF\u2600-\u27BF\u2B00-\u2BFF"
    "\uFE0F\u200D]")
_PAGE_COLOR_ALIASES = {
    "クリエイティブ": "创作", "創作": "创作", "Creation": "创作",
    "ゲーム": "游戏", "遊戲": "游戏", "Games": "游戏",
    "ネタ": "整活", "Fun": "整活", "経済": "经济", "經濟": "经济",
    "Economy": "经济", "コレクション": "收集", "Collection": "收集",
    "調べもの": "查询", "查詢": "查询", "Query": "查询",
    "イベント": "活动", "活動": "活动", "Events": "活动",
    "ホワサバ": "寒霜", "原神": "攻略", "星鐵": "攻略",
    "スターレイル": "攻略", "Genshin": "攻略",
    "購読": "订阅", "訂閱": "订阅",
    "Subscription": "订阅", "グループ機能": "群功能",
    "モデレーション": "群管", "プラットフォーム限定": "平台独占",
    "AIアシスタント": "AI助手", "AI Assistant": "AI助手",
}


def _clean_line(raw):
    return _EMOJI_RE.sub("", raw or "").replace("•", "·").strip()


def _page_color(title):
    for name, color in CAT_COLORS.items():
        if name in title:
            return color
    for alias, name in _PAGE_COLOR_ALIASES.items():
        if alias in title:
            return CAT_COLORS[name]
    return (124, 58, 237)


def _parse_menu_page(text):
    """文本菜单 -> (标题, rows); rows=(kind, head, body)。

    kind: entry(指令+说明) / sub(子分类+示例) / note(说明行) /
    section(预留分组头) / reserved(预留指令, 灰显)。
    """
    title = None
    rows = []
    for raw in (text or "").splitlines():
        if not raw.strip():
            # 空行=分段间隔(可加详情底部说明分段用), 不再吞掉
            if title is not None and rows and rows[-1][0] != "spacer":
                rows.append(("spacer", "", ""))
            continue
        clean = _clean_line(raw)
        if not clean or set(clean) <= set("━─—-=_"):
            continue  # 分隔线不进图
        # 描述续行(全角空格缩进): 并回上一条指令, 不单独成行
        if raw[:1] in ("\u3000", "\t") and rows and \
                rows[-1][0] in ("entry", "reserved"):
            kind, head, body = rows[-1]
            rows[-1] = (kind, head, (body + " " + clean).strip())
            continue
        if title is None:
            if clean.startswith("※"):  # 多语提示行, 标题还没到
                rows.append(("note", "", clean))
                continue
            title = clean.rstrip("：:")
            continue
        if re.match(r"^【[^】]{1,12}】$", clean) or \
                re.match(r"^\[[^\]]{1,48}\]$", clean):
            rows.append(("subhead", clean, ""))  # 【加源】式小标题
            continue
        if raw.startswith("\U0001F4C1"):  # 📁 子分类行
            m = re.match(r"^(.+?)[：:]\s*(.*)$", clean)
            rows.append(("sub", m.group(1), m.group(2)) if m
                        else ("sub", clean, ""))
            continue
        if raw.startswith("\U0001F32B") and clean.startswith(  # 🌫 预留分组头
                ("预留", "預留", "予約", "Reserved")):
            rows.append(("section", clean, ""))
            continue
        kind = "reserved" if raw.startswith("\U0001F32B") else "entry"
        body_text = clean[1:].strip() if clean.startswith("·") else clean
        # 全角空格分隔: /唱歌 suno 主题　说明 这种带空格指令头也拆得开
        _fw = re.match(r"^(.+?)\u3000+(.+)$", body_text)
        if _fw and (_fw.group(1).startswith("/") or clean.startswith("·")):
            rows.append((kind, _fw.group(1).strip(), _fw.group(2).strip()))
            continue
        m = re.match(r"^(\S+?)(?:\u3000+|\s{2,})(.+)$", body_text)
        if m and (m.group(1).startswith("/") or clean.startswith("·")):
            rows.append((kind, m.group(1), m.group(2).strip()))
        elif body_text.startswith("/") and " " not in body_text:
            rows.append((kind, body_text, ""))
        else:
            rows.append(("note", "", clean))
    return title or "菜单", rows


def _wrap(draw, text, font, max_w):
    """按像素宽折行: 拉丁词不拆, CJK 逐字断, 超长词硬拆。"""
    lines, cur = [], ""
    for token in re.findall(r"[A-Za-z0-9_@#./<>\-+]+|\s+|.", text or ""):
        if token.isspace():
            if cur and draw.textlength(cur + " ", font=font) <= max_w:
                cur += " "
            continue
        if cur.strip() and draw.textlength(cur + token, font=font) > max_w:
            lines.append(cur.rstrip())
            cur = ""
        while draw.textlength(token, font=font) > max_w and len(token) > 1:
            cut = len(token)
            while cut > 1 and draw.textlength(token[:cut], font=font) > max_w:
                cut -= 1
            lines.append(token[:cut])
            token = token[cut:]
        cur += token
    if cur.strip():
        lines.append(cur.rstrip())
    return lines or [""]


def render_menu_page(ctx, text, title_override=None,
                     subtitle_override=None, footer_override=None,
                     note_size=27):
    """子菜单分类页图片: 按文本菜单内容排版(指令列+说明列, 分类分色)。"""
    from PIL import Image, ImageDraw
    title, rows = _parse_menu_page(text)
    if title_override:
        title = title_override
    if not rows:
        rows = [("note", "", title)]
        title = "菜单"
    color = _page_color(title)
    lang = ctx.get("menu_lang") or ctx.get("trigger_lang") or "zh"
    _set_font_lang(lang)
    subtitle = {"ja": "メニュー · 画像表示", "en": "Menu · image",
                "zh-tw": "菜單 · 圖片顯示"}.get(lang, "菜单 · 图片显示")
    if title.startswith(("订阅", "訂閱", "購読", "Subscription")):
        subtitle = {"ja": "購読 · 画像表示", "en": "Subscription · image",
                    "zh-tw": "訂閱 · 圖片顯示"}.get(lang, "订阅 · 图片显示")
    footer = {"ja": "トップへ：/メニュー　検索：/メニュー 探す <キーワード>",
              "en": "Main menu: /menu   Search: /menu search <keyword>",
              "zh-tw": "回主菜單：/菜單　搜指令：/菜單 搜 <關鍵字>"}.get(
                  lang, "回主菜单：/菜单　搜指令：/菜单 搜 <关键词>")
    # 图片菜单复制规则(2026-12-26): 含链接/控制台命令/需复制指令
    # 示例的页, 底部提示对应文字子命令; 无复制需求不加。
    if title.lstrip("/").startswith("怼人设置"):
        _sub = title.split("·", 1)[1].strip() if "·" in title else ""
        footer = footer + f"　复制指令：/怼人设置 {_sub + ' ' if _sub else ''}文字"
    elif "http" in text or "allow pasting" in text or "copy(" in text:
        _hint = "复制链接/命令：原指令加「文字」（如 /订阅 文字）"
        if title.startswith(("订阅", "訂閱", "購読")):
            _hint = "复制链接/命令：/订阅 文字"
        footer = footer + "　" + _hint
    if subtitle_override:
        subtitle = subtitle_override
    if footer_override is not None:
        footer = footer_override
    W, pad = 1080, 44
    inner_x, inner_w = pad + 28, W - 2 * pad - 56
    probe = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    # 命令列按页自适应(2026-12-24 锐锐截图: 固定330太宽, 说明离命令
    # 太远): 宽度=本页最长命令实测宽+8, 说明紧贴; 超过440的超长
    # 命令头不硬撑列宽, 该行改上下排(命令一行说明一行)不截断不重叠。
    _head_font = _font(30, True)
    # 状态行(订阅已开/未开这类短状态): 状态靠右同行, 不参与命令列宽
    # 计算, 也不因名字长于命令列就上下排——右边明明够(2026-12-24
    # 锐锐截图)。只有名字+状态真超内宽才折名字, 状态仍靠右首行。
    _status_re = re.compile(
        r"^[✓✔]?\s*(已开|未开|已開|未開|オン|オフ|on|off)$", re.I)

    def _is_status(body):
        return bool(_status_re.match((body or "").strip()))

    _fitting = [probe.textlength(head, font=_head_font)
                for kind, head, body in rows
                if kind in ("entry", "reserved", "sub") and body
                and not _is_status(body)
                and probe.textlength(head, font=_head_font) <= 440]
    head_w = int(max(_fitting)) + 8 if _fitting else 0
    # 先量高: 每行(指令列/说明列取高者) + 行距
    # laid=(kind, head, body_lines, height, mode, head_lines)
    # mode: two_col 固定列 / inline 同行(状态靠右, 短说明紧跟) /
    #       stacked 上下排(真超宽才用)
    laid = []
    for kind, head, body in rows:
        if kind == "section":
            laid.append((kind, head, [], 64, "section", [head]))
            continue
        if kind == "spacer":
            laid.append((kind, "", [], 22, "spacer", []))
            continue
        if kind == "subhead":
            laid.append((kind, head, [], 56, "subhead", [head]))
            continue
        if kind == "note":
            body_lines = _wrap(probe, body, _font(note_size), inner_w)
            laid.append((kind, "", body_lines,
                         len(body_lines) * (note_size + 15) + 16,
                         "note", []))
            continue
        head_px = probe.textlength(head, font=_head_font)
        body_px = probe.textlength(body, font=_font(28)) if body else 0
        if _is_status(body):
            # 状态靠右: 名字可用宽=内宽-状态宽-间距, 超了才折名字
            head_lines = _wrap(probe, head, _head_font,
                               inner_w - body_px - 24)
            height = max(44, len(head_lines) * 44) + 16
            laid.append((kind, head, [body.strip()], height, "status",
                         head_lines))
            continue
        two_col = bool(body) and head_px <= head_w
        if two_col:
            body_lines = _wrap(probe, body, _font(28),
                               inner_w - head_w - 24)
            height = max(44, len(body_lines) * 40) + 16
            laid.append((kind, head, body_lines, height, "two_col", [head]))
        elif body and head_px + 24 + body_px <= inner_w:
            # 长命令头+短说明同行放得下就同行, 不上下排
            laid.append((kind, head, [body], 60, "inline", [head]))
        else:
            body_lines = _wrap(probe, body, _font(28), inner_w) if body else []
            head_lines = _wrap(probe, head, _head_font, inner_w)
            height = len(head_lines) * 44 + \
                (len(body_lines) * 40 + 6 if body_lines else 0) + 16
            laid.append((kind, head, body_lines, height, "stacked",
                         head_lines))
    H = 44 + 196 + 24 + 28 + sum(r[3] for r in laid) + 24 + 84 + 44
    img = Image.new("RGB", (W, H), (38, 32, 84))
    d = ImageDraw.Draw(img)
    for y in range(H):  # 与主菜单同款深紫渐变底
        t = y / max(1, H)
        d.line([(0, y), (W, y)], fill=(int(38 + 30 * t), int(32 + 10 * t),
                                       int(84 + 40 * (1 - t))))
    _rounded(d, (pad, 44, W - pad, 240), 36, fill=(255, 255, 255))
    av = _avatar(140)
    if av is not None:
        mask = Image.new("L", (140, 140), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, 140, 140), radius=28,
                                               fill=255)
        img.paste(av, (pad + 28, 72), mask)
    else:
        _rounded(d, (pad + 28, 72, pad + 168, 212), 28, fill=(237, 233, 254))
        d.text((pad + 98, 142), "锐", font=_font(64, True),
               fill=(124, 58, 237), anchor="mm")
    title_size = 54
    while title_size > 32 and d.textlength(
            title, font=_font(title_size, True)) > W - pad - 196 - 28:
        title_size -= 4
    d.text((pad + 196, 88), title, font=_font(title_size, True),
           fill=(30, 27, 75))
    d.text((pad + 198, 166), subtitle, font=_font(30),
           fill=(100, 116, 139))
    card_top = 264
    card_bottom = card_top + 28 + sum(r[3] for r in laid) + 10
    _rounded(d, (pad, card_top, W - pad, card_bottom), 28,
             fill=(255, 255, 255))
    d.rounded_rectangle((pad, card_top, pad + 14, card_bottom), radius=7,
                        fill=color)
    y = card_top + 28
    for i, (kind, head, body_lines, height, mode, head_lines) in \
            enumerate(laid):
        if i and kind not in ("spacer", "subhead") and \
                laid[i - 1][0] not in ("spacer", "subhead"):
            d.line([(inner_x, y - 8), (W - pad - 28, y - 8)],
                   fill=(241, 245, 249), width=2)
        if kind == "section":
            tw = d.textlength(head, font=_font(28, True)) + 40
            _rounded(d, (inner_x, y, inner_x + tw, y + 48), 24,
                     fill=(100, 116, 139))
            d.text((inner_x + tw / 2, y + 24), head, font=_font(28, True),
                   fill=(255, 255, 255), anchor="mm")
        elif kind == "spacer":
            pass
        elif kind == "subhead":
            d.text((inner_x, y + 6), head, font=_font(29, True),
                   fill=color)
        elif kind == "note":
            for j, ln in enumerate(body_lines):
                d.text((inner_x, y + j * (note_size + 15)), ln,
                       font=_font(note_size),
                       fill=(100, 116, 139))
        else:
            head_color = (148, 163, 184) if kind == "reserved" else color
            body_color = (148, 163, 184) if kind == "reserved" \
                else (51, 65, 85)
            for j, ln in enumerate(head_lines):
                d.text((inner_x, y + j * 44), ln, font=_font(30, True),
                       fill=head_color)
            if mode == "status":
                # 状态靠右同行(名字折行时贴首行右侧)
                d.text((W - pad - 28, y + 2), body_lines[0],
                       font=_font(28), fill=body_color, anchor="ra")
            elif mode == "two_col":
                for j, ln in enumerate(body_lines):
                    d.text((inner_x + head_w + 24, y + 2 + j * 40), ln,
                           font=_font(28), fill=body_color)
            elif mode == "inline":
                bx = inner_x + d.textlength(head, font=_font(30, True)) + 24
                d.text((bx, y + 2), body_lines[0], font=_font(28),
                       fill=body_color)
            else:  # stacked: 说明在折行后的名字下方
                by = y + len(head_lines) * 44 + 6
                for j, ln in enumerate(body_lines):
                    d.text((inner_x, by + j * 40), ln, font=_font(28),
                           fill=body_color)
        y += height
    _rounded(d, (pad, card_bottom + 24, W - pad, card_bottom + 108), 24,
             fill=(15, 23, 42))
    d.text((W / 2, card_bottom + 66), footer, font=_font(28),
           fill=(226, 232, 240), anchor="mm")
    os.makedirs(OUT_DIR, exist_ok=True)
    digest = hashlib.sha256(
        ("fontlang1\n" + lang + "\n" + (text or "") + "\n" +
         str(title_override) + str(subtitle_override) +
         str(footer_override) + str(note_size)).encode()).hexdigest()[:12]
    out = os.path.join(OUT_DIR, f"menu-page-{digest}.png")
    img.save(out, "PNG")
    return out


def render_sing_usage(ctx, text):
    """唱歌无参追问页图片版(2026-12-27锐锐定): 跟随显示模式菜单
    图片设置; 这一页基本不需要复制, 底部不加文字子命令提示(例外)。
    按 usage 文本真实内容分区渲染, 四语同结构(首行副标题, 其后
    怎么点/风格音源伴奏/翻唱/唱完之后四段(翻唱发文件不放最前, 免得以为只能这样)), 不另维护一份文案。"""
    lang = ctx.get("sing_lang") or ctx.get("menu_lang") or \
        ctx.get("trigger_lang") or "zh"
    if lang not in ("zh", "zh-tw", "ja", "en"):
        lang = "zh"
    titles = {"zh": "/唱歌", "zh-tw": "/唱歌", "ja": "/歌う", "en": "/sing"}
    sections = {
        "zh": ["怎么点", "风格·音源·伴奏", "翻唱", "唱完之后"],
        "zh-tw": ["怎麼點", "風格·音源·伴奏", "翻唱", "唱完之後"],
        "ja": ["リクエスト方法", "スタイル・音源・伴奏",
               "カバー", "歌ったあと"],
        "en": ["How to request", "Style · voicebank · accompaniment",
               "Covers", "After the song"],
    }[lang]
    footers = {
        "zh": "回复主题/歌名/歌词就行",
        "zh-tw": "回覆主題/歌名/歌詞就行",
        "ja": "テーマ・曲名・歌詞を返信してね",
        "en": "Reply with a theme, title or lyrics",
    }
    lines = [ln for ln in (text or "").splitlines() if ln.strip()]
    subtitle = lines[0].rstrip("：:") if lines else titles[lang]
    body = lines[1:]
    out = [titles[lang]]
    starts = {1: 0, 4: 1, 7: 2, 8: 3}  # body 行号 -> 分区序号(body0=@直说说明, 怎么点3行/风格音源伴奏3行/翻唱1行/唱完之后)
    for i, ln in enumerate(body):
        if i in starts and starts[i] < len(sections):
            _br = ("[", "]") if lang == "en" else ("【", "】")
            out.append(f"{_br[0]}{sections[starts[i]]}{_br[1]}")
        out.append(ln)
    return render_menu_page(
        dict(ctx, menu_lang=lang), "\n".join(out),
        title_override=titles[lang], subtitle_override=subtitle,
        footer_override=footers[lang], note_size=29)

def render_panel(text, avatar_url="", avatar_candidates=None):
    """面板图片(2026-12-24): 全文折行排版不截断(旧版胶囊只取12行
    每行28字, 信息丢一半还附文字摘要成图文混合); 左上头像优先玩家
    自己的(avatar_url 下载缓存), 拿不到退回锐喵头像。"""
    from PIL import Image, ImageDraw
    _set_font_lang("zh")
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    title = lines[0] if lines else "面板"
    body = lines[1:] or ["暂无数据"]
    W, pad = 1080, 44
    inner_x, inner_w = pad + 28, W - 2 * pad - 56
    probe = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    laid = []
    for ln in body:
        wrapped = _wrap(probe, ln, _font(30), inner_w)
        laid.append(wrapped)
    body_h = sum(len(w) * 44 + 10 for w in laid) + 28
    H = 44 + 196 + 24 + body_h + 24 + 84 + 44
    img = Image.new("RGB", (W, H), (38, 32, 84))
    d = ImageDraw.Draw(img)
    for y in range(H):
        t = y / max(1, H)
        d.line([(0, y), (W, y)], fill=(int(38 + 30 * t), int(32 + 10 * t),
                                       int(84 + 40 * (1 - t))))
    _rounded(d, (pad, 44, W - pad, 240), 36, fill=(255, 255, 255))
    # 头像优先级(2026-12-24锐锐定): 游戏头像>米游社>QQ库存/TG·DC头像
    # >展柜首角色>锐喵。candidates 按序逐级试, 失败退下一级不报错。
    _cands = list(avatar_candidates or ([avatar_url] if avatar_url else []))
    _av_path = None
    for _c in _cands:
        if not _c:
            continue
        _av_path = _fetch_player_avatar(_c) if str(_c).startswith("http") \
            else (_c if os.path.isfile(str(_c)) else None)
        if _av_path:
            break
    av = _avatar(140, _av_path)
    if av is not None:
        mask = Image.new("L", (140, 140), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, 140, 140), radius=28,
                                               fill=255)
        img.paste(av, (pad + 28, 72), mask)
    else:
        _rounded(d, (pad + 28, 72, pad + 168, 212), 28, fill=(237, 233, 254))
        d.text((pad + 98, 142), "锐", font=_font(64, True),
               fill=(124, 58, 237), anchor="mm")
    title_size = 46
    while title_size > 24 and d.textlength(
            title, font=_font(title_size, True)) > W - pad - 196 - 64:
        title_size -= 3
    d.text((pad + 196, 88), title, font=_font(title_size, True),
           fill=(30, 27, 75))
    d.text((pad + 198, 166), "面板 · 图片显示", font=_font(30),
           fill=(100, 116, 139))
    card_top = 264
    card_bottom = card_top + body_h
    _rounded(d, (pad, card_top, W - pad, card_bottom), 28,
             fill=(255, 255, 255))
    d.rounded_rectangle((pad, card_top, pad + 14, card_bottom), radius=7,
                        fill=(59, 130, 246))
    y = card_top + 28
    for wrapped in laid:
        for ln in wrapped:
            d.text((inner_x, y), ln, font=_font(30), fill=(51, 65, 85))
            y += 44
        y += 10
    _rounded(d, (pad, card_bottom + 24, W - pad, card_bottom + 108), 24,
             fill=(15, 23, 42))
    d.text((W / 2, card_bottom + 66),
           "切回文本：专属菜单 /显示模式 面板 文本",
           font=_font(28), fill=(226, 232, 240), anchor="mm")
    os.makedirs(OUT_DIR, exist_ok=True)
    digest = hashlib.sha256(
        ("fontlang1|" + (text or "") + "|" + "|".join(map(str, _cands))).encode()
    ).hexdigest()[:12]
    out = os.path.join(OUT_DIR, f"panel-{digest}.png")
    img.save(out, "PNG")
    return out


def _brain_module():
    """brain_menu 实现: 本地运行版同目录, 公开仓在 providers/。"""
    import importlib.util
    for path in (os.path.join(_HERE, "brain_menu.py"),
                 os.path.join(_ROOT, "providers", "brain_menu.py")):
        if os.path.exists(path):
            spec = importlib.util.spec_from_file_location(
                "brain_menu_img", path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod
    raise FileNotFoundError("brain_menu.py")


def render_brain(ctx, kind="menu"):
    """大脑菜单/五站状态表图片版(2026-12-26): 跟随 /显示模式 菜单
    图片设置, 只发图不附文字, 渲染失败由调用方退文本。当前项高亮,
    状态靠右, 自动切换与兜底顺序入图, 编号与文本版一致可回复切换。"""
    from PIL import Image, ImageDraw
    lang = _menu_lang(ctx)
    _set_font_lang(lang)
    bm = _brain_module()
    pdir = next((p for p in (os.path.join(_ROOT, "data", "providers"),
                             os.path.join(_ROOT, "providers"))
                 if os.path.isdir(p)), os.path.join(_ROOT, "providers"))
    cfg = bm.load_config(os.path.join(pdir, "config.json"))
    cur = bm.current_brain(cfg)
    status_color = {"已验证通过": (22, 163, 74), "实验不稳定": (217, 119, 6),
                    "实验不可用": (220, 38, 38)}
    rows = []  # (左文, 右状态, 高亮)
    if kind == "status":
        title, subtitle = "cookie 五站真测状态", "没测过的不冒充通过 · 图片显示"
        for site in ("doubao", "kimi", "deepseek", "qwen", "yuanbao"):
            name, status, desc = bm.SITES[site]
            rows.append((f"{name} · {desc}", status, False))
        rows.append(("官方 API · 智谱 glm-4-flash", "已真测通", False))
        footer = "切换大脑走主人私信 /大脑 · /大脑帮助 看取 cookie方法"
    else:
        items = bm.menu_items(cfg, pdir)
        cur_label = next((i["label"] for i in items if i["key"] == cur), cur)
        title, subtitle = "大脑切换", f"当前：{cur_label} · 图片显示"
        for n, item in enumerate(items, 1):
            status = ""
            if item.get("site"):
                status = bm.SITES[item["site"]][1]
            elif item["key"] == "api" or item.get("api_name") == "zhipu":
                status = "已真测通"
            elif item.get("api_name"):
                status = "官方 API"
            rows.append((f"{n}. {item['label']}", status,
                         item["key"] == cur))
        footer = "回复编号切换 · 删 编号 删凭证 · /大脑 文字看文本版"
    auto = bm.auto_config(cfg)
    order = " > ".join(bm._key_label(k, cfg, pdir)
                       for k in bm.sync_fallback_order(auto["order"], pdir))
    auto_line = (f"自动切换：{'开' if auto['enabled'] else '关'}"
                 f" · 首选 {bm._key_label(auto['preferred'], cfg, pdir)}")
    W, pad, row_h = 1080, 44, 64
    probe = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    auto_wrapped = _wrap(probe, "兜底顺序：" + order, _font(26),
                         W - 2 * pad - 56)
    body_h = len(rows) * row_h + 36 + 44 + len(auto_wrapped) * 38 + 24
    H = 44 + 196 + 24 + body_h + 24 + 84 + 44
    img = Image.new("RGB", (W, H), (38, 32, 84))
    d = ImageDraw.Draw(img)
    for y in range(H):
        t = y / max(1, H)
        d.line([(0, y), (W, y)], fill=(int(38 + 30 * t), int(32 + 10 * t),
                                       int(84 + 40 * (1 - t))))
    _rounded(d, (pad, 44, W - pad, 240), 36, fill=(255, 255, 255))
    av = _avatar(140)
    if av is not None:
        mask = Image.new("L", (140, 140), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, 140, 140), radius=28,
                                               fill=255)
        img.paste(av, (pad + 28, 72), mask)
    else:
        _rounded(d, (pad + 28, 72, pad + 168, 212), 28, fill=(237, 233, 254))
        d.text((pad + 98, 142), "锐", font=_font(64, True),
               fill=(124, 58, 237), anchor="mm")
    d.text((pad + 196, 82), title, font=_font(54, True), fill=(30, 27, 75))
    d.text((pad + 198, 156), subtitle, font=_font(30),
           fill=(100, 116, 139))
    card_top = 264
    card_bottom = card_top + body_h
    _rounded(d, (pad, card_top, W - pad, card_bottom), 28,
             fill=(255, 255, 255))
    d.rounded_rectangle((pad, card_top, pad + 14, card_bottom), radius=7,
                        fill=(124, 58, 237))
    y = card_top + 18
    for left, status, highlight in rows:
        if highlight:
            _rounded(d, (pad + 24, y, W - pad - 24, y + row_h - 8), 18,
                     fill=(237, 233, 254), outline=(124, 58, 237), width=2)
        d.text((pad + 44, y + (row_h - 8) / 2), left,
               font=_font(31, highlight), fill=(30, 27, 75), anchor="lm")
        if status:
            color = status_color.get(status, (22, 163, 74))
            tw = d.textlength(status, font=_font(26, True)) + 36
            x1 = W - pad - 44
            _rounded(d, (x1 - tw, y + 8, x1, y + row_h - 16), 20,
                     fill=tuple(min(255, c + 195) for c in color),
                     outline=color, width=2)
            d.text((x1 - tw / 2, y + (row_h - 8) / 2), status,
                   font=_font(26, True), fill=color, anchor="mm")
        if highlight:
            d.text((W - pad - 56 - (d.textlength(status, font=_font(26, True)) + 48 if status else 0),
                    y + (row_h - 8) / 2), "当前", font=_font(26, True),
                   fill=(124, 58, 237), anchor="rm")
        y += row_h
    y += 10
    d.text((pad + 44, y), auto_line, font=_font(28, True),
           fill=(51, 65, 85))
    y += 44
    for ln in auto_wrapped:
        d.text((pad + 44, y), ln, font=_font(26), fill=(100, 116, 139))
        y += 38
    _rounded(d, (pad, card_bottom + 24, W - pad, card_bottom + 108), 24,
             fill=(15, 23, 42))
    d.text((W / 2, card_bottom + 66), footer, font=_font(28),
           fill=(226, 232, 240), anchor="mm")
    os.makedirs(OUT_DIR, exist_ok=True)
    digest = hashlib.sha256(
        (kind + lang + json.dumps(rows, ensure_ascii=False)
         + auto_line + order).encode()).hexdigest()[:12]
    out = os.path.join(OUT_DIR, f"brain-{kind}-{digest}.png")
    img.save(out, "PNG")
    return out


def render_brain_help(ctx):
    """大脑帮助图片版总览(2026-12-26): 各站过滤词/存文件步骤/智谱
    概览, 排版紧凑; 智谱链接与可复制值走 /大脑帮助 智谱 文字版。"""
    from PIL import Image, ImageDraw
    lang = _menu_lang(ctx)
    _set_font_lang(lang)
    bm = _brain_module()
    sections = bm.help_sections()
    badge_color = {"已验证": (22, 163, 74), "已真测通": (22, 163, 74),
                   "实验不稳定": (217, 119, 6), "实验不可用": (220, 38, 38),
                   "需开上传": (100, 116, 139), "文字版": (124, 58, 237)}
    W, pad, row_h = 1080, 44, 54
    body_h = sum(58 + len(rows) * row_h + 14 for _, rows in sections) + 24
    H = 44 + 196 + 24 + body_h + 24 + 84 + 44
    img = Image.new("RGB", (W, H), (38, 32, 84))
    d = ImageDraw.Draw(img)
    for y in range(H):
        t = y / max(1, H)
        d.line([(0, y), (W, y)], fill=(int(38 + 30 * t), int(32 + 10 * t),
                                       int(84 + 40 * (1 - t))))
    _rounded(d, (pad, 44, W - pad, 240), 36, fill=(255, 255, 255))
    av = _avatar(140)
    if av is not None:
        mask = Image.new("L", (140, 140), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, 140, 140), radius=28,
                                               fill=255)
        img.paste(av, (pad + 28, 72), mask)
    else:
        _rounded(d, (pad + 28, 72, pad + 168, 212), 28, fill=(237, 233, 254))
        d.text((pad + 98, 142), "锐", font=_font(64, True),
               fill=(124, 58, 237), anchor="mm")
    d.text((pad + 196, 82), "大脑帮助", font=_font(54, True),
           fill=(30, 27, 75))
    d.text((pad + 198, 156), "取 cookie 和填 API · 图片显示", font=_font(30),
           fill=(100, 116, 139))
    card_top = 264
    card_bottom = card_top + body_h
    _rounded(d, (pad, card_top, W - pad, card_bottom), 28,
             fill=(255, 255, 255))
    d.rounded_rectangle((pad, card_top, pad + 14, card_bottom), radius=7,
                        fill=(124, 58, 237))
    y = card_top + 20
    for title, rows in sections:
        d.text((pad + 44, y), title, font=_font(32, True),
               fill=(124, 58, 237))
        y += 58
        for left, badge in rows:
            d.text((pad + 44, y + row_h / 2 - 4), left, font=_font(29),
                   fill=(30, 27, 75), anchor="lm")
            if badge:
                color = badge_color.get(badge, (100, 116, 139))
                tw = d.textlength(badge, font=_font(25, True)) + 34
                x1 = W - pad - 44
                _rounded(d, (x1 - tw, y + 4, x1, y + row_h - 12), 20,
                         fill=tuple(min(255, c + 195) for c in color),
                         outline=color, width=2)
                d.text((x1 - tw / 2, y + row_h / 2 - 4), badge,
                       font=_font(25, True), fill=color, anchor="mm")
            y += row_h
        y += 14
    footer = "文字版复制：/大脑帮助 智谱 · /大脑帮助 Kimi"
    _rounded(d, (pad, card_bottom + 24, W - pad, card_bottom + 108), 24,
             fill=(15, 23, 42))
    d.text((W / 2, card_bottom + 66), footer, font=_font(28),
           fill=(226, 232, 240), anchor="mm")
    os.makedirs(OUT_DIR, exist_ok=True)
    digest = hashlib.sha256(
        ("help" + lang + json.dumps(sections, ensure_ascii=False)).encode()
    ).hexdigest()[:12]
    out = os.path.join(OUT_DIR, f"brain-help-{digest}.png")
    img.save(out, "PNG")
    return out



def main():
    p = argparse.ArgumentParser()
    p.add_argument("cmd", nargs="?", default="show")
    p.add_argument("--ctx", default="{}")
    p.add_argument("--arg", default="")
    a = p.parse_args()
    try:
        ctx = json.loads(a.ctx)
    except Exception:
        ctx = {}
    if a.cmd == "show":
        cmd_show(ctx, a.arg)
    if a.cmd == "get":
        emit({"ok": True, "mode": load_config()})
    if a.cmd == "render-brain":
        try:
            path = render_brain_help(ctx) if a.arg == "help" else \
                render_brain(ctx, a.arg if a.arg in ("menu", "status")
                             else "menu")
            emit({"ok": True, "image_path": path, "text": ""})
        except Exception as e:
            emit({"ok": True, "image_path": "", "text": "",
                  "render_error": type(e).__name__})
    if a.cmd in ("render-menu", "render-menu-page", "render-panel",
                 "render-sing-usage"):
        try:
            if a.cmd == "render-panel":
                # arg 可为纯文本(兼容)或 JSON {text, avatar_url}
                _text, _avatar_url, _cands = a.arg, "", None
                try:
                    _payload = json.loads(a.arg)
                    if isinstance(_payload, dict) and "text" in _payload:
                        _text = str(_payload.get("text") or "")
                        _avatar_url = str(_payload.get("avatar_url") or "")
                        _cands = _payload.get("avatar_candidates")
                except Exception:
                    pass
                path = render_panel(_text, _avatar_url, _cands)
            else:
                path = render_menu(ctx) if a.cmd == "render-menu" else \
                    render_sing_usage(ctx, a.arg) \
                    if a.cmd == "render-sing-usage" else \
                    render_menu_page(ctx, a.arg)
            emit({"ok": True, "image_path": path, "text": ""})
        except Exception as e:  # 渲染不了退回文本, 不报错给群友
            emit({"ok": True, "image_path": "", "text": "",
                  "render_error": type(e).__name__})
    emit({"ok": False, "error": f"unknown cmd {a.cmd}"})


if __name__ == "__main__":
    main()
