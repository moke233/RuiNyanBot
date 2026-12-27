#!/usr/bin/env python3
"""角色随机图库: Yunzai 生态图库(Axiu/咕咕牛净化图) + Lolicon 补齐。
本地秒回: pick 只读本地; 本地没有先 fetch 补齐再回。普通好看图, 非18x。
只带索引/同步逻辑，不带图库数据：data/gallery/<角色名>/*.jpg 与
index.json（hashes: 内容哈希->{char,path,source}）由 sync 或自备生成，
按角色名随机、通用池（涩图）跨角色随机；结果只回调用方所在群，
不串群（本脚本无群概念，桥接层按来源群发送）。
目录可由环境变量 GALLERY_DIR / GALLERY_INDEX_PATH 覆盖（自测指临时目录）。
用法:
  gallery.py pick <角色名|涩图>     -> JSON {ok,image_path,text} / {ok:false,error}
  gallery.py sync [--quick]        -> 同步 Yunzai 图库 + Lolicon 补图
  gallery.py stats
"""
import hashlib, io, json, os, random, re, sys, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

ROOT = os.path.dirname(os.path.abspath(__file__))
# 本地运行版在 qq-bridge/ 下(data 在同级), 公开仓在 core/ 下(data 在仓库根): 两处都认
DATA_ROOT = ROOT if os.path.isdir(os.path.join(ROOT, "data", "plugin")) else os.path.dirname(ROOT)
# 本地适配保留: 环境变量可覆盖图库/索引/别名路径(自测隔离用)
GALLERY = os.environ.get("GALLERY_DIR") or os.path.join(DATA_ROOT, "data", "gallery")
INDEX_F = os.environ.get("GALLERY_INDEX_PATH") or os.path.join(GALLERY, "index.json")
ALIASES_F = os.environ.get("GALLERY_ALIASES_PATH") or os.path.join(
    DATA_ROOT, "data", "plugin", "aliases.json")
# 存储键 = IP·角色名(如 绝区零·蕾米埃尔); 旧目录无前缀=原神/星铁历史图库, 按数据集推断IP。
# 同名不同IP不合并: 姬子(星铁) 与 崩坏三·姬子 分开存、分开查。
GAME_IP = {"genshin": "原神", "starrail": "星铁", "zzz": "绝区零", "bh3": "崩坏三"}
WIKI_IP = {"ys": "原神", "sr": "星铁", "zzz": "绝区零", "bh3": "崩坏三"}
IP_WIKI = {v: k for k, v in WIKI_IP.items()}
KNOWN_IPS = ("原神", "星铁", "绝区零", "崩坏三", "Fate", "其他")
IP_ALIASES = {"原神": "原神", "ys": "原神", "genshin": "原神",
              "星铁": "星铁", "崩铁": "星铁", "sr": "星铁", "starrail": "星铁",
              "绝区零": "绝区零", "zzz": "绝区零",
              "崩坏三": "崩坏三", "崩三": "崩坏三", "bh3": "崩坏三",
              "fate": "Fate", "Fate": "Fate"}
_ip_cache = {}


def split_key(dirname):
    """目录名 -> (ip|None, 角色名)。只有已知IP前缀才拆, 星徽·比利不拆。"""
    if "·" in dirname:
        head, rest = dirname.split("·", 1)
        if head in KNOWN_IPS and rest:
            return head, rest
    return None, dirname


def key_dir(ip, char):
    return safe_name(f"{ip}·{char}") if ip else safe_name(char)


def infer_legacy_ip(char):
    """无前缀旧目录的IP推断: 历史图库以原神/星铁为主, 优先级原神>星铁>绝区零>崩坏三。"""
    if char in ("Saber", "Archer"):
        return "Fate"
    if char in _ip_cache:
        return _ip_cache[char]
    ip = None
    try:
        a = json.load(open(ALIASES_F, encoding="utf-8"))
    except Exception:
        a = {}
    for game, label in GAME_IP.items():
        chars = {}
        try:
            chars = json.load(open(os.path.join(
                DATA_ROOT, "data", "plugin", f"{game}_characters.json"),
                encoding="utf-8")).get("characters", {})
        except Exception:
            pass
        if char in chars or char in set(a.get(game, {}).values()):
            ip = label
            break
    _ip_cache[char] = ip
    return ip


def dir_ip(dirname):
    ip, char = split_key(dirname)
    return ip or infer_legacy_ip(char)

