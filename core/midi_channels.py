#!/usr/bin/env python3
"""MIDI 渠道 + 本地缓存索引 (2026-12-26 锐锐定: 能接的渠道尽量接上,
本地逻辑自洽)。点唱翻唱找谱: 本地 midi_cache -> 多渠道按需单首
查询轮询(限频, 不批量爬) -> 查不到明说, 不拿模板旋律冒充。
版权档: public_domain(公有领域/CC) / personal(流行歌渠道无逐文件
许可, 只个人群内翻唱学习, 不上仓不投稿变现) / user(群友自发) /
unknown。缓存与索引只存本地 data/midi_cache/, 不上仓; 仓库只带
本模块与渠道说明。渠道查询是点唱按需只读, 无凭证无巡检, 默认开,
可经 data/midi_channels.json 关或改 search_url/限频。"""
import fcntl, hashlib, html, http.cookiejar, io, json, os, re, time, urllib.parse, urllib.request, zipfile

BASE = os.path.dirname(os.path.abspath(__file__))
if os.path.basename(BASE) == "core":
    DATA = os.environ.get("QQ_DATA_DIR") or os.path.join(os.path.dirname(BASE), "data")
else:
    DATA = os.environ.get("QQ_DATA_DIR") or os.path.join(BASE, "data")
CACHE_DIR = os.environ.get("MIDI_CACHE_DIR") or os.path.join(DATA, "midi_cache")
INDEX_PATH = os.path.join(CACHE_DIR, "index.json")
CONFIG_PATH = os.path.join(DATA, "midi_channels.json")
UA = "RuiNyanBot midi-cover lookup (personal use, on-demand single file)"
MAX_MIDI_BYTES = 2000000
MAX_PROJECT_BYTES = 10000000
NEGATIVE_TTL = 7 * 86400

DEFAULT_CHANNELS = [
    {"name": "BitMidi", "license": "personal", "min_interval": 20,
     "search_url": "https://bitmidi.com/search?q={q}", "detail": True},
    {"name": "FreeMidi", "license": "personal", "min_interval": 20,
     "search_url": "https://www.freemidi.org/search?q={q}", "detail": True},
    {"name": "MIDIWorld", "license": "personal", "min_interval": 20,
     "search_url": "https://www.midiworld.com/search/?q={q}", "detail": True},
    {"name": "VGMusic", "license": "personal", "min_interval": 20,
     "search_url": "https://www.vgmusic.com/search.php?q={q}", "detail": True},
    {"name": "Mutopia", "license": "public_domain", "min_interval": 20,
     "search_url": "https://www.mutopiaproject.org/cgibin/make-table.cgi?searchingfor={q}",
     "detail": True},
]
# 中文/日文歌名 -> 渠道英文 slug 名(2026-12-26 千本樱: 缓存里是
# Senbonzakura, 用中文名查对不上还吃了负缓存)
TITLE_ALIASES = {"千本樱": "Senbonzakura", "千本桜": "Senbonzakura",
                 "senbonzakura": "Senbonzakura",
                 "os-宇宙人": "Os-Uchuujin", "Os-宇宙人": "Os-Uchuujin",
                 "宇宙人": "Uchuujin"}
# 同一首歌各站写法不同: VSQX.TOP 中文名、Vocaloader/UTAU 英文或
# 日文原名。只查英文 slug 会漏 (2026-12-27 千本樱三站全没查到)。
TITLE_VARIANTS = {"千本樱": ["千本樱", "千本桜", "Senbonzakura"],
                  "千本桜": ["千本桜", "千本樱", "Senbonzakura"],
                  "senbonzakura": ["Senbonzakura", "千本桜", "千本樱"],
                  "os-宇宙人": ["Os-宇宙人", "Os-Uchuujin"],
                  "宇宙人": ["宇宙人", "Uchuujin"]}


def title_variants(title):
    t = (title or "").strip()
    out = []
    for v in TITLE_VARIANTS.get(t.lower(), TITLE_VARIANTS.get(t, [])) + [t, alias_title(t)]:
        if v and v not in out:
            out.append(v)
    return out


def alias_title(title):
    return TITLE_ALIASES.get((title or "").strip().lower(),
                             TITLE_ALIASES.get((title or "").strip(), title))


# 工程文件渠道 (2026-12-27 锐锐定: 能接入的都接入, 工程 > MIDI,
# 工程逐音符歌词+延音更准)。按需单首查询限频不批量爬, 只读音符
# 歌词自己渲染, 署名来源, 不套参/不上仓/不投稿变现。无参优先。
# 搜索入口: Vocaloader /search?query=&type=sequence 已核; UTAU.forum
# XenForo 资源搜索; VSQX.TOP 站内搜索形状未实测, search_url 可经
# data/midi_channels.json 的 project_channels 覆盖修正。
# BowlRoll (2026-12-27 探通): 搜索走 JSON API
# /api/file/search-by-keyword-files?word=&page=1, 详情页带 brid
# cookie + #initialize 的 csrf_token, 无下载键的公开文件 POST
# /api/file/<id>/download-check (download_key 为站方隐藏字段固定值)
# 换一次性下载 URL。轻量实现不跑浏览器; 要下载键/要登录的跳过,
# 不猜键不绕过。search_url 可覆盖, kind=bowlroll 走专用逻辑。
DEFAULT_PROJECT_CHANNELS = [
    {"name": "VSQX.TOP", "license": "personal", "min_interval": 20,
     "search_url": "https://www.vsqx.top/search?keyword={q}", "detail": True},
    {"name": "Vocaloader", "license": "personal", "min_interval": 20,
     "search_url": "https://vocaloader.app/search?query={q}&type=sequence",
     "detail": True},
    {"name": "BowlRoll", "license": "personal", "min_interval": 20,
     "kind": "bowlroll",
     "search_url": "https://bowlroll.net/api/file/search-by-keyword-files?word={q}&page=1",
     "detail": True},
    {"name": "UTAU.forum", "license": "personal", "min_interval": 20,
     "search_url": "https://www.utau.forum/search/search?keywords={q}&t=resource",
     "detail": True},
]


