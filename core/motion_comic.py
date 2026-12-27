#!/usr/bin/env python3
"""本地动态漫流水线 (2026-12-22 上线, 2026-12-23 改名动态漫+现编)。

定位: 立绘+镜头推拉+表情差分+配音字幕的动态漫/Galgame 式短片,
不是真漫剧。默认=刚写完版效果 (2026-12-23 主人定, 不降级):
镜头推拉/粒子/道具浮动/转场/三层视差/镜头震动/24fps 全保留;
只关肢体切层/脸部叠加/呼吸眨眼口型/动作模板层; 动作/Spine
只作可选开关 (project/layer motion=true 才开, face_anim/limb_rig
为其子开关), 默认关, 后续叠加不许动默认。
真漫剧(肢体分层/大动作)后续另做, /漫剧 只作指引不渲染。
/动态漫 [主题]          像唱歌一样现编: 按主题现写剧本台词、拆分镜、
                        选场景/道具/特效 -> 立绘+镜头推拉+表情差分+
                        TTS配音字幕音效对齐 -> ffmpeg 出 mp4。
                        预置剧本名(日常/放学小猫/校园/墨镜小哥)走成集,
                        其他任意主题现编一集, 不套预置换标题。
/动态漫 工程 [主题]     只导出可再编辑工程 JSON (分镜表), 不渲染
/动态漫 渲染 带工程json  按工程文件渲染 (改哪镜渲染哪镜, 不整条重抽)

工程层: 结构化 JSON {assets, shots[{background,camera,layers,
dialogue,sfx}]} —— 剧本/分镜/图层/时间轴全在文件里, 可手改再渲染。
资产层: 角色透明差分/定妆图 (三视图抠图已停用, 不作素材)
        (front/side/back); 表情差分图若在 assets 里给了路径就整层
        替换, 没给时用表情符号层 (汗/怒筋/问号/心/音符) + 动作
        (点头/抖动/倾斜) 表达, 不假装改了脸。
合成层: Pillow 逐帧分层合成 (背景->立绘->表情->字幕) 管道喂
        ffmpeg libx264; 镜头推拉=画布裁切窗插值; 配音逐句 TTS
        变调分角色, 时长实测对齐字幕; 音效走 sfx.py 本地合成,
        环境音低音量垫底。TTS 缺失时静音+字幕, 时长按字数估,
        成片说明里明说 (纯本地模式诚实降级)。
场景层 (默认开): 镜头推拉/粒子/道具/转场/视差/震动不随 motion 关;
可选动作层 (默认关): 呼吸/眨眼/口型/发摆飘动/动作模板/
肢体切层/脸部叠加都在 motion 开关后, 默认渲染一律不启用,
旧工程带 action/idle 字段也忽略, 显式 motion=true 才叠加。
成片率与可控性换抽卡随机性。所有人可用, 冷却+单渲队列防刷屏。
"""
import argparse, fcntl, hashlib, json, math, os, random, re, shutil
import subprocess, sys, time, uuid
from collections import deque
from datetime import datetime
from zoneinfo import ZoneInfo

def _env(name):
    # 新名 MOTION_COMIC_* 优先, 旧 MANJU_* 兼容
    return (os.environ.get("MOTION_COMIC_" + name)
            or os.environ.get("MANJU_" + name))


BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root
DATA = os.environ.get("QQ_DATA_DIR") or os.path.join(BASE, "data")
STATE_PATH = _env("STATE_PATH") or os.path.join(
    DATA, "motion_comic_state.json")
JOBS_DIR = os.path.join(DATA, "motion_comic_jobs")
ARCHIVE_DIR = _env("ARCHIVE_DIR") or os.path.join(
    DATA, "motion_comic_archive")
ASSET_DIR = _env("ASSET_DIR") or os.path.join(
    DATA, "motion_comic_assets")
TZ = ZoneInfo("Asia/Shanghai")
COOLDOWN_SECS = 60
QUEUE_MAX_WAITING = 2
MAX_PROJECT_BYTES = 2 * 1024 * 1024
FONT_CANDIDATES = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]
# 三视图抠图素材已彻底停用 (2026-12-26): 不再从带虚线人设图抠立绘,
# 只用 expr_* 透明差分/定妆图。ruimiao_front/side/back 已移出素材目录。
TURNAROUND_CANDIDATES = []
SCENE_CANDIDATES = [
    _env("SCENE") or "",
    os.path.join(DATA, "reference", "ruimiao-2d-manju.webp"),
    os.path.join(BASE, "data", "reference", "ruimiao-2d-manju.webp"),
]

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


# 三视图裁切框 (保留兼容旧工程字段; 不再从三视图抠素材) (相对坐标 x0,y0,x1,y1; 按 2048x1240 母版标定)
POSE_CROPS = {
    "front": (0.095, 0.095, 0.230, 0.885),
    "side": (0.425, 0.095, 0.545, 0.885),
    "back": (0.765, 0.095, 0.885, 0.885),
}
EMOTIONS = ("neutral", "happy", "angry", "surprised", "sad",
            "thinking", "love", "shy", "proud")

TEXTS = {
    "zh": {
        "usage": ("🎬 动态漫（直接回主题就行，10分钟内有效）\n"
                  "· 像唱歌一样现编：比如「雨天借伞」「锐喵去买奶茶」，我现写剧本分镜\n"
                  "· 也有成集：「放学小猫」「日常」「墨镜小哥」「校园」；不带主题随机一集\n"
                  "· 一集一个场景+镜头推拉+表情差分+道具特效+配音字幕，好了另发\n"
                  "· /动态漫 工程 雨天借伞 只导出分镜工程文件，可改了再渲染"),
        "accepted": "🎬 好，现编剧本拆分镜中，渲染慢一点，好了另发。",
        "queued": "🎬 好，排队中（前面 {pos} 个），好了另发。",
        "cooldown": "刚渲过一集啦，歇会儿，{secs}秒后再喊我。",
        "busy": "前面排队的人有点多，稍后再喊我。",
        "done": "🎬 《{title}》好了（{dur:.0f}秒{note}）\n{script}",
        "project_done": "🎬 工程文件好了：改分镜/台词/镜头后发 /动态漫 渲染 带上它就能重渲。",
        "need_project": "把工程 JSON 文件发我就行（10分钟内有效），或先 /动态漫 工程 拿一份改。",
        "bad_project": "这个工程文件读不了（要动态漫导出的 JSON），检查一下再发。",
        "fail": "这集没渲成，稍后再试。",
        "send_fail": "渲好了但没发出去（多半是群里没开机器人主动发言），再 @ 我一次试试。",
        "no_tts": "，无配音只有字幕",
    },
    "zh-tw": {
        "usage": ("🎬 動態漫（直接回主題就行，10分鐘內有效）\n"
                  "· 像唱歌一樣現編：比如「雨天借傘」，我現寫劇本分鏡\n"
                  "· 也有成集：「日常」「墨鏡小哥」「校園」；不帶主題隨機一集\n"
                  "· 立繪+表情差分+道具+配音字幕，好了另發\n"
                  "· /動態漫 工程 雨天借傘 只匯出分鏡工程檔案，可改了再渲染"),
        "accepted": "🎬 好，正在拆分鏡渲染，慢一點，好了另發。",
        "queued": "🎬 好，排隊中（前面 {pos} 個），好了另發。",
        "cooldown": "剛渲過一集啦，歇會兒，{secs}秒後再喊我。",
        "busy": "前面排隊的人有點多，稍後再喊我。",
        "done": "🎬 《{title}》好了（{dur:.0f}秒{note}）\n{script}",
        "project_done": "🎬 工程檔案好了：改分鏡/台詞/鏡頭後發 /動態漫 渲染 帶上它就能重渲。",
        "need_project": "把工程 JSON 檔案發我就行（10分鐘內有效），或先 /漫劇 工程 拿一份改。",
        "bad_project": "這個工程檔案讀不了（要動態漫匯出的 JSON），檢查一下再發。",
        "fail": "這集沒渲成，稍後再試。",
        "send_fail": "渲好了但沒發出去（多半是群裡沒開機器人主動發言），再 @ 我一次試試。",
        "no_tts": "，無配音只有字幕",
    },
    "ja": {
        "usage": ("🎬 モーションコミック（テーマを送ってね、10分有効）\n"
                  "· 例「日常」「校园」；テーマなしでランダム\n"
                  "· 立ち絵+カメラワーク+ボイス字幕、30秒以内の短編\n"
                  "· テーマはその場で脚本を書くよ（例「雨の日の傘」）。/モーションコミック 工程 雨の日の傘 で絵コンテJSONだけ出力"),
        "accepted": "🎬 絵コンテを切ってレンダリング中、少し待ってね。",
        "queued": "🎬 順番待ち中（前 {pos} 件）、できたら送るね。",
        "cooldown": "さっき1本作ったばかり、{secs}秒待ってね。",
        "busy": "順番待ちが多いよ、少し後にまた呼んでね。",
        "done": "🎬 《{title}》できたよ（{dur:.0f}秒{note}）\n{script}",
        "project_done": "🎬 プロジェクトJSONできたよ。直して /モーションコミック 渲染 で再レンダリングできるよ。",
        "need_project": "プロジェクトJSONを送ってね（10分有効）。",
        "bad_project": "このプロジェクトファイルは読めなかったよ。",
        "fail": "レンダリングに失敗しちゃった、また試してね。",
        "send_fail": "できたけど送れなかったよ、もう一度 @ してね。",
        "no_tts": "、ボイスなし字幕のみ",
    },
    "en": {
        "usage": ("🎬 Motion comic (send a theme, valid 10 min)\n"
                  "· Improvised like singing: e.g. rainy day umbrella — script written on the spot\n"
                  "· Presets: daily / school; empty = random episode\n"
                  "· Sprites + camera moves + expression variants + voiced subtitles\n"
                  "· /motion-comic project rainy day exports the editable storyboard JSON"),
        "accepted": "🎬 Writing the script and rendering, hang on.",
        "queued": "🎬 Queued ({pos} ahead), will send when done.",
        "cooldown": "Just rendered one, wait {secs}s.",
        "busy": "Queue is full, try again later.",
        "done": "🎬 \"{title}\" done ({dur:.0f}s{note})\n{script}",
        "project_done": "🎬 Project file ready: edit shots/lines/camera, then /motion-comic render with it.",
        "need_project": "Send the project JSON file (valid 10 min).",
        "bad_project": "Couldn't read that project file (needs an exported motion-comic JSON).",
        "fail": "Render failed, try again later.",
        "send_fail": "Rendered but couldn't send — @ me again.",
        "no_tts": ", subtitles only (no TTS)",
    },
}
HELP_WORDS = ("", "帮助", "說明", "说明", "help", "ヘルプ", "菜单",
              "選單", "列表", "list")


def lang_of(ctx):
    try:
        import sing
        lang = sing.lang_of(ctx)
    except Exception:
        lang = ctx.get("trigger_lang") or ctx.get("menu_lang") or "zh"
    return lang if lang in TEXTS else "zh"


def result(text, prompt_cmd=None, file_path=None, **extra):
    out = {"ok": True, "text": text}
    if prompt_cmd:
        out["prompt_cmd"] = prompt_cmd
    if file_path:
        out["file_path"] = file_path
    out.update(extra)
    return out


def with_state(fn):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    fd = os.open(STATE_PATH + ".lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            state = json.load(open(STATE_PATH, encoding="utf-8"))
        except Exception:
            state = {}
        out = fn(state)
        tmp = f"{STATE_PATH}.tmp.{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False)
        os.chmod(tmp, 0o600)
        os.replace(tmp, STATE_PATH)
        return out
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def log(*a):
    print(datetime.now(TZ).strftime("%m-%d %H:%M:%S"), *a, flush=True)


# ---------------- 资产层: 三视图抠图 ----------------
def _flood_cutout(img, tol=26):
    """纯色背景泛洪抠图: 从四边连通的近背景色像素变透明, 边缘按
    色距羽化。返回 RGBA, 已裁到内容包围盒。"""
    from PIL import Image
    img = img.convert("RGB")
    w, h = img.size
    px = img.load()
    corners = [px[2, 2], px[w - 3, 2], px[2, h - 3], px[w - 3, h - 3]]
    bg = tuple(sorted(c[i] for c in corners)[1] for i in range(3))

    def dist(p):
        return max(abs(p[0] - bg[0]), abs(p[1] - bg[1]),
                   abs(p[2] - bg[2]))

    seen = bytearray(w * h)
    q = deque()
    for x in range(w):
        q.append((x, 0)); q.append((x, h - 1))
    for y in range(h):
        q.append((0, y)); q.append((w - 1, y))
    while q:
        x, y = q.popleft()
        i = y * w + x
        if seen[i] or dist(px[x, y]) > tol:
            continue
        seen[i] = 1
        if x > 0: q.append((x - 1, y))
        if x < w - 1: q.append((x + 1, y))
        if y > 0: q.append((x, y - 1))
        if y < h - 1: q.append((x, y + 1))
    # 只保留最大连通域: 三视图的参考线/标注残段是独立小连通域,
    # 容差不能靠加大来吃线 (浅描边会漏进肤色/米色背心)
    comp = bytearray(w * h)
    best = []
    for sy in range(h):
        for sx in range(w):
            i0 = sy * w + sx
            if seen[i0] or comp[i0]:
                continue
            comp[i0] = 1
            q = deque([(sx, sy)])
            cells = []
            while q:
                x, y = q.popleft()
                cells.append(y * w + x)
                for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    nx, ny = x + dx, y + dy
                    if 0 <= nx < w and 0 <= ny < h:
                        ni = ny * w + nx
                        if not seen[ni] and not comp[ni]:
                            comp[ni] = 1
                            q.append((nx, ny))
            if len(cells) > len(best):
                best = cells
    keep = bytearray(w * h)
    for i in best:
        keep[i] = 1
    for i in range(w * h):
        if not keep[i]:
            seen[i] = 1
    # 去参考线残段: 近背景色像素若左右都能不跨深色描边到达边缘,
    # 是线/背景残留; 人物内部近背景色 (肤色/背心/白衬衫) 至少一侧
    # 被描边/头发/裙子挡住, 不误删
    for y in range(h):
        dists = [dist(px[x, y]) for x in range(w)]
        left_blocked = [False] * w
        blocked = False
        for x in range(w):
            left_blocked[x] = blocked
            if dists[x] > 80:
                blocked = True
        blocked = False
        for x in range(w - 1, -1, -1):
            i = y * w + x
            if not seen[i] and dists[x] < 64 \
                    and not left_blocked[x] and not blocked:
                seen[i] = 1
            if dists[x] > 80:
                blocked = True
    out = Image.new("RGBA", (w, h))
    op = out.load()
    for y in range(h):
        for x in range(w):
            p = px[x, y]
            if seen[y * w + x]:
                op[x, y] = (p[0], p[1], p[2], 0)
                continue
            # 只羽化与背景相邻的边界像素; 肤色/米色背心与背景色近,
            # 内部若按色距羽化会整片发透 (描边隔开泛洪, 内部安全)
            boundary = any(
                0 <= x + dx < w and 0 <= y + dy < h
                and seen[(y + dy) * w + x + dx]
                for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)))
            if boundary:
                d = dist(p)
                a = 255 if d > tol else int(120 + 135 * d / tol)
                op[x, y] = (p[0], p[1], p[2], max(0, min(255, a)))
            else:
                op[x, y] = (p[0], p[1], p[2], 255)
    bbox = out.getchannel("A").getbbox()
    return out.crop(bbox) if bbox else out