UA = {"User-Agent": "Mozilla/5.0"}
BLOCK_TAGS = ["r-18", "r18", "泳装", "水着", "比基尼", "bikini", "胖次", "ぱんつ",
              "萝莉", "ロリ", "loli", "内衣", "下着", "裸", "nude", "乳", "尻",
              "足", "脚", "丝袜", "黑丝", "白丝", "兔女郎", "女仆", "情趣"]
POPULAR = ["芙宁娜", "胡桃", "雷电将军", "神里绫华", "甘雨", "刻晴", "纳西妲",
           "流萤", "黄泉", "卡芙卡", "三月七", "银狼"]
# 重要非玩家角色(NPC): 原神+星铁, 立绘/同人图按名可查; 每周sync补齐到3张
NPCS = [
 "派蒙","凯瑟琳","戴因斯雷布","皮耶罗","多托雷","罗莎琳","普契涅拉","卡皮塔诺","潘塔罗涅","萍姥姥","归终","雷电真","大慈树王","芙卡洛斯","厄歌莉娅","莱茵多特","芭比洛斯","安德斯多特","伊万诺夫娜","阿佩普","娜布·玛莉卡塔","阿赫玛尔","赫乌莉亚","若陀龙王","奥赛尔","特瓦林","安德留斯","志琼","哲平","斯坦利","昆钧","宛烟","长生","托克","冬妮娅","克利普斯","迭卡拉庇安","菅名卡帕奇莉","奥罗巴斯","狐斋宫","御舆千代","笹百合","花散里","迪娜泽黛","库塞拉","拉赫曼","婕德","哲伯莱勒","利露帕尔","卡雷斯","沃特林","塞德娜","希巴拉克","祖拜尔","蒂玛乌斯","瓦格纳","莎拉","帕姆","螺丝咕姆","斯蒂芬","查德威克","阿弗利特","幻胧","纳努克","阿基维利","药师","岚","克里珀","浮黎","希佩","伊德莉拉","阿哈","博识尊","迷思","塔伊兹育罗斯","太一","互","奥博洛斯","米哈伊尔","拉扎莉娜","铁尔南","加拉赫","乔瓦尼","斯科特","刻法勒","欧洛尼斯","塔兰顿","瑟希斯","艾格勒","扎格列斯","墨涅塔","法吉娜","尼卡多利","瑟雷斯","可可利亚","史瓦罗","奥列格","驭空","寒鸦","雪衣","尾巴","呼雷","浮烟","倏忽","腾骁","白珩","丹枫","歌斐木","钟表小子","温世玲","伯纳德","哈努兄弟","焚风","星啸","铁墓","归寂","光逝","龙","终末","均衡",
]


def fetch(url, timeout=30):
    return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout).read()


def load_index():
    try:
        idx = json.load(open(INDEX_F, encoding="utf-8"))
    except Exception:
        idx = {"hashes": {}, "sources": {}}
    # 文件名即内容哈希前缀: 索引丢失时从本地文件重建去重表
    if os.path.isdir(GALLERY):
        known = {v.get("path") for v in idx["hashes"].values()}
        for d in os.listdir(GALLERY):
            dd = os.path.join(GALLERY, d)
            if os.path.isdir(dd):
                for f in os.listdir(dd):
                    rel = os.path.join(d, f)
                    if rel not in known and f.endswith(".jpg"):
                        _ip, _char = split_key(d)
                        idx["hashes"]["file:" + rel] = {"char": _char, "ip": _ip or infer_legacy_ip(_char),
                                                         "path": rel, "source": "local"}
    return idx