def project_channels():
    cfg = _load_json(CONFIG_PATH, {})
    if cfg.get("enabled") is False or cfg.get("project_enabled") is False:
        return []
    chans = [dict(c) for c in DEFAULT_PROJECT_CHANNELS]
    for name, over in (cfg.get("project_channels") or {}).items():
        hit = [c for c in chans if c["name"].lower() == str(name).lower()]
        if hit:
            hit[0].update(over or {})
        elif (over or {}).get("search_url"):
            chans.append(dict({"name": name, "license": "personal",
                               "min_interval": 20, "detail": True}, **over))
    return [c for c in chans if c.get("enabled") is not False]


LICENSE_LABEL = {"public_domain": "公有领域/CC",
                 "personal": "版权未清·仅个人翻唱学习",
                 "user": "群友自发", "unknown": "许可不明"}


def _load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def channels():
    cfg = _load_json(CONFIG_PATH, {})
    if cfg.get("enabled") is False:
        return []
    chans = [dict(c) for c in DEFAULT_CHANNELS]
    for name, over in (cfg.get("channels") or {}).items():
        hit = [c for c in chans if c["name"].lower() == str(name).lower()]
        if hit:
            hit[0].update(over or {})
        elif (over or {}).get("search_url"):
            chans.append(dict({"name": name, "license": "unknown",
                               "min_interval": 20, "detail": True}, **over))
    return [c for c in chans if c.get("enabled") is not False]


def norm_key(title, artist=""):
    s = (artist + " " + title).lower()
    return re.sub(r"[\s\-_·・,，。:：;；!！?？'\"“”‘’()（）\[\]【】《》<>]+", "", s)


def _index():
    idx = _load_json(INDEX_PATH, {})
    idx.setdefault("entries", {})
    idx.setdefault("negative", {})
    idx.setdefault("channel_last", {})
    idx.setdefault("blocked", {})  # 不用复用: {歌名|kind: {hashes:[...]}}
    return idx


def _save_index(idx):
    os.makedirs(os.path.join(CACHE_DIR, "files"), exist_ok=True)
    tmp = INDEX_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(idx, f, ensure_ascii=False, indent=1)
    os.chmod(tmp, 0o600)
    os.replace(tmp, INDEX_PATH)


def _locked(fn):
    os.makedirs(CACHE_DIR, exist_ok=True)
    with open(INDEX_PATH + ".lock", "a+") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        idx = _index()
        out = fn(idx)
        _save_index(idx)
        return out


PROJECT_EXTS = (".vsqx", ".vsq", ".vpr", ".vprx", ".ustx", ".ust", ".svp", ".s5p",
                ".ccs", ".ccst", ".ds", ".musicxml", ".mxl", ".xml", ".acep")

def _kind_of(e):
    return e.get("kind") or ("project" if (e.get("ext") or "") in PROJECT_EXTS else "midi")

def _entry_hash(e):
    return os.path.splitext(os.path.basename(e.get("file") or ""))[0]

def _blocked_hashes(idx, title, kind):
    out = set()
    for base in {norm_key(title), norm_key(alias_title(title))}:
        rec = (idx.get("blocked") or {}).get(base + "|" + kind) or {}
        out.update(rec.get("hashes") or [])
    return out

def _is_blocked(idx, e):
    return _entry_hash(e) in _blocked_hashes(idx, e.get("title") or "",
                                             _kind_of(e))

def is_blocked_data(title, kind, data):
    digest = hashlib.sha256(data or b"").hexdigest()[:16]
    return digest in _blocked_hashes(_index(), title, kind)

def cache_lookup(title, artist="", kind=None):
    idx = _index()
    at = alias_title(title)
    bases = [norm_key(title, artist), norm_key(title),
             norm_key(at, artist), norm_key(at)]
    keys = []
    for b in bases:
        if kind:
            keys.append(b + "|" + kind)
        keys.append(b)  # 旧条目无 kind 后缀
    for key in keys:
        e = idx["entries"].get(key)
        if e and not _is_blocked(idx, e) and (not kind or _kind_of(e) == kind) and os.path.exists(
                os.path.join(CACHE_DIR, e.get("file") or "")):
            return dict(e, cache_key=key)
    nt = norm_key(alias_title(title))
    if len(nt) >= 2:
        for key, e in idx["entries"].items():
            base = key.split("|")[0]
            if not _is_blocked(idx, e) and (not kind or _kind_of(e) == kind) and (nt in base or base in nt) \
                    and os.path.exists(os.path.join(CACHE_DIR, e.get("file") or "")):
                return dict(e, cache_key=key)
    return None

def find_project(title, artist=""):
    """本地工程文件缓存(群友发过/登记的), 翻唱优先于 MIDI:
    工程带逐音符歌词+延音转音, 唱得更准。无工程渠道在线查,
    只查本地; 没有返回 None, 调用方再找 MIDI。"""
    hit = cache_lookup(title, artist, kind="project")
    if not hit:
        return None
    return {"ok": True, "entry": hit, "from_cache": True, "tried": [],
            "path": os.path.join(CACHE_DIR, hit["file"])}


