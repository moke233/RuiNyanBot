#!/usr/bin/env python3
"""外网查询模块（第一批复刻）：B站链接解析 + 以图搜图/搜番。

用法（协调者在 qq.mjs 串行合并调用，本模块只提供 CLI）:
  python3 batch1_ext.py bili  --ctx '<json>' --arg '<含B站链接的文本>'
  python3 batch1_ext.py sauce --ctx '<json>' --arg '<可空>'
  ctx: {platform, group_key, uid, name, image_path(本地图,可空), image_url(可空)}
输出: 一行 JSON {ok:true,text,image_path?,cached?} / {ok:false,error}
      error 为可直接发群的大白话；接口失败明说，不编结果。

口径:
  - bili: 只解析 bilibili.com/video/BV... 与 b23.tv 短链（防 SSRF，短链跳转
    只跟随到 *.bilibili.com；裸 BV 号也接受）。调 B站公开接口
    api.bilibili.com/x/web-interface/view 拿标题/UP主/时长/播放/简介，
    封面下到 data/batch1/img/<BV>.<ext>。同 BV 缓存 24h 不重复请求；
    限频每群每分钟 <=3 次外部请求（缓存命中不计数；b23 短链因解析前
    不知 BV，先占一个限频名额再查缓存）。
  - sauce: 优先 trace.moe 搜番（免 key，番名/集数/时间点/相似度）；
    SauceNAO 需环境变量 SAUCENAO_API_KEY，未配时明说降级、不假装查过；
    trace 相似度 <87% 或 trace 失败时再尝试 ascii2d（被站点验证拦就
    明说，不绕验证）。图片哈希缓存 24h；限频每群每分钟 <=3 次
    （缓存命中不计数）。image_path 只接受 ~/workspace 或 /tmp 下的
    真图片文件（文件头校验），防把任意本地文件上传外站；
    image_url 不由本机下载（防 SSRF），只把 URL 交给 trace.moe 等
    服务端去取，并拒绝 localhost/内网 IP 字面量。
  - 不带任何凭证（SauceNAO key 只从环境变量读、不落盘不回显）、
    不绕风控/验证、正常 UA、单请求超时 8 秒。
  - 缓存与限频状态同存 data/batch1_ext_cache.json，权限 0600，
    文件锁保护并发读写。
"""
import argparse
import fcntl
import hashlib
import html
import ipaddress
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root
DATA = os.path.join(ROOT, "data")
CACHE_F = os.path.join(DATA, "batch1_ext_cache.json")
LINK_AUTO_F = os.path.join(DATA, "link_auto_parse.json")
IMG_DIR = os.path.join(DATA, "batch1", "img")
TIMEOUT = 8
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")
BILI_CACHE_TTL = 24 * 3600
SAUCE_CACHE_TTL = 24 * 3600
RATE_LIMIT = 3          # 每群每分钟外部请求上限（bili / sauce 各自计）
RATE_WINDOW = 60
MAX_CACHE_ENTRIES = 500
MAX_IMAGE_BYTES = 15 * 1024 * 1024


class ExtError(Exception):
    """可直接发群的失败说明。"""


class TransientError(ExtError):
    """连接被掐断类瞬时失败（可重试一次；超时/风控不算）。"""


def emit(obj):
    print(json.dumps(obj, ensure_ascii=False))


# ---------------------------------------------------------------- 状态/缓存
def _empty_state():
    return {"bili": {}, "sauce": {}, "rate": {}}


def _load_state():
    try:
        with open(CACHE_F, encoding="utf-8") as f:
            st = json.load(f)
        if not isinstance(st, dict):
            return _empty_state()
        for k in ("bili", "sauce", "rate"):
            if not isinstance(st.get(k), dict):
                st[k] = {}
        return st
    except Exception:
        # 缓存文件损坏/不存在：当空缓存重建（只是缓存+限频，不丢用户数据）
        return _empty_state()


def _save_state(st):
    os.makedirs(DATA, exist_ok=True)
    tmp = f"{CACHE_F}.tmp.{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    os.replace(tmp, CACHE_F)
    os.chmod(CACHE_F, 0o600)