def save_index(idx):
    import fcntl
    os.makedirs(GALLERY, exist_ok=True)
    fd = os.open(INDEX_F + ".lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        tmp = f"{INDEX_F}.tmp.{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(idx, f, ensure_ascii=False)
        os.chmod(tmp, 0o600)
        os.replace(tmp, INDEX_F)
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN); os.close(fd)


def safe_name(s):
    return re.sub(r'[\\/:*?"<>|]', "_", s).strip()[:40] or "_"


def store(idx, char, data, source, ip=None):
    """去重后转 jpg 存本地, 返回路径或 None。"""
    h = hashlib.sha256(data).hexdigest()
    if h in idx["hashes"]:
        return None
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(data)).convert("RGB")
        if source == "guguniu-yunzai" and im.width > im.height:
            im = im.crop((int(im.width * 0.24), 0, im.width, im.height))  # 裁掉图库水印栏
        if min(im.size) < 200:
            return None
        if max(im.size) > 1600:
            im.thumbnail((1600, 1600))
        buf = io.BytesIO(); im.save(buf, "JPEG", quality=88)
        data = buf.getvalue()
    except Exception:
        return None
    if len(data) > 8 * 1024 * 1024:
        return None
    d = os.path.join(GALLERY, key_dir(ip, char))
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, h[:16] + ".jpg")
    if os.path.exists(p):
        return None
    if not os.path.exists(p):
        open(p, "wb").write(data)
    idx["hashes"][h] = {"char": char, "ip": ip, "path": os.path.relpath(p, GALLERY), "source": source}
    return p


def local_images(char, ip=None):
    """按 IP+角色名 查本地图。ip=None 时同名各IP都返回(调用方负责消歧);
    传目录键(绝区零·蕾米埃尔)则精确查该目录。"""
    key_ip, key_char = split_key(char)
    if key_ip:
        ip, char = key_ip, key_char
        d = os.path.join(GALLERY, safe_name(f"{ip}·{char}"))
        if not os.path.isdir(d):
            return []
        return [os.path.join(d, f) for f in os.listdir(d)
                if f.lower().endswith((".jpg", ".png", ".webp"))]
    out = []
    if not os.path.isdir(GALLERY):
        return out
    for d in os.listdir(GALLERY):
        dd = os.path.join(GALLERY, d)
        if not os.path.isdir(dd):
            continue
        d_ip, d_char = split_key(d)
        if d_char.casefold() != char.casefold():
            continue
        eff_ip = d_ip or infer_legacy_ip(d_char)
        if ip and eff_ip != ip:
            continue
        out += [os.path.join(dd, f) for f in os.listdir(dd)
                if f.lower().endswith((".jpg", ".png", ".webp"))]
    return out


def local_candidates(char):
    """本地已有同名角色的 (ip, char) 列表, 按目录键区分IP。"""
    out = []
    if os.path.isdir(GALLERY):
        for d in os.listdir(GALLERY):
            if not os.path.isdir(os.path.join(GALLERY, d)):
                continue
            d_ip, d_char = split_key(d)
            if d_char.casefold() == char.casefold() and local_images(d):
                cand = (d_ip or infer_legacy_ip(d_char), d_char)
                if cand not in out:
                    out.append(cand)
    return out


EXTRA_ALIASES = {  # 联动/英文名大小写归一, 值=(IP,角色名), 不跨IP合并
    "saber": ("Fate", "Saber"), "artoria": ("Fate", "Saber"), "altria": ("Fate", "Saber"),
    "阿尔托莉雅": ("Fate", "Saber"), "阿尔托莉娅": ("Fate", "Saber"), "阿尔托利亚": ("Fate", "Saber"),
    "archer": ("Fate", "Archer"), "remielle": ("绝区零", "蕾米埃尔"), "billy": ("绝区零", "比利"),
}


def normalize_arg(name):
    """剥 @提及/占位: /图片 @蕾米埃尔 与 /图片 蕾米埃尔 等价。"""
    name = (name or "").strip()
    name = re.sub(r"<@[^>]*>", "", name)          # <@openid> 占位
    name = re.sub(r"^[@＠]+\s*", "", name)        # 开头 @昵称式写法
    name = re.sub(r"\s*[@＠]\S*$", "", name) if name.startswith(("@", "＠")) else name
    return name.strip(" \t《》「」『』")


def parse_ip_arg(name):
    """'/图片 绝区零 蕾米埃尔' / '绝区零·蕾米埃尔' -> (绝区零, 蕾米埃尔); 无IP前缀 -> (None, name)。"""
    name = normalize_arg(name)
    m = re.match(r"^(原神|星铁|崩铁|绝区零|崩坏三|崩三|Fate|fate|zzz|bh3|ys|sr)[\s\-/·:：]+(.+)$", name)
    if m:
        return IP_ALIASES[m.group(1)], normalize_arg(m.group(2))
    return None, name