def cache_store(title, artist, data, source, license_tier, track_idx=None,
                track_name="", lyrics_aligned=False, source_url="",
                kind="midi", ext=".mid", has_lyrics=None):
    if not data or len(data) > (MAX_PROJECT_BYTES if kind == "project"
                                 else MAX_MIDI_BYTES):
        return None
    if kind == "midi" and data[:4] != b"MThd":
        return None
    if kind == "project" and ext not in PROJECT_EXTS:
        return None
    digest = hashlib.sha256(data).hexdigest()[:16]
    if digest in _blocked_hashes(_index(), title, kind):
        return None  # 已标记不用复用的同一份, 不再存回
    rel = os.path.join("files", digest + (ext if kind == "project" else ".mid"))
    path = os.path.join(CACHE_DIR, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if not os.path.exists(path):
        with open(path, "wb") as f:
            f.write(data)
        os.chmod(path, 0o600)
    entry = {"title": title, "artist": artist or "", "file": rel,
             "source": source, "license": license_tier,
             "track_idx": track_idx, "track_name": track_name or "",
             "lyrics_aligned": bool(lyrics_aligned), "kind": kind,
             "ext": ext if kind == "project" else ".mid",
             "has_lyrics": bool(has_lyrics) if has_lyrics is not None else bool(lyrics_aligned),
             "source_url": source_url or "", "added_at": int(time.time())}

    def put(idx):
        idx["entries"][norm_key(title, artist) + "|" + kind] = entry
        idx["negative"].pop(norm_key(title, artist), None)
        return entry
    return _locked(put)



# ---------------- 缓存管理: 删/不用复用/恢复/列表 (2026-12-27) ----------------
# 找到的工程/MIDI 不完美不想被复用: 删除=删条目+文件+清负缓存;
# 不用=保留文件但标记 hash, 查找跳过、渠道再下到同一份也拒存;
# 换一份由调用方先 delete(block=True) 再重新找, 同一份不会回来。
# 纯本地同样可用: 全是本地索引操作, 渠道关着也能删/标记,
# 之后发新文件登记即可, 不依赖联网/AI。
def _matching_keys(idx, title, kind=None):
    bases = {norm_key(title), norm_key(alias_title(title))}
    out = []
    for key, e in idx["entries"].items():
        if kind and _kind_of(e) != kind:
            continue
        if key.split("|")[0] in bases or norm_key(e.get("title") or "") in bases \
                or norm_key(alias_title(e.get("title") or "")) in bases:
            out.append(key)
    return out

def cache_list(title=""):
    idx = _index()
    keys = _matching_keys(idx, title) if title else list(idx["entries"])
    out = []
    for key in keys:
        e = dict(idx["entries"][key], cache_key=key,
                 blocked=_is_blocked(idx, idx["entries"][key]))
        out.append(e)
    return sorted(out, key=lambda e: (e.get("title") or "", _kind_of(e)))

def _clear_negative(idx, title):
    bases = {norm_key(title), norm_key(alias_title(title))}
    for key in list(idx["negative"]):
        if key.split("|")[0] in bases:
            idx["negative"].pop(key, None)

def cache_delete(title, kind=None, block=False):
    """删缓存条目+文件(无其他条目引用才删文件), 清负缓存。
    block=True 同时把这份的 hash 记入不用复用名单, 渠道再下到
    同一份拒存。返回被删条目列表。"""
    removed = []
    def fn(idx):
        keys = _matching_keys(idx, title, kind)
        for key in keys:
            e = idx["entries"].pop(key)
            removed.append(dict(e, cache_key=key))
            if block:
                bk = norm_key(title) + "|" + _kind_of(e)
                rec = idx["blocked"].setdefault(bk, {"title": title, "hashes": []})
                h = _entry_hash(e)
                if h and h not in rec["hashes"]:
                    rec["hashes"].append(h)
                rec["at"] = int(time.time())
        _clear_negative(idx, title)
        return removed
    _locked(fn)
    idx = _index()
    still = {e.get("file") for e in idx["entries"].values()}
    for e in removed:
        if e.get("file") and e["file"] not in still:
            try:
                os.remove(os.path.join(CACHE_DIR, e["file"]))
            except OSError:
                pass
    return removed

def cache_block(title, kind=None):
    """不用复用: 文件留着但查找跳过, 恢复后还能用。返回标记条目。"""
    hit = []
    def fn(idx):
        for key in _matching_keys(idx, title, kind):
            e = idx["entries"][key]
            bk = norm_key(title) + "|" + _kind_of(e)
            rec = idx["blocked"].setdefault(bk, {"title": title, "hashes": []})
            h = _entry_hash(e)
            if h and h not in rec["hashes"]:
                rec["hashes"].append(h)
            rec["at"] = int(time.time())
            hit.append(dict(e, cache_key=key))
        _clear_negative(idx, title)
        return hit
    return _locked(fn)

def cache_unblock(title, kind=None):
    """恢复复用: 清掉不用标记(文件还在的立刻能再命中)。"""
    n = [0]
    def fn(idx):
        for key in list(idx["blocked"]):
            base, _, k = key.rpartition("|")
            if base in {norm_key(title), norm_key(alias_title(title))} \
                    and (not kind or k == kind):
                idx["blocked"].pop(key, None)
                n[0] += 1
        _clear_negative(idx, title)
        return n[0]
    return _locked(fn)

def register_user_file(title, path, track_idx=None, track_name="",
                       lyrics_aligned=False):
    """群友发来的 MIDI 唱完登记索引, 下次点唱秒回。
    对方明确说用完删除的, 调用方不要登记。"""
    try:
        data = open(path, "rb").read()
    except Exception:
        return None
    cache_unblock(title, kind="midi")  # 明确发来的文件=有意用这份
    return cache_store(title, "", data, "user", "user",
                       track_idx, track_name, lyrics_aligned)

def register_user_project(title, path, has_lyrics=False):
    """群友发来的工程文件唱完登记索引, 下次翻唱优先于 MIDI 秒回。
    对方明确说用完删除的, 调用方不要登记。"""
    ext = os.path.splitext(path)[1].lower()
    if ext not in PROJECT_EXTS:
        return None
    try:
        data = open(path, "rb").read()
    except Exception:
        return None
    cache_unblock(title, kind="project")
    return cache_store(title, "", data, "user", "user",
                       lyrics_aligned=has_lyrics, kind="project",
                       ext=ext, has_lyrics=has_lyrics)


def _fetch(url, timeout=15, binary=False, limit=None):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read((limit or MAX_MIDI_BYTES) + 1)
    return data if binary else data.decode("utf-8", "ignore")


def _hrefs(page, base_url):
    return [u for u, _ in _links(page, base_url)]


def _links(page, base_url):
    """(url, 锚文本)。详情页 URL 常是 /sequences/123 不带歌名,
    歌名在锚文本里, 只认 URL 会漏掉真结果。"""
    out = []
    for m in re.finditer(
            r'<a\b[^>]*href\s*=\s*["\']([^"\']+)["\'][^>]*>(.*?)</a>',
            page or "", re.I | re.S):
        u = html.unescape(m.group(1)).strip()
        if u and not u.startswith(("#", "javascript:", "mailto:")):
            text = html.unescape(re.sub(r"<[^>]+>", " ", m.group(2)))
            out.append((urllib.parse.urljoin(base_url, u),
                        re.sub(r"\s+", " ", text).strip()))
    if not out:  # 无闭合标签的页面兜底只取 href
        for m in re.finditer(r'href\s*=\s*["\']([^"\']+)["\']',
                             page or "", re.I):
            u = html.unescape(m.group(1)).strip()
            if u and not u.startswith(("#", "javascript:", "mailto:")):
                out.append((urllib.parse.urljoin(base_url, u), ""))
    return out


def _link_score(url, text, title, artist=""):
    return max(_title_match(url, title, artist),
               _title_match(text, title, artist))


def _title_match(url, title, artist=""):
    slug = re.sub(r"[^a-z0-9\u4e00-\u9fff\u3040-\u30ff]+", "",
                   urllib.parse.unquote(url).lower())
    score = 0
    hay = " ".join(title_variants(title)) + " " + artist
    for word in re.findall(r"[a-z0-9]+|[\u4e00-\u9fff\u3040-\u30ff]{2,}",
                           hay.lower()):
        if len(word) >= 2 and word in slug:
            score += len(word)
    return score


def search_channel(chan, title, artist="", fetcher=None):
    """单渠道按需查询: 搜一页 -> 最相关结果 -> detail 再进一层 ->
    下载校验 MThd。返回 (data, url) 或 (None, 原因)。"""
    fetch = fetcher or _fetch
    q = urllib.parse.quote_plus((artist + " " + title).strip())
    url = chan["search_url"].format(q=q)
    try:
        page = fetch(url)
    except Exception as e:
        return None, chan["name"] + " 查询失败(" + type(e).__name__ + ")"
    links = _hrefs(page, url)
    direct = [u for u in links if re.search(r"\.(mid|midi)(\?|$)", u, re.I)]
    cand = [u for u in sorted(direct, key=lambda u: -_title_match(u, title, artist))
            if _title_match(u, title, artist) > 0]
    if not cand and chan.get("detail"):
        detail = [u for u in links
                  if not re.search(r"\.(mid|midi|mp3|pdf|zip)(\?|$)", u, re.I)]
        detail = [u for u in sorted(detail, key=lambda u: -_title_match(u, title, artist))
                  if _title_match(u, title, artist) > 0][:3]
        for durl in detail:
            try:
                dpage = fetch(durl)
            except Exception:
                continue
            dl = [u for u in _hrefs(dpage, durl)
                  if re.search(r"\.(mid|midi)(\?|$)", u, re.I)]
            if dl:
                cand = dl[:1]
                break
    if not cand:
        return None, chan["name"] + " 没搜到匹配结果"
    try:
        data = fetch(cand[0], binary=True)
    except Exception as e:
        return None, chan["name"] + " 下载失败(" + type(e).__name__ + ")"
    if not data or data[:4] != b"MThd" or len(data) > MAX_MIDI_BYTES:
        return None, chan["name"] + " 下到的不是有效 MIDI"
    return data, cand[0]


def _project_ext_of(url):
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    if qs.get("_ext"):
        return qs["_ext"][0].lower()
    path = urllib.parse.unquote(urllib.parse.urlparse(url).path).lower()
    for ext in PROJECT_EXTS + (".zip",):
        if path.endswith(ext):
            return ext
    return ""


def _extract_project(data, ext):
    """下载结果 -> (工程bytes, ext)。zip 里挑工程文件, 无参/base/
    untuned 优先(避套参), 其次歌词向格式 vsqx/ustx/svp 优先。"""
    if ext != ".zip":
        if not data or len(data) > MAX_PROJECT_BYTES:
            return None, ""
        head = data[:64].lstrip().lower()
        if head.startswith(b"<!doctype html") or head.startswith(b"<html"):
            return None, ""
        return data, ext
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except Exception:
        return None, ""
    cands = []
    for info in zf.infolist():
        e = os.path.splitext(info.filename)[1].lower()
        if e in PROJECT_EXTS and info.file_size <= MAX_PROJECT_BYTES:
            name = info.filename.lower()
            score = (0 if re.search(r"无参|base|untuned|untune", name) else 2)
            score += {".vsqx": 0, ".ustx": 0, ".svp": 1, ".ust": 1}.get(e, 2)
            cands.append((score, info, e))
    if not cands:
        return None, ""
    cands.sort(key=lambda x: x[0])
    try:
        return zf.read(cands[0][1]), cands[0][2]
    except Exception:
        return None, ""


def _search_project_once(chan, query, title, artist, fetcher):
    fetch = fetcher or _fetch
    q = urllib.parse.quote_plus((artist + " " + query).strip())
    url = chan["search_url"].format(q=q)
    try:
        page = fetch(url)
    except Exception as e:
        return None, "", chan["name"] + " 查询失败(" + type(e).__name__ + ")"
    if isinstance(page, bytes):
        page = page.decode("utf-8", "ignore")
    links = _links(page, url)
    direct = [(u, t) for u, t in links if _project_ext_of(u)]
    cand = [u for u, t in sorted(
        direct, key=lambda x: -_link_score(x[0], x[1], title, artist))
        if _link_score(u, t, title, artist) > 0]
    if not cand and chan.get("detail"):
        detail = [(u, t) for u, t in links if not _project_ext_of(u)
                  and not re.search(r"\.(mp3|pdf|png|jpg|jpeg|gif)(\?|$)", u, re.I)]
        detail = [u for u, t in sorted(
            detail, key=lambda x: -_link_score(x[0], x[1], title, artist))
            if _link_score(u, t, title, artist) > 0][:3]
        if not detail and _title_match(page, title, artist) > 0:
            detail = [u for u, t in links if re.search(
                r"/(project|sequences|songs|resources)/", u)][:3]
        for durl in detail:
            try:
                dpage = fetch(durl)
            except Exception:
                continue
            if isinstance(dpage, bytes):
                dpage = dpage.decode("utf-8", "ignore")
            dl = [u for u, t in _links(dpage, durl) if _project_ext_of(u)]
            if not dl:
                # Vocaloader 详情页下载是 form GET /sequences/<id>/download?filetype=VSQ
                # 无扩展名, 旧逻辑认不出 (2026-12-27 千本樱真查: 有 VSQ 却没下到)
                for fm in re.finditer(r'<form[^>]+action=["\']([^"\']*download[^"\']*)',
                                      dpage, re.I):
                    fu = urllib.parse.urljoin(durl, html.unescape(fm.group(1)))
                    ft = (urllib.parse.parse_qs(
                        urllib.parse.urlparse(fu).query).get("filetype") or [""])[0]
                    ext = {"VSQ": ".vsq", "VSQX": ".vsqx", "UST": ".ust",
                           "USTX": ".ustx", "SVP": ".svp", "CCS": ".ccs",
                           "VPR": ".vpr"}.get(ft.upper(), "")
                    if ext:
                        dl = [fu + ("&" if "?" in fu else "?") + "_ext=" + ext]
                        break
            if dl:
                cand = sorted(dl, key=lambda u: (
                    0 if re.search(r"无参|base|untuned", urllib.parse.unquote(u), re.I)
                    else 1))[:1]
                break
    if not cand:
        return None, "", chan["name"] + " 没搜到匹配工程"
    try:
        data = fetch(cand[0], binary=True, limit=MAX_PROJECT_BYTES)
    except TypeError:
        data = fetch(cand[0], binary=True)
    except Exception as e:
        return None, "", chan["name"] + " 下载失败(" + type(e).__name__ + ")"
    data, ext = _extract_project(data, _project_ext_of(cand[0]))
    if not data:
        return None, "", chan["name"] + " 下到的不是有效工程文件"
    return data, ext, cand[0]


# ---------------- BowlRoll 专用: cookie+csrf 轻量流程 ----------------
# 探通记录 (2026-12-27 千本桜): 搜索 API 返回 files[] (id/title/
# download_control 标志); 详情页 /file/<id> 的 #initialize 带
# download_control(permission=可下/login/expired)、download_key
# (true=作者设了下载键, 跳过不猜)、csrf_token; 文件名在
# 「ファイル名」行。无键公开文件 POST download-check, 表单
# download_key 为站方 JS 隐藏字段固定值 + csrf_token, 返回
# {status:success,url:一次性下载链接}; 同一 cookie 会话 GET 该
# URL 得文件 (千本桜.zip 内含 .svp 已实测)。一次性 URL 不入库,
# 来源只记详情页。
_BOWL_MMD_WORDS = ("mmd", "モーション", "カメラ", "camera", "motion",
                   "モデル", "ステージ", "エフェクト", "mme", "ポーズ")
_BOWL_PROJ_WORDS = ("ustx", "ust", "vsqx", "vsq", "svp", "ccs", "utau",
                    "vocaloid", "ボカロ", "調声", "歌唱", "工程", "openutau")


class _BowlSession:
    """带 cookie 的轻量会话; fetcher 注入时走 fetcher (自测),
    POST 经 data/headers kwargs 传给 fetcher。"""

    def __init__(self, fetcher=None):
        self.fetcher = fetcher
        self.opener = None
        if fetcher is None:
            cj = http.cookiejar.CookieJar()
            self.opener = urllib.request.build_opener(
                urllib.request.HTTPCookieProcessor(cj))

    def _open(self, url, data=None, binary=False, limit=None):
        p = urllib.parse.urlsplit(url)
        url = urllib.parse.urlunsplit(
            (p.scheme, p.netloc, urllib.parse.quote(p.path), p.query, ""))
        if self.fetcher is not None:
            if data is None:
                return self.fetcher(url, binary=binary, limit=limit)
            return self.fetcher(url, binary=binary, limit=limit, data=data,
                                headers={"Content-Type":
                                         "application/x-www-form-urlencoded"})
        headers = {"User-Agent": "Mozilla/5.0 (compatible; " + UA + ")",
                   "Referer": "https://bowlroll.net/"}
        if data is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            headers["X-Requested-With"] = "XMLHttpRequest"
        req = urllib.request.Request(url, data=data, headers=headers)
        with self.opener.open(req, timeout=30) as r:
            return r.read((limit or MAX_PROJECT_BYTES) + 1)

    def get_text(self, url):
        data = self._open(url, limit=2000000)
        return data.decode("utf-8", "ignore") if isinstance(data, bytes) else data

    def get_binary(self, url, limit=None):
        return self._open(url, binary=True, limit=limit or MAX_PROJECT_BYTES)

    def post_form(self, url, form):
        body = urllib.parse.urlencode(form).encode()
        data = self._open(url, data=body, limit=200000)
        return data.decode("utf-8", "ignore") if isinstance(data, bytes) else data


def _bowl_candidate_score(f, title, artist=""):
    t = (f.get("title") or "").lower()
    score = _title_match(f.get("title") or "", title, artist)
    if score <= 0:
        return -1
    if any(w in t for w in _BOWL_PROJ_WORDS):
        score += 20
    if any(w in t for w in _BOWL_MMD_WORDS):
        score -= 30
    dc = f.get("download_control") or {}
    if dc.get("download_key"):
        score -= 100  # 作者设了下载键, 不猜键
    if dc.get("auth_check"):
        score -= 5
    return score


def _search_bowlroll_once(chan, query, title, artist, session):
    q = urllib.parse.quote_plus((artist + " " + query).strip())
    url = chan["search_url"].format(q=q)
    try:
        payload = json.loads(session.get_text(url))
    except Exception as e:
        return None, "", chan["name"] + " 查询失败(" + type(e).__name__ + ")"
    files = payload.get("files") or [] if isinstance(payload, dict) else []
    cands = sorted((f for f in files
                    if _bowl_candidate_score(f, title, artist) > 0),
                   key=lambda f: -_bowl_candidate_score(f, title, artist))[:6]
    if not cands:
        return None, "", chan["name"] + " 没搜到匹配工程"
    downloads = 0
    for f in cands:
        detail_url = "https://bowlroll.net/file/%s" % f.get("id")
        try:
            page = session.get_text(detail_url)
        except Exception:
            continue
        m = re.search(r'id="initialize"([^>]*)>', page or "")
        init = dict(re.findall(r'data-([a-z0-9_]+)="([^"]*)"',
                               m.group(1))) if m else {}
        if init.get("download_control") != "permission":
            continue  # login/expired: 不绕过
        if str(init.get("download_key")).lower() == "true":
            continue  # 要下载键: 不猜
        fm = re.search(r"ファイル名</dt><dd>([^<]+)</dd>", page or "")
        fname = html.unescape(fm.group(1)).strip() if fm else ""
        ext = os.path.splitext(fname)[1].lower()
        if ext not in PROJECT_EXTS + (".zip",):
            continue
        sm = re.search(r"ファイルサイズ</dt><dd>([\d.]+)\s*(KB|MB|GB)</dd>",
                       page or "", re.I)
        if sm:
            size = float(sm.group(1)) * {"KB": 1024, "MB": 1048576,
                                          "GB": 1073741824}[sm.group(2).upper()]
            if size > MAX_PROJECT_BYTES:
                continue
        if downloads >= 3:
            break
        downloads += 1
        try:
            resp = json.loads(session.post_form(
                "https://bowlroll.net/api/file/%s/download-check" % f.get("id"),
                {"download_key": "bowlroll_download_control_mischievous",
                 "csrf_token": init.get("csrf_token") or ""}))
            if resp.get("status") != "success" or not resp.get("url"):
                continue
            data = session.get_binary(resp["url"])
        except Exception:
            continue
        data, real_ext = _extract_project(data, ext)
        if data:
            return data, real_ext, detail_url
        # zip 里没工程 (多半 MMD 素材): 继续下一候选
    return None, "", chan["name"] + " 没搜到匹配工程"


def search_project_channel(chan, title, artist="", fetcher=None):
    """单工程渠道: 按歌名各写法轮查 (中文/日文/英文), 锚文本和
    URL 都认歌名; 详情页 <=3。返回 (data, ext, url/原因)。"""
    last = ""
    session = _BowlSession(fetcher) if chan.get("kind") == "bowlroll" else None
    for query in title_variants(title):
        if session is not None:
            data, ext, info = _search_bowlroll_once(
                chan, query, title, artist, session)
        else:
            data, ext, info = _search_project_once(
                chan, query, title, artist, fetcher)
        if data:
            return data, ext, info
        last = info
        if "查询失败" in info:
            break  # 站点报错换写法也没用, 别连打
    return None, "", last or (chan["name"] + " 没搜到匹配工程")


def find_project_online(title, artist="", fetcher=None, now=None,
                        force=False, validator=None):
    """工程渠道轮询。validator(data, ext)->bool 判带没带歌词:
    找到无词工程不停, 继续找带词的, 带词优先返回; 都无词才回
    第一份无词的。查询失败/限频不写负缓存 (站点恢复后能再查,
    不被 7 天负缓存挡死)。"""
    now = now or time.time()
    idx = _index()
    neg_key = norm_key(title, artist) + "|project-online"
    neg = idx["negative"].get(neg_key)
    if neg and not force and now - neg.get("at", 0) < NEGATIVE_TTL:
        return {"ok": False, "entry": None, "from_cache": False,
                "tried": neg.get("tried") or [], "negative": True, "path": ""}
    tried = []
    fallback = None
    for chan in project_channels():
        last = float(idx["channel_last"].get("proj:" + chan["name"]) or 0)
        if now - last < float(chan.get("min_interval") or 20):
            tried.append(chan["name"] + " 限频跳过")
            continue
        _locked(lambda i, n=chan["name"]:
                i["channel_last"].__setitem__("proj:" + n, now))
        data, ext, info = search_project_channel(chan, title, artist,
                                                 fetcher=fetcher)
        if not data:
            tried.append(info)
            continue
        if is_blocked_data(title, "project", data):
            tried.append(chan["name"] + " 下到的是已标记不用复用的同一份，跳过")
            continue
        has_lyrics = False
        if validator:
            try:
                has_lyrics = bool(validator(data, ext))
            except Exception:
                has_lyrics = False
        entry = cache_store(title, artist, data, chan["name"],
                            chan.get("license") or "personal",
                            source_url=info, kind="project", ext=ext,
                            has_lyrics=has_lyrics)
        if not entry:
            tried.append(chan["name"] + " 存缓存失败")
            continue
        got = {"ok": True, "entry": entry, "from_cache": False,
               "tried": tried, "has_lyrics": has_lyrics,
               "path": os.path.join(CACHE_DIR, entry["file"])}
        if has_lyrics or not validator:
            return got
        tried.append(chan["name"] + " 工程没歌词，继续找带词的")
        if fallback is None:
            fallback = got
    if fallback:
        fallback["tried"] = tried
        return fallback
    if tried and not any(("限频" in t or "失败" in t) for t in tried):
        _locked(lambda i: i["negative"].__setitem__(
            neg_key, {"at": now, "tried": tried}))
    return {"ok": False, "entry": None, "from_cache": False,
            "tried": tried, "negative": False, "path": ""}


def find_midi(title, artist="", fetcher=None, now=None, force=False,
              skip_cache=False):
    """先本地后渠道。skip_cache=不用本地缓存这次, 直接轮询渠道
    (换一份/不用复用)。{ok, entry, path, from_cache, tried, negative}"""
    now = now or time.time()
    hit = None if skip_cache else cache_lookup(title, artist, kind="midi")
    if hit:
        return {"ok": True, "entry": hit, "from_cache": True, "tried": [],
                "path": os.path.join(CACHE_DIR, hit["file"])}
    idx = _index()
    neg = idx["negative"].get(norm_key(title, artist)) or \
        idx["negative"].get(norm_key(title))
    if neg and not force and now - neg.get("at", 0) < NEGATIVE_TTL:
        return {"ok": False, "entry": None, "from_cache": False,
                "tried": neg.get("tried") or [], "negative": True, "path": ""}
    tried = []
    for chan in channels():
        last = float(idx["channel_last"].get(chan["name"]) or 0)
        if now - last < float(chan.get("min_interval") or 20):
            tried.append(chan["name"] + " 限频跳过")
            continue
        _locked(lambda i, n=chan["name"]: i["channel_last"].__setitem__(n, now))
        data, info = search_channel(chan, alias_title(title), artist, fetcher=fetcher)
        if data and is_blocked_data(title, "midi", data):
            tried.append(chan["name"] + " 下到的是已标记不用复用的同一份，跳过")
            continue
        if data:
            entry = cache_store(title, artist, data, chan["name"],
                                chan.get("license") or "unknown",
                                source_url=info)
            if entry:
                return {"ok": True, "entry": entry, "from_cache": False,
                        "tried": tried,
                        "path": os.path.join(CACHE_DIR, entry["file"])}
            tried.append(chan["name"] + " 存缓存失败")
        else:
            tried.append(info)
    if tried and not any("限频" in t for t in tried):
        _locked(lambda i: i["negative"].__setitem__(
            norm_key(title, artist), {"at": now, "tried": tried}))
    return {"ok": False, "entry": None, "from_cache": False,
            "tried": tried, "negative": False, "path": ""}


def selftest():
    import tempfile
    global CACHE_DIR, INDEX_PATH, CONFIG_PATH
    td = tempfile.mkdtemp()
    CACHE_DIR = os.path.join(td, "midi_cache")
    INDEX_PATH = os.path.join(CACHE_DIR, "index.json")
    CONFIG_PATH = os.path.join(td, "midi_channels.json")
    fake = b"MThd" + b"\x00" * 40
    e = cache_store("东风破", "周杰伦", fake, "user", "user",
                    track_idx=1, track_name="mainline", lyrics_aligned=True)
    assert e and e["license"] == "user"

    def boom(*a, **k):
        raise AssertionError("本地命中不该查渠道")
    r = find_midi("东风破", fetcher=boom)
    assert r["ok"] and r["from_cache"], r

    def fake_fetch(url, binary=False):
        if binary:
            return fake
        if "bitmidi" in url:
            return "<html>no results</html>"
        if "download3" in url:
            return '<a href="/files/hello.mid">Download MIDI</a>'
        return '<a href="/download3-1-hello-world">Hello World</a>'
    r = find_midi("Hello World", fetcher=fake_fetch, now=100000.0)
    assert r["ok"] and not r["from_cache"], r
    assert r["entry"]["source"] == "FreeMidi", r
    assert r["entry"]["license"] == "personal", r
    assert r["tried"] and "BitMidi" in r["tried"][0], r
    r2 = find_midi("Another Song", fetcher=fake_fetch, now=100005.0)
    assert any("限频" in t for t in r2["tried"]), r2
    r3 = find_midi("不存在的歌xyz", fetcher=lambda u, binary=False: "<html></html>",
                   now=200000.0)
    assert not r3["ok"] and len(r3["tried"]) >= 4, r3
    r4 = find_midi("不存在的歌xyz", fetcher=fake_fetch, now=200100.0)
    assert not r4["ok"] and r4.get("negative"), r4
    assert cache_store("x", "", b"not midi", "user", "user") is None
    # 工程优先于 MIDI: 同名两份并存, find_project 命中工程, find_midi 命中 MIDI
    pf = os.path.join(td, "song.vsqx")
    open(pf, "wb").write(b"<vsq4/>fake-project")
    assert register_user_project("东风破", pf, has_lyrics=True)
    fp = find_project("东风破")
    assert fp and fp["entry"]["kind"] == "project" and fp["entry"]["has_lyrics"], fp
    assert find_midi("东风破", fetcher=boom)["entry"].get("kind", "midi") == "midi"
    assert find_project("没这首歌") is None
    # 工程渠道: 搜索页详情->zip解包无参优先, 存 kind=project
    import io as _io, zipfile as _zf
    _buf = _io.BytesIO()
    with _zf.ZipFile(_buf, "w") as _z:
        _z.writestr("senbonzakura tuned.vsqx", b"<vsq4>tuned</vsq4>")
        _z.writestr("senbonzakura base.vsqx", b"<vsq4>base</vsq4>")
    _zip = _buf.getvalue()
    def proj_fetch(url, binary=False, limit=None):
        if binary:
            return _zip
        if "vocaloader" in url and "search" in url:
            return '<a href="/sequences/2332">Senbonzakura</a>'
        if "sequences/2332" in url:
            return '<a href="/files/senbonzakura.zip">Download</a>'
        return "<html>none</html>"
    rp = find_project_online("Senbonzakura", fetcher=proj_fetch, now=300000.0)
    assert rp["ok"] and rp["entry"]["kind"] == "project", rp
    assert rp["entry"]["source"] == "Vocaloader", rp
    assert b"base" in open(rp["path"], "rb").read(), rp
    assert find_project("Senbonzakura")["entry"]["ext"] == ".vsqx"
    # 缓存管理: 不用复用跳过查找/拒存同一份, 恢复后命中, 删除清文件
    assert cache_block("东风破", kind="midi")
    assert find_midi("东风破", fetcher=lambda u, binary=False:
                     "<html></html>", now=400000.0)["ok"] is False
    assert cache_store("东风破", "周杰伦", fake, "user", "user") is None
    assert cache_unblock("东风破", kind="midi") == 1
    assert find_midi("东风破", fetcher=boom)["from_cache"]
    assert cache_list("东风破") and len(cache_list("东风破")) == 2
    removed = cache_delete("东风破", kind="midi", block=True)
    assert len(removed) == 1 and find_project("东风破")  # 工程还在
    assert cache_store("东风破", "", fake, "user", "user") is None
    assert cache_unblock("东风破")
    assert cache_store("东风破", "", fake, "user", "user")
    assert cache_delete("东风破") and not cache_list("东风破")
    # 歌名写法轮查+锚文本认歌名: 中文名查 VSQX.TOP 锚文本命中
    assert title_variants("千本樱")[:3] == ["千本樱", "千本桜", "Senbonzakura"]
    def variant_fetch(url, binary=False, limit=None):
        if binary:
            return _zip
        if "vsqx.top" in url and "%E5%8D%83%E6%9C%AC%E6%A8%B1" in url:
            return '<a href="/project/vn123">千本樱 无参工程</a>'
        if "project/vn123" in url:
            return '<a href="/dl/senbon.zip">下载</a>'
        return "<html>none</html>"
    rv = find_project_online("千本樱", fetcher=variant_fetch, now=500000.0,
                             validator=lambda d, e: True)
    assert rv["ok"] and rv["entry"]["source"] == "VSQX.TOP" and rv["has_lyrics"], rv
    # 无词工程不停: 第一家无词继续找, 带词的优先返回
    def lyrics_fetch(url, binary=False, limit=None):
        if binary:
            return b"<vsq4>lyrics</vsq4>" if "vocaloader" in url else b"<vsq4>nolyric</vsq4>"
        if "vsqx.top" in url:
            return '<a href="/project/vn9">测试歌</a>'
        if "project/vn9" in url:
            return '<a href="/dl/a.vsqx">下载</a>'
        if "vocaloader" in url and "search" in url:
            return '<a href="/sequences/9">测试歌</a>'
        if "sequences/9" in url:
            return '<a href="/dl/b.vsqx">下载</a>'
        return "<html>none</html>"
    rl = find_project_online("测试歌", fetcher=lyrics_fetch, now=600000.0,
                             validator=lambda d, e: b"lyrics" in d)
    assert rl["ok"] and rl["has_lyrics"] and rl["entry"]["source"] == "Vocaloader", rl
    # 查询失败不写负缓存: 站点恢复后能再查
    def fail_fetch(url, binary=False, limit=None):
        raise OSError("down")
    rf = find_project_online("失败歌", fetcher=fail_fetch, now=700000.0)
    assert not rf["ok"] and not rf.get("negative"), rf
    assert not any("失败歌" in k or "失败" in k
                   for k in _index()["negative"]), _index()["negative"]
    # Vocaloader form 下载无扩展名: filetype 认格式 (千本樱 VSQ 真查)
    def form_fetch(url, binary=False, limit=None):
        if binary:
            return b"MThd" + b"\x00" * 40
        if "vocaloader" in url and "search" in url:
            return '<a href="/sequences/3548">千本桜 VSQ</a>'
        if "sequences/3548" in url:
            return '<form action="/sequences/3548/download?filetype=VSQ&_t=1" method="get">'
        return "<html>none</html>"
    rform = find_project_online("千本桜", fetcher=form_fetch, now=800000.0,
                                validator=lambda d, e: e == ".vsq")
    assert rform["ok"] and rform["entry"]["ext"] == ".vsq", rform
    # BowlRoll: JSON 搜索 -> 详情 csrf -> POST download-check -> zip 工程
    # MMD 候选降权/要下载键跳过, 来源只记详情页不记一次性 URL
    _bowl_zip_buf = _io.BytesIO()
    with _zf.ZipFile(_bowl_zip_buf, "w") as _z:
        _z.writestr("senbonzakura.svp", b'{"version":1}')
    _bowl_zip = _bowl_zip_buf.getvalue()
    def bowl_fetch(url, binary=False, limit=None, data=None, headers=None):
        if data is not None:  # POST download-check
            assert b"csrf_token=tok123" in data, data
            assert b"download_key=bowlroll_download_control_mischievous" in data
            return json.dumps({"status": "success",
                               "url": "https://bowlroll.net/file/42/download-execution/x.zip?one_time_key=secret"})
        if binary:
            return _bowl_zip
        if "search-by-keyword-files" in url:
            return json.dumps({"status": "success", "files": [
                {"id": 41, "title": "千本桜 カメラモーション",
                 "download_control": {"download_key": 0, "auth_check": 0}},
                {"id": 43, "title": "千本桜 UST",
                 "download_control": {"download_key": 1, "auth_check": 0}},
                {"id": 42, "title": "千本桜",
                 "download_control": {"download_key": 0, "auth_check": 0}}]})
        if url.endswith("/file/42"):
            return ('<div id="initialize" data-download_control="permission" '
                    'data-download_key="false" data-csrf_token="tok123"></div>'
                    '<dt>ファイル名</dt><dd>千本桜.zip</dd>'
                    '<dt>ファイルサイズ</dt><dd>260 KB</dd>')
        return "<html>none</html>"
    _bowl_chan = [c for c in project_channels() if c["name"] == "BowlRoll"][0]
    _bd, _be, _bi = search_project_channel(_bowl_chan, "千本桜",
                                           fetcher=bowl_fetch)
    assert _bd and _be == ".svp" and _bi.endswith("/file/42"), (_be, _bi)
    assert "one_time_key" not in _bi
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump({"enabled": False}, f)
    assert channels() == [] and project_channels() == []
    print("midi_channels selftest ok")


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "selftest":
        selftest()
    elif len(sys.argv) > 2 and sys.argv[1] == "find":
        print(json.dumps(find_midi(sys.argv[2],
                                   sys.argv[3] if len(sys.argv) > 3 else ""),
                         ensure_ascii=False, indent=1))
    else:
        print("usage: midi_channels.py selftest | find <歌名> [歌手]")