def _prune(st, now):
    for key, ts_list in list(st["rate"].items()):
        kept = [t for t in ts_list if isinstance(t, (int, float))
                and now - t < RATE_WINDOW]
        if kept:
            st["rate"][key] = kept
        else:
            del st["rate"][key]
    for section, ttl in (("bili", BILI_CACHE_TTL), ("sauce", SAUCE_CACHE_TTL)):
        entries = st[section]
        for k in [k for k, v in entries.items()
                  if not isinstance(v, dict) or now - v.get("ts", 0) >= ttl]:
            del entries[k]
        if len(entries) > MAX_CACHE_ENTRIES:
            oldest = sorted(entries, key=lambda k: entries[k].get("ts", 0))
            for k in oldest[:len(entries) - MAX_CACHE_ENTRIES]:
                del entries[k]


def state_update(fn):
    """持文件锁执行 fn(state)->(result, dirty)，dirty 时落盘。"""
    os.makedirs(DATA, exist_ok=True)
    lock_f = CACHE_F + ".lock"
    fd = os.open(lock_f, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        os.chmod(lock_f, 0o600)
        with os.fdopen(fd, "r+") as lf:
            fcntl.flock(lf, fcntl.LOCK_EX)
            st = _load_state()
            _prune(st, time.time())
            result, dirty = fn(st)
            if dirty:
                _save_state(st)
            return result
    except ExtError:
        raise
    except Exception as e:
        raise ExtError(f"本地缓存状态读写失败（{type(e).__name__}），这次没查成。")


def group_key_of(ctx):
    gk = str(ctx.get("group_key") or "").strip()
    if gk:
        return gk[:200]
    platform = str(ctx.get("platform") or "").strip()
    uid = str(ctx.get("uid") or "").strip()
    if platform or uid:
        return f"{platform}:{uid}"[:200]
    return "global"


def cache_lookup_and_reserve(section, cache_key, rate_key, ttl):
    """原子地：查缓存（命中直接回、不占限频）或占一个限频名额。

    返回 ("hit", entry) / ("miss", None) / ("limited", wait_seconds)。
    """
    now = time.time()

    def fn(st):
        entry = st[section].get(cache_key) if cache_key else None
        if entry and now - entry.get("ts", 0) < ttl:
            img = entry.get("image_path")
            if not img or os.path.isfile(img):
                return ("hit", entry), True
        ts_list = st["rate"].get(rate_key, [])
        if len(ts_list) >= RATE_LIMIT:
            wait = max(1, int(RATE_WINDOW - (now - min(ts_list))) + 1)
            return ("limited", wait), True
        ts_list.append(now)
        st["rate"][rate_key] = ts_list
        return ("miss", None), True

    return state_update(fn)


def cache_store(section, cache_key, text, image_path=None):
    def fn(st):
        st[section][cache_key] = {
            "ts": time.time(), "text": text,
            **({"image_path": image_path} if image_path else {}),
        }
        return None, True

    try:
        state_update(fn)
    except ExtError:
        pass  # 缓存写失败不影响本次已拿到的结果


def rate_limited_result(cmd_label, wait):
    return {"ok": False,
            "error": f"{cmd_label}查得太频繁了，这个群每分钟最多查 "
                     f"{RATE_LIMIT} 次，约 {wait} 秒后再试。"}


# ---------------------------------------------------------------- HTTP 基础
class _GuardedRedirect(urllib.request.HTTPRedirectHandler):
    """只跟随跳转到白名单域名后缀，防短链/接口把请求带去别处。"""

    def __init__(self, allowed_suffixes):
        self.allowed = tuple(allowed_suffixes)

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        host = (urllib.parse.urlparse(newurl).hostname or "").lower()
        if not any(host == s or host.endswith("." + s) for s in self.allowed):
            raise ExtError(f"跳转到了非预期域名（{host or '未知'}），已停下没跟。")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def http_request(url, allowed_suffixes, data=None, headers=None,
                 max_bytes=2 * 1024 * 1024, method=None):
    """返回 (status, final_url, body)。HTTP 错误状态也返回 body 供解析。"""
    hdrs = {"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    opener = urllib.request.build_opener(_GuardedRedirect(allowed_suffixes))
    try:
        with opener.open(req, timeout=TIMEOUT) as resp:
            body = resp.read(max_bytes + 1)
            return resp.status, resp.geturl(), body[:max_bytes]
    except urllib.error.HTTPError as e:
        try:
            body = e.read(max_bytes + 1)[:max_bytes]
        except Exception:
            body = b""
        return e.code, e.geturl() or url, body
    except ExtError:
        raise
    except Exception as e:
        reason = getattr(e, "reason", e)
        if isinstance(reason, TimeoutError) or "timed out" in str(reason):
            raise ExtError(f"请求超时（{TIMEOUT} 秒没等到回应），接口没通。")
        if type(reason).__name__ in ("IncompleteRead", "RemoteDisconnected",
                                     "ConnectionResetError", "BrokenPipeError"):
            raise TransientError(
                f"网络请求失败（{type(reason).__name__}），接口没通。")
        raise ExtError(f"网络请求失败（{type(reason).__name__}），接口没通。")


def multipart_body(fields, file_field=None, filename=None,
                   file_bytes=None, file_type="application/octet-stream"):
    boundary = "----batch1ext" + uuid.uuid4().hex
    parts = []
    for name, value in fields.items():
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; "
            f'name="{name}"\r\n\r\n{value}\r\n'.encode())
    if file_field is not None:
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; "
            f'name="{file_field}"; filename="{filename}"\r\n'
            f"Content-Type: {file_type}\r\n\r\n".encode())
        parts.append(file_bytes)
        parts.append(b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def fmt_count(n):
    try:
        n = int(n)
    except (TypeError, ValueError):
        return "未知"
    if n >= 100_000_000:
        return f"{n / 100_000_000:.1f}亿".replace(".0亿", "亿")
    if n >= 10_000:
        return f"{n / 10_000:.1f}万".replace(".0万", "万")
    return str(n)


def fmt_duration(sec):
    try:
        sec = int(sec)
    except (TypeError, ValueError):
        return "未知"
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def clean_text(s, limit):
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", str(s or ""))
    s = re.sub(r"\n{3,}", "\n\n", s).strip()
    return s[:limit] + ("…" if len(s) > limit else "")


# ---------------------------------------------------------------- B站解析
BV_RE = re.compile(r"(?<![0-9A-Za-z/])BV[0-9A-Za-z]{10}(?![0-9A-Za-z])")
BILI_URL_RE = re.compile(
    r"(?:https?://)?(?:www\.|m\.)?bilibili\.com/(?:[a-zA-Z-]+/)?video/"
    r"(BV[0-9A-Za-z]{10})")
B23_RE = re.compile(r"(?:https?://)?b23\.tv/([0-9A-Za-z]+)")


def extract_bili_target(arg):
    """返回 ("bv", bvid) / ("b23", code) / (None, None)，按出现顺序取第一个。"""
    candidates = []
    m = BILI_URL_RE.search(arg)
    if m:
        candidates.append((m.start(), "bv", m.group(1)))
    m = B23_RE.search(arg)
    if m:
        candidates.append((m.start(), "b23", m.group(1)))
    if not candidates:
        m = BV_RE.search(arg)
        if m:
            candidates.append((m.start(), "bv", m.group(0)))
    if not candidates:
        return None, None
    candidates.sort()
    return candidates[0][1], candidates[0][2]


def resolve_b23(code):
    status, final_url, _ = http_request(
        f"https://b23.tv/{code}", ["bilibili.com", "b23.tv"],
        headers={"Accept": "text/html"}, max_bytes=64 * 1024)
    m = BILI_URL_RE.search(final_url or "")
    if m:
        return m.group(1)
    m = BV_RE.search(final_url or "")
    if m and "bilibili.com" in (final_url or ""):
        return m.group(0)
    raise ExtError("这个 b23.tv 短链跳转后不是B站视频页，解析不了。")


def download_cover(bvid, pic_url):
    """封面下到 data/batch1/img/，失败返回 None（不拖垮文字解析）。"""
    if not pic_url:
        return None
    url = pic_url if pic_url.startswith("http") else "https:" + pic_url
    url = url.replace("http://", "https://", 1)
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    if not (host.endswith(".hdslb.com") or host.endswith(".bilibili.com")
            or host in ("hdslb.com", "bilibili.com")):
        return None
    try:
        status, _, body = http_request(
            url, ["hdslb.com", "bilibili.com"],
            headers={"Referer": f"https://www.bilibili.com/video/{bvid}"},
            max_bytes=5 * 1024 * 1024)
    except ExtError:
        return None
    if status != 200 or len(body) < 100:
        return None
    ext = ".jpg"
    if body[:8] == b"\x89PNG\r\n\x1a\n":
        ext = ".png"
    elif body[:4] == b"RIFF" and body[8:12] == b"WEBP":
        ext = ".webp"
    elif body[:3] != b"\xff\xd8\xff":
        return None
    os.makedirs(IMG_DIR, exist_ok=True)
    path = os.path.join(IMG_DIR, bvid + ext)
    tmp = path + f".tmp.{os.getpid()}"
    with open(tmp, "wb") as f:
        f.write(body)
    os.replace(tmp, path)
    return path


def fetch_bili(bvid):
    api = ("https://api.bilibili.com/x/web-interface/view?bvid="
           + urllib.parse.quote(bvid))
    status, _, body = http_request(
        api, ["bilibili.com"],
        headers={"Referer": f"https://www.bilibili.com/video/{bvid}",
                 "Accept": "application/json"})
    if status == 412:
        raise ExtError("B站接口返回 412（请求被拦/疑似风控），这次解析失败，"
                       "不绕风控，稍后再试。")
    if status != 200:
        raise ExtError(f"B站接口返回 HTTP {status}，这次解析失败。")
    try:
        payload = json.loads(body.decode("utf-8", "replace"))
    except Exception:
        raise ExtError("B站接口返回的不是正常数据，这次解析失败。")
    if payload.get("code") != 0 or not isinstance(payload.get("data"), dict):
        msg = clean_text(payload.get("message") or "未知错误", 60)
        raise ExtError(f"B站没查到这个视频（{msg}），链接可能失效或BV号不对。")
    d = payload["data"]
    title = clean_text(d.get("title"), 120) or "（无标题）"
    owner = clean_text((d.get("owner") or {}).get("name"), 60) or "未知UP主"
    stat = d.get("stat") or {}
    lines = [
        f"📺 《{title}》",
        f"UP主：{owner}｜时长 {fmt_duration(d.get('duration'))}"
        f"｜播放 {fmt_count(stat.get('view'))}"
        f"｜弹幕 {fmt_count(stat.get('danmaku'))}"
        f"｜点赞 {fmt_count(stat.get('like'))}",
    ]
    desc = clean_text(d.get("desc"), 240)
    if desc and desc != "-":
        lines.append("简介：" + desc.replace("\n", " "))
    lines.append(f"https://www.bilibili.com/video/{bvid}")
    image_path = download_cover(bvid, d.get("pic") or "")
    if not image_path:
        lines.append("（封面图没下下来，先看文字版）")
    return "\n".join(lines), image_path


def _cached_bili_result(entry, bvid):
    result = {"ok": True, "text": entry.get("text", ""), "bvid": bvid,
              "cached": True}
    if entry.get("image_path"):
        result["image_path"] = entry["image_path"]
    return result


def cmd_bili(ctx, arg):
    # 自动解析开关(2026-12-20主人定: 链接自动解析默认关, 按群开;
    # /B站解析 开|关|状态, 主人/管理员/信任名单可改)
    a = (arg or "").strip()
    if a in ("开", "开启", "关", "关闭", "状态"):
        gk = group_key_of(ctx)
        try:
            with open(LINK_AUTO_F, encoding="utf-8") as f:
                cfg = json.load(f)
        except Exception:
            cfg = {}
        groups = cfg.get("bili_enabled_groups") or []
        if a == "状态":
            on = gk in groups
            return {"ok": True, "text": "B站链接自动解析：" + ("开" if on else "关（默认）")
                    + "。显式 /B站解析 链接 一直可用"
                    + ("" if on else "；主人/管理员发 /B站解析 开 可开启自动解析") + "。"}
        if not (ctx.get("rule_break") or ctx.get("is_admin") or ctx.get("is_owner")):
            return {"ok": False, "error": "自动解析开关只有主人/管理员能改。"}
        if a in ("开", "开启"):
            if gk not in groups: groups.append(gk)
        else:
            groups = [g for g in groups if g != gk]
        cfg["bili_enabled_groups"] = groups
        tmp = LINK_AUTO_F + f".tmp.{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False)
        os.chmod(tmp, 0o600); os.replace(tmp, LINK_AUTO_F)
        return {"ok": True, "text": "B站链接自动解析已" + ("开启，本群发B站链接会自动解析。" if a in ("开","开启") else "关闭，发链接不会自动解析，显式 /B站解析 链接 仍可用。")}
    kind, value = extract_bili_target(arg or "")
    if kind is None:
        return {"ok": False,
                "error": "没找到B站视频链接。发 bilibili.com/video/BV… "
                         "或 b23.tv 短链给我解析（只解析B站域名）。"}
    rate_key = f"bili:{group_key_of(ctx)}"
    if kind == "b23":
        # 解析短链本身就是外部请求：先占限频名额，拿到 BV 后再查缓存
        status, wait = cache_lookup_and_reserve(
            "bili", None, rate_key, BILI_CACHE_TTL)
        if status == "limited":
            return rate_limited_result("B站链接", wait)
        try:
            bvid = resolve_b23(value)
        except ExtError as e:
            return {"ok": False, "error": f"B站短链解析失败：{e}"}
        # 已占名额，只查缓存不再计数
        def peek(st):
            entry = st["bili"].get(bvid)
            if entry and time.time() - entry.get("ts", 0) < BILI_CACHE_TTL:
                img = entry.get("image_path")
                if not img or os.path.isfile(img):
                    return entry, True
            return None, True
        entry = state_update(peek)
        if entry:
            return _cached_bili_result(entry, bvid)
    else:
        bvid = value
        status, entry = cache_lookup_and_reserve(
            "bili", bvid, rate_key, BILI_CACHE_TTL)
        if status == "hit":
            return _cached_bili_result(entry, bvid)
        if status == "limited":
            return rate_limited_result("B站链接", entry)
    try:
        text, image_path = fetch_bili(bvid)
    except ExtError as e:
        return {"ok": False, "error": str(e)}
    cache_store("bili", bvid, text, image_path)
    result = {"ok": True, "text": text, "bvid": bvid}
    if image_path:
        result["image_path"] = image_path
    return result


# ---------------------------------------------------------------- 以图搜图
IMAGE_MAGIC = [
    (b"\xff\xd8\xff", "image/jpeg", ".jpg"),
    (b"\x89PNG\r\n\x1a\n", "image/png", ".png"),
    (b"GIF87a", "image/gif", ".gif"),
    (b"GIF89a", "image/gif", ".gif"),
    (b"BM", "image/bmp", ".bmp"),
]


def sniff_image(data):
    for magic, mime, ext in IMAGE_MAGIC:
        if data.startswith(magic):
            return mime, ext
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp", ".webp"
    return None, None


def load_local_image(path):
    real = os.path.realpath(os.path.expanduser(path))
    allowed_roots = [os.path.realpath(os.path.expanduser("~/workspace")),
                     os.path.realpath("/tmp")]
    if not any(real == r or real.startswith(r + os.sep)
               for r in allowed_roots):
        raise ExtError("图片路径不在允许目录里（只收 workspace/tmp 下的图），"
                       "这次没搜。")
    if not os.path.isfile(real):
        raise ExtError("没找到这张图的本地文件，这次没搜成。")
    if os.path.getsize(real) > MAX_IMAGE_BYTES:
        raise ExtError("图太大了（超过 15MB），换张小点的再搜。")
    with open(real, "rb") as f:
        data = f.read(MAX_IMAGE_BYTES + 1)
    mime, ext = sniff_image(data)
    if not mime:
        raise ExtError("这个文件看着不是图片（jpg/png/gif/webp/bmp），没搜。")
    return data, mime, ext


def validate_image_url(url):
    p = urllib.parse.urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise ExtError("图片链接不是正常的 http/https 地址，这次没搜。")
    if p.username or p.password:
        raise ExtError("图片链接里带账号信息，不收这种链接。")
    host = p.hostname.lower()
    if host == "localhost" or host.endswith(".local"):
        raise ExtError("图片链接指向本机/内网地址，不搜这种。")
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local \
                or ip.is_reserved or ip.is_multicast:
            raise ExtError("图片链接指向内网地址，不搜这种。")
    except ValueError:
        pass  # 普通域名
    return url


def fmt_episode(ep):
    if ep is None or ep == "":
        return "集数未知"
    if isinstance(ep, list):
        vals = [str(int(x)) if float(x).is_integer() else str(x)
                for x in ep if x is not None]
        return "第" + "-".join(vals) + "集" if vals else "集数未知"
    try:
        f = float(ep)
        return f"第{int(f)}集" if f.is_integer() else f"第{f}集"
    except (TypeError, ValueError):
        return f"第{ep}集"


def fmt_timestamp(sec):
    try:
        sec = int(float(sec))
    except (TypeError, ValueError):
        return "时间未知"
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def title_from_filename(filename, anilist_id):
    """从 trace.moe 返回的发布文件名里清洗番名（多为罗马音/英文名）。"""
    name = re.sub(r"\.[0-9A-Za-z]{2,4}$", "", str(filename or ""))
    name = re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", name)
    name = name.replace("_", " ")
    name = re.sub(r"\s*-\s*(?:EP?\s*)?\d{1,4}(?:\.\d+)?\s*$", "", name,
                  flags=re.I)
    name = re.sub(r"\s+", " ", name).strip(" -")
    if name:
        return name
    return f"AniList #{anilist_id}" if anilist_id else "未知番名"


def search_trace(image_bytes, mime, ext, image_url):
    """返回 (lines, top_similarity)。失败抛 ExtError。"""
    # 不带 anilistInfo：实测带它的较大响应在本机出口 consistently 被掐断
    # (IncompleteRead)，番名改从返回文件名清洗 + 附 AniList 链接核对
    base = "https://api.trace.moe/search?cutBorders"
    if image_bytes is not None:
        # trace.moe 支持 raw 图片字节直传，免 multipart
        def do_request():
            return http_request(
                base, ["trace.moe"], data=image_bytes,
                headers={"Content-Type": mime, "Accept": "application/json"},
                method="POST")
    else:
        url = base + "&url=" + urllib.parse.quote(image_url, safe="")

        def do_request():
            return http_request(
                url, ["trace.moe"], headers={"Accept": "application/json"})
    try:
        status, _, raw = do_request()
    except TransientError:
        # 连接被掐断时重试一次（实测该接口偶发 IncompleteRead）；
        # 超时/限流/额度类不重试，免得白等或多烧额度
        status, _, raw = do_request()
    try:
        payload = json.loads(raw.decode("utf-8", "replace"))
    except Exception:
        payload = {}
    if status == 402:
        raise ExtError("trace.moe 免费额度用完了，这次搜番没查成。")
    if status == 429:
        raise ExtError("trace.moe 那边限流了（429），稍等一会儿再搜。")
    if status == 413:
        raise ExtError("图太大了，trace.moe 不收（413）。")
    if status != 200 or payload.get("error"):
        detail = clean_text(payload.get("error") or f"HTTP {status}", 80)
        raise ExtError(f"trace.moe 搜番失败（{detail}）。")
    results = payload.get("result") or []
    if not results:
        raise ExtError("trace.moe 没搜到匹配的番剧画面。")
    lines, seen, top_sim = [], set(), 0.0
    for r in results:
        anilist = r.get("anilist")
        if isinstance(anilist, dict):
            anilist_id = anilist.get("id")
            title_obj = anilist.get("title") or {}
            title = (title_obj.get("native") or title_obj.get("romaji")
                     or title_obj.get("english"))
            if not title:
                title = title_from_filename(r.get("filename"), anilist_id)
        else:
            anilist_id = anilist
            title = title_from_filename(r.get("filename"), anilist_id)
        ep = r.get("episode")
        key = (anilist_id, json.dumps(ep, ensure_ascii=False))
        if key in seen:
            continue
        seen.add(key)
        sim = float(r.get("similarity") or 0)
        top_sim = max(top_sim, sim)
        line = (f"{len(lines) + 1}. 《{clean_text(title, 80)}》"
                f"{fmt_episode(ep)} {fmt_timestamp(r.get('from'))} 处，"
                f"相似度 {sim * 100:.1f}%")
        if not lines and anilist_id:
            line += f"\n   https://anilist.co/anime/{anilist_id}"
        lines.append(line)
        if len(lines) >= 3:
            break
    return lines, top_sim


def search_saucenao(image_bytes, mime, ext, image_url, api_key):
    """返回结果行列表（可空）。失败抛 ExtError。key 不落盘不回显。"""
    fields = {"output_type": "2", "api_key": api_key, "numres": "3"}
    if image_bytes is not None:
        body, ctype = multipart_body(
            fields, file_field="file", filename="image" + ext,
            file_bytes=image_bytes, file_type=mime)
    else:
        fields["url"] = image_url
        body, ctype = multipart_body(fields)
    status, _, raw = http_request(
        "https://saucenao.com/search.php", ["saucenao.com"], data=body,
        headers={"Content-Type": ctype, "Accept": "application/json"},
        method="POST")
    try:
        payload = json.loads(raw.decode("utf-8", "replace"))
    except Exception:
        payload = {}
    header = payload.get("header") or {}
    if status != 200 or (header.get("status", 0) not in (0, None)
                         and not payload.get("results")):
        msg = clean_text(header.get("message") or f"HTTP {status}", 80)
        raise ExtError(f"SauceNAO 查询失败（{msg}）。")
    lines = []
    for r in payload.get("results") or []:
        sim = float((r.get("header") or {}).get("similarity") or 0)
        if sim < 40:
            continue
        data = r.get("data") or {}
        title = clean_text(data.get("title") or data.get("source")
                           or "未知标题", 80)
        ext_urls = data.get("ext_urls") or []
        link = ext_urls[0] if ext_urls else ""
        lines.append(f"- 《{title}》相似度 {sim:.1f}%"
                     + (f"\n  {link}" if link else ""))
        if len(lines) >= 2:
            break
    return lines


class _DetailLinkParser(HTMLParser):
    """收集 ascii2d 结果区（detail-box）里的外链，忽略导航链接。"""

    def __init__(self):
        super().__init__()
        self.depth = 0
        self.links = []
        self._href = None
        self._text = []

    def handle_starttag(self, tag, attrs):
        attr = dict(attrs)
        if tag == "div":
            if self.depth > 0:
                self.depth += 1
            elif "detail-box" in (attr.get("class") or ""):
                self.depth = 1
        elif tag == "a" and self.depth > 0:
            self._href = attr.get("href") or ""
            self._text = []

    def handle_endtag(self, tag):
        if tag == "div" and self.depth > 0:
            self.depth -= 1
        elif tag == "a" and self._href is not None:
            text = html.unescape("".join(self._text)).strip()
            self.links.append((self._href, text))
            self._href = None

    def handle_data(self, data):
        if self._href is not None:
            self._text.append(data)


def search_ascii2d(image_bytes, mime, ext, image_url):
    """返回结果行列表（可空）。被验证拦/失败抛 ExtError，不绕验证。"""
    if image_bytes is not None:
        body, ctype = multipart_body(
            {}, file_field="file", filename="image" + ext,
            file_bytes=image_bytes, file_type=mime)
        status, _, raw = http_request(
            "https://ascii2d.net/search/file", ["ascii2d.net"], data=body,
            headers={"Content-Type": ctype, "Accept": "text/html"},
            method="POST")
    else:
        url = ("https://ascii2d.net/search/url/"
               + urllib.parse.quote(image_url, safe=""))
        status, _, raw = http_request(
            url, ["ascii2d.net"], headers={"Accept": "text/html"})
    text = raw.decode("utf-8", "replace")
    if status in (403, 503) or "Just a moment" in text \
            or "challenges.cloudflare.com" in text:
        raise ExtError("ascii2d 被站点验证拦了，没查成（不绕验证）。")
    if status != 200:
        raise ExtError(f"ascii2d 返回 HTTP {status}，没查成。")
    parser = _DetailLinkParser()
    try:
        parser.feed(text)
    except Exception:
        raise ExtError("ascii2d 返回页面解析不了，没查成。")
    lines, seen = [], set()
    for href, label in parser.links:
        if not href.startswith(("http://", "https://")):
            continue
        host = (urllib.parse.urlparse(href).hostname or "").lower()
        if host.endswith("ascii2d.net") or href in seen:
            continue
        seen.add(href)
        label = clean_text(label, 60)
        lines.append(f"- {label + ' ' if label else ''}{href}")
        if len(lines) >= 3:
            break
    return lines


def cmd_sauce(ctx, arg):
    image_path = str(ctx.get("image_path") or "").strip()
    image_url = str(ctx.get("image_url") or "").strip()
    if not image_url and arg and re.match(r"https?://\S+$", arg.strip()):
        image_url = arg.strip()
    image_bytes = mime = ext = None
    try:
        if image_path:
            image_bytes, mime, ext = load_local_image(image_path)
            cache_key = "file:" + hashlib.sha256(image_bytes).hexdigest()
        elif image_url:
            validate_image_url(image_url)
            cache_key = "url:" + hashlib.sha256(
                image_url.encode()).hexdigest()
        else:
            return {"ok": False,
                    "error": "没收到图。把图发出来再喊我搜图/搜番。"}
    except ExtError as e:
        return {"ok": False, "error": str(e)}

    sauce_key = os.environ.get("SAUCENAO_API_KEY", "").strip()
    # key 有无会影响文案（降级说明），分开缓存免得配了 key 还回旧降级文案
    cache_key += ":key1" if sauce_key else ":key0"
    rate_key = f"sauce:{group_key_of(ctx)}"
    status, entry = cache_lookup_and_reserve(
        "sauce", cache_key, rate_key, SAUCE_CACHE_TTL)
    if status == "hit":
        return {"ok": True, "text": entry.get("text", ""), "cached": True}
    if status == "limited":
        return rate_limited_result("搜图", entry)

    # trace.moe 与 SauceNAO（若配了 key）并行；ascii2d 看 trace 结果再决定
    trace_lines, trace_sim, trace_err = None, 0.0, None
    sauce_lines, sauce_err = None, None
    with ThreadPoolExecutor(max_workers=2) as pool:
        fut_trace = pool.submit(search_trace, image_bytes, mime, ext,
                                image_url or None)
        fut_sauce = (pool.submit(search_saucenao, image_bytes, mime, ext,
                                 image_url or None, sauce_key)
                     if sauce_key else None)
        try:
            trace_lines, trace_sim = fut_trace.result()
        except ExtError as e:
            trace_err = str(e)
        if fut_sauce is not None:
            try:
                sauce_lines = fut_sauce.result()
            except ExtError as e:
                sauce_err = str(e)

    ascii_lines, ascii_err, ascii_tried = None, None, False
    if trace_err or trace_sim < 0.87:
        ascii_tried = True
        try:
            ascii_lines = search_ascii2d(image_bytes, mime, ext,
                                         image_url or None)
        except ExtError as e:
            ascii_err = str(e)

    sections = ["🔍 搜图/搜番结果"]
    if trace_lines:
        if trace_sim >= 0.90:
            head = "【trace.moe 搜番】基本对上了："
        elif trace_sim >= 0.87:
            head = "【trace.moe 搜番】比较像，参考一下："
        else:
            head = ("【trace.moe 搜番】相似度不高，可能不是番剧截图、"
                    "没真对上，仅供参考：")
        sections.append(head + "\n" + "\n".join(trace_lines))
    elif trace_err:
        sections.append(f"【trace.moe 搜番】{trace_err}")

    if sauce_key:
        if sauce_lines:
            sections.append("【SauceNAO 原图出处】\n" + "\n".join(sauce_lines))
        elif sauce_err:
            sections.append(f"【SauceNAO】{sauce_err}")
        else:
            sections.append("【SauceNAO】没查到像的原图出处。")
    else:
        sections.append("【SauceNAO】未配 api key，这次没查插画原图出处"
                        "（降级：只给了上面的搜番"
                        + ("和 ascii2d 尝试" if ascii_tried else "")
                        + "结果）。")

    if ascii_tried:
        if ascii_lines:
            sections.append("【ascii2d】\n" + "\n".join(ascii_lines))
        elif ascii_err:
            sections.append(f"【ascii2d】{ascii_err}")
        else:
            sections.append("【ascii2d】没查到像的结果。")

    if not trace_lines and not sauce_lines and not ascii_lines:
        reasons = [f"{label}：{err}" for label, err in
                   (("trace.moe", trace_err), ("SauceNAO", sauce_err),
                    ("ascii2d", ascii_err)) if err]
        if not sauce_key:
            reasons.append("SauceNAO 未配 api key（降级，没查原图出处）")
        return {"ok": False,
                "error": "这张图没搜出结果：" + "；".join(reasons)
                         + "。换张清晰点的番剧截图再试。"}

    text = "\n".join(sections)
    cache_store("sauce", cache_key, text)
    return {"ok": True, "text": text}


# ---------------------------------------------------------------- 入口
def main(argv=None):
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("cmd", nargs="?", default="")
    parser.add_argument("--ctx", default="{}")
    parser.add_argument("--arg", default="")
    parser.add_argument("rest", nargs="*")
    args = parser.parse_args(argv)
    try:
        ctx = json.loads(args.ctx) if args.ctx else {}
        if not isinstance(ctx, dict):
            raise ValueError
    except Exception:
        emit({"ok": False, "error": "参数错误：--ctx 不是合法 JSON 对象。"})
        return 0
    arg = args.arg or " ".join(args.rest)
    try:
        if args.cmd == "bili":
            emit(cmd_bili(ctx, arg))
        elif args.cmd == "sauce":
            emit(cmd_sauce(ctx, arg))
        else:
            emit({"ok": False,
                  "error": "用法：batch1_ext.py bili|sauce "
                           "--ctx '<json>' --arg '<参数>'"})
    except ExtError as e:
        emit({"ok": False, "error": str(e)})
    except Exception as e:
        emit({"ok": False,
              "error": f"外网查询模块出错（{type(e).__name__}），这次没查成。"})
    return 0


if __name__ == "__main__":
    sys.exit(main())