def resolve_candidates(name, ip=None):
    """返回 [(ip, char, via)]; 同名/别名跨IP多义时返回多个, 调用方列候选不猜。"""
    name = normalize_arg(name)
    if name in ("涩图", "色图", "美图", "随机图", "二次元", ""):
        return [(None, "涩图", "generic")]
    if name.casefold() in EXTRA_ALIASES:
        e_ip, e_char = EXTRA_ALIASES[name.casefold()]
        if not ip or ip == e_ip:
            return [(e_ip, e_char, "extra")]
    codename = {"女士": "罗莎琳", "公鸡": "普契涅拉", "队长": "卡皮塔诺",
                "丑角": "皮耶罗", "博士": "多托雷", "少女": "哥伦比娅",
                "木偶": "桑多涅", "仆人": "阿蕾奇诺", "公子": "达达利亚",
                "散兵": "流浪者"}
    if name in codename and (not ip or ip == "原神"):
        return [("原神", codename[name], "codename")]
    # 本地精确同名优先于别名(姬子本地星铁版 vs 崩坏三别名无量塔姬子); 多IP同名列候选
    locals_exact = [(c_ip, c_char, "local") for c_ip, c_char in local_candidates(name)
                    if not ip or c_ip == ip]
    if locals_exact:
        return locals_exact
    # 别名: 四款表都查, 跨IP同键不同角色=多义(摸鱼=原神温迪/星铁青雀), 不归成一个
    try:
        a = json.load(open(ALIASES_F, encoding="utf-8"))
        hits = []
        for game, label in GAME_IP.items():
            if ip and label != ip:
                continue
            table = a.get(game, {})
            target = table.get(name) or {k.casefold(): v for k, v in table.items()}.get(name.casefold())
            if target and (label, target) not in [(h[0], h[1]) for h in hits]:
                hits.append((label, target, "alias"))
        if hits:
            return hits
        learned = a.get("learned", {})
        target = learned.get(name) or {k.casefold(): v for k, v in learned.items()}.get(name.casefold())
        if target:
            return [(ip or infer_legacy_ip(target), target, "learned")]
    except Exception:
        pass
    # 模糊: 目录角色名包含/被包含, 多个不同角色/IP同样列候选
    if os.path.isdir(GALLERY):
        fuzzy = []
        for d in os.listdir(GALLERY):
            if not os.path.isdir(os.path.join(GALLERY, d)):
                continue
            d_ip, d_char = split_key(d)
            eff_ip = d_ip or infer_legacy_ip(d_char)
            if ip and eff_ip != ip:
                continue
            if (name.casefold() in d_char.casefold() or d_char.casefold() in name.casefold()) \
                    and local_images(d) and (eff_ip, d_char) not in [(f[0], f[1]) for f in fuzzy]:
                fuzzy.append((eff_ip, d_char, "fuzzy"))
        if fuzzy:
            return fuzzy
    return [(ip or infer_legacy_ip(name), name, "name")]


def resolve(name, ip=None):
    cands = resolve_candidates(name, ip)
    return cands[0][1] if len(cands) == 1 else normalize_arg(name)


def ambiguous_error(name, cands):
    opts = "、".join(f"/图片 {c_ip} {c_char}" if c_ip else f"/图片 {c_char}"
                      for c_ip, c_char, *_ in cands)
    return {"ok": False, "char": name, "ambiguous": True,
            "candidates": [{"ip": c_ip, "char": c_char} for c_ip, c_char, *_ in cands],
            "error": f"「{name}」同名多义，本地/别名里有多个IP的角色，你指哪个？{opts}"}


def lolicon(char, num=10):
    tag = "原神" if char == "涩图" else char
    u = "https://api.lolicon.app/setu/v2?" + urllib.parse.urlencode(
        {"r18": 0, "num": num, "tag": tag, "size": "regular"})
    d = json.loads(fetch(u, 20))
    out = []
    for x in d.get("data", []):
        tags = [t.lower() for t in x.get("tags", [])]
        if any(b in t for t in tags for b in BLOCK_TAGS):
            continue
        if char != "涩图" and not any(char in t for t in x.get("tags", [])):
            continue
        url = (x.get("urls") or {}).get("regular")
        if url:
            out.append(url)
    return out