def _transparent_sprite(im):
    """自定义角色图无背景化: 已透明的立绘原样用; 纯白底卡片
    (头像裁成白底圆角卡那种) 先把透明边填白, 再泛洪抠掉连通
    白底, 只留人物。非白底的不透明图不硬抠, 原样返回。"""
    from PIL import Image
    im = im.convert("RGBA")
    total = im.width * im.height
    if not total:
        return im
    hist = im.getchannel("A").histogram()
    if hist[0] / total >= 0.08:
        return im  # 已经是抠好的透明立绘
    # 统计近白像素占比, 白底卡片才走抠图
    small = im.resize((max(1, im.width // 4), max(1, im.height // 4)))
    px = list(small.getdata())
    white = sum(1 for r, g, b, a in px
                if a > 200 and r > 238 and g > 238 and b > 238)
    if white / max(1, len(px)) < 0.12:
        return im
    filled = Image.new("RGBA", im.size, (255, 255, 255, 255))
    filled.alpha_composite(im)
    return _flood_cutout(filled.convert("RGB"), tol=30)


def _library_character(char_id):
    """资产库里已有的透明立绘组 cp_<id>_<表情>.png (之前做好的
    无背景版) 优先于临时白底卡片。返回 {expressions, front} 或 None。"""
    if not char_id or char_id == "ruimiao":
        return None
    exprs = {}
    for e in EMOTIONS:
        p = os.path.join(ASSET_DIR, f"cp_{char_id}_{e}.png")
        if os.path.isfile(p) and not is_dashed_sheet(p):
            exprs[e] = {"path": p}
    if not exprs:
        return None
    front = (exprs.get("neutral") or exprs.get("happy")
             or next(iter(exprs.values())))["path"]
    return {"expressions": exprs, "front": front}


def ensure_assets():
    """角色立绘素材: 只用透明差分/定妆图, 不从带虚线的三视图人设图
    抠图 (参考线横穿身体)。front 取干净差分; side/back 无干净差分时
    不给, 渲染自动落到表情差分。返回 {pose: path}。"""
    os.makedirs(ASSET_DIR, exist_ok=True)
    for name in ("expr_happy.png", "expr_proud.png", "pose_walk.png",
                 "expr_thinking.png"):
        p = os.path.join(ASSET_DIR, name)
        if os.path.isfile(p) and not is_dashed_sheet(p):
            return {"front": p}
    return {}


def scene_path():
    return next((p for p in SCENE_CANDIDATES
                 if p and os.path.isfile(p)
                 and not is_dashed_sheet(p)), None)


# 资产库 (motion_comic_assets_build.py 建库): 表情差分/场景背景/道具
LIB_EXPRESSIONS = ("happy", "thinking", "surprised", "proud", "shy")
LIB_BACKGROUNDS = {"classroom": "bg_classroom.jpg",
                   "street": "bg_street.jpg",
                   "riverside": "bg_riverside.jpg",
                   "sunset": "bg_riverside.jpg",
                   "bedroom": "bg_bedroom.jpg",
                   "night": "bg_bedroom.jpg"}
LIB_PROPS = ("cat", "cat_eat", "bag", "juice", "phone", "fish")


def library_assets():
    """资产库里实际存在的素材路径; 缺哪样就少哪样, 渲染自动降级。"""
    def p(name):
        path = os.path.join(ASSET_DIR, name)
        return path if os.path.isfile(path) \
            and not is_dashed_sheet(path) else ""
    return {
        "expressions": {e: p(f"expr_{e}.png") for e in LIB_EXPRESSIONS},
        "walk": p("pose_walk.png"),
        "backgrounds": {k: p(v) for k, v in LIB_BACKGROUNDS.items()},
        "props": {k: p(f"prop_{k}.png") for k in LIB_PROPS},
    }


# ---------------- 工程层: 剧本 -> 分镜表 ----------------
def _shot(bg, camera, layers, dialogue, sfx=None, ambient=None,
          min_dur=2.2, props=None, effect=None, transition=None,
          card=None):
    return {"background": bg, "camera": camera, "layers": layers,
            "dialogue": dialogue, "sfx": sfx or [],
            "ambient": ambient, "min_duration": min_dur,
            "props": props or [], "effect": effect,
            "transition": transition, "card": card}


def _prop(name, x=0.72, y=0.86, scale=0.22, at=0.0, anim="bob",
          flip=False):
    """道具层: x/y 为中心相对坐标, scale 为高度占画布比例,
    at 为入场秒数, anim bob/pulse/none。"""
    return {"name": name, "x": x, "y": y, "scale": scale, "at": at,
            "anim": anim, "flip": flip}


def _layer(pose="front", x=0.5, scale=0.86, flip=False, enter="fade",
           emotion="neutral", character="ruimiao", action=None,
           actions=None, idle=False, depth=0.5, motion=False):
    """默认形态: 立绘+表情差分, 无动作层。action/actions/idle 只在
    motion=True (可选开关) 时生效, 默认关且渲染忽略; depth 同理。"""
    return {"character": character, "pose": pose, "x": x,
            "scale": scale, "flip": flip, "enter": enter,
            "emotion": emotion, "action": action,
            "actions": actions or [], "idle": idle, "depth": depth,
            "motion": motion, "face_anim": False, "limb_rig": False}


def _act(name, at=0.0, dur=None, **kw):
    d = {"name": name, "at": at}
    if dur:
        d["dur"] = dur
    d.update(kw)
    return d


def _line(speaker, text, emotion="neutral", pitch=1.0):
    return {"speaker": speaker, "text": text, "emotion": emotion,
            "pitch": pitch}


SCRIPTS = {
    "日常": ("锐喵的日常·窗边", [
        _shot("scene", {"from": {"scale": 1.0, "x": 0.5, "y": 0.45},
                        "to": {"scale": 1.18, "x": 0.5, "y": 0.42}},
              [], [_line("旁白", "放学后的走廊，阳光正好。", "neutral", 0.92)],
              ambient="forest"),
        _shot("classroom", {"from": {"scale": 1.05, "x": 0.42, "y": 0.5},
                            "to": {"scale": 1.22, "x": 0.5, "y": 0.46}},
              [_layer("front", 0.5, 0.88, enter="slide_left",
                      emotion="happy")],
              [_line("锐喵", "今天也要把作业写完再回家！", "happy")],
              sfx=[{"name": "ding", "at": 0.1}]),
        _shot("classroom", {"from": {"scale": 1.22, "x": 0.5, "y": 0.46},
                            "to": {"scale": 1.3, "x": 0.5, "y": 0.44}},
              [_layer("front", 0.5, 0.88, emotion="thinking")],
              [_line("锐喵", "等等……这道题，好像昨天讲过？", "thinking")]),
        _shot("classroom", {"from": {"scale": 1.3, "x": 0.5, "y": 0.44},
                            "to": {"scale": 1.12, "x": 0.5, "y": 0.48}},
              [_layer("front", 0.5, 0.9, enter="hop_in",
                      emotion="surprised", action="jump")],
              [_line("锐喵", "想起来了！原来是这么解的！", "surprised")],
              sfx=[{"name": "levelup", "at": 0.15}]),
        _shot("sunset", {"from": {"scale": 1.0, "x": 0.5, "y": 0.5},
                         "to": {"scale": 1.15, "x": 0.5, "y": 0.47}},
              [_layer("back", 0.5, 0.82, emotion="love",
                      actions=[_act("walk", 0.0, from_x=0.35,
                                    to_x=0.62)])],
              [_line("锐喵", "回家啦，明天见。", "love")],
              ambient="crickets"),
    ]),
    "墨镜小哥": ("墨镜小哥·反向理解", [
        _shot("street", {"from": {"scale": 1.0, "x": 0.5, "y": 0.5},
                         "to": {"scale": 1.15, "x": 0.45, "y": 0.48}},
              [_layer("front", 0.5, 0.86, enter="slide_left",
                      emotion="neutral")],
              [_line("胖老板", "去，把那个小姑娘的摊子给我掀了！",
                     "angry", 0.78)],
              sfx=[{"name": "knock", "at": 0.1}]),
        _shot("street", {"from": {"scale": 1.15, "x": 0.45, "y": 0.48},
                         "to": {"scale": 1.28, "x": 0.5, "y": 0.45}},
              [_layer("front", 0.5, 0.88, flip=True, emotion="thinking")],
              [_line("墨镜小哥", "掀摊子……就是把遮阳棚掀开透气？",
                     "thinking", 0.85)]),
        _shot("street", {"from": {"scale": 1.28, "x": 0.5, "y": 0.45},
                         "to": {"scale": 1.1, "x": 0.5, "y": 0.5}},
              [_layer("front", 0.62, 0.84, flip=True,
                      enter="slide_right", emotion="happy"),
               _layer("front", 0.3, 0.8, emotion="proud")],
              [_line("锐喵", "哇，棚子掀开凉快多了，谢谢你！", "happy"),
               _line("墨镜小哥", "任务完成。", "proud", 0.85)],
              sfx=[{"name": "coin", "at": 0.2}]),
        _shot("sunset", {"from": {"scale": 1.0, "x": 0.5, "y": 0.5},
                         "to": {"scale": 1.12, "x": 0.5, "y": 0.47}},
              [_layer("back", 0.5, 0.82, emotion="neutral")],
              [_line("旁白", "今天的墨镜小哥，又帮了倒忙。", "neutral", 0.92)],
              ambient="wind"),
    ]),
    "校园": ("校园·学园祭前夜", [
        _shot("classroom", {"from": {"scale": 1.0, "x": 0.5, "y": 0.5},
                            "to": {"scale": 1.16, "x": 0.5, "y": 0.46}},
              [_layer("front", 0.5, 0.88, enter="fade", emotion="sad")],
              [_line("锐喵", "明天就是学园祭了，节目还没排好……", "sad")],
              ambient="crickets"),
        _shot("classroom", {"from": {"scale": 1.16, "x": 0.5, "y": 0.46},
                            "to": {"scale": 1.26, "x": 0.5, "y": 0.44}},
              [_layer("front", 0.5, 0.88, emotion="thinking")],
              [_line("锐喵", "要不……就唱一首歌吧，本地渲染那种。",
                     "thinking")]),
        _shot("sunset", {"from": {"scale": 1.05, "x": 0.5, "y": 0.48},
                         "to": {"scale": 1.2, "x": 0.5, "y": 0.45}},
              [_layer("front", 0.5, 0.9, emotion="happy")],
              [_line("锐喵", "决定了！今晚加练，明天见！", "happy")],
              sfx=[{"name": "levelup", "at": 0.15}]),
    ]),
    "放学小猫": ("锐喵的日常·放学后的小猫", [
        _shot("classroom", {"from": {"scale": 1.0, "x": 0.42, "y": 0.46},
                            "to": {"scale": 1.14, "x": 0.5, "y": 0.45}},
              [], [_line("旁白", "放学铃响过，教室里只剩夕阳和锐喵。",
                         "neutral", 0.92)],
              ambient="forest", effect="sparkles",
              transition="fade_black"),
        _shot("classroom", {"from": {"scale": 1.1, "x": 0.5, "y": 0.46},
                            "to": {"scale": 1.24, "x": 0.5, "y": 0.44}},
              [_layer("front", 0.46, 0.84, enter="hop_in",
                      emotion="happy",
                      actions=[_act("wave", 0.5), _act("jump", 1.6)])],
              [_line("锐喵", "放学啦！作业在学校就写完了，回家！",
                     "happy")],
              sfx=[{"name": "ding", "at": 0.1}], effect="sparkles"),
        _shot("street", {"from": {"scale": 1.02, "x": 0.4, "y": 0.48},
                         "to": {"scale": 1.16, "x": 0.5, "y": 0.46}},
              [_layer("walk", 0.44, 0.84, enter="none",
                      emotion="thinking",
                      actions=[_act("walk", 0.0, from_x=0.18,
                                    to_x=0.58)])],
              [_line("锐喵", "晚饭吃什么呢……拉面？还是咖喱饭？",
                     "thinking")],
              ambient="wind", effect="petals",
              transition="fade_white"),
        _shot("street", {"from": {"scale": 1.18, "x": 0.5, "y": 0.46},
                         "to": {"scale": 1.3, "x": 0.54, "y": 0.45}},
              [_layer("front", 0.4, 0.86, emotion="surprised",
                      actions=[_act("recoil", 0.5), _act("jump", 0.55)])],
              [_line("锐喵", "咦？等一下，草丛里好像有声音！",
                     "surprised")],
              sfx=[{"name": "knock", "at": 0.55}],
              props=[_prop("cat", 0.76, 0.78, 0.24, at=0.6)],
              effect="petals"),
        _shot("street", {"from": {"scale": 1.24, "x": 0.52, "y": 0.46},
                         "to": {"scale": 1.14, "x": 0.5, "y": 0.47}},
              [_layer("front", 0.38, 0.84, emotion="shy",
                      actions=[_act("crouch", 0.4), _act("nod", 1.4)])],
              [_line("锐喵", "是只小猫呀。你也饿了吗，小家伙？",
                     "shy")],
              props=[_prop("cat", 0.74, 0.78, 0.26)],
              effect="hearts"),
        _shot("riverside", {"from": {"scale": 1.0, "x": 0.44, "y": 0.47},
                            "to": {"scale": 1.15, "x": 0.5, "y": 0.45}},
              [_layer("front", 0.4, 0.84, enter="spin_in",
                      emotion="proud", action="bounce")],
              [_line("锐喵", "小鱼干分你一半，剩下的归我，公平吧？",
                     "proud")],
              sfx=[{"name": "coin", "at": 0.3}], ambient="stream",
              props=[_prop("cat_eat", 0.74, 0.79, 0.24),
                     _prop("fish", 0.58, 0.84, 0.13, at=0.3)],
              effect="sparkles", transition="fade_white"),
        _shot("riverside", {"from": {"scale": 1.16, "x": 0.5, "y": 0.45},
                            "to": {"scale": 1.26, "x": 0.5, "y": 0.44}},
              [_layer("front", 0.42, 0.86, emotion="happy",
                      actions=[_act("nod", 0.3), _act("wave", 1.5)])],
              [_line("锐喵", "吃饱啦？那我也回家吃饭了，明天还来。",
                     "happy")],
              props=[_prop("cat", 0.76, 0.78, 0.25),
                     _prop("juice", 0.62, 0.82, 0.15, at=0.2)],
              effect="hearts"),
        _shot("street", {"from": {"scale": 1.05, "x": 0.55, "y": 0.47},
                         "to": {"scale": 1.18, "x": 0.45, "y": 0.46}},
              [_layer("walk", 0.5, 0.84, enter="none", flip=True,
                      emotion="happy",
                      actions=[_act("walk", 0.0, from_x=0.72,
                                    to_x=0.24)])],
              [_line("锐喵", "明天见啦，小家伙，不许乱跑哦。", "happy")],
              ambient="crickets", effect="petals",
              transition="fade_white"),
        _shot("bedroom", {"from": {"scale": 1.02, "x": 0.46, "y": 0.46},
                          "to": {"scale": 1.16, "x": 0.5, "y": 0.45}},
              [_layer("front", 0.42, 0.84, enter="drop_in",
                      emotion="happy",
                      actions=[_act("stretch", 0.5),
                               _act("dance", 1.6)])],
              [_line("锐喵", "今天交到一只小猫朋友，记录完毕！",
                     "happy")],
              sfx=[{"name": "ding", "at": 0.4}],
              props=[_prop("phone", 0.76, 0.72, 0.3, at=0.4,
                           anim="pulse")],
              effect="stars", transition="fade_black"),
        _shot("bedroom", {"from": {"scale": 1.16, "x": 0.5, "y": 0.45},
                          "to": {"scale": 1.04, "x": 0.5, "y": 0.47}},
              [_layer("front", 0.5, 0.82, emotion="shy",
                      actions=[_act("bow", 0.6), _act("sway", 1.8)])],
              [_line("锐喵", "晚安。明天，也要元气满满的。", "shy")],
              ambient="crickets", effect="stars", card="— 完 —"),
    ]),
}
SCRIPT_ALIASES = {"墨镜": "墨镜小哥", "sunglasses": "墨镜小哥",
                  "学校": "校园", "school": "校园", "daily": "日常",
                  "生活": "日常", "小猫": "放学小猫", "cat": "放学小猫"}

# ---------------- 现编: 任意主题 -> 剧本分镜 (2026-12-23) ----------------
# 像唱歌现编一样: 主题关键词决定场景/道具/特效/氛围, 台词模板
# 多变体按种子抽, 每次现编不完全一样; 预置剧本名仍走成集。
_SCENE_KEYS = [
    (("夜市", "祭典", "庙会"), "street", "sparkles", "wind", "juice"),
    (("学园祭", "文化祭"), "classroom", "confetti", "forest", "bag"),
    (("雨", "伞", "淋"), "street", "rain", "rain", None),
    (("雪", "冬天", "圣诞"), "street", "snow", "wind", None),
    (("海", "河", "湖", "钓鱼", "夕阳", "黄昏"), "riverside",
     "sparkles", "stream", None),
    (("夜", "梦", "睡", "星星", "月亮", "卧室", "回家", "晚安"), "bedroom",
     "stars", "crickets", None),
    (("学校", "教室", "考试", "作业", "上课", "社团", "学园", "复习"),
     "classroom", "sparkles", "forest", "bag"),
    (("猫",), "street", "hearts", "wind", "cat"),
    (("奶茶", "咖啡", "果汁", "喝"), "street", "sparkles", "wind",
     "juice"),
    (("吃", "饭", "蛋糕", "面包", "拉面", "咖喱", "鱼干", "零食"),
     "street", "sparkles", "wind", "fish"),
    (("手机", "游戏", "拍照", "直播", "唱歌", "音乐"), "bedroom",
     "sparkles", "crickets", "phone"),
    (("花", "春天", "樱花", "公园"), "street", "petals", "forest",
     None),
    (("生日", "派对", "庆祝", "节日"), "classroom", "confetti",
     "forest", "juice"),
    (("书包", "上学", "放学"), "street", "petals", "wind", "bag"),
]

def _improvise(theme, seed_text=""):
    """现编一集: 返回 (title, shots)。主题原样进台词核心, 不套预置。"""
    t = re.sub(r"\s+", "", theme)[:24] or "小小冒险"
    rng = random.Random(hashlib.sha256(
        f"{seed_text}|{t}|{time.time():.3f}".encode()).hexdigest())
    # 场景按剧情需求切 (2026-12-23 主人定, 取代一集一场景):
    # 不硬锁一个场景, 也不乱跳——主题里按顺序出现多个地点,
    # 且地点之间有转场语义 (去/到/回/进/出发/然后/接着/之后/
    # 最后等, 或回家/进教室这类目的地词本身) 才切场景, 切镜
    # 台词接上 (来到X啦/到家啦); 只是多个地点词凑在一起没有
    # 转场语义 (教室里的雨伞) 就一个主场景, 拿不准不切。
    # 例: 教室考试去夜市吃蛋糕=教室->街景; 放学去河边钓鱼
    # 回家睡觉=街景->河边->卧室; 雨天借伞=街景一集。
    _PLACE_CUES = [
        # (词, 背景, 特效, 环境音, 道具, 台词地名)
        ("学园祭", "classroom", "confetti", "forest", "bag", "学园祭"),
        ("文化祭", "classroom", "confetti", "forest", "bag", "文化祭"),
        ("去教室", "classroom", "sparkles", "forest", "bag", "教室"),
        ("进教室", "classroom", "sparkles", "forest", "bag", "教室"),
        ("回教室", "classroom", "sparkles", "forest", "bag", "教室"),
        ("到教室", "classroom", "sparkles", "forest", "bag", "教室"),
        ("教室", "classroom", "sparkles", "forest", "bag", "教室"),
        ("学校", "classroom", "sparkles", "forest", "bag", "学校"),
        ("上课", "classroom", "sparkles", "forest", "bag", "教室"),
        ("考试", "classroom", "sparkles", "forest", "bag", "教室"),
        ("社团", "classroom", "sparkles", "forest", "bag", "社团"),
        ("回卧室", "bedroom", "stars", "crickets", None, "卧室"),
        ("进卧室", "bedroom", "stars", "crickets", None, "卧室"),
        ("卧室", "bedroom", "stars", "crickets", None, "卧室"),
        ("回家", "bedroom", "stars", "crickets", None, "家"),
        ("到家", "bedroom", "stars", "crickets", None, "家"),
        ("睡觉", "bedroom", "stars", "crickets", None, "家"),
        ("睡前", "bedroom", "stars", "crickets", None, "家"),
        ("晚安", "bedroom", "stars", "crickets", None, "家"),
        ("去河边", "riverside", "sparkles", "stream", None, "河边"),
        ("到河边", "riverside", "sparkles", "stream", None, "河边"),
        ("河边", "riverside", "sparkles", "stream", None, "河边"),
        ("去海边", "riverside", "sparkles", "stream", None, "海边"),
        ("海边", "riverside", "sparkles", "stream", None, "海边"),
        ("湖边", "riverside", "sparkles", "stream", None, "湖边"),
        ("海滩", "riverside", "sparkles", "stream", None, "海滩"),
        ("钓鱼", "riverside", "sparkles", "stream", None, "河边"),
        ("夜市", "street", "sparkles", "wind", "juice", "夜市"),
        ("庙会", "street", "sparkles", "wind", "juice", "庙会"),
        ("祭典", "street", "sparkles", "wind", "juice", "祭典"),
        ("便利店", "street", "sparkles", "wind", None, "便利店"),
        ("公园", "street", "petals", "forest", None, "公园"),
        ("街上", "street", "petals", "wind", None, "街上"),
        ("街道", "street", "petals", "wind", None, "街上"),
        ("商店", "street", "sparkles", "wind", None, "商店"),
        ("市场", "street", "sparkles", "wind", None, "市场"),
        ("放学", "street", "petals", "wind", "bag", "放学路上"),
    ]
    _TRANS_MARKERS = ("出发", "赶往", "前往", "来到", "走进", "跑去",
                      "然后", "接着", "之后", "随后", "最后", "转眼",
                      "放学后", "下课后", "去", "到", "回", "进", "出")
    def _match(text):
        for keys, b, e, amb, pr in _SCENE_KEYS:
            if any(k in text for k in keys):
                return b, e, amb, pr
        return None
    # 扫地点词 (按出现顺序; 同位置长词优先, 重叠的短词丢弃)
    _cues = []
    for _w, _b, _e, _amb, _pr, _label in _PLACE_CUES:
        _i = t.find(_w)
        while _i >= 0:
            _cues.append((_i, -len(_w), _w, _b, _e, _amb, _pr, _label))
            _i = t.find(_w, _i + 1)
    _cues.sort()
    _kept, _covered = [], -1
    for _c in _cues:
        if _c[0] < _covered:
            continue
        _kept.append(_c)
        _covered = _c[0] + len(_c[2])
    # 贪心拼段: 下一地点与上一地点不同且之间有转场语义才成新段
    _segs = []
    _prev = None
    for _c in _kept:
        if _prev is None:
            _segs.append(_c)
        elif _c[3] != _segs[-1][3]:
            _between = t[_prev[0] + len(_prev[2]):_c[0]]
            if _c[2][0] in "回进去到" or any(
                    m in _between for m in _TRANS_MARKERS):
                _segs.append(_c)
        _prev = _c
    bg, effect, ambient, prop = "street", "petals", "wind", None
    _hit = _match(t)
    if _hit:
        bg, effect, ambient, prop = _hit
    # 隐含出发地: 只有一个目的地词且不在开头, 主题线索是另一个
    # 场景 (雨天借伞回家=街景->卧室, 雨天去教室=街景->教室),
    # 按主场景->目的地两段切; 目的地在开头 (去河边钓鱼) 不拆
    if len(_segs) == 1 and _segs[0][0] > 0 and \
            _segs[0][2][0] in "回进去到" and bg != _segs[0][3]:
        _segs = [(0, 0, "", bg, effect, ambient, prop, "")] + _segs
    if len(_segs) < 2:
        # 无转场: 一个主场景; 有明确地点词用第一个地点
        # (教室里的雨伞=教室, 不被雨字带去街景), 没有才按
        # 关键词优先级 (夜市/学园祭不被夜字带偏)
        if _kept:
            _c = _kept[0]
            _e = _c[4]
            if _c[3] in ("street", "riverside") and any(
                    k in t for k in ("雨", "伞", "淋")):
                _e = "rain"
            segments = [{"bg": _c[3], "effect": _e,
                         "ambient": _c[5], "label": _c[7],
                         "shots": (1, 8)}]
        else:
            segments = [{"bg": bg, "effect": effect,
                         "ambient": ambient, "label": "",
                         "shots": (1, 8)}]
    else:
        _segs = _segs[:4]
        # 结尾段: 卧室收尾或地点词落在主题末尾 -> 只占最后2镜;
        # 目的地段 (去河边钓鱼这类剧情目标) 占后半段
        _last = _segs[-1]
        _ending = _last[3] == "bedroom" or (
            _last[2] in ("进教室", "回教室") and
            _last[0] + len(_last[2]) >= len(t) - 2)
        _alloc = {2: [(1, 6), (7, 8)] if _ending else [(1, 4), (5, 8)],
                  3: [(1, 3), (4, 6), (7, 8)] if _ending
                     else [(1, 3), (4, 5), (6, 8)],
                  4: [(1, 2), (3, 4), (5, 6), (7, 8)]}[len(_segs)]
        segments = []
        for _c, _sh in zip(_segs, _alloc):
            _e = _c[4]
            if _c[3] in ("street", "riverside"):
                if any(k in t for k in ("雨", "伞", "淋")):
                    _e = "rain"
                elif any(k in t for k in ("雪", "圣诞")):
                    _e = "snow"
            segments.append({"bg": _c[3], "effect": _e,
                             "ambient": _c[5], "label": _c[7],
                             "shots": _sh})
        # 道具仍按主题整体命中 (猫/奶茶等), 段道具只作兜底
        if not prop:
            prop = _segs[0][6]
    def seg_of(n):
        for _sg in segments:
            if _sg["shots"][0] <= n <= _sg["shots"][1]:
                return _sg
        return segments[-1]
    def seg_bg(n):
        return seg_of(n)["bg"]
    trans_shots = {sg["shots"][0] for sg in segments[1:]}
    def bridge(n, text):
        # 切镜台词接上: 先报到新地点再接原台词
        if n in trans_shots:
            _label = seg_of(n)["label"]
            _arr = "到家啦" if _label == "家" else f"来到{_label}啦"
            return f"{_arr}，{text}"
        return text
    end_bg = segments[-1]["bg"]
    has_trans = len(segments) > 1
    # 道具只留和主题相关的: 主题命中的 prop 在相关镜出现;
    # phone 只在记录/拍下来那镜; cat 只在主题含猫时; 其余无关
    # 道具不再轮换凑丰富, 丰富度靠粒子/视差/道具浮动/镜头/
    # 表情/sfx (默认形态不降级)。
    def theme_props(shot_idx):
        out = []
        # 主题明确含猫就让猫出场 (哪怕主场景先命中教室等);
        # 不含猫绝不塞猫
        if "猫" in t and shot_idx in (3, 4, 5, 6, 8):
            name = "cat_eat" if shot_idx == 6 and any(
                k in t for k in ("吃", "鱼", "喂")) else "cat"
            out.append(_prop(name, 0.76, 0.79, 0.25, at=0.3))
        if prop and prop not in ("phone", "cat"):
            _shots_for = {"bag": (2, 3, 6), "juice": (2, 5, 6),
                          "fish": (5, 6)}.get(prop, (2, 5, 6))
            if shot_idx in _shots_for:
                if out:  # 猫已占右侧, 主题道具缩小放左下
                    out.append(_prop(prop, 0.58, 0.85, 0.15, at=0.45))
                else:
                    x, y, sc = {2: (0.76, 0.79, 0.24),
                                3: (0.76, 0.80, 0.24),
                                5: (0.74, 0.80, 0.26),
                                6: (0.76, 0.79, 0.24)}[shot_idx]
                    out.append(_prop(prop, x, y, sc, at=0.3))
        return out
    def fx_for(n):
        # 特效跟本镜所在段走; 雨/雪/花瓣只下在室外, 室内换
        # 星星/闪光不穿帮 (学园祭 confetti 这类室内特效保留)
        _sg = seg_of(n)
        if _sg["bg"] in ("bedroom", "classroom") and \
                _sg["effect"] in ("rain", "snow", "petals", "leaves"):
            return "stars" if _sg["bg"] == "bedroom" else "sparkles"
        return _sg["effect"]
    def amb_for(n):
        return seg_of(n)["ambient"]
    open_lines = [
        f"今天的故事，就从「{t}」开始。",
        f"听说今天要{t}，锐喵一大早就精神满满。",
        f"「{t}」——听起来就很有意思，出发！",
    ]
    goal_lines = [
        f"好，目标定好了：{t}，一次成功！",
        f"{t}嘛，交给我，包在我身上！",
        f"先想想，{t}要从哪一步开始呢？",
    ]
    trouble_lines = [
        "等等，好像没想的那么简单……",
        "咦？中间出了点小状况。",
        "唔，差一点点，再想想办法。",
    ]
    act_lines = [
        "就是现在，冲呀！",
        "换个办法试试——嘿！",
        "稳住，慢慢来……好，就是这样！",
    ]
    win_lines = [
        f"成功啦！{t}，圆满完成！",
        "嘿嘿，我就说能行吧？",
        f"{t}达成！今天也元气满满。",
    ]
    end_lines = [
        "今天的故事就到这里，明天见啦。",
        "记录完毕，晚安，明天继续加油。",
        "下次再一起玩哦，拜拜。",
    ]
    find_lines = [
        "原来关键在这里，找到了！",
        "等等，我好像想到办法了。",
        "就是这个感觉，抓住啦！",
    ]
    record_lines = [
        "记下来记下来，今天这一幕要留好。",
        "嘿嘿，拍下来，回去慢慢看。",
    ]
    def cam(a, b, x0=0.44, x1=0.5):
        return {"from": {"scale": a, "x": x0, "y": 0.47},
                "to": {"scale": b, "x": x1, "y": 0.45}}
    if 7 in trans_shots:
        _label = seg_of(7)["label"]
        record_line = ("到家啦，记下来，今天这一幕要留好。"
                       if _label == "家" else
                       f"来到{_label}啦，记下来，今天这一幕要留好。")
        end_line = (rng.choice(("晚安，明天继续加油。",
                                "今天的故事就到这里，晚安啦。"))
                    if end_bg == "bedroom" else
                    f"在{_label}把今天收个尾，明天见啦。")
    elif end_bg == "bedroom" and has_trans:
        record_line = rng.choice(record_lines)
        end_line = rng.choice(("晚安，明天继续加油。",
                               "今天的故事就到这里，晚安啦。"))
    else:
        record_line = rng.choice(record_lines)
        _ends = end_lines if bg == "bedroom" else [
            ln for ln in end_lines if "晚安" not in ln]
        end_line = rng.choice(_ends)
    shots = [
        _shot(seg_bg(1), cam(1.0, 1.14, 0.42), [],
              [_line("旁白", rng.choice(open_lines), "neutral", 0.92)],
              ambient=amb_for(1), effect=fx_for(1),
              transition="fade_black"),
        _shot(seg_bg(2), cam(1.1, 1.24, 0.5, 0.46),
              [_layer("front", 0.46, 0.84, enter="hop_in",
                      emotion="happy",
                      actions=[_act("wave", 0.5), _act("jump", 1.6)])],
              [_line("锐喵", bridge(2, rng.choice(goal_lines)), "happy")],
              sfx=[{"name": "ding", "at": 0.1}], effect=fx_for(2),
              ambient=amb_for(2), transition="fade_black" if 2 in trans_shots else None,
              props=theme_props(2)),
        _shot(seg_bg(3), cam(1.02, 1.16, 0.4, 0.48),
              [_layer("walk", 0.44, 0.84, enter="none",
                      emotion="thinking",
                      actions=[_act("walk", 0.0, from_x=0.18,
                                    to_x=0.58)])],
              [_line("锐喵", bridge(3, rng.choice(trouble_lines)), "thinking")],
              ambient=amb_for(3), effect=fx_for(3),
              transition="fade_black" if 3 in trans_shots else None,
              props=theme_props(3)),
        _shot(seg_bg(4), cam(1.16, 1.26, 0.52, 0.46),
              [_layer("front", 0.44, 0.86, emotion="surprised")],
              [_line("锐喵", bridge(4, rng.choice(find_lines)), "surprised")],
              sfx=[{"name": "ding", "at": 0.2}],
              ambient=amb_for(4), effect=fx_for(4),
              transition="fade_black" if 4 in trans_shots else None,
              props=theme_props(4)),
        _shot(seg_bg(5), cam(1.18, 1.3, 0.46, 0.54),
              [_layer("front", 0.42, 0.86, emotion="proud",
                      actions=[_act(rng.choice(
                          ("jump", "spin", "bounce", "stretch")), 0.5)])],
              [_line("锐喵", bridge(5, rng.choice(act_lines)), "proud")],
              sfx=[{"name": "levelup", "at": 0.3}], effect=fx_for(5),
              ambient=amb_for(5), transition="fade_black" if 5 in trans_shots else None,
              props=theme_props(5)),
        _shot(seg_bg(6), cam(1.14, 1.04, 0.55, 0.47),
              [_layer("front", 0.46, 0.86, enter="spin_in",
                      emotion="happy",
                      actions=[_act("dance", 0.6), _act("wave", 1.8)])],
              [_line("锐喵", bridge(6, rng.choice(win_lines)), "happy")],
              sfx=[{"name": "coin", "at": 0.3}],
              ambient=amb_for(6), effect=fx_for(6),
              transition="fade_black" if 6 in trans_shots else None,
              props=theme_props(6)),
        _shot(seg_bg(7), cam(1.08, 1.18, 0.46, 0.5),
              [_layer("front", 0.46, 0.84, emotion="happy")],
              [_line("锐喵", record_line, "happy")],
              ambient=amb_for(7), effect=fx_for(7),
              transition="fade_black" if 7 in trans_shots else None,
              props=[_prop("phone", 0.74, 0.74, 0.26, at=0.3)]),
        _shot(seg_bg(8), cam(1.1, 1.02, 0.5, 0.46),
              [_layer("front", 0.5, 0.82, emotion="shy",
                      actions=[_act("bow", 0.6), _act("sway", 1.8)])],
              [_line("锐喵", end_line, "shy")],
              ambient=amb_for(8), effect=fx_for(8),
              transition="fade_black" if 8 in trans_shots else None,
              props=theme_props(8), card="— 完 —"),
    ]
    return f"锐喵·{t[:14]}", shots


def build_project(theme, seed_text=""):
    a = (theme or "").strip()
    key = None
    for k in list(SCRIPTS) + list(SCRIPT_ALIASES):
        # 成集只认短主题精确命中; 长主题一律现编, 不被关键词劫走
        if k and k.lower() in a.lower() and len(a) <= len(k) + 3:
            key = SCRIPT_ALIASES.get(k, k)
            break
    if not key and a:
        # 任意主题现编 (2026-12-23): 不套预置换标题
        title, shots = _improvise(a, seed_text)
    elif not key:
        rng = random.Random(hashlib.sha256(
            f"{seed_text}|{a}|{time.time()}".encode()).hexdigest())
        title, shots = SCRIPTS[rng.choice(list(SCRIPTS))]
    else:
        title, shots = SCRIPTS[key]
    assets = ensure_assets()
    lib = library_assets()
    poses = {p: {"path": assets.get(p, "")} for p in POSE_CROPS}
    if lib["walk"]:
        poses["walk"] = {"path": lib["walk"]}
    project = {
        "version": 1, "kind": "motion-comic-project", "title": title,
        "width": 540, "height": 960, "fps": 24, "motion": False,
        "assets": {
            "characters": {"ruimiao": {
                "name": "锐喵",
                "poses": poses,
                # 表情差分图: 给路径则整层替换立绘; 空=符号层+动作
                "expressions": {e: {"path": lib["expressions"].get(e, "")}
                                for e in EMOTIONS},
            }},
            "backgrounds": dict(
                {"scene": {"path": scene_path() or ""}},
                **{k: {"path": v} for k, v in
                   lib["backgrounds"].items() if v}),
            "props": {k: {"path": v} for k, v in lib["props"].items()
                      if v},
        },
        "shots": json.loads(json.dumps(shots, ensure_ascii=False)),
        "notes": ("改 shots 里的 background/camera/layers/dialogue/sfx "
                  "后用 /动态漫 渲染 带回本文件即可重渲; layers.x/scale "
                  "为相对坐标, camera.from/to 为推拉起止。默认形态="
                  "立绘+镜头推拉+粒子道具转场视差+表情差分+配音字幕24fps (motion=false); "
                  "动作/呼吸眨眼口型/肢体切层/脸部叠加为可选开关, "
                  "project 或 layer 显式 motion=true 才开 (face_anim/"
                  "limb_rig 为子开关), 默认关不要改默认。"),
    }
    return project


def validate_project(p):
    if not isinstance(p, dict) or p.get("kind") not in (
            "motion-comic-project", "manju-project"):  # 旧工程兼容
        raise ValueError("not a motion comic project")
    shots = p.get("shots")
    if not isinstance(shots, list) or not (1 <= len(shots) <= 12):
        raise ValueError("shots 1-12")
    total_lines = 0
    for s in shots:
        if not isinstance(s, dict):
            raise ValueError("shot dict")
        for d in s.get("dialogue") or []:
            total_lines += 1
            if len(str(d.get("text") or "")) > 80:
                raise ValueError("line too long")
    if total_lines > 24:
        raise ValueError("too many lines")
    p["width"] = max(360, min(720, int(p.get("width") or 540))) // 2 * 2
    p["height"] = max(640, min(1280, int(p.get("height") or 960))) // 2 * 2
    p["fps"] = max(8, min(30, int(p.get("fps") or 24)))
    return p


# ---------------- 合成层: 背景/表情/字幕 ----------------
def _font(size):
    from PIL import ImageFont
    for fp in FONT_CANDIDATES:
        if os.path.isfile(fp):
            try:
                return ImageFont.truetype(fp, size)
            except Exception:
                pass
    return ImageFont.load_default()


def _gradient(w, h, top, bottom):
    from PIL import Image
    img = Image.new("RGB", (w, h))
    px = img.load()
    for y in range(h):
        t = y / max(1, h - 1)
        c = tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3))
        for x in range(0, w, 4):
            for dx in range(4):
                if x + dx < w:
                    px[x + dx, y] = c
    return img


def render_background(name, w, h, project):
    """程序化背景 (无素材依赖); scene=定妆场景图模糊垫底。"""
    from PIL import Image, ImageDraw, ImageFilter
    # 资产库真背景图优先 (classroom/street/riverside/bedroom 等),
    # 没有素材才走下面的程序化渐变兜底
    path = ((project.get("assets") or {}).get("backgrounds") or {}
            ).get(name, {}).get("path")
    if not path and name == "scene":
        path = scene_path()
    if path and os.path.isfile(path) \
            and not is_dashed_sheet(path):
        im = Image.open(path).convert("RGB")
        scale = max(w / im.width, h / im.height)
        im = im.resize((int(im.width * scale) + 1,
                        int(im.height * scale) + 1))
        x = (im.width - w) // 2
        y = (im.height - h) // 2
        return im.crop((x, y, x + w, y + h))
    if name == "scene":
        name = "classroom"
    palettes = {
        "classroom": ((214, 232, 244), (246, 238, 220)),
        "street": ((186, 220, 240), (238, 226, 200)),
        "sunset": ((250, 183, 140), (214, 130, 140)),
        "night": ((38, 48, 84), (74, 84, 120)),
        "plain": ((240, 236, 228), (228, 220, 206)),
    }
    top, bottom = palettes.get(name, palettes["plain"])
    img = _gradient(w, h, top, bottom)
    d = ImageDraw.Draw(img, "RGBA")
    horizon = int(h * 0.78)
    d.rectangle([0, horizon, w, h], fill=(196, 172, 140, 255)
                if name != "night" else (52, 58, 84, 255))
    if name in ("classroom", "street"):
        # 窗格/楼影: 简单几何, 给镜头推拉提供参照
        for i in range(3):
            x0 = int(w * (0.06 + i * 0.32))
            d.rounded_rectangle([x0, int(h * 0.08), x0 + int(w * 0.26),
                                 int(h * 0.52)], radius=10,
                                fill=(205, 228, 244, 110),
                                outline=(120, 130, 140, 160), width=4)
            d.line([x0 + int(w * 0.13), int(h * 0.08),
                    x0 + int(w * 0.13), int(h * 0.52)],
                   fill=(120, 130, 140, 140), width=3)
    if name == "sunset":
        d.ellipse([w * 0.62, h * 0.16, w * 0.62 + w * 0.24,
                   h * 0.16 + w * 0.24], fill=(255, 214, 150, 235))
    if name == "night":
        rng = random.Random(42)
        for _ in range(90):
            x, y = rng.uniform(0, w), rng.uniform(0, h * 0.6)
            r = rng.uniform(1, 2.6)
            d.ellipse([x - r, y - r, x + r, y + r],
                      fill=(255, 255, 230, 200))
        d.ellipse([w * 0.7, h * 0.08, w * 0.7 + w * 0.16,
                   h * 0.08 + w * 0.16], fill=(246, 240, 210, 240))
    return img.filter(ImageFilter.GaussianBlur(1.2))


def draw_emotion(d, emotion, cx, cy, s, t):
    """表情符号层 (矢量绘制, 非 emoji): 位置在人物头侧。"""
    bob = math.sin(t * 6) * s * 0.06
    cy += bob
    if emotion == "angry":
        for dx, dy in ((-1, -1), (1, -1), (-1, 1), (1, 1)):
            d.line([cx + dx * s * 0.12, cy + dy * s * 0.12,
                    cx + dx * s * 0.42, cy + dy * s * 0.42],
                   fill=(220, 60, 50, 255), width=max(3, int(s * 0.09)))
    elif emotion == "surprised":
        d.rounded_rectangle([cx - s * 0.09, cy - s * 0.45,
                             cx + s * 0.09, cy + s * 0.12], radius=6,
                            fill=(240, 160, 40, 255))
        d.ellipse([cx - s * 0.1, cy + s * 0.22, cx + s * 0.1,
                   cy + s * 0.42], fill=(240, 160, 40, 255))
    elif emotion in ("sad", "shy"):
        for i, dx in enumerate((-0.3, 0.05, 0.38)):
            y = cy + ((t * 60 + i * 22) % 44) - 22
            d.polygon([(cx + dx * s, y - s * 0.28),
                       (cx + dx * s - s * 0.14, y + s * 0.12),
                       (cx + dx * s + s * 0.14, y + s * 0.12)],
                      fill=(90, 170, 230, 235))
            d.ellipse([cx + dx * s - s * 0.14, y,
                       cx + dx * s + s * 0.14, y + s * 0.26],
                      fill=(90, 170, 230, 235))
    elif emotion == "thinking":
        f = _font(int(s * 0.85))
        d.text((cx, cy), "?", font=f, anchor="mm",
               fill=(90, 110, 200, 255), stroke_width=2,
               stroke_fill=(255, 255, 255, 220))
    elif emotion in ("happy", "love", "proud"):
        for i, dx in enumerate((-0.35, 0.0, 0.35)):
            y = cy - abs(math.sin(t * 4 + i)) * s * 0.25
            x = cx + dx * s
            r = s * 0.17
            col = (235, 90, 120, 240) if emotion == "love" \
                else (245, 180, 60, 240)
            d.ellipse([x - r, y - r * 0.7, x, y + r * 0.5], fill=col)
            d.ellipse([x, y - r * 0.7, x + r, y + r * 0.5], fill=col)
            d.polygon([(x - r * 0.92, y + r * 0.15),
                       (x + r * 0.92, y + r * 0.15),
                       (x, y + r * 1.25)], fill=col)


def draw_effect(canvas, effect, t, seed=0):
    """粒子特效层: petals/sparkles/hearts/stars/rain/snow/leaves/
    bubbles/confetti/fireflies/speedlines/dust。确定性伪随机。"""
    from PIL import ImageDraw
    if not effect:
        return
    w, h = canvas.size
    d = ImageDraw.Draw(canvas, "RGBA")
    rng = random.Random(1000 + seed)
    n = 26
    for i in range(n):
        bx, by = rng.uniform(0, 1), rng.uniform(0, 1)
        sp, ph = rng.uniform(0.5, 1.3), rng.uniform(0, 6.28)
        if effect == "petals":
            y = ((by + t * 0.07 * sp) % 1.05) * h
            x = bx * w + math.sin(t * 1.6 + ph) * 26
            r = 5 + sp * 5
            d.ellipse([x - r, y - r * 0.55, x + r, y + r * 0.55],
                      fill=(252, 205, 220, 190))
        elif effect == "sparkles":
            x, y = bx * w, by * h * 0.85
            a = int(90 + 130 * abs(math.sin(t * 2.2 * sp + ph)))
            r = 3 + sp * 4
            d.line([x - r * 2, y, x + r * 2, y],
                   fill=(255, 230, 160, a), width=2)
            d.line([x, y - r * 2, x, y + r * 2],
                   fill=(255, 230, 160, a), width=2)
            d.ellipse([x - r * 0.5, y - r * 0.5, x + r * 0.5,
                       y + r * 0.5], fill=(255, 244, 200, a))
        elif effect == "hearts":
            y = h * (0.92 - ((by + t * 0.09 * sp) % 0.75))
            x = w * (0.35 + bx * 0.6) + math.sin(t * 2 + ph) * 14
            r = 6 + sp * 7
            col = (240, 110, 145, 205)
            d.ellipse([x - r, y - r * 0.7, x, y + r * 0.5], fill=col)
            d.ellipse([x, y - r * 0.7, x + r, y + r * 0.5], fill=col)
            d.polygon([(x - r * 0.92, y + r * 0.15),
                       (x + r * 0.92, y + r * 0.15),
                       (x, y + r * 1.25)], fill=col)
        elif effect == "stars":
            x, y = bx * w, by * h * 0.6
            a = int(70 + 160 * abs(math.sin(t * 1.8 * sp + ph)))
            r = 2.5 + sp * 3.5
            d.polygon([(x, y - r * 2), (x + r * 0.5, y - r * 0.5),
                       (x + r * 2, y), (x + r * 0.5, y + r * 0.5),
                       (x, y + r * 2), (x - r * 0.5, y + r * 0.5),
                       (x - r * 2, y), (x - r * 0.5, y - r * 0.5)],
                      fill=(255, 240, 190, a))
        elif effect == "rain":
            y = ((by + t * 0.55 * sp) % 1.05) * h
            x = bx * w + y * 0.08
            d.line([x, y, x - 6, y + 26], fill=(170, 205, 240, 170),
                   width=2)
        elif effect == "snow":
            y = ((by + t * 0.05 * sp) % 1.05) * h
            x = bx * w + math.sin(t * 1.4 + ph) * 30
            r = 2.5 + sp * 3.5
            d.ellipse([x - r, y - r, x + r, y + r],
                      fill=(255, 255, 255, 215))
        elif effect == "leaves":
            y = ((by + t * 0.09 * sp) % 1.05) * h
            x = bx * w + math.sin(t * 2.0 + ph) * 42
            r = 6 + sp * 6
            col = (232, 150, 70, 205) if i % 2 else (120, 180, 90, 205)
            d.ellipse([x - r, y - r * 0.45, x + r, y + r * 0.45],
                      fill=col)
        elif effect == "bubbles":
            y = h * (1.02 - ((by + t * 0.11 * sp) % 1.05))
            x = bx * w + math.sin(t * 2.4 + ph) * 16
            r = 5 + sp * 11
            d.ellipse([x - r, y - r, x + r, y + r],
                      outline=(190, 230, 250, 200), width=2)
            d.ellipse([x - r * 0.45, y - r * 0.55, x - r * 0.1,
                       y - r * 0.2], fill=(255, 255, 255, 190))
        elif effect == "confetti":
            y = ((by + t * 0.16 * sp) % 1.05) * h
            x = bx * w + math.sin(t * 3 + ph) * 24
            cols = [(240, 100, 120), (90, 170, 240), (250, 200, 80),
                    (120, 210, 140)]
            col = cols[i % 4] + (220,)
            r = 4 + sp * 4
            a2 = t * 6 * sp + ph
            d.polygon([(x + r * math.cos(a2), y + r * math.sin(a2)),
                       (x + r * math.cos(a2 + 2.1),
                        y + r * math.sin(a2 + 2.1)),
                       (x + r * math.cos(a2 + 4.2),
                        y + r * math.sin(a2 + 4.2))], fill=col)
        elif effect == "fireflies":
            x = bx * w + math.sin(t * 0.9 * sp + ph) * 46
            y = h * (0.35 + by * 0.55) + math.cos(t * 1.2 * sp + ph) * 30
            a = int(40 + 190 * max(0.0, math.sin(t * 1.6 * sp + ph)))
            r = 3 + sp * 3
            d.ellipse([x - r * 2.2, y - r * 2.2, x + r * 2.2,
                       y + r * 2.2], fill=(220, 255, 150, a // 4))
            d.ellipse([x - r, y - r, x + r, y + r],
                      fill=(240, 255, 180, a))
        elif effect == "speedlines":
            y = by * h
            x = ((bx + t * 0.9 * sp) % 1.3 - 0.15) * w
            d.line([x, y, x + 90 + sp * 70, y],
                   fill=(255, 255, 255, 150), width=3)
        elif effect == "dust":
            x = bx * w + math.sin(t * 0.7 + ph) * 34
            y = by * h + math.cos(t * 0.5 * sp + ph) * 22
            r = 2 + sp * 4
            d.ellipse([x - r, y - r, x + r, y + r],
                      fill=(255, 240, 210, 110))


def _wrap(text, font, max_w, draw):
    lines, cur = [], ""
    for ch in text:
        # 标点不孤行: 宁可超宽一点也跟上一行
        if draw.textlength(cur + ch, font=font) > max_w and cur \
                and ch not in "，。！？、；：…—」』）":
            lines.append(cur)
            cur = ch
        else:
            cur += ch
    if cur:
        lines.append(cur)
    return lines[:3]


def draw_subtitle(img, speaker, text):
    from PIL import Image, ImageDraw
    w, h = img.size
    bar_h = int(h * 0.16)
    overlay = Image.new("RGBA", (w, bar_h), (18, 20, 28, 196))
    img.paste(overlay, (0, h - bar_h), overlay)
    d = ImageDraw.Draw(img)
    name_font = _font(max(17, int(w * 0.042)))
    body_font = _font(max(20, int(w * 0.052)))
    y = h - bar_h + int(bar_h * 0.12)
    if speaker:
        d.text((int(w * 0.06), y), speaker, font=name_font,
               fill=(255, 205, 120, 255))
        y += int(bar_h * 0.30)
    for line in _wrap(text, body_font, int(w * 0.88), d):
        d.text((int(w * 0.06), y), line, font=body_font,
               fill=(255, 255, 255, 255))
        y += int(w * 0.068)


# ---------------- 动作引擎: 模板/待机/口型/眨眼/飘动 ----------------
# 脸部锚点 (相对立绘宽高): eyes/mouth=(cx,cy,rx,ry) 逐个标定
# 中心+真实半宽半高 (含睫毛/唇边)。2026-12-23 放大逐张定位重标:
# 旧版只有中心+统一宽度且椭圆乘 0.68/0.72 缩小, 眼角睫毛嘴角
# 露在抹除椭圆外, 眨眼/口型时底图残留成双眼双嘴 (shy/walk 嘴
# 中心还偏位)。未标定的立绘不画脸。
FACE_ANCHORS = {
    "expr_happy": {
        "eyes": [(0.4751, 0.1791, 0.0473, 0.0160),
                 (0.6525, 0.1705, 0.0532, 0.0149)],
        "mouth": (0.5801, 0.2200, 0.0517, 0.0154)},
    "expr_thinking": {
        "eyes": [(0.3656, 0.1088, 0.0470, 0.0173),
                 (0.5457, 0.1391, 0.0537, 0.0161)],
        "mouth": (0.3814, 0.1654, 0.0147, 0.0061)},
    "expr_surprised": {
        "eyes": [(0.3380, 0.1392, 0.0668, 0.0204),
                 (0.5918, 0.1392, 0.0701, 0.0204)],
        "mouth": (0.4639, 0.1874, 0.0591, 0.0110)},
    "expr_proud": {
        "eyes": [(0.3545, 0.1320, 0.0452, 0.0114),
                 (0.5262, 0.1098, 0.0633, 0.0097)],
        "mouth": (0.4599, 0.1580, 0.0482, 0.0081)},
    "expr_shy": {
        "eyes": [(0.2967, 0.1743, 0.0697, 0.0106),
                 (0.5348, 0.1564, 0.0833, 0.0106)],
        "mouth": (0.4735, 0.2039, 0.0493, 0.0067)},
    "pose_walk": {
        "eyes": [(0.5793, 0.1133, 0.0352, 0.0171)],
        "mouth": (0.6284, 0.1640, 0.0261, 0.0124)},
}

# ---------------- 肢体分层 rig ----------------
# 每张立绘切 arm_l/arm_r/leg_l/leg_r 多边形图层, 绕肩/髋枢轴旋转;
# 腿层画在躯干(裙摆)之下, 臂层在上。只切轮廓外/裙下部分, 手在
# 身前(叉腰/捂脸/托腮)的立绘不切臂, 免得挖洞。坐标相对宽高,
# 网格叠图逐张标定 (2026-12-23)。
def _leg(x0, x1, y0=0.595):
    return [(x0, y0), (x1, y0), (x1, 1.0), (x0, 1.0)]


RIGS = {
    "expr_happy": {  # arm_l 为已举起的手臂, 挥手真摆臂
        "arm_l": ([(0.005, 0.01), (0.23, 0.01), (0.24, 0.09),
                   (0.315, 0.16), (0.40, 0.29), (0.31, 0.33),
                   (0.20, 0.23), (0.13, 0.15), (0.10, 0.08)],
                  (0.335, 0.29)),
        # arm_r 手在多边形外会断手漂浮, 不切
        "leg_l": (_leg(0.33, 0.56), (0.45, 0.60)),
        "leg_r": (_leg(0.57, 0.83), (0.685, 0.60)),
    },
    "expr_proud": {
        "leg_l": (_leg(0.27, 0.49), (0.38, 0.60)),
        "leg_r": (_leg(0.51, 0.75), (0.625, 0.60)),
    },
    "expr_shy": {
        "leg_l": (_leg(0.28, 0.50), (0.39, 0.60)),
        "leg_r": (_leg(0.51, 0.73), (0.615, 0.60)),
    },
    "expr_thinking": {
        "leg_l": (_leg(0.30, 0.51), (0.405, 0.60)),
        "leg_r": (_leg(0.52, 0.72), (0.615, 0.60)),
    },
    "expr_surprised": {
        "leg_l": (_leg(0.30, 0.51), (0.405, 0.60)),
        "leg_r": (_leg(0.52, 0.72), (0.615, 0.60)),
    },
    "pose_walk": {  # 远侧臂多边形会切到马甲, 不切臂
        "leg_l": ([(0.205, 0.615), (0.405, 0.615), (0.185, 0.875),
                   (0.03, 0.995), (0.0, 0.90), (0.095, 0.775)],
                  (0.32, 0.62)),
        "leg_r": ([(0.405, 0.615), (0.605, 0.615), (0.625, 0.80),
                   (0.79, 0.945), (0.965, 0.955), (0.71, 0.995),
                   (0.52, 0.84)], (0.50, 0.62)),
    },
}
_rig_cache = {}


def _clean_bg(sp):
    """边缘洪泛清掉没抠净的浅灰背景 (front 立绘灰底不透明, 切层
    会带出白块)。只清与边界连通的低饱和亮像素, 袖子白被描边
    围住不受影响。"""
    # 补素材自带透明横线 (front 立绘有几行整行透明, 画面上是
    # 横切缝): 上下都实心的透明像素用上一行颜色补
    try:
        import numpy as np
        from PIL import Image
        arr = np.array(sp)
        for _ in range(4):  # 缩放后横线摊成两行, 逐行补
            a = arr[:, :, 3]
            hole = (a < 170)
            hole[1:-1] &= (a[:-2] > 210) & (a[2:] > 120)
            hole[[0, -1]] = False
            if not hole.any():
                break
            arr[hole] = np.roll(arr, 1, axis=0)[hole]
            arr[hole, 3] = 255
        sp = Image.fromarray(arr, "RGBA").copy()
    except Exception:
        pass
    w, h = sp.size
    px = sp.load()
    seen = bytearray(w * h)
    stack = []
    for x in range(w):
        stack += [(x, 0), (x, h - 1)]
    for y in range(h):
        stack += [(0, y), (w - 1, y)]
    while stack:
        x, y = stack.pop()
        if x < 0 or y < 0 or x >= w or y >= h or seen[y * w + x]:
            continue
        seen[y * w + x] = 1
        r, g, b, a = px[x, y]
        if a < 40:
            pass  # 已透明, 继续扩散
        elif min(r, g, b) > 165 and max(r, g, b) - min(r, g, b) < 26:
            px[x, y] = (r, g, b, 0)
        else:
            continue
        stack += [(x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)]
    # 全图清品红残留 (被手臂/头围住的背景洪泛够不着, 去溢色后
    # 变成灰白碎片; 人物身上没有 min(r,b)-g>18 的颜色)
    px2 = sp.load()
    for yy in range(h):
        for xx in range(w):
            r, g, b, a = px2[xx, yy]
            if a and min(r, b) - g > 18:
                px2[xx, yy] = (r, g, b, 0)
    # alpha 腐蚀: 去掉素材自带的白色光晕边 (切层旋转时成白刃)
    from PIL import ImageFilter
    # 不做 alpha 腐蚀: 会把补好的透明横线又扩散成切缝
    sp.putalpha(sp.getchannel("A").filter(
        ImageFilter.GaussianBlur(0.6)))
    # 只留最大连通域 (人物本体), 清抠图残留的背景碎片岛
    try:
        import numpy as np
        from scipy import ndimage
        arr = np.array(sp)
        lab, n = ndimage.label(arr[:, :, 3] > 40)
        if n > 1:
            sizes = ndimage.sum_labels(np.ones_like(lab), lab,
                                       range(1, n + 1))
            keep = int(np.argmax(sizes)) + 1
            arr[lab != keep, 3] = 0
            from PIL import Image
            sp = Image.fromarray(arr, "RGBA")
    except Exception:
        pass
    return sp


def _rig_parts(sp, stem, flipped):
    """切分层 (缓存): 返回 (躯干层, [(名, 裁剪图, 枢轴, 偏移), ...])。
    flipped 时多边形镜像, 角度符号由调用方取反。"""
    key = (stem, sp.size, flipped)
    if key in _rig_cache:
        return _rig_cache[key]
    from PIL import Image, ImageDraw
    w, h = sp.size
    sp = _clean_bg(sp.copy())
    base = sp.copy()
    parts = []
    for name, (poly, pivot) in (RIGS.get(stem) or {}).items():
        if flipped:
            poly = [(1 - x, y) for x, y in poly]
            pivot = (1 - pivot[0], pivot[1])
        pts = [(x * w, y * h) for x, y in poly]
        mask = Image.new("L", (w, h), 0)
        ImageDraw.Draw(mask).polygon(pts, fill=255)
        part = sp.copy()
        # 掩码只羽化不腐蚀: 腐蚀会让 0 度合成也露切缝竖线
        from PIL import ImageFilter
        pmask = mask.filter(ImageFilter.GaussianBlur(0.8))
        part.putalpha(Image.composite(
            sp.getchannel("A"), Image.new("L", (w, h), 0), pmask))
        # 躯干层挖掉该肢体: 腿只挖裙摆以下 (裙摆盖住腿顶, 旋转
        # 不露洞; walk 提包区不挖), 臂整段挖 (在轮廓外)
        erase = mask.copy()
        ed = ImageDraw.Draw(erase)
        if name.startswith("leg"):
            hem = 0.63 if stem == "pose_walk" else 0.615
            ed.rectangle([0, 0, w, int(h * hem)], fill=0)
            if stem == "pose_walk" and name == "leg_l" and not flipped:
                ed.rectangle([0, 0, int(w * 0.20), int(h * 0.77)],
                             fill=0)
            if stem == "pose_walk" and name == "leg_l" and flipped:
                ed.rectangle([int(w * 0.80), 0, w, int(h * 0.77)],
                             fill=0)
        # 挖除掩码腐蚀几像素: 躯干层在切边下留重叠, 防露缝;
        # 肢体小幅摆动时重叠条藏在肢体后不显眼
        erase = erase.filter(ImageFilter.MinFilter(3))
        ba = base.getchannel("A")
        base.putalpha(Image.composite(
            Image.new("L", (w, h), 0), ba, erase))
        # 只留肢体主连通域: 多边形夹带的另一只鞋/书包/裙片等
        # 游离碎片去掉, 防旋转时碎片乱飘
        try:
            import numpy as np
            from scipy import ndimage
            arr = np.array(part)
            lab, n = ndimage.label(arr[:, :, 3] > 40)
            if n > 1:
                sizes = ndimage.sum_labels(np.ones_like(lab), lab,
                                           range(1, n + 1))
                keep = np.zeros(n + 1, bool)
                keep[int(np.argmax(sizes)) + 1] = True
                for i, sz in enumerate(sizes, 1):
                    if sz > 0.35 * sizes.max():
                        keep[i] = True
                arr[~keep[lab], 3] = 0
                part = Image.fromarray(arr, "RGBA")
        except Exception:
            pass
        bbox = part.getchannel("A").getbbox()
        if not bbox:
            continue
        pad = int(h * 0.06)
        bbox = (max(0, bbox[0] - pad), max(0, bbox[1] - pad),
                min(w, bbox[2] + pad), min(h, bbox[3] + pad))
        parts.append((name, part.crop(bbox),
                      (pivot[0] * w - bbox[0], pivot[1] * h - bbox[1]),
                      (bbox[0], bbox[1])))
    _rig_cache[key] = (base, parts)
    return base, parts


def limb_angles(layer, stem, t, shot_dur):
    """动作模板 -> 肢体角度(度, PIL rotate 正=CCW)。
    正面: arm_l 内收为正/外展上举为负, arm_r 相反; 腿外撇 leg_l
    负 leg_r 正。侧面 walk: 双腿绕髋前后摆, 远臂反相摆。"""
    ang = {"arm_l": 2.0 * math.sin(t * 2.1),
           "arm_r": -2.0 * math.sin(t * 2.1 + 0.4),
           "leg_l": 0.0, "leg_r": 0.0}
    side = stem == "pose_walk"
    for act in _action_list(layer):
        name = str(act["name"])
        at = float(act.get("at") or 0)
        dur = float(act.get("dur") or
                    {"walk": shot_dur, "run": shot_dur, "turn": 0.7,
                     "jump": 0.65, "bow": 1.2, "spin": 0.9,
                     "recoil": 0.6, "crouch": 1.4, "stretch": 1.2,
                     "peek": shot_dur}.get(
                         name, max(0.8, shot_dur - at)))
        lt = t - at
        if lt < 0 or lt > dur:
            continue
        p = lt / max(0.01, dur)
        amp = float(act.get("amp") or 1.0)
        env = math.sin(min(1.0, p * 1.15) * math.pi)  # 起落包络
        fade = min(1.0, lt / 0.25, max(0.0, (dur - lt) / 0.25))
        if name in ("walk", "run"):
            freq = 11.0 if name == "run" else 7.6
            sw = math.sin(lt * freq) * fade * amp
            if side:
                ang["leg_r"] += 17 * sw
                ang["leg_l"] -= 17 * sw
                ang["arm_r"] -= 14 * sw
            else:  # 正面原地踏步: 摆臂+迈腿
                ang["leg_l"] -= 8 * abs(sw)
                ang["leg_r"] += 8 * abs(math.cos(lt * freq)) * fade
                ang["arm_l"] -= 16 * sw
                ang["arm_r"] -= 16 * sw
        elif name == "wave":
            if stem == "expr_happy":  # 已举臂绕肩摆动
                ang["arm_l"] += 13 * math.sin(lt * 9) * fade * amp
            else:  # 垂臂外展上举再摆
                raise_ = math.sin(min(1.0, lt / 0.35) * math.pi / 2)
                ang["arm_r"] += raise_ * (116 + 18 * math.sin(lt * 9)) \
                    * fade * amp
                ang["arm_l"] -= 10 * env
        elif name == "dance":
            sw = math.sin(lt * 7) * fade * amp
            ang["arm_l"] += 25 * sw if stem == "expr_happy" \
                else -(58 + 38 * sw)
            ang["arm_r"] += 58 - 38 * sw
            ang["leg_l"] -= 9 * abs(sw)
            ang["leg_r"] += 9 * abs(math.cos(lt * 7)) * fade
        elif name == "clap":
            c = (38 + 12 * math.sin(lt * 10)) * fade * amp
            ang["arm_l"] += c
            ang["arm_r"] -= c
        elif name in ("jump", "bounce"):
            ang["arm_l"] += (12 if stem == "expr_happy" else -45) \
                * env * amp
            ang["arm_r"] += 45 * env * amp
            ang["leg_l"] -= 10 * env
            ang["leg_r"] += 10 * env
        elif name == "stretch":
            ang["arm_l"] += (10 if stem == "expr_happy" else -138) \
                * env * amp
            ang["arm_r"] += 138 * env * amp
            ang["leg_l"] -= 5 * env
            ang["leg_r"] += 5 * env
        elif name == "recoil":
            ang["arm_l"] += (18 if stem == "expr_happy" else -85) \
                * env * amp
            ang["arm_r"] += 85 * env * amp
            ang["leg_l"] -= 7 * env
            ang["leg_r"] += 7 * env
        elif name in ("spin", "turn"):
            ang["arm_l"] += (20 if stem == "expr_happy" else -72) * env
            ang["arm_r"] += 72 * env
            ang["leg_l"] -= 8 * env
            ang["leg_r"] += 8 * env
        elif name == "bow":
            ang["arm_l"] -= 16 * env
            ang["arm_r"] += 16 * env
        elif name == "crouch":
            ang["leg_l"] -= 11 * env
            ang["leg_r"] += 11 * env
            ang["arm_l"] += 14 * env
            ang["arm_r"] -= 14 * env
        elif name == "sway":
            ang["arm_l"] -= 9 * math.sin(lt * 2.2) * fade
            ang["arm_r"] -= 9 * math.sin(lt * 2.2) * fade
        elif name == "tiptoe":
            ang["arm_l"] -= 34 * fade
            ang["arm_r"] += 34 * fade
            ang["leg_l"] -= 6 * abs(math.sin(lt * 5.5)) * fade
            ang["leg_r"] += 6 * abs(math.cos(lt * 5.5)) * fade
        elif name in ("nod", "shake_head", "look_around", "peek",
                      "float"):
            ang["arm_l"] -= 6 * math.sin(lt * 3) * fade
            ang["arm_r"] += 6 * math.sin(lt * 3) * fade
    # 幅度收小防诡异: 整体 0.55 倍 + 硬上限 (切层整段旋转
    # 大角度必露切边/断肢感, 宁可动得含蓄)
    leg_cap = 7.0 if side else 4.5
    for k in ang:
        cap = leg_cap if k.startswith("leg") else 62.0
        if stem == "expr_happy" and k == "arm_l":
            cap = 10.0
        ang[k] = max(-cap, min(cap, ang[k] * 0.55))
    return ang


# rig 合成画布留白: 左右各 14% 宽/上 6% 高, 肢体摆出原轮廓
# 不被裁 (walk 脚在图边)。draw_face 按此变换锚点。
RIG_PAD = (0.14, 0.06, 1.28, 1.06)


def compose_rigged(sp, stem, flipped, angles):
    """按角度合成: 腿(躯干下) -> 躯干 -> 臂(躯干上)。无 rig 原样。"""
    if stem not in RIGS:
        return sp
    from PIL import Image
    base, parts = _rig_parts(sp, stem, flipped)
    w, h = sp.size
    ox, oy = int(w * RIG_PAD[0]), int(h * RIG_PAD[1])
    out = Image.new("RGBA", (int(w * RIG_PAD[2]), int(h * RIG_PAD[3])),
                    (0, 0, 0, 0))
    sign = -1 if flipped else 1
    # expr_happy 举臂在头后: 臂层画躯干下, 免得被头遮住的袖段
    # 旋转后盖到脸上
    behind = {("expr_happy", "arm_l")}
    for want_arm in (False, True):
        for name, part, pivot, off in parts:
            is_front = name.startswith("arm") and \
                (stem, name) not in behind
            if is_front != want_arm:
                continue
            a = angles.get(name, 0.0) * sign
            im = part.rotate(a, resample=Image.BILINEAR,
                             center=pivot) if abs(a) > 0.05 else part
            out.alpha_composite(im, (off[0] + ox, off[1] + oy))
        if not want_arm:
            out.alpha_composite(base, (ox, oy))
    return out



MOTION_ACTIONS = (
    "walk", "run", "wave", "nod", "shake_head", "turn", "jump",
    "bow", "spin", "bounce", "sway", "dance", "crouch", "stretch",
    "recoil", "peek", "float", "look_around", "tiptoe", "clap",
)


def _ease_io(p):
    p = max(0.0, min(1.0, p))
    return p * p * (3 - 2 * p)


def _action_list(layer):
    acts = list(layer.get("actions") or [])
    a = layer.get("action")
    if a:
        acts.insert(0, {"name": a} if isinstance(a, str) else dict(a))
    return [x for x in acts if isinstance(x, dict) and x.get("name")]


def motion_transform(layer, t, shot_dur, speaking=False):
    """一帧的身体变换: dx/dy 相对画布宽/高, sx/sy 缩放, rot 度,
    flip_now 是否本帧翻面, ground 阴影强度(离地越远越淡)。
    可选动作层: layer.motion 不为 true 直接返回恒等变换 (默认锁定
    加动作前形态, 旧工程 action/idle 字段忽略)。motion 开时
    idle 呼吸+说话律动+动作模板叠加。"""
    tr = {"dx": 0.0, "dy": 0.0, "sx": 1.0, "sy": 1.0, "rot": 0.0,
          "flip_now": False, "ground": 1.0, "x_override": None,
          "head_dx": 0.0}
    if not layer.get("motion"):
        return tr
    if layer.get("idle", True):
        br = math.sin(t * 2.1)               # 呼吸 ~0.33Hz
        tr["sy"] *= 1 + 0.009 * br
        tr["sx"] *= 1 + 0.004 * br
        tr["dy"] += -0.0018 * br
        tr["rot"] += 0.35 * math.sin(t * 0.9)  # 重心微晃
        tr["head_dx"] += 0.6 * math.sin(t * 1.3)
    if speaking:
        tr["dy"] += -0.0035 * abs(math.sin(t * 7.5))
        tr["rot"] += 0.5 * math.sin(t * 7.5)
    for act in _action_list(layer):
        name = str(act["name"])
        at = float(act.get("at") or 0)
        default_dur = {"walk": shot_dur, "run": shot_dur,
                       "turn": 0.7, "jump": 0.65, "bow": 1.2,
                       "spin": 0.9, "recoil": 0.6, "crouch": 1.4,
                       "stretch": 1.2, "peek": shot_dur}.get(
                           name, max(0.8, shot_dur - at))
        dur = float(act.get("dur") or default_dur)
        lt = t - at
        if lt < 0 or lt > dur:
            # walk/run 结束停在终点, 不弹回
            if name in ("walk", "run") and lt > dur \
                    and act.get("to_x") is not None:
                tr["x_override"] = float(act["to_x"])
            continue
        p = lt / max(0.01, dur)
        amp = float(act.get("amp") or 1.0)
        if name in ("walk", "run"):
            fast = name == "run"
            fx = float(act.get("from_x", layer.get("x") or 0.5))
            tx = float(act.get("to_x", fx))
            tr["x_override"] = fx + (tx - fx) * _ease_io(p) \
                if act.get("ease") else fx + (tx - fx) * p
            freq = 11.0 if fast else 7.6     # 步频 rad/s
            step = math.sin(lt * freq)
            tr["dy"] += -(0.016 if fast else 0.009) * abs(step) * amp
            tr["rot"] += (3.2 if fast else 2.0) * step * amp
            tr["sx"] *= 1 + 0.012 * math.cos(lt * freq * 2)
            tr["sy"] *= 1 - 0.012 * math.cos(lt * freq * 2)
            tr["head_dx"] += 2.2 * step
            if fast:
                tr["rot"] += 4.0 * (1 if tx >= fx else -1)
        elif name == "wave":
            tr["rot"] += 3.0 * math.sin(lt * 9) * amp
            tr["dy"] += -0.006 * abs(math.sin(lt * 4.5)) * amp
            tr["head_dx"] += 2.0 * math.sin(lt * 9)
        elif name == "nod":
            n = math.sin(min(1.0, p * 1.6) * math.pi * 2)
            tr["dy"] += 0.008 * max(0.0, n) * amp
            tr["sy"] *= 1 - 0.02 * max(0.0, n)
            tr["head_dx"] += 1.0 * n
        elif name == "shake_head":
            tr["dx"] += 0.008 * math.sin(lt * 14) * (1 - p) * amp
            tr["rot"] += 2.5 * math.sin(lt * 14) * (1 - p)
            tr["head_dx"] += 3.0 * math.sin(lt * 14) * (1 - p)
        elif name == "turn":
            c = math.cos(p * math.pi)
            tr["sx"] *= max(0.08, abs(c))
            tr["flip_now"] = c < 0
            tr["dy"] += -0.01 * math.sin(p * math.pi)
        elif name == "spin":
            c = math.cos(p * math.pi * 2)
            tr["sx"] *= max(0.08, abs(c))
            tr["flip_now"] = c < 0
            tr["dy"] += -0.02 * math.sin(p * math.pi)
            tr["ground"] *= 1 - 0.4 * math.sin(p * math.pi)
        elif name == "jump":
            h = math.sin(p * math.pi)
            tr["dy"] += -0.085 * h * amp
            sq = math.cos(p * math.pi * 2)
            tr["sy"] *= 1 + 0.05 * sq * (1 - h)
            tr["sx"] *= 1 - 0.03 * sq * (1 - h)
            tr["ground"] *= 1 - 0.55 * h
        elif name == "bow":
            b = math.sin(min(1.0, p * 1.25) * math.pi)
            tr["sy"] *= 1 - 0.06 * b * amp
            tr["dy"] += 0.012 * b
            tr["rot"] += 2.0 * b
        elif name == "bounce":
            tr["dy"] += -0.014 * abs(math.sin(lt * 6.5)) * amp
            tr["sy"] *= 1 + 0.02 * math.sin(lt * 13)
            tr["rot"] += 1.6 * math.sin(lt * 6.5)
        elif name == "sway":
            tr["dx"] += 0.012 * math.sin(lt * 2.2) * amp
            tr["rot"] += 2.2 * math.sin(lt * 2.2)
            tr["head_dx"] += 1.6 * math.sin(lt * 2.2 + 0.6)
        elif name == "dance":
            tr["dy"] += -0.016 * abs(math.sin(lt * 7)) * amp
            tr["dx"] += 0.014 * math.sin(lt * 3.5)
            tr["rot"] += 3.4 * math.sin(lt * 7)
            tr["sx"] *= 1 + 0.02 * math.cos(lt * 14)
            tr["head_dx"] += 2.4 * math.sin(lt * 7 + 0.8)
        elif name == "crouch":
            b = math.sin(min(1.0, p * 1.15) * math.pi)
            tr["sy"] *= 1 - 0.08 * b * amp
            tr["sx"] *= 1 + 0.05 * b
            tr["dy"] += 0.004 * b
        elif name == "stretch":
            b = math.sin(min(1.0, p * 1.2) * math.pi)
            tr["sy"] *= 1 + 0.07 * b * amp
            tr["sx"] *= 1 - 0.03 * b
            tr["dy"] += -0.012 * b
            tr["rot"] += 1.8 * math.sin(p * math.pi * 2) * b
        elif name == "recoil":
            b = math.sin(p * math.pi)
            tr["dx"] += -0.03 * b * amp
            tr["rot"] += -3.5 * b
            tr["sx"] *= 1 + 0.03 * b
            tr["sy"] *= 1 + 0.03 * b
        elif name == "peek":
            tr["dx"] += 0.02 * math.sin(lt * 1.8) * amp
            tr["rot"] += 3.0 * math.sin(lt * 1.8)
            tr["head_dx"] += 2.6 * math.sin(lt * 1.8)
        elif name == "float":
            tr["dy"] += -0.02 - 0.012 * math.sin(lt * 2.4) * amp
            tr["rot"] += 1.5 * math.sin(lt * 1.7)
            tr["ground"] *= 0.45
        elif name == "look_around":
            tr["head_dx"] += 4.0 * math.sin(lt * 2.6) * amp
            tr["dx"] += 0.006 * math.sin(lt * 2.6)
            tr["rot"] += 1.4 * math.sin(lt * 2.6)
        elif name == "tiptoe":
            tr["dy"] += -0.012 * abs(math.sin(lt * 5.5)) * amp
            tr["rot"] += 1.8 * math.sin(lt * 5.5)
            tr["sy"] *= 1.02
        elif name == "clap":
            tr["dy"] += -0.008 * abs(math.sin(lt * 10)) * amp
            tr["sx"] *= 1 + 0.025 * math.sin(lt * 20)
            tr["rot"] += 1.2 * math.sin(lt * 10)
    return tr


def warp_sway(im, t, head_dx=0.0, wind=1.0):
    """头发/裙摆飘动: 横向切片网格扭曲。偏移剖面: 头顶马尾区与
    裙摆区最大, 腰/腿近零 (脚钉地)。head_dx 头部附加偏移(像素)。"""
    from PIL import Image
    w, h = im.size
    rows = 14
    cols = 3
    mesh = []
    for r in range(rows):
        y0 = int(h * r / rows)
        y1 = int(h * (r + 1) / rows)
        fy = (r + 0.5) / rows
        # 剖面: 0-0.25 头发, 0.55-0.72 裙摆, 其余衰减
        prof = (math.exp(-((fy - 0.10) / 0.13) ** 2) * 1.0
                + math.exp(-((fy - 0.63) / 0.09) ** 2) * 0.85
                + math.exp(-((fy - 0.38) / 0.16) ** 2) * 0.25)
        off = (math.sin(t * 2.6 + fy * 5.0) * 1.8
               + math.sin(t * 4.1 + fy * 9.0) * 0.8) * prof * wind
        if fy < 0.30:
            off += head_dx * (1 - fy / 0.30)
        quad = []
        for c in range(cols):
            x0 = int(w * c / cols)
            x1 = int(w * (c + 1) / cols)
            # 边缘列偏移减半, 防轮廓撕裂
            k = 0.55 if c in (0, cols - 1) else 1.0
            quad.append(((x0, y0, x1, y1),
                         (x0 - off * k, y0, x0 - off * k, y1,
                          x1 - off * k, y1, x1 - off * k, y0)))
        mesh.extend(quad)
    return im.transform((w, h), Image.MESH, mesh, Image.BILINEAR)


def _skin_at(im, cx, cy, rx=20, ry=14):
    """眼/嘴周围一圈采样本地肤色取中位数 (贴合该处明暗/腮红过渡,
    避开透明/头发), 找不到用默认。远处采样曾采到过亮肤色,
    抹除块发白露矩形边。"""
    w, h = im.size
    pts = []
    for k in range(36):
        ang = k / 36 * 2 * math.pi
        for s in (1.35, 1.6, 1.9):
            x = int(min(w - 1, max(0, cx + math.cos(ang) * rx * s)))
            y = int(min(h - 1, max(0, cy + math.sin(ang) * ry * s)))
            r, g, b, a = im.getpixel((x, y))
            if a > 200 and r > 200 and 140 < g < 245 and 12 < r - b < 85:
                pts.append((r, g, b))
    if not pts:
        return (252, 227, 208)
    return tuple(sorted(p[i] for p in pts)[len(pts) // 2]
                 for i in range(3))


def _face_layer(im, cx, cy, rx, ry, skin):
    """拆分脸部图层: 按真实范围抠出椭圆(眼/嘴)成图层, 底图抹除
    区域比提取层再扩大一圈 (横 1.45x/纵 1.6x) 抹皮肤色空白羽化,
    眼角睫毛/嘴角不残留。叠回缩放图层不会双眼双嘴。"""
    from PIL import Image, ImageDraw, ImageFilter
    box = (int(cx - rx), int(cy - ry), int(cx + rx), int(cy + ry))
    layer = im.crop(box).copy()
    mask = Image.new("L", layer.size, 0)
    ImageDraw.Draw(mask).ellipse([0, 0, layer.width - 1,
                                  layer.height - 1], fill=255)
    mask = mask.filter(ImageFilter.GaussianBlur(1.2))
    layer.putalpha(mask)
    # 底图扩大抹除: 盖住睫毛尖/唇边/描线。填充不用平色 (和脸部
    # 渐变对不上露块边), 用抹除区上下边缘肤色做纵向渐变
    # (额头浅 -> 脸颊腮红), 羽化边融入。
    ex, ey = rx * 1.18 + 2, ry * 1.30 + 2
    ebox = (int(cx - ex), int(cy - ey), int(cx + ex), int(cy + ey))
    ew_, eh_ = ebox[2] - ebox[0], ebox[3] - ebox[1]

    def _row_skin(yy):
        pts = []
        for xx in range(max(0, ebox[0]), min(im.width, ebox[2]), 3):
            r, g, b, a = im.getpixel(
                (xx, min(im.height - 1, max(0, yy))))
            if a > 200 and r > 200 and 140 < g < 245 \
                    and 12 < r - b < 85:
                pts.append((r, g, b))
        if not pts:
            return skin
        return tuple(sorted(p[i] for p in pts)[len(pts) // 2]
                     for i in range(3))

    top_c = _row_skin(ebox[1] - 3)
    bot_c = _row_skin(ebox[3] + 3)
    blank = Image.new("RGBA", (ew_, eh_))
    bd = ImageDraw.Draw(blank)
    for yy in range(eh_):
        f = yy / max(1, eh_ - 1)
        col = tuple(int(top_c[i] + (bot_c[i] - top_c[i]) * f)
                    for i in range(3)) + (255,)
        bd.line([(0, yy), (ew_, yy)], fill=col)
    emask = Image.new("L", (ew_, eh_), 0)
    ImageDraw.Draw(emask).ellipse([0, 0, ew_ - 1, eh_ - 1], fill=255)
    emask = emask.filter(ImageFilter.GaussianBlur(
        max(1.2, min(ex, ey) * 0.16)))
    im.paste(blank, ebox[:2], emask)
    return layer, box


def draw_face(im, anchor, t, mouth_open, flip, seed=0, pad=None):
    """脸部拆分: 眼/嘴先从底图拆成图层、底图抹皮肤色空白, 再把
    图层按眨眼/口型纵向缩放叠回 (闭眼压扁+闭眼弧, 说话嘴张合),
    不双眼双嘴。画在立绘层上随变换一起动。"""
    from PIL import Image, ImageDraw
    if not anchor:
        return im
    w, h = im.size

    def _norm(feat, dw, dh):
        # 兼容旧锚点 (cx,cy)+统一宽; 新锚点 (cx,cy,rx,ry)
        if len(feat) >= 4:
            return feat[0], feat[1], feat[2], feat[3]
        return feat[0], feat[1], dw, dh

    eyes = [_norm(e, anchor.get("eye_w", 0.055), 0.014)
            for e in anchor["eyes"]]
    mouth_f = _norm(anchor["mouth"],
                    anchor.get("mouth_w", 0.045), 0.011)
    if pad:  # rig 留白画布: 中心/半径换算到留白后坐标
        px, py, pw, ph = pad
        eyes = [((px + x) / pw, (py + y) / ph, rx / pw, ry / ph)
                for x, y, rx, ry in eyes]
        mouth_f = ((px + mouth_f[0]) / pw, (py + mouth_f[1]) / ph,
                   mouth_f[2] / pw, mouth_f[3] / ph)
    mx = (lambda x: 1 - x) if flip else (lambda x: x)
    # 眨眼系数: 每 ~3.4s 闭 0.13s
    ph = (t + seed * 1.37) % 3.4
    blink = math.sin(ph / 0.13 * math.pi) if ph < 0.13 else 0.0
    eye_sy = 1.0 - 0.78 * blink
    for exr, eyr, erxr, eryr in eyes:
        ex, ey = mx(exr) * w, eyr * h
        ew = max(4, w * erxr)
        eh = max(4, h * eryr)
        skin = _skin_at(im, ex, ey, ew, eh)
        layer, box = _face_layer(im, ex, ey, ew, eh, skin)
        if eye_sy < 0.98:
            nh = max(2, int(layer.height * eye_sy))
            layer = layer.resize((layer.width, nh), Image.BILINEAR)
            im.alpha_composite(layer, (box[0],
                                       int(ey - nh / 2)))
            d = ImageDraw.Draw(im, "RGBA")
            d.arc([ex - ew * 0.85, ey - eh * 0.45,
                   ex + ew * 0.85, ey + eh * 0.85], 15, 165,
                  fill=(70, 45, 35, int(255 * blink)),
                  width=max(2, int(w * 0.008)))
        else:
            im.alpha_composite(layer, box[:2])
    # 嘴图层: 说话按波形张合, 不说话收成小嘴 (原表情嘴不残留)
    mxr, myr, mrxr, mryr = mouth_f
    cx, my = mx(mxr) * w, myr * h
    mw = max(3, w * mrxr)
    mh = max(3, h * mryr)
    skin = _skin_at(im, cx, my, mw, mh)
    layer, box = _face_layer(im, cx, my, mw, mh, skin)
    sy = 0.78 + 0.38 * max(0.0, min(1.0, mouth_open))
    nh = max(2, int(layer.height * sy))
    layer = layer.resize((layer.width, nh), Image.BILINEAR)
    im.alpha_composite(layer, (box[0], int(my - nh / 2)))
    return im


def audio_envelope(wav_path, fps=24):
    """配音 RMS 包络 (每帧一值 0..1), 口型跟读; 失败返回 []。"""
    try:
        import array, wave
        with wave.open(wav_path, "rb") as wf:
            n, ch, sw, fr = (wf.getnframes(), wf.getnchannels(),
                             wf.getsampwidth(), wf.getframerate())
            raw = wf.readframes(n)
        if sw != 2 or not raw:
            return []
        a = array.array("h")
        a.frombytes(raw[:len(raw) // 2 * 2])
        if ch > 1:
            a = a[::ch]
        step = max(1, int(fr / fps))
        env = []
        for i in range(0, len(a), step):
            seg = a[i:i + step]
            rms = math.sqrt(sum(v * v for v in seg) / max(1, len(seg)))
            env.append(min(1.0, rms / 9000.0))
        # 平滑防抖
        return [sum(env[max(0, i - 1):i + 2]) /
                len(env[max(0, i - 1):i + 2]) for i in range(len(env))]
    except Exception:
        return []


# ---------------- 配音/音效对齐 ----------------
def _ffmpeg(args, timeout=300, stdin_data=None):
    r = subprocess.run(["ffmpeg", "-y", "-v", "error"] + args,
                       input=stdin_data, capture_output=True,
                       timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError("ffmpeg: " +
                           r.stderr.decode("utf-8", "ignore")[-300:])
    return r


def _probe_dur(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                        "format=duration", "-of", "csv=p=0", path],
                       capture_output=True, text=True, timeout=30)
    try:
        return float(r.stdout.strip())
    except Exception:
        return 0.0


def _tts_line(text, pitch, work, idx):
    """返回 (wav_path, dur) 或 (None, 估时)。"""
    tts = os.environ.get("LIGHT_TTS_CMD") or os.environ.get("TTS_CMD") or "tts"
    voice = os.environ.get("LIGHT_TTS_VOICE") or \
        os.environ.get("TTS_VOICE") or ""  # 私有配置填声线 ID
    est = max(1.2, len(text) * 0.21)
    if not os.path.isfile(tts):
        return None, est
    raw = os.path.join(work, f"line_{idx}.mp3")
    try:
        r = subprocess.run([tts, "speak", "--voice", voice,
                            "--language", "zh", "--text-stdin",
                            "--output", raw], input=text,
                           capture_output=True, text=True, timeout=180)
    except Exception:
        return None, est
    if r.returncode != 0 or not os.path.isfile(raw) \
            or os.path.getsize(raw) < 1024:
        return None, est
    wav = os.path.join(work, f"line_{idx}.wav")
    if abs(pitch - 1.0) > 0.01:
        _ffmpeg(["-i", raw, "-af",
                 f"asetrate=44100*{pitch},aresample=44100,"
                 f"atempo={1 / pitch:.3f}", "-ar", "44100", wav],
                timeout=120)
    else:
        _ffmpeg(["-i", raw, "-ar", "44100", wav], timeout=120)
    return wav, max(0.6, _probe_dur(wav))


def _silence(work, name, dur):
    path = os.path.join(work, name)
    _ffmpeg(["-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
             "-t", f"{dur:.3f}", path], timeout=60)
    return path


def render_project(project, work):
    sys.path.insert(0, os.path.join(BASE, "core"))
    """渲染工程 -> (mp4_path, duration, has_tts, script_text)。"""
    from PIL import Image, ImageDraw
    os.makedirs(work, exist_ok=True)
    W, H, FPS = project["width"], project["height"], project["fps"]
    # 默认刚写完版场景层全开; motion 显式 true 才叠动作层
    motion_on = bool(project.get("motion"))
    assets = ensure_assets()
    char_assets = ((project.get("assets") or {}).get("characters")
                   or {})
    # 旧工程内嵌的虚线三视图素材一律剔除, 落到干净差分/程序化背景
    for _char in char_assets.values():
        if isinstance(_char, dict):
            for _sec in ("poses", "expressions"):
                for _v in (_char.get(_sec) or {}).values():
                    if isinstance(_v, dict) and is_dashed_sheet(
                            _v.get("path")):
                        _v["path"] = ""
    for _sec in ("backgrounds", "props"):
        for _v in ((project.get("assets") or {}).get(_sec)
                   or {}).values():
            if isinstance(_v, dict) and is_dashed_sheet(_v.get("path")):
                _v["path"] = ""
    # 已有透明立绘组 (cp_<id>_<表情>.png) 优先于临时白底卡片,
    # 别把之前做好的无背景版退回纯白背景卡片
    for _cid, _char in list(char_assets.items()):
        _lib = _library_character(_cid)
        if _lib and isinstance(_char, dict):
            _char = dict(_char)
            _exprs = dict(_char.get("expressions") or {})
            _exprs.update(_lib["expressions"])
            _char["expressions"] = _exprs
            _poses = dict(_char.get("poses") or {})
            _poses["front"] = {"path": _lib["front"]}
            _char["poses"] = _poses
            char_assets[_cid] = _char

    # 1) 配音先行: 每句实测时长决定分镜时长与字幕窗
    timeline = []   # (shot, [(line, start_in_shot, dur)], shot_dur)
    has_tts = False
    line_idx = 0
    audio_parts = []  # (wav, global_start)
    cursor = 0.0
    for shot in project["shots"]:
        t = 0.35
        entries = []
        for d in shot.get("dialogue") or []:
            wav, dur = _tts_line(str(d.get("text") or ""),
                                 float(d.get("pitch") or 1.0),
                                 work, line_idx)
            line_idx += 1
            env = []
            if wav:
                has_tts = True
                audio_parts.append((wav, cursor + t))
                env = audio_envelope(wav, project["fps"])
            entries.append((d, t, dur, env))
            t += dur + 0.3
        shot_dur = max(float(shot.get("min_duration") or 2.2), t + 0.25)
        timeline.append((shot, entries, shot_dur, cursor))
        cursor += shot_dur
    total = cursor

    # 2) 音轨: 配音 + 音效 + 环境音垫底, adelay 对齐混音
    inputs, filters, labels = [], [], []
    for i, (wav, start) in enumerate(audio_parts):
        inputs += ["-i", wav]
        filters.append(f"[{i}:a]adelay={int(start * 1000)}:all=1[a{i}]")
        labels.append(f"[a{i}]")
    nxt = len(audio_parts)
    try:
        import sfx as _sfx
    except Exception:
        _sfx = None
    if _sfx:
        for shot, _e, _d, shot_start in timeline:
            for ev in shot.get("sfx") or []:
                name = str(ev.get("name") or "")
                key = name if name in _sfx.SFX else None
                if not key:
                    key, _ = _sfx.parse("sfx", name, random.Random(1))
                if not key:
                    continue
                path, _sec = _sfx.render_audio(
                    "sfx", key, 0, f"motion_comic|{key}|{shot_start}", work)
                inputs += ["-i", path]
                at = shot_start + float(ev.get("at") or 0)
                filters.append(
                    f"[{nxt}:a]aresample=44100,volume=0.7,"
                    f"adelay={int(at * 1000)}:all=1[a{nxt}]")
                labels.append(f"[a{nxt}]")
                nxt += 1
            amb = shot.get("ambient")
            if amb:
                key = amb if amb in _sfx.AMBIENT else None
                if key:
                    path, _sec = _sfx.render_audio(
                        "ambient", key, max(10, int(_d) + 2),
                        f"motion_comic|amb|{key}|{shot_start}", work)
                    inputs += ["-i", path]
                    filters.append(
                        f"[{nxt}:a]aresample=44100,volume=0.10,"
                        f"atrim=0:{_d:.2f},"
                        f"adelay={int(shot_start * 1000)}:all=1[a{nxt}]")
                    labels.append(f"[a{nxt}]")
                    nxt += 1
    audio_path = os.path.join(work, "audio.wav")
    if labels:
        fc = ";".join(filters) + ";" + "".join(labels) + \
            f"amix=inputs={len(labels)}:duration=longest:normalize=0," \
            f"apad=whole_dur={total:.2f},atrim=0:{total:.2f}," \
            "loudnorm=I=-14:TP=-1.5[out]"
        _ffmpeg(inputs + ["-filter_complex", fc, "-map", "[out]",
                          "-ar", "44100", audio_path], timeout=300)
    else:
        _silence(work, "audio.wav", total)

    # 3) 逐帧合成 -> 管道 ffmpeg
    sprite_cache = {}

    def sprite(layer, emotion, canvas_h):
        """返回 (图, 是否用了表情差分图)。"""
        char = char_assets.get(layer.get("character") or "ruimiao") or {}
        path, used_expr = "", False
        expr = (char.get("expressions") or {}).get(emotion) or {}
        # walk 等动作姿势优先于表情差分 (走路镜别被 happy 立绘顶掉)
        if layer.get("pose") in ("walk", "side", "back"):
            pose = layer["pose"]
            path = ((char.get("poses") or {}).get(pose) or {}).get("path") \
                or assets.get(pose) or ""
        if not path and expr.get("path") \
                and os.path.isfile(expr["path"]):
            path, used_expr = expr["path"], True
        if not path:
            pose = layer.get("pose") or "front"
            path = ((char.get("poses") or {}).get(pose) or {}).get("path") \
                or assets.get(pose) or assets.get("front") or ""
        if not path or not os.path.isfile(path) \
                or is_dashed_sheet(path):
            return None, False, None, ""
        target_h = int(canvas_h * float(layer.get("scale") or 0.86))
        key = (path, target_h, bool(layer.get("flip")))
        if key not in sprite_cache:
            im = _transparent_sprite(Image.open(path))
            im = im.resize((max(1, int(im.width * target_h / im.height)),
                            target_h), Image.LANCZOS)
            if layer.get("flip"):
                im = im.transpose(Image.FLIP_LEFT_RIGHT)
            sprite_cache[key] = im
        stem = os.path.splitext(os.path.basename(path))[0]
        return sprite_cache[key], used_expr, FACE_ANCHORS.get(stem), stem

    prop_assets = ((project.get("assets") or {}).get("props") or {})

    def prop_sprite(prop, canvas_h, t):
        path = (prop_assets.get(prop.get("name") or "") or {}).get("path") \
            or prop.get("path") or ""
        if not path or not os.path.isfile(path):
            return None
        scale = float(prop.get("scale") or 0.22)
        if prop.get("anim") == "pulse":  # 道具浮动属场景层默认开
            scale *= 1 + 0.05 * math.sin(t * 5)
        target_h = max(8, int(canvas_h * scale))
        key = (path, target_h, bool(prop.get("flip")))
        if key not in sprite_cache:
            im = Image.open(path).convert("RGBA")
            im = im.resize((max(1, int(im.width * target_h / im.height)),
                            target_h), Image.LANCZOS)
            if prop.get("flip"):
                im = im.transpose(Image.FLIP_LEFT_RIGHT)
            sprite_cache[key] = im
        return sprite_cache[key]

    out_path = os.path.join(work, "motion_comic.mp4")
    proc = subprocess.Popen(
        ["ffmpeg", "-y", "-v", "error", "-f", "rawvideo",
         "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS),
         "-i", "-", "-i", audio_path,
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
         "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
         "-shortest", "-movflags", "+faststart", out_path],
        stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        for shot_idx, (shot, entries, shot_dur, _start) in \
                enumerate(timeline):
            # 画布放大 1.35x 供镜头裁切推拉; 视差三层: 远景(放大
            # 微糊慢移)/人物道具(按 depth)/前景地面带(快移)
            cw, ch = int(W * 1.35), int(H * 1.35)
            from PIL import ImageFilter as _IF
            bg_big = render_background(
                shot.get("background") or "plain",
                cw + 110, ch + 56, project)
            bg_far = bg_big.filter(_IF.GaussianBlur(1.6))  # 视差远景默认开
            _fg_h = int(ch * 0.34)
            fg_strip = bg_big.crop(
                (0, bg_big.height - _fg_h, bg_big.width,
                 bg_big.height)).resize(
                     (int(cw * 1.22), _fg_h)).filter(
                         _IF.GaussianBlur(2.2)).convert("RGBA")
            _grad = Image.new("L", (1, _fg_h))
            for _gy in range(_fg_h):
                _grad.putpixel((0, _gy),
                               int(215 * min(1.0, _gy / (_fg_h * 0.45))))
            fg_strip.putalpha(_grad.resize(fg_strip.size))
            cam = shot.get("camera") or {}
            cam_from = cam.get("from") or {"scale": 1.0, "x": 0.5, "y": 0.5}
            cam_to = cam.get("to") or cam_from
            frames = max(1, int(round(shot_dur * FPS)))
            for fi in range(frames):
                t = fi / FPS
                prog = fi / max(1, frames - 1)
                ease = prog * prog * (3 - 2 * prog)
                cam_dx = (float(cam_to.get("x") or 0.5)
                          - float(cam_from.get("x") or 0.5))
                par = ease * cam_dx * cw  # 视差默认开, 不随动作层关
                canvas = Image.new("RGB", (cw, ch))
                canvas.paste(bg_far, (-55 - int(par * 0.18), -28))
                # 当前台词决定说话者情绪/动作与字幕
                cur = None
                for d, ds, dd, env in entries:
                    if ds <= t < ds + dd + 0.3:
                        cur = (d, ds, dd, env)
                        break
                for layer in shot.get("layers") or []:
                    emotion = layer.get("emotion") or "neutral"
                    speaking = bool(cur) and \
                        cur[0].get("speaker") in ("锐喵", layer.get("name"))
                    if cur and (speaking or len(shot.get("layers") or []) == 1):
                        emotion = cur[0].get("emotion") or emotion
                    sp, used_expr, anchor, stem = sprite(layer, emotion, ch)
                    if sp is None:
                        continue
                    layer_motion = motion_on or bool(layer.get("motion"))
                    # 入场: 默认 fade/slide/none; hop/spin/drop 为
                    # 动作层入场, motion 关时降级 fade 不翻车
                    enter = layer.get("enter") or "fade"
                    if not layer_motion and enter in (
                            "hop_in", "spin_in", "drop_in"):
                        enter = "fade"
                    ep = min(1.0, t / 0.55)
                    alpha, edx, edy, erot = 1.0, 0.0, 0.0, 0.0
                    if enter == "fade":
                        alpha = ep
                    elif enter == "slide_left":
                        edx = (1 - _ease_io(ep)) * -0.35
                    elif enter == "slide_right":
                        edx = (1 - _ease_io(ep)) * 0.35
                    elif enter == "hop_in":
                        edx = (1 - _ease_io(ep)) * -0.30
                        edy = -0.05 * abs(math.sin(ep * math.pi * 2)) \
                            * (1 - ep)
                    elif enter == "spin_in":
                        erot = (1 - _ease_io(ep)) * 14
                        alpha = min(1.0, ep * 2)
                    elif enter == "drop_in":
                        edy = -(1 - _ease_io(ep)) ** 2 * 0.45
                    # 动作模板+待机: 默认关 (motion_transform 恒等)
                    tr = motion_transform(
                        dict(layer, motion=layer_motion),
                        t, shot_dur, speaking)
                    if layer_motion and emotion == "angry":
                        tr["dx"] += 0.004 * math.sin(t * 40)
                    if layer_motion and emotion in (
                            "thinking", "shy", "sad"):
                        tr["rot"] += {"thinking": 2.5, "shy": -2.0,
                                      "sad": 1.5}[emotion] * \
                            math.sin(min(1.0, t) * math.pi / 2)
                    depth = float(layer.get("depth", 0.5))
                    par_x = -par * (0.10 + depth * 0.22)
                    base_x = tr["x_override"]
                    if base_x is None:
                        base_x = float(layer.get("x") or 0.5)
                    # 肢体分层摆动 + 脸画在立绘层 (变换前, 防错位)
                    mouth = 0.0
                    if speaking and cur:
                        _d, _ds, _dd, _env = cur
                        _fi = int((t - _ds) * FPS)
                        if 0 <= _fi < len(_env):
                            mouth = _env[_fi]
                        elif t - _ds < _dd:
                            mouth = 0.35 + 0.3 * abs(
                                math.sin(t * 11))
                    # 默认锁定: 静态脸+静态立绘+表情差分。肢体切层/
                    # 脸部叠加是 motion 子开关, 默认关 (脸涂不干净/
                    # 腿乱切的教训), motion+对应开关都 true 才开。
                    if layer_motion and layer.get("limb_rig"):
                        layer_im = compose_rigged(
                            sp, stem, bool(layer.get("flip")),
                            limb_angles(layer, stem, t, shot_dur))
                    else:
                        layer_im = sp
                    if layer_motion and layer.get("face_anim") \
                            and anchor:
                        layer_im = draw_face(
                            layer_im.copy(), anchor, t + _start,
                            mouth, bool(layer.get("flip")),
                            seed=shot_idx,
                            pad=RIG_PAD if (layer_motion and layer.get("limb_rig") and stem in RIGS) else None)
                    # 缩放/翻面/飘动 (脚底锚定)
                    if tr["flip_now"]:
                        layer_im = layer_im.transpose(
                            Image.FLIP_LEFT_RIGHT)
                    # 等比: 按 rig 留白后实际尺寸缩放, 不能按原图
                    # sp 尺寸压回 (留白 1.28x 宽会被横向挤窄拉伸)
                    nw = max(8, int(layer_im.width * tr["sx"]))
                    nh = max(8, int(layer_im.height * tr["sy"]))
                    if (nw, nh) != layer_im.size:
                        layer_im = layer_im.resize((nw, nh),
                                                   Image.BILINEAR)
                    if layer_motion and layer.get("idle", True):
                        layer_im = warp_sway(
                            layer_im, t,
                            head_dx=tr["head_dx"] * (nw / 300.0))
                    rot = tr["rot"] + erot
                    if abs(rot) > 0.05:
                        layer_im = layer_im.rotate(
                            rot, resample=Image.BILINEAR, expand=False)
                    if alpha < 1.0:
                        layer_im = layer_im.copy()
                        layer_im.putalpha(
                            layer_im.getchannel("A").point(
                                lambda v: int(v * alpha)))
                    x = int(cw * (base_x + tr["dx"] + edx)
                            - layer_im.width / 2 + par_x)
                    ground_y = ch - int(ch * 0.02)
                    y = int(ground_y - layer_im.height
                            + ch * (tr["dy"] + edy))
                    # 地面影子 (跳跃/漂浮时变淡变小)
                    sh = ImageDraw.Draw(canvas, "RGBA")
                    sw2 = layer_im.width * 0.42 * (0.7 + 0.3
                                                   * tr["ground"])
                    sh.ellipse([x + layer_im.width / 2 - sw2,
                                ground_y - 12,
                                x + layer_im.width / 2 + sw2,
                                ground_y + 12],
                               fill=(30, 26, 34,
                                     int(95 * tr["ground"] * alpha)))
                    canvas.paste(layer_im, (x, y), layer_im)
                    if emotion != "neutral" and \
                            layer.get("pose") not in ("walk", "side",
                                                      "back") and \
                            (not used_expr or emotion == "love"):
                        d = ImageDraw.Draw(canvas, "RGBA")
                        draw_emotion(d, emotion,
                                     x + layer_im.width * 0.82,
                                     y + layer_im.height * 0.13,
                                     max(44, layer_im.width * 0.34), t)
                # 道具层 (小猫/手机/小鱼干等, 入场淡入+轻浮动)
                for prop in shot.get("props") or []:
                    at = float(prop.get("at") or 0)
                    if t < at:
                        continue
                    pim = prop_sprite(prop, ch, t)
                    if pim is None:
                        continue
                    pa = min(1.0, (t - at) / 0.35)
                    if pa < 1.0:
                        pim = pim.copy()
                        pim.putalpha(pim.getchannel("A").point(
                            lambda v: int(v * pa)))
                    bob = int(math.sin(t * 3.2 + at * 7) * 5) \
                        if prop.get("anim") == "bob" else 0
                    px = int(cw * float(prop.get("x") or 0.72)
                             - pim.width / 2
                             - par * (0.10 + float(
                                 prop.get("depth", 0.7)) * 0.22))
                    py = int(ch * float(prop.get("y") or 0.86)
                             - pim.height / 2) + bob
                    canvas.paste(pim, (px, py), pim)
                if True:  # 前景视差带属场景层, 默认贴
                    canvas.paste(fg_strip,
                                 (int(-cw * 0.11 - par * 0.55),
                                  ch - fg_strip.height), fg_strip)
                draw_effect(canvas, shot.get("effect"), t, shot_idx)
                # 镜头裁切窗插值 (推拉/摇移)
                scale = float(cam_from.get("scale") or 1.0) + (
                    float(cam_to.get("scale") or 1.0)
                    - float(cam_from.get("scale") or 1.0)) * ease
                cx = float(cam_from.get("x") or 0.5) + (
                    float(cam_to.get("x") or 0.5)
                    - float(cam_from.get("x") or 0.5)) * ease
                cy = float(cam_from.get("y") or 0.5) + (
                    float(cam_to.get("y") or 0.5)
                    - float(cam_from.get("y") or 0.5)) * ease
                win_w = min(cw, int(W * 1.35 / max(0.6, scale)))
                win_h = int(win_w * H / W)
                if win_h > ch:
                    win_h = ch
                    win_w = int(win_h * W / H)
                shake = float(cam.get("shake") or 0)  # 镜头震动默认开
                shx = int(shake * cw * 0.01 * math.sin(t * 47)) \
                    if shake else 0
                shy = int(shake * ch * 0.008 * math.cos(t * 39)) \
                    if shake else 0
                x0 = max(0, min(cw - win_w,
                                int(cw * cx - win_w / 2) + shx))
                y0 = max(0, min(ch - win_h,
                                int(ch * cy - win_h / 2) + shy))
                frame = canvas.crop((x0, y0, x0 + win_w, y0 + win_h))
                frame = frame.resize((W, H), Image.BILINEAR)
                # 标题卡 (首镜前 1.2s)
                if _start == 0 and t < 1.2:
                    d = ImageDraw.Draw(frame, "RGBA")
                    title = str(project.get("title") or "动态漫")
                    tf = _font(max(26, int(W * 0.07)))
                    tw = d.textlength(title, font=tf)
                    d.rounded_rectangle(
                        [(W - tw) / 2 - 18, H * 0.06,
                         (W + tw) / 2 + 18, H * 0.06 + W * 0.13],
                        radius=14, fill=(20, 22, 30, 170))
                    d.text((W / 2, H * 0.06 + W * 0.065), title,
                           font=tf, anchor="mm", fill=(255, 255, 255, 255))
                if cur:
                    draw_subtitle(frame, cur[0].get("speaker") or "",
                                  str(cur[0].get("text") or ""))
                # 结尾卡 (最后一镜后半段浮现)
                if shot.get("card") and t > shot_dur - 1.4:
                    d = ImageDraw.Draw(frame, "RGBA")
                    a = int(255 * min(1.0, (t - (shot_dur - 1.4)) / 0.6))
                    cf = _font(max(24, int(W * 0.062)))
                    d.text((W / 2, H * 0.3), str(shot["card"]), font=cf,
                           anchor="mm", fill=(255, 255, 255, a),
                           stroke_width=2,
                           stroke_fill=(30, 26, 40, a))
                # 转场: 本镜开头从黑/白淡入, 末镜结尾淡出到黑
                trans = shot.get("transition")
                if trans and t < 0.45:
                    col = (255, 255, 255) if trans == "fade_white" \
                        else (8, 8, 14)
                    a = int(255 * (1 - t / 0.45))
                    ov = Image.new("RGBA", (W, H), col + (a,))
                    frame.paste(ov, (0, 0), ov)
                if shot_idx == len(timeline) - 1 and \
                        t > shot_dur - 0.7:
                    a = int(255 * (t - (shot_dur - 0.7)) / 0.7)
                    ov = Image.new("RGBA", (W, H), (8, 8, 14, a))
                    frame.paste(ov, (0, 0), ov)
                proc.stdin.write(frame.tobytes())
        proc.stdin.close()
        err = proc.stderr.read().decode("utf-8", "ignore")
        proc.wait(timeout=300)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
        raise
    if proc.returncode != 0 or not os.path.isfile(out_path):
        raise RuntimeError("encode fail: " + err[-300:])
    script_text = "\n".join(
        f"{d.get('speaker')}：{d.get('text')}"
        for shot in project["shots"] for d in shot.get("dialogue") or [])
    return out_path, total, has_tts, script_text


# ---------------- 异步队列与投递 ----------------
def enqueue(ctx, payload):
    lang, T = lang_of(ctx), TEXTS[lang_of(ctx)]
    uid = str(ctx.get("uid") or ctx.get("raw_id") or "anon")
    designated = bool(ctx.get("rule_break") or ctx.get("is_owner"))
    now = time.time()
    group_kind = ctx.get("group_kind") or (
        "c2c" if not ctx.get("group_key")
        or str(ctx.get("group_key")).startswith("c2c:") else "group")
    job = {"id": uuid.uuid4().hex[:12], "kind": "motion_comic",
           "payload": payload, "uid": uid,
           "platform": str(ctx.get("platform") or "qq").lower(),
           "group_key": ctx.get("group_key") or "",
           "group_kind": group_kind, "is_owner": bool(ctx.get("is_owner")),
           "msg_id": ctx.get("msg_id") or "",
           "proactive": ctx.get("proactive") or "unknown",
           "lang": lang, "name": ctx.get("name") or "", "at": now}

    def _enq(state):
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

    verdict, val = with_state(_enq)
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
    if _env("NO_SPAWN"):
        return result(accepted, motion_comic_job=job["id"], ahead=val)
    spawn_worker()
    return result(accepted, motion_comic_job=job["id"], ahead=val)


def spawn_worker():
    os.makedirs(DATA, exist_ok=True)
    logf = open(os.path.join(DATA, "motion_comic_worker.log"), "a",
                encoding="utf-8")
    subprocess.Popen([sys.executable, os.path.abspath(__file__),
                      "queue-worker"], stdin=subprocess.DEVNULL,
                     stdout=logf, stderr=logf, start_new_session=True,
                     cwd=BASE)


def out_dir(job_id):
    d = os.path.join(ARCHIVE_DIR, job_id)
    os.makedirs(d, exist_ok=True)
    return d


def _prune_archive(keep=60):
    try:
        dirs = sorted((os.path.join(ARCHIVE_DIR, d)
                       for d in os.listdir(ARCHIVE_DIR)),
                      key=os.path.getmtime)
        for p in dirs[:-keep]:
            shutil.rmtree(p, ignore_errors=True)
    except Exception:
        pass


def process_job(job):
    payload = job.get("payload") or {}
    if payload.get("project"):
        project = validate_project(payload["project"])
    else:
        project = build_project(payload.get("arg", ""),
                                seed_text=job.get("uid", ""))
    work = out_dir(job["id"])
    # 工程文件与成片同目录存档, 可再编辑重渲
    proj_path = os.path.join(work, "project.json")
    with open(proj_path, "w", encoding="utf-8") as f:
        json.dump(project, f, ensure_ascii=False, indent=1)
    os.chmod(proj_path, 0o600)
    mp4, dur, has_tts, script = render_project(project, work)
    T = TEXTS[job["lang"]]
    note = "" if has_tts else T["no_tts"]
    text = T["done"].format(title=project.get("title") or "动态漫",
                            dur=dur, note=note, script=script)
    return text, mp4


def deliver(job, text, mp4):
    import sing
    if job["platform"] != "qq":
        # TG/DC 走 sing 队列 file_path 投递 (mp4 作文件/视频)
        sing.queue_entry(job, text, None, file_path=mp4)
        return True
    if job["group_kind"] == "c2c":
        if not job["is_owner"]:
            log(job["id"], "qq c2c non-owner, cannot deliver")
            return False
        return sing.qq_cli(["send-owner-file", "--file", mp4],
                           stdin_text=text)
    group = job["group_key"]
    proactive = job.get("proactive") == "ok"
    ok = False
    if proactive:
        ok = sing.qq_cli(["send-group-video", group, "--file", mp4],
                         stdin_text=text)
    if not ok and job.get("msg_id"):
        # 被动回复视频需 queue 里的 msg_id; 慢任务等待提示已占用时
        # 退文件回复, 不丢片
        ok = sing.qq_cli(["send-group-file-reply", group, job["msg_id"],
                          "--file", mp4], stdin_text=text)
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
        text, mp4 = process_job(job)
        log(job["id"], "rendered", mp4)
        _prune_archive()
        return deliver(job, text, mp4)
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
        log(job_id, "start")
        delivered = run_job(job)
        with_state(lambda s: s.update({"running": {}}))
        log(job_id, "done delivered=", delivered)


# ---------------- 指令入口 ----------------
def _pick_project_file(ctx):
    for key in ("attachments", "quoted_attachments"):
        for a in ctx.get(key) or []:
            path = a.get("path") if isinstance(a, dict) else a
            if path and os.path.isfile(path) and \
                    str(path).lower().endswith(".json"):
                return path
    return None


def cmd_motion_comic(ctx, arg):
    lang, T = lang_of(ctx), TEXTS[lang_of(ctx)]
    a = (arg or "").strip()
    if a.lower() in HELP_WORDS:
        return result(T["usage"], prompt_cmd="动态漫")
    m = re.match(r"^(工程|工程文件|分镜|project|プロジェクト|絵コンテ)"
                 r"\s*(.*)$", a, re.I | re.S)
    if m:
        project = build_project(m.group(2).strip(),
                                seed_text=str(ctx.get("uid") or ""))
        work = out_dir(uuid.uuid4().hex[:12])
        path = os.path.join(work, "动态漫工程.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(project, f, ensure_ascii=False, indent=1)
        os.chmod(path, 0o600)
        return result(T["project_done"], file_path=path)
    m = re.match(r"^(渲染|重渲|render|レンダリング)\s*(.*)$", a, re.I | re.S)
    if m:
        path = _pick_project_file(ctx)
        if not path:
            return result(T["need_project"], prompt_cmd="动态漫")
        try:
            if os.path.getsize(path) > MAX_PROJECT_BYTES:
                raise ValueError("too big")
            project = validate_project(
                json.load(open(path, encoding="utf-8")))
        except Exception:
            return result(T["bad_project"], prompt_cmd="动态漫")
        return enqueue(ctx, {"project": project})
    return enqueue(ctx, {"arg": a[:60]})



cmd_manju = cmd_motion_comic  # 旧名兼容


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
                  "assets": bool(ensure_assets()),
                  "scene": bool(scene_path())}
        try:
            import PIL  # noqa
            checks["pillow"] = True
        except Exception:
            checks["pillow"] = False
        proj = build_project("雨天借伞", seed_text="selfcheck")
        checks["default_motion_off"] = proj.get("motion") is False
        checks["default_fps24"] = proj.get("fps") == 24
        _l = {"action": "jump", "idle": True, "face_anim": True,
              "limb_rig": True}
        _tr = motion_transform(_l, 0.3, 3.0, speaking=True)
        checks["motion_locked_identity"] = (
            _tr["dx"] == _tr["dy"] == _tr["rot"] == 0.0
            and _tr["sx"] == _tr["sy"] == 1.0
            and _tr["x_override"] is None)
        print(json.dumps({"ok": all(checks.values()), "checks": checks},
                         ensure_ascii=False))
        return
    if a.sub == "process":
        # 本地直测: process --arg '日常' / '工程 日常' / '渲染 /path/p.json'
        ctx = {"platform": "qq", "group_key": "test", "uid": "test",
               "name": "测试", "menu_lang": "zh", "rule_break": True}
        os.environ["MOTION_COMIC_NO_SPAWN"] = "1"
        arg = a.arg.strip()
        parts = arg.split()
        if parts and parts[0] in ("渲染", "render") and len(parts) > 1 \
                and os.path.isfile(parts[1]):
            ctx["attachments"] = [{"path": parts[1],
                                   "filename": os.path.basename(parts[1])}]
            arg = parts[0]
        r = cmd_motion_comic(ctx, arg)
        if r.get("motion_comic_job"):
            job = json.load(open(os.path.join(
                JOBS_DIR, f"{r['motion_comic_job']}.json"), encoding="utf-8"))
            text, mp4 = process_job(job)
            r = {"ok": True, "text": text, "video_path": mp4,
                 "size": os.path.getsize(mp4),
                 "project_path": os.path.join(
                     os.path.dirname(mp4), "project.json")}
        print(json.dumps(r, ensure_ascii=False))
        return
    if a.sub in ("motion_comic", "manju"):
        ctx = json.loads(a.ctx)
        try:
            print(json.dumps(cmd_motion_comic(ctx, a.arg), ensure_ascii=False))
        except Exception as e:
            print(json.dumps(result(TEXTS[lang_of(ctx)]["fail"]),
                             ensure_ascii=False))
            print(f"motion_comic error: {type(e).__name__} {e}", file=sys.stderr)
        return
    print(json.dumps({"ok": False, "error": "unknown sub"},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