NPC_ALIASES = {"皮耶罗":["丑角"],"罗莎琳":["女士"],"普契涅拉":["公鸡"],
 "卡皮塔诺":["队长"],"潘塔罗涅":["富人"],"多托雷":["博士"],"归终":["哈艮图斯","尘之魔神"],"雷电真":["巴尔"],
 "大慈树王":["布耶尔"],"娜布·玛莉卡塔":["花神"],"阿赫玛尔":["赤王"],
 "赫乌莉亚":["盐之魔神"],"奥赛尔":["漩涡之魔神"],"安德留斯":["北风之王"],
 "迭卡拉庇安":["高塔孤王"],"菅名卡帕奇莉":["雷鸟"],"奥罗巴斯":["海祇大御神"],
 "御舆千代":["千代"],"阿弗利特":["冥火大公"],"查德威克":["查德威克博士"],
 "安德斯多特":["魔女会"],"伊万诺夫娜":["魔女会"],"芙卡洛斯":["水神芙卡洛斯"],
 "刻法勒":["负世泰坦"],"欧洛尼斯":["岁月泰坦"],"塔兰顿":["律法泰坦"],
 "瑟希斯":["理性泰坦"],"艾格勒":["天空泰坦"],"扎格列斯":["诡计泰坦"],
 "墨涅塔":["浪漫泰坦"],"尼卡多利":["纷争泰坦"],"瑟雷斯":["死亡泰坦"],
 "法吉娜":["海洋泰坦"],"光逝":["绝灭大君"]}

NPC_EXCLUDE = ["活动","答题","考察","祝柬","头像","图标","横幅","banner","名片","阵营-","敲敲","版本","前瞻","PV","光锥",
               "遗器","材料","武器","生之花","死之羽","时之沙","空之杯","理之冠","专辑",
               "名片","表情","贴纸","模拟宇宙","助理","WORLD","美食","放映厅","壁纸-横","直播","节目","EP","动画","联动","周年","礼包"]

def npc_candidates(char, ip=None):
    """BWIKI(原神ys/星铁sr/绝区零zzz/崩坏三bh3)文件搜索: 只收大图立绘/建模/贺图, 图标横幅排除。四站并行查。"""
    terms = [char] + NPC_ALIASES.get(char, [])
    try:  # 反向别名子串词: 无量塔姬子 -> 姬子(BWIKI标题多用短名); 只取互为子串的, 防昵称误搜
        a = json.load(open(ALIASES_F, encoding="utf-8"))
        for game, label in GAME_IP.items():
            if ip and label != ip:
                continue
            for k, v in a.get(game, {}).items():
                if v == char and k != char and (k in char or char in k) and k not in terms:
                    terms.append(k)
    except Exception:
        pass

    def one(job):
        wiki, term = job
        q = urllib.parse.urlencode({"action": "query", "format": "json",
            "generator": "search", "gsrsearch": term, "gsrnamespace": 6,
            "gsrlimit": 80, "prop": "imageinfo", "iiprop": "url|size"})
        try:
            d = json.loads(fetch(f"https://wiki.biligame.com/{wiki}/api.php?" + q, 20))
        except Exception:
            return []
        out = []
        for pg in d.get("query", {}).get("pages", {}).values():
            title = pg.get("title", "").replace("文件:", "")
            ii = (pg.get("imageinfo") or [{}])[0]
            w, h, url = ii.get("width", 0), ii.get("height", 0), ii.get("url")
            if not url or not any(t in title for t in terms):
                continue
            if w < 400 or h < 420 or w / max(h, 1) > 1.6:  # 图标/横幅不要
                continue
            if any(x.lower() in title.lower() for x in NPC_EXCLUDE):
                continue
            score = 0
            if "立绘" in title: score += 5
            if "代理人档案" in title: score += 4
            if "建模" in title: score += 4
            if "·" + char in title and "·" not in char: score -= 3  # 星徽·比利不抢比利本体
            if title.rsplit(".", 1)[0] in (char, char + "2"): score += 4
            if "生贺" in title: score += 2
            out.append((score, url, f"bwiki-{wiki}"))
        return out

    wikis = (IP_WIKI[ip],) if ip in IP_WIKI else (("ys", "sr", "zzz", "bh3") if not ip else ())
    jobs = [(wiki, term) for wiki in wikis for term in terms]
    out = []
    with ThreadPoolExecutor(max_workers=8) as ex:
        for part in ex.map(one, jobs):
            out += part
    out.sort(reverse=True)
    seen = set(); uniq = []
    for x in out:
        if x[1] not in seen: seen.add(x[1]); uniq.append(x)
    return uniq

def npc_supplement(char, want=3, ip=None):
    """BWIKI补齐按来源IP分别存(IP·角色名目录); 同名多IP都有立绘时各存至多3张不合并。"""
    cands = npc_candidates(char, ip)
    strong_ips = {WIKI_IP[src.split("-", 1)[1]] for score, _u, src in cands if score >= 5}
    per_ip_cap = 3 if (not ip and len(strong_ips) > 1) else want
    idx = load_index(); added = 0; per_ip = {}
    for score, url, source in cands:
        if added >= (per_ip_cap * max(1, len(strong_ips)) if not ip else want):
            break
        src_ip = WIKI_IP[source.split("-", 1)[1]]
        if per_ip.get(src_ip, 0) >= per_ip_cap:
            continue
        try:
            data = fetch(url, 30)
        except Exception:
            continue
        if store(idx, char, data, source, ip=src_ip):
            added += 1; per_ip[src_ip] = per_ip.get(src_ip, 0) + 1
    if added:
        save_index(idx)
    return added


def supplement(char, want=5, ip=None):
    """本地缺失补齐: 先米哈游四款 BWIKI 立绘(按IP存), 再 Lolicon 同人图。返回新增数。"""
    added = npc_supplement(char, want, ip) if char != "涩图" else 0
    if added >= want:
        return added
    want -= added
    idx = load_index()
    try:
        urls = lolicon(char, 20)
    except Exception:
        return added
    def one(url):
        try: return fetch(url, 10)
        except Exception: return None
    ex = ThreadPoolExecutor(max_workers=6)
    futs = [ex.submit(one, u) for u in urls[:want * 3]]
    try:
        for fut in as_completed(futs, timeout=45):
            if added >= want: break
            data = fut.result()
            if data and store(idx, char, data, "lolicon",
                              ip=ip or infer_legacy_ip(char) or "其他"):
                added += 1
    except Exception:
        pass
    ex.shutdown(wait=False, cancel_futures=True)
    if added:
        save_index(idx)
    return added


def pick(name):
    ip, rest = parse_ip_arg(name)
    cands = resolve_candidates(rest, ip)
    if len(cands) > 1:
        return ambiguous_error(rest, cands)
    cand_ip, char, via = cands[0]
    effective_ip = ip or cand_ip
    imgs = local_images(char, effective_ip) if char != "涩图" else local_images("涩图")
    if char == "涩图" and not imgs:  # 通用池空则从全图库随机
        imgs = []
        if os.path.isdir(GALLERY):
            for d in os.listdir(GALLERY):
                if os.path.isdir(os.path.join(GALLERY, d)):
                    imgs += local_images(d)
    supplemented = False
    if not imgs:
        # 用户指定IP或别名已定IP才只查该IP; 否则四款都查, 同名多IP分别存后列候选
        supplement_ip = ip or (cand_ip if via in ("alias", "extra", "codename") else None)
        supplemented = supplement(char, ip=supplement_ip) > 0
        locals_ = local_candidates(char)
        if not ip and len(locals_) > 1:
            return ambiguous_error(rest, [(c_ip, c_char, "local") for c_ip, c_char in locals_])
        if locals_:
            effective_ip = locals_[0][0]
        imgs = local_images(char, effective_ip)
    if not imgs:
        scope = f"{ip}BWIKI和同人图源" if ip else "米哈游四款BWIKI和同人图源"
        return {"ok": False, "char": char, "ip": effective_ip,
                "error": f"查过了，本地图库、{scope}都没找到「{rest}」的图，换个角色名试试，比如 /图片 芙宁娜"}
    p = random.choice(imgs)
    src = ""
    try:
        idx = load_index()
        rel = os.path.relpath(p, GALLERY)
        for v in idx["hashes"].values():
            if v.get("path") == rel:
                src = v.get("source", ""); break
    except Exception:
        pass
    credit = {"bwiki-ys": "（图源：原神BWIKI）", "bwiki-sr": "（图源：星铁BWIKI）",
              "bwiki-zzz": "（图源：绝区零BWIKI）", "bwiki-bh3": "（图源：崩坏三BWIKI）",
              "lolicon": "（图源：Pixiv同人）"}.get(src, "")
    label = f"{effective_ip}·{char}" if effective_ip and char != "涩图" else char
    return {"ok": True, "char": char, "ip": effective_ip, "image_path": p,
            "text": f"{label}图片来啦" + credit + ("（刚补齐的）" if supplemented else "")}


def gh_tree(repo, branch):
    d = json.loads(fetch(f"https://api.github.com/repos/{repo}/git/trees/{branch}?recursive=1", 60))
    return d["tree"]


def download_many(jobs):
    """jobs: (char,url,source) 并发下载存本地。"""
    idx = load_index(); added = 0; failed = 0
    def one(job):
        char, url, source = job
        try:
            return char, fetch(url, 60), source
        except Exception:
            return char, None, source
    with ThreadPoolExecutor(max_workers=8) as ex:
        for char, data, source in ex.map(one, jobs):
            if data and store(idx, char, data, source, ip=infer_legacy_ip(char)):
                added += 1
            elif not data:
                failed += 1
            if (added + failed) % 50 == 0:
                save_index(idx)
    save_index(idx)
    return added, failed


def sync(quick=False):
    report = {}
    jobs = []
    # 1) AxiuCN miao-plugin 面板图库: normal-character 每角色至多3张
    try:
        tree = gh_tree("AxiuCN/miao-plugin-ProfileImg", "main")
        by_char = {}
        for x in tree:
            parts = x["path"].split("/")
            if len(parts) == 3 and parts[0] == "normal-character" and x["path"].lower().endswith(".webp"):
                by_char.setdefault(parts[1], []).append(x["path"])
        cap = 1 if quick else 3
        for char, paths in by_char.items():
            have = len(local_images(char))
            for p in sorted(paths)[:cap] if have == 0 else []:  # 已有图不重复下, 每周只补新角色
                jobs.append((char, "https://raw.githubusercontent.com/AxiuCN/miao-plugin-ProfileImg/main/"
                             + urllib.parse.quote(p), "axiu-yunzai"))
        report["axiu_chars"] = len(by_char)
    except Exception as e:
        report["axiu_error"] = str(e)[:120]
    # 2) 咕咕牛图库: 只取净化元数据 rated=none、无敏感标签、未封禁, 且文件真实存在
    try:
        assets = json.loads(fetch(
            "https://raw.githubusercontent.com/GuGuNiu/Miao-Plugin-MBT/main/CowCoo/data/AssetData.json", 30))
        tree_paths = {x["path"] for x in gh_tree("GuGuNiu/Miao-Plugin-MBT", "main")}
        by_char = {}
        for a in assets:
            at = a.get("attributes", {})
            if (a.get("storagebox_type") in ("gs-character", "sr-character")
                    and at.get("rated") == "none" and not at.get("secTags")
                    and not at.get("isBan") and a["path"] in tree_paths):
                by_char.setdefault(a["characterName"], []).append(a["path"])
        cap = 2 if quick else 6
        for char, paths in by_char.items():
            have = len(local_images(char))
            for p in sorted(paths)[:cap] if have == 0 else []:  # 每周只补新角色, 不重复下载
                jobs.append((char, "https://raw.githubusercontent.com/GuGuNiu/Miao-Plugin-MBT/main/"
                             + urllib.parse.quote(p), "guguniu-yunzai"))
        report["guguniu_safe_chars"] = len(by_char)
        report["guguniu_safe_imgs"] = sum(len(v) for v in by_char.values())
    except Exception as e:
        report["guguniu_error"] = str(e)[:120]
    added, failed = download_many(jobs)
    report["yunzai_downloaded_new"] = added
    report["yunzai_failed"] = failed
    # 3) Lolicon 补齐: 通用涩图池 + 热门角色
    lol_added = supplement("涩图", max(0, (15 if quick else 30) - len(local_images("涩图"))))
    for char in POPULAR:
        if len(local_images(char)) < 5:
            lol_added += supplement(char, 2)
    # 4) 重要NPC补齐: 本地<3张的按名从图源补(同人图, 来源记index署名)
    npc_added = 0; npc_have = 0
    for char in dict.fromkeys(NPCS):
        have = len(local_images(char))
        if have >= 3:
            npc_have += 1
        elif not quick or have == 0:
            npc_added += supplement(char, 3 - have)
            if len(local_images(char)) > 0:
                npc_have += 1
    report["npc_total"] = len(set(NPCS)); report["npc_covered"] = npc_have
    report["npc_new"] = npc_added
    report["lolicon_new"] = lol_added
    # 仓库更新时间
    for repo in ("GuGuNiu/Miao-Plugin-MBT", "AxiuCN/miao-plugin-ProfileImg",
                 "yhArcadia/Yunzai-Bot-plugins-index"):
        try:
            d = json.loads(fetch(f"https://api.github.com/repos/{repo}", 20))
            report.setdefault("repos", {})[repo] = d.get("pushed_at")
        except Exception:
            pass
    idx = load_index(); idx["sources"] = report; save_index(idx)
    report.update(stats())
    return report


def stats():
    chars = {}; total = 0; size = 0
    if os.path.isdir(GALLERY):
        for d in sorted(os.listdir(GALLERY)):
            imgs = local_images(d)
            if imgs:
                chars[d] = len(imgs); total += len(imgs)
                size += sum(os.path.getsize(p) for p in imgs)
    npc_cov = {c: chars[c] for c in dict.fromkeys(NPCS) if c in chars}
    by_ip = {}
    for d, n in chars.items():
        by_ip[dir_ip(d) or "未标注"] = by_ip.get(dir_ip(d) or "未标注", 0) + n
    return {"chars": len(chars), "images": total, "size_mb": round(size / 1e6, 1),
            "by_ip_images": by_ip,
            "npc_covered": len(npc_cov), "npc_total": len(set(NPCS)),
            "npc_images": sum(npc_cov.values()),
            "top": dict(sorted(chars.items(), key=lambda kv: -kv[1])[:10])}


def selftest():
    cases = [("@蕾米埃尔", "蕾米埃尔"), ("＠比利", "比利"), ("saber", "Saber"),
             ("SABER", "Saber"), ("阿尔托莉雅", "Saber"), ("archer", "Archer")]
    for raw, want in cases:
        got = resolve(raw)
        assert got == want, (raw, got, want)
    assert normalize_arg("<@123> 蕾米埃尔") == "蕾米埃尔"
    assert parse_ip_arg("绝区零 蕾米埃尔") == ("绝区零", "蕾米埃尔")
    assert parse_ip_arg("崩坏三·姬子") == ("崩坏三", "姬子")
    assert split_key("星徽·比利") == (None, "星徽·比利")
    assert split_key("绝区零·蕾米埃尔") == ("绝区零", "蕾米埃尔")
    # 别名跨IP多义不合并(摸鱼=原神温迪/星铁青雀), 指定IP只剩一个
    moyu = resolve_candidates("摸鱼")
    assert len(moyu) > 1, moyu
    assert resolve_candidates("摸鱼", "原神") == [("原神", "温迪", "alias")]
    # 同名不同IP模拟: 临时图库 星铁·姬子 + 崩坏三·姬子
    global GALLERY, INDEX_F
    import tempfile
    old_gallery, old_index = GALLERY, INDEX_F
    try:
        with tempfile.TemporaryDirectory() as td:
            GALLERY = td; INDEX_F = os.path.join(td, "index.json")
            for key in ("星铁·姬子", "崩坏三·姬子"):
                os.makedirs(os.path.join(td, key))
                open(os.path.join(td, key, "a.jpg"), "wb").write(b"x")
            amb = pick("姬子")
            assert not amb["ok"] and amb.get("ambiguous"), amb
            assert {c["ip"] for c in amb["candidates"]} == {"星铁", "崩坏三"}, amb
            bh3 = pick("崩坏三 姬子")
            assert bh3["ok"] and bh3["ip"] == "崩坏三" and "崩坏三·姬子" in bh3["image_path"], bh3
            sr = pick("星铁·姬子")
            assert sr["ok"] and sr["ip"] == "星铁", sr
    finally:
        GALLERY, INDEX_F = old_gallery, old_index
    return {"ok": True, "cases": len(cases) + 8}


if __name__ == "__main__":
    args = sys.argv[1:]
    if args and args[0] == "--selftest":
        print(json.dumps(selftest(), ensure_ascii=False)); raise SystemExit(0)
    if args and args[0] == "pick":
        print(json.dumps(pick(" ".join(args[1:]) or "涩图"), ensure_ascii=False))
    elif args and args[0] == "sync":
        print(json.dumps(sync("--quick" in args), ensure_ascii=False))
    elif args and args[0] == "stats":
        print(json.dumps(stats(), ensure_ascii=False))
    else:
        print(json.dumps({"ok": False, "error": "usage: gallery.py pick <角色>|sync|stats"}, ensure_ascii=False))
    sys.stdout.flush(); os._exit(0)  # 不等慢下载线程拖住秒回
