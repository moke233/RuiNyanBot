#!/usr/bin/env python3
"""cookie 网页版档对话 provider：通用框架 + 一站示例适配器规格。

不限于某一家：每站一个适配器（豆包 / 元宝 / Kimi / DeepSeek 网页 /
千问等按需加），使用者自己填 cookie 存本地私有配置，统一
messages 进、回复出。没有 function calling，靠 prompts/ 的催眠词
（身份标签协议 + [[action:...]] 动作标记）模拟指令解析，
本地 action_parse.py 解析校验兜底。

红线（写死在框架里，不要绕）：
- 默认关。配置里 enabled 不打开，任何调用直接报错。
- 实验性质：网页版接口随时会变，cookie 会过期，账号有被风控/
  封号风险；用可牺牲的小号、低频使用，别拿主力号试。
- 限频防刷：两次调用至少间隔 min_interval_seconds（默认 8 秒）。
- 遇验证码/风控/登录失效：立刻停下如实报错（kind=risk/expired），
  不绕过、不换号硬冲、不自动重试。
- cookie 只存本地私有配置（见 docs/private-overlay.md），不进仓、
  不进日志、不回显。

上下文本地拼接：身份标签（base.format_tagged_message）+ 历史窗口；
会话可复用（同一群复用同一网页会话 id），历史太长时本地摘要重置：
把旧历史压成一段本地摘录、开新会话，避免上下文无限膨胀。

本文件只给框架骨架与一站示例适配器的规格/请求组装骨架，
示例站未真机验证（端点、字段名都是占位符），不要拿它直接登录任何站；
真接哪站，由使用者按该站当前网页请求自己填并验证。

离线自测（假 transport，不联网、不登录）：
  python3 providers/cookie_web.py --selftest
"""
import base64
import copy
import hashlib
import json
import os
import re
import shlex
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

try:
    from .base import ChatProvider, ProviderError, RateLimiter
except ImportError:
    import os
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from base import ChatProvider, ProviderError, RateLimiter

# 响应里出现这些词，大概率是验证码/风控/登录墙：停下报错，不绕过。
RISK_MARKERS = ("验证码", "captcha", "人机验证", "安全验证",
                "访问过于频繁", "操作太频繁", "账号异常", "风险",
                "rgv587_flag", "aliyun_waf")
EXPIRED_MARKERS = ("请先登录", "登录已过期", "未登录", "login required")



# ---- cURL 粘贴解析：Cookie 头 / completion URL / curl 命令 ----
# 使用者不用再逐个字段抄：浏览器开发者工具里对 completion 请求
# 「复制为 cURL」cURL贴进配置 paste 字段（或存 providers/paste.txt，
# 或直接贴进 cookie 字段），这里自动拆 cookie / 签名 query / 签名头。
# 只解析、不回显；解析结果只进内存配置，不落日志。
_PASTE_QUERY_KEYS = ("msToken", "a_bogus", "device_id", "web_id")
_PASTE_HEADER_KEYS = {
    "user-agent": "User-Agent", "referer": "Referer",
    "origin": "Origin", "accept-language": "Accept-Language",
    # 元宝 QIMEI 签名全套（缺任一都可能回「服务繁忙」）：
    # X-Uskey/X-Bus-Params-Md5/X-Timestamp 是一组动态值，
    # X-HY92/X-HY93/X-device-id 是设备指纹，cURL里有就全带上。
    "x-uskey": "X-Uskey", "x-bus-params-md5": "X-Bus-Params-Md5",
    "x-timestamp": "X-Timestamp",
    "x-hy92": "X-HY92", "x-hy93": "X-HY93",
    "x-device-id": "X-device-id", "x-agentid": "X-Agentid",
    "x-agent-id": "X-Agentid", "x-traceparent": "X-Traceparent",
    "x-webversion": "x-webversion", "x-commit-tag": "x-commit-tag",
    "x-input-type": "X-Input-Type",
    "x-event-input-type": "X-Event-Input-Type",
    "chat_version": "chat_version",
    "x-ds-pow-response": "X-Ds-Pow-Response",
    "bx-ua": "bx-ua", "bx-umidtoken": "bx-umidtoken",
    "sec-ch-ua": "sec-ch-ua", "sec-ch-ua-mobile": "sec-ch-ua-mobile",
    "sec-ch-ua-platform": "sec-ch-ua-platform",
    # 豆包浏览器原请求带的 fetch 元数据头：缺了可能被当非浏览器
    # 浏览器 fetch 元数据头，原样保留
    "sec-fetch-dest": "sec-fetch-dest",
    "sec-fetch-mode": "sec-fetch-mode",
    "sec-fetch-site": "sec-fetch-site",
    "last-event-id": "last-event-id",
    "agw-js-conv": "Agw-Js-Conv",
}
# cURL头泛保留时绝不带上的：逐跳头/长度由发送层自己算，
# accept-encoding 带上会让站点回 gzip/br、urllib 解不了；
# cookie/authorization 单独拆、content-type 由各站适配器定
# （元宝建会话 json、聊天 text/plain，贴的是哪个请求都不能串）。
_PASTE_HEADER_DROP = {
    "host", "content-length", "connection", "accept-encoding",
    "cookie", "authorization", "content-type", "accept",
    "priority", "te", "upgrade-insecure-requests",
}
# 元宝 QIMEI 必备头（小写名），probe/诊断只报认到哪几个、不回显值
# 真机 api/chat cURL里不一定有 x-hy92（有 x-hy93/x-device-id
# 就够指纹），必备只算动态三件套 + 设备指纹，hy92 有就带上。
YUANBAO_QIMEI_HEADERS = ("x-uskey", "x-bus-params-md5", "x-timestamp",
                         "x-hy93", "x-device-id")
# unsigned 对照路去掉的整套 QIMEI 头（动态三件套+设备指纹，
# hy92 有也一起去）：旧签名绑请求/过期时带上反而被拒，
# 只靠 cookie 试一条对照路（同千问去 bx-* 的判读法）。
YUANBAO_QIMEI_DROP = frozenset(YUANBAO_QIMEI_HEADERS + ("x-hy92",))
_PASTE_SITE_HOSTS = (("doubao.com", "doubao"),
                     ("yuanbao.tencent.com", "yuanbao"),
                     ("kimi.com", "kimi"), ("moonshot.cn", "kimi"),
                     ("deepseek.com", "deepseek"),
                     ("qwen.ai", "qwen"), ("qianwen.com", "qwen"))


def _paste_site(url):
    host = urllib.parse.urlparse(url).netloc.lower()
    for suffix, site in _PASTE_SITE_HOSTS:
        if host == suffix or host.endswith("." + suffix):
            return site
    return ""

def _migrated_local_file(base, new_name, legacy_name):
    """session/state 新命名 session.<site>.local.json：新文件优先，
    只有旧文件时复制迁移（0600）后用新名，旧文件保留不删。"""
    new = os.path.join(base, new_name)
    legacy = os.path.join(base, legacy_name)
    if not os.path.exists(new) and os.path.exists(legacy):
        try:
            import shutil
            shutil.copyfile(legacy, new)
            os.chmod(new, 0o600)
        except OSError:
            return legacy
    return new


def _paste_from_url(url, out):
    # 原请求 query 尽量cURL保留（aid/fp/设备参数等都可能被站点校验，
    # 只挑签名四件套会和浏览器请求对不上）；只进内存配置不回显。
    parsed = urllib.parse.urlparse(url)
    # cURL URL 路径单独记下（只路径不带 query）：适配器写死的
    # endpoint 与浏览器实际路径对不上时（如 /samantha/chat/
    # completion vs /chat/completion）站点只回 invalid param，
    # probe 诊断要能看出复制的到底是哪个请求。
    if parsed.path and parsed.path != "/":
        out["_paste_url_path"] = parsed.path
    if parsed.scheme in ("http", "https") and parsed.netloc:
        out["_paste_origin"] = f"{parsed.scheme}://{parsed.netloc}"
    qs = urllib.parse.parse_qs(parsed.query)
    for k, vals in qs.items():
        # cmd cURL 的 ^ 转义残留：URL 末尾 ^" 、参数间 ^& 拆完
        # 值尾巴会多一个 ^（如 chat_id=xxx^），真发出去和 body
        # 里的同名字段对不上、站点直接判 Bad_Request，剥掉。
        k = k.strip().lstrip("^")
        v = vals[0].rstrip("^") if vals else ""
        if k and v and len(v) <= 512:
            out["extra_query"][k] = v
    site = _paste_site(url)
    if site:
        out["site"] = site


def _clean_header_name(raw):
    """头名清洗：cmd cURL 分词残留的 ^ / 引号 / 反斜杠剥掉，
    只留合法头名字符。^X-Exp-Params 这类残留名真发出去是
    非法头，站点可能整请求判不合规回「无法回答」。"""
    name = str(raw or "").strip().strip("'\"^\\").strip()
    name = re.sub(r"[^A-Za-z0-9_-]", "", name)  # 下划线不能剥：chat_version 剥成 chatversion 会和真头并存重复发
    return name


def _set_extra_header(out, name, value):
    """extra_headers 按清洗后头名大小写不敏感去重写入：
    同一头只留一份（后写覆盖），不许 X-Foo 与 ^X-Foo 并存。"""
    clean = _clean_header_name(name)
    if not clean or value in (None, ""):
        return
    headers = out.setdefault("extra_headers", {})
    for k in list(headers):
        if _clean_header_name(k).lower() == clean.lower():
            del headers[k]
    headers[clean] = value


def clean_extra_headers(headers):
    """配置里手填/旧解析的 extra_headers 同样清洗去重。"""
    out = {"extra_headers": {}}
    for k, v in (headers or {}).items():
        if v not in (None, ""):
            _set_extra_header(out, k, str(v))
    return out["extra_headers"]


def _paste_from_header(line, out):
    if ":" not in line:
        return
    raw_name, value = line.split(":", 1)
    # cmd/shlex 拆坏时头名可能带残留引号/脱字符（"x-uskey），先剥干净
    name = raw_name.strip().strip("'\"^\\").strip().lower()
    value = value.strip().strip("'\"^").strip()
    # cmd 的 ^\^" / ^" 与 bash 的 \" 是引号转义，还原成普通引号
    value = value.replace('^\\^"', '"').replace('^"', '"') \
        .replace('\\"', '"').rstrip("^").strip().strip("'\"").strip()
    if name in ("content-type", "accept") and value:
        # 原请求的 Content-Type/Accept 单独记下（不进 extra_headers
        # 免得建会话/聊天串）：元宝聊天真机是 text/plain 还是 json
        # 以cURL为准，别写死猜——猜错网关可能直接 HTTP 400 空响应
        out[name.replace("-", "_")] = value
        return
    if not value or len(value) > 4096 or (
            name in _PASTE_HEADER_DROP
            and name not in ("cookie", "authorization")):
        if name == "cookie" and _looks_like_cookie(value):
            out["cookie"] = _clean_cookie(value)
        elif name == "authorization" and value:
            out["auth_token"] = re.sub(r"(?i)^bearer\s+", "", value)
        return
    if name == "cookie":
        if _looks_like_cookie(value):
            out["cookie"] = _clean_cookie(value)
    elif name == "authorization":
        out["auth_token"] = re.sub(r"(?i)^bearer\s+", "", value)
    elif name in ("x-agentid", "x-agent-id"):
        # 值可能带 /后缀，只取斜杠前段当 agentId，头也归一成同一值
        agent = value.split("/", 1)[0].strip()
        if agent and not _is_placeholder(agent):
            out["agent_id"] = agent
            _set_extra_header(out, "X-Agentid", value)
    elif name in _PASTE_HEADER_KEYS:
        _set_extra_header(out, _PASTE_HEADER_KEYS[name], value)
    elif re.match(r"^(x-|bx-)[a-z0-9-]+$", name):
        # 其余 x-* 签名/版本头cURL泛保留：白名单漏一个就可能被
        # 站点判「服务繁忙」，新版加头不用再改代码才认。
        # 头名必须清洗（raw_name 可能带 ^ 残留）且去重。
        _set_extra_header(out, raw_name, value)


def _is_placeholder(value):
    v = str(value or "").strip().strip("'\"").strip()
    return (not v or v.upper().startswith("YOUR_")
            or "YOUR_COOKIE" in v.upper() or v in ("...", "xxx", "XXX"))


def _looks_like_cookie(value):
    """cookie 候选校验：name=value(; name=value)*，不带引号/括号/
    空格分词。cURL fetch/PowerShell 误拆出的垃圾不算 cookie，
    不能覆盖使用者单独填好的 cookie 字段。"""
    v = str(value or "").strip().strip("'\"").strip()
    if _is_placeholder(v) or any(c in v for c in '{}()"\'\n\r\t'):
        return False
    parts = [p.strip() for p in v.split(";") if p.strip()]
    if parts and all(re.match(r"^[^=\s;]+=[^;]*$", p) for p in parts):
        return True
    # 裸 token（如 Kimi 只填 JWT）也认：无空格/引号/括号的一串
    return bool(re.match(r"^[A-Za-z0-9._\-+/=]{8,}$", v))


def _clean_cookie(value):
    v = re.sub(r"(?i)^cookie\s*[:=]\s*", "",
               str(value or "").strip()).strip().strip("'\"^").strip()
    return v if _looks_like_cookie(v) else ""


# 7338286299411103781 是豆包图片/扩展 bot（公开逆向资料
# EXTENSION_BOT_ID），不是主聊天 bot。主聊天也要带 bot_id，
# 只是真值在网页 completion 请求体 client_meta 里、随账号/
# 会话走，没有通用默认值：硬塞扩展 bot 会话不进历史
# （ACK conversation_id 恒 0 临时会话），不带则回
# 710020202 common invalid param（2026-12-25 真机两头都
# 验过）。所以 bot_id 只能从cURL请求体抽、或使用者在私有
# 配置里填；抽不到就提示重新复制 cURL，不塞扩展 bot 假装。
# 常量只供识别旧配置/错复制的扩展 bot 请求。
DOUBAO_EXTENSION_BOT_ID = "7338286299411103781"
DOUBAO_DEFAULT_BOT_ID = DOUBAO_EXTENSION_BOT_ID


def _paste_bot_id(text, out):
    """从cURL请求体里捞 bot_id（豆包 client_meta.bot_id）。

    只贴 URL/Cookie 时没有；复制为 cURL 的 cURL带 --data-raw，
    bot_id 为空时站点回 invalid param，所以必须带上。兼容
    JSON、bash 的 \\" 转义、cmd 的 ^" 转义（Chrome Copy as
    cURL (cmd) 就是这种，之前漏了 ^ 没认到）和 PowerShell
    形状。字段名 bot_id/botId 都认，空值跳过。不回显值。"""
    t = (text or "").replace('^\\^"', '"') \
        .replace('^"', '"').replace('\\"', '"')
    for m in re.finditer(
            r"(?:bot_id|botId|assistant_id)[\\^\"']*\s*[:=]"
            r"\s*[\\^\"']*([0-9A-Za-z_\-]{6,})", t):
        if not _is_placeholder(m.group(1)):
            out["bot_id"] = m.group(1)
            return

def _paste_doubao_context(text, out):
    """从cURL捞豆包已有会话 conversation_id/last_section_id。

    在网页已有会话里复制 completion cURL时，请求体
    client_meta 带真 conversation_id（非 0）与
    last_section_id，Referer 是 /chat/<id>。捞到就直接
    复用那个会话续聊，不新建。"""
    t = (text or "").replace('^\\^"', '"') \
        .replace('^\\"', '"').replace('^"', '"') \
        .replace('\\"', '"')
    if not out.get("conversation_id"):
        m = re.search(r'conversation_id"?\s*[:=]\s*"?(\d{6,})', t)
        if m and m.group(1) != "0":
            out["conversation_id"] = m.group(1)
    if not out.get("section_id"):
        m = re.search(r'last_section_id"?\s*[:=]\s*"?(\d{6,})', t)
        if m and m.group(1) != "0":
            out["section_id"] = m.group(1)


def _paste_agent_id(text, out):
    """从cURL里捞元宝 agentId：请求体 agentId、Referer 的
    /chat/<agentId>、或 X-Agentid 头（头在 _paste_from_header
    已处理）。贴的是 create/chat 请求时带的是使用者自己那个
    agent，不捞就会用适配器默认 agentId、和 cookie 账号对不上
    也可能回「服务繁忙」。兼容 cmd ^" / bash \\" 转义。不回显。"""
    if out.get("agent_id"):
        return
    t = (text or "").replace('^"', '"').replace('\\"', '"')
    m = re.search(r'(?:agentId|agent_id)"?\s*[:=]\s*"'
                  r'([0-9A-Za-z_\-]{4,})"', t)
    if not m:
        m = re.search(r"yuanbao\.tencent\.com/chat/"
                      r"([0-9A-Za-z_\-]{4,})", t)
    if m and not _is_placeholder(m.group(1)):
        out["agent_id"] = m.group(1)


def _paste_yuanbao_context(text, out):
    """从cURL捞元宝 conversationId 与 chatModelId。

    复制的是 api/chat/<对话id> 请求时，签名是为那一发准备的：
    必须复用同一 conversationId 只发 chat 一发，不能先拿同一组
    签名去 conversation/create 建新会话再发 chat——签名被用两次/
    会话对不上，站点就回「抱歉，我无法回答这个问题」。
    chatModelId 同理用cURL里的（浏览器当前选的模型），别拿
    适配器默认 hunyuan_omnipotent 和 agent/会话模型设置打架。
    plugin 与 chatModelExtInfo 内层 modelId 也一并捞：真机
    plugin="Adaptive"、chatModelId=hunyuan_omnipotent、
    ext modelId=hunyuan_gpt_175B_0404，三者不是一回事。"""
    # cmd 真机转义有 ^" 与 ^\^"（chatModelExtInfo 内层）两种，
    # 先还原再捞；正则再放宽允许键/冒号/值之间残留 ^ \ "，
    # 免得cURL明明有 chatModelId 却报 model=默认
    t = (text or "").replace('^\\^"', '"').replace('^"', '"') \
        .replace('\\"', '"')
    esc = r'[\\^"\'\s]*'
    if not out.get("conversation_id"):
        m = re.search(r"yuanbao\.tencent\.com/api/chat/"
                      r"([0-9A-Za-z_\-]{4,})", t) or re.search(
            r'(?:conversationId|conversation_id)' + esc +
            r'[:=]' + esc + r'([0-9A-Za-z_\-]{4,})', t)
        if m and not _is_placeholder(m.group(1)):
            out["conversation_id"] = m.group(1)
    if not out.get("model"):
        m = re.search(r'chatModelId' + esc + r'[:=]' + esc +
                      r'([0-9A-Za-z_\-]{2,})', t)
        if m and not _is_placeholder(m.group(1)):
            out["model"] = m.group(1)
    if not out.get("plugin"):
        m = re.search(r'plugin' + esc + r'[:=]' + esc +
                      r'([0-9A-Za-z_\-]{2,})', t)
        if m and not _is_placeholder(m.group(1)):
            out["plugin"] = m.group(1)
    if not out.get("ext_model_id"):
        i = t.find("chatModelExtInfo")
        if i >= 0:
            m = re.search(r'modelId' + esc + r'[:=]' + esc +
                          r'([0-9A-Za-z_\-]{2,})', t[i:])
            if m and not _is_placeholder(m.group(1)):
                out["ext_model_id"] = m.group(1)


def _paste_kimi_chat_id(text, out):
    """从cURL捞 Kimi chat_id（在已有会话里续聊时请求体带的）。

    复制的是续聊那一发的 Chat 请求时，cURL里就有当前会话 id，
    捞到直接复用、不用再新建一个会话；复制的是新会话第一发
    时没有，靠响应 chat.id 落盘复用（见 KimiAdapter）。
    Connect 分帧二进制经 cmd 转义后 chat_id 字样仍在，正则
    裸扫即可；空值跳过。不回显。"""
    if out.get("chat_id"):
        return
    t = (text or "").replace('^\\^"', '"').replace('^"', '"') \
        .replace('\\"', '"')
    m = re.search(r'(?:chat_id|chatId)"?\s*[:=]\s*"'
                  r'([0-9A-Za-z_\-]{8,})"', t)
    if m and not _is_placeholder(m.group(1)):
        out["chat_id"] = m.group(1)


def _paste_kimi_scenario(text, out):
    """从cURL捞 Kimi scenario（Chat 请求体里的 SCENARIO_*）。

    适配器默认 SCENARIO_K2D5 是旧逆向形状；站点换 scenario 时
    cURL里带的是浏览器当前值，捞到就用cURL的，别拿默认值打架。
    请求体是 Connect 分帧二进制、cmd 转义后 scenario 字样仍在，
    正则裸扫即可。不回显。"""
    if out.get("scenario"):
        return
    m = re.search(r"\b(SCENARIO_[A-Z0-9_]{2,})\b", text or "")
    if m:
        out["scenario"] = m.group(1)


def _paste_kimi_tokens(text, out):
    """从cURL/JSON 捞 Kimi access+refresh token 对。

    access JWT 只活约 15 分钟，refresh JWT 在浏览器
    localStorage 的 refresh_token 里（不在 Chat 请求cURL里、
    也不在 cookie 里），401 时靠它换新 access。使用者在
    Kimi 页面控制台复制
    JSON.stringify({access_token:localStorage.getItem(
    'access_token'),refresh_token:localStorage.getItem(
    'refresh_token')}) 的结果cURL贴 paste.txt，或在配置里
    单独填 refresh_token，都认；值只进本地私有配置、不回显。
    cookie 里若带 kimi-auth-refresh/refresh_token 也捞。"""
    t = (text or "").replace('^\\^"', '"').replace('^"', '"') \
        .replace('\\"', '"')
    if not out.get("auth_token"):
        m = re.search(r'(?i)(?:access_token|accessToken)"?\s*[:=]\s*"'
                      r'([A-Za-z0-9._\-+/=]{8,})"', t)
        if m and not _is_placeholder(m.group(1)):
            out["auth_token"] = m.group(1)
    if not out.get("refresh_token"):
        m = re.search(r'(?i)(?:refresh_token|refreshToken)"?\s*[:=]\s*"'
                      r'([A-Za-z0-9._\-+/=]{8,})"', t)
        if not m:
            m = re.search(r'(?i)(?:kimi-auth-refresh|refresh_token)='
                          r'([A-Za-z0-9._\-+/=]{8,})', t)
        if m and not _is_placeholder(m.group(1)):
            out["refresh_token"] = m.group(1)


def _paste_scan_kv_headers(text, out):
    """fetch/PowerShell 形状里 "x-...": "..." / "x-..."="..."
    的头逐个捞（cURL只拆 cookie 会把 QIMEI 签名头全丢）。"""
    for m in re.finditer(
            r"""(?i)["']((?:x-|bx-)[a-z0-9-]+|user-agent|referer|"""
            r"""origin|chat_version|authorization)["']"""
            r"""\s*[:=]\s*["']([^"']+)["']""",
            text or ""):
        _paste_from_header(f"{m.group(1)}: {m.group(2)}", out)


_PASTE_KNOWN_SIG_HEADERS = (
    "x-uskey", "x-bus-params-md5", "x-timestamp", "x-hy92", "x-hy93",
    "x-device-id", "x-agentid", "x-agent-id", "x-webversion",
    "x-commit-tag", "x-traceparent", "bx-ua", "bx-umidtoken",
    "x-ds-pow-response")


def _paste_scan_curl_headers(text, out):
    """不依赖 shlex 分词、直接正则扫cURL里的 -H/--header 头。

    cmd cURL 里 sec-ch-ua 的 ^\\^" 转义、请求体里的单引号都会把
    shlex 拆错位：前面几个头认到了、后面的 QIMEI 签名头cURL丢，
    probe 就报「签名参数=无」。所以每次都全量扫一遍合并，
    不能只在 extra_headers 全空时才兜底。大小写、-H 后无空格、
    --header=、cmd ^" 包裹都认；最后再按已知签名头名裸扫一遍，
    任何形状里只要出现 x-uskey: 值 就能捞到。只报名不回显。"""
    t = text or ""
    for pat in (r'(?i)(?:-H|--header)\s*=?\s*"([A-Za-z][\w-]*\s*:[^"]*)"',
                r"(?i)(?:-H|--header)\s*=?\s*'([A-Za-z][\w-]*\s*:[^']*)'",
                r'(?i)(?:-H|--header)\s*=?\s*\^"([A-Za-z][\w-]*\s*:[^^]*)',
                r'(?i)(?:-H|--header)([A-Za-z][\w-]*:[^\s"\']+)'):
        for m in re.finditer(pat, t):
            _paste_from_header(m.group(1), out)
    for m in re.finditer(
            r"(?i)\b(" + "|".join(_PASTE_KNOWN_SIG_HEADERS) +
            r")\s*[:=]\s*\\?\^?[\"']?([A-Za-z0-9%._\-+/=]{2,})", t):
        _paste_from_header(f"{m.group(1)}: {m.group(2)}", out)
    # Authorization 裸扫兜底：Kimi Chat 请求鉴权全靠 Bearer JWT，
    # shlex/cmd 转义拆错位时头可能丢，cURL里只要出现
    # authorization: Bearer <token> 任何形状都要捞到（不回显值）。
    # 已有 auth_token 时不覆盖（前面正经头解析的更可信）。
    if not out.get("auth_token"):
        m = re.search(r"(?i)\bauthorization\b[^A-Za-z0-9._\-]{0,8}"
                      r"bearer\s+([A-Za-z0-9._\-+/=]{8,})", t)
        if m and not _is_placeholder(m.group(1)):
            out["auth_token"] = m.group(1)


def _body_template_ok(obj):
    # 放宽：候选本来就只来自 --data*/fetch body，形状沾边就认，
    # 宁可认到再在适配器里校验，也别退回猜形状。
    if not isinstance(obj, dict) or not obj:
        return False
    keys = set(obj)
    if keys & {"prompt", "chatModelId", "client_meta", "messages",
               "option", "ext", "conversation_id", "content",
               "text", "query", "input", "model"}:
        return True
    return len(keys) >= 3


def _shell_token(t, i):
    """从 i 处读一个 shell 参数（单/双引号、$'..'、cmd ^ 转义、
    PowerShell 反引号转义、bash '\\'' 拼单引号），返回 (值, 结束位)。
    读不出返回 (None, i)。"""
    n = len(t)
    while i < n and t[i] in " \t\r\n":
        i += 1
    if i >= n:
        return None, i
    # 续行符跳过
    if t[i] in "\\^`" and i + 1 < n and t[i + 1] in "\r\n":
        return _shell_token(t, i + 2)
    out = []
    while i < n:
        c = t[i]
        if c in " \t\r\n":
            break
        if c == "$" and i + 1 < n and t[i + 1] == "'":
            i += 2
            while i < n and t[i] != "'":
                if t[i] == "\\" and i + 1 < n:
                    esc = {"n": "\n", "t": "\t", "r": "\r",
                           "'": "'", "\\": "\\", '"': '"'}
                    if t[i + 1] == "u" and i + 5 < n:
                        try:
                            out.append(chr(int(t[i + 2:i + 6], 16)))
                            i += 6
                            continue
                        except ValueError:
                            pass
                    out.append(esc.get(t[i + 1], t[i + 1]))
                    i += 2
                else:
                    out.append(t[i]); i += 1
            i += 1  # 收尾单引号
            continue
        if c == "'":
            i += 1
            while i < n and t[i] != "'":
                out.append(t[i]); i += 1
            i += 1
            continue
        if c == '"':
            i += 1
            while i < n and t[i] != '"':
                if t[i] == "^" and i + 1 < n:
                    # cmd 转义：^" 是字面引号、^^ 是 ^、^{ 等还原
                    nxt = t[i + 1]
                    if nxt == '"':
                        out.append('"'); i += 2; continue
                    if nxt in "^{}\\[\\],:&|<>%":
                        out.append(nxt); i += 2; continue
                if t[i] == "`" and i + 1 < n:
                    # PowerShell 转义：`" `$ ``
                    out.append(t[i + 1]); i += 2; continue
                if t[i] == "\\" and i + 1 < n and \
                        t[i + 1] in '"\\$`':
                    out.append(t[i + 1]); i += 2; continue
                out.append(t[i]); i += 1
            i += 1
            continue
        if c == "\\" and i + 1 < n:
            out.append(t[i + 1]); i += 2; continue
        if c == "^" and i + 1 < n and t[i + 1] not in "\r\n":
            out.append(t[i + 1]); i += 2; continue
        out.append(c); i += 1
    return "".join(out), i


def _body_candidates(t):
    """cURL里所有像请求体的候选字符串：curl 数据参数、fetch body、
    PowerShell -Body、JSON.stringify({...})。"""
    cands = []
    for m in re.finditer(
            r"(?i)(?:--data(?:-raw|-binary|-ascii|-urlencode)?"
            r"|--form-string|-d|-Body)\b\s*=?", t):
        val, _ = _shell_token(t, m.end())
        if val:
            cands.append(val)
        # cmd ^" 包裹不是真引号：JSON 字符串里的空格会把 token
        # 截断，整段尾巴也当候选（_try_body_json 还原 ^ 转义后
        # raw_decode 容忍尾随参数）
        tail = t[m.end():].strip()
        if tail:
            cands.append(tail)
    # fetch / Invoke-WebRequest: "body": "..." / body: `...`
    for m in re.finditer(r"(?i)[\"']?body[\"']?\s*[:=]\s*", t):
        i = m.end()
        if t.startswith("JSON.stringify", i):
            j = t.find("{", i)
            if j >= 0:
                cands.append(t[j:])
            continue
        if i < len(t) and t[i] in "\"'`":
            # JS 字符串：用 json 解双引号串，单引号/反引号手工还原
            q = t[i]
            if q == '"':
                try:
                    val, _ = json.JSONDecoder().raw_decode(t[i:])
                    if isinstance(val, str):
                        cands.append(val)
                    continue
                except ValueError:
                    pass
            val, _ = _shell_token(t, i)
            if val:
                cands.append(val)
        elif i < len(t) and t[i] == "{":
            cands.append(t[i:])
    return cands


def _body_variants(s):
    variants = [s]
    # Chrome Copy as cURL (cmd) 真机形状：外层 ^" 包裹，JSON 内层
    # 引号是 ^\^"（cmd 还原成 \"，Windows 参数解析再还原成 "），
    # { } , [ ] 等是 ^{ ^} ^, ^[ ^]。先把 ^\^" 还原成真引号，
    # 再全量 ^X -> X；字符串内层转义引号 ^\^\^" 经此变 \"，正好。
    if '^\\^"' in s:
        v = s.replace('^\\^"', '"')
        variants.append(re.sub(r"\^(.)", r"\1", v, flags=re.S))
    # cmd ^ 转义残留
    v = s.replace("^^", "\x00").replace('^\\^"', '\\"') \
        .replace('^"', '"')
    v = re.sub(r"\^([{}[\],:&|<>])", r"\1", v).replace("\x00", "^")
    if v != s:
        variants.append(v)
    # cmd 全量还原：^X -> X（^" ^& ^% ^\\^" 内层串等），
    # ^^ -> ^ 由同一规则吃掉
    if "^" in s:
        variants.append(re.sub(r"\^(.)", r"\1", s, flags=re.S))
    # fetch body 双层转义：\" -> "（内层 \\" 会变 \"，正好）
    if '\\"' in s:
        variants.append(s.replace('\\"', '"'))
    return variants


def _extract_doubao_ext(s):
    """从cURL/候选里捞豆包顶层 ext（内层转义 JSON 串或 dict）。

    真机 ACK=0 时模板只有 client_meta/messages/option、ext 缺失：
    旧捞法只试第一个 "ext" 匹配，前面有同名内层键/字符串里的
    ext 时 raw_decode 失败就放弃，顶层真 ext 再没机会。逐个匹配
    都试，优先能 json 解析成 dict 的字符串、其次 dict、取最长。
    """
    dec = json.JSONDecoder()
    best = None
    best_score = -1
    for cand in _body_variants(s or ""):
        for m in re.finditer(r'"ext"\s*:\s*', cand):
            i = m.end()
            if i >= len(cand) or cand[i] not in '"{':
                continue
            try:
                val, _ = dec.raw_decode(cand[i:])
            except ValueError:
                continue
            if isinstance(val, dict):
                score = 50 + len(val)
            elif isinstance(val, str):
                score = len(val)
                try:
                    inner = json.loads(val)
                except ValueError:
                    inner = None
                if isinstance(inner, dict):
                    score += 1000 + len(inner)
                elif not val.strip().startswith("{"):
                    continue
            else:
                continue
            if score > best_score:
                best, best_score = val, score
    return best


def _assemble_doubao_template(s):
    """最外层 body 解析失败时（真机：只认到内层 option dict、
    无 messages），分别捞 client_meta/messages/option/ext
    各段拼回完整模板。段本身都是原样 JSON，只拼不猜字段。"""
    dec = json.JSONDecoder()
    cm = msgs = opt = None
    ext = None
    for cand in _body_variants(s):
        cand = cand.strip()
        for start in [m.start() for m in re.finditer(r"\{", cand)][:300]:
            try:
                obj, _ = dec.raw_decode(cand[start:])
            except ValueError:
                continue
            if not isinstance(obj, dict):
                continue
            if cm is None and "bot_id" in obj and (
                    "local_conversation_id" in obj
                    or "conversation_id" in obj):
                cm = obj
            if opt is None and "need_create_conversation" in obj \
                    and len(obj) >= 5:
                opt = obj
            if isinstance(obj.get("client_meta"), dict) and \
                    isinstance(obj.get("messages"), list):
                return obj
        for start in [m.start() for m in re.finditer(r"\[", cand)][:300]:
            try:
                obj, _ = dec.raw_decode(cand[start:])
            except ValueError:
                continue
            if msgs is None and isinstance(obj, list) and obj and \
                    all(isinstance(x, dict) for x in obj) and any(
                        "content_block" in x or "content" in x
                        for x in obj):
                msgs = obj
        if ext is None:
            # ext 可能是内层转义 JSON 串，也可能是 dict；
            # 漏掉 ext 可能让服务端只回临时会话
            # 
            ext = _extract_doubao_ext(cand)
        if cm is not None and msgs is not None \
                and opt is not None and ext is not None:
            break
    if cm is None or msgs is None:
        return None
    tpl = {"client_meta": cm, "messages": msgs}
    if opt is not None:
        tpl["option"] = opt
    if ext is not None:
        tpl["ext"] = ext
    return tpl


def _try_body_json(s):
    """候选串逐层还原转义后 json 解析，认到请求体形状返回 dict。"""
    if not s:
        return None
    variants = _body_variants(s)
    dec = json.JSONDecoder()
    best = None
    best_score = -1
    for cand in variants:
        cand = cand.strip()
        # raw_decode 容忍尾随垃圾（参数后面还跟别的 curl 选项）
        for start in [m.start() for m in re.finditer(r"\{", cand)][:200]:
            try:
                obj, _ = dec.raw_decode(cand[start:])
            except ValueError:
                continue
            if isinstance(obj, str):
                obj = _try_body_json(obj)
            if _body_template_ok(obj):
                # 放宽后内层小 dict 也沾边，优先最完整：
                # client_meta+messages 最优先，其次键多、位置靠前
                score = len(obj) - start / 100000.0
                if "client_meta" in obj and "messages" in obj:
                    score += 100
                elif "messages" in obj or "prompt" in obj:
                    score += 50
                if score > best_score:
                    best, best_score = obj, score
                    if score >= 100:
                        return best
    return best


def _paste_body_template(text, out):
    """捞cURL请求体当模板（豆包/元宝用）。

    请求体字段形状靠猜对不上时站点只回 invalid param /「无法回答」；
    cURL里本来就有真机原样请求体，保存下来发时只换文本/会话 id，
    其余字段逐字保留。认 curl --data-raw/--data/--data-binary/-d
    （bash 单引号、cmd ^ 转义、PowerShell 反引号、$'..'）、
    fetch body、-Body、JSON.stringify；解析不出退回构造形状。
    模板只进内存配置，不回显、不落日志。"""
    t = text or ""
    cands = _body_candidates(t)
    best = None
    for cand in cands:
        obj = _try_body_json(cand)
        if obj is not None:
            if "client_meta" in obj and "messages" in obj:
                if "ext" not in obj:
                    _ext = _extract_doubao_ext(cand) or \
                        _extract_doubao_ext(t)
                    if _ext is not None:
                        obj = dict(obj, ext=_ext)
                out["body_template"] = obj
                return
            if best is None or len(obj) > len(best):
                best = obj
    # 认到的只是内层段（如 option，无 messages）：拼回完整 body
    for cand in cands + [t]:
        obj = _assemble_doubao_template(cand)
        if obj is not None:
            if "ext" not in obj:
                _ext = _extract_doubao_ext(t)
                if _ext is not None:
                    obj = dict(obj, ext=_ext)
            out["body_template"] = obj
            return
    if best is not None:
        out["body_template"] = best
        return
    # 兜底：全文平衡扫描（cURL只有 body JSON 或格式没认到时）
    obj = _try_body_json(t)
    if obj is not None:
        out["body_template"] = obj
        return


def parse_paste(text):
    """把一cURL 粘贴拆成配置片段 dict（cookie/extra_query/
    extra_headers/auth_token/site，缺的就不给）。认形状：
    curl 命令（bash/cmd/PowerShell，-H 头、-b/--cookie）、
    PowerShell Invoke-WebRequest、fetch(...)、单个 URL、
    请求头块（多行 Name: value）、裸 Cookie 串（可带 Cookie: 前缀）。
    认不出返回空 dict，不抛错不回显原文。"""
    out = {"extra_query": {}, "extra_headers": {}}
    text = (text or "").strip().strip("﻿")
    if _is_placeholder(text):
        return out
    # PowerShell / fetch 形状："cookie"="..." 或 "cookie": "..."
    m = re.search(r"""(?i)["']cookie["']\s*[:=]\s*["']([^"']+)["']""",
                  text)
    if m and _looks_like_cookie(m.group(1)):
        out["cookie"] = m.group(1).strip()
        u = re.search(r"https?://[^\s'\"]+", text)
        if u:
            _paste_from_url(u.group(0), out)
        _paste_scan_kv_headers(text, out)
        _paste_scan_curl_headers(text, out)
        _paste_bot_id(text, out)
        _paste_doubao_context(text, out)
        _paste_agent_id(text, out)
        _paste_yuanbao_context(text, out)
        _paste_kimi_chat_id(text, out)
        _paste_kimi_scenario(text, out)
        _paste_kimi_tokens(text, out)
        _paste_body_template(text, out)
        return out
    # curl 续行：bash 反斜杠 / Windows cmd ^ / PowerShell `
    flat = re.sub(r"[\\^`]\s*\n", " ", text)
    if re.match(r"(?i)curl(\.exe)?\b", flat):
        try:
            tokens = shlex.split(flat)
        except ValueError:
            tokens = flat.split()
        i = 0
        while i < len(tokens):
            tok = tokens[i]
            if tok in ("-H", "--header") and i + 1 < len(tokens):
                _paste_from_header(tokens[i + 1], out); i += 2; continue
            if tok in ("-b", "--cookie", "--cookie-raw") and i + 1 < len(tokens):
                if _looks_like_cookie(tokens[i + 1]):
                    out["cookie"] = _clean_cookie(tokens[i + 1])
                i += 2; continue
            if tok.startswith(("http://", "https://")):
                _paste_from_url(tok.strip("'\""), out)
            i += 1
        # shlex 拆坏时兜底：正则再捞一遍头和 URL
        if not out.get("cookie"):
            m = re.search(r"(?i)cookie\s*[:=]\s*([^'\"\n]+)", flat)
            if m and _looks_like_cookie(m.group(1)):
                out["cookie"] = _clean_cookie(m.group(1))
        if not out["extra_query"]:
            m = re.search(r"https?://[^\s'\"]+", flat)
            if m:
                _paste_from_url(m.group(0), out)
        # 不管 shlex 认到几个头都再全量正则扫一遍：cmd 转义拆错位
        # 时常常是前面认到、后面 QIMEI 全丢，只在全空时兜底不够
        _paste_scan_curl_headers(text, out)
        _paste_scan_kv_headers(text, out)
        _paste_bot_id(flat, out)
        _paste_doubao_context(flat, out)
        _paste_agent_id(flat, out)
        _paste_yuanbao_context(flat, out)
        _paste_kimi_chat_id(flat, out)
        _paste_kimi_scenario(flat, out)
        _paste_kimi_tokens(flat, out)
        _paste_body_template(text, out)
        return out
    if text.startswith(("http://", "https://")) and "\n" not in text:
        _paste_from_url(text.strip("'\""), out)
        return out
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    header_lines = [ln for ln in lines
                    if re.match(r"(?i)(cookie|authorization|bx-|x-|"
                                r"user-agent|referer|origin|"
                                r"chat_version|sec-ch-ua)[\w-]*\s*:", ln)]
    if header_lines:
        for ln in header_lines:
            _paste_from_header(ln, out)
        _paste_scan_curl_headers(text, out)
        for ln in lines:
            if ln.startswith(("http://", "https://")):
                _paste_from_url(ln.strip("'\""), out)
        _paste_bot_id(text, out)
        _paste_doubao_context(text, out)
        _paste_agent_id(text, out)
        _paste_yuanbao_context(text, out)
        _paste_kimi_chat_id(text, out)
        _paste_kimi_scenario(text, out)
        _paste_kimi_tokens(text, out)
        _paste_body_template(text, out)
        return out
    # fetch 等没认到 cookie 的形状也捞 body 模板/URL，别cURL丢掉
    _paste_scan_kv_headers(text, out)
    _paste_bot_id(text, out)
    _paste_doubao_context(text, out)
    _paste_body_template(text, out)
    _paste_kimi_tokens(text, out)
    if out.get("refresh_token") or out.get("auth_token"):
        if out.get("auth_token"):
            out.setdefault("site", "kimi")
        return out
    if _looks_like_cookie(re.sub(r"(?i)^cookie\s*[:=]\s*", "", text)):
        out["cookie"] = _clean_cookie(text)  # 裸 cookie 串
    return out


def _looks_like_paste(value):
    v = (value or "").strip()
    return bool(re.match(r"(?i)(curl(\.exe)?\b|cookie\s*:|https?://)", v)
                or "\n" in v)


_KEY_ALIASES = {"cookies": "cookie", "paste_text": "paste",
                "curl": "paste", "enable": "enabled",
                "auth": "auth_token", "token": "auth_token"}


def _canonical_keys(cfg):
    """键名大小写/常见别名归一（Cookie/Paste/Enabled 也认），
    正名已填时不被别名覆盖。"""
    out = {}
    for k, v in (cfg or {}).items():
        key = str(k).strip()
        low = key.lower()
        canon = _KEY_ALIASES.get(low, low if low in (
            "provider", "site", "enabled", "paste", "cookie",
            "extra_query", "extra_headers", "auth_token", "bot_id",
            "agent_id", "conversation_id", "model", "plugin",
            "ext_model_id", "body_template", "content_type", "accept",
            "scenario", "thinking", "search", "qwen_mode", "yuanbao_mode",
            "doubao_mode", "doubao_min_interval_seconds",
            "doubao_cooldown_seconds", "doubao_state_file",
            "model_type", "min_interval_seconds", "timeout_seconds",
            "paste_file", "chat_id", "session_file", "section_id",
            "reuse_session", "refresh_token", "token_file",
            "auto_refresh", "api_key", "base_url") else key)
        if canon not in out or out[canon] in (None, "", False):
            out[canon] = v
    return out


def _truthy(value):
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1", "yes", "on", "开", "打开")
    return bool(value)


def normalize_chat_config(cfg):
    """把 paste / paste.txt 内容 / 贴进 cookie 字段的 cURL拆开合并。

    粘贴解析出的有效 cookie 才覆盖 cookie 字段（贴新串就是想换
    新值）；paste 只贴 URL 或拆不出 cookie 时保留单独填的 cookie，
    绝不拿解析垃圾覆盖。site 没填或还是模板默认时按 URL 域名认。
    诊断记在 _diag（只记认到/没认到哪项，不记任何值）。
    原 dict 不改，返回新 dict。"""
    raw = _canonical_keys(cfg)
    cfg = dict(raw)
    diag = list(cfg.get("_diag") or [])
    paste_raw = str(cfg.get("paste") or "")
    cookie_raw = str(cfg.get("cookie") or "")
    sources = []
    if paste_raw.strip() and not _is_placeholder(paste_raw):
        sources.append(paste_raw)
    elif paste_raw.strip():
        diag.append("paste 还是占位符，没认到")
    if _looks_like_paste(cookie_raw):
        sources.append(cookie_raw)
        cfg["cookie"] = ""
    elif cookie_raw.strip():
        cfg["cookie"] = _clean_cookie(cookie_raw)
        if not cfg["cookie"]:
            diag.append("cookie 字段填了但不像 cookie 串"
                        "（应是 name=value; name=value 形状）或还是占位符")
    paste_txt = str(cfg.pop("_paste_txt", "") or "")
    if paste_txt.strip() and not _is_placeholder(paste_txt):
        # paste.txt 是最新复制的 cURL，放最后合并、覆盖 config 里
        # 旧 paste 的 cookie/签名头（旧 paste 没留空时 paste.txt
        # 以前会被cURL忽略，换了新 cURL 也还是旧签名/没签名）
        if sources:
            diag.append("config 里 paste 和 paste.txt 都有，"
                        "以 paste.txt 最新cURL为准")
        sources.append(paste_txt)
    paste_cookie = False
    # bot_id 来源（probe 启动行报）：配置里预填的算「配置」，
    # cURL抽到的算「cURL」且覆盖配置——旧配置里可能留着
    # 扩展 bot 兜底值，挡住cURL真值就会变临时会话。
    bot_id_source = "配置" if cfg.get("bot_id") else ""
    for src in sources:
        got = parse_paste(src)
        if got.get("cookie"):
            cfg["cookie"] = got["cookie"]
            paste_cookie = True
        if got.get("auth_token"):
            cfg["auth_token"] = got["auth_token"]
        if got.get("refresh_token"):
            cfg["refresh_token"] = got["refresh_token"]
        if got.get("bot_id"):
            cfg["bot_id"] = got["bot_id"]
            bot_id_source = "cURL"
        if got.get("agent_id") and not cfg.get("agent_id"):
            cfg["agent_id"] = got["agent_id"]
        # cURL里的会话/模型以最新cURL为准（paste.txt 放最后）：
        # 签名和 conversationId/chatModelId 是一套，不能拆开用
        if got.get("conversation_id"):
            cfg["conversation_id"] = got["conversation_id"]
        if got.get("section_id"):
            cfg["section_id"] = got["section_id"]
        if got.get("model") and not (
                not _is_placeholder(cfg.get("api_key"))
                and cfg.get("model")):
            # api_key 已填走官方 API 档时，config 里填的 model
            # 不许被 paste.txt 旧cURL的模型名覆盖
            cfg["model"] = got["model"]
        if got.get("plugin"):
            cfg["plugin"] = got["plugin"]
        if got.get("ext_model_id"):
            cfg["ext_model_id"] = got["ext_model_id"]
        if got.get("scenario"):
            cfg["scenario"] = got["scenario"]
        if got.get("chat_id"):
            # cURL是续聊请求时带当前会话 id，最新cURL为准，
            # 直接复用那个会话、不再新建（只 Kimi 用得上）
            cfg["chat_id"] = got["chat_id"]
        for _k in ("body_template", "content_type", "accept",
                   "_paste_url_path", "_paste_origin"):
            if got.get(_k):
                cfg[_k] = got[_k]
        if got.get("site") and not cfg.get("_site_explicit"):
            cfg["site"] = got["site"]
        for key in ("extra_query", "extra_headers"):
            if got.get(key):
                merged = dict(cfg.get(key) or {})
                merged.update({k: v for k, v in got[key].items()
                               if v and not _is_placeholder(v)})
                cfg[key] = (clean_extra_headers(merged)
                            if key == "extra_headers" else merged)
    if cfg.get("site") == "doubao":
        # 主聊天也要 bot_id，不带回 710020202。cURL里抽到的
        # bot_id 原样保留（2026-12-25 真机：新建普通会话cURL
        # 带的正是这个值，之前误判扩展 bot 剥掉导致缺失）；
        # 只有配置兜底默认值才剥。
        if bot_id_source != "cURL" and str(cfg.get("bot_id") or "") == DOUBAO_EXTENSION_BOT_ID:
            cfg.pop("bot_id", None)
            bot_id_source = ""
            diag.append(
                "bot_id 是图片扩展 bot（会话不进历史），已去掉；"
                "去豆包网页主聊天随便发一条，F12 过滤 completion"
                "「复制为 cURL」cURL覆盖 paste.txt 再跑")
        cfg["_bot_id_source"] = bot_id_source or "缺失"
        cfg["_bot_id_default"] = not cfg.get("bot_id")
        if not cfg.get("bot_id"):
            diag.append(
                "豆包没认到 bot_id：主聊天也要带、没有通用默认"
                "值，不带站点回 710020202 common invalid param；"
                "去豆包网页主聊天随便发一条，F12 过滤 completion"
                "「复制为 cURL」cURL覆盖 paste.txt（只贴 cookie/"
                "URL 拆不出 bot_id），或在私有配置里填 bot_id")
    if cfg.get("extra_headers"):
        cfg["extra_headers"] = clean_extra_headers(cfg["extra_headers"])
    if cfg.get("site") == "kimi":
        # Kimi 鉴权靠 Authorization Bearer JWT（= cookie 里
        # kimi-auth 同一个值），只认到普通 cookie 不够：cURL里
        # 两个都没有就必 401 unauthenticated，发请求前先说清。
        _ck = str(cfg.get("cookie") or "")
        if cfg.get("auth_token") and not _ck:
            # 只贴了 token 对 JSON、没贴 cookie：kimi-auth
            # cookie 本来就是 access JWT 同一个值，补上即可
            cfg["cookie"] = "kimi-auth=" + str(cfg["auth_token"])
            _ck = cfg["cookie"]
        if not cfg.get("refresh_token") and not _read_kimi_token_file(
                _kimi_token_file_for_cfg(cfg)).get("refresh_token"):
            diag.append(
                "Kimi 没认到 refresh_token：access JWT 约 15 分钟"
                "过期后只能重新复制 cURL；想自动续，在 Kimi 页面"
                "控制台复制 token 对 JSON cURL贴 paste.txt"
                "（README 有命令），或配置里填 refresh_token")
        if not cfg.get("auth_token") and "kimi-auth=" not in _ck:
            diag.append(
                "Kimi 没认到 Authorization Bearer / cookie 里 "
                "kimi-auth：只贴普通 cookie 会回 HTTP 401 "
                "unauthenticated；F12 过滤 Chat 找 Chat 请求"
                "「复制为 cURL」cURL覆盖 paste.txt 再跑")
    if cfg.get("site") == "yuanbao":
        diag.append(
            "元宝模板法对照待真测：旧路换 prompt 曾回 HTTP 400"
            "（疑 QIMEI 签名绑定请求体）；这次cURL body 模板原样"
            "只换 prompt/displayPrompt，跑 --probe-yuanbao-diag "
            "三路对照（去签名头/带签名/原样重放）判读，别只跑"
            "普通 probe 就下结论")
        # QIMEI 签名头缺失/过期是元宝回「服务繁忙」的头号原因，
        # 发请求前先把认到哪几个说清（只报头名、不回显值）。
        have = {str(k).lower() for k in (cfg.get("extra_headers") or {})}
        missing = [h for h in YUANBAO_QIMEI_HEADERS if h not in have]
        if missing:
            diag.append(
                "元宝 QIMEI 签名头没认全，缺 " + "/".join(missing)
                + "：只贴 cookie 不够，要对元宝 create 或 chat 请求"
                "「复制为 cURL」cURL贴 paste.txt，签名头才会一起带上；"
                "缺签名站点常回「服务繁忙，请稍后再试」")
        ts = next((v for k, v in (cfg.get("extra_headers") or {}).items()
                   if str(k).lower() == "x-timestamp"), "")
        try:
            age = time.time() - float(ts) / (1000 if float(ts) > 1e11
                                             else 1)
        except (TypeError, ValueError):
            age = 0
        if age > 600:
            diag.append(
                f"元宝签名时间戳已是约 {int(age // 60)} 分钟前的，"
                "X-Uskey/X-Bus-Params-Md5/X-Timestamp 是一组动态值、"
                "放久会过期：重新复制一cURL覆盖 paste.txt 后立刻跑")
    if sources and not paste_cookie:
        diag.append("paste 填了但没拆出 cookie"
                    "（可能只贴了 URL，或cURL里没有 cookie 头）")
    if not sources and not cfg.get("cookie") and not diag:
        diag.append("paste 和 cookie 都没填（或填在别的段/别的键名下）")
    cfg["enabled"] = _truthy(cfg.get("enabled"))
    cfg.pop("paste", None)
    cfg["_diag"] = list(dict.fromkeys(diag))
    return cfg


def signature_param_names(cfg):
    """probe 启动行报的签名参数名：query + 签名头都算（元宝签名
    全在头里，只看 extra_query 会误报「签名参数=无」）。只报名。"""
    names = list((cfg.get("extra_query") or {}).keys())
    seen = {str(n).lower() for n in names}
    for k in (cfg.get("extra_headers") or {}):
        clean = _clean_header_name(k)
        if clean.lower() != "x-ds-pow-response" and \
                clean.lower() not in ("user-agent", "referer", "origin",
                                 "accept-language", "sec-ch-ua",
                                 "sec-ch-ua-mobile",
                                 "sec-ch-ua-platform") \
                and clean.lower() not in seen:
            seen.add(clean.lower())
            names.append(clean)
    return sorted(names)


def response_summary(status, text, secrets=()):
    """响应状态 + 前 200 字脱敏摘要，供 probe 定位 bad_response。

    绝不带 cookie：已知凭证值逐个抹掉，sessionid/token/Bearer/
    长串 token/URL query 一并打码，只留结构和错误信息。"""
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    for sec in secrets or ():
        for part in str(sec or "").split(";"):
            val = part.split("=", 1)[-1].strip()
            if len(val) >= 6:
                s = s.replace(val, "<redacted>")
    s = re.sub(r"(?i)(bearer\s+)[A-Za-z0-9._\-+/=]+", r"\1<redacted>", s)
    s = re.sub(r"(?i)((?:sessionid|cookie|token|authorization|"
               r"msToken|a_bogus)[\"']?\s*[:=]\s*[\"']?)"
               r"[^\s;,&\"'}]+", r"\1<redacted>", s)
    s = re.sub(r"[A-Za-z0-9._\-+/=]{32,}", "<redacted>", s)
    if not s:
        return f"HTTP {status}，响应为空"
    return f"HTTP {status}，响应前200字（脱敏）：{s[:200]}"


def check_response_text(text):
    """扫一遍响应文本，命中风控/过期标记就抛对应 kind 的错误。"""
    low = (text or "").lower()
    for m in RISK_MARKERS:
        if m.lower() in low:
            raise ProviderError(
                f"网页版返回疑似风控/验证码/WAF（命中「{m}」），已停下。"
                "请人工打开网页确认账号状态，不要自动重试或绕过。",
                kind="risk")
    for m in EXPIRED_MARKERS:
        if m.lower() in low:
            raise ProviderError(
                f"网页版 cookie 可能已过期（命中「{m}」），"
                "请人工重新登录后更新本地私有配置里的 cookie。",
                kind="expired")


class SessionStore:
    """会话复用 + 本地摘要重置。

    同一群复用同一会话（省得每条都重喂全部上下文）；
    本地记的历史超过 max_chars 时，把旧历史压成本地摘录摘要、
    清空会话 id 下次开新会话，摘要作为一条 system 备注带上。
    摘要是本地摘录（每条截断拼接），不是模型生成的，不要冒充模型记忆。
    """

    def __init__(self, max_chars=6000, keep_recent=6):
        self.max_chars = max_chars
        self.keep_recent = keep_recent
        self._sessions = {}  # group_key -> {"session_id":..., "history":[...]}

    def get(self, group_key):
        return self._sessions.setdefault(
            group_key, {"session_id": None, "history": [], "summary": ""})

    def record(self, group_key, tagged_line, session_id=None):
        s = self.get(group_key)
        if session_id:
            s["session_id"] = session_id
        s["history"].append(tagged_line)
        total = sum(len(h) for h in s["history"])
        if total > self.max_chars and len(s["history"]) > self.keep_recent:
            old, recent = s["history"][:-self.keep_recent], \
                s["history"][-self.keep_recent:]
            digest = "；".join(h[:40] for h in old)
            s["summary"] = (s["summary"] + "；" + digest)[-800:]
            s["history"] = recent
            s["session_id"] = None  # 开新会话，靠摘要+近期历史接上
            return True  # 发生了摘要重置
        return False

    def context_lines(self, group_key):
        s = self.get(group_key)
        lines = []
        if s["summary"]:
            lines.append(f"[本地摘要，旧对话摘录] {s['summary']}")
        lines.extend(s["history"])
        return lines


class CookieSiteAdapter:
    """一站一个适配器。子类只需实现 build_request / extract_reply，
    其余（开关、限频、风控扫描、会话）由框架统一处理。

    transport(method, url, headers, body_bytes) -> (status, text)
    由使用者注入（urllib / requests / 浏览器导出请求均可），
    框架本身不发网络请求，方便离线测试与替换。
    """

    site = "example"
    # 子类按该站当前网页请求填写；以下均为占位符，未真机验证。
    endpoint = "https://YOUR_SITE.example/YOUR_CHAT_ENDPOINT"

    def __init__(self, cookie="", enabled=False, min_interval_seconds=8,
                 transport=None):
        self.cookie = cookie or ""
        self.enabled = bool(enabled)
        self.transport = transport
        self._limiter = RateLimiter(min_interval_seconds)
        self.sessions = SessionStore()
        self.last_status = None
        self.last_summary = ""

    def _record_response(self, status, text):
        self.last_status = status
        self.last_summary = response_summary(
            status, text,
            secrets=(self.cookie, getattr(self, "auth_token", ""),
                     getattr(self, "refresh_token", "")))
        return self.last_summary

    def build_request(self, prompt_text, session_id=None):
        """组装请求，返回 (method, url, headers, body_bytes)。子类覆写。"""
        raise NotImplementedError

    def extract_reply(self, status, text):
        """从响应里抽回复文本，返回 (reply, session_id_or_None)。子类覆写。"""
        raise NotImplementedError

    def chat_text(self, prompt_text, group_key="default"):
        """喂一整段拼好的提示词文本（系统催眠词+标签历史+当前消息），
        返回回复文本。messages 形式的入口见 CookieChatProvider。"""
        if not self.enabled:
            raise ProviderError(
                f"cookie 网页版 provider（{self.site}）默认关：确认风险后"
                "在本地私有配置里把 enabled 打开再用。实验性质，"
                "cookie 会过期、账号有风控风险，建议小号低频。",
                kind="not_configured")
        if not self.cookie or self.cookie.startswith("YOUR_"):
            raise ProviderError(
                f"cookie 网页版 provider（{self.site}）还没填 cookie："
                "人工登录网页版后，把 cookie 填进本地私有配置，不要进仓。",
                kind="not_configured")
        if self.transport is None:
            raise ProviderError(
                f"cookie 网页版 provider（{self.site}）还没接 transport："
                "按该站当前网页请求实现发送层并注入，框架不自带登录。",
                kind="not_configured")
        self._limiter.wait()
        session_id = self.sessions.get(group_key)["session_id"]
        method, url, headers, body = self.build_request(prompt_text, session_id)
        headers = dict(headers)
        headers.setdefault("Cookie", self.cookie)
        status, text = self.transport(method, url, headers, body)
        summary = self._record_response(status, text)
        check_response_text(text)
        if status >= 400:
            kind = "rate_limited" if status == 429 else \
                "expired" if status in (401, 403) else "upstream"
            raise ProviderError(
                f"网页版（{self.site}）返回 HTTP {status}，已停下不重试。"
                f"{summary}", kind=kind)
        try:
            reply, new_session = self.extract_reply(status, text)
        except ProviderError as e:
            if summary not in str(e):
                raise ProviderError(f"{e} {summary}", kind=e.kind) from e
            raise
        self.sessions.record(group_key, prompt_text[-200:],
                             session_id=new_session or session_id)
        return reply.strip()


class ExampleSiteAdapter(CookieSiteAdapter):
    """示例站适配器规格（未真机验证）。

    展示一站适配器要填什么：端点、请求体字段、回复抽取路径。
    字段名全是占位符；真接豆包/元宝/Kimi/DeepSeek 网页/千问等任何一站时，
    照该站当前网页版请求改这三处，并自己验证后再打开 enabled。
    生图站同理：参考图上传字段、任务轮询见 media.py 的抓取闭环骨架。
    """

    site = "example"
    endpoint = "https://YOUR_SITE.example/YOUR_CHAT_ENDPOINT"

    def build_request(self, prompt_text, session_id=None):
        payload = {
            "YOUR_PROMPT_FIELD": prompt_text,
            "YOUR_SESSION_FIELD": session_id or "",
            "YOUR_STREAM_FIELD": False,
        }
        return ("POST", self.endpoint,
                {"Content-Type": "application/json"},
                json.dumps(payload, ensure_ascii=False).encode("utf-8"))

    def extract_reply(self, status, text):
        try:
            data = json.loads(text)
            return (data["YOUR_REPLY_FIELD"],
                    data.get("YOUR_SESSION_FIELD"))
        except (ValueError, KeyError, TypeError):
            raise ProviderError(
                "示例站响应抽不到回复字段：端点/字段名还是占位符，"
                "按目标站当前网页请求改 ExampleSiteAdapter 后再验证。",
                kind="bad_response")



def _valid_doubao_conversation_id(value):
    v = str(value or "").strip()
    return v if re.match(r"^[0-9A-Za-z][0-9A-Za-z_\-|]{3,255}$", v) and not v.startswith("0|") \
        else ""


def _read_doubao_session_file(path):
    """读已存豆包会话 id（group_key -> conversation_id）。
    文件不存在/坏了/形状不对都返回空 dict 当没存过，不抛错、
    不回显值。"""
    try:
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
    except (OSError, ValueError, TypeError):
        return {}
    if not isinstance(data, dict):
        return {}
    raw = data.get("sessions") if isinstance(
        data.get("sessions"), dict) else data
    out = {}
    for k, v in raw.items():
        cid = _valid_doubao_conversation_id(
            v.get("conversation_id") if isinstance(v, dict) else v)
        if cid:
            out[str(k)] = cid
    if not out and _valid_doubao_conversation_id(
            data.get("conversation_id")):
        out["default"] = _valid_doubao_conversation_id(
            data.get("conversation_id"))
    return out


def _doubao_session_file_for_cfg(cfg):
    """豆包会话落盘位置：配置 session_file 优先（相对路径按
    config.json 同目录算），没填就 config 同目录
    doubao_session.local.json（.gitignore 已挡 *.local.json）。
    reuse_session=false 时返回空串=不复用、每次新建。"""
    cfg = cfg or {}
    reuse = cfg.get("reuse_session", True)
    if isinstance(reuse, str):
        reuse = _truthy(reuse)
    if not reuse:
        return ""
    path = str(cfg.get("session_file") or "").strip()
    base = str(cfg.get("_config_dir") or "") or os.path.dirname(
        os.path.abspath(__file__))
    if not path:
        return _migrated_local_file(base, "session.doubao.local.json", "doubao_session.local.json")
    return path if os.path.isabs(path) else os.path.join(base, path)



def _scrub_doubao_ext_new(ext):
    """降级新建时清 ext 里嵌的旧会话关联 id。

    ext 是 dict 或内层 JSON 字符串；只清 conversation/section/
    message/collect/parent 类关联键的值，其余配置原样保留。
    解析不了就原样返回，不猜。"""
    link_keys = ("conversation_id", "conversationId", "section_id",
                 "last_section_id", "message_id", "local_message_id",
                 "collect_id", "parent_message_id", "parent_id")

    def walk(o):
        if isinstance(o, dict):
            return {k: ("" if k in link_keys else
                        None if k == "last_message_index" else walk(v))
                    for k, v in o.items()}
        if isinstance(o, list):
            return [walk(v) for v in o]
        return o

    if isinstance(ext, dict):
        return walk(ext)
    if isinstance(ext, str) and ext.strip().startswith("{"):
        try:
            inner = json.loads(ext)
        except ValueError:
            return ext
        if isinstance(inner, dict):
            return json.dumps(walk(inner), ensure_ascii=False,
                              separators=(",", ":"))
    return ext



def _doubao_state_file_for_cfg(cfg):
    """豆包本地限速/冷却/去重状态落盘位置。

    config 显式 doubao_state_file 优先（相对路径按 config
    同目录算）；否则 config 同目录 doubao_state.local.json
    （.gitignore 已挡 *.local.json）。没 config 目录（离线
    自测直接构造）返回空串=只用内存状态，不往仓里写文件。
    reuse_session=false 不影响状态文件：冷却/限速与会话
    复用是两回事，关会话复用不能把冷却也关掉。"""
    cfg = cfg or {}
    base = str(cfg.get("_config_dir") or "")
    path = str(cfg.get("doubao_state_file") or "").strip()
    if path:
        return path if os.path.isabs(path) else os.path.join(
            base or os.path.dirname(os.path.abspath(__file__)), path)
    return _migrated_local_file(base, "state.doubao.local.json", "doubao_state.local.json") if base else ""


def _read_doubao_state(path):
    """读豆包本地状态（last_send_at/cooldown_until/回复哈希）。
    文件不存在/坏了返回空 dict，不抛错、不回显内容。"""
    if not path:
        return {}
    try:
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
    except (OSError, ValueError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def _fmt_wait(seconds):
    seconds = max(0, int(seconds + 0.999))
    if seconds >= 60:
        return f"{seconds // 60} 分 {seconds % 60} 秒"
    return f"{seconds} 秒"


class DoubaoAdapter(CookieSiteAdapter):
    """豆包网页版主聊天适配器（实验，默认关，未永久启用）。

    按主聊天形状：POST https://www.doubao.com/chat/completion
    （不是旧 /samantha/chat/completion），query 带 aid/device 等
    设备参数，body 为 client_meta + messages[].content_block[]
    （block_type=10000，content.text_block.text）+ option，响应 SSE。
    cookie 由使用者填本地私有配置（至少 sessionid，建议完整 cookie 链），
    本类不提取、不回显、不落日志。device_id/web_id/msToken/a_bogus
    等设备/签名参数无法纯本地可靠生成：如站点要求，只能由使用者在
    私有配置 extra_query 里临时填当前值；bot_id 同理填私有配置。
    命中风控/限流立刻停，不绕过、不重试。会话默认复用：
    内存里本来就靠 conversation_id 续聊（build_request 带
    session_id、extract 抽 conversation_id），只是 probe
    每跑一次是新进程、内存会话留不住；现在 conversation_id
    按 group_key 落盘 session_file（默认 config 同目录
    doubao_session.local.json，不进仓），probe 与正式调用
    续聊同一会话。已存会话失效（4xx/抽不到回复）清掉新建
    重试一次并提示。想开新会话删该文件，或
    reuse_session=false 每次新建不落盘。临时测试：enabled
    临时打开、低频发一条，试完关掉并删私有配置。
    """
    site = "doubao"
    endpoint = "https://www.doubao.com/chat/completion"

    def __init__(self, *a, extra_query=None, bot_id="",
                 extra_headers=None, session_file=None,
                 seed_session="", body_template=None,
                 endpoint_path="", doubao_mode="",
                 state_file=None,
                 doubao_min_interval_seconds=None,
                 doubao_cooldown_seconds=600, clock=None, **kw):
        _base_interval = kw.get(
            "min_interval_seconds", a[2] if len(a) > 2 else 8)
        super().__init__(*a, **kw)
        # 本地限速/冷却/去重状态：跨进程落盘（state_file），
        # 没文件就内存记。默认最小间隔 60 秒（豆包风控比
        # 通用 8 秒敏感得多，连发只会续限流）；显式传
        # doubao_min_interval_seconds 可改，传 0 关本地限速
        # （自测/确知在干什么时）。直接构造且通用间隔为 0
        # 时默认也关，免得离线自测被自己拦住。冷却默认
        # 600 秒，遇 710022002/710022004 记录截止时间，
        # 冷却期内直接报错不真发。
        self.state_file = state_file or None
        if doubao_min_interval_seconds is not None:
            self.doubao_min_interval = max(
                0.0, float(doubao_min_interval_seconds))
        elif not _base_interval:
            self.doubao_min_interval = 0.0
        else:
            self.doubao_min_interval = max(
                60.0, float(_base_interval))
        self.doubao_cooldown = max(
            0.0, float(doubao_cooldown_seconds or 0))
        self._clock = clock or time.time
        self._state_mem = {}
        self.extra_query = dict(extra_query or {})
        self.bot_id = bot_id or ""  # cURL bot_id 原样保留，剥离只在配置层
        self.extra_headers = {str(k): str(v) for k, v in
                              (extra_headers or {}).items()
                              if v not in (None, "")}
        # None=不落盘（直接构造/自测）；工厂按配置给默认路径
        self.session_file = session_file or None
        self.reused_session = False
        self.session_reset = False
        self.session_reset_failed = False
        self.session_save_error = ""
        self.last_shape = []
        self.seed_session = seed_session or ""
        self.body_template = body_template if isinstance(
            body_template, dict) else None
        self._force_new = False
        self._local_conversation_id = ""
        # 诊断/显式模式（单发不叠重试）：
        # text_only=cURL模板只换文本续聊已有会话
        # / uk_only=模板只换文本+只轮换 unique_key
        # / keep_all=模板保留全部原参数换文本+换 id
        # / ids_only=原文本只换 id / seed=去签名参数换文本
        # / new=模板降级新建 / verbatim=cURL原样重放。
        # 空/template=正常路：cURL模板 text_only 单发
        # （只换末条文本，id/时间/签名参数全原样），是
        # 当前证据最强的模式（verbatim 原样通、text_only
        # 通 306 字）。legacy/fresh=显式实验模式：自构造
        # body 每次新建会话；a_bogus/msToken 疑似逐请求
        # 签名，换 body/query 即失效（先 invalid 后限流），
        # 12-24 legacy 通过可能是当时签名未强校验。
        self.doubao_mode = str(doubao_mode or "").strip().lower()
        self._text_only_attempt = False
        self._rotate_unique_key = False
        self.session_saved = False
        self._id_counter = 0
        # cURL实际路径是 completion 就用它（站点换路径时写死
        # endpoint 会 invalid param）；不是 completion 的路径
        # （误复制别的请求）不采纳，仍用默认。
        ep = str(endpoint_path or "").strip()
        if ep.endswith("/completion") and ep.startswith("/"):
            self.endpoint = "https://www.doubao.com" + ep
        # 版本考古（2026-12-26 对比 git 历史）：12-24
        # 真机通过版（5de3762）是自构造 body、每次新建
        # 会话：conversation_id=""、need_create=True、
        # local_conversation_id=local_message_id=local_<ms>、
        # block_id/unique_key 新 UUID、create_time=now、
        # last_section=""、last_message_index=None、极简
        # option 无 ext、query 固定集+cURL四件套
        # (msToken/a_bogus/device_id/web_id)、headers
        # 极简+UA/Referer。两次 HTTP200 抽到回复、后全
        # 通过（前文+完整动作块）才跳去测其他站。
        # 12-25 后为会话复用/cURL模板改成续聊已有会话：
        # 模板全字段、种子/已存 section/index、cURL query/
        # headers 全保留、text_only 同套 id——单发曾通
        # 306 字，但连发去重重放，换 id/轮换 unique_key
        # 又触发 710022002/710022004 限流（第三个号首发
        # 也限流）。即后来改动把默认路径换离了通过版。
        # 正常路因此恢复通过版行为为默认；模板续聊只作
        # 显式诊断/降级。保留后来有益的推荐追问过滤、
        # 本地限速冷却、去重检测。遇限流立刻停、不连试。
        self.sig_mode = "keep_all"

    def _persist_session(self, group_key):
        if not self.session_file:
            return
        cur = _valid_doubao_conversation_id(
            self.sessions.get(group_key)["session_id"])
        sessions = _read_doubao_session_file(self.session_file)
        if cur:
            sessions[group_key] = cur
        else:
            sessions.pop(group_key, None)
        tmp = self.session_file + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"site": "doubao",
                           "sessions": sessions}, f,
                          ensure_ascii=False)
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, self.session_file)
            self.session_save_error = ""
            self.session_saved = bool(cur)
        except OSError as e:
            self.session_save_error = str(e.strerror or e)
            self.session_saved = False

    def _load_state(self):
        st = _read_doubao_state(self.state_file) \
            if self.state_file else {}
        merged = dict(self._state_mem)
        merged.update(st)
        return merged

    def _save_state(self, state):
        self._state_mem = dict(state)
        if not self.state_file:
            return
        tmp = self.state_file + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(state, f, ensure_ascii=False)
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, self.state_file)
        except OSError:
            pass  # 状态存不下不挡回复，内存里还有一份

    def _local_gate(self):
        """发送前本地闸门：冷却期内/最小间隔内直接报错，
        不真发、不连发续限流。返回 (state, now)。"""
        state = self._load_state()
        now = float(self._clock())
        cooldown_until = float(state.get("cooldown_until") or 0)
        if cooldown_until > now:
            raise ProviderError(
                "豆包本地冷却中（上次遇 710022002/710022004 "
                f"限流）：还剩 {_fmt_wait(cooldown_until - now)}，"
                "这条没真发。冷却期内别连发试错、别换号轮换，"
                "急用先切 DeepSeek/Kimi 或官方 API 档兜底；"
                "冷却后再新鲜复制 cURL只跑一条验证。",
                kind="risk")
        last_send = float(state.get("last_send_at") or 0)
        if self.doubao_min_interval > 0 and last_send and \
                now - last_send < self.doubao_min_interval:
            remain = self.doubao_min_interval - (now - last_send)
            raise ProviderError(
                "豆包本地限速：距上一发太近，还剩 "
                f"{_fmt_wait(remain)} 才能再发，这条没真发。"
                "豆包风控对连发敏感，间隔拉开再发；急用先切 "
                "DeepSeek/Kimi 或官方 API 档兜底。",
                kind="rate_limited")
        return state, now

    def chat_text(self, prompt_text, group_key="default"):
        # 基本配置没齐时先报配置问题，别拿冷却挡在前面
        if self.enabled and self.cookie and \
                not self.cookie.startswith("YOUR_") and \
                self.transport is not None:
            _gate_state, _gate_now = self._local_gate()
        else:
            _gate_state, _gate_now = self._load_state(), \
                float(self._clock())
        s = self.sessions.get(group_key)
        reused_saved = False
        _legacy = self.doubao_mode in ("legacy", "fresh")
        if _legacy:
            # 12-24 通过版：每次新建会话，不注入种子/已存
            s["session_id"] = None
            self.reused_session = False
        if not _legacy and not s["session_id"] and (
                self.session_file or self.seed_session):
            saved = _read_doubao_session_file(
                self.session_file).get(group_key, "") \
                if self.session_file else ""
            # 同一会话时已存优先：已存的 section 是上次回复
            # 带回的新值，cURL种子里的 section 是复制那一刻的
            # 旧值，每跑一次都退回旧 section 会时好时坏
            # （710020202）。不同会话时种子优先：使用者刚复制
            # 的新会话就是想复用的那个，别被旧已存劫持——
            # 换账号测试时新号cURL的 conversation 不同，
            # 靠这条不串号。cURL模板在但种子为空（新号复制
            # 的是新会话、没 conversation_id）时也不许用
            # 已存：已存是上一个账号/会话的 cid+section+
            # index，注入新号模板就是跨账号串号；模板形状
            # 本身就是新会话，以模板为准。无模板（只填
            # cookie）才靠已存续聊。
            _seed_cid = str(self.seed_session or "").split("|")[0]
            _saved_cid = str(saved or "").split("|")[0]
            if saved and _saved_cid and _saved_cid == _seed_cid:
                s["session_id"] = saved
                self.reused_session = True
                reused_saved = True
            elif self.seed_session:
                s["session_id"] = self.seed_session
                self.reused_session = True
                reused_saved = True
            elif saved and not self.body_template:
                s["session_id"] = saved
                self.reused_session = True
                reused_saved = True
        # 尝试顺序：默认 template text_only 只发一发
        # （只换文本、其余全原样，不叠降级连发，换
        # body/query/id 都会让逐请求签名失效）；legacy
        # 新建只作显式实验。unique_key 轮换不在默认顺序里，
        # 只作去重检测后的显式降级/诊断选项。限流（710022002
        # 访问频繁/710022004 rate limited，extract_reply
        # 归 kind=risk）/风控/鉴权类立刻停、不连试；只有
        # 非限流失败才走后面的降级。无模板时没有原 id 可
        # 保留，跳过 text_only 两段。诊断模式只发一发、
        # 结果可判读，不叠重试把证据搅混。
        # attempts 每项=(sig_mode, 降级新建, text_only,
        # 只轮换 unique_key)
        if self.doubao_mode in ("verbatim", "keep_all",
                                 "text_only", "ids_only",
                                 "uk_only"):
            attempts = [("keep_all", False,
                         self.doubao_mode in ("text_only",
                                              "uk_only"),
                         self.doubao_mode == "uk_only")]
        elif self.doubao_mode == "new":
            attempts = [("keep_all", True, False, False)]
        elif self.doubao_mode == "seed":
            attempts = [("strip", False, False, False)]
        elif _legacy:
            attempts = [("legacy", False, False, False)]
        elif self.doubao_mode in ("", "template") and \
                self.body_template:
            # 默认/显式模板：纯 text_only 单发。失败不自动
            # 换 id/去签名/新建重试——那些改动都会让
            # a_bogus/msToken 逐请求签名失效并触发风控码，
            # 失败就停，提示新鲜 cURL或切兜底
            attempts = [("keep_all", False, True, False)]
        else:
            attempts = [("keep_all", False, False, False),
                        ("strip", False, False, False)]
            if reused_saved:
                attempts.append(("keep_all", True, False, False))
        reply = None
        for i, (mode, reset, text_only, rotate_uk) in \
                enumerate(attempts):
            self.sig_mode = mode
            self._text_only_attempt = text_only
            self._rotate_unique_key = rotate_uk
            # 降级新建必须显式标记：只清 session_id 的话
            # build_request 分不清「没会话信息、用模板原样」
            # 和「真新建」，模板种子 cid 会被原样发回去
            self._force_new = reset
            if reset:
                s["session_id"] = None
                self.reused_session = False
                # 不提前清已存文件：降级也失败（签名过期等
                # 暂时问题）时已存的新 section 还在，下次能
                # 接着用；提前清掉会退回种子旧 section，
                # 变成时好时坏。降级成功后末尾 _persist
                # 会把新会话写回去覆盖。
            # 每一发都记 last_send_at（降级连发也算），
            # 跨进程限速靠它；闸门只在入口查一次，
            # 本轮降级不被自己的间隔拦住
            _gate_state["last_send_at"] = float(self._clock())
            _gate_state["site"] = "doubao"
            self._save_state(_gate_state)
            try:
                reply = super().chat_text(prompt_text,
                                          group_key=group_key)
                if reset:
                    self.session_reset = True
                break
            except ProviderError as e:
                _is_limit = e.kind == "rate_limited" or (
                    e.kind == "risk" and any(
                        c in str(e) for c in
                        ("710022002", "710022004",
                         "访问频繁", "rate limited")))
                if _is_limit and self.doubao_cooldown > 0:
                    _until = float(self._clock()) + \
                        self.doubao_cooldown
                    _gate_state["cooldown_until"] = _until
                    # 错误文案里两个 code 都写了，认 detail
                    # 里的 code= 才分得清是哪一个
                    _gate_state["cooldown_reason"] = (
                        "710022004" if "code=710022004" in str(e)
                        or "error_code\":710022004" in str(e)
                        else "710022002")
                    self._save_state(_gate_state)
                    if reset:
                        self.session_reset_failed = True
                    raise ProviderError(
                        f"{e} 本地已记录冷却 "
                        f"{_fmt_wait(self.doubao_cooldown)}，"
                        "冷却期内 probe/发送会直接报剩余时间、"
                        "不真发；急用先切 DeepSeek/Kimi 或"
                        "官方 API 档兜底。",
                        kind=e.kind) from e
                if e.kind in ("risk", "expired") or \
                        i == len(attempts) - 1:
                    if reset:
                        self.session_reset_failed = True
                    raise
        self._force_new = False
        self._text_only_attempt = False
        self._rotate_unique_key = False
        # 落盘 cid 校正：续聊种子会话（没降级新建）时，
        # 响应里抽到的 cid 若与种子 cid 不同，多半是通用
        # 递归抽到了建议/关联子树的 id；照单落盘下一跑
        # 会因 cid 不同走种子优先，已存 section/index 全
        # 作废、每跑都显示种子会话。cid 以种子为准，
        # section/index 用响应带回的新值。
        _seed_cid = str(self.seed_session or "").split("|")[0]
        _cur = str(s.get("session_id") or "")
        if _seed_cid and _cur and not self.session_reset:
            _parts = _cur.split("|")
            if _parts[0] != _seed_cid:
                _parts[0] = _seed_cid
                s["session_id"] = "|".join(_parts)
        if not _legacy:
            self._persist_session(group_key)
        # 回复去重检测：与上一条回复哈希相同、但问题不同
        # = 服务端去重重放（纯 text_only 同一套 id 连发
        # 实测回复一字不差），不报成功。短回复（嗯/好/收到
        # 这类）合法重复概率高，只对 >=12 字的回复判，
        # 免得误杀正常短答。
        _reply_norm = re.sub(r"\s+", "", str(reply or ""))
        _reply_hash = hashlib.sha256(
            _reply_norm.encode("utf-8")).hexdigest()
        _prompt_hash = hashlib.sha256(
            str(prompt_text or "").encode("utf-8")).hexdigest()
        _prev_reply = str(_gate_state.get(
            "last_reply_sha256") or "")
        _prev_prompt = str(_gate_state.get(
            "last_prompt_sha256") or "")
        if _prev_reply and _prev_reply == _reply_hash and \
                _prev_prompt != _prompt_hash and \
                len(_reply_norm) >= 12:
            _gate_state["last_send_at"] = float(self._clock())
            self._save_state(_gate_state)
            raise ProviderError(
                "豆包回复与上一条一字不差、但问题不同，判为"
                "服务端去重重放（同一套 id 被判重放，回的是"
                "缓存回复），这条不算成功。豆包多轮未适配"
                "成功、单发可用：别连发重试，隔开间隔后"
                "重新复制 cURL再单发，或切 DeepSeek/Kimi/"
                "官方 API 档兜底；确需试 unique_key 轮换"
                "只能显式开 doubao_mode=uk_only 或跑诊断"
                "第二路，该路多发均曾限流、撞限流立刻停。",
                kind="bad_response")
        _gate_state["last_reply_sha256"] = _reply_hash
        _gate_state["last_prompt_sha256"] = _prompt_hash
        _gate_state["last_send_at"] = float(self._clock())
        self._save_state(_gate_state)
        return reply

    def build_request(self, prompt_text, session_id=None):
        if getattr(self, "sig_mode", "") == "legacy" or \
                self.doubao_mode in ("legacy", "fresh"):
            # 2026-12-24 真机通过版（5de3762）原样行为：
            # 自构造极简 body、每次新建会话，不用cURL模板/
            # 种子/已存 section/index。query 固定集+cURL
            # 四件套，headers 极简+UA/Referer，bot_id 用
            # cURL抽到的（配置层缺失时按现口径提示/兜底）。
            q = {"aid": "497858", "device_platform": "web",
                 "language": "zh", "pc_version": "3.13.0",
                 "real_aid": "497858", "samantha_web": "1",
                 "version_code": "20800",
                 "use-olympus-account": "1"}
            # 2026-12-26 恢复版真机连跑两次 710020202：
            # 只带四件套+写死固定集与当前cURL对不上
            # （aid/device_platform/fp/tea_uuid/web_tab_id/
            # pc_version/version_code 等cURL实际值被丢或
            # 被旧写死值盖掉）。改为cURL非单次 query 全带、
            # cURL值覆盖写死默认，只排除单次参数
            # x-flow-trace/last-event-id/sec-fetch-*。
            _single_q = {"x-flow-trace", "last-event-id"}
            q.update({k: str(v) for k, v in
                      self.extra_query.items()
                      if v not in (None, "")
                      and str(k).lower() not in _single_q
                      and not str(k).lower().startswith(
                          "sec-fetch-")})
            url = self.endpoint + "?" + \
                urllib.parse.urlencode(q)
            # id 格式沿cURL模板（UUID/local_数字/纯数字
            # 各自位数），值每发新生成且互不相同：模板路
            # text_only 通306字的 id 就是这套格式，写死
            # local_<13位毫秒> 且 conv/msg 共用同一值与
            # 当前接口形状对不上嫌疑大。
            _tpl = self.body_template or {}
            _tpl_cm = _tpl.get("client_meta") or {}
            _tpl_msgs = [m for m in (_tpl.get("messages") or [])
                         if isinstance(m, dict)]
            _tpl_msg = _tpl_msgs[-1] if _tpl_msgs else {}
            _tpl_blks = [b for b in
                         (_tpl_msg.get("content_block") or [])
                         if isinstance(b, dict)]
            _tpl_blk = _tpl_blks[-1] if _tpl_blks else {}
            _tpl_opt = _tpl.get("option") or {}
            def _id_like(orig, fallback_uuid=False):
                o = str(orig or "")
                if re.match(r"^[0-9a-f]{8}-[0-9a-f]{4}-", o):
                    return str(uuid.uuid4())
                m = re.match(r"^(.*?)(\d+)$", o)
                if m and o:
                    self._id_counter += 1
                    base = str(time.time_ns()
                               + self._id_counter * 7919)
                    digs = base[-len(m.group(2)):].rjust(
                        len(m.group(2)), "1")
                    cand = m.group(1) + digs
                    return cand if cand != o else \
                        m.group(1) + str(
                            (int(m.group(2)) + 1)
                            % (10 ** len(m.group(2)))).rjust(
                                len(m.group(2)), "0")
                if fallback_uuid:
                    return str(uuid.uuid4())
                self._id_counter += 1
                return "local_" + str(
                    time.time_ns()
                    + self._id_counter * 7919)[-16:]
            local_id = _id_like(
                _tpl_cm.get("local_conversation_id"))
            _msg_local_id = _id_like(
                _tpl_msg.get("local_message_id"))
            if _msg_local_id == local_id:
                _msg_local_id = _id_like(
                    _tpl_msg.get("local_message_id"))
            payload = {
                "client_meta": {
                    "local_conversation_id": local_id,
                    "conversation_id": "",
                    "bot_id": self.bot_id
                    or str(_tpl_cm.get("bot_id") or ""),
                    "last_section_id": "",
                    "last_message_index": None,
                },
                "messages": [{
                    "local_message_id": _msg_local_id,
                    "content_block": [{
                        "block_type": 10000,
                        "content": {
                            "text_block": {"text": prompt_text},
                            "pc_event_block": "",
                        },
                        "block_id": _id_like(
                            _tpl_blk.get("block_id"),
                            fallback_uuid=True),
                    }],
                    "message_status": 0,
                }],
                "option": {
                    "send_message_scene": "",
                    "create_time_ms": int(time.time() * 1000),
                    "collect_id": "",
                    "is_audio": False,
                    "answer_with_suggest": False,
                    "tts_switch": False,
                    "need_deep_think": 0,
                    "click_clear_context": False,
                    "from_suggest": False,
                    "is_regen": False,
                    "is_replace": False,
                    "disable_sse_cache": False,
                    "select_text_action": "",
                    "is_select_text": False,
                    "resend_for_regen": False,
                    "scene_type": 0,
                    "unique_key": _id_like(
                        _tpl_opt.get("unique_key"),
                        fallback_uuid=True),
                    "start_seq": 0,
                    "need_create_conversation": True,
                    "conversation_init_option": {
                        "need_ack_conversation": True},
                    "regen_query_id": [],
                    "edit_query_id": [],
                    "regen_instruction": "",
                },
            }
            # body 骨架对齐cURL模板：顶层/client_meta/
            # option/末条消息/block 里模板有而极简版没有
            # 的字段补进来（ext 清旧会话关联后保留），
            # 会话关联与 id/时间/need_create 仍按新建。
            for _k, _v in _tpl.items():
                if _k not in payload:
                    payload[_k] = copy.deepcopy(_v)
            if "ext" in _tpl:
                payload["ext"] = _scrub_doubao_ext_new(
                    copy.deepcopy(_tpl.get("ext")))
            for _k, _v in _tpl_cm.items():
                if _k not in payload["client_meta"] and not any(
                        t in _k for t in
                        ("section", "parent", "collect")):
                    payload["client_meta"][_k] = \
                        copy.deepcopy(_v)
            for _k, _v in _tpl_opt.items():
                if _k not in payload["option"] and not any(
                        t in _k for t in
                        ("section", "collect", "parent")):
                    payload["option"][_k] = copy.deepcopy(_v)
            if isinstance(_tpl_opt.get(
                    "conversation_init_option"), dict):
                payload["option"]["conversation_init_option"] = \
                    copy.deepcopy(
                        _tpl_opt["conversation_init_option"])
            for _k, _v in _tpl_msg.items():
                if _k not in payload["messages"][0] and _k not in (
                        "parent_message_id", "section_id",
                        "message_id", "conversation_id",
                        "parent_id", "content"):
                    payload["messages"][0][_k] = \
                        copy.deepcopy(_v)
            _blk0 = payload["messages"][0]["content_block"][0]
            for _k, _v in _tpl_blk.items():
                if _k not in _blk0:
                    _blk0[_k] = copy.deepcopy(_v)
            headers = {
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
                "Origin": "https://www.doubao.com",
                "Referer": "https://www.doubao.com/chat/"
                           + local_id,
                "Agw-Js-Conv": "str",
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/131.0.0.0 Safari/537.36"),
            }
            # headers 对齐cURL非单次头（UA/Accept-Language/
            # sec-ch-ua/sec-fetch-*/Agw-Js-Conv 等），只排除
            # 单次 last-event-id/x-flow-trace 与逐跳头；
            # Referer 指新草稿、不许旧会话盖回来。
            for k, v in self.extra_headers.items():
                if k.lower() in ("cookie", "content-type",
                                 "host", "content-length",
                                 "last-event-id",
                                 "x-flow-trace", "referer"):
                    continue
                headers[k] = v
            headers["Referer"] = \
                "https://www.doubao.com/chat/" + local_id
            # 脱敏形状诊断：只打字段名不打值，probe 可整段
            # 发回判读 invalid param 缺哪块
            _ext = payload.get("ext")
            _ext_keys = (sorted(_ext) if isinstance(_ext, dict)
                         else "无/字符串")
            self.last_shape = [
                "legacy query参数名=" + ",".join(sorted(q)),
                "legacy header名=" + ",".join(sorted(headers)),
                "legacy body顶层键="
                + ",".join(sorted(payload)),
                "legacy client_meta键="
                + ",".join(sorted(payload["client_meta"])),
                "legacy option键="
                + ",".join(sorted(payload["option"])),
                "legacy message键="
                + ",".join(sorted(payload["messages"][0])),
                "legacy block键=" + ",".join(sorted(_blk0)),
                f"legacy ext键={_ext_keys}",
            ]
            return ("POST", url, headers, json.dumps(
                payload, ensure_ascii=False).encode("utf-8"))
        q = {"aid": "497858", "device_platform": "web",
             "language": "zh", "pc_version": "3.13.0",
             "real_aid": "497858", "samantha_web": "1",
             "version_code": "20800", "use-olympus-account": "1"}
        _verbatim = self.doubao_mode == "verbatim"
        # keep_all：a_bogus/x-flow-trace 等原参数全保留（最接近
        # 已验通的 verbatim）；strip 才去掉签名/单次参数对照
        _keep_params = getattr(self, "sig_mode", "keep_all") \
            == "keep_all"
        # text_only（诊断模式或正常路第一段）：local_message_id/
        # block_id/create_time_ms 全保留模板原值，只换末条
        # 文本；unique_key 默认原样（纯 text_only 是唯一
        # 干净通过的模式），只有显式 uk_only 降级/诊断
        # 才轮换它一个幂等键。
        # client_meta 的 section/index 仍按已存会话更新
        # （那是续聊进度、不是消息 id）
        _text_only = self.doubao_mode in ("text_only",
                                          "uk_only") or \
            getattr(self, "_text_only_attempt", False)
        _rotate_uk = self.doubao_mode == "uk_only" or \
            getattr(self, "_rotate_unique_key", False)
        q.update({k: str(v) for k, v in self.extra_query.items()
                  if v not in (None, "")
                  and not (not _keep_params
                           and k in ("a_bogus", "x-flow-trace"))})
        url = self.endpoint + "?" + urllib.parse.urlencode(q)
        # 形状回退（2026-12-25 真机）：1630657 版形状能回复
        # （临时会话）；之后"对齐网页"加 ext/option 额外字段、
        # local_conversation_id 改空/UUID、conversation_id 改
        # "0" 后种子续聊回 710020202。回退到能回复的形状，
        # 只把种子/已存 cid 与 section 填进去续聊，不再猜字段。
        _parts = str(session_id or "").split("|")
        _cid = _parts[0] if _parts else ""
        _section = _parts[1] if len(_parts) > 1 else ""
        # 已存会话第三段是上次 ACK 带回的 last_message_index
        # （下一发该带的值）；种子模板里的 index 是复制那刻
        # 旧值，续聊时有已存新值就覆盖，没有才保留模板的
        _msg_index = _parts[2] if len(_parts) > 2 else ""
        if _cid == "0":
            _cid = ""
        local_id = "local_" + str(int(time.time() * 1000))
        if self.body_template:
            # cURL原始 body 当模板（猜的形状会回 710020202，
            # ext/option 等字段猜不全）。模板字段原样保留，
            # 只换文本、local_message_id 与时间/unique_key；
            # 已存真 id（≠模板 cid）填进去续聊；真新建才清种子。
            # 不追求网页/App 历史同步，能回复即可。
            payload = copy.deepcopy(self.body_template)
            cm = payload.setdefault("client_meta", {})
            tpl_cid = str(cm.get("conversation_id") or "")
            if tpl_cid == "0":
                tpl_cid = ""
            force_new = bool(getattr(self, "_force_new", False)) \
                or session_id == ""
            # local id 沿模板原格式且每个字段互不相同：模板是
            # UUID 就发 UUID、local_<数字> 保持数字位数、纯数字
            # 保持位数。旧实现所有 local_ 字段共用同一个
            # local_<毫秒>（位数还比模板短），local_message_id/
            # block_id/unique_key/local_conversation_id 全撞
            # 同一个值，服务端按重复 id 判 invalid param 的
            # 嫌疑很大（时好时坏、和长短句无关）。
            def _digits_like(length):
                self._id_counter += 1
                base = str(time.time_ns() + self._id_counter * 7919)
                if len(base) >= length:
                    return base[-length:]
                return base.rjust(length, "1")

            def _local_like(orig):
                o = str(orig or "")
                if re.match(r"^[0-9a-f]{8}-[0-9a-f]{4}-", o):
                    return str(uuid.uuid4())
                m = re.match(r"^(.*?)(\d+)$", o)
                if m and o:
                    # 保证与原值不同（短数字尾巴可能撞回原值，
                    # unique_key 撞回去等于没轮换、照样被去重）
                    for _ in range(10):
                        _new = m.group(1) + _digits_like(
                            len(m.group(2)))
                        if _new != o:
                            return _new
                    return m.group(1) + str(
                        (int(m.group(2)) + 1)
                        % (10 ** len(m.group(2)))).rjust(
                            len(m.group(2)), "0")
                self._id_counter += 1
                return "local_" + _digits_like(16)
            if _verbatim:
                # 原样重放对照：body 一字不改（文本由诊断入口
                # 传模板原文本），只判cURL本身还活不活
                pass
            elif force_new:
                # 新建形状对齐无模板路已验通的空 cid：旧实现
                # 写 "0"，而 "0" 正是 ACK 占位/种子续聊被判
                # 710020202 的值，降级新建一直失败嫌疑在此。
                cm["conversation_id"] = ""
                cm["last_section_id"] = ""
                if "last_message_index" in cm:
                    # 旧会话的序号带进新会话是脏数据，清掉
                    cm["last_message_index"] = None
                # client_meta 里其余旧会话关联字段一并清
                for _k in list(cm):
                    if _k in ("conversation_id", "last_section_id",
                              "last_message_index", "bot_id",
                              "local_conversation_id"):
                        continue
                    if any(t in _k for t in ("section", "parent",
                                             "collect")):
                        cm[_k] = ""
                if "local_conversation_id" in cm:
                    cm["local_conversation_id"] = _local_like(
                        cm.get("local_conversation_id"))
                self._local_conversation_id = str(
                    cm.get("local_conversation_id") or local_id)
                # ext 里若嵌着旧会话关联 id 也清（dict 或
                # JSON 字符串两种形状都认，其余配置原样）
                if "ext" in payload:
                    payload["ext"] = _scrub_doubao_ext_new(
                        payload.get("ext"))
            elif _cid and _cid != tpl_cid:
                # 草稿已建好/已存真会话：切已有会话形状，
                # local id 仍保留模板那个（草稿→真会话的映射）
                cm["conversation_id"] = _cid
                if _section:
                    cm["last_section_id"] = _section
                if _msg_index.isdigit():
                    cm["last_message_index"] = int(_msg_index)
            else:
                # 同一会话：cid/local 不动，section/index 用
                # 会话带的新值覆盖模板旧值（已存优先时是上次
                # 回复的新值，模板里是复制那刻的旧值，只补空
                # 不覆盖等于每跑退回旧值）
                if _section:
                    cm["last_section_id"] = _section
                if _msg_index.isdigit():
                    cm["last_message_index"] = int(_msg_index)
            if self.bot_id and not _verbatim:
                cm["bot_id"] = self.bot_id
            # 只改最后一条消息（当前要发的那条）：模板里若带
            # 历史消息/多块，旧实现把每条文本都换成 prompt、
            # 每个 id 都换新，等于伪造历史，服务端校验不过。
            _msgs = [m for m in (payload.get("messages") or [])
                     if isinstance(m, dict)]
            if _msgs and not _verbatim:
                msg = _msgs[-1]
                if force_new:
                    for _k in ("parent_message_id", "section_id",
                               "message_id", "conversation_id",
                               "parent_id"):
                        if _k in msg:
                            msg[_k] = ""
                if "local_message_id" in msg and not _text_only:
                    msg["local_message_id"] = _local_like(
                        msg.get("local_message_id"))
                if isinstance(msg.get("content"), str):
                    msg["content"] = prompt_text
                _text_done = False
                for blk in msg.get("content_block") or []:
                    if not isinstance(blk, dict):
                        continue
                    # block_id 沿原格式换新，别沿用旧消息的
                    if "block_id" in blk and not _text_only:
                        blk["block_id"] = _local_like(
                            blk.get("block_id"))
                    if _text_done:
                        continue
                    content = blk.get("content")
                    if isinstance(content, dict):
                        tb = content.get("text_block")
                        if isinstance(tb, dict):
                            tb["text"] = prompt_text
                            _text_done = True
                        elif isinstance(content.get("text"), str):
                            content["text"] = prompt_text
                            _text_done = True
            opt = payload.get("option")
            if isinstance(opt, dict) and not _verbatim:
                if "create_time_ms" in opt and not _text_only:
                    opt["create_time_ms"] = int(time.time() * 1000)
                if "unique_key" in opt and (
                        not _text_only or _rotate_uk):
                    # 沿模板原格式换新（数字/UUID/local_）；
                    # 显式 uk_only 才轮换这一个幂等键
                    opt["unique_key"] = _local_like(
                        opt.get("unique_key")) \
                        if isinstance(opt.get("unique_key"), str) \
                        and opt.get("unique_key") \
                        else str(uuid.uuid4())
                if force_new:
                    opt["need_create_conversation"] = True
                    # 旧会话的关联字段别带进新会话
                    if "collect_id" in opt:
                        opt["collect_id"] = ""
                    if "start_seq" in opt:
                        opt["start_seq"] = 0
                    for _k in ("regen_query_id", "edit_query_id",
                               "related_deleted_message_ids"):
                        if isinstance(opt.get(_k), list):
                            opt[_k] = []
                    for _k in list(opt):
                        if _k in ("need_create_conversation",
                                  "conversation_init_option",
                                  "collect_id", "start_seq"):
                            continue
                        if any(t in _k for t in
                               ("section", "collect", "parent")):
                            opt[_k] = ""
                elif _cid and _cid != tpl_cid:
                    opt["need_create_conversation"] = False
            headers = {
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
                "Origin": "https://www.doubao.com",
                "Referer": "https://www.doubao.com/chat/",
                "Agw-Js-Conv": "str",
                "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                               "AppleWebKit/537.36 (KHTML, like Gecko) "
                               "Chrome/131.0.0.0 Safari/537.36"),
            }
            for k, v in self.extra_headers.items():
                if k.lower() in ("cookie", "content-type", "host",
                                 "content-length"):
                    continue
                # keep_all 保留 last-event-id/x-flow-trace 原头
                # （verbatim 通证明原样带没问题）；strip 对照
                # 才去掉这两个单次参数
                if not _keep_params and k.lower() in (
                        "last-event-id", "x-flow-trace"):
                    continue
                headers[k] = v
            if force_new and not _verbatim:
                # 降级新建 Referer 不能还指旧会话（extra_headers
                # 里是复制那刻的 /chat/<旧cid>），对齐新草稿
                headers["Referer"] = (
                    "https://www.doubao.com/chat/"
                    + str(self._local_conversation_id or ""))
            elif not _verbatim and _cid and headers.get(
                    "Referer", "").rstrip("/").endswith("/chat"):
                headers["Referer"] = (
                    "https://www.doubao.com/chat/" + _cid)
            return ("POST", url, headers,
                    json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        # 无模板构造形状：local id 本进程内稳定（同一草稿
        # 多发别每发换一个），真新建才换
        if getattr(self, "_force_new", False) \
                or not self._local_conversation_id:
            self._local_conversation_id = local_id
        local_id = self._local_conversation_id
        payload = {
            "client_meta": {
                "local_conversation_id": local_id,
                "conversation_id": _cid,
                "bot_id": self.bot_id,
                "last_section_id": _section or "",
                "last_message_index": (int(_msg_index)
                                       if _msg_index.isdigit()
                                       else None),
            },
            "messages": [{
                # 与 local_conversation_id 互不相同（旧实现
                # 共用同一个值，重复 id 嫌疑同模板路）
                "local_message_id": "local_" + str(
                    time.time_ns() + 7919)[-16:],
                "content_block": [{
                    "block_type": 10000,
                    "content": {
                        "text_block": {"text": prompt_text},
                        "pc_event_block": "",
                    },
                    "block_id": str(uuid.uuid4()),
                }],
                "message_status": 0,
            }],
            "option": {
                "send_message_scene": "",
                "create_time_ms": int(time.time() * 1000),
                "collect_id": "",
                "is_audio": False,
                "answer_with_suggest": False,
                "tts_switch": False,
                "need_deep_think": 0,
                "click_clear_context": False,
                "from_suggest": False,
                "is_regen": False,
                "is_replace": False,
                "disable_sse_cache": False,
                "select_text_action": "",
                "is_select_text": False,
                "resend_for_regen": False,
                "scene_type": 0,
                "unique_key": str(uuid.uuid4()),
                "start_seq": 0,
                "need_create_conversation": not bool(_cid),
                "conversation_init_option": {
                    "need_ack_conversation": True},
                "regen_query_id": [],
                "edit_query_id": [],
                "regen_instruction": "",
            },
        }
        headers = {
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            "Origin": "https://www.doubao.com",
            "Referer": "https://www.doubao.com/chat/"
                       + (_cid or local_id),
            "Agw-Js-Conv": "str",
            # urllib 默认 UA 一眼假，站点可能回错误/空流；cURL 粘贴
            # 带了浏览器 UA 就用那个（extra_headers 覆盖），没带给
            # 一个普通浏览器 UA 兜底。
            "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                           "AppleWebKit/537.36 (KHTML, like Gecko) "
                           "Chrome/131.0.0.0 Safari/537.36"),
        }
        for k, v in self.extra_headers.items():
            if k.lower() in ("cookie", "content-type", "host",
                             "content-length"):
                continue
            if not _keep_params and k.lower() in (
                    "last-event-id", "x-flow-trace"):
                continue
            if k.lower() == "referer" and getattr(
                    self, "_force_new", False):
                continue  # 旧会话 Referer 别盖掉新草稿的
            headers[k] = v
        return ("POST", url, headers,
                json.dumps(payload, ensure_ascii=False).encode("utf-8"))

    def extract_reply(self, status, text):
        """抽回复：增量拼接为主，快照只作覆盖/兜底。

        真机形状（2026-12-24 probe 实测截断后确认）：命名 SSE
        事件 SSE_ACK / STREAM_MSG_NOTIFY（完整消息）/
        STREAM_CHUNK（对消息的增量补丁，patch_op[].patch_value.
        content_block[].content.text_block.text 是增量片段，
        不是累计快照）/ CHUNK_DELTA（裸 {"text": 片段}）/
        SSE_REPLY_END。旧实现把 text_block 当快照取最长一片，
        长回复只剩最长的一块（如 [[action:sing]]\\ntitle）。
        现在：STREAM_CHUNK/CHUNK_DELTA/delta 字段按序拼接；
        片段若以已拼全文为前缀且更长，判定累计快照只补后缀
        （兼容快照式下发）；STREAM_MSG_NOTIFY 与旧 event_data
        形状只作快照候选——增量为空时用它，或它以增量全文为
        前缀时用它补全，绝不与增量重复拼接（notify 也可能
        是用户消息回显，与增量不一致时信增量）。
        content 与 content_v2 同块重复表示只取一份；思考块
        block_type=10040 及其子块（parent_id 指向思考块）
        不进正文。推荐追问/建议问题块（suggest/recommend/
        related 等键下，或块的 extra/meta 标了 suggest）也不
        进正文：2026-12-26 换号真机回复正文后拼了一串
        「你能做些什么？你是谁？」式追问且重复，就是建议块
        被当正文抽了。会话 id 以 ACK 的 ack_client_meta 为准，
        通用递归只作兜底：建议/关联子树的 conversation_id
        不是本会话的，抽歪了落盘 cid 与种子对不上，下一跑
        种子优先把已存 section/index 全部作废。错误 JSON
        如实报。"""
        errors, snapshots = [], []
        session_id = None
        section_id = ""
        ack_cid = ""
        ack_section = ""
        ack_msg_index = None
        acc = ""
        thinking_ids = set()

        def _suggest_key(k):
            lk = str(k or "").lower()
            return any(t in lk for t in (
                "suggest", "recommend", "related_question",
                "follow_up", "followup", "guess_question",
                "question_list", "suggestion"))

        def loads_maybe(v):
            if isinstance(v, str) and v.strip()[:1] in ("{", "["):
                try:
                    return json.loads(v)
                except ValueError:
                    return None
            return v if isinstance(v, (dict, list)) else None

        def scan_meta(o, depth=0):
            nonlocal session_id, section_id, ack_msg_index
            nonlocal ack_cid, ack_section
            if depth > 12:
                return
            o = loads_maybe(o) if isinstance(o, str) else o
            if isinstance(o, list):
                for v in o:
                    scan_meta(v, depth + 1)
            elif isinstance(o, dict):
                # ACK 的 ack_client_meta 是本会话权威 id：
                # conversation_id/section_id/query_list 都从
                # 这里取，优先于通用递归先到先得
                _ack = o.get("ack_client_meta")
                if isinstance(_ack, dict):
                    _v = str(_ack.get("conversation_id")
                             or "").strip()
                    if _v and _v != "0" and not _v.startswith(
                            "local_") and not ack_cid:
                        ack_cid = _v
                    _s = str(_ack.get("section_id") or "").strip()
                    if _s and _s != "0" and not ack_section:
                        ack_section = _s
                # 真 conversation_id 可能在后续事件的多种字段/
                # 嵌套里（ACK 里是 "0" 占位、local_ 是本地 id，
                # 都忽略）；conversation 对象取其 id。
                # 先到为准：ACK 是第一个带真 id 的事件，
                # 后面事件里同名字段可能是别的 section/
                # 关联会话，后写覆盖会把存下来的会话写歪，
                # 下一跑拿歪的 section 续聊时好时坏
                for k in ("conversation_id", "conversationId",
                          "server_conversation_id", "conv_id",
                          "thread_id"):
                    v = str(o.get(k) or "").strip()
                    if v and v != "0" and not v.startswith("local_") \
                            and not session_id:
                        session_id = v
                _sec = str(o.get("section_id") or "").strip()
                if _sec and _sec != "0" and not section_id:
                    section_id = _sec
                # ACK query_list[].message_index 是刚发那条
                # 用户消息的序号；下一发 last_message_index
                # 应是回复那条（+1）。不落盘的话每跑都带
                # 模板复制那刻的旧 index，越续越旧。
                if ack_msg_index is None and isinstance(
                        o.get("query_list"), list):
                    for _q in o["query_list"]:
                        if isinstance(_q, dict) and isinstance(
                                _q.get("message_index"), int):
                            ack_msg_index = _q["message_index"]
                            break
                conv = o.get("conversation")
                if isinstance(conv, dict):
                    v = str(conv.get("id") or
                            conv.get("conversation_id") or "").strip()
                    if v and v != "0" and not v.startswith("local_") \
                            and not session_id:
                        session_id = v
                code = o.get("error_code", o.get(
                    "code", o.get("status_code")))
                msg = (o.get("error_msg") or o.get("message")
                       or o.get("msg") or o.get("error"))
                if code not in (None, 0, "0", "") \
                        and isinstance(msg, str) and msg:
                    item = f"code={code} message={msg[:120]}"
                    if item not in errors:
                        errors.append(item)
                for _k, v in o.items():
                    if _suggest_key(_k):
                        continue  # 建议子树的 id 不是本会话的
                    scan_meta(v, depth + 1)

        def block_text(block):
            """一个 content_block 的正文片段；思考/非文本块回 None。
            content.text_block 与 content_v2 是同块两种表示，
            只取一份防重复拼接。"""
            if not isinstance(block, dict):
                return None
            bt = block.get("block_type")
            bid = str(block.get("block_id") or block.get("id") or "")
            if bt not in (None, 10000, "10000"):
                if bid:
                    thinking_ids.add(bid)
                return None
            if str(block.get("parent_id") or "") in thinking_ids:
                return None
            # 建议问题块：块本身或 extra/meta/content 键名带
            # suggest/recommend 标记的不是正文，哪怕它套着
            # text_block 形状（追问列表就是这么混进正文的）
            for _holder in (block, block.get("extra_info"),
                            block.get("meta_info"),
                            block.get("content")):
                if isinstance(_holder, dict) and any(
                        _suggest_key(_k) for _k in _holder):
                    return None
            for _meta_k in ("extra_info", "meta_info"):
                _mv = block.get(_meta_k)
                if isinstance(_mv, str) and (
                        "suggest" in _mv.lower()
                        or "recommend" in _mv.lower()):
                    return None
            content = block.get("content")
            if isinstance(content, dict):
                tb = content.get("text_block")
                if isinstance(tb, dict) and isinstance(
                        tb.get("text"), str) and tb["text"]:
                    return tb["text"]
                if isinstance(content.get("text"), str) \
                        and content["text"]:
                    return content["text"]
            v2 = loads_maybe(block.get("content_v2"))
            if isinstance(v2, dict):
                tb = v2.get("text_block")
                if isinstance(tb, dict) and isinstance(
                        tb.get("text"), str) and tb["text"]:
                    return tb["text"]
                if isinstance(v2.get("text"), str) and v2["text"]:
                    return v2["text"]
                inner = v2.get("content")
                if isinstance(inner, dict):
                    return block_text({"content": inner})
            if isinstance(content, str) and content:
                cj = loads_maybe(content)
                if isinstance(cj, dict) and isinstance(
                        cj.get("text"), str) and cj["text"]:
                    return cj["text"]
                if cj is None:
                    return content
            return None

        def blocks_text(blocks):
            out = []
            if isinstance(blocks, list):
                for b in blocks:
                    t = block_text(b)
                    if t and (not out or out[-1] != t):
                        out.append(t)
            return out

        def event_pieces(obj, ev_name):
            """返回 (增量片段列表, 快照候选列表)。"""
            if not isinstance(obj, dict):
                return [], []
            # CHUNK_DELTA 裸增量 {"text": 片段}
            if ev_name == "CHUNK_DELTA" and isinstance(
                    obj.get("text"), str) and obj["text"]:
                return [obj["text"]], []
            pieces, snaps = [], []
            # STREAM_CHUNK 增量补丁
            if isinstance(obj.get("patch_op"), list):
                for op in obj["patch_op"]:
                    pv = op.get("patch_value") if isinstance(
                        op, dict) else None
                    if isinstance(pv, dict) and not any(
                            _suggest_key(_k) for _k in pv):
                        pieces += blocks_text(pv.get("content_block"))
                        if not pieces and isinstance(
                                pv.get("text"), str) and pv["text"]:
                            pieces.append(pv["text"])
                if pieces:
                    return pieces, snaps
            # event_data / message 完整消息形状 -> 快照候选
            for holder in (loads_maybe(obj.get("event_data")), obj):
                if not isinstance(holder, dict):
                    continue
                msg = holder.get("message")
                if isinstance(msg, dict):
                    snaps += blocks_text(msg.get("content_block"))
                    c = msg.get("content")
                    cj = loads_maybe(c)
                    if isinstance(cj, dict) and isinstance(
                            cj.get("text"), str) and cj["text"]:
                        snaps.append(cj["text"])
                    elif isinstance(c, str) and c and cj is None and \
                            msg.get("content_type") in (
                                2001, 2008, "2001", "2008", None):
                        snaps.append(c)
                snaps += blocks_text(holder.get("content_block"))
            # delta 字段增量
            for k in ("delta", "delta_content", "text_delta",
                      "content_delta"):
                v = obj.get(k)
                if isinstance(v, str) and v:
                    pieces.append(v)
                elif isinstance(v, dict) and isinstance(
                        v.get("content"), str) and v["content"]:
                    pieces.append(v["content"])
            if pieces or snaps:
                return pieces, snaps
            # 通用兜底：递归捞 text_block（同事件内连续重复只留一）
            found = []

            def walk(o, depth=0):
                if depth > 12:
                    return
                o = loads_maybe(o) if isinstance(o, str) else o
                if isinstance(o, list):
                    for v in o:
                        walk(v, depth + 1)
                elif isinstance(o, dict):
                    t = block_text(o) if (
                        "content" in o or "content_v2" in o) else None
                    if t and (not found or found[-1] != t):
                        found.append(t)
                    for _k, v in o.items():
                        if _suggest_key(_k):
                            continue  # 建议追问子树不进正文
                        walk(v, depth + 1)
            walk(obj)
            return found, []

        # SSE 解析：保留 event 名；空行分事件，无空行时每条
        # data: 单独成事件（多行 JSON 拼到能解析为止）。
        events, ev_name, buf = [], "", ""
        for line in (text or "").splitlines():
            line = line.rstrip("\r")
            if line.startswith("event:"):
                ev_name = line[6:].strip()
                continue
            if not line.startswith("data:"):
                continue
            chunk = line[5:].strip()
            if buf:
                buf += chunk
                try:
                    json.loads(buf)
                except ValueError:
                    continue
                events.append((ev_name, buf)); buf = ""
                continue
            try:
                json.loads(chunk)
                events.append((ev_name, chunk))
            except ValueError:
                buf = chunk
        if buf:
            events.append((ev_name, buf))
        if not events and (text or "").strip():
            events = [("", (text or "").strip())]

        prev_raw = None
        for ev_name, raw in events:
            if not raw or raw == "[DONE]":
                continue
            if raw == prev_raw and ev_name in (
                    "STREAM_CHUNK", "CHUNK_DELTA"):
                continue  # 整事件原样重播，不重复拼接
            prev_raw = raw
            try:
                obj = json.loads(raw)
            except ValueError:
                continue
            scan_meta(obj)
            pieces, snaps = event_pieces(obj, ev_name)
            if ev_name == "STREAM_MSG_NOTIFY":
                # 完整消息只作快照候选，不与增量重复拼
                snaps = ["".join(pieces)] + snaps if pieces else snaps
                pieces = []
            for snap in snaps:
                if snap and snap not in snapshots:
                    snapshots.append(snap)
            for piece in pieces:
                if not piece:
                    continue
                if acc and piece.startswith(acc) \
                        and len(piece) > len(acc):
                    acc = piece  # 累计快照式下发：只补后缀
                elif acc and piece == acc:
                    continue  # 全文原样重发
                else:
                    acc += piece
        reply = acc.strip()
        if snapshots:
            best = max(snapshots, key=len).strip()
            if not reply:
                reply = best
            elif best.startswith(reply) and len(best) > len(reply):
                reply = best  # 快照比增量更全（增量漏了尾巴）
        if not reply:
            detail = ("；站点返回错误：" + errors[0]) if errors else ""
            if any("710022002" in e or "710022004" in e
                   or "访问频繁" in e
                   or "rate limited" in e.lower()
                   for e in errors):
                # 限流不是签名/参数问题：立刻停、冷却后再试，
                # 连发/换 id 重试只会把限制续上，诊断结果也
                # 被污染。710022002=访问频繁、710022004=rate
                # limited（shark_admin 风控），同归 risk
                raise ProviderError(
                    "豆包限流（710022002 访问频繁/710022004 "
                    "rate limited）：先停至少 10 分钟别再发、"
                    "别重新复制 cURL，冷却后再只跑一条命令"
                    "验证。" + detail,
                    kind="risk")
            raise ProviderError(
                "豆包响应抽不到回复：签名参数 a_bogus 可能绑定原请求体或已过期"
                "（710020202 多半是这个）/bot_id 缺失或不对/接口已变/被限流；"
                "重新复制主聊天 completion cURL覆盖 paste.txt 后立刻跑"
                "（签名放久过期、换请求体也可能失效），或人工打开网页确认。"
                + detail,
                kind="bad_response")
        # ACK 权威 id 覆盖通用递归抽到的：通用抽取可能先
        # 碰到建议/关联子树的 conversation_id，落盘 cid
        # 与种子对不上，下一跑种子优先、已存 section/index
        # 全作废（2026-12-26 换号两跑都显示种子会话）
        if ack_cid:
            session_id = ack_cid
        if ack_section:
            section_id = ack_section
        if session_id and section_id:
            session_id = f"{session_id}|{section_id}"
            if ack_msg_index is not None:
                session_id += f"|{ack_msg_index + 1}"
        return reply, session_id
def urllib_transport(timeout=60):
    """标准库 transport 工厂。cookie 只进请求头，不进日志/异常。"""
    def send(method, url, headers, body):
        req = urllib.request.Request(url, data=body, method=method,
                                     headers=dict(headers))
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                if "connect" in (r.headers.get("Content-Type") or ""):
                    return r.status, raw.decode("latin-1")
                return r.status, raw.decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", "replace")
    return send


def make_doubao_adapter(cfg):
    """从本地私有配置 dict 建豆包适配器。默认关；临时测试才 enabled。"""
    cfg = cfg or {}
    return DoubaoAdapter(
        cookie=cfg.get("cookie", ""), enabled=bool(cfg.get("enabled")),
        min_interval_seconds=cfg.get("min_interval_seconds", 8),
        transport=urllib_transport(cfg.get("timeout_seconds", 60)),
        extra_query=cfg.get("extra_query") or {},
        bot_id=cfg.get("bot_id", ""),
        session_file=_doubao_session_file_for_cfg(cfg) or None,
        seed_session=((str(cfg.get("conversation_id")) +
                       ("|" + str(cfg["section_id"])
                        if cfg.get("section_id") else ""))
                      if cfg.get("conversation_id") else ""),
        body_template=cfg.get("body_template"),
        endpoint_path=cfg.get("_paste_url_path") or "",
        doubao_mode=cfg.get("doubao_mode") or "",
        state_file=_doubao_state_file_for_cfg(cfg) or None,
        doubao_min_interval_seconds=cfg.get(
            "doubao_min_interval_seconds"),
        doubao_cooldown_seconds=cfg.get(
            "doubao_cooldown_seconds", 600),
        extra_headers=cfg.get("extra_headers") or {})

class YuanbaoAdapter(CookieSiteAdapter):
    """腾讯元宝网页版适配器（模板法对照待真测，默认关）。

    旧结论（真机验证）：QIMEI 动态签名疑绑定原请求体
    （X-Bus-Params-Md5 是请求参数摘要），cURL复制 api/chat
    请求、签名齐全新鲜、复用 conversationId/chatModelId、
    请求体只换 prompt/displayPrompt，仍回 HTTP 400 空响应。
    豆包模板法跑通后按同一套再试一轮：cURL body 模板原样
    （只换 prompt/displayPrompt，offset/conversationId 等
    一律不动）、紧凑序列化贴近浏览器原请求、模板模式不补造
    原请求没有的头；再加三路对照判读（yuanbao_mode）：
    unsigned=去 QIMEI 签名头换文本，signed=带签名换文本
    （原路），verbatim=cURL原样重放不换文本（仅对照，
    原话会再发一遍）。哪条换文本路通了把 yuanbao_mode
    写进 config 固定；verbatim 通而 signed 不通=签名绑
    请求体、发不了新问题；都不通=签名过期/指纹对不上。
    签名纯本地无法可靠生成、不绕过不伪造。

    公开逆向形状：先 POST /api/user/agent/conversation/create
    {agentId} 建会话，再 POST /api/chat/{conversation_id}，body 含
    model/prompt/displayPrompt/agentId/chatModelId/version=v2 等，
    响应 SSE：type=text 的 msg 拼接，type=think 不进正文。
    cookie 由使用者填本地私有配置（hy_source=web; hy_user=...;
    hy_token=...），本类不提取、不回显、不落日志。元宝新版对
    /chat/ 与 conversation/create 强制 QIMEI 签名（X-Uskey /
    X-Bus-Params-Md5 / X-Timestamp / X-HY92 / X-HY93 /
    X-device-id）：签名无法纯本地可靠生成，只能cURL复制
    create/chat 请求的 cURL 透传（paste 自动拆全套签名头 +
    agentId），且时间戳那组放久会过期、复制完立刻跑；缺签名
    站点回 SSE「服务繁忙，请稍后再试」，如实停下不绕过不重试。
    agent_id 优先cURL里捞到的、其次私有配置、最后默认常用值。
    临时测试后关 enabled 并删私有配置。
    """
    site = "yuanbao"
    endpoint = "https://yuanbao.tencent.com/api/chat"
    create_endpoint = ("https://yuanbao.tencent.com"
                       "/api/user/agent/conversation/create")
    # chatModelId 是浏览器当前选的模型 id（cURL里捞到优先）；
    # model 字段固定 gpt_175B_0404、与 chatModelId 不是一回事。
    MODEL_MAP = {"hunyuan": "hunyuan_omnipotent",
                 "hunyuan_omnipotent": "hunyuan_omnipotent",
                 "hunyuan_gpt_175b_0404": "hunyuan_gpt_175B_0404",
                 "deepseek-v3": "deep_seek_v3",
                 "deepseek-r1": "deep_seek",
                 "deep_seek_v3": "deep_seek_v3",
                 "deep_seek": "deep_seek"}

    def __init__(self, *a, agent_id="naQivTmsDa",
                 model="hunyuan_omnipotent", conversation_id="",
                 plugin=None, ext_model_id="",
                 extra_headers=None, body_template=None,
                 content_type="", accept="", yuanbao_mode="signed",
                 **kw):
        super().__init__(*a, **kw)
        self.agent_id = agent_id or "naQivTmsDa"
        # 真机默认 agent 的 chatModelId 是 hunyuan_omnipotent，
        # cURL捞到什么用什么，没捞到也别拿 deep_seek_v3 打架
        self.model = model or "hunyuan_omnipotent"
        self.plugin = plugin
        self.ext_model_id = ext_model_id or ""
        self.extra_headers = clean_extra_headers(extra_headers)
        self.body_template = body_template if isinstance(
            body_template, dict) else None
        mode = str(yuanbao_mode or "signed").strip().lower()
        self.yuanbao_mode = mode if mode in (
            "signed", "unsigned", "verbatim") else "signed"
        # a_bogus 是绑定原请求体/查询的反爬签名，换文本后原样
        # 带上会被站点判 invalid param（710020202）。默认去掉
        # a_bogus 只留 msToken 等设备参数；失败再带原签名重试
        # 一次对照（之前能回复时带的是旧签名、站点未严格校验）。
        self.sig_mode = "strip"
        # 贴的是 create 请求时它的 application/json 不能带到聊天；
        # 只有 api/chat cURL（带 conversation_id）的才算聊天值
        self.content_type = (content_type or "") if conversation_id else ""
        self.accept = accept or ""
        if conversation_id:
            # cURL复制的是 api/chat/<id>：复用该会话只发一发，
            # 不先建会话把同一组签名用两次（见 _paste_yuanbao_context）
            self.sessions.get("default")["session_id"] = \
                str(conversation_id)

    def _chat_model_id(self):
        return self.MODEL_MAP.get(str(self.model).lower(),
                                  str(self.model))

    def _headers(self, chat=False):
        # cURL透传的签名/版本头全带上（extra_headers），但逐跳头
        # 和 cookie/content-type 不许串：cookie 由框架单独设，
        # content-type 建会话 json、聊天 text/plain 分开定，
        # 贴的是 create 还是 chat 请求都不会把对方的带过来。
        h = {"Accept": self.accept or "text/event-stream",
             "Origin": "https://yuanbao.tencent.com",
             "Referer": f"https://yuanbao.tencent.com/chat/{self.agent_id}",
             "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                            "AppleWebKit/537.36 (KHTML, like Gecko) "
                            "Chrome/131.0.0.0 Safari/537.36")}
        for k, v in self.extra_headers.items():
            clean = _clean_header_name(k)
            if self.yuanbao_mode == "unsigned" and clean and \
                    clean.lower() in YUANBAO_QIMEI_DROP:
                continue
            if clean and clean.lower() not in _PASTE_HEADER_DROP:
                for old in list(h):
                    if old.lower() == clean.lower():
                        del h[old]
                h[clean] = v
        if not any(k.lower() == "x-agentid" for k in h):
            h["X-Agentid"] = self.agent_id
        # cURL里的 X-Agentid 原样保留（可能带 /后缀，别剥了再发）
        h["Origin"] = "https://yuanbao.tencent.com"
        if chat:
            # Content-Type 以cURL原请求为准（api/chat 真机值），
            # 没捞到才用已知形状 text/plain；写死猜错可能 400
            h["Content-Type"] = self.content_type or \
                "text/plain;charset=UTF-8"
            if not self.body_template:
                # 非模板（构造形状）才补已知头；模板模式原请求
                # 没有的头不补造，免得和签名那套对不上
                if not any(k.lower() == "chat_version" for k in h):
                    h["chat_version"] = "v1"
                h.setdefault("X-Input-Type", "text")
                h.setdefault("X-Event-Input-Type", "11")
            if not self.body_template and not any(
                    k.lower() == "x-traceparent" for k in h):
                # W3C traceparent 形状，别只发 32 位 hex
                h["X-Traceparent"] = ("00-" + uuid.uuid4().hex + "-"
                                      + uuid.uuid4().hex[:16] + "-01")
            # cURL里有 traceparent 就原样保留，不改格式重造
        else:
            h["Content-Type"] = "application/json"
        return h

    def build_create_request(self):
        return ("POST", self.create_endpoint, self._headers(),
                json.dumps({"agentId": self.agent_id},
                           ensure_ascii=False).encode("utf-8"))

    def build_request(self, prompt_text, session_id=None):
        if not session_id:
            raise ProviderError(
                "元宝还没建会话：先走 conversation/create 拿会话 id。",
                kind="not_configured")
        import datetime
        offset = datetime.datetime.now().astimezone().utcoffset()
        offset_min = int(offset.total_seconds() // 60) if offset else 0
        chat_model_id = self._chat_model_id()
        # 真机请求体形状（2026-12-24 截图核对）：plugin 是
        # "Adaptive" 不是空串，options.imageIntention.
        # intentionStatus 是字符串 "true"，chatModelExtInfo 内层
        # modelId 与 chatModelId 分开（hunyuan_gpt_175B_0404 vs
        # hunyuan_omnipotent）且带 agentModeModelSetting/version。
        # 形状对不上站点只回「无法回答」，不给明确报错。
        ext_model_id = self.ext_model_id or (
            "hunyuan_gpt_175B_0404"
            if chat_model_id == "hunyuan_omnipotent" else chat_model_id)
        payload = {
            "model": "gpt_175B_0404",
            "prompt": prompt_text,
            "plugin": self.plugin if self.plugin is not None
                      else "Adaptive",
            "displayPrompt": prompt_text,
            "displayPromptType": 1,
            "options": {"imageIntention": {"needIntentionModel": True,
                                           "backendUpdateFlag": 2,
                                           "intentionStatus": "true"}},
            "multimedia": [],
            "agentId": self.agent_id,
            "projectId": "",
            "isTemporary": False,
            "docOpenid": "",
            "applicationIdList": [],
            "chatModelExtInfo": json.dumps({
                "modelId": ext_model_id,
                "agentModeModelSetting": {
                    "modelId": chat_model_id,
                    "supportFunctions": {
                        "internetSearch": "autoInternetSearch"}},
                "version": "v2",
            }, ensure_ascii=False),
            "supportHint": 1,
            "version": "v2",
            "chatModelId": chat_model_id,
            "supportFunctions": ["openAutoSearchSwitch",
                                 "autoInternetSearch"],
            "extReportParams": None,
            "isAtomInput": False,
            "conversationId": session_id,
            "offsetOfHour": int(offset_min / 60),
            "offsetOfMinute": offset_min - int(offset_min / 60) * 60,
        }
        if self.body_template:
            # 豆包模板法：真机原样请求体只换 prompt/displayPrompt，
            # 其余字段逐字保留——offset/conversationId/chatModelId
            # 都不动（改任何一个都可能让 QIMEI 签名对不上）；
            # verbatim 对照连文本都不换、cURL原样重放。
            import copy
            payload = copy.deepcopy(self.body_template)
            if self.yuanbao_mode != "verbatim":
                payload["prompt"] = prompt_text
                if "displayPrompt" in payload:
                    payload["displayPrompt"] = prompt_text
            if not payload.get("conversationId"):
                payload["conversationId"] = session_id
        headers = self._headers(chat=True)
        if not any(k.lower() == "referer" and
                   session_id in str(v)
                   for k, v in self.extra_headers.items()):
            headers["Referer"] = (
                f"https://yuanbao.tencent.com/chat/"
                f"{self.agent_id}/{session_id}")
        return ("POST", f"{self.endpoint}/{session_id}",
                headers,
                json.dumps(payload, ensure_ascii=False,
                           separators=(",", ":")).encode("utf-8"))

    @staticmethod
    def _find_id(obj):
        if isinstance(obj, dict):
            for k in ("id", "conversationId", "conversation_id"):
                if obj.get(k):
                    return str(obj[k])
            for v in obj.values():
                r = YuanbaoAdapter._find_id(v)
                if r:
                    return r
        elif isinstance(obj, list):
            for v in obj:
                r = YuanbaoAdapter._find_id(v)
                if r:
                    return r
        return None

    def extract_reply(self, status, text):
        parts, session_id, errors = [], None, []
        for line in (text or "").splitlines():
            line = line.strip()
            if line.startswith("data:"):
                line = line[5:].strip()
            if not line or line == "[DONE]" or line.startswith("event:"):
                continue
            try:
                data = json.loads(line)
            except ValueError:
                continue
            if isinstance(data, dict):
                session_id = session_id or self._find_id(
                    {k: data[k] for k in ("conversationId",
                     "conversation_id") if k in data})
                if data.get("type") == "text" and isinstance(
                        data.get("msg"), str):
                    parts.append(data["msg"])
                elif data.get("type") == "error":
                    msg = data.get("msg") or data.get("message") or ""
                    if msg and msg not in errors:
                        errors.append(str(msg)[:120])
                elif data.get("type") not in ("think",) and isinstance(
                        data.get("msg"), str) and "type" not in data:
                    parts.append(data["msg"])
        reply = "".join(parts).strip()
        if not reply:
            detail = ("站点返回：" + errors[0] + "。") if errors else ""
            if errors and "无法回答" in errors[0]:
                hint = ("签名已过建会话/聊天入口但被判请求不合规："
                        "多半 conversationId/chatModelId 与cURL签名"
                        "不是一套（复制 api/chat 请求却新建会话、或"
                        "模型对不上）、头名带 ^ 残留、或内容被过滤。"
                        "重新过滤 api/chat 复制对话 id 那个请求cURL"
                        "覆盖 paste.txt 后立刻跑 --probe-yuanbao-diag "
                        "三路对照判读；已停下不重试。")
            else:
                hint = ("「服务繁忙」多半是 QIMEI 签名头缺失/过期或"
                        "请求体不合规：重新对元宝 api/chat 请求"
                        "「复制为 cURL」cURL覆盖 paste.txt（要带 "
                        "X-Uskey/X-HY93/X-device-id），复制完立刻"
                        "跑 --probe-yuanbao-diag 三路对照；已停下"
                        "不重试，人工打开网页确认账号正常。")
            raise ProviderError("元宝响应抽不到回复。" + detail + hint,
                                kind="bad_response")
        return reply, session_id

    def chat_text(self, prompt_text, group_key="default"):
        # 无会话时先建会话（同一套开关/cookie/transport 校验复用父类
        # 前置检查：先用假校验触发 not_configured，再真发 create）。
        if not self.enabled or not self.cookie or \
                self.cookie.startswith("YOUR_") or self.transport is None:
            return super().chat_text(prompt_text, group_key=group_key)
        if not self.body_template and \
                not self.sessions.get(group_key)["session_id"]:
            self._limiter.wait()
            method, url, headers, body = self.build_create_request()
            headers = dict(headers); headers.setdefault("Cookie", self.cookie)
            status, text = self.transport(method, url, headers, body)
            self._record_response(status, text)
            check_response_text(text)
            if status >= 400:
                kind = "rate_limited" if status == 429 else \
                    "expired" if status in (401, 403) else "upstream"
                raise ProviderError(
                    f"元宝建会话返回 HTTP {status}，已停下不重试"
                    "（新版可能缺 QIMEI 签名头）。"
                    + self.last_summary, kind=kind)
            try:
                sid = self._find_id(json.loads(text))
            except ValueError:
                sid = None
            if not sid:
                raise ProviderError(
                    "元宝建会话抽不到会话 id（多半 QIMEI 签名头"
                    "缺失/过期，重新cURL复制 create/chat 请求的 "
                    "cURL 覆盖 paste.txt 后立刻跑），已停下。"
                    + self.last_summary, kind="bad_response")
            self.sessions.get(group_key)["session_id"] = sid
        return super().chat_text(prompt_text, group_key=group_key)


def make_yuanbao_adapter(cfg):
    """从本地私有配置 dict 建元宝适配器。默认关；临时测试才 enabled。"""
    cfg = cfg or {}
    return YuanbaoAdapter(
        cookie=cfg.get("cookie", ""), enabled=cfg.get("enabled", False),
        min_interval_seconds=cfg.get("min_interval_seconds", 8),
        transport=urllib_transport(cfg.get("timeout_seconds", 60)),
        agent_id=cfg.get("agent_id", "naQivTmsDa"),
        model=cfg.get("model") or "hunyuan_omnipotent",
        conversation_id=cfg.get("conversation_id", ""),
        plugin=cfg.get("plugin"),
        ext_model_id=cfg.get("ext_model_id", ""),
        extra_headers=cfg.get("extra_headers") or {},
        body_template=cfg.get("body_template"),
        content_type=cfg.get("content_type", ""),
        accept=cfg.get("accept", ""),
        yuanbao_mode=cfg.get("yuanbao_mode", "signed"))


def _valid_kimi_chat_id(value):
    v = str(value or "").strip()
    return v if re.match(r"^[0-9A-Za-z][0-9A-Za-z_\-]{7,127}$", v) \
        else ""


def _read_kimi_session_file(path):
    """读已存 Kimi 会话 id（group_key -> chat_id）。文件不存在/
    坏了/形状不对都返回空 dict 当没存过，不抛错、不回显值。"""
    try:
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
    except (OSError, ValueError, TypeError):
        return {}
    if not isinstance(data, dict):
        return {}
    raw = data.get("sessions") if isinstance(
        data.get("sessions"), dict) else data
    out = {}
    for k, v in raw.items():
        cid = _valid_kimi_chat_id(v)
        if cid:
            out[str(k)] = cid
    if not out and _valid_kimi_chat_id(data.get("chat_id")):
        out["default"] = _valid_kimi_chat_id(data.get("chat_id"))
    return out


def _kimi_session_file_for_cfg(cfg):
    """Kimi 会话 id 落盘位置：配置 session_file 优先（相对路径
    按 config.json 同目录算），没填就 config 同目录
    kimi_session.local.json（.gitignore 已挡 *.local.json）。
    reuse_session=false 时返回空串=不复用、每次新建。"""
    cfg = cfg or {}
    reuse = cfg.get("reuse_session", True)
    if isinstance(reuse, str):
        reuse = _truthy(reuse)
    if not reuse:
        return ""
    path = str(cfg.get("session_file") or "").strip()
    base = str(cfg.get("_config_dir") or "") or os.path.dirname(
        os.path.abspath(__file__))
    if not path:
        return _migrated_local_file(base, "session.kimi.local.json", "kimi_session.local.json")
    return path if os.path.isabs(path) else os.path.join(base, path)


def _jwt_exp(token):
    """解 JWT exp（只看过期时间、不验签不回显值）；解不出返回 0。"""
    try:
        import base64
        part = str(token or "").split(".")[1]
        part += "=" * (-len(part) % 4)
        return float(json.loads(base64.urlsafe_b64decode(
            part)).get("exp") or 0)
    except Exception:
        return 0


def _read_kimi_token_file(path):
    """读已存 Kimi token 对；不存在/坏了返回空 dict，不回显值。"""
    if not path:
        return {}
    try:
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
    except (OSError, ValueError, TypeError):
        return {}
    if not isinstance(data, dict):
        return {}
    out = {}
    for k in ("access_token", "refresh_token"):
        v = str(data.get(k) or "").strip()
        if v and " " not in v and ";" not in v:
            out[k] = v
    return out


def _kimi_token_file_for_cfg(cfg):
    """刷新后 token 对落盘位置：配置 token_file 优先，没填就
    config 同目录 kimi_token.local.json（不进仓）；
    auto_refresh=false 时返回空串=不自动刷新不落盘。"""
    cfg = cfg or {}
    auto = cfg.get("auto_refresh", True)
    if isinstance(auto, str):
        auto = _truthy(auto)
    if not auto:
        return ""
    path = str(cfg.get("token_file") or "").strip()
    base = str(cfg.get("_config_dir") or "") or os.path.dirname(
        os.path.abspath(__file__))
    if not path:
        return _migrated_local_file(base, "token.kimi.local.json", "kimi_token.local.json")
    return path if os.path.isabs(path) else os.path.join(base, path)


class KimiAdapter(CookieSiteAdapter):
    """Kimi 网页版适配器（实验，默认关，未真 cookie 验证）。

    公开逆向形状：POST https://www.kimi.com/apiv2/
    kimi.gateway.chat.v1.ChatService/Chat，Connect-RPC
    （application/connect+json）：请求体是 5 字节信封
    （1 字节 flags + 4 字节大端长度）包 JSON
    {scenario, tools, message:{role, blocks:[{text:{content}}],
    scenario}, options:{thinking, enable_plugin}}；响应是
    Connect 分帧 JSON 事件，op=set/append + mask=block.text(.content)
    为正文、block.think(.content) 为思考（不进正文）。
    鉴权：Authorization Bearer <JWT> + Cookie kimi-auth=<同一 JWT>
    两个都要带（只带普通 cookie 回 401 unauthenticated）。JWT 来源
    优先级：cURL 拆出的 auth_token（Authorization 头）>
    cookie 里 kimi-auth > 裸 JWT cookie。使用者把cURL/完整 cookie
    填本地私有配置，本类不提取到日志、不回显。scenario 默认
    SCENARIO_K2D5，cURL里捞到 SCENARIO_* 时用cURL的。
    会话复用：响应事件 chat.id 是新建会话的 id（真机形状
    {"op":"set","chat":{"id":...}}），抽出来带 chat_id 续聊；
    probe 每跑一次是新进程、内存会话留不住，所以 chat id 按
    group_key 落盘 session_file（默认 config 同目录
    kimi_session.local.json，不进仓），下次启动先读回来复用、
    不每次新建一个会话把网页会话列表刷满。cURL是续聊请求时
    请求体里的 chat_id 也直接复用。想开新会话删掉那个文件，
    或配置 reuse_session=false（每次新建、不落盘）。
    token 自动刷新：access JWT 约 15 分钟过期；配置/paste
    带 refresh_token（浏览器 localStorage 里那个，约 90 天）
    时，Chat 回 401 就 POST auth.kimi.com 的
    AuthService/RefreshToken 换新 token 对、落盘
    kimi_token.local.json（0600、不进仓，refresh 可能轮换
    必须存新的一对），再重试原请求一次；刷新也失败就如实
    停下让使用者重新复制。没 refresh_token 时行为不变。
    命中风控/限流停下不绕过。临时测试后关 enabled 删配置。
    """
    site = "kimi"
    endpoint = ("https://www.kimi.com/apiv2/"
                "kimi.gateway.chat.v1.ChatService/Chat")
    refresh_endpoint = ("https://auth.kimi.com/api/"
                        "account.gateway.v1.AuthService/RefreshToken")

    def __init__(self, *a, scenario="SCENARIO_K2D5", thinking=False,
                 extra_headers=None, auth_token="", chat_id="",
                 session_file=None, refresh_token="",
                 token_file=None, **kw):
        super().__init__(*a, **kw)
        self.auth_token = (auth_token or "").strip()
        self.scenario = scenario or "SCENARIO_K2D5"
        self.thinking = bool(thinking)
        self.extra_headers = {str(k): str(v) for k, v in
                              (extra_headers or {}).items()
                              if v not in (None, "")}
        # cURL/配置里给的当前会话 id（续聊请求捞的），优先于落盘的
        self.chat_id = _valid_kimi_chat_id(chat_id)
        # None=不落盘（直接构造/自测）；工厂按配置给默认路径
        self.session_file = session_file or None
        self.reused_session = False
        self.session_save_error = ""
        self.refresh_token = (refresh_token or "").strip()
        self.token_file = token_file or None
        self.refreshed = False
        self.token_save_error = ""
        # 落盘的 token 对是上次刷新轮换出来的、比 paste 里的
        # 新（paste 的 access 多半已过期）；但使用者刚重新
        # 复制了新cURL时 paste 的 access 过期时间更晚，那时
        # 以 paste 为准、别拿旧落盘覆盖。按 exp 比谁新用谁，
        # refresh 跟着同一对走。
        saved = _read_kimi_token_file(self.token_file)
        if saved.get("access_token") and _jwt_exp(
                saved["access_token"]) > _jwt_exp(self._jwt()):
            self.auth_token = saved["access_token"]
            if saved.get("refresh_token"):
                self.refresh_token = saved["refresh_token"]
        elif not self.refresh_token and saved.get("refresh_token"):
            self.refresh_token = saved["refresh_token"]

    def _jwt(self):
        # cURL Authorization 头拆出的 auth_token 最优先（浏览器
        # 当前在用的就是它）；以前适配器根本没接 auth_token，
        # cookie 里没 kimi-auth 时一发都不带 Authorization，
        # 站点直接 401 unauthenticated。
        t = (self.auth_token or "").strip()
        t = re.sub(r"(?i)^bearer\s+", "", t).strip().strip("'\"^")
        if t.startswith("kimi-auth="):
            t = t[len("kimi-auth="):].strip()
        if t and " " not in t and ";" not in t:
            return t
        c = (self.cookie or "").strip()
        for part in c.split(";"):
            part = part.strip()
            if part.startswith("kimi-auth="):
                return part[len("kimi-auth="):].strip()
        return c if c.count(".") == 2 and " " not in c else ""

    def build_request(self, prompt_text, session_id=None):
        payload = {
            "scenario": self.scenario,
            "tools": [{"type": "TOOL_TYPE_SEARCH", "search": {}},
                      {"type": "TOOL_TYPE_CRON_JOB"}],
            "message": {"role": "user",
                        "blocks": [{"message_id": "",
                                    "text": {"content": prompt_text}}],
                        "scenario": self.scenario},
            "options": {"thinking": self.thinking,
                        "enable_plugin": True},
        }
        if session_id:
            payload["chat_id"] = session_id
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        body = b"\x00" + len(raw).to_bytes(4, "big") + raw
        headers = {"Content-Type": "application/connect+json",
                   "Accept": "*/*",
                   "Origin": "https://www.kimi.com",
                   "Referer": "https://www.kimi.com/",
                   "Connect-Protocol-Version": "1",
                   "x-msh-platform": "web",
                   # urllib 默认 UA 一眼假；cURL带了浏览器 UA 就用
                   # 那个（extra_headers 覆盖），没带给普通 UA 兜底
                   "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; "
                                  "Win64; x64) AppleWebKit/537.36 "
                                  "(KHTML, like Gecko) "
                                  "Chrome/131.0.0.0 Safari/537.36")}
        for k, v in self.extra_headers.items():
            # 鉴权/分帧头不许被 extra_headers 覆盖或大小写重复发
            if k.lower() not in ("authorization", "cookie",
                                 "content-type", "host",
                                 "content-length",
                                 "connect-protocol-version"):
                headers[k] = v
        jwt = self._jwt()
        if jwt:
            headers["Authorization"] = f"Bearer {jwt}"
            # Cookie 里 kimi-auth 必须与 Bearer 同一个 JWT：
            # cookie 没有就补、是旧值就换成当前 JWT，其余
            # cookie 原样保留
            parts = [x.strip() for x in (self.cookie or "").split(";")
                     if x.strip()
                     and not x.strip().startswith("kimi-auth=")]
            parts.append(f"kimi-auth={jwt}")
            headers["Cookie"] = "; ".join(parts)
        return ("POST", self.endpoint, headers, body)

    @staticmethod
    def _events(text):
        # transport 返回 str：Connect 二进制帧按 latin-1 一一映射回字节；
        # 也兼容逐行 JSON（离线假 transport / 调试抓包文本）。
        raw = (text or "").encode("latin-1", "ignore")
        events, i = [], 0
        while i + 5 <= len(raw):
            ln = int.from_bytes(raw[i + 1:i + 5], "big")
            if ln > 8 * 1024 * 1024 or i + 5 + ln > len(raw):
                break
            try:
                events.append(json.loads(
                    raw[i + 5:i + 5 + ln].decode("utf-8")))
            except ValueError:
                pass
            i += 5 + ln
        if events:
            return events
        for line in (text or "").splitlines():
            line = line.strip().removeprefix("data:").strip()
            if line:
                try:
                    events.append(json.loads(line))
                except ValueError:
                    pass
        return events

    def extract_reply(self, status, text):
        parts, session_id = [], None
        for ev in self._events(text):
            if not isinstance(ev, dict):
                continue
            for k in ("chat_id", "chatId", "conversation_id"):
                if _valid_kimi_chat_id(ev.get(k)):
                    session_id = _valid_kimi_chat_id(ev[k])
            # 真机新建会话事件：{"op":"set","chat":{"id":...,
            # "name":"未命名会话"}}，id 在 chat.id 里、不叫
            # chat_id——以前没抽它，每发都当没会话新建一个
            chat_obj = ev.get("chat") if isinstance(
                ev.get("chat"), dict) else {}
            if _valid_kimi_chat_id(chat_obj.get("id")):
                session_id = _valid_kimi_chat_id(chat_obj["id"])
            msg = ev.get("message") if isinstance(
                ev.get("message"), dict) else {}
            if _valid_kimi_chat_id(msg.get("chat_id")):
                session_id = _valid_kimi_chat_id(msg["chat_id"])
            op, mask = str(ev.get("op", "")), str(ev.get("mask", ""))
            block = ev.get("block") if isinstance(
                ev.get("block"), dict) else {}
            txt = (block.get("text") or {}).get("content") \
                if isinstance(block.get("text"), dict) else None
            if op in ("set", "append") and mask in (
                    "block.text", "block.text.content") \
                    and isinstance(txt, str):
                parts.append(txt)
        reply = "".join(parts).strip()
        if not reply:
            raise ProviderError(
                "Kimi 响应抽不到回复：可能 JWT 过期/接口已变/被限流，"
                "已停下不重试；人工打开网页确认后再决定是否更新适配器。",
                kind="bad_response")
        return reply, session_id

    def _saved_chat_id(self, group_key):
        if self.chat_id and group_key == "default":
            return self.chat_id
        if self.session_file:
            return _read_kimi_session_file(
                self.session_file).get(group_key, "")
        return ""

    def _persist_chat_id(self, group_key, chat_id):
        if not self.session_file:
            return
        sessions = _read_kimi_session_file(self.session_file)
        if chat_id:
            sessions[group_key] = chat_id
        else:
            # 本地摘要重置把会话清了，落盘的也清掉，
            # 不然下次启动又把旧会话捞回来
            sessions.pop(group_key, None)
        tmp = self.session_file + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"site": "kimi", "sessions": sessions}, f,
                          ensure_ascii=False)
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, self.session_file)
            self.session_save_error = ""
        except OSError as e:
            # 回复已经拿到了，落盘失败不把整发打成失败；
            # 记下来供 probe 提示，下次会再新建一个会话
            self.session_save_error = str(e.strerror or e)

    def _refresh_tokens(self):
        """用 refresh_token 换新 token 对；成功更新内存+落盘
        返回 True，失败返回 False（不抛、不回显任何值）。"""
        if not self.refresh_token or self.transport is None:
            return False
        headers = {"Content-Type": "application/json",
                   "Accept": "application/json",
                   "Origin": "https://www.kimi.com",
                   "Referer": "https://www.kimi.com/",
                   "x-msh-platform": "web",
                   "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; "
                                  "Win64; x64) AppleWebKit/537.36 "
                                  "(KHTML, like Gecko) "
                                  "Chrome/131.0.0.0 Safari/537.36")}
        for k, v in self.extra_headers.items():
            if k.lower() not in ("authorization", "cookie",
                                 "content-type", "host",
                                 "content-length", "accept"):
                headers[k] = v
        body = json.dumps(
            {"refresh_token": self.refresh_token}).encode("utf-8")
        try:
            status, text = self.transport(
                "POST", self.refresh_endpoint, headers, body)
        except Exception:
            return False
        self._record_response(status, text)
        if status >= 400:
            return False
        try:
            data = json.loads(text)
        except ValueError:
            return False
        if isinstance(data, dict) and isinstance(
                data.get("data"), dict):
            data = data["data"]
        if not isinstance(data, dict):
            return False
        access = str(data.get("accessToken")
                     or data.get("access_token") or "").strip()
        if not access or " " in access:
            return False
        self.auth_token = access
        new_refresh = str(data.get("refreshToken")
                          or data.get("refresh_token") or "").strip()
        if new_refresh and " " not in new_refresh:
            self.refresh_token = new_refresh
        self.refreshed = True
        if self.token_file:
            tmp = self.token_file + ".tmp"
            try:
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump({"site": "kimi",
                               "access_token": self.auth_token,
                               "refresh_token": self.refresh_token}, f)
                try:
                    os.chmod(tmp, 0o600)
                except OSError:
                    pass
                os.replace(tmp, self.token_file)
                self.token_save_error = ""
            except OSError as e:
                self.token_save_error = str(e.strerror or e)
        return True

    def chat_text(self, prompt_text, group_key="default"):
        s = self.sessions.get(group_key)
        if not s["session_id"]:
            saved = self._saved_chat_id(group_key)
            if saved:
                s["session_id"] = saved
                self.reused_session = True
        try:
            reply = super().chat_text(prompt_text,
                                      group_key=group_key)
        except ProviderError as e:
            # access 约 15 分钟过期回 401：有 refresh_token 就
            # 换新 token 对重试原请求一次（只一次，刷新失败
            # 或重试还 401 就如实停下，不连环重试）
            if e.kind != "expired" or self.last_status != 401 \
                    or not self.refresh_token:
                raise
            if not self._refresh_tokens():
                raise ProviderError(
                    "Kimi access token 已过期，自动刷新也失败"
                    "（refresh_token 可能也过期/被撤销）：重新在"
                    "浏览器登录 Kimi，复制 token 对 JSON cURL"
                    "覆盖 paste.txt 再跑。", kind="expired") from e
            reply = super().chat_text(prompt_text,
                                      group_key=group_key)
        cur = _valid_kimi_chat_id(
            self.sessions.get(group_key)["session_id"])
        self._persist_chat_id(group_key, cur)
        if cur:
            self.chat_id = cur
        return reply


def make_kimi_adapter(cfg):
    cfg = cfg or {}
    return KimiAdapter(
        cookie=cfg.get("cookie", ""), enabled=cfg.get("enabled", False),
        min_interval_seconds=cfg.get("min_interval_seconds", 8),
        transport=urllib_transport(cfg.get("timeout_seconds", 60)),
        scenario=cfg.get("scenario", "SCENARIO_K2D5"),
        thinking=cfg.get("thinking", False),
        auth_token=cfg.get("auth_token", ""),
        chat_id=cfg.get("chat_id", ""),
        refresh_token=cfg.get("refresh_token", ""),
        token_file=_kimi_token_file_for_cfg(cfg) or None,
        session_file=_kimi_session_file_for_cfg(cfg) or None,
        extra_headers=cfg.get("extra_headers") or {})



# ---- DeepSeekHashV1 PoW 本地求解（纯标准库）----
# 算法：Keccak-f[1600] 只跑第 1..23 轮（跳过第 0 轮）、rate=136、
# SHA-3 填充 0x06..0x80、取前 32 字节；输入
# f"{salt}_{expire_at}_{nonce}"，nonce 在 [0, difficulty) 里找
# 摘要等于 challenge 的那个。difficulty 常见 144000，纯 Python
# 单核平均约十几秒（最坏约半分钟），挑战有效期几分钟够用。
_DS_KECCAK_RC = (
    0x0000000000008082, 0x800000000000808A, 0x8000000080008000,
    0x000000000000808B, 0x0000000080000001, 0x8000000080008081,
    0x8000000000008009, 0x000000000000008A, 0x0000000000000088,
    0x0000000080008009, 0x000000008000000A, 0x000000008000808B,
    0x800000000000008B, 0x8000000000008089, 0x8000000000008003,
    0x8000000000008002, 0x8000000000000080, 0x000000000000800A,
    0x800000008000000A, 0x8000000080008081, 0x8000000000008080,
    0x0000000080000001, 0x8000000080008008)
_DS_KECCAK_RHO_PI = tuple(zip(
    (0, 10, 20, 5, 15, 16, 1, 11, 21, 6, 7, 17, 2, 12, 22,
     23, 8, 18, 3, 13, 14, 24, 9, 19, 4),
    (0, 1, 62, 28, 27, 36, 44, 6, 55, 20, 3, 10, 43, 25, 39,
     41, 45, 15, 21, 8, 18, 2, 61, 56, 14)))


def deepseek_hash_v1(data):
    """DeepSeekHashV1 摘要（bytes -> 32 bytes）。"""
    rate = 136
    a = [0] * 25
    padded = bytearray(data)
    if len(padded) % rate == rate - 1:
        padded.append(0x86)
    else:
        padded.append(0x06)
        while len(padded) % rate != rate - 1:
            padded.append(0)
        padded.append(0x80)
    for off in range(0, len(padded), rate):
        blk = padded[off:off + rate]
        for i in range(rate // 8):
            a[i] ^= int.from_bytes(blk[i * 8:i * 8 + 8], "little")
        _ds_keccak_f23(a)
    return b"".join(a[i].to_bytes(8, "little") for i in range(4))


def _ds_keccak_f23(a):
    mask = (1 << 64) - 1
    for rc in _DS_KECCAK_RC:
        c0 = a[0] ^ a[5] ^ a[10] ^ a[15] ^ a[20]
        c1 = a[1] ^ a[6] ^ a[11] ^ a[16] ^ a[21]
        c2 = a[2] ^ a[7] ^ a[12] ^ a[17] ^ a[22]
        c3 = a[3] ^ a[8] ^ a[13] ^ a[18] ^ a[23]
        c4 = a[4] ^ a[9] ^ a[14] ^ a[19] ^ a[24]
        d0 = c4 ^ (((c1 << 1) | (c1 >> 63)) & mask)
        d1 = c0 ^ (((c2 << 1) | (c2 >> 63)) & mask)
        d2 = c1 ^ (((c3 << 1) | (c3 >> 63)) & mask)
        d3 = c2 ^ (((c4 << 1) | (c4 >> 63)) & mask)
        d4 = c3 ^ (((c0 << 1) | (c0 >> 63)) & mask)
        a[0] ^= d0; a[5] ^= d0; a[10] ^= d0; a[15] ^= d0; a[20] ^= d0
        a[1] ^= d1; a[6] ^= d1; a[11] ^= d1; a[16] ^= d1; a[21] ^= d1
        a[2] ^= d2; a[7] ^= d2; a[12] ^= d2; a[17] ^= d2; a[22] ^= d2
        a[3] ^= d3; a[8] ^= d3; a[13] ^= d3; a[18] ^= d3; a[23] ^= d3
        a[4] ^= d4; a[9] ^= d4; a[14] ^= d4; a[19] ^= d4; a[24] ^= d4
        b = [0] * 25
        for src, (dst, r) in enumerate(_DS_KECCAK_RHO_PI):
            x = a[src]
            b[dst] = (((x << r) | (x >> (64 - r))) & mask) if r else x
        for y in range(0, 25, 5):
            r0, r1, r2, r3, r4 = b[y], b[y + 1], b[y + 2], b[y + 3], b[y + 4]
            a[y] = r0 ^ ((~r1) & r2)
            a[y + 1] = r1 ^ ((~r2) & r3)
            a[y + 2] = r2 ^ ((~r3) & r4)
            a[y + 3] = r3 ^ ((~r4) & r0)
            a[y + 4] = r4 ^ ((~r0) & r1)
        a[0] ^= rc
    return a


def solve_deepseek_pow(challenge):
    """解一条 PoW 挑战，返回 answer（int）；解不出返回 None。

    challenge 须含 challenge(hex)/salt/expire_at/difficulty。
    输入恒在一个 rate 块内时走预填状态快路，否则退回通用摘要。
    """
    try:
        target = bytes.fromhex(str(challenge["challenge"]))
        salt = str(challenge["salt"])
        expire_at = int(challenge["expire_at"])
        difficulty = int(challenge["difficulty"])
    except (KeyError, TypeError, ValueError):
        return None
    if len(target) != 32 or difficulty <= 0:
        return None
    prefix = f"{salt}_{expire_at}_".encode("utf-8")
    if len(prefix) + len(str(difficulty)) >= 135:
        for nonce in range(difficulty):
            if deepseek_hash_v1(prefix + str(nonce).encode()) == target:
                return nonce
        return None
    lanes = [int.from_bytes(target[i * 8:i * 8 + 8], "little")
             for i in range(4)]
    states = {}
    for nonce in range(difficulty):
        digits = str(nonce).encode()
        st = states.get(len(digits))
        if st is None:
            blk = bytearray(136)
            blk[:len(prefix)] = prefix
            blk[len(prefix) + len(digits)] = 0x06
            blk[135] = 0x80
            st = [int.from_bytes(blk[i * 8:i * 8 + 8], "little")
                  for i in range(17)] + [0] * 8
            states[len(digits)] = st
        a = st[:]
        for j, ch in enumerate(digits):
            pos = len(prefix) + j
            a[pos // 8] ^= ch << ((pos % 8) * 8)
        _ds_keccak_f23(a)
        if a[0] == lanes[0] and a[1] == lanes[1] and \
                a[2] == lanes[2] and a[3] == lanes[3]:
            return nonce
    return None


def build_deepseek_pow_header(challenge, answer,
                              target_path="/api/v0/chat/completion"):
    payload = {"algorithm": challenge.get("algorithm")
               or "DeepSeekHashV1",
               "challenge": challenge["challenge"],
               "salt": challenge["salt"], "answer": int(answer),
               "signature": challenge["signature"],
               "target_path": target_path}
    return base64.b64encode(json.dumps(
        payload, separators=(",", ":")).encode("utf-8")).decode("ascii")


def _valid_deepseek_session_id(value):
    v = str(value or "").strip()
    return v if re.match(r"^[0-9A-Za-z][0-9A-Za-z_\-|]{3,255}$", v) and not v.startswith("0|") \
        else ""


def _read_deepseek_session_file(path):
    """读已存 DeepSeek 会话（group_key -> "chat_session_id:parent"）。
    文件不存在/坏了/形状不对都返回空 dict 当没存过，不抛错、
    不回显值。支持 {"sessions": {组: {"chat_session_id":..,
    "parent_message_id":..} 或 "id:parent"}} 与顶层同形。"""
    try:
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
    except (OSError, ValueError, TypeError):
        return {}
    if not isinstance(data, dict):
        return {}
    raw = data.get("sessions") if isinstance(
        data.get("sessions"), dict) else data
    out = {}
    for k, v in raw.items():
        sid, parent = "", ""
        if isinstance(v, dict):
            sid = _valid_deepseek_session_id(
                v.get("chat_session_id") or v.get("session_id")
                or v.get("id"))
            p = v.get("parent_message_id")
            parent = str(p) if isinstance(p, int) or \
                str(p or "").isdigit() else ""
        elif isinstance(v, str):
            a, _, b = v.partition(":")
            sid = _valid_deepseek_session_id(a)
            parent = b if b.isdigit() else ""
        if sid:
            out[str(k)] = f"{sid}:{parent}" if parent else sid
    return out


def _deepseek_session_file_for_cfg(cfg):
    """DeepSeek 会话落盘位置：配置 session_file 优先（相对路径
    按 config.json 同目录算），没填就 config 同目录
    deepseek_session.local.json（.gitignore 已挡 *.local.json）。
    reuse_session=false 时返回空串=不复用、每次新建。"""
    cfg = cfg or {}
    reuse = cfg.get("reuse_session", True)
    if isinstance(reuse, str):
        reuse = _truthy(reuse)
    if not reuse:
        return ""
    path = str(cfg.get("session_file") or "").strip()
    base = str(cfg.get("_config_dir") or "") or os.path.dirname(
        os.path.abspath(__file__))
    if not path:
        return _migrated_local_file(base, "session.deepseek.local.json", "deepseek_session.local.json")
    return path if os.path.isabs(path) else os.path.join(base, path)


def _ds_value_shape(v):
    """一个值的形状描述：只报类型/键名/长度，绝不带内容。"""
    if isinstance(v, str):
        return f"str:{len(v)}"
    if isinstance(v, list):
        inner = ",".join(sorted({_ds_value_shape(x).split(":")[0]
                                 for x in v[:20]})) or "empty"
        return f"list:{len(v)}[{inner}]"
    if isinstance(v, dict):
        return "dict{" + ",".join(sorted(str(k) for k in v)) + "}"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, (int, float)):
        return "num"
    if v is None:
        return "null"
    return type(v).__name__


def _ds_fragments_shape(obj):
    """从一层 dict 里找 fragments 列表，报 [TYPE:content长度]。"""
    if not isinstance(obj, dict):
        return ""
    frags = None
    if isinstance(obj.get("fragments"), list):
        frags = obj["fragments"]
    elif isinstance(obj.get("response"), dict) and isinstance(
            obj["response"].get("fragments"), list):
        frags = obj["response"]["fragments"]
    if frags is None:
        return ""
    parts = []
    for f in frags[:20]:
        if isinstance(f, dict):
            c = f.get("content")
            parts.append(f"{f.get('type') or '?'}:"
                         f"{len(c) if isinstance(c, str) else _ds_value_shape(c)}")
        else:
            parts.append(_ds_value_shape(f))
    return "fragments=[" + ",".join(parts) + "]"


def _ds_sse_events(text):
    """切 SSE 事件 [(event名, data原文)]。DeepSeek 的 patch
    流可能一条 data: 一行、事件间不空行，也可能标准空行
    分隔；已攒的 data 能独立解析成 JSON 时，下一条 data:
    就开新事件，不把多条 patch 并成一坨解析失败。"""
    events = []
    cur_event, cur_data = "", []

    def _flush():
        nonlocal cur_event, cur_data
        if cur_data:
            events.append((cur_event, "\n".join(cur_data)))
        cur_event, cur_data = "", []

    def _complete(parts):
        try:
            json.loads("\n".join(parts))
            return True
        except ValueError:
            return False

    for raw in (text or "").splitlines():
        line = raw.strip()
        if line.startswith("event:"):
            _flush()
            cur_event = line[6:].strip()
        elif line.startswith("data:"):
            if cur_data and _complete(cur_data):
                _flush()
            cur_data.append(line[5:].strip())
        elif not line:
            _flush()
        elif line.startswith("{") or line.startswith("["):
            _flush()
            events.append(("", line))
    _flush()
    return events


def deepseek_shape_lines(text, max_lines=60):
    """DeepSeek SSE 形状诊断：每条事件只打结构不打内容——
    event 名、data 顶层键、p/o 值、v 类型与字符串长度、
    fragments 的 type 与 content 长度。连续同形状事件合并
    计数（流式增量一条条打会刷屏），v 字符串长度累计。
    脱敏：不含 cookie/token/正文，使用者可整段发回定位
    patch 形状。"""
    events = _ds_sse_events(text)

    rows = []  # [签名, 展示, 次数, v字符串总长]
    for ev, payload in events:
        if payload == "[DONE]":
            sig = desc = f"event={ev or '-'} [DONE]"
            vlen = 0
        else:
            try:
                data = json.loads(payload)
            except ValueError:
                sig = desc = (f"event={ev or '-'} 非JSON"
                              f" len={len(payload)}")
                vlen = 0
                rows.append([sig, desc, 1, vlen])
                continue
            if isinstance(data, dict):
                keys = ",".join(sorted(str(k) for k in data))
                p = str(data.get("p") or "")
                o = str(data.get("o") or "")
                v = data.get("v")
                vlen = len(v) if isinstance(v, str) else 0
                frag = _ds_fragments_shape(data) or \
                    _ds_fragments_shape(v)
                sub = ""
                if isinstance(v, list) and v and all(
                        isinstance(x, dict) and
                        ("p" in x or "o" in x) for x in v[:20]):
                    sub = " sub=[" + ";".join(
                        f"p={x.get('p') or ''} o={x.get('o') or ''} "
                        f"v={_ds_value_shape(x.get('v'))}"
                        for x in v[:10]) + "]"
                    vlen = sum(len(x.get("v")) for x in v
                               if isinstance(x.get("v"), str))
                desc = (f"event={ev or '-'} keys={{{keys}}}"
                        + (f" p={p}" if p else "")
                        + (f" o={o}" if o else "")
                        + (f" v={_ds_value_shape(v)}"
                           if "v" in data else "")
                        + (f" {frag}" if frag else "") + sub)
                # 签名抹掉长度数字，同形状流式增量才能合并计数
                sig = re.sub(r":\d+", ":N", desc)
            else:
                desc = f"event={ev or '-'} data={_ds_value_shape(data)}"
                sig = re.sub(r":\d+", ":N", desc)
                vlen = 0
        if rows and rows[-1][0] == sig:
            rows[-1][2] += 1
            rows[-1][3] += vlen
        else:
            rows.append([sig, desc, 1, vlen])
    lines = []
    for _sig, desc, count, vlen in rows[:max_lines]:
        extra = f" ×{count}" if count > 1 else ""
        if count > 1 and vlen:
            extra += f"（v字符串共{vlen}字）"
        lines.append(desc + extra)
    if len(rows) > max_lines:
        lines.append(f"…还有 {len(rows) - max_lines} 组形状未显示")
    return lines


class DeepSeekAdapter(CookieSiteAdapter):
    """DeepSeek 网页版适配器（实验，默认关，未真 cookie 验证）。

    公开逆向形状：先 POST /api/v0/chat_session/create {} 建会话
    （id 在 data.biz_data.chat_session.id），再 POST
    /api/v0/chat/completion {chat_session_id, parent_message_id,
    model_type, prompt, ref_file_ids, thinking_enabled,
    search_enabled, action}，响应 SSE JSON-patch fragments
    （type=THINK 思考不进正文、RESPONSE 正文）。
    鉴权不是纯 cookie：网页 userToken 作 Authorization Bearer，
    cookie（ds_session_id 等）一并带上；两者都由使用者填本地
    私有配置（auth_token + cookie），不提取不回显不落日志。
    每条 completion 还要 PoW：先 POST
    /api/v0/chat/create_pow_challenge {target_path} 拿挑战，
    本地纯 Python 解 DeepSeekHashV1（见 solve_deepseek_pow），
    组 base64 JSON 作 X-Ds-Pow-Response 头；每发新挑战新解，
    cURL里复制来的旧 X-Ds-Pow-Response 一律丢弃不用。
    解不出/挑战接口变了如实停下不重试。会话默认复用：
    chat_session_id+parent_message_id 按 group_key 落盘
    session_file（默认 config 同目录
    deepseek_session.local.json，不进仓），probe 与正式
    调用续聊同一会话、不每次新建刷满网页会话列表；
    已存会话失效（4xx/抽不到回复）清掉新建重试一次并
    提示。想开新会话删该文件，或 reuse_session=false
    每次新建不落盘。临时测试后关 enabled 删配置。
    """
    site = "deepseek"
    endpoint = "https://chat.deepseek.com/api/v0/chat/completion"
    create_endpoint = ("https://chat.deepseek.com"
                       "/api/v0/chat_session/create")
    pow_endpoint = ("https://chat.deepseek.com"
                    "/api/v0/chat/create_pow_challenge")
    pow_target_path = "/api/v0/chat/completion"

    def __init__(self, *a, auth_token="", model_type="default",
                 thinking=False, search=False, extra_headers=None,
                 session_file=None, **kw):
        super().__init__(*a, **kw)
        self.auth_token = auth_token or ""
        self.model_type = model_type or "default"
        self.thinking = bool(thinking)
        self.search = bool(search)
        # cURL复制来的 X-Ds-Pow-Response 是上一发的旧答案，
        # 每发必须新解，旧值丢弃（其余签名/版本头保留）。
        self.extra_headers = {str(k): str(v) for k, v in
                              (extra_headers or {}).items()
                              if v not in (None, "")
                              and str(k).lower() != "x-ds-pow-response"}
        self._pow_header = ""
        # None=不落盘（直接构造/自测）；工厂按配置给默认路径
        self.session_file = session_file or None
        self.reused_session = False
        self.session_reset = False
        self.session_save_error = ""
        self.last_shape = []

    def _record_response(self, status, text):
        summary = super()._record_response(status, text)
        # 形状诊断只留结构（键名/p/o/长度），供 probe 打出来
        # 定位 patch 形状；不含正文/cookie，可整段发回
        self.last_shape = deepseek_shape_lines(text)
        return summary

    def _headers(self, pow_header=None):
        h = {"Content-Type": "application/json",
             "Accept": "text/event-stream",
             "Origin": "https://chat.deepseek.com",
             "Referer": "https://chat.deepseek.com/",
             "X-Client-Platform": "web",
             "X-Client-Version": "1.0.0",
             "X-Client-Locale": "zh_CN",
             "X-Client-Bundle-Id": "com.deepseek.chat"}
        if self.auth_token:
            h["Authorization"] = f"Bearer {self.auth_token}"
        h.update(self.extra_headers)
        ph = self._pow_header if pow_header is None else pow_header
        if ph:
            h["X-Ds-Pow-Response"] = ph
        return h

    def build_create_request(self):
        return ("POST", self.create_endpoint, self._headers(), b"{}")

    def build_request(self, prompt_text, session_id=None):
        if not session_id:
            raise ProviderError(
                "DeepSeek 还没建会话：先走 chat_session/create。",
                kind="not_configured")
        sid, _, parent = str(session_id).partition(":")
        payload = {"chat_session_id": sid,
                   "parent_message_id": int(parent) if parent.isdigit()
                   else None,
                   "model_type": self.model_type,
                   "prompt": prompt_text, "ref_file_ids": [],
                   "thinking_enabled": self.thinking,
                   "search_enabled": self.search, "action": None}
        return ("POST", self.endpoint, self._headers(),
                json.dumps(payload, ensure_ascii=False).encode("utf-8"))

    @staticmethod
    def _find_session(obj):
        if isinstance(obj, dict):
            cs = obj.get("chat_session")
            if isinstance(cs, dict) and cs.get("id"):
                return str(cs["id"])
            for v in obj.values():
                r = DeepSeekAdapter._find_session(v)
                if r:
                    return r
        elif isinstance(obj, list):
            for v in obj:
                r = DeepSeekAdapter._find_session(v)
                if r:
                    return r
        return None

    def extract_reply(self, status, text):
        # fragments 是有状态的 JSON-patch 流，形状变体很多，
        # 状态机全兼容（2026-12-25 真机两次漏抽的教训）：
        # - 初始快照 {"v":{"response":{"fragments":[...]}}} 或
        #   {"response":{...}} / {"fragments":[...]}
        # - content 增量 {"p":"response/fragments/-1/content",
        #   "o":"APPEND","v":".."}，p 也可能不带 response 前缀、
        #   带前导 /、下标非 -1、没带 o（默认追加）
        # - {"p":"response/fragments","o":"APPEND","v":[{...}]}
        #   追加新 fragment，或 p 到 fragments/<下标> 的整块
        #   追加/覆盖，v 是 dict（{"content":".."} 或整 fragment）
        # - o=BATCH 且 v 是 patch 列表，逐条递归应用
        # - v 嵌套 dict 里再套一层 patch / response 快照
        # - 裸 {"v":".."}（无 p/o，真机 2026-12-25 形状诊断
        #   实锤：初始1字+APPEND1字后 145 条裸 v 共210字）是
        #   延续最近一个 content patch 目标的增量，记住目标
        #   按 APPEND 拼；裸 v 非字符串按原形状处理、不误吞；
        #   还没见过 content 目标的裸 v 字符串不猜、不进正文
        # THINK 等非 RESPONSE fragment 只进状态不进正文，
        # 增量打到它身上也不会串出来。快照重播不重复拼。
        fragments, session_id, msg_id = [], None, None
        last_target_segs = None  # 最近一个带 p 的 patch 目标路径

        def _text_of(content):
            if isinstance(content, str):
                return content
            if isinstance(content, dict):
                for k in ("content", "text", "value"):
                    if k in content:
                        return _text_of(content[k])
                return ""
            if isinstance(content, list):
                return "".join(_text_of(x) for x in content)
            return ""

        def _norm(f):
            if not isinstance(f, dict):
                return None
            return {"type": str(f.get("type") or "RESPONSE"),
                    "content": _text_of(f.get("content"))}

        def _snapshot(frags):
            snap = [x for x in (_norm(f) for f in frags) if x] \
                if isinstance(frags, list) else []
            if not snap:
                return
            if not fragments:
                fragments.extend(snap)
                return
            # 重播/旧快照不重复拼；更新更全的快照才替换当前状态
            cur = [(f["type"], f["content"]) for f in fragments]
            new = [(f["type"], f["content"]) for f in snap]
            if new == cur:
                return
            if sum(len(c) for _, c in new) >= \
                    sum(len(c) for _, c in cur):
                fragments[:] = snap

        def _append_frags(frags):
            for f in frags if isinstance(frags, list) else []:
                nf = _norm(f)
                if nf:
                    fragments.append(nf)

        def _ensure(idx):
            """下标落到真实 fragment：-1=最后一个，没有就建；
            正下标超出就补空位（patch 可能先于快照到）。"""
            if idx < 0:
                if not fragments:
                    fragments.append({"type": "RESPONSE",
                                      "content": ""})
                return len(fragments) - 1
            while len(fragments) <= idx:
                fragments.append({"type": "RESPONSE", "content": ""})
            return idx

        def _apply_content(idx, v, op):
            frag = fragments[_ensure(idx)]
            piece = _text_of(v)
            if op in ("SET", "REPLACE"):
                frag["content"] = piece
            else:  # APPEND 或没带 o：流式增量默认追加
                frag["content"] += piece

        def _apply_fragment_at(idx, f, op):
            nf = _norm(f)
            if nf is None:
                # v 不是 fragment 形状就当 content 增量
                _apply_content(idx, f, op)
                return
            if op in ("SET", "REPLACE") or idx < 0 or \
                    idx >= len(fragments):
                if idx < 0 or idx >= len(fragments):
                    fragments.append(nf)
                else:
                    fragments[idx] = nf
                return
            frag = fragments[idx]
            if not frag["content"] and frag["type"] == "RESPONSE":
                frag["type"] = nf["type"]
            frag["content"] += nf["content"]

        def _apply_response(resp):
            nonlocal msg_id
            if not isinstance(resp, dict):
                return
            if resp.get("message_id"):
                msg_id = resp["message_id"]
            if isinstance(resp.get("fragments"), list):
                _snapshot(resp["fragments"])

        def _apply_patch(data, depth=0):
            nonlocal msg_id, last_target_segs
            if depth > 8:
                return
            if isinstance(data, list):
                for item in data:
                    _apply_patch(item, depth + 1)
                return
            if not isinstance(data, dict):
                return
            if data.get("response_message_id"):
                msg_id = data["response_message_id"]
            if data.get("message_id") and (
                    "fragments" in data or "response" in data):
                msg_id = data["message_id"]
            pth = str(data.get("p") or "").strip().strip("/")
            segs = [s for s in pth.split("/") if s != ""]
            op = str(data.get("o") or "").upper()
            v = data.get("v")
            if segs:
                # 新 p 事件更新最近目标（BATCH 子项逐条覆盖，
                # 收尾的 status/usage 目标会让后续裸 v 不再
                # 误拼进正文）
                last_target_segs = segs
            elif set(data) == {"v"} and isinstance(v, str):
                # 裸 {"v":".."}：延续最近 patch 目标的增量。
                # 目标是 fragments content 才拼；目标是别的
                # 路径或还没见过目标就不猜、不进正文。裸 v
                # 非字符串不在这里处理，落到下面按形状走。
                tgt = last_target_segs or []
                if "fragments" in tgt:
                    rest = tgt[tgt.index("fragments") + 1:]
                    if not rest or rest == ["content"]:
                        _apply_content(-1, v, "APPEND")
                    elif len(rest) >= 2 and \
                            rest[0].lstrip("-").isdigit() and \
                            rest[1] == "content":
                        _apply_content(int(rest[0]), v, "APPEND")
                elif tgt and tgt[-1] == "content":
                    _apply_content(-1, v, "APPEND")
                return
            if op == "BATCH" and isinstance(v, list):
                for item in v:
                    if isinstance(item, dict) and pth and \
                            not item.get("p"):
                        item = {**item, "p": pth}
                    _apply_patch(item, depth + 1)
                return
            if "fragments" in segs:
                rest = segs[segs.index("fragments") + 1:]
                if not rest:
                    # p 到 fragments 本身：列表追加/快照、单块追加
                    if isinstance(v, list):
                        if op in ("SET", "REPLACE"):
                            _snapshot(v)
                        else:
                            _append_frags(v)
                    elif isinstance(v, dict):
                        _apply_fragment_at(-1, v, op)
                    elif isinstance(v, str):
                        _apply_content(-1, v, op)
                    return
                if rest[0].lstrip("-").isdigit():
                    idx = int(rest[0])
                    if len(rest) == 1:
                        if isinstance(v, dict):
                            _apply_fragment_at(idx, v, op)
                        else:
                            _apply_content(idx, v, op)
                    elif rest[1] == "content":
                        _apply_content(idx, v, op)
                    elif rest[1] == "type" and isinstance(v, str):
                        fragments[_ensure(idx)]["type"] = v
                    return
                if rest == ["content"]:
                    _apply_content(-1, v, op)
                    return
            # 无 fragments 路径：快照/嵌套形状
            _apply_response(data.get("response"))
            if isinstance(data.get("fragments"), list):
                _snapshot(data["fragments"])
            if isinstance(data.get("data"), dict):
                _apply_patch(data["data"], depth + 1)
            if isinstance(v, dict):
                if "p" in v or "o" in v:
                    _apply_patch(v, depth + 1)
                _apply_response(v.get("response"))
                if isinstance(v.get("fragments"), list):
                    _snapshot(v["fragments"])
                elif v.get("type") and "content" in v and pth:
                    _apply_fragment_at(-1, v, op)
                if isinstance(v.get("data"), dict):
                    _apply_patch(v["data"], depth + 1)
            elif isinstance(v, list):
                if v and all(isinstance(x, dict) and
                             ("p" in x or "o" in x) for x in v):
                    for item in v:
                        _apply_patch(item, depth + 1)
                elif v and all(isinstance(x, dict) and
                               "type" in x for x in v):
                    if op in ("SET", "REPLACE"):
                        _snapshot(v)
                    else:
                        _append_frags(v)
                elif pth.endswith("content"):
                    _apply_content(-1, v, op)
            elif isinstance(v, str) and segs and \
                    segs[-1] == "content":
                _apply_content(-1, v, op)

        for _ev, payload in _ds_sse_events(text):
            if not payload or payload == "[DONE]":
                continue
            try:
                data = json.loads(payload)
            except ValueError:
                continue
            session_id = session_id or self._find_session(data)
            _apply_patch(data)
        reply = "".join(f["content"] for f in fragments
                        if f["type"] == "RESPONSE").strip()
        if not reply:
            raise ProviderError(
                "DeepSeek 响应抽不到回复：可能 PoW 被拒（INVALID_POW_RESPONSE）/userToken 过期/"
                "接口已变，已停下不重试；人工打开网页确认后再决定。"
                "probe 的形状诊断行可发回定位（不含正文）。",
                kind="bad_response")
        if msg_id:
            session_id = f"{session_id or ''}:{msg_id}"
        return reply, session_id


    @staticmethod
    def _find_pow_challenge(obj):
        if isinstance(obj, dict):
            if obj.get("challenge") and obj.get("salt") and \
                    obj.get("signature"):
                return obj
            for v in obj.values():
                r = DeepSeekAdapter._find_pow_challenge(v)
                if r:
                    return r
        elif isinstance(obj, list):
            for v in obj:
                r = DeepSeekAdapter._find_pow_challenge(v)
                if r:
                    return r
        return None

    def _fetch_pow_header(self):
        """拿一条新挑战本地解，返回 X-Ds-Pow-Response 头值。"""
        headers = self._headers(pow_header="")
        headers.setdefault("Cookie", self.cookie)
        body = json.dumps({"target_path": self.pow_target_path}).encode()
        status, text = self.transport("POST", self.pow_endpoint,
                                      headers, body)
        self._record_response(status, text)
        check_response_text(text)
        if status >= 400:
            kind = "rate_limited" if status == 429 else \
                "expired" if status in (401, 403) else "upstream"
            raise ProviderError(
                f"DeepSeek PoW 挑战接口返回 HTTP {status}，已停下不重试。",
                kind=kind)
        try:
            challenge = self._find_pow_challenge(json.loads(text))
        except ValueError:
            challenge = None
        if not challenge:
            raise ProviderError(
                "DeepSeek PoW 挑战抽不到（challenge/salt/signature "
                "缺失）：接口可能已变，已停下不重试。",
                kind="bad_response")
        algo = str(challenge.get("algorithm") or "DeepSeekHashV1")
        if algo != "DeepSeekHashV1":
            raise ProviderError(
                f"DeepSeek PoW 算法变成 {algo}，本地求解器不认识，"
                "已停下不重试。", kind="bad_response")
        answer = solve_deepseek_pow(challenge)
        if answer is None:
            raise ProviderError(
                "DeepSeek PoW 本地没解出（difficulty 内无匹配或"
                "挑战字段不全），已停下不重试。", kind="bad_response")
        return build_deepseek_pow_header(challenge, answer,
                                         self.pow_target_path)

    def _persist_session(self, group_key):
        if not self.session_file:
            return
        cur = self.sessions.get(group_key)["session_id"] or ""
        sid, _, parent = str(cur).partition(":")
        sid = _valid_deepseek_session_id(sid)
        sessions = {}
        for k, v in _read_deepseek_session_file(
                self.session_file).items():
            a, _, b = v.partition(":")
            sessions[k] = {"chat_session_id": a,
                           "parent_message_id":
                           int(b) if b.isdigit() else None}
        if sid:
            sessions[group_key] = {
                "chat_session_id": sid,
                "parent_message_id":
                int(parent) if parent.isdigit() else None}
        else:
            sessions.pop(group_key, None)
        tmp = self.session_file + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"site": "deepseek",
                           "sessions": sessions}, f,
                          ensure_ascii=False)
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, self.session_file)
            self.session_save_error = ""
        except OSError as e:
            # 回复已经拿到了，落盘失败不把整发打成失败；
            # 记下来供 probe 提示，下次会再新建一个会话
            self.session_save_error = str(e.strerror or e)

    def _chat_once(self, prompt_text, group_key):
        if not self.sessions.get(group_key)["session_id"]:
            self._limiter.wait()
            method, url, headers, body = \
                self.build_create_request()
            headers = dict(headers)
            headers.setdefault("Cookie", self.cookie)
            status, text = self.transport(method, url, headers, body)
            self._record_response(status, text)
            check_response_text(text)
            if status >= 400:
                kind = "rate_limited" if status == 429 else \
                    "expired" if status in (401, 403) else "upstream"
                raise ProviderError(
                    f"DeepSeek 建会话返回 HTTP {status}，已停下不重试。",
                    kind=kind)
            try:
                sid = self._find_session(json.loads(text))
            except ValueError:
                sid = None
            if not sid:
                raise ProviderError(
                    "DeepSeek 建会话抽不到会话 id：接口可能已变，已停下。",
                    kind="bad_response")
            self.sessions.get(group_key)["session_id"] = sid
        before = self.sessions.get(group_key)["session_id"]
        self._pow_header = self._fetch_pow_header()
        try:
            reply = super().chat_text(prompt_text,
                                      group_key=group_key)
        finally:
            self._pow_header = ""
        cur = self.sessions.get(group_key)["session_id"] or ""
        if cur.startswith(":") and before:
            self.sessions.get(group_key)["session_id"] = \
                before.split(":")[0] + cur
        return reply

    def chat_text(self, prompt_text, group_key="default"):
        if not self.enabled or not self.cookie or \
                self.cookie.startswith("YOUR_") or \
                self.transport is None:
            return super().chat_text(prompt_text,
                                     group_key=group_key)
        s = self.sessions.get(group_key)
        reused_saved = False
        if not s["session_id"] and self.session_file:
            saved = _read_deepseek_session_file(
                self.session_file).get(group_key, "")
            if saved:
                s["session_id"] = saved
                self.reused_session = True
                reused_saved = True
        try:
            reply = self._chat_once(prompt_text, group_key)
        except ProviderError as e:
            # 已存会话失效（会话被删/parent 链断了回 4xx，或
            # 200 但抽不到回复）：清掉已存会话新建重试一次。
            # 401/403 是鉴权过期、429 是限流，新建也救不了，
            # 不重试不绕过。只重试一次，不连环。
            stale = reused_saved and (
                self.last_status in (400, 404, 409, 410, 422) or
                e.kind == "bad_response")
            if not stale:
                raise
            s["session_id"] = None
            self.reused_session = False
            self.session_reset = True
            self._persist_session(group_key)
            reply = self._chat_once(prompt_text, group_key)
        self._persist_session(group_key)
        return reply

def make_deepseek_adapter(cfg):
    cfg = cfg or {}
    return DeepSeekAdapter(
        cookie=cfg.get("cookie", ""), enabled=cfg.get("enabled", False),
        min_interval_seconds=cfg.get("min_interval_seconds", 8),
        transport=urllib_transport(cfg.get("timeout_seconds", 60)),
        auth_token=cfg.get("auth_token", ""),
        model_type=cfg.get("model_type", "default"),
        thinking=cfg.get("thinking", False),
        search=cfg.get("search", False),
        session_file=_deepseek_session_file_for_cfg(cfg) or None,
        extra_headers=cfg.get("extra_headers") or {})


class QwenAdapter(CookieSiteAdapter):
    """千问网页版适配器（实验，默认关，未真 cookie 验证）。

    公开逆向形状：先 POST https://chat.qwen.ai/api/v2/chats/new
    {title, models, chat_mode, chat_type, timestamp} 拿 chat_id，
    再 POST /api/v2/chat/completions?chat_id=... {stream, version
    2.1, incremental_output, chat_id, chat_mode, model, parent_id,
    messages:[{fid, parentId, childrenIds, role, content,
    user_action, files, timestamp, models, chat_type,
    feature_config:{thinking_enabled, output_schema}, sub_chat_type}],
    timestamp}，响应 SSE choices[].delta.content（phase=think
    不进正文），多轮用 response_id 作下轮 parent_id。
    鉴权：完整 cookie（须含 cna/ssxmod_itna/token 等）填本地
    私有配置，不提取不回显；阿里 WAF 还要 bx-ua 等签名头，
    纯本地无法可靠生成，只能 extra_headers 临时填当前值，
    缺签名被 WAF 拦如实停下不绕过。临时测试后关 enabled 删配置。
    """
    site = "qwen"
    endpoint = "https://chat.qwen.ai/api/v2/chat/completions"
    create_endpoint = "https://chat.qwen.ai/api/v2/chats/new"

    # qwen_mode：signed=cURL签名头+换文本（原路）；unsigned=去掉
    # bx-* WAF 签名头只靠 cookie 换文本；verbatim=cURL原样重放
    # 不换文本（仅对照诊断，会把原话再发一遍）；intl=强制
    # chat.qwen.ai 建会话+completions（须贴该站cURL/cookie）。
    MODES = ("signed", "unsigned", "verbatim", "intl")

    def __init__(self, *a, model="qwen3.7-plus", thinking=False,
                 extra_headers=None, body_template=None,
                 extra_query=None, endpoint_path="",
                 paste_origin="", content_type="", accept="",
                 auth_token="", qwen_mode="signed",
                 **kw):
        super().__init__(*a, **kw)
        self.model = model or "qwen3.7-plus"
        self.thinking = bool(thinking)
        self.auth_token = str(auth_token or "")
        mode = str(qwen_mode or "signed").strip().lower()
        self.qwen_mode = mode if mode in self.MODES else "signed"
        self.extra_headers = clean_extra_headers(extra_headers)
        self.body_template = body_template if isinstance(
            body_template, dict) else None
        self.extra_query = dict(extra_query or {})
        self.content_type = content_type or ""
        self.accept = accept or ""
        origin = str(paste_origin or "").rstrip("/")
        self.paste_origin = origin
        if self.qwen_mode == "intl":
            # 国际版路：不沿用 qianwen.com 的 endpoint/模板，
            # 走 chat.qwen.ai 建会话+completions 原生形状。
            self.origin = "https://chat.qwen.ai"
            self.endpoint = ("https://chat.qwen.ai"
                             "/api/v2/chat/completions")
            self.body_template = None
            self.extra_query = {}
        elif origin and urllib.parse.urlparse(origin).netloc.endswith(
                ("qianwen.com", "qwen.ai")):
            self.origin = origin
            ep = str(endpoint_path or "")
            if ep.startswith("/") and ep != "/":
                self.endpoint = origin + ep
        else:
            self.origin = "https://chat.qwen.ai"

    def _headers(self):
        h = {"Content-Type": self.content_type or "application/json",
             "Accept": self.accept or "text/event-stream",
             "Origin": self.origin,
             "Referer": self.origin + "/"}
        if "chat.qwen.ai" in self.origin:
            h.update({"Version": "0.2.66", "Source": "web"})
            # 国际版鉴权靠 Authorization Bearer（cURL拆到的
            # auth_token 优先，其次 cookie 里的 token= 同值）；
            # 之前 auth_token 被丢掉、只带 cookie 会 401。
            token = self.auth_token
            if not token:
                m = re.search(r"(?:^|;\s*)token=([^;]+)",
                              self.cookie or "")
                token = m.group(1).strip() if m else ""
            if token:
                h["Authorization"] = "Bearer " + token
        # cURL签名头（bx-ua/bx-umidtoken/x-* 等）原样保留覆盖默认；
        # unsigned 路去掉 bx-* WAF 签名头（旧签名绑请求/过期时
        # 带上反而被 punish，只靠 cookie 试一条对照路）。
        for k, v in self.extra_headers.items():
            if self.qwen_mode == "unsigned" and \
                    str(k).lower().startswith("bx-"):
                continue
            h[k] = v
        return h

    @staticmethod
    def _replace_text(obj, prompt_text):
        """模板只换用户文本，其余字段逐字保留（签名可能绑 body）。"""
        keys = ("content", "text", "query", "prompt", "input",
                "question", "message")
        if isinstance(obj, dict):
            msgs = obj.get("messages")
            if isinstance(msgs, list) and msgs:
                for m in reversed(msgs):
                    if isinstance(m, dict) and QwenAdapter._replace_text(
                            m, prompt_text):
                        return True
            for k in keys:
                if isinstance(obj.get(k), str) and obj[k]:
                    obj[k] = prompt_text
                    return True
            return any(QwenAdapter._replace_text(v, prompt_text)
                       for v in obj.values())
        if isinstance(obj, list):
            return any(QwenAdapter._replace_text(v, prompt_text)
                       for v in reversed(obj))
        return False

    def build_create_request(self):
        payload = {"title": "新对话", "models": [self.model],
                   "chat_mode": "normal", "chat_type": "t2t",
                   "timestamp": int(time.time() * 1000)}
        return ("POST", self.create_endpoint, self._headers(),
                json.dumps(payload, ensure_ascii=False).encode("utf-8"))

    def build_request(self, prompt_text, session_id=None):
        if self.body_template:
            payload = copy.deepcopy(self.body_template)
            if self.qwen_mode != "verbatim":
                self._replace_text(payload, prompt_text)
            # chat_id 对齐：国际版 completions 的 query 参数与
            # body chat_id 必须一致，cmd cURL解析残留的 ^ 或
            # 旧 query 都会让站点回 Bad_Request。以 body 为准
            # 同步 query 与 x-chat-id 头；body 没有就用清洗后
            # 的 query 值补进 body。
            query = {k: str(v).rstrip("^")
                     for k, v in self.extra_query.items()}
            body_cid = str(payload.get("chat_id") or "").rstrip("^")
            if body_cid:
                payload["chat_id"] = body_cid
                if "chat_id" in query or \
                        "chat.qwen.ai" in self.origin:
                    query["chat_id"] = body_cid
            elif query.get("chat_id"):
                payload["chat_id"] = query["chat_id"]
                body_cid = query["chat_id"]
            url = self.endpoint
            if query:
                url += "?" + urllib.parse.urlencode(query)
            headers = self._headers()
            if body_cid:
                for hk in list(headers):
                    if hk.lower() == "x-chat-id":
                        headers[hk] = body_cid
            return ("POST", url, headers,
                    json.dumps(payload, ensure_ascii=False,
                               separators=(",", ":")).encode("utf-8"))
        if not session_id:
            raise ProviderError(
                "千问还没建会话：先走 chats/new 拿 chat_id。",
                kind="not_configured")
        chat_id, _, parent = str(session_id).partition(":")
        payload = {
            "stream": True, "version": "2.1",
            "incremental_output": True, "chat_id": chat_id,
            "chat_mode": "normal", "model": self.model,
            "parent_id": parent or None,
            "messages": [{
                "fid": str(uuid.uuid4()),
                "parentId": parent or None, "childrenIds": [],
                "role": "user", "content": prompt_text,
                "user_action": "chat", "files": [],
                "timestamp": int(time.time()),
                "models": [self.model], "chat_type": "t2t",
                "feature_config": {
                    "thinking_enabled": self.thinking,
                    "output_schema": "phase",
                    "auto_thinking": self.thinking,
                    "research_mode": "normal", "auto_search": False},
                "extra": {"meta": {"subChatType": "t2t"}},
                "sub_chat_type": "t2t"}],
            "timestamp": int(time.time() * 1000)}
        url = self.endpoint + "?chat_id=" + urllib.parse.quote(chat_id)
        return ("POST", url, self._headers(),
                json.dumps(payload, ensure_ascii=False).encode("utf-8"))

    @staticmethod
    def _find_chat_id(obj):
        if isinstance(obj, dict):
            for k in ("chat_id", "chatId", "id"):
                if obj.get(k):
                    return str(obj[k])
            for v in obj.values():
                r = QwenAdapter._find_chat_id(v)
                if r:
                    return r
        elif isinstance(obj, list):
            for v in obj:
                r = QwenAdapter._find_chat_id(v)
                if r:
                    return r
        return None

    def extract_reply(self, status, text):
        parts, chat_id, response_id = [], None, None
        for line in (text or "").splitlines():
            line = line.strip()
            if line.startswith("data:"):
                line = line[5:].strip()
            if not line or line == "[DONE]" or line.startswith("event:"):
                continue
            try:
                data = json.loads(line)
            except ValueError:
                continue
            if not isinstance(data, dict):
                continue
            if data.get("chat_id"):
                chat_id = str(data["chat_id"])
            if data.get("response_id"):
                response_id = str(data["response_id"])
            for ch in data.get("choices") or []:
                delta = (ch or {}).get("delta") or {}
                if delta.get("phase") in ("think", "thinking"):
                    continue
                if isinstance(delta.get("content"), str):
                    parts.append(delta["content"])
                if delta.get("response_id"):
                    response_id = str(delta["response_id"])
        if not parts:
            # qianwen.com 形状未知：递归捞 delta/text/answer 串
            def walk(o):
                if isinstance(o, dict):
                    for k, v in o.items():
                        if k in ("delta", "text", "answer", "reply") \
                                and isinstance(v, str) and v:
                            parts.append(v)
                        elif k == "content" and isinstance(v, str) and v:
                            parts.append(v)
                        else:
                            walk(v)
                elif isinstance(o, list):
                    for v in o:
                        walk(v)
            for line in (text or "").splitlines():
                line = line.strip()
                if line.startswith("data:"):
                    line = line[5:].strip()
                try:
                    walk(json.loads(line))
                except ValueError:
                    continue
        reply = "".join(parts).strip()
        if not reply:
            if "rgv587" in (text or "") or "aliyun_waf" in (text or ""):
                raise ProviderError(
                    "千问被阿里 WAF 拦下（punish/rgv587）：bx-ua 等"
                    "签名绑请求或已过期。换路对照跑 "
                    "--probe-qwen-diag（去签名头/原样重放/"
                    "chat.qwen.ai），别反复复制同一cURL硬冲。",
                    kind="risk")
            raise ProviderError(
                "千问响应抽不到回复：可能 WAF 签名缺失/cookie 过期/"
                "接口已变，已停下不重试；人工打开网页确认后再决定。",
                kind="bad_response")
        sid = None
        if chat_id:
            sid = f"{chat_id}:{response_id}" if response_id else chat_id
        return reply, sid

    def chat_text(self, prompt_text, group_key="default"):
        if not self.enabled or not self.cookie or \
                self.cookie.startswith("YOUR_") or self.transport is None:
            return super().chat_text(prompt_text, group_key=group_key)
        if not self.body_template and \
                not self.sessions.get(group_key)["session_id"]:
            self._limiter.wait()
            method, url, headers, body = self.build_create_request()
            headers = dict(headers)
            headers.setdefault("Cookie", self.cookie)
            status, text = self.transport(method, url, headers, body)
            self._record_response(status, text)
            check_response_text(text)
            if status >= 400:
                kind = "rate_limited" if status == 429 else \
                    "expired" if status in (401, 403) else "upstream"
                raise ProviderError(
                    f"千问建会话返回 HTTP {status}，已停下不重试"
                    "（可能缺 WAF 签名头）。", kind=kind)
            try:
                sid = self._find_chat_id(json.loads(text))
            except ValueError:
                sid = None
            if not sid:
                raise ProviderError(
                    "千问建会话抽不到 chat_id：接口可能已变，已停下。",
                    kind="bad_response")
            self.sessions.get(group_key)["session_id"] = sid
        # 保留 chat_id：extract 没带回时不丢会话
        before = self.sessions.get(group_key)["session_id"]
        reply = super().chat_text(prompt_text, group_key=group_key)
        if not self.sessions.get(group_key)["session_id"]:
            self.sessions.get(group_key)["session_id"] = before
        return reply


def make_qwen_adapter(cfg):
    cfg = cfg or {}
    return QwenAdapter(
        cookie=cfg.get("cookie", ""), enabled=cfg.get("enabled", False),
        min_interval_seconds=cfg.get("min_interval_seconds", 8),
        transport=urllib_transport(cfg.get("timeout_seconds", 60)),
        model=cfg.get("model", "qwen3.7-plus"),
        thinking=cfg.get("thinking", False),
        extra_headers=cfg.get("extra_headers") or {},
        body_template=cfg.get("body_template"),
        extra_query=cfg.get("extra_query") or {},
        endpoint_path=cfg.get("_paste_url_path", ""),
        paste_origin=cfg.get("_paste_origin", ""),
        content_type=cfg.get("content_type", ""),
        accept=cfg.get("accept", ""),
        auth_token=cfg.get("auth_token", ""),
        qwen_mode=cfg.get("qwen_mode", "signed"))


# 已知可按需加的站（都未在本仓真机验证，逐站填适配器后自行验证）：
KNOWN_SITES_TODO = ()  # 豆包/Kimi/DeepSeek/千问/元宝实验/默认关（元宝模板法对照待真测）

SITE_FACTORIES = {
    "doubao": make_doubao_adapter,
    "yuanbao": make_yuanbao_adapter,
    "kimi": make_kimi_adapter,
    "deepseek": make_deepseek_adapter,
    "qwen": make_qwen_adapter,
}


def load_chat_config(path):
    """读本地私有配置，返回 capabilities.chat 那一段 dict。

    只读文件、不回显任何字段值；文件不存在或 JSON 坏了如实报错，
    并指出该复制哪份模板。cookie 本身不在这里校验，交给适配器
    的默认关/占位符拦截（enabled 没开连请求都不会发）。
    """
    import os
    if not os.path.exists(path):
        raise ProviderError(
            f"找不到本地配置 {path}：先复制 providers/config.example.json"
            " 为 providers/config.json，再在 capabilities.chat 里填"
            " provider=cookie_web、site、cookie，并把 enabled 打开。",
            kind="not_configured")
    try:
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise ProviderError(f"本地配置 {path} 读不了（{e}），"
                            "检查是不是合法 JSON。", kind="not_configured")
    cfg = ((data.get("capabilities") or {}).get("chat") or {})
    if not cfg and data.get("brain"):
        # 状态化 config（只装 brain/auto_switch/fallback_order/
        # upload_enabled/display）：凭证现读 paste/api 文件合成 chat 段
        try:
            sys.path.insert(0, os.path.dirname(os.path.abspath(path)))
            import brain_menu as _bm_state
            cfg = _bm_state.chat_config_from_state(
                data, os.path.dirname(os.path.abspath(path)))
        except Exception:
            cfg = {}
    if isinstance(cfg, dict):
        # 字段位置诊断：paste/cookie 填错段是最常见坑，只报位置不报值。
        # 顶层 paste/cookie 多半就是想给 chat 的，直接救回；image 等
        # 其他段的不救（可能是别的站的），只在报错里指出来。
        diag = []
        canon = _canonical_keys(cfg)
        for key in ("paste", "cookie"):
            if not str(canon.get(key) or "").strip() or \
                    _is_placeholder(canon.get(key)):
                top = _canonical_keys(
                    {k: data[k] for k in data if k != "capabilities"})
                if str(top.get(key) or "").strip() and \
                        not _is_placeholder(top.get(key)):
                    cfg = dict(cfg, **{key: top[key]})
                    diag.append(f"{key} 填在顶层，已按 chat 的认")
                    continue
                for sec, val in ((data.get("capabilities") or {})
                                 .items()):
                    if sec == "chat" or not isinstance(val, dict):
                        continue
                    other = _canonical_keys(val)
                    if str(other.get(key) or "").strip() and \
                            not _is_placeholder(other.get(key)):
                        diag.append(
                            f"{key} 好像填在 capabilities.{sec} 段了，"
                            "要填 capabilities.chat 段")
        if diag:
            cfg = dict(cfg, _diag=diag)
    if isinstance(cfg, dict) and cfg:
        # cookie 文件：一站一份 paste.<site>.txt（备用 .2/.3），优先级
        # config 选中的 paste_file > paste.<site>.txt > 旧 paste.txt
        # 兜底（提示改名）；--paste 显式指定在 CLI 层覆盖。
        _pdir = os.path.dirname(os.path.abspath(path))
        _site = str(cfg.get("site") or "").strip().lower()
        paste_path, _paste_why = "", ""
        try:
            sys.path.insert(0, _pdir)
            import brain_menu as _bm
            paste_path, _paste_why = _bm.resolve_paste_path(
                _pdir, _site or "doubao",
                selected=str(cfg.get("paste_file") or ""))
        except Exception:
            paste_path = cfg.get("paste_file") or os.path.join(
                _pdir, "paste.txt")
            if not os.path.isabs(paste_path):
                paste_path = os.path.join(_pdir, paste_path)
        if os.path.exists(paste_path):
            # paste.txt 只要存在就读（config 里旧 paste 没留空也不能
            # 把新复制的 cURL挡掉）；记事本可能存 UTF-16/ANSI，逐个试
            try:
                with open(paste_path, "rb") as f:
                    raw_paste = f.read()
                encs = ("utf-16",) if raw_paste[:2] in (
                    b"\xff\xfe", b"\xfe\xff") else (
                    "utf-8-sig", "gb18030")
                for enc in encs:
                    try:
                        _txt = raw_paste.decode(enc)
                        # 防串站：paste.<site>.txt 里装了别家的 cURL直接报错
                        try:
                            import brain_menu as _bm2
                            _bad = _bm2.check_paste_site(paste_path, _txt)
                        except Exception:
                            _bad = ""
                        if _bad:
                            raise ProviderError(_bad, kind="not_configured")
                        cfg = dict(cfg, _paste_txt=_txt,
                                   _paste_source=_paste_why,
                                   _paste_name=os.path.basename(paste_path))
                        break
                    except ProviderError:
                        raise
                    except (UnicodeDecodeError, LookupError):
                        continue
            except ProviderError:
                raise
            except OSError:
                pass
        if cfg.get("site"):
            cfg = dict(cfg, _site_explicit=True)
        # Kimi 会话 id 落盘放 config 同目录（kimi_session.local.json）
        cfg = dict(cfg, _config_dir=os.path.dirname(
            os.path.abspath(path)))
        cfg = normalize_chat_config(cfg)
    if not isinstance(cfg, dict) or not cfg:
        raise ProviderError(
            f"本地配置 {path} 里没有 capabilities.chat 段，"
            "照 providers/config.example.json 的结构补齐。",
            kind="not_configured")
    return cfg


def read_probe_prompt(path):
    """从文件读 probe 的 prompt（多行催眠词用，避免 Windows
    命令行多行粘贴被拆成一条条命令）。utf-8-sig 兼容记事本
    存的 BOM；文件不存在/为空在发请求前如实报错。"""
    try:
        with open(path, encoding="utf-8-sig") as f:
            text = f.read()
    except OSError as e:
        raise ProviderError(
            f"prompt 文件读不到：{path}（{e.strerror or e}）。"
            "先新建这个文件、把多行 prompt 整段粘进去再跑，"
            "例如 providers/prompt.txt。", kind="not_configured")
    text = text.strip()
    if not text:
        raise ProviderError(
            f"prompt 文件是空的：{path}。把多行 prompt 整段粘进去"
            "保存后再跑。", kind="not_configured")
    return text


def _doubao_template_shape(cfg):
    """模板形状摘要（只报键名/类型/长度，不报任何值）。

    判读 invalid param 时要知道模板到底带了哪些字段、
    ext 是什么形状、id 是什么格式——这些不看值也能看。"""
    tpl = cfg.get("body_template") or {}
    cm = tpl.get("client_meta") or {}
    opt = tpl.get("option") or {}
    msgs = tpl.get("messages") or []
    msg = msgs[-1] if msgs and isinstance(msgs[-1], dict) else {}
    blks = [b for b in (msg.get("content_block") or [])
            if isinstance(b, dict)]
    ext = tpl.get("ext")
    if isinstance(ext, dict):
        ext_desc = "dict 键=" + ",".join(sorted(ext))
    elif isinstance(ext, str):
        try:
            inner = json.loads(ext)
        except ValueError:
            inner = None
        ext_desc = ("JSON串 键=" + ",".join(sorted(inner))
                    if isinstance(inner, dict)
                    else f"字符串 长{len(ext)}")
    else:
        ext_desc = "无" if ext is None else type(ext).__name__

    def id_desc(v):
        s = str(v or "")
        if not s:
            return "空"
        kind = ("uuid" if re.match(r"^[0-9a-f]{8}-[0-9a-f]{4}-", s)
                else "local_数字" if re.match(r"^local_\d+$", s)
                else "纯数字" if s.isdigit() else "其他")
        return f"{kind}/长{len(s)}"

    return [
        "模板顶层键=" + ",".join(sorted(tpl)),
        "client_meta键=" + ",".join(sorted(cm)),
        f"cid={id_desc(cm.get('conversation_id'))} "
        f"section={id_desc(cm.get('last_section_id'))} "
        f"local_conv={id_desc(cm.get('local_conversation_id'))} "
        f"last_message_index={cm.get('last_message_index')!r} "
        f"bot_id={'有' if cm.get('bot_id') else '无'}",
        "option键=" + ",".join(sorted(opt)),
        f"need_create={opt.get('need_create_conversation')!r} "
        f"unique_key={id_desc(opt.get('unique_key'))} "
        f"collect_id={'有' if opt.get('collect_id') else '空/无'} "
        f"start_seq={opt.get('start_seq')!r}",
        f"messages={len(msgs)}条 末条键=" + ",".join(sorted(msg))
        + f" local_msg={id_desc(msg.get('local_message_id'))} "
        + f"blocks={len(blks)} block键="
        + (",".join(sorted(blks[-1])) if blks else "无"),
        "ext=" + ext_desc,
        "query参数名=" + ",".join(sorted(cfg.get("extra_query") or {})),
        "header名=" + ",".join(sorted(cfg.get("extra_headers") or {})),
    ]


def _doubao_template_text(cfg):
    """模板末条消息的原文本（verbatim/ids_only 对照用，不打印）。"""
    msgs = (cfg.get("body_template") or {}).get("messages") or []
    for msg in reversed(msgs):
        if not isinstance(msg, dict):
            continue
        if isinstance(msg.get("content"), str) and msg["content"]:
            return msg["content"]
        for blk in msg.get("content_block") or []:
            if not isinstance(blk, dict):
                continue
            content = blk.get("content")
            if isinstance(content, dict):
                tb = content.get("text_block")
                if isinstance(tb, dict) and tb.get("text"):
                    return tb["text"]
                if isinstance(content.get("text"), str) \
                        and content["text"]:
                    return content["text"]
    return ""


def probe_doubao_diag(cfg, prompt_text, transport=None, out=None):
    """豆包最小变量对照诊断（新鲜 cURL立刻跑，每路只发一发）。

    2026-12-26 最小变量诊断已定性：verbatim 原样重放通；
    保留全部原参数换文本+换 id 回 710022004 rate limited、
    原文本只换 id/时间回 710022002 访问频繁，只换文本
    （id/时间/参数全原样）通——签名不绑文本，换 id/时间
    触发风控限流。但纯 text_only 连发不同问题回复一字
    不差=同一套 id 被服务端去重重放。曾改只换文本+
    只轮换 unique_key，但轮换后多发均限流、第三个号
    首发也回 710022004——唯一干净通过的只有纯
    text_only 单发。正常路默认已改回纯 text_only，
    本诊断 text_only 打头：
    ①text_only 只换文本 id 全原样（=正常路默认）→
    通且回复对题说明单发可用（多轮仍有去重风险）；
    ②uk_only 只换文本+只轮换 unique_key（去重检测
    后的显式降级选项，非默认）→ ①不通②通才考虑
    显式开 doubao_mode="uk_only"，且该路多发均曾
    限流、撞限流立刻停；
    ③keep_all 换文本+换整套 id/时间；
    ④ids_only 原文本只换 id/时间 → 通而①②③不通=
    换文本被拒（签名绑请求体文本）。
    每路间隔至少 60 秒；任一路遇限流（710022002/
    710022004，kind=risk）立刻停并提示冷却，不连发、
    不换 id 重试。①②③任一通了就停。
    返回 [(路名, 成功, 说明)]，说明脱敏不含 cookie/签名值。"""
    cfg = normalize_chat_config(cfg)
    if (cfg.get("site") or "").strip().lower() != "doubao":
        raise ProviderError(
            "豆包对照诊断只适用于 site=doubao 的配置。",
            kind="not_configured")
    if not cfg.get("enabled"):
        raise ProviderError(
            "cookie 网页版 provider（doubao）默认关：确认风险后在"
            " capabilities.chat 里把 enabled 打开（true）再用。",
            kind="not_configured")
    if not cfg.get("cookie") or _is_placeholder(cfg.get("cookie")):
        raise ProviderError(
            "豆包对照诊断没认到 cookie：先把 completion 请求cURL存"
            " paste.txt 再跑。", kind="not_configured")
    if not cfg.get("body_template") or not cfg.get("conversation_id"):
        raise ProviderError(
            "豆包对照诊断要现有会话的 completion cURL（带 body "
            "模板和 conversation_id）：豆包网页现有会话发一条，"
            "F12 过滤 completion，右键该请求「复制为 cURL」cURL"
            "覆盖 paste.txt 后立刻跑。", kind="not_configured")
    results = []

    def emit(line):
        if out is not None:
            out(line)

    for line in _doubao_template_shape(cfg):
        emit("豆包形状 " + line)
    orig_text = _doubao_template_text(cfg)
    emit(f"豆包形状 模板原文本长={len(orig_text)}字"
         f"（ids_only 用原文本，不打印内容）")
    emit("豆包对照 最小变量四路、每路间隔至少 60 秒；"
         "遇限流（710022002/710022004）立刻停，"
         "冷却至少 10 分钟再说")

    def attempt(mode, label, text):
        sub = dict(cfg, doubao_mode=mode)
        adapter = make_doubao_adapter(sub)
        if transport is not None:
            adapter.transport = transport
        try:
            reply = adapter.chat_text(text or "你好")
            results.append((mode, True, reply.strip()[:200]))
            emit(f"豆包对照 {label}：通了，回复 "
                 f"{len(reply.strip())} 字")
            return True
        except ProviderError as e:
            results.append((mode, False, f"{e.kind}：{e}"))
            emit(f"豆包对照 {label}：没通（{e.kind}）{e}")
            return False

    interval = cfg.get("min_interval_seconds", 8)
    try:
        interval = float(interval)
    except (TypeError, ValueError):
        interval = 8
    # 诊断连发最容易触发访问频繁：间隔下限与豆包本地
    # 限速对齐（默认 60 秒，config 可改
    # doubao_min_interval_seconds；自测传 0 时不睡，
    # 假 transport 不联网）。本地状态闸门也会拦间隔内
    # 的下一路，睡够间隔才不会被自己拦下
    _db_interval = cfg.get("doubao_min_interval_seconds")
    if _db_interval is None:
        _db_interval = 60 if interval > 0 else 0
    if interval > 0:
        interval = max(interval, 30, float(_db_interval or 0))
    steps = [("text_only", "①只换文本（id/时间/参数全原样）",
              prompt_text or "你好"),
             ("uk_only", "②只换文本+只轮换unique_key（显式降级）",
              prompt_text or "你好"),
             ("keep_all", "③保留全部原参数换文本+换id",
              prompt_text or "你好"),
             ("ids_only", "④原文本只换id/时间", orig_text)]
    for mode, label, text in steps:
        if results and interval > 0:
            emit(f"豆包对照 等 {int(interval)} 秒再发下一路"
                 "（防访问频繁）…")
            time.sleep(interval)
        good = attempt(mode, label, text)
        if good and mode in ("text_only", "uk_only",
                             "keep_all"):
            if mode == "text_only":
                emit(f"豆包对照结论：{label} 通，正常路默认"
                     "就是纯 text_only，普通 --probe/"
                     "--probe-file 单发可用（不用写 "
                     "doubao_mode）；多轮未适配成功，同套 "
                     "id 连发可能去重重放，去重报错就重新"
                     "复制 cURL或切 DeepSeek/Kimi/API 兜底。")
            elif mode == "uk_only":
                emit(f"豆包对照结论：{label} 通，但 "
                     "unique_key 轮换多发均曾限流，只作"
                     "去重检测后的显式降级（config 写 "
                     "doubao_mode=uk_only），不作默认首发；"
                     "核对回复是否对题，撞限流立刻停。")
            else:
                emit(f"豆包对照结论：{label} 通，但换整套 "
                     "id 多发均曾限流，不作默认；正常路"
                     "仍是纯 text_only 单发，多轮去重就"
                     "重新复制 cURL或切兜底。")
            return results
        if not good and results[-1][2].startswith("risk"):
            emit("豆包对照结论：遇限流（710022002 访问频繁/"
                 "710022004 rate limited）立刻停，本轮后面"
                 "的路没发；停至少 10 分钟别再发、别换 id "
                 "重试，冷却后只跑一条普通 --probe 验证。")
            return results
    ok = {m for m, good, _ in results if good}
    if "ids_only" in ok:
        emit("豆包对照结论：只换 id 通、换文本不通="
             "签名绑请求体文本（a_bogus/msToken 换文本即"
             "失效），cookie 档发不了新问题；走官方 API "
             "档或 DeepSeek/Kimi cookie 档。")
    else:
        emit("豆包对照结论：四路都不通（且没遇限流）="
             "换文本和换 id 单独都被拒，或cURL已过期；"
             "确认是冷却后现有会话刚复制的 completion "
             "cURL立刻跑的，把形状行发回维护者。")
    return results


def probe_qwen_diag(cfg, prompt_text, transport=None, out=None):
    """千问 WAF 对照诊断：依次试三条换文本路 + 一条原样重放。

    顺序：①unsigned 去 bx-* 签名头换文本（不消耗签名）→
    ②signed 带签名换文本（原路）→ ③verbatim cURL原样重放
    不换文本（对照：这条通而②不通=签名绑请求体；这条也不通=
    签名过期/指纹对不上）→ ④intl chat.qwen.ai 建会话+
    completions（只在cURL来自 qwen.ai 或带 auth_token 时真发，
    不把 qianwen.com 的 cookie 发去另一个域；否则报跳过并给
    取法）。任一换文本路通了就停并报该路 qwen_mode 值，写进
    config 即可固定走那条。verbatim 通不算可用、只作对照。
    返回 [(路名, 成功bool, 说明)]，说明脱敏不含 cookie/签名值。
    """
    cfg = normalize_chat_config(cfg)
    if (cfg.get("site") or "").strip().lower() != "qwen":
        raise ProviderError(
            "千问对照诊断只适用于 site=qwen 的配置。",
            kind="not_configured")
    if not cfg.get("enabled"):
        raise ProviderError(
            "cookie 网页版 provider（qwen）默认关：确认风险后在"
            " capabilities.chat 里把 enabled 打开（true）再用。",
            kind="not_configured")
    if not cfg.get("cookie") or _is_placeholder(cfg.get("cookie")):
        raise ProviderError(
            "千问对照诊断没认到 cookie：先把 chat 请求cURL存"
            " paste.txt 再跑。", kind="not_configured")
    results = []

    def emit(line):
        if out is not None:
            out(line)

    def attempt(mode, label):
        sub = dict(cfg, qwen_mode=mode)
        adapter = make_qwen_adapter(sub)
        if transport is not None:
            adapter.transport = transport
        try:
            reply = adapter.chat_text(prompt_text or "你好")
            results.append((mode, True, reply.strip()[:200]))
            emit(f"千问对照 {label}：通了，回复 "
                 f"{len(reply.strip())} 字")
            return True
        except ProviderError as e:
            results.append((mode, False, f"{e.kind}：{e}"))
            emit(f"千问对照 {label}：没通（{e.kind}）{e}")
            return False

    interval = cfg.get("min_interval_seconds", 8)
    try:
        interval = float(interval)
    except (TypeError, ValueError):
        interval = 8
    steps = []
    if cfg.get("body_template"):
        steps = [("unsigned", "①去签名头换文本"),
                 ("signed", "②带签名换文本"),
                 ("verbatim", "③原样重放对照（原话再发一遍）")]
    for mode, label in steps:
        if results and interval > 0:
            time.sleep(interval)
        if attempt(mode, label) and mode != "verbatim":
            emit(f"千问对照结论：{label} 可用，config 里加 "
                 f"\"qwen_mode\": \"{mode}\" 固定走这条。")
            return results
    # 国际版路
    origin = str(cfg.get("_paste_origin") or "")
    if "qwen.ai" in origin or cfg.get("auth_token"):
        if results and interval > 0:
            time.sleep(interval)
        if attempt("intl", "④chat.qwen.ai 建会话+completions"):
            emit("千问对照结论：国际版路可用，config 里加 "
                 "\"qwen_mode\": \"intl\" 固定走这条。")
            return results
    else:
        msg = ("cURL来自 qianwen.com、没带 auth_token，不把国内站"
               " cookie 发去 chat.qwen.ai；想试国际版：浏览器登录 "
               "chat.qwen.ai 发一条，F12 过滤 completions 复制"
               "cURL覆盖 paste.txt，再跑本诊断或普通 --probe。")
        results.append(("intl", False, "跳过：" + msg))
        emit("千问对照 ④chat.qwen.ai：跳过。" + msg)
    if any(m == "verbatim" and ok for m, ok, _ in results):
        emit("千问对照结论：原样重放通、换文本不通=签名绑请求体，"
             "qianwen.com 这条发不了新问题；试国际版路或官方 API 档。")
    elif cfg.get("body_template"):
        emit("千问对照结论：三条都没通=签名过期或浏览器指纹对不上，"
             "重新复制 cURL立刻跑诊断；还不行试国际版路或官方 API 档。")
    return results


def probe_yuanbao_diag(cfg, prompt_text, transport=None, out=None):
    """元宝模板法三路对照诊断（同千问 --probe-qwen-diag 判读法）。

    前提：paste.txt 是元宝 api/chat/<对话id> 请求cURL（带
    QIMEI 全套签名头 + body 模板 + conversationId），复制完
    立刻跑（签名时间戳放久过期）。顺序：①unsigned 去 QIMEI
    签名头换文本（不消耗签名）→ ②signed 带签名、模板只换
    prompt/displayPrompt（豆包模板法原路）→ ③verbatim cURL
    原样重放不换文本（对照：这条通而②不通=签名绑请求体；
    这条也不通=签名过期/指纹对不上）。任一换文本路通了就停
    并报 yuanbao_mode 值，写进 config 固定走那条。verbatim
    通不算可用、只作对照。返回 [(路名, 成功bool, 说明)]，
    说明脱敏不含 cookie/签名值。
    """
    cfg = normalize_chat_config(cfg)
    if (cfg.get("site") or "").strip().lower() != "yuanbao":
        raise ProviderError(
            "元宝对照诊断只适用于 site=yuanbao 的配置。",
            kind="not_configured")
    if not cfg.get("enabled"):
        raise ProviderError(
            "cookie 网页版 provider（yuanbao）默认关：确认风险后在"
            " capabilities.chat 里把 enabled 打开（true）再用。",
            kind="not_configured")
    if not cfg.get("cookie") or _is_placeholder(cfg.get("cookie")):
        raise ProviderError(
            "元宝对照诊断没认到 cookie：先把 api/chat 请求cURL存"
            " paste.txt 再跑。", kind="not_configured")
    if not cfg.get("body_template") or not cfg.get("conversation_id"):
        raise ProviderError(
            "元宝对照诊断要 api/chat cURL（带 body 模板和 "
            "conversationId）：元宝网页发一条，F12 网络页过滤 "
            "api/chat，右键对话 id 那个请求「复制为 cURL」cURL"
            "覆盖 paste.txt 后立刻跑（贴 create 请求或只贴 "
            "cookie 判读不了）。", kind="not_configured")
    results = []

    def emit(line):
        if out is not None:
            out(line)

    def attempt(mode, label):
        sub = dict(cfg, yuanbao_mode=mode)
        adapter = make_yuanbao_adapter(sub)
        if transport is not None:
            adapter.transport = transport
        try:
            reply = adapter.chat_text(prompt_text or "你好")
            results.append((mode, True, reply.strip()[:200]))
            emit(f"元宝对照 {label}：通了，回复 "
                 f"{len(reply.strip())} 字")
            return True
        except ProviderError as e:
            results.append((mode, False, f"{e.kind}：{e}"))
            emit(f"元宝对照 {label}：没通（{e.kind}）{e}")
            return False

    interval = cfg.get("min_interval_seconds", 8)
    try:
        interval = float(interval)
    except (TypeError, ValueError):
        interval = 8
    steps = [("unsigned", "①去签名头换文本"),
             ("signed", "②带签名模板换文本"),
             ("verbatim", "③原样重放对照（原话再发一遍）")]
    for mode, label in steps:
        if results and interval > 0:
            time.sleep(interval)
        if attempt(mode, label) and mode != "verbatim":
            emit(f"元宝对照结论：{label} 可用，config 里加 "
                 f"\"yuanbao_mode\": \"{mode}\" 固定走这条，"
                 "之后普通 --probe/--probe-file 就能发新问题。")
            return results
    if any(m == "verbatim" and ok for m, ok, _ in results):
        emit("元宝对照结论：原样重放通、换文本不通=QIMEI 签名绑"
             "请求体，cookie 档发不了新问题；要用混元走官方 "
             "API 档（openai_compat）。")
    else:
        emit("元宝对照结论：三条都没通=签名过期或浏览器指纹对不上，"
             "重新复制 api/chat cURL覆盖 paste.txt 后立刻跑诊断；"
             "还不行走官方 API 档。")
    return results


def _api_probe_cfg(cfg):
    """capabilities.chat 填了 api_key（或 provider=openai_compat）
    就走官方 API 档，优先于 cookie 档的 provider/site 默认值：
    复制模板只填 api_key/base_url/model + enabled 就能 probe，
    不用再改 provider/site、也不用 paste.txt。api_key 没填且
    provider 不是 openai_compat 时返回 None（走 cookie 档）。"""
    provider = str(cfg.get("provider") or "cookie_web").strip().lower()
    if _is_placeholder(cfg.get("api_key")) and \
            provider != "openai_compat":
        return None
    return cfg


def _probe_api_once(cfg, prompt_text, transport=None, diag_out=None):
    """官方 API 档一发：OpenAI 兼容 chat completions，只发一条。
    key 不回显；base_url/model 缺哪项报哪项，不回落 cookie 档。"""
    if not cfg.get("enabled"):
        raise ProviderError(
            "官方 API 档默认关：确认费用后在 capabilities.chat 里"
            "把 enabled 打开（true）再用。", kind="not_configured")
    missing = [k for k in ("api_key", "base_url", "model")
               if _is_placeholder(cfg.get(k))]
    if missing:
        raise ProviderError(
            "官方 API 档还没填好：" + "、".join(missing) +
            "。在 capabilities.chat 里填 api_key/base_url/model"
            "（key 只存本地 config.json，不要发给任何人）。",
            kind="not_configured")
    try:
        from .openai_compat import OpenAICompatChatProvider
    except ImportError:
        from openai_compat import OpenAICompatChatProvider
    adapter = OpenAICompatChatProvider.from_config(cfg)
    if transport is not None:
        # 离线自测注入假发送层：把 urllib Request 转成
        # transport(method, url, headers, body) 形状
        def _opener(req, timeout=None):
            status, text = transport(
                req.get_method(), req.full_url,
                dict(req.header_items()), req.data)
            if status != 200:
                import io
                raise urllib.error.HTTPError(
                    req.full_url, status, "err", {},
                    io.BytesIO(str(text).encode("utf-8")))

            class _Resp:
                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False

                def read(self):
                    return str(text).encode("utf-8")
            return _Resp()
        adapter._opener = _opener
    _ok = False
    try:
        _reply = adapter.chat(
            [{"role": "user",
              "content": prompt_text or "你好，请只回一句：收到"}])
        _ok = True
        return _reply
    finally:
        if diag_out is not None:
            diag_out["ok"] = _ok
            diag_out["api"] = True


def probe_once(cfg, prompt_text, transport=None, diag_out=None):
    """按本地配置真发一发：建对应站适配器、发一条、返回回复文本。

    capabilities.chat 填了 api_key 就优先走官方 API 档
    （OpenAI 兼容，provider/site 还是模板默认也不影响）；
    没填 api_key 才走 cookie 档。enabled 没开、必填项没填或
    还是占位符、site 不认识，都在发请求前报错；遇风控/过期
    按框架口径停下不重试。transport 仅供离线自测注入假发送层，
    正常使用不传、走 urllib 真发。绝不打印 cookie/key。
    """
    cfg = normalize_chat_config(cfg)
    if _api_probe_cfg(cfg) is not None:
        return _probe_api_once(cfg, prompt_text, transport=transport,
                               diag_out=diag_out)
    provider = cfg.get("provider", "cookie_web")
    if provider != "cookie_web":
        raise ProviderError(
            f"capabilities.chat.provider 现在是 {provider!r}，"
            "一发测试只测 cookie 档和官方 API 档：cookie 档改成 "
            "\"cookie_web\"，官方 API 档填 api_key/base_url/model"
            " 再试。", kind="not_configured")
    site = (cfg.get("site") or "").strip().lower()
    factory = SITE_FACTORIES.get(site)
    if factory is None:
        raise ProviderError(
            f"site {site!r} 不认识，可选：{'/'.join(SITE_FACTORIES)}。",
            kind="not_configured")
    if not cfg.get("enabled"):
        raise ProviderError(
            f"cookie 网页版 provider（{site}）默认关：确认风险后在"
            " capabilities.chat 里把 enabled 打开（true）再用。"
            + ("；".join(cfg.get("_diag") or [])), kind="not_configured")
    if not cfg.get("cookie") or _is_placeholder(cfg.get("cookie")):
        detail = "；".join(cfg.get("_diag") or []) or "没认到 cookie"
        raise ProviderError(
            f"cookie 网页版 provider（{site}）没认到 cookie：{detail}。"
            "检查：①改的是 providers/config.json 不是 config.example.json；"
            "②paste/cookie 在 capabilities.chat 段（键名大小写都认）；"
            "③paste cURL里带 cookie 头，或 cookie 字段填 "
            "name=value; name=value 串。值不用发给任何人。",
            kind="not_configured")
    adapter = factory(cfg)
    if transport is not None:
        adapter.transport = transport
    _ok = False
    try:
        _reply = adapter.chat_text(prompt_text or "你好，请只回一句：收到")
        _ok = True
        return _reply
    finally:
        if diag_out is not None:
            diag_out["ok"] = _ok
        if diag_out is not None:
            diag_out["status"] = adapter.last_status
            diag_out["summary"] = adapter.last_summary
            diag_out["session_reused"] = bool(
                getattr(adapter, "reused_session", False))
            diag_out["refreshed"] = bool(
                getattr(adapter, "refreshed", False))
            diag_out["token_save_error"] = getattr(
                adapter, "token_save_error", "")
            diag_out["session_save_error"] = getattr(
                adapter, "session_save_error", "")
            diag_out["session_saved"] = bool(getattr(
                adapter, "session_saved", False))
            diag_out["session_reset"] = bool(
                getattr(adapter, "session_reset", False))
            diag_out["session_reset_failed"] = bool(
                getattr(adapter, "session_reset_failed", False))
            diag_out["shape"] = list(
                getattr(adapter, "last_shape", []) or [])


class CookieChatProvider(ChatProvider):
    """把 CookieSiteAdapter 包成统一 ChatProvider：messages 进、回复出。

    网页版通常只有一个输入框，所以本地把 system + 历史 + 当前消息
    拼成一整段文本喂进去（催眠词在最前面，见 prompts/）。
    """

    name = "cookie_web"

    def __init__(self, adapter, group_key="default"):
        self.adapter = adapter
        self.group_key = group_key

    @staticmethod
    def flatten_messages(messages):
        parts = []
        for m in messages:
            if m["role"] == "system":
                parts.append(m["content"])
            elif m["role"] == "assistant":
                parts.append(f"[你刚才说] {m['content']}")
            else:
                parts.append(m["content"])
        return "\n\n".join(parts)

    def chat(self, messages, **kw):
        group_key = kw.get("group_key", self.group_key)
        return self.adapter.chat_text(
            self.flatten_messages(messages), group_key=group_key)


def _selftest():
    # 默认关 / 没填 cookie：如实报错，不发请求
    a = ExampleSiteAdapter()
    try:
        a.chat_text("hi")
        raise AssertionError("默认关应报错")
    except ProviderError as e:
        assert e.kind == "not_configured"
    a = ExampleSiteAdapter(enabled=True)
    try:
        a.chat_text("hi")
        raise AssertionError("没填 cookie 应报错")
    except ProviderError as e:
        assert "cookie" in str(e)

    # 假 transport 全链路：组装、带 cookie 头、抽回复、会话复用
    seen = []
    def fake_transport(method, url, headers, body):
        seen.append((method, url, headers.get("Cookie"),
                     json.loads(body.decode("utf-8"))))
        return 200, json.dumps({"YOUR_REPLY_FIELD": "好呀～",
                                "YOUR_SESSION_FIELD": "sess-1"})
    test_ck = "test-" + "cookie-value"
    a = ExampleSiteAdapter(cookie=test_ck, enabled=True,
                           min_interval_seconds=0, transport=fake_transport)
    p = CookieChatProvider(a)
    out = p.chat([{"role": "system", "content": "催眠词"},
                  {"role": "user", "content": "[小明|id后4:1234|群友] 在吗"}],
                 group_key="示例群")
    assert out == "好呀～"
    assert seen[0][2] == test_ck
    assert "催眠词" in seen[0][3]["YOUR_PROMPT_FIELD"]
    assert a.sessions.get("示例群")["session_id"] == "sess-1"
    p.chat([{"role": "user", "content": "然后呢"}], group_key="示例群")
    assert seen[1][3]["YOUR_SESSION_FIELD"] == "sess-1", "应复用会话"

    # 风控/过期命中：停下报错，kind 正确
    for text, kind in (("请完成验证码验证", "risk"),
                       ("登录已过期，请先登录", "expired")):
        a2 = ExampleSiteAdapter(
            cookie="x", enabled=True, min_interval_seconds=0,
            transport=lambda m, u, h, b, t=text: (200, t))
        try:
            a2.chat_text("hi")
            raise AssertionError("应命中风控/过期")
        except ProviderError as e:
            assert e.kind == kind, (text, e.kind)

    # 本地摘要重置：历史超长后压摘要、清会话、保留近期
    s = SessionStore(max_chars=100, keep_recent=2)
    reset = False
    for i in range(10):
        reset = s.record("g", f"[群友] 第{i}条消息内容填充填充填充",
                         session_id="sess-x") or reset
    assert reset and s.get("g")["session_id"] is None
    lines = s.context_lines("g")
    assert lines[0].startswith("[本地摘要") and len(lines) == 3


    # 豆包适配器：默认关拦截 + 假 SSE 全链路（不联网、不碰真 cookie）
    d = DoubaoAdapter()
    try:
        d.chat_text("hi"); raise AssertionError("豆包默认关应报错")
    except ProviderError as e:
        assert e.kind == "not_configured"
    # 主聊天 SSE：content_block 累计快照 + event_data JSON 字符串
    snap = lambda t: {"conversation_id": "c1", "message": {
        "content_block": [{"block_type": 10000, "content": {
            "text_block": {"text": t}}}]}}
    sse = ("event: message\ndata: " + json.dumps(snap("好")) +
           "\ndata: " + json.dumps(
               {"event_data": json.dumps(snap("好呀～"))}) +
           "\ndata: [DONE]\n")
    seen2 = []
    def fake2(m, u, h, b):
        seen2.append((m, u, h.get("Cookie"), json.loads(b.decode())))
        return 200, sse
    d = DoubaoAdapter(cookie=test_ck, enabled=True,
                      min_interval_seconds=0, transport=fake2)
    assert d.chat_text("唱一句") == "好呀～"
    assert "/chat/completion?" in seen2[0][1] and "/samantha/" not in seen2[0][1]
    assert seen2[0][3]["client_meta"]["conversation_id"] == ""
    _cb = seen2[0][3]["messages"][0]["content_block"][0]
    assert _cb["block_type"] == 10000
    assert _cb["content"]["text_block"]["text"] == "唱一句"
    assert seen2[0][3]["option"]["need_create_conversation"] is True
    assert d.sessions.get("default")["session_id"] == "c1"
    # 显式 legacy 实验：有模板/种子/已存也不续聊，每次新建+
    # 新 id（格式沿模板、互不相同），query/headers 带cURL
    # 非单次参数，body 借模板骨架（ext 清关联保留）
    _legacy_seen = []
    def _fake_legacy(m, u, h, b):
        _legacy_seen.append((u, dict(h), json.loads(b.decode())))
        return 200, sse
    _dlgc = DoubaoAdapter(doubao_mode="legacy",
        cookie=test_ck, enabled=True, min_interval_seconds=0,
        transport=_fake_legacy, bot_id="bot-legacy",
        seed_session="conv-seed|sec1|9",
        body_template={
            "client_meta": {"conversation_id": "conv-seed",
                            "local_conversation_id":
                            "local_1234567890123456",
                            "bot_id": "bot-tpl",
                            "extra_cm": 1},
            "messages": [{"local_message_id":
                          "local_1234567890123457",
                          "content_block": [{
                              "block_type": 10000,
                              "block_id":
                              "123e4567-e89b-12d3-a456-426614174000",
                              "content": {"text_block":
                                          {"text": "旧"}}}] ,
                          "extra_msg": 2}],
            "option": {"unique_key":
                       "123e4567-e89b-12d3-a456-426614174001",
                       "extra_opt": 3},
            "ext": {"conversation_id": "conv-seed",
                    "keep_me": 1}},
        extra_query={"a_bogus": "AB", "msToken": "MT",
                     "device_id": "D1", "web_id": "W1",
                     "x-flow-trace": "TRACE", "fp": "FP",
                     "tea_uuid": "TU", "web_tab_id": "WT",
                     "pc_version": "9.9.9",
                     "last-event-id": "EVT"},
        extra_headers={"User-Agent": "UA-LEGACY",
                       "Referer": "https://www.doubao.com/chat/conv-seed",
                       "last-event-id": "EVT",
                       "sec-fetch-dest": "empty"})
    assert _dlgc.chat_text("新问题") == "好呀～"
    assert len(_legacy_seen) == 1 and not _dlgc.reused_session
    _lu, _lh, _lb = _legacy_seen[0]
    assert "a_bogus=AB" in _lu and "msToken=MT" in _lu
    assert "x-flow-trace" not in _lu
    assert "last-event-id" not in _lu
    assert "fp=FP" in _lu and "tea_uuid=TU" in _lu
    assert "web_tab_id=WT" in _lu and "pc_version=9.9.9" in _lu
    assert _lh.get("User-Agent") == "UA-LEGACY"
    assert "last-event-id" not in _lh
    assert _lh.get("sec-fetch-dest") == "empty"
    assert _lh.get("Referer", "").endswith(
        _lb["client_meta"]["local_conversation_id"])
    assert "conv-seed" not in _lh.get("Referer", "")
    assert _lb["client_meta"]["conversation_id"] == ""
    assert _lb["client_meta"]["last_section_id"] == ""
    assert _lb["client_meta"]["last_message_index"] is None
    assert _lb["client_meta"]["local_conversation_id"] != \
        _lb["messages"][0]["local_message_id"]
    assert len(_lb["client_meta"]["local_conversation_id"]) == 22
    assert _lb["client_meta"].get("extra_cm") == 1
    assert _lb["messages"][0].get("extra_msg") == 2
    assert _lb["option"].get("extra_opt") == 3
    assert _lb["option"]["need_create_conversation"] is True
    assert _lb["option"]["unique_key"] != \
        _lb["messages"][0]["content_block"][0]["block_id"]
    assert _lb["ext"] == {"conversation_id": "", "keep_me": 1}
    assert any("legacy query参数名=" in _x and "fp" in _x
               for _x in _dlgc.last_shape)
    assert all("AB" not in _x and "conv-seed" not in _x
               for _x in _dlgc.last_shape)
    # 豆包会话落盘复用：内存本来就能续聊，probe 新进程靠落盘
    # 读回 conversation_id；失效清掉新建重试一次
    import tempfile as _tf3
    with _tf3.TemporaryDirectory() as _dbtd:
        _dbf = os.path.join(_dbtd, "doubao_session.local.json")
        _seen_db = []
        def _fake_db(m, u, h, b):
            body = json.loads(b.decode())
            _seen_db.append(body)
            cid = body["client_meta"]["conversation_id"]
            if cid == "0":
                cid = ""
            if cid == "conv-stale":
                return 404, '{"code":404,"message":"not found"}'
            return 200, ("data: " + json.dumps(
                {"conversation_id": cid or "conv-db1",
                 "message": {"content_block": [
                     {"block_type": 10000, "content": {
                         "text_block": {"text": "好呀～"}}}]}})
                + "\ndata: [DONE]\n")
        _db1 = DoubaoAdapter(doubao_mode="template", cookie=test_ck, enabled=True,
                             min_interval_seconds=0,
                             transport=_fake_db, session_file=_dbf)
        assert _db1.chat_text("第一句") == "好呀～"
        assert _read_doubao_session_file(_dbf) == \
            {"default": "conv-db1"}
        _db2 = DoubaoAdapter(doubao_mode="template", cookie=test_ck, enabled=True,
                             min_interval_seconds=0,
                             transport=_fake_db, session_file=_dbf)
        assert _db2.chat_text("第二句") == "好呀～"
        assert _db2.reused_session
        assert _seen_db[1]["client_meta"]["conversation_id"] == \
            "conv-db1"
        assert _seen_db[1]["option"]["need_create_conversation"] \
            is False
        with open(_dbf, "w", encoding="utf-8") as _f:
            json.dump({"site": "doubao",
                       "sessions": {"default": "conv-stale"}}, _f)
        _db3 = DoubaoAdapter(doubao_mode="template", cookie=test_ck, enabled=True,
                             min_interval_seconds=0,
                             transport=_fake_db, session_file=_dbf)
        assert _db3.chat_text("还活着吗") == "好呀～"
        assert _db3.session_reset
        assert _read_doubao_session_file(_dbf) == \
            {"default": "conv-db1"}
        # 种子续聊 710020202 自动降级新会话临时回复；
        # 降级也失败不许假成功（session_reset 只真成功才置）
        _err710 = ('event: STREAM_ERROR\ndata: {"error_code":'
                   '710020202,"error_msg":"common invalid param"}\n')
        def _fake_seed(m, u, h, b):
            body = json.loads(b.decode())
            if body["client_meta"]["conversation_id"]:
                return 200, _err710
            return 200, ("data: " + json.dumps(
                {"conversation_id": "0", "message": {
                    "content_block": [{"block_type": 10000,
                     "content": {"text_block": {
                         "text": "临时回复"}}}]}})
                + "\ndata: [DONE]\n")
        _db4 = DoubaoAdapter(doubao_mode="template", cookie=test_ck, enabled=True,
                             min_interval_seconds=0,
                             transport=_fake_seed,
                             seed_session="conv-seed|sec1")
        assert _db4.chat_text("你好") == "临时回复"
        assert _db4.session_reset and not _db4.session_reset_failed
        _db5 = DoubaoAdapter(doubao_mode="template", 
            cookie=test_ck, enabled=True, min_interval_seconds=0,
            transport=lambda m, u, h, b: (200, _err710),
            seed_session="conv-seed|sec1")
        try:
            _db5.chat_text("你好"); raise AssertionError("应报错")
        except ProviderError as _e5:
            assert _e5.kind == "bad_response"
            assert "立刻跑" in str(_e5)
        assert not _db5.session_reset and _db5.session_reset_failed
        assert _doubao_session_file_for_cfg(
            {"reuse_session": False}) == ""
        assert _doubao_session_file_for_cfg({}).endswith(
            "session.doubao.local.json")
        # 真机形状：ACK conversation_id="0"+local_，真 id 在
        # 后续 NOTIFY 的 conversationId / conversation.id 里
        _ack = {"ack_client_meta": {
                 "conversation_id": "3841234567890123456",
                 "local_conversation_id": "local_123",
                 "section_id": "3841234567890123999"}}
        _notify = {"message": {"conversationId": "3841234567890123456",
                    "content_block": [{"block_type": 10000,
                     "content": {"text_block": {"text": "好呀～"}}}]}}
        _sse_ack = ("event: SSE_ACK\ndata: " + json.dumps(_ack) +
                    "\nevent: STREAM_MSG_NOTIFY\ndata: " +
                    json.dumps(_notify) + "\ndata: [DONE]\n")
        _dbf2 = os.path.join(_dbtd, "doubao2.local.json")
        _seen_ack = []
        def _fake_ack(m, u, h, b):
            body = json.loads(b.decode()); _seen_ack.append(body)
            return 200, _sse_ack
        _dba = DoubaoAdapter(doubao_mode="template", cookie=test_ck, enabled=True,
                              min_interval_seconds=0,
                              transport=_fake_ack, session_file=_dbf2)
        assert _dba.chat_text("第一句") == "好呀～"
        assert _read_doubao_session_file(_dbf2) == \
            {"default": "3841234567890123456|3841234567890123999"}, \
            _read_doubao_session_file(_dbf2)
        _dbb = DoubaoAdapter(doubao_mode="template", cookie=test_ck, enabled=True,
                              min_interval_seconds=0,
                              transport=_fake_ack, session_file=_dbf2)
        assert _dbb.chat_text("第二句") == "好呀～"
        assert _dbb.reused_session
        assert _seen_ack[1]["client_meta"]["conversation_id"] == \
            "3841234567890123456"
        assert _seen_ack[1]["client_meta"]["last_section_id"] == \
            "3841234567890123999"
        assert _seen_ack[0]["client_meta"]["conversation_id"] == ""
        assert _seen_ack[0]["client_meta"][
            "local_conversation_id"].startswith("local_")
        assert _seen_ack[0]["client_meta"][
            "local_conversation_id"][6:].isdigit()
        # 模板原样：need_create/cid/local 不改；已存真 id
        # 填进去续聊，need_create 切 False
        _tpl_draft = {
            "client_meta": {
                "local_conversation_id": "local_1431000000000001",
                "bot_id": "7330000000000000001",
                "conversation_id": "1234567890123456789012",
                "last_section_id": "", "last_message_index": None},
            "messages": [{"local_message_id": "local_1431000000000002",
                          "content_block": [{"block_type": 10000,
                           "block_id": "11111111-2222-3333-4444-555555555555",
                           "content": {"text_block": {"text": "hi"},
                                       "pc_event_block": ""}}],
                          "message_status": 0}],
            "option": {"need_create_conversation": True,
                       "conversation_init_option":
                           {"need_ack_conversation": False},
                       "create_time_ms": 1, "unique_key": "u0",
                       "scene_type": 0, "start_seq": 0},
            "ext": '{"a":1}'}
        _dbf3 = os.path.join(_dbtd, "doubao3.local.json")
        _seen_draft = []
        def _fake_draft(m, u, h, b):
            body = json.loads(b.decode())
            _seen_draft.append((h.get("Referer"), body))
            return 200, _sse_ack
        _dd1 = DoubaoAdapter(doubao_mode="template", 
            cookie=test_ck, enabled=True, min_interval_seconds=0,
            transport=_fake_draft, session_file=_dbf3,
            seed_session="1234567890123456789012",
            body_template=copy.deepcopy(_tpl_draft),
            extra_headers={"Referer":
                "https://www.doubao.com/chat/local_1431000000000001"})
        assert _dd1.chat_text("第一句") == "好呀～"
        _b1 = _seen_draft[0][1]
        assert _b1["client_meta"]["conversation_id"] == \
            "1234567890123456789012", _b1["client_meta"]
        assert _b1["client_meta"]["local_conversation_id"] == \
            "local_1431000000000001"
        assert _b1["option"]["need_create_conversation"] is True
        assert _b1["option"]["conversation_init_option"][
            "need_ack_conversation"] is False  # 模板原样，不改
        assert _b1["ext"] == '{"a":1}'
        assert _seen_draft[0][0].endswith(
            "/chat/local_1431000000000001")
        _dd2 = DoubaoAdapter(doubao_mode="template", 
            cookie=test_ck, enabled=True, min_interval_seconds=0,
            transport=_fake_draft, session_file=_dbf3,
            seed_session="1234567890123456789012",
            body_template=copy.deepcopy(_tpl_draft))
        assert _dd2.chat_text("第二句") == "好呀～"
        _b2 = _seen_draft[1][1]
        # 种子优先：第二跑仍用cURL种子会话（不追求进历史）
        assert _b2["client_meta"]["conversation_id"] == \
            "1234567890123456789012", _b2["client_meta"]
        assert _b2["option"]["need_create_conversation"] is True
        assert _b2["client_meta"]["local_conversation_id"] == \
            "local_1431000000000001"
        # ACK 全程 0：回复能回即可，不追求进历史
        _sse_tmp = ("event: SSE_ACK\ndata: " + json.dumps(
            {"ack_client_meta": {"conversation_id": "0",
             "local_conversation_id": "local_1431000000000001",
             "section_id": "0"}}) +
            "\nevent: STREAM_CHUNK\ndata: " + json.dumps(
            {"message": {"conversation_id": "0",
             "content_block": [{"block_type": 10000, "content":
                 {"text_block": {"text": "临时"}}}]}}) +
            "\ndata: [DONE]\n")
        _dd3 = DoubaoAdapter(doubao_mode="template", 
            cookie=test_ck, enabled=True, min_interval_seconds=0,
            transport=lambda m, u, h, b: (200, _sse_tmp),
            seed_session="1234567890123456789012",
            body_template=copy.deepcopy(_tpl_draft))
        assert _dd3.chat_text("你好") == "临时"
        # 显式 new 降级新建真清种子（默认 text_only 单发
        # 失败不自动降级）：cid 空、need_create=True、换新 local
        _seen_force = []
        def _fake_force(m, u, h, b):
            body = json.loads(b.decode())
            _seen_force.append((h.get("Referer"), body))
            if body["client_meta"]["conversation_id"] != "":
                return 200, _err710
            return 200, _sse_ack
        _dd4 = DoubaoAdapter(doubao_mode="new", 
            cookie=test_ck, enabled=True, min_interval_seconds=0,
            transport=_fake_force,
            seed_session="1234567890123456789012",
            body_template=copy.deepcopy(_tpl_draft),
            extra_headers={"Referer":
                "https://www.doubao.com/chat/local_1431000000000001"})
        assert _dd4.chat_text("你好") == "好呀～"
        assert _dd4.session_reset
        _bf = _seen_force[-1][1]
        assert _bf["client_meta"]["conversation_id"] == ""
        assert _bf["option"]["need_create_conversation"] is True
        assert _bf["client_meta"]["local_conversation_id"] != \
            "local_1431000000000001"
        assert _bf["client_meta"]["local_conversation_id"]
        # 新 local 保格式保位数、Referer 对齐新草稿不指旧会话
        assert re.match(r"^local_\d{16}$",
                        _bf["client_meta"]["local_conversation_id"])
        assert _seen_force[-1][0].endswith(
            "/chat/" + _bf["client_meta"]["local_conversation_id"])
        # 各 id 字段互不相同（旧实现全共用一个 local_<毫秒>）
        _ids = {_bf["client_meta"]["local_conversation_id"],
                _bf["messages"][-1]["local_message_id"],
                _bf["messages"][-1]["content_block"][0]["block_id"],
                _bf["option"]["unique_key"]}
        assert len(_ids) == 4, _ids
        assert re.match(r"^local_\d{16}$",
                        _bf["messages"][-1]["local_message_id"])
        # 已有会话模板：同一会话已存新 section 优先于种子
        # 旧 section（每跑退回旧 section 会时好时坏）；
        # 不同会话种子优先，不被旧已存劫持
        _tpl_exist = copy.deepcopy(_tpl_draft)
        _tpl_exist["client_meta"].update({
            "conversation_id": "3841234567890123456",
            "last_section_id": "sec-old",
            "last_message_index": 15})
        _tpl_exist["option"]["need_create_conversation"] = False
        _dbf4 = os.path.join(_dbtd, "doubao4.local.json")
        with open(_dbf4, "w", encoding="utf-8") as _f:
            json.dump({"site": "doubao", "sessions": {
                "default": "3841234567890123456|sec-new"}}, _f)
        _seen_exist = []
        def _fake_exist(m, u, h, b):
            body = json.loads(b.decode())
            _seen_exist.append(body)
            return 200, _sse_ack
        _de1 = DoubaoAdapter(doubao_mode="template", 
            cookie=test_ck, enabled=True, min_interval_seconds=0,
            transport=_fake_exist, session_file=_dbf4,
            seed_session="3841234567890123456|sec-old",
            body_template=copy.deepcopy(_tpl_exist))
        assert _de1.chat_text("你好") == "好呀～"
        assert _seen_exist[0]["client_meta"][
            "last_section_id"] == "sec-new", _seen_exist[0]
        assert _seen_exist[0]["option"][
            "need_create_conversation"] is False
        _de2 = DoubaoAdapter(doubao_mode="template", 
            cookie=test_ck, enabled=True, min_interval_seconds=0,
            transport=_fake_exist, session_file=_dbf4,
            seed_session="9991234567890123456|sec-seed",
            body_template=copy.deepcopy(_tpl_exist))
        assert _de2.chat_text("你好") == "好呀～"
        assert _seen_exist[1]["client_meta"][
            "conversation_id"] == "9991234567890123456"
        assert _seen_exist[1]["client_meta"][
            "last_section_id"] == "sec-seed"
        # 全部尝试失败不清已存文件（暂时失败别丢新 section）
        with open(_dbf4, "w", encoding="utf-8") as _f:
            json.dump({"site": "doubao", "sessions": {
                "default": "3841234567890123456|sec-new"}}, _f)
        _de3 = DoubaoAdapter(doubao_mode="template", 
            cookie=test_ck, enabled=True, min_interval_seconds=0,
            transport=lambda m, u, h, b: (200, _err710),
            session_file=_dbf4,
            seed_session="3841234567890123456|sec-old",
            body_template=copy.deepcopy(_tpl_exist))
        try:
            _de3.chat_text("你好"); raise AssertionError("应报错")
        except ProviderError:
            pass
        assert _read_doubao_session_file(_dbf4) == \
            {"default": "3841234567890123456|sec-new"}
        # 最小变量诊断：换文本挂、原文本只换id通=签名绑文本；
        # uk_only/text_only/keep_all/ids_only 全保留原参数
        _diag_seen = []
        def _fake_diag(m, u, h, b):
            body = json.loads(b.decode())
            _diag_seen.append((u, dict(h), body))
            text = body["messages"][-1]["content_block"][0][
                "content"]["text_block"]["text"]
            if text == "hi":
                return 200, _sse_ack
            return 200, _err710
        _diag_cfg = {
            "provider": "cookie_web", "site": "doubao",
            "enabled": True, "cookie": test_ck,
            "min_interval_seconds": 0, "reuse_session": False,
            "body_template": copy.deepcopy(_tpl_exist),
            "conversation_id": "3841234567890123456",
            "section_id": "sec-old",
            "extra_query": {"a_bogus": "AB", "msToken": "MT",
                            "x-flow-trace": "TRACE"},
            "extra_headers": {
                "last-event-id": "EVT",
                "Referer": "https://www.doubao.com/chat/"
                           "3841234567890123456"}}
        _diag_out = []
        _dres = probe_doubao_diag(_diag_cfg, "你好",
                                  transport=_fake_diag,
                                  out=_diag_out.append)
        assert [(m, ok) for m, ok, _ in _dres] == [
            ("text_only", False), ("uk_only", False),
            ("keep_all", False), ("ids_only", True)], _dres
        assert any("签名绑请求体文本" in x for x in _diag_out)
        assert any(x.startswith("豆包形状 client_meta键=")
                   for x in _diag_out)
        # keep_all 全保留原参数
        assert "a_bogus=AB" in _diag_seen[2][0]
        assert "x-flow-trace=TRACE" in _diag_seen[2][0]
        assert _diag_seen[2][1].get("last-event-id") == "EVT"
        # uk_only（第二路）只轮换 unique_key：其余逐字一致
        _tb = _diag_seen[1][2]
        assert _tb["messages"][-1]["local_message_id"] == \
            _tpl_exist["messages"][-1]["local_message_id"]
        assert _tb["option"]["unique_key"] != \
            _tpl_exist["option"]["unique_key"]
        assert _tb["option"]["create_time_ms"] == \
            _tpl_exist["option"]["create_time_ms"]
        assert _tb["messages"][-1]["content_block"][0][
            "content"]["text_block"]["text"] == "你好"
        # text_only（第一路=正常路默认）id 全原样
        assert _diag_seen[0][2]["option"]["unique_key"] == \
            _tpl_exist["option"]["unique_key"]
        # ids_only 原文本只换 id
        assert _diag_seen[3][2]["messages"][-1][
            "local_message_id"] != _tpl_exist["messages"][-1][
            "local_message_id"]
        # 遇限流立刻停：710022004 rate limited 同 710022002，
        # 只发一路、不连发、不换 id 重试
        _freq_seen = []
        def _fake_freq(m, u, h, b):
            _freq_seen.append(u)
            return 200, ('event: STREAM_ERROR\ndata: '
                         '{"error_code":710022004,"error_msg":'
                         '"rate limited"}\n')
        _freq_out = []
        _fres = probe_doubao_diag(_diag_cfg, "你好",
                                  transport=_fake_freq,
                                  out=_freq_out.append)
        assert [(m, ok) for m, ok, _ in _fres] == \
            [("text_only", False)], _fres
        assert len(_freq_seen) == 1
        assert any("立刻停" in x for x in _freq_out)
        # text_only 通就停：只发一发，结论报正常路默认
        _ok_out = []
        _ores = probe_doubao_diag(
            _diag_cfg, "你好",
            transport=lambda m, u, h, b: (200, _sse_ack),
            out=_ok_out.append)
        assert [(m, ok) for m, ok, _ in _ores] == \
            [("text_only", True)], _ores
        assert any("纯 text_only" in x for x in _ok_out)
        # 正常路（无 doubao_mode）第一发纯 text_only：
        # id/时间/unique_key 全原样 + 已存
        # section/index 更新；通了只发一发（unique_key
        # 轮换多发均限流，不作默认首发）
        with open(_dbf4, "w", encoding="utf-8") as _f:
            json.dump({"site": "doubao", "sessions": {
                "default":
                "3841234567890123456|sec-new|46"}}, _f)
        _norm_seen = []
        def _fake_norm(m, u, h, b):
            _norm_seen.append(json.loads(b.decode()))
            return 200, _sse_ack
        _dn = DoubaoAdapter( 
            cookie=test_ck, enabled=True, min_interval_seconds=0,
            transport=_fake_norm, session_file=_dbf4,
            seed_session="3841234567890123456|sec-old|15",
            body_template=copy.deepcopy(_tpl_exist),
            extra_query={"a_bogus": "AB"})
        assert _dn.chat_text("新问题") == "好呀～"
        assert len(_norm_seen) == 1
        _nb = _norm_seen[0]
        assert _nb["messages"][-1]["local_message_id"] == \
            _tpl_exist["messages"][-1]["local_message_id"]
        assert _nb["messages"][-1]["content_block"][0][
            "block_id"] == _tpl_exist["messages"][-1][
            "content_block"][0]["block_id"]
        assert _nb["option"]["unique_key"] == \
            _tpl_exist["option"]["unique_key"]
        assert _nb["option"]["create_time_ms"] == \
            _tpl_exist["option"]["create_time_ms"]
        assert _nb["messages"][-1]["content_block"][0][
            "content"]["text_block"]["text"] == "新问题"
        assert _nb["client_meta"]["last_section_id"] == "sec-new"
        assert _nb["client_meta"]["last_message_index"] == 46
        # 正常路遇限流立刻停：kind=risk、只发一发，
        # 不自动降级换 id 重试
        _lim_seen = []
        def _fake_lim(m, u, h, b):
            _lim_seen.append(u)
            return 200, ('event: STREAM_ERROR\ndata: '
                         '{"error_code":710022004,"error_msg":'
                         '"rate limited"}\n')
        _dl = DoubaoAdapter( 
            cookie=test_ck, enabled=True, min_interval_seconds=0,
            transport=_fake_lim, session_file=_dbf4,
            seed_session="3841234567890123456|sec-old|15",
            body_template=copy.deepcopy(_tpl_exist))
        try:
            _dl.chat_text("你好"); raise AssertionError("应报限流")
        except ProviderError as e:
            assert e.kind == "risk" and "710022004" in str(e)
        assert len(_lim_seen) == 1
        # 本地限速/冷却落盘 + 回复去重检测（假时钟，不联网）：
        # 最小间隔内第二发直接报错不真发；遇限流记录冷却
        # 截止，跨实例（新进程）冷却期内也不真发并报剩余；
        # 不同问题回复一字不差判去重重放不报成功
        _stf = os.path.join(_dbtd, "doubao_state.local.json")
        _now = [1000000.0]
        _long_reply = "这是一条足够长的回复用来测去重重放检测"
        _sse_long = ("event: SSE_ACK\ndata: " + json.dumps(_ack) +
                     "\nevent: STREAM_MSG_NOTIFY\ndata: " +
                     json.dumps({"message": {
                         "conversationId": "3841234567890123456",
                         "content_block": [{"block_type": 10000,
                             "content": {"text_block": {
                                 "text": _long_reply}}}]}}) +
                     "\ndata: [DONE]\n")
        _gate_seen = []
        def _fake_gate(m, u, h, b):
            _gate_seen.append(u)
            return 200, _sse_long
        def _gate_adapter(transport):
            return DoubaoAdapter(doubao_mode="template", 
                cookie=test_ck, enabled=True,
                min_interval_seconds=8, transport=transport,
                session_file=_dbf4, state_file=_stf,
                doubao_min_interval_seconds=60,
                doubao_cooldown_seconds=600,
                clock=lambda: _now[0],
                seed_session="3841234567890123456|sec-old|15",
                body_template=copy.deepcopy(_tpl_exist))
        _dg = _gate_adapter(_fake_gate)
        assert _dg.chat_text("问题一") == _long_reply
        assert len(_gate_seen) == 1
        # 间隔内（+10 秒）新实例也拦：不真发、报剩余
        _now[0] += 10
        try:
            _gate_adapter(_fake_gate).chat_text("问题二")
            raise AssertionError("限速内应报错")
        except ProviderError as e:
            assert e.kind == "rate_limited" and "没真发" in str(e)
            assert "50 秒" in str(e), str(e)
        assert len(_gate_seen) == 1
        # 过间隔（+61 秒）真发，但回复与上一条相同、
        # 问题不同 = 去重重放，不报成功
        _now[0] += 51
        try:
            _gate_adapter(_fake_gate).chat_text("问题二")
            raise AssertionError("去重重放应报错")
        except ProviderError as e:
            assert "去重重放" in str(e), str(e)
            assert "重新复制 cURL" in str(e), str(e)
            assert "uk_only" in str(e), str(e)
        assert len(_gate_seen) == 2
        # 遇限流记录冷却：状态文件有 cooldown_until，
        # 冷却期内新实例直接报剩余、不真发
        _now[0] += 61
        _lim2_seen = []
        def _fake_lim2(m, u, h, b):
            _lim2_seen.append(u)
            return 200, ('event: STREAM_ERROR\ndata: '
                         '{"error_code":710022002,"error_msg":'
                         '"当前服务访问频繁，请稍后重试"}\n')
        try:
            _gate_adapter(_fake_lim2).chat_text("问题三")
            raise AssertionError("应报限流")
        except ProviderError as e:
            assert e.kind == "risk" and "本地已记录冷却" in str(e)
        assert len(_lim2_seen) == 1
        _st = _read_doubao_state(_stf)
        assert _st.get("cooldown_until", 0) > _now[0] + 500, _st
        assert _st.get("cooldown_reason") == "710022002"
        _now[0] += 60
        try:
            _gate_adapter(_fake_gate).chat_text("问题四")
            raise AssertionError("冷却期内应报错")
        except ProviderError as e:
            assert e.kind == "risk" and "本地冷却中" in str(e)
            assert "9 分" in str(e), str(e)
        assert len(_gate_seen) == 2  # 冷却期内没真发
        # 状态文件路径：有 config 目录才落盘，自测无目录不写仓
        assert _doubao_state_file_for_cfg(
            {"_config_dir": _dbtd}).endswith(
            "state.doubao.local.json")
        assert _doubao_state_file_for_cfg({}) == ""
        # 换账号：已存是旧号会话、新号cURL模板在但种子
        # 为空（新会话cURL）时不许注入旧 cid/section/index
        with open(_dbf4, "w", encoding="utf-8") as _f:
            json.dump({"site": "doubao", "sessions": {
                "default": "9991234567890123456|sec-other|99"}}, _f)
        _swap_seen = []
        def _fake_swap(m, u, h, b):
            _swap_seen.append(json.loads(b.decode()))
            return 200, _sse_ack
        _dswap = DoubaoAdapter(doubao_mode="template", 
            cookie=test_ck, enabled=True, min_interval_seconds=0,
            transport=_fake_swap, session_file=_dbf4,
            seed_session="",
            body_template=copy.deepcopy(_tpl_exist))
        assert _dswap.chat_text("你好") == "好呀～"
        assert _swap_seen[0]["client_meta"][
            "conversation_id"] == "3841234567890123456"
        assert _swap_seen[0]["client_meta"][
            "last_section_id"] == "sec-old"
        assert _swap_seen[0]["client_meta"][
            "last_message_index"] == 15
        # 推荐追问块不进正文 + ACK 权威会话 id：真机回复
        # 正文后拼「你能做些什么？你是谁？」追问串，就是
        # suggest 块/子树被当正文；建议子树里的
        # conversation_id 也不能抽成本会话落盘
        _blk_main = {"block_type": 10000, "content": {
            "text_block": {"text": "好的，有什么事吗？"}}}
        _blk_sug = {"block_type": 10000,
                    "extra_info": "suggest_question",
                    "content": {"text_block": {
                        "text": " 你是谁？"}}}
        _sse_sug = (
            "event: STREAM_CHUNK\ndata: " + json.dumps({
                "suggest_list": [{
                    "conversation_id": "9999999999999999999",
                    "content_block": [{"block_type": 10000,
                     "content": {"text_block": {
                         "text": " 你能做些什么？"}}}]}],
                "patch_op": [{"patch_value": {
                    "content_block": [_blk_main, _blk_sug]}}]})
            + "\nevent: SSE_ACK\ndata: " + json.dumps({
                "ack_client_meta": {
                    "conversation_id": "3841234567890123456",
                    "section_id": "sec-ack"},
                "query_list": [{"message_index": 47}]})
            + "\nevent: STREAM_MSG_NOTIFY\ndata: " + json.dumps({
                "message": {
                    "conversationId": "3841234567890123456",
                    "suggest_questions": ["你能做些什么？"],
                    "content_block": [
                        _blk_main,
                        {"block_type": 10000,
                         "content": {"suggest_block": {
                             "text": " 你是怎么知道我在的？"},
                                     "text": " 你是怎么知道我在的？"}}]}})
            + "\ndata: [DONE]\n")
        _d_sug = DoubaoAdapter(doubao_mode="template", cookie=test_ck, enabled=True,
                               min_interval_seconds=0)
        _rep_sug, _sess_sug = _d_sug.extract_reply(200, _sse_sug)
        assert _rep_sug == "好的，有什么事吗？", _rep_sug
        assert _sess_sug == \
            "3841234567890123456|sec-ack|48", _sess_sug
        # 落盘 cid 校正：响应抽到的 cid 与种子不同（抽歪）
        # 时 cid 以种子为准、section/index 用新值，下一跑
        # 才能显示复用已存会话而不是每跑种子会话
        _sse_bogus_cid = (
            "event: SSE_ACK\ndata: " + json.dumps({
                "ack_client_meta": {
                    "conversation_id": "9999999999999999999",
                    "section_id": "sec-x"},
                "query_list": [{"message_index": 9}]})
            + "\nevent: STREAM_CHUNK\ndata: " + json.dumps({
                "patch_op": [{"patch_value": {
                    "content_block": [{"block_type": 10000,
                     "content": {"text_block": {
                         "text": "新回复"}}}]}}]})
            + "\ndata: [DONE]\n")
        _dbog = DoubaoAdapter(doubao_mode="template", 
            cookie=test_ck, enabled=True, min_interval_seconds=0,
            transport=lambda m, u, h, b: (200, _sse_bogus_cid),
            session_file=_dbf4,
            seed_session="3841234567890123456|sec-old|15",
            body_template=copy.deepcopy(_tpl_exist))
        assert _dbog.chat_text("新问题") == "新回复"
        assert _dbog.session_saved
        assert _read_doubao_session_file(_dbf4) == {
            "default": "3841234567890123456|sec-x|10"}, \
            _read_doubao_session_file(_dbf4)


    # 元宝适配器：默认关 + 假 transport 建会话→SSE 全链路（不联网）
    y = YuanbaoAdapter()
    try:
        y.chat_text("hi"); raise AssertionError("元宝默认关应报错")
    except ProviderError as e:
        assert e.kind == "not_configured"
    seen3 = []
    def fake3(m, u, h, b):
        seen3.append((m, u, h.get("Cookie"), h.get("X-Agentid"),
                      json.loads(b.decode())))
        if u.endswith("/conversation/create"):
            return 200, json.dumps({"id": "conv-1"})
        sse3 = ('data: {"type":"think","msg":"想"}\n'
                'data: {"type":"text","msg":"好"}\n'
                'data: {"type":"text","msg":"呀～"}\n'
                'data: {"stopReason":"stop"}\n')
        return 200, sse3
    y = YuanbaoAdapter(cookie=test_ck, enabled=True,
                       min_interval_seconds=0, transport=fake3)
    assert y.chat_text("唱一句") == "好呀～"
    assert seen3[0][1].endswith("/api/user/agent/conversation/create")
    assert seen3[0][4] == {"agentId": "naQivTmsDa"}
    assert seen3[1][1].endswith("/api/chat/conv-1")
    assert seen3[1][4]["prompt"] == "唱一句"
    assert seen3[1][4]["chatModelId"] == "hunyuan_omnipotent"
    assert seen3[1][4]["plugin"] == "Adaptive"
    assert seen3[1][4]["options"]["imageIntention"][
        "intentionStatus"] == "true"
    assert seen3[1][4]["version"] == "v2"
    assert y.sessions.get("default")["session_id"] == "conv-1"
    y.chat_text("然后呢")
    assert len(seen3) == 3, "应复用会话不再建"
    # 元宝cURL（cmd 形状）：QIMEI 全套签名头 + agentId 必须
    # 全拆到（旧白名单只留 X-Uskey 三件套，HY92/HY93/device-id
    # 被丢、站点回「服务繁忙」）；逐跳/编码头不带
    _yck = "hy_source=web; hy_user=u1; hy_token=" + "t1"
    _yts = str(int(time.time() * 1000))
    _ycurl = (
        'curl "https://yuanbao.tencent.com/api/user/agent/'
        'conversation/create" ^\n'
        '  -H "accept-encoding: gzip, deflate, br" ^\n'
        '  -H "content-type: application/json" ^\n'
        '  -H "cookie: ' + _yck + '" ^\n'
        '  -H "referer: https://yuanbao.tencent.com/chat/agentABC123" ^\n'
        '  -H "user-agent: TestBrowser/1.0" ^\n'
        '  -H "x-agentid: agentABC123/extra" ^\n'
        '  -H "x-uskey: USK%0ATEST" ^\n'
        '  -H "x-bus-params-md5: MD5TEST" ^\n'
        '  -H "x-timestamp: ' + _yts + '" ^\n'
        '  -H "x-hy92: HY92TEST" ^\n'
        '  -H "x-hy93: HY93TEST" ^\n'
        '  -H "x-device-id: DEVTEST" ^\n'
        '  -H "x-webversion: 2.83.11" ^\n'
        '  --data-raw "{^"agentId^":^"agentABC123^"}"')
    _ygot = parse_paste(_ycurl)
    assert _ygot["cookie"] == _yck and _ygot["site"] == "yuanbao"
    assert _ygot["agent_id"] == "agentABC123", _ygot
    for _hk, _hv in (("X-Uskey", "USK%0ATEST"),
                     ("X-Bus-Params-Md5", "MD5TEST"),
                     ("X-Timestamp", _yts), ("X-HY92", "HY92TEST"),
                     ("X-HY93", "HY93TEST"),
                     ("X-device-id", "DEVTEST"),
                     ("X-Agentid", "agentABC123/extra"),
                     ("x-webversion", "2.83.11")):
        assert _ygot["extra_headers"].get(_hk) == _hv, (_hk, _ygot)
    assert "Accept-Encoding" not in _ygot["extra_headers"]
    assert not any(k.lower() == "content-type"
                   for k in _ygot["extra_headers"])
    _ycfg = normalize_chat_config(
        {"provider": "cookie_web", "site": "yuanbao", "enabled": True,
         "paste": _ycurl, "min_interval_seconds": 0})
    assert _ycfg["agent_id"] == "agentABC123"
    assert not any("签名头没认全" in d for d in _ycfg["_diag"]), _ycfg["_diag"]
    assert "X-Uskey" in signature_param_names(_ycfg)
    assert "X-HY92" in signature_param_names(_ycfg)
    _yseen = []
    def _yfake(m, u, h, b):
        _yseen.append((u, dict(h), json.loads(b.decode())))
        if u.endswith("/conversation/create"):
            return 200, json.dumps({"id": "conv-9"})
        return 200, 'data: {"type":"text","msg":"好呀～"}\n'
    assert probe_once(_ycfg, "你好", transport=_yfake) == "好呀～"
    assert _yseen[0][2] == {"agentId": "agentABC123"}
    assert _yseen[0][1]["Content-Type"] == "application/json"
    for _u, _h, _b in _yseen:  # 建会话和聊天都带全套签名头
        assert _h["X-Uskey"] == "USK%0ATEST" and _h["X-HY92"] == "HY92TEST"
        assert _h["X-HY93"] == "HY93TEST" and _h["X-device-id"] == "DEVTEST"
        assert _h["X-Agentid"] == "agentABC123/extra"
        assert "Accept-Encoding" not in _h
    assert _yseen[1][1]["Content-Type"] == "text/plain;charset=UTF-8"
    assert _yseen[1][1]["chat_version"] == "v1"
    assert _yseen[1][1]["X-Traceparent"].startswith("00-")
    assert _yseen[1][2]["plugin"] == "Adaptive"
    assert _yseen[1][2]["conversationId"] == "conv-9"
    assert _yseen[1][2]["agentId"] == "agentABC123"
    # fetch 形状的头也不能只拆 cookie 把签名头丢了
    _yfetch = ('fetch("https://yuanbao.tencent.com/api/chat/conv-9", '
               '{"headers": {"cookie": "' + _yck + '", '
               '"x-uskey": "USKTEST", "x-hy92": "HY92TEST"}, '
               '"method": "POST"})')
    _yfgot = parse_paste(_yfetch)
    assert _yfgot["extra_headers"].get("X-Uskey") == "USKTEST"
    assert _yfgot["extra_headers"].get("X-HY92") == "HY92TEST"
    # api/chat 的 cmd cURL：sec-ch-ua 的 ^\^" 转义 + 请求体单引号
    # 把 shlex 拆错位时，QIMEI 头仍须全认到（真机报过签名参数=无）；
    # 头名大小写、-H 后无空格也认
    _ycmd2 = (
        'curl "https://yuanbao.tencent.com/api/chat/conv-9" ^\n'
        '  -H "cookie: ' + _yck + '" ^\n'
        '  -H "referer: https://yuanbao.tencent.com/chat/'
        'agentABC123/conv-9" ^\n'
        '  -H "sec-ch-ua: ^\\^"Chromium^\\^";v=^\\^"130^\\^"" ^\n'
        "  --data-raw \"{^\"prompt^\":^\"it's me^\"}\" ^\n"
        '  -H "X-USKEY: USKUPPER" ^\n'
        '  -H"x-hy92: HY92NOSPACE" ^\n'
        '  --header "x-hy93: HY93HDR" ^\n'
        '  -H "x-device-id: DEV2" -H "x-bus-params-md5: MD52" '
        '-H "x-timestamp: ' + _yts + '"')
    _ygot2 = parse_paste(_ycmd2)
    assert _ygot2["extra_headers"].get("X-Uskey") == "USKUPPER", _ygot2
    assert _ygot2["extra_headers"].get("X-HY92") == "HY92NOSPACE"
    assert _ygot2["extra_headers"].get("X-HY93") == "HY93HDR"
    assert _ygot2["extra_headers"].get("X-device-id") == "DEV2"
    _ycfg3 = normalize_chat_config(
        {"provider": "cookie_web", "site": "yuanbao", "enabled": True,
         "paste": _ycmd2})
    assert not any("签名头没认全" in d for d in _ycfg3["_diag"]), _ycfg3["_diag"]
    assert "X-Uskey" in signature_param_names(_ycfg3)
    # config 里旧 paste 没留空 + paste.txt 新cURL：以 paste.txt 为准
    # （旧 paste 只有 cookie 时以前 paste.txt 被忽略、签名恒为无）；
    # paste.txt 记事本 UTF-16 保存也认
    import os as _os2, tempfile as _tf2
    with _tf2.TemporaryDirectory() as _td:
        _cfgp = _os2.path.join(_td, "config.json")
        with open(_cfgp, "w", encoding="utf-8") as _f:
            json.dump({"capabilities": {"chat": {
                "provider": "cookie_web", "site": "yuanbao",
                "enabled": True, "paste": "cookie: " + _yck}}}, _f)
        with open(_os2.path.join(_td, "paste.txt"), "wb") as _f:
            _f.write(_ycmd2.encode("utf-16"))
        _loaded = load_chat_config(_cfgp)
    assert _loaded["extra_headers"].get("X-Uskey") == "USKUPPER", _loaded
    assert any("paste.txt" in d for d in _loaded["_diag"])
    assert not any("签名头没认全" in d for d in _loaded["_diag"])
    # 只贴 cookie：诊断明说缺 QIMEI；服务繁忙报错带站点原话
    _ycfg2 = normalize_chat_config(
        {"provider": "cookie_web", "site": "yuanbao", "enabled": True,
         "cookie": _yck})
    assert any("QIMEI" in d and "x-uskey" in d for d in _ycfg2["_diag"])
    try:
        YuanbaoAdapter(cookie=_yck, enabled=True).extract_reply(
            200, 'event: error\ndata: {"type":"error",'
                 '"msg":"服务繁忙，请稍后再试。","error":{}}\n')
        raise AssertionError("服务繁忙应报 bad_response 带原话")
    except ProviderError as e:
        assert e.kind == "bad_response" and "服务繁忙" in str(e)
        assert "X-HY93" in str(e)


    # api/chat cURL：复用 conversationId 只发一发（签名不用两次）、
    # chatModelId 用cURL的、^ 头名残留清洗去重、新版请求体字段齐
    _ycmd3 = (
        'curl "https://yuanbao.tencent.com/api/chat/conv-77" ^\n'
        '  -H "cookie: ' + _yck + '" ^\n'
        '  -H "^X-Exp-Params: EXP1" ^\n'
        '  -H "x-exp-params: EXP1" ^\n'
        '  -H "x-uskey: USK3" -H "x-bus-params-md5: MD53" ^\n'
        '  -H "x-timestamp: ' + _yts + '" -H "x-hy93: HY933" ^\n'
        '  -H "x-device-id: DEV3" ^\n'
        '  -H "referer: https://yuanbao.tencent.com/chat/'
        'agentABC123/conv-77" ^\n'
        '  --data-raw ^"^{^"model^":^"gpt_175B_0404^",'
        '^"plugin^":^"Adaptive^",'
        '^"agentId^":^"agentABC123^",'
        '^"chatModelId^":^"hunyuan_omnipotent^",'
        '^"options^":{^"imageIntention^":{'
        '^"needIntentionModel^":true,^"backendUpdateFlag^":2,'
        '^"intentionStatus^":^"true^"}},'
        '^"chatModelExtInfo^":^"^{^\\^"modelId^\\^":'
        '^\\^"hunyuan_gpt_175B_0404^\\^",'
        '^\\^"agentModeModelSetting^\\^":{^\\^"modelId^\\^":'
        '^\\^"hunyuan_omnipotent^\\^",'
        '^\\^"supportFunctions^\\^":{^\\^"internetSearch^\\^":'
        '^\\^"autoInternetSearch^\\^"}},'
        '^\\^"version^\\^":^\\^"v2^\\^"}^",'
        '^"supportFunctions^":[^"openAutoSearchSwitch^",'
        '^"autoInternetSearch^"],^"projectId^":^"^",'
        '^"isTemporary^":false,'
        '^"conversationId^":^"conv-77^"}^"')
    _ycfg4 = normalize_chat_config(
        {"provider": "cookie_web", "site": "yuanbao", "enabled": True,
         "paste": _ycmd3, "min_interval_seconds": 0})
    assert _ycfg4["conversation_id"] == "conv-77", _ycfg4
    assert _ycfg4["model"] == "hunyuan_omnipotent", _ycfg4
    assert _ycfg4["plugin"] == "Adaptive"
    assert _ycfg4["ext_model_id"] == "hunyuan_gpt_175B_0404"
    assert not any(k.startswith("^") for k in _ycfg4["extra_headers"])
    assert [k for k in _ycfg4["extra_headers"]
            if k.lower() == "x-exp-params"] == ["x-exp-params"]
    assert not any("^" in n for n in signature_param_names(_ycfg4))
    assert not any("签名头没认全" in d for d in _ycfg4["_diag"]), _ycfg4["_diag"]
    _yseen4 = []
    def _yfake4(m, u, h, b):
        _yseen4.append((u, dict(h), json.loads(b.decode())))
        return 200, 'data: {"type":"text","msg":"好呀～"}\n'
    assert probe_once(_ycfg4, "你好", transport=_yfake4) == "好呀～"
    assert len(_yseen4) == 1, "复用cURL会话不应先建会话"
    _yu, _yh, _yb = _yseen4[0]
    assert _yu.endswith("/api/chat/conv-77")
    assert not any(k.startswith("^") for k in _yh)
    assert _yb["model"] == "gpt_175B_0404"
    assert _yb["chatModelId"] == "hunyuan_omnipotent"
    assert _yb["plugin"] == "Adaptive"
    assert _yb["options"]["imageIntention"]["intentionStatus"] == "true"
    _ext = json.loads(_yb["chatModelExtInfo"])
    assert _ext["modelId"] == "hunyuan_gpt_175B_0404"
    assert _ext["agentModeModelSetting"]["modelId"] == \
        "hunyuan_omnipotent"
    assert _ext["agentModeModelSetting"]["supportFunctions"] == \
        {"internetSearch": "autoInternetSearch"}
    assert _ext["version"] == "v2"
    assert _yb["supportFunctions"] == ["openAutoSearchSwitch",
                                       "autoInternetSearch"]
    assert _yb["projectId"] == "" and _yb["isTemporary"] is False
    assert _yb["conversationId"] == "conv-77"
    assert _yh["Referer"].endswith("/chat/agentABC123/conv-77")
    # chat_version 下划线不能被头名清洗剥成 chatversion 重复发；
    # cURL请求体模板只换 prompt、其余真机字段逐字保留
    _ycmd4 = _ycmd3.replace(
        '-H "x-device-id: DEV3"',
        '-H "x-device-id: DEV3" -H "chat_version: v1" '
        '-H "content-type: text/plain;charset=UTF-8" '
        '-H "accept: */*" -H "x-traceparent: 00-abc-def-01"')
    _ycfg5 = normalize_chat_config(
        {"provider": "cookie_web", "site": "yuanbao", "enabled": True,
         "paste": _ycmd4, "min_interval_seconds": 0})
    assert "chat_version" in _ycfg5["extra_headers"], _ycfg5
    assert "chatversion" not in _ycfg5["extra_headers"]
    assert _ycfg5["content_type"] == "text/plain;charset=UTF-8"
    assert _ycfg5["body_template"]["plugin"] == "Adaptive"
    _yseen5 = []
    def _yfake5(m, u, h, b):
        _yseen5.append((u, dict(h), json.loads(b.decode())))
        return 200, 'data: {"type":"text","msg":"好呀～"}\n'
    assert probe_once(_ycfg5, "新问题", transport=_yfake5) == "好呀～"
    _yh5, _yb5 = _yseen5[0][1], _yseen5[0][2]
    assert [k for k in _yh5 if "chat" in k.lower()] == ["chat_version"]
    assert _yh5["Content-Type"] == "text/plain;charset=UTF-8"
    assert _yh5["Accept"] == "*/*"
    assert _yh5["X-Traceparent"] == "00-abc-def-01"
    assert _yb5["prompt"] == "新问题"
    assert _yb5["chatModelId"] == "hunyuan_omnipotent"
    assert json.loads(_yb5["chatModelExtInfo"])["modelId"] == \
        "hunyuan_gpt_175B_0404"
    # 元宝模板法三路：unsigned 去 QIMEI 全套、signed 模板只换
    # prompt/displayPrompt（offset/conversationId 不动、紧凑
    # 序列化、不补造原请求没有的头）、verbatim 原样重放；
    # 诊断判读同千问（verbatim 通而 signed 不通=签名绑请求体）
    _ytpl = {"model": "gpt_175B_0404", "prompt": "原话",
             "displayPrompt": "原话", "conversationId": "conv-77",
             "chatModelId": "hunyuan_omnipotent",
             "offsetOfHour": 8, "offsetOfMinute": 0}
    _ykw = dict(cookie=_yck, enabled=True, min_interval_seconds=0,
                agent_id="agentABC123", conversation_id="conv-77",
                body_template=copy.deepcopy(_ytpl),
                extra_headers={"X-Uskey": "USK", "X-Bus-Params-Md5": "M",
                               "X-Timestamp": _yts, "X-HY92": "92",
                               "X-HY93": "93", "X-device-id": "DEV"})
    _yrec = []
    def _yfake6(m, u, h, b):
        _yrec.append((u, dict(h), b.decode()))
        return 200, 'data: {"type":"text","msg":"好呀～"}\n'
    _ya = YuanbaoAdapter(transport=_yfake6, yuanbao_mode="unsigned",
                         **_ykw)
    assert _ya.chat_text("新问题") == "好呀～"
    assert not any(k.lower() in YUANBAO_QIMEI_DROP
                   for k in _yrec[-1][1]), _yrec[-1][1]
    _ya = YuanbaoAdapter(transport=_yfake6, yuanbao_mode="signed",
                         **_ykw)
    assert _ya.chat_text("新问题") == "好呀～"
    _yh6, _yb6 = _yrec[-1][1], json.loads(_yrec[-1][2])
    assert _yh6["X-Uskey"] == "USK" and _yh6["X-HY93"] == "93"
    assert _yb6["prompt"] == "新问题"
    assert _yb6["displayPrompt"] == "新问题"
    assert _yb6["offsetOfHour"] == 8 and _yb6["offsetOfMinute"] == 0
    assert _yb6["conversationId"] == "conv-77"
    assert '", "' not in _yrec[-1][2], "模板应紧凑序列化"
    assert "chat_version" not in _yh6
    assert "X-Traceparent" not in _yh6
    _ya = YuanbaoAdapter(transport=_yfake6, yuanbao_mode="verbatim",
                         **_ykw)
    assert _ya.chat_text("新问题") == "好呀～"
    assert json.loads(_yrec[-1][2])["prompt"] == "原话"
    # 诊断：unsigned 通就停并报模式；signed 不通 verbatim 通
    # 报签名绑请求体
    _ydiag_cfg = {"provider": "cookie_web", "site": "yuanbao",
                  "enabled": True, "cookie": _yck,
                  "agent_id": "agentABC123",
                  "conversation_id": "conv-77",
                  "body_template": copy.deepcopy(_ytpl),
                  "extra_headers": dict(_ykw["extra_headers"]),
                  "min_interval_seconds": 0}
    _ylines = []
    _yres = probe_yuanbao_diag(_ydiag_cfg, "你好",
                               transport=_yfake6,
                               out=_ylines.append)
    assert _yres[0][0] == "unsigned" and _yres[0][1]
    assert any("yuanbao_mode" in _l for _l in _ylines)
    def _yfake7(m, u, h, b):
        # 只有原话（verbatim）能过，换文本回 400 空响应
        if json.loads(b.decode()).get("prompt") == "原话":
            return 200, 'data: {"type":"text","msg":"好呀～"}\n'
        return 400, ""
    _ylines = []
    _yres = probe_yuanbao_diag(_ydiag_cfg, "你好",
                               transport=_yfake7,
                               out=_ylines.append)
    assert [(_m, _ok) for _m, _ok, _ in _yres] == [
        ("unsigned", False), ("signed", False),
        ("verbatim", True)], _yres
    assert any("签名绑" in _l for _l in _ylines)
    # 无法回答报错要说清是请求不合规、不是服务繁忙那套
    try:
        YuanbaoAdapter(cookie=_yck, enabled=True).extract_reply(
            200, 'event: error\ndata: {"type":"error","msg":'
                 '"抱歉，我无法回答这个问题，让我们换个话题再聊聊吧。",'
                 '"error":{}}\n')
        raise AssertionError("无法回答应报 bad_response")
    except ProviderError as e:
        assert "无法回答" in str(e) and "conversationId" in str(e)

    # Kimi：默认关 + Connect 分帧假 transport（think 不进正文）
    k = KimiAdapter()
    try:
        k.chat_text("hi"); raise AssertionError("Kimi 默认关应报错")
    except ProviderError as e:
        assert e.kind == "not_configured"
    def frame(obj):
        raw = json.dumps(obj, ensure_ascii=False).encode()
        return (b"\x00" + len(raw).to_bytes(4, "big") + raw).decode("latin-1")
    # 真机新建会话先回 {"op":"set","chat":{"id":...}} 事件，
    # id 在 chat.id 里（不叫 chat_id），抽不到就每发新建会话
    kimi_sse = (frame({"op": "set", "eventOffset": 1,
                       "chat": {"id": "chat-kimi-1",
                                "name": "未命名会话"}}) +
                frame({"op": "set", "mask": "block.think",
                       "block": {"think": {"content": "想"}}}) +
                frame({"op": "set", "mask": "block.text",
                       "block": {"text": {"content": "好"}}}) +
                frame({"op": "append", "mask": "block.text.content",
                       "block": {"text": {"content": "呀～"}}}) +
                frame({"message": {"role": "assistant",
                       "status": "MESSAGE_STATUS_COMPLETED"}}))
    seen4 = []
    def fake4(m, u, h, b):
        seen4.append((m, u, h.get("Authorization"), h.get("Cookie"), b))
        return 200, kimi_sse
    jwt = "aaa.bbb.ccc"
    k = KimiAdapter(cookie=f"kimi-auth={jwt}", enabled=True,
                    min_interval_seconds=0, transport=fake4)
    assert k.chat_text("唱一句") == "好呀～"
    assert seen4[0][1].endswith("ChatService/Chat")
    assert seen4[0][2] == f"Bearer {jwt}"
    assert int.from_bytes(seen4[0][4][1:5], "big") == len(seen4[0][4]) - 5
    _kp = json.loads(seen4[0][4][5:].decode())
    assert _kp["scenario"] == "SCENARIO_K2D5"
    assert _kp["message"]["blocks"][0]["text"]["content"] == "唱一句"
    assert "chat_id" not in _kp  # 第一发没会话才新建
    assert k.sessions.get("default")["session_id"] == "chat-kimi-1"
    assert k.chat_text("然后呢") == "好呀～"
    _kp2 = json.loads(seen4[1][4][5:].decode())
    assert _kp2["chat_id"] == "chat-kimi-1"  # 同进程续聊带 chat_id
    # Kimi 401 回归：cURL只有 Authorization Bearer、cookie 里没有
    # kimi-auth 时也必须带上 Bearer 并补 kimi-auth cookie
    # （以前 auth_token 解析出来却没接进适配器，一发不带鉴权）
    _kjwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sigpart"
    _kcmd = ('curl ^"https://www.kimi.com/apiv2/'
             'kimi.gateway.chat.v1.ChatService/Chat^" ^\n'
             '  -H ^"authorization: Bearer ' + _kjwt + '^" ^\n'
             '  -H ^"cookie: _ga=GA1; other=1^" ^\n'
             '  -H ^"x-msh-device-id: dev1^" ^\n'
             '  -H ^"x-msh-shield-data: shield1^" ^\n'
             '  --data-raw ^"SCENARIO_K2D5^"')
    _kcfg = normalize_chat_config(
        {"site": "kimi", "enabled": True, "_paste_txt": _kcmd})
    assert _kcfg["auth_token"] == _kjwt and _kcfg["scenario"] == \
        "SCENARIO_K2D5"
    _kh = make_kimi_adapter(_kcfg).build_request("你好")[2]
    assert _kh["Authorization"] == f"Bearer {_kjwt}"
    assert f"kimi-auth={_kjwt}" in _kh["Cookie"]
    assert "_ga=GA1" in _kh["Cookie"]
    assert _kh["x-msh-device-id"] == "dev1"
    # fetch 形状的 authorization 也认；extra_headers 不许覆盖鉴权
    _kfetch = ('fetch("https://www.kimi.com/apiv2/'
               'kimi.gateway.chat.v1.ChatService/Chat", '
               '{"headers": {"authorization": "Bearer ' + _kjwt +
               '", "cookie": "_ga=GA1"}, "method": "POST"})')
    assert parse_paste(_kfetch)["auth_token"] == _kjwt
    _kh2 = KimiAdapter(cookie="_ga=GA1; kimi-auth=oldjwt",
                       auth_token=_kjwt, enabled=True,
                       extra_headers={"authorization": "Bearer evil",
                                      "x-msh-platform": "web"}
                       ).build_request("hi")[2]
    assert _kh2["Authorization"] == f"Bearer {_kjwt}"
    assert "oldjwt" not in _kh2["Cookie"]
    assert f"kimi-auth={_kjwt}" in _kh2["Cookie"]
    # 两个鉴权来源都没有时发请求前诊断说清会 401
    _kcfg2 = normalize_chat_config(
        {"site": "kimi", "enabled": True, "cookie": "_ga=GA1"})
    assert any("401" in d for d in _kcfg2["_diag"])
    # 会话跨进程复用：chat id 落盘 kimi_session.local.json，
    # 新适配器（=新跑一次 probe）读回来带 chat_id、不新建
    import tempfile as _tf2
    with _tf2.TemporaryDirectory() as _ktd:
        _ksf = _os2.path.join(_ktd, "session.kimi.local.json")
        _kseen = []
        def _kfake(m, u, h, b):
            _kseen.append(json.loads(b[5:].decode()))
            return 200, kimi_sse
        _ka = KimiAdapter(cookie=f"kimi-auth={jwt}", enabled=True,
                          min_interval_seconds=0, transport=_kfake,
                          session_file=_ksf)
        assert _ka.chat_text("第一句") == "好呀～"
        assert "chat_id" not in _kseen[0]
        assert _read_kimi_session_file(_ksf) == \
            {"default": "chat-kimi-1"}
        _kb = KimiAdapter(cookie=f"kimi-auth={jwt}", enabled=True,
                          min_interval_seconds=0, transport=_kfake,
                          session_file=_ksf)
        assert _kb.chat_text("第二句") == "好呀～"
        assert _kseen[1]["chat_id"] == "chat-kimi-1"
        assert _kb.reused_session
        # 坏文件当没存过、不抛错；reuse_session=false 不落盘
        with open(_ksf, "w", encoding="utf-8") as _f:
            _f.write("{坏了")
        assert _read_kimi_session_file(_ksf) == {}
        assert _kimi_session_file_for_cfg(
            {"reuse_session": False}) == ""
        assert _kimi_session_file_for_cfg(
            {"_config_dir": _ktd}).endswith(
                "session.kimi.local.json")
    # cURL是续聊请求时 chat_id 直接捞出来复用
    _kcmd2 = _kcmd.replace(
        '--data-raw ^"SCENARIO_K2D5^"',
        '--data-raw ^"{^\\^"chat_id^\\^":'
        '^\\^"chat-kimi-9^\\^"} SCENARIO_K2D5^"')
    assert parse_paste(_kcmd2).get("chat_id") == "chat-kimi-9", \
        parse_paste(_kcmd2)
    # token 自动刷新：access 过期 401 -> RefreshToken 换新对
    # -> 重试一次成功；新对落盘，下次启动按 exp 用落盘的
    import base64 as _b64
    def _mkjwt(exp):
        _h = _b64.urlsafe_b64encode(b'{"alg":"none"}').decode() \
            .rstrip("=")
        _p = _b64.urlsafe_b64encode(json.dumps(
            {"exp": exp}).encode()).decode().rstrip("=")
        return f"{_h}.{_p}.sig"
    _old_jwt, _new_jwt = _mkjwt(1000), _mkjwt(9999999999)
    _r_old, _r_new = "refresh-" + "old-1", "refresh-" + "new-2"
    _pair = json.dumps({"access_token": _old_jwt,
                        "refresh_token": _r_old})
    _pcfg = normalize_chat_config(
        {"site": "kimi", "enabled": True, "_paste_txt": _pair})
    assert _pcfg["auth_token"] == _old_jwt
    assert _pcfg["refresh_token"] == _r_old
    assert _pcfg["cookie"] == f"kimi-auth={_old_jwt}"
    with _tf2.TemporaryDirectory() as _ktd2:
        _ktf = _os2.path.join(_ktd2, "token.kimi.local.json")
        _rseen = []
        def _rfake(m, u, h, b):
            _rseen.append((u, h.get("Authorization"), b))
            if u.endswith("AuthService/RefreshToken"):
                assert json.loads(b.decode()) == \
                    {"refresh_token": _r_old}
                return 200, json.dumps(
                    {"accessToken": _new_jwt,
                     "refreshToken": _r_new})
            if h.get("Authorization") == f"Bearer {_old_jwt}":
                return 401, '{"code":"unauthenticated"}'
            assert h.get("Authorization") == f"Bearer {_new_jwt}"
            assert f"kimi-auth={_new_jwt}" in h.get("Cookie", "")
            return 200, kimi_sse
        _kr = KimiAdapter(cookie=f"kimi-auth={_old_jwt}",
                          auth_token=_old_jwt,
                          refresh_token=_r_old,
                          token_file=_ktf, enabled=True,
                          min_interval_seconds=0, transport=_rfake)
        assert _kr.chat_text("你好") == "好呀～"
        assert _kr.refreshed and len(_rseen) == 3  # 401+刷新+重试
        assert _read_kimi_token_file(_ktf) == {
            "access_token": _new_jwt,
            "refresh_token": _r_new}
        # 新进程：paste 里还是旧 access，落盘 exp 更新用落盘的
        _kr2 = KimiAdapter(cookie=f"kimi-auth={_old_jwt}",
                           auth_token=_old_jwt,
                           refresh_token=_r_old,
                           token_file=_ktf, enabled=True,
                           min_interval_seconds=0, transport=_rfake)
        assert _kr2.auth_token == _new_jwt
        assert _kr2.refresh_token == _r_new
        # 刷新也失败：如实 expired 停下、不连环重试
        def _rfake_bad(m, u, h, b):
            if u.endswith("AuthService/RefreshToken"):
                return 401, '{"code":"unauthenticated"}'
            return 401, '{"code":"unauthenticated"}'
        _kr3 = KimiAdapter(cookie=f"kimi-auth={_old_jwt}",
                           auth_token=_old_jwt,
                           refresh_token=_r_old + "-dead",
                           enabled=True, min_interval_seconds=0,
                           transport=_rfake_bad)
        try:
            _kr3.chat_text("你好")
            raise AssertionError("刷新失败应报错")
        except ProviderError as e:
            assert e.kind == "expired" and "自动刷新也失败" in str(e)
        # 没 refresh_token：401 原样抛、不发刷新请求
        _kr4 = KimiAdapter(cookie=f"kimi-auth={_old_jwt}",
                           auth_token=_old_jwt, enabled=True,
                           min_interval_seconds=0,
                           transport=_rfake_bad)
        try:
            _kr4.chat_text("你好")
            raise AssertionError("无 refresh 应报错")
        except ProviderError as e:
            assert e.kind == "expired" and "自动刷新" not in str(e)
        assert _kimi_token_file_for_cfg(
            {"auto_refresh": False}) == ""

    # DeepSeek：默认关 + 建会话→fragments SSE（THINK 不进正文）
    ds = DeepSeekAdapter()
    try:
        ds.chat_text("hi"); raise AssertionError("DeepSeek 默认关应报错")
    except ProviderError as e:
        assert e.kind == "not_configured"
    # PoW 求解器：自造挑战（answer 已知）能解回，摘要形状对
    _pow_ch = {"algorithm": "DeepSeekHashV1", "salt": "salttest",
               "expire_at": 1893456000000, "difficulty": 5000,
               "signature": "sigtest"}
    _pow_ch["challenge"] = deepseek_hash_v1(
        b"salttest_1893456000000_1234").hex()
    assert solve_deepseek_pow(_pow_ch) == 1234
    assert solve_deepseek_pow({**_pow_ch, "difficulty": 100}) is None
    _pow_hdr = json.loads(base64.b64decode(
        build_deepseek_pow_header(_pow_ch, 1234)))
    assert _pow_hdr["answer"] == 1234
    assert _pow_hdr["target_path"] == "/api/v0/chat/completion"
    seen5 = []
    def fake5(m, u, h, b):
        seen5.append((m, u, h.get("Authorization"),
                      json.loads(b.decode()),
                      h.get("X-Ds-Pow-Response")))
        if u.endswith("/chat_session/create"):
            return 200, json.dumps({"data": {"biz_data": {
                "chat_session": {"id": "sess-ds"}}}})
        if u.endswith("/chat/create_pow_challenge"):
            assert json.loads(b.decode()) == {
                "target_path": "/api/v0/chat/completion"}
            return 200, json.dumps({"data": {"biz_data": {
                "challenge": _pow_ch}}})
        # completion 必须带新解的 PoW 头，不是cURL里的旧值
        _sent = json.loads(base64.b64decode(seen5[-1][4]))
        assert _sent["answer"] == 1234 and _sent["salt"] == "salttest"
        return 200, ('data: {"response":{"message_id":7,"fragments":'
                     '[{"type":"THINK","content":"想"},'
                     '{"type":"RESPONSE","content":"好"}]}}\n'
                     'data: {"p":"response/fragments/-1/content",'
                     '"v":"呀～"}\n')
    ds = DeepSeekAdapter(cookie=test_ck, auth_token="tok-"+"test",
                         enabled=True, min_interval_seconds=0,
                         transport=fake5,
                         extra_headers={"X-Ds-Pow-Response": "OLDSTALE"})
    assert ds.chat_text("唱一句") == "好呀～"
    assert seen5[2][3]["chat_session_id"] == "sess-ds"
    assert seen5[2][3]["prompt"] == "唱一句"
    assert seen5[2][2] == "Bearer tok-"+"test"
    ds.chat_text("然后呢")
    # 每发 completion 前都新拿挑战：create+pow+completion+pow+completion
    assert len(seen5) == 5 and seen5[4][3]["parent_message_id"] == 7
    # 真机形状（2026-12-25）：ready/update_session 后初始快照在
    # v.response.fragments，增量 patch 带 o=APPEND 打 -1/content；
    # 初始片段不能丢、THINK 不进正文、快照重播不重复拼
    _ds_stream = (
        'event: ready\n'
        'data: {"request_message_id":1,"response_message_id":2,'
        '"model_type":"default"}\n\n'
        'event: update_session\n'
        'data: {"updated_at":123}\n\n'
        'data: {"v":{"response":{"message_id":2,"parent_id":1,'
        '"fragments":[{"type":"THINK","content":"想一想"},'
        '{"type":"RESPONSE","content":"你好"}]}}}\n'
        'data: {"p":"response/fragments/-1/content",'
        '"o":"APPEND","v":"呀"}\n'
        'data: {"p":"response/fragments/0/content",'
        '"o":"APPEND","v":"再想"}\n'
        'data: {"p":"response/fragments","o":"APPEND","v":'
        '[{"type":"RESPONSE","content":"～"}]}\n')
    _ds_reply, _ds_sess = DeepSeekAdapter(
        cookie=test_ck, enabled=True).extract_reply(200, _ds_stream)
    assert _ds_reply == "你好呀～", _ds_reply
    assert _ds_sess == ":2", _ds_sess
    # 同一初始快照重播一遍不重复拼
    _ds_snap = ('data: {"v":{"response":{"message_id":2,'
                '"fragments":[{"type":"RESPONSE",'
                '"content":"你好"}]}}}\n')
    assert DeepSeekAdapter(cookie=test_ck, enabled=True) \
        .extract_reply(200, _ds_snap + _ds_snap)[0] == "你好"
    # patch 形状变体全兼容（2026-12-25 真机只抽到「好嘞」后预修）：
    # p 不带 response 前缀/带前导斜杠、o=BATCH 列表、v dict 嵌套、
    # 下标非 -1、fragments/<下标> 整块、content 是 dict
    _ds_variants = (
        'event: ready\n'
        'data: {"request_message_id":1,"response_message_id":2}\n\n'
        'data: {"v":{"response":{"message_id":2,"fragments":'
        '[{"type":"RESPONSE","content":"好嘞"}]}}}\n'
        'data: {"p":"fragments/-1/content","o":"APPEND",'
        '"v":"，这就唱"}\n'
        'data: {"o":"BATCH","v":['
        '{"p":"/response/fragments/-1/content","v":"一小段"},'
        '{"p":"response/fragments/0/content","o":"APPEND",'
        '"v":"～"}]}\n'
        'data: {"p":"response/fragments/1","o":"APPEND","v":'
        '{"type":"RESPONSE","content":"[[action:sing]]"}}\n'
        'data: {"p":"response/fragments/-1/content","v":'
        '{"content":"\\ntitle: 测试"}}\n')
    _ds_v_reply, _ds_v_sess = DeepSeekAdapter(
        cookie=test_ck, enabled=True).extract_reply(
            200, _ds_variants)
    assert _ds_v_reply == \
        "好嘞，这就唱一小段～[[action:sing]]\ntitle: 测试", \
        _ds_v_reply
    assert _ds_v_sess == ":2"
    # 真机形状（2026-12-25 形状诊断实锤）：初始1字+APPEND1字
    # 后是 145 条裸 {"v":".."} 增量（无 p/o），延续最近
    # content patch 目标；旧状态机没 p 就丢，只抽到「好嘞」
    _ds_bare = (
        'event: ready\n'
        'data: {"request_message_id":1,"response_message_id":2,'
        '"model_type":"default"}\n\n'
        'event: update_session\n'
        'data: {"updated_at":123}\n\n'
        'data: {"v":{"response":{"message_id":2,"parent_id":1,'
        '"fragments":[{"type":"RESPONSE","content":"好"}]}}}\n'
        'data: {"p":"response/fragments/-1/content",'
        '"o":"APPEND","v":"嘞"}\n'
        'data: {"v":"，这就"}\n'
        'data: {"v":"唱"}\n'
        'data: {"v":"[[action:sing]]\\ntitle: 测试"}\n'
        'data: {"p":"response","o":"BATCH","v":['
        '{"p":"accumulated_token_usage","v":10},'
        '{"p":"response/status","o":"SET","v":"FINISHED"}]}\n'
        'event: title\n'
        'data: {"content":"标题"}\n')
    _ds_b_reply, _ds_b_sess = DeepSeekAdapter(
        cookie=test_ck, enabled=True).extract_reply(200, _ds_bare)
    assert _ds_b_reply == \
        "好嘞，这就唱[[action:sing]]\ntitle: 测试", _ds_b_reply
    assert _ds_b_sess == ":2"
    # 裸 v 在见过 content 目标前、或最近目标已切到 status
    # 时不误拼进正文；THINK 增量的裸 v 延续也不串正文
    _ds_bare_guard = (
        'data: {"v":"不该出现"}\n'
        'data: {"v":{"response":{"fragments":['
        '{"type":"THINK","content":"想"},'
        '{"type":"RESPONSE","content":"正"}]}}}\n'
        'data: {"p":"response/fragments/0/content",'
        '"o":"APPEND","v":"一"}\n'
        'data: {"v":"二"}\n'
        'data: {"p":"response/fragments/-1/content",'
        '"o":"APPEND","v":"文"}\n'
        'data: {"p":"response/status","o":"SET",'
        '"v":"FINISHED"}\n'
        'data: {"v":"也不该出现"}\n')
    assert DeepSeekAdapter(cookie=test_ck, enabled=True) \
        .extract_reply(200, _ds_bare_guard)[0] == "正文"
    # 形状诊断只打结构：有 p/o/长度，不含正文内容
    _shape = deepseek_shape_lines(_ds_variants)
    _shape_text = "\n".join(_shape)
    assert "p=fragments/-1/content" in _shape_text
    assert "o=BATCH" in _shape_text
    assert "fragments=[RESPONSE:2]" in _shape_text
    assert "好嘞" not in _shape_text and "action" not in _shape_text
    # 会话落盘复用：第一次新建保存，第二次（新进程模拟）复用
    # 同一 chat_session_id 且 parent_message_id 接上，不再建会话
    import tempfile as _tf2
    with _tf2.TemporaryDirectory() as _dstd:
        _dsf = _os2.path.join(_dstd, "session.deepseek.local.json")
        _seen_ds = []
        def _fake_ds(m, u, h, b):
            _seen_ds.append((u, json.loads(b.decode())))
            if u.endswith("/chat_session/create"):
                return 200, json.dumps({"data": {"biz_data": {
                    "chat_session": {"id": "sess-ds2"}}}})
            if u.endswith("/chat/create_pow_challenge"):
                return 200, json.dumps({"data": {"biz_data": {
                    "challenge": _pow_ch}}})
            return 200, ('data: {"v":{"response":{"message_id":9,'
                         '"fragments":[{"type":"RESPONSE",'
                         '"content":"好"}]}}}\n')
        _ds1 = DeepSeekAdapter(
            cookie=test_ck, auth_token="tok-"+"test", enabled=True,
            min_interval_seconds=0, transport=_fake_ds,
            session_file=_dsf)
        assert _ds1.chat_text("第一句") == "好"
        assert _read_deepseek_session_file(_dsf) == \
            {"default": "sess-ds2:9"}
        _ds2 = DeepSeekAdapter(
            cookie=test_ck, auth_token="tok-"+"test", enabled=True,
            min_interval_seconds=0, transport=_fake_ds,
            session_file=_dsf)
        assert _ds2.chat_text("第二句") == "好"
        assert _ds2.reused_session
        _creates = [x for x in _seen_ds
                    if x[0].endswith("/chat_session/create")]
        assert len(_creates) == 1, _seen_ds
        _completions = [x[1] for x in _seen_ds
                        if x[0].endswith("/chat/completion")]
        assert _completions[1]["chat_session_id"] == "sess-ds2"
        assert _completions[1]["parent_message_id"] == 9
        # 已存会话失效（completion 回 404）：清掉新建重试一次
        _state_ds = {"stale": True}
        def _fake_ds_stale(m, u, h, b):
            if u.endswith("/chat_session/create"):
                return 200, json.dumps({"data": {"biz_data": {
                    "chat_session": {"id": "sess-ds3"}}}})
            if u.endswith("/chat/create_pow_challenge"):
                return 200, json.dumps({"data": {"biz_data": {
                    "challenge": _pow_ch}}})
            body = json.loads(b.decode())
            if _state_ds["stale"] and \
                    body["chat_session_id"] == "sess-ds2":
                return 404, '{"code":404,"message":"not found"}'
            return 200, ('data: {"v":{"response":{"message_id":3,'
                         '"fragments":[{"type":"RESPONSE",'
                         '"content":"新会话好"}]}}}\n')
        _ds3 = DeepSeekAdapter(
            cookie=test_ck, auth_token="tok-"+"test", enabled=True,
            min_interval_seconds=0, transport=_fake_ds_stale,
            session_file=_dsf)
        assert _ds3.chat_text("还活着吗") == "新会话好"
        assert _ds3.session_reset
        assert _read_deepseek_session_file(_dsf) == \
            {"default": "sess-ds3:3"}
        # reuse_session=false 不落盘
        assert _deepseek_session_file_for_cfg(
            {"reuse_session": False}) == ""
        assert _deepseek_session_file_for_cfg({}).endswith(
            "session.deepseek.local.json")

    # 千问：默认关 + 建会话→SSE（phase=think 不进正文、parent 链）
    q = QwenAdapter()
    try:
        q.chat_text("hi"); raise AssertionError("千问默认关应报错")
    except ProviderError as e:
        assert e.kind == "not_configured"
    seen6 = []
    def fake6(m, u, h, b):
        seen6.append((m, u, json.loads(b.decode())))
        if u.endswith("/chats/new"):
            return 200, json.dumps({"data": {"id": "chat-q"}})
        return 200, ('data: {"chat_id":"chat-q","response_id":"r1",'
                     '"choices":[{"delta":{"phase":"think",'
                     '"content":"想"}}]}\n'
                     'data: {"choices":[{"delta":{"phase":"answer",'
                     '"content":"好呀～"}}]}\n')
    q = QwenAdapter(cookie=test_ck, enabled=True,
                    min_interval_seconds=0, transport=fake6)
    assert q.chat_text("唱一句") == "好呀～"
    assert "chat_id=chat-q" in seen6[1][1]
    assert seen6[1][2]["messages"][0]["content"] == "唱一句"
    assert seen6[1][2]["version"] == "2.1"
    q.chat_text("然后呢")
    assert len(seen6) == 3 and seen6[2][2]["parent_id"] == "r1"
    seen6.clear()
    q = QwenAdapter(cookie="a=b", enabled=True,
                    min_interval_seconds=0, transport=fake6,
                    body_template={"messages": [{"role": "user",
                                                  "content": "在吗"}],
                                   "biz": "keep"},
                    extra_query={"biz_id": "ai_qwen"},
                    endpoint_path="/api/chat",
                    paste_origin="https://www.qianwen.com",
                    extra_headers={"bx-ua": "SIG", "x-chat-id": "C1"})
    # fake6 非 chats/new 回 SSE；模板模式不建会话、签名头保留
    assert q.chat_text("你好") == "好呀～"
    assert len(seen6) == 1 and "qianwen.com/api/chat" in seen6[0][1]
    assert seen6[0][2]["messages"][0]["content"] == "你好"
    assert seen6[0][2]["biz"] == "keep"
    # 千问三路对照：unsigned 去 bx-*、verbatim 不换文本、
    # intl 强制 chat.qwen.ai 且 Authorization 透传
    _qtpl = {"messages": [{"role": "user", "content": "在吗"}]}
    _qkw = dict(cookie="cna=x; token=TOKQ", enabled=True,
                min_interval_seconds=0, body_template=copy.deepcopy(_qtpl),
                endpoint_path="/api/chat",
                paste_origin="https://www.qianwen.com",
                extra_headers={"bx-ua": "SIG", "bx-umidtoken": "UM",
                               "x-chat-id": "C1"})
    seen6.clear()
    q = QwenAdapter(transport=fake6, qwen_mode="unsigned", **_qkw)
    assert q.chat_text("你好") == "好呀～"
    seen6.clear()
    _qh = []
    def fake6h(m, u, h, b):
        _qh.append((u, dict(h), json.loads(b.decode())))
        return fake6(m, u, h, b)
    q = QwenAdapter(transport=fake6h, qwen_mode="unsigned", **_qkw)
    q.chat_text("你好")
    assert "bx-ua" not in _qh[0][1] and "bx-umidtoken" not in _qh[0][1]
    assert _qh[0][1].get("x-chat-id") == "C1"
    q = QwenAdapter(transport=fake6h, qwen_mode="verbatim", **_qkw)
    q.chat_text("新问题")
    assert _qh[1][2]["messages"][0]["content"] == "在吗", "原样重放不换文本"
    assert _qh[1][1].get("bx-ua") == "SIG"
    seen6.clear(); _qh.clear()
    q = QwenAdapter(transport=fake6h, qwen_mode="intl", **_qkw)
    assert q.chat_text("你好") == "好呀～"
    assert "chat.qwen.ai/api/v2/chats/new" in _qh[0][0]
    assert _qh[0][1].get("Authorization") == "Bearer TOKQ"
    # WAF punish 识别为 risk
    q = QwenAdapter(transport=lambda m, u, h, b: (
        200, '{"rgv587_flag":"sm","url":"https://x/punish"}'),
        qwen_mode="signed", **_qkw)
    try:
        q.chat_text("你好"); raise AssertionError("WAF 应报错")
    except ProviderError as e:
        assert e.kind == "risk" and "WAF" in str(e)
    # 对照诊断：unsigned 先通就停；qianwen cURL不发国际版
    _diag_lines = []
    _res = probe_qwen_diag(
        {"provider": "cookie_web", "site": "qwen", "enabled": True,
         "cookie": "cna=x", "min_interval_seconds": 0,
         "body_template": copy.deepcopy(_qtpl),
         "_paste_origin": "https://www.qianwen.com",
         "_paste_url_path": "/api/chat",
         "extra_headers": {"bx-ua": "SIG"}},
        "你好", transport=fake6, out=_diag_lines.append)
    assert _res[0][0] == "unsigned" and _res[0][1] and len(_res) == 1
    # cmd cURL query 尾巴 ^ 残留剥掉；query/body chat_id 不一致
    # 时以 body 为准对齐（国际版 Bad_Request 的真因）
    _cmdq = parse_paste(
        'curl ^"https://chat.qwen.ai/api/v2/chat/completions'
        '?chat_id=chat-q^" ^\n  -H ^"cookie: cna=x^"')
    assert _cmdq["extra_query"].get("chat_id") == "chat-q", _cmdq
    seen6.clear(); _qh.clear()
    q = QwenAdapter(
        transport=fake6h, qwen_mode="signed",
        cookie="cna=x", enabled=True, min_interval_seconds=0,
        body_template={"chat_id": "chat-q",
                       "messages": [{"role": "user",
                                     "content": "在吗"}]},
        extra_query={"chat_id": "chat-q^"},
        endpoint_path="/api/v2/chat/completions",
        paste_origin="https://chat.qwen.ai",
        extra_headers={"bx-ua": "SIG", "x-chat-id": "chat-q^"})
    assert q.chat_text("你好") == "好呀～"
    assert "chat_id=chat-q" in _qh[0][0] and "%5E" not in _qh[0][0]
    assert _qh[0][2]["chat_id"] == "chat-q"
    assert _qh[0][1].get("x-chat-id") == "chat-q"

    # 一发测试入口：配置校验在发请求前拦下，假 transport 能走通
    for bad_cfg, needle in (
            ({"provider": "openai_compat", "site": "doubao",
              "enabled": True}, "api_key"),
            ({"provider": "cookie_web", "site": "nope"}, "不认识"),
            ({"provider": "cookie_web", "site": "doubao",
              "enabled": False, "cookie": test_ck}, "默认关"),
            ({"provider": "cookie_web", "site": "doubao",
              "enabled": True, "cookie": "YOUR_COOKIE"}, "cookie")):
        try:
            probe_once(bad_cfg, "hi",
                       transport=lambda *a: (_ for _ in ()).throw(
                           AssertionError("校验没过不许发请求")))
            raise AssertionError(f"坏配置应报错：{bad_cfg}")
        except ProviderError as e:
            assert needle in str(e), (needle, e)
    probe_seen = []
    def fake_probe(method, url, headers, body):
        probe_seen.append(url)
        return 200, sse  # 复用上面豆包适配器自测的假 SSE 形状
    out = probe_once(
        {"provider": "cookie_web", "site": "doubao", "enabled": True,
         "cookie": test_ck, "min_interval_seconds": 0, "reuse_session": False},
        "你好", transport=fake_probe)
    assert out == "好呀～" and len(probe_seen) == 1
    # 官方 API 档 probe：provider/site 还是模板默认（cookie_web/
    # doubao）、没 cookie/paste，只填 api_key/base_url/model +
    # enabled 就优先走 OpenAI 兼容，不报 cookie 缺失
    _api_seen = []
    def _fake_api(method, url, headers, body):
        _api_seen.append((method, url, headers,
                          json.loads(body.decode("utf-8"))))
        return 200, json.dumps({"choices": [{"message": {
            "content": "API好呀～"}}]})
    out = probe_once(
        {"provider": "cookie_web", "site": "doubao", "enabled": True,
         "api_key": "test-" + "key-not-real",
         "base_url": "https://open.bigmodel.cn/api/paas/v4",
         "model": "glm-4-flash"},
        "你好", transport=_fake_api)
    assert out == "API好呀～"
    assert _api_seen[0][1] == \
        "https://open.bigmodel.cn/api/paas/v4/chat/completions"
    assert _api_seen[0][3]["model"] == "glm-4-flash"
    assert _api_seen[0][3]["messages"] == [
        {"role": "user", "content": "你好"}]
    assert _api_seen[0][2].get("Authorization", "").startswith("Bearer ")
    # api_key 填了但 base_url/model 缺：报缺项、不回落 cookie 档
    try:
        probe_once({"provider": "cookie_web", "site": "doubao",
                    "enabled": True, "api_key": "test-key"},
                   "hi", transport=_fake_api)
        raise AssertionError("API 缺 base_url/model 应报错")
    except ProviderError as e:
        assert "base_url" in str(e) and "model" in str(e), e
    try:
        load_chat_config("/nonexistent/providers/config.json")
        raise AssertionError("配置不存在应报错")
    except ProviderError as e:
        assert "config.example.json" in str(e)

    # cURL 粘贴解析：curl / URL / 头块 / 裸 cookie / 贴进 cookie 字段
    _ck = "sessionid=abc123; ttwid=xyz"
    _url = ("https://www.doubao.com/chat/completion?aid=497858"
            "&msToken=MT1&a_bogus=AB1&device_id=D1&web_id=W1")
    _curl = ("curl '" + _url + "' \\\n"
             "  -H 'accept: text/event-stream' \\\n"
             "  -H 'cookie: " + _ck + "' \\\n"
             "  --data-raw '{\"x\":1}'")
    got = parse_paste(_curl)
    assert got["cookie"] == _ck and got["site"] == "doubao"
    assert got["extra_query"] == {"aid": "497858", "msToken": "MT1",
                                  "a_bogus": "AB1", "device_id": "D1",
                                  "web_id": "W1"}
    got = parse_paste(_url)
    assert "cookie" not in got and got["extra_query"]["a_bogus"] == "AB1"
    got = parse_paste("Cookie: " + _ck + "\nAuthorization: Bearer tok9")
    assert got["cookie"] == _ck and got["auth_token"] == "tok9"
    assert parse_paste(_ck)["cookie"] == _ck
    assert parse_paste("YOUR_COOKIE") == {"extra_query": {},
                                          "extra_headers": {}}
    _cfg = normalize_chat_config(
        {"provider": "cookie_web", "enabled": True,
         "cookie": _curl, "min_interval_seconds": 0,
         "reuse_session": False})
    assert _cfg["cookie"] == _ck and _cfg["site"] == "doubao"
    assert _cfg["extra_query"]["msToken"] == "MT1"
    probe_seen.clear()
    out = probe_once(_cfg, "你好", transport=fake_probe)
    assert out == "好呀～" and "msToken=MT1" in probe_seen[0]
    assert "a_bogus=AB1" in probe_seen[0]  # 正常路保留原签名参数

    # 填了却报没填的坑：键名大小写、PowerShell/fetch cURL、
    # paste 只贴 URL 时保留单独填的 cookie、填错段诊断
    _ps = ('Invoke-WebRequest -Uri "' + _url + '" -Headers @{\n'
           '"cookie"="' + _ck + '"\n}')
    assert parse_paste(_ps)["cookie"] == _ck
    _fetch = ('fetch("' + _url + '", {"headers": {"cookie": "'
              + _ck + '"}, "method": "POST"})')
    assert parse_paste(_fetch)["cookie"] == _ck
    _cfg = normalize_chat_config(
        {"Provider": "cookie_web", "Site": "doubao",
         "Enabled": "true", "Paste": _url,
         "Cookie": "sessionid=plain1", "min_interval_seconds": 0})
    assert _cfg["cookie"] == "sessionid=plain1" and _cfg["enabled"]
    assert any("没拆出 cookie" in d for d in _cfg["_diag"])
    _cfg = normalize_chat_config(
        {"provider": "cookie_web", "site": "doubao", "enabled": True,
         "paste": _ps, "cookie": "sessionid=plain1"})
    assert _cfg["cookie"] == _ck
    try:
        probe_once({"provider": "cookie_web", "site": "doubao",
                    "enabled": True, "paste": _url},
                   "hi", transport=lambda *a: (200, sse))
        raise AssertionError("只贴 URL 应报没认到 cookie")
    except ProviderError as e:
        assert "没拆出 cookie" in str(e) and "capabilities.chat" in str(e)

    # 豆包新旧响应形状 + 错误 JSON + 脱敏摘要（不联网）
    _d = DoubaoAdapter(cookie=test_ck, enabled=True,
                       min_interval_seconds=0)
    _old = ("data: " + json.dumps({"event_type": 2001, "event_data":
            json.dumps({"message": {"content_type": 2001, "content":
                        json.dumps({"text": "旧形状"})}})}) + "\n")
    assert _d.extract_reply(200, _old)[0] == "旧形状"
    _patch = ("data: " + json.dumps({"patch_op": [{"patch_value": {
        "content_block": [{"content": {"content_v2": json.dumps(
            {"text_block": {"text": "新形状"}})}}]}}]}) + "\n\n")
    assert _d.extract_reply(200, _patch)[0] == "新形状"
    # STREAM_CHUNK 是增量补丁不是快照：多片按序拼接（真机曾只剩
    # 最长一片 [[action:sing]]\ntitle）；content/content_v2 同块
    # 重复表示只拼一份；思考块不进正文
    def _chunk(t, bt=10000, v2=False, parent=""):
        blk = {"block_type": bt, "block_id": "b" + str(bt),
               "parent_id": parent,
               "content": {"text_block": {"text": t}}}
        if v2:
            blk["content_v2"] = json.dumps(
                {"text_block": {"text": t}})
        return ("event: STREAM_CHUNK\ndata: " + json.dumps(
            {"patch_op": [{"patch_value": {
                "content_block": [blk]}}]}) + "\n\n")
    _stream = (_chunk("想一下", bt=10040)
               + _chunk("思考正文", parent="b10040")
               + _chunk("[[action:sing]]\ntitle", v2=True)
               + _chunk(": 夸锐锐\ntempo: 120\n")
               + _chunk("notes:\n锐 E4 1\n[[/action]]"))
    assert _d.extract_reply(200, _stream)[0] == (
        "[[action:sing]]\ntitle: 夸锐锐\ntempo: 120\n"
        "notes:\n锐 E4 1\n[[/action]]")
    # 累计快照式下发：后片以已拼全文为前缀，只补后缀不重复
    _snap_stream = _chunk("你好") + _chunk("你好呀") + _chunk("你好呀～")
    assert _d.extract_reply(200, _snap_stream)[0] == "你好呀～"
    # CHUNK_DELTA 裸增量 {"text": 片段} 按序拼接
    _bare = "".join(
        "event: CHUNK_DELTA\ndata: " + json.dumps({"text": t}) + "\n\n"
        for t in ("好", "呀", "～"))
    assert _d.extract_reply(200, _bare)[0] == "好呀～"
    # STREAM_MSG_NOTIFY 完整消息不与增量重复拼；快照更全时补尾
    _notify = ("event: STREAM_MSG_NOTIFY\ndata: " + json.dumps(
        {"message": {"content_block": [{"block_type": 10000,
         "content": {"text_block": {"text": "好呀～完整版"}}}]}})
        + "\n\n")
    assert _d.extract_reply(200, _chunk("好呀") + _notify)[0] == \
        "好呀～完整版"
    assert _d.extract_reply(
        200, _notify + _chunk("好呀") + _chunk("～完整版"))[0] == \
        "好呀～完整版"
    try:
        _d.extract_reply(200, '{"code":710022002,"message":'
                              '"当前服务访问频繁，请稍后重试"}')
        raise AssertionError("限流应报 risk 带 code")
    except ProviderError as e:
        assert e.kind == "risk" and "710022002" in str(e)
        assert "10 分钟" in str(e)
    try:
        _d.extract_reply(200, '{"code":710022004,"message":'
                              '"rate limited"}')
        raise AssertionError("rate limited 应报 risk 带 code")
    except ProviderError as e:
        assert e.kind == "risk" and "710022004" in str(e)
    _sum = response_summary(
        200, "sessionid=SECRETVALUE123 token=abc "
             "https://x/?msToken=MTSECRET " + "A" * 40,
        secrets=("sessionid=SECRETVALUE123",))
    assert "SECRETVALUE123" not in _sum and "MTSECRET" not in _sum
    assert _sum.startswith("HTTP 200") and len(_sum) < 260
    # cURL 里的 bot_id / User-Agent / query cURL保留
    _curl2 = ('curl "' + _url + '&fp=FP1" ^\n'
              '  -H "user-agent: TestBrowser/1.0" ^\n'
              '  -H "cookie: ' + _ck + '" ^\n'
              '  --data-raw "{\\"client_meta\\":{\\"bot_id\\":'
              '\\"bot123456\\"}}"')
    _got2 = parse_paste(_curl2)
    assert _got2.get("bot_id") == "bot123456", _got2
    assert _got2["extra_headers"].get("User-Agent") == "TestBrowser/1.0"
    assert _got2["extra_query"].get("fp") == "FP1"
    _cfg2 = normalize_chat_config(
        {"provider": "cookie_web", "site": "doubao", "enabled": True,
         "paste": _curl2, "min_interval_seconds": 0, "reuse_session": False})
    assert _cfg2["bot_id"] == "bot123456"
    _seen_ua = []
    def _fake_ua(m, u, h, b):
        _seen_ua.append((h.get("User-Agent"),
                         json.loads(b.decode())["client_meta"]["bot_id"]))
        return 200, sse
    _diag = {}
    assert probe_once(_cfg2, "你好", transport=_fake_ua,
                      diag_out=_diag) == "好呀～"
    assert _seen_ua == [("TestBrowser/1.0", "bot123456")]
    assert _diag["status"] == 200 and "HTTP 200" in _diag["summary"]
    assert test_ck not in _diag["summary"]
    # Chrome Copy as cURL (cmd)：请求体是 ^" 转义，bot_id 要认到
    _curl_cmd = ('curl "' + _url + '" ^\n'
                 '  -H "cookie: ' + _ck + '" ^\n'
                 '  --data-raw "^{^"client_meta^":{^"bot_id^":'
                 '^"7330000000000000001^"^}}"')
    assert parse_paste(_curl_cmd).get("bot_id") == \
        "7330000000000000001", parse_paste(_curl_cmd)
    # 真机 cmd 形状：URL/头/body 全 ^" 包裹，body 字符串里有空格、
    # ext 是内层转义 JSON 串，body 模板要认到
    _curl_cmd2 = (
        'curl ^"https://www.doubao.com/chat/completion?aid=497858'
        '^&device_id=123456^" ^\n'
        '  -H ^"accept: text/event-stream^" ^\n'
        '  -H ^"cookie: ' + _ck + '^" ^\n'
        '  --data-raw ^"^{^"client_meta^":{^"bot_id^":'
        '^"7330000000000000001^",^"conversation_id^":'
        '^"1234567890123456789012^"},^"messages^":[{^"content_block^":'
        '[{^"block_type^":10000,^"content^":{^"text_block^":'
        '{^"text^":^"hello world 你好^"}}}]}],^"option^":'
        '{^"need_create_conversation^":false},^"ext^":'
        '^"^{^\\^"a^\\^":^\\^"b c^\\^"}^"}^"')
    _got_cmd2 = parse_paste(_curl_cmd2)
    assert _got_cmd2.get("bot_id") == "7330000000000000001", _got_cmd2
    assert _got_cmd2.get("body_template", {}).get(
        "client_meta", {}).get("bot_id") == \
        "7330000000000000001", _got_cmd2.get("body_template")
    assert _got_cmd2["body_template"]["messages"][0][
        "content_block"][0]["content"]["text_block"]["text"] == \
        "hello world 你好"
    # Chrome cmd 真机形状（2026-12-25 实测）：内层引号 ^\^"、
    # { } , [ ] 带 ^，ext 是内层转义 JSON 串
    _curl_cmd3 = (
        'curl ^"https://www.doubao.com/chat/completion?aid=497858'
        '^&device_id=123^" ^\n'
        '  -H ^"cookie: ' + _ck + '^" ^\n'
        r'  --data-raw ^"^{^\^"client_meta^\^":'
        r'^{^\^"local_conversation_id^\^":^\^"local_1431^\^"'
        r'^,^\^"bot_id^\^":^\^"7330000000000000001^\^"'
        r'^,^\^"conversation_id^\^":'
        r'^\^"1234567890123456789012^\^"^}'
        r'^,^\^"messages^\^":^[{^\^"content_block^\^":'
        r'^[{^\^"block_type^\^":10000^,^\^"content^\^":'
        r'^{^\^"text_block^\^":^{^\^"text^\^":'
        r'^\^"hello world^\^"^}^}^}^]^}^]'
        r'^,^\^"option^\^":^{^\^"need_create_conversation^\^"'
        r':false^}'
        r'^,^\^"ext^\^":^\^"^{^\^\^"a^\^\^":'
        r'^\^\^"b c^\^\^"}^\^"^}^"')
    _got_cmd3 = parse_paste(_curl_cmd3)
    assert _got_cmd3.get("body_template", {}).get(
        "client_meta", {}).get("bot_id") == \
        "7330000000000000001", _got_cmd3.get("body_template")
    assert _got_cmd3["body_template"]["messages"][0][
        "content_block"][0]["content"]["text_block"]["text"] == \
        "hello world"
    assert _got_cmd3["body_template"]["ext"] == '{"a":"b c"}'
    # 最外层解析失败、只认到内层 option 时拼回完整模板
    _broken = ('curl https://www.doubao.com/chat/completion '
               "-H 'cookie: " + _ck + "' --data-raw '"
               '{"client_meta":{"local_conversation_id":"local_1",'
               '"bot_id":"7330000000000000001",'
               '"conversation_id":"1234567890123456789012"},'
               '"messages":[{"local_message_id":"local_1",'
               '"content_block":[{"block_type":10000,"content":'
               '{"text_block":{"text":"hi"}}}]}],'
               '"option":{"need_create_conversation":false,'
               '"unique_key":"u1","create_time_ms":1,'
               '"scene_type":0,"start_seq":0},'
               '"ext":"{\\"a\\":1}",BROKEN}' + "'")
    _got_broken = parse_paste(_broken).get("body_template") or {}
    assert _got_broken.get("client_meta", {}).get("bot_id") == \
        "7330000000000000001", _got_broken
    assert _got_broken["messages"][0]["content_block"][0][
        "content"]["text_block"]["text"] == "hi"
    assert _got_broken["option"]["need_create_conversation"] is False
    assert _got_broken["ext"] == '{"a":1}'
    # ext 前有同名内层键挡路：逐个匹配试，顶层真 ext 不能漏
    _broken2 = _broken.replace(
        '"need_create_conversation":false,',
        '"need_create_conversation":false,"ext":123,')
    _got_broken2 = parse_paste(_broken2).get("body_template") or {}
    assert _got_broken2.get("ext") == '{"a":1}', _got_broken2
    # cURL没 bot_id：不塞扩展 bot 假装，来源报缺失并提示重复制
    _cfg3 = normalize_chat_config(
        {"provider": "cookie_web", "site": "doubao", "enabled": True,
         "cookie": _ck})
    assert not _cfg3.get("bot_id")
    assert _cfg3.get("_bot_id_default")
    assert _cfg3.get("_bot_id_source") == "缺失"
    assert any("没认到 bot_id" in _d and "completion" in _d
               for _d in _cfg3["_diag"]), _cfg3["_diag"]
    assert _cfg2.get("_bot_id_source") == "cURL"
    # 旧配置留扩展 bot、cURL带真 bot_id：cURL覆盖，不被挡住
    _cfg3b = normalize_chat_config(
        {"provider": "cookie_web", "site": "doubao", "enabled": True,
         "bot_id": DOUBAO_EXTENSION_BOT_ID, "paste": _curl2})
    assert _cfg3b["bot_id"] == "bot123456", _cfg3b.get("bot_id")
    assert _cfg3b.get("_bot_id_source") == "cURL"
    # 配置单独填 bot_id：来源报配置
    _cfg3c = normalize_chat_config(
        {"provider": "cookie_web", "site": "doubao", "enabled": True,
         "cookie": _ck, "bot_id": "bot654321"})
    assert _cfg3c.get("_bot_id_source") == "配置"
    # cURL本身是扩展 bot 请求：按缺失处理并提示复制主聊天
    _cfg3d = normalize_chat_config(
        {"provider": "cookie_web", "site": "doubao", "enabled": True,
         "paste": _curl2.replace("bot123456",
                                 DOUBAO_EXTENSION_BOT_ID)})
    assert _cfg3d.get("bot_id") == DOUBAO_EXTENSION_BOT_ID
    assert _cfg3d.get("_bot_id_source") == "cURL"
    # curl cURL同时抽会话种子 conversation_id/last_section_id
    _curl_seed = ('curl "' + _url + '" ^\n'
                  '  -H "cookie: ' + _ck + '" ^\n'
                  '  --data-raw "{\\"client_meta\\":{'
                  '\\"bot_id\\":\\"bot123456\\",'
                  '\\"conversation_id\\":'
                  '\\"12345678901234567\\",'
                  '\\"last_section_id\\":'
                  '\\"98765432109876543\\"}}"')
    _got_seed = parse_paste(_curl_seed)
    assert _got_seed.get("bot_id") == "bot123456", _got_seed
    assert _got_seed.get("conversation_id") == \
        "12345678901234567", _got_seed
    assert _got_seed.get("section_id") == \
        "98765432109876543", _got_seed
    _cfg_seed = normalize_chat_config(
        {"provider": "cookie_web", "site": "doubao",
         "enabled": True, "paste": _curl_seed})
    assert _cfg_seed["conversation_id"] == "12345678901234567"
    assert _cfg_seed["section_id"] == "98765432109876543"
    assert DoubaoAdapter(cookie=_ck, enabled=True).bot_id == \
        ""
    _pl = json.loads(DoubaoAdapter(cookie=_ck, enabled=True).build_request("hi")[3])
    assert _pl["client_meta"]["bot_id"] == ""
    assert _pl["option"]["need_create_conversation"] is True
    assert "ext" not in _pl
    _pl2 = json.loads(DoubaoAdapter(cookie=_ck, enabled=True).build_request("hi", session_id="12345678901234567|98765432109876543")[3])
    assert _pl2["client_meta"]["local_conversation_id"].startswith("local_")
    assert _pl2["client_meta"]["conversation_id"] == "12345678901234567"
    assert _pl2["client_meta"]["last_section_id"] == "98765432109876543"
    assert _pl2["option"]["need_create_conversation"] is False

    # body 模板各cURL格式：bash 单引号/cmd/fetch/PowerShell/-d
    _body = ('{"client_meta":{"bot_id":"123","conversation_id":"456"},'
             '"messages":[{"content":"hi"}]}')
    for _paste in (
            "curl 'https://x/chat/completion' -H 'cookie: " + _ck +
            "' --data-raw '" + _body + "'",
            "curl https://x/chat/completion -H 'cookie: " + _ck +
            "' -d '" + _body + "'",
            "curl https://x/chat/completion -H 'cookie: " + _ck +
            "' --data-binary='" + _body + "'",
            'fetch("https://x/chat/completion", {"headers":'
            '{"cookie":"' + _ck + '"},"body":"' +
            _body.replace('"', '\\"') + '","method":"POST"})',
            "fetch('https://x/chat/completion',{body:"
            "JSON.stringify(" + _body + ")})",
            'Invoke-WebRequest -Uri "https://x/chat/completion" '
            '-Body "{`"client_meta`":{`"bot_id`":`"123`"},'
            '`"messages`":[{`"content`":`"hi`"}]}"'):
        _tpl = parse_paste(_paste).get("body_template") or {}
        assert _tpl.get("client_meta", {}).get("bot_id") == "123", _paste
        assert _tpl.get("messages"), _paste
    # --probe-file：多行 prompt 从文件读（BOM/空/不存在都处理）
    import os as _os, tempfile as _tf
    with _tf.TemporaryDirectory() as _td:
        _pf = _os.path.join(_td, "prompt.txt")
        with open(_pf, "wb") as _f:
            _f.write("﻿第一行\n[[action:sing]]\nnotes:\n锐 E4 1".encode("utf-8"))
        assert read_probe_prompt(_pf) == "第一行\n[[action:sing]]\nnotes:\n锐 E4 1"
        with open(_pf, "w", encoding="utf-8") as _f:
            _f.write("  \n")
        for _bad in (_pf, _os.path.join(_td, "nope.txt")):
            try:
                read_probe_prompt(_bad)
                raise AssertionError("空/不存在的 prompt 文件应报错")
            except ProviderError as e:
                assert e.kind == "not_configured"

    print("cookie_web selftest OK：默认关/没填 cookie 拦截、假 transport 全链路、"
          "会话复用、风控/过期停下、本地摘要重置、一发测试入口校验、cURL 粘贴解析"
          "（未联网、未登录任何站）")
    return 0


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    if "--probe-qwen-diag" in sys.argv or \
            "--probe-yuanbao-diag" in sys.argv or \
            "--probe-doubao-diag" in sys.argv or \
            "--probe" in sys.argv or any(
            a in ("--paste",) or a == "--probe-file" or a.startswith("--probe-file=")
            or a == "--prompt-file" or a.startswith("--prompt-file=")
            for a in sys.argv):
        # 一发真测（使用者本地填好 cookie 后自己跑，只发一条）：
        #   python3 providers/cookie_web.py --probe "你好"
        #   python3 providers/cookie_web.py --probe-file providers/prompt.txt
        # 多行催眠词存文件用 --probe-file，别往 Windows 命令行
        # 多行粘贴（会被拆成一条条命令）。
        # 默认读本文件同目录 config.json；回复打到 stdout，
        # cookie 不回显；失败退出码 1 并说明停在哪一步。
        import os
        args = sys.argv[1:]
        cfg_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "config.json")
        prompt_parts = []
        paste_file = ""
        probe_file = ""
        qwen_diag = "--probe-qwen-diag" in args
        yuanbao_diag = "--probe-yuanbao-diag" in args
        doubao_diag = "--probe-doubao-diag" in args
        i = 0
        while i < len(args):
            if args[i] in ("--probe", "--probe-qwen-diag",
                           "--probe-yuanbao-diag",
                           "--probe-doubao-diag"):
                i += 1
            elif args[i] in ("--probe-file", "--prompt-file"):
                if i + 1 >= len(args):
                    print("没测成（not_configured）：--probe-file 后面"
                          "要跟 prompt 文件路径，例如 "
                          "--probe-file providers/prompt.txt",
                          file=sys.stderr, flush=True)
                    sys.exit(1)
                probe_file = args[i + 1]
                i += 2
            elif args[i].startswith(("--probe-file=", "--prompt-file=")):
                probe_file = args[i].split("=", 1)[1]
                i += 1
            elif args[i] == "--config" and i + 1 < len(args):
                cfg_path = args[i + 1]
                i += 2
            elif args[i] in ("--paste", "--paste-file") and i + 1 < len(args):
                paste_file = args[i + 1]
                i += 2
            else:
                prompt_parts.append(args[i])
                i += 1
        for _stream in (sys.stdout, sys.stderr):
            try:
                _stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
        print(f"probe：读配置 {cfg_path} …", file=sys.stderr, flush=True)
        try:
            _prompt = _prompt_desc = ""
            if probe_file:
                _prompt = read_probe_prompt(probe_file)
                _prompt_desc = (f"prompt 文件 {probe_file}"
                                f"（{len(_prompt)} 字/"
                                f"{_prompt.count(chr(10)) + 1} 行）")
            _cfg = load_chat_config(cfg_path)
            if paste_file:
                with open(paste_file, encoding="utf-8") as _f:
                    _cfg = normalize_chat_config(
                        dict(_cfg, paste=_f.read()))
            if not probe_file:
                _prompt = " ".join(prompt_parts).strip() or "你好"
                _prompt_desc = f"「{_prompt}」"
            _eq = ",".join(signature_param_names(_cfg))
            _kimi_sess_file = _kimi_session_file_for_cfg(_cfg) \
                if _cfg.get("site") == "kimi" else ""
            _ds_sess_file = _deepseek_session_file_for_cfg(_cfg) \
                if _cfg.get("site") == "deepseek" else ""
            _ds_sess_desc = (
                "每次新建（reuse_session=false）"
                if not _ds_sess_file else
                "复用已存会话" if _read_deepseek_session_file(
                    _ds_sess_file).get("default") else
                "新建后保存复用")
            _db_sess_file = _doubao_session_file_for_cfg(_cfg) \
                if _cfg.get("site") == "doubao" else ""
            _db_saved = _read_doubao_session_file(
                _db_sess_file).get("default", "") \
                if _db_sess_file else ""
            _db_seed_cid = str(
                _cfg.get("conversation_id") or "")
            # 与 chat_text 实际选择一致：同一会话已存优先
            # （section 更新），不同会话种子优先
            # 与 chat_text 一致：同会话已存优先、不同会话
            # 种子优先（换账号不串号）；有cURL模板但没种子
            # cid（新会话cURL）不用已存，防旧账号会话注入
            _db_mode = str(_cfg.get("doubao_mode") or "").lower()
            _db_sess_desc = (
                "每次新建（legacy显式实验）"
                if _db_mode in ("legacy", "fresh") else
                "cURL模板text_only单发"
                if _db_mode in ("", "template") else
                "每次新建（reuse_session=false）"
                if not _db_sess_file else
                "复用已存会话" if _db_saved and _db_seed_cid
                and _db_saved.split("|")[0] == _db_seed_cid else
                "复用cURL种子会话" if _db_seed_cid else
                "复用已存会话" if _db_saved
                and not _cfg.get("body_template") else
                "新建后保存复用")
            _kimi_sess_desc = (
                "每次新建（reuse_session=false）"
                if not _kimi_sess_file else
                "复用cURL会话" if _cfg.get("chat_id") else
                "复用已存会话" if _read_kimi_session_file(
                    _kimi_sess_file).get("default") else
                "新建后保存复用")
            _id_desc = (
                "auth=" + ("认到了" if (_cfg.get("auth_token")
                                        or "kimi-auth=" in str(
                                            _cfg.get("cookie") or ""))
                           else "没认到（会 401）")
                + "，refresh=" + ("认到了" if (
                    _cfg.get("refresh_token") or _read_kimi_token_file(
                        _kimi_token_file_for_cfg(_cfg)).get(
                            "refresh_token")) else "没认到")
                + f"，session={_kimi_sess_desc}"
                if _cfg.get("site") == "kimi" else
                f"agent_id={'认到了' if _cfg.get('agent_id') else '用默认'}，"
                f"conversation={'复用cURL会话' if _cfg.get('conversation_id') else '新建'}，"
                f"model={_cfg.get('model') or '默认'}"
                if _cfg.get("site") == "yuanbao" else
                "auth=" + ("认到了" if _cfg.get("auth_token")
                           else "没认到（会 401，重新复制 completion cURL）")
                + "，pow=本地求解（约十几秒）"
                + f"，session={_ds_sess_desc}"
                if _cfg.get("site") == "deepseek" else
                "bot_id=" + (
                    "认到了（" + str(_cfg.get("_bot_id_source")
                                     or "配置") + "）"
                    if _cfg.get("bot_id")
                    else "缺失（需重新复制主聊天 completion cURL）")
                + (f"，session={_db_sess_desc}"
                   if _cfg.get("site") == "doubao" else ""))
            _api_mode = _api_probe_cfg(_cfg) is not None and \
                not (qwen_diag or yuanbao_diag or doubao_diag)
            if _api_mode:
                # api_key 已填就优先官方 API 档，provider/site
                # 还是模板默认也不用改；key 不回显
                print(f"probe：官方 API 档（OpenAI 兼容，api_key "
                      f"优先），enabled="
                      f"{'开' if _cfg.get('enabled') else '关'}，"
                      f"base_url={_cfg.get('base_url') or '没填'}，"
                      f"model={_cfg.get('model') or '没填'}，"
                      f"发一条{_prompt_desc}…",
                      file=sys.stderr, flush=True)
            else:
                print(f"probe：site={_cfg.get('site') or '（按粘贴识别）'}，"
                      f"enabled={'开' if _cfg.get('enabled') else '关'}，"
                      f"cookie={'认到了' if _cfg.get('cookie') else '没认到'}，"
                      f"{_id_desc}，"
                      f"签名参数={_eq or '无'}，发一条{_prompt_desc}…",
                      file=sys.stderr, flush=True)
                for _d in _cfg.get("_diag") or []:
                    print(f"probe：注意：{_d}",
                          file=sys.stderr, flush=True)
            _diag = {}
            if doubao_diag:
                _res = probe_doubao_diag(
                    _cfg, _prompt,
                    out=lambda _l: print(f"probe：{_l}",
                                         file=sys.stderr, flush=True))
                sys.exit(0 if any(ok and m in ("uk_only",
                                               "text_only",
                                               "keep_all")
                                  for m, ok, _ in _res) else 1)
            if yuanbao_diag:
                # 元宝模板法三路对照：去签名/带签名模板/原样重放
                _res = probe_yuanbao_diag(
                    _cfg, _prompt,
                    out=lambda _l: print(f"probe：{_l}",
                                         file=sys.stderr, flush=True))
                sys.exit(0 if any(ok and m != "verbatim"
                                  for m, ok, _ in _res) else 1)
            if qwen_diag:
                # 千问 WAF 对照：去签名/带签名/原样重放/国际版
                _res = probe_qwen_diag(
                    _cfg, _prompt,
                    out=lambda _l: print(f"probe：{_l}",
                                         file=sys.stderr, flush=True))
                sys.exit(0 if any(ok and m != "verbatim"
                                  for m, ok, _ in _res) else 1)
            try:
                reply = probe_once(_cfg, _prompt, diag_out=_diag)
            finally:
                if _diag.get("summary"):
                    print(f"probe：{_diag['summary']}",
                          file=sys.stderr, flush=True)
                if _diag.get("refreshed"):
                    print("probe：注意：access token 已过期，"
                          "已用 refresh_token 自动刷新并重试成功，"
                          "新 token 对已存 kimi_token.local.json",
                          file=sys.stderr, flush=True)
                if _diag.get("token_save_error"):
                    print("probe：注意：新 token 对没存下来"
                          f"（{_diag['token_save_error']}），"
                          "下次过期还要重新复制",
                          file=sys.stderr, flush=True)
                if _diag.get("session_reset"):
                    print("probe：注意：种子/已存会话续聊失败，"
                          "已降级新建会话回复成功"
                          "",
                          file=sys.stderr, flush=True)
                if _diag.get("session_reset_failed"):
                    print("probe：注意：种子/已存会话续聊失败，"
                          "降级新建也失败了，没重试成功；"
                          "签名 a_bogus 可能绑定请求体/已过期，"
                          "重新复制 completion cURL覆盖 "
                          "paste.txt 后立刻跑",
                          file=sys.stderr, flush=True)
                for _shape_line in _diag.get("shape") or []:
                    print(f"probe：形状 {_shape_line}",
                          file=sys.stderr, flush=True)
                if _diag.get("session_saved"):
                    print("probe：注意：会话已落盘，下一跑"
                          "启动行应显示 session=复用已存会话",
                          file=sys.stderr, flush=True)
                if _diag.get("session_save_error"):
                    print("probe：注意：会话 id 没存下来"
                          f"（{_diag['session_save_error']}），"
                          "下次还会新建一个会话",
                          file=sys.stderr, flush=True)
        except ProviderError as e:
            print(f"没测成（{e.kind}）：{e}", file=sys.stderr, flush=True)
            sys.exit(1)
        except Exception as e:  # 不许静默退出，什么错都打出来
            print(f"没测成（{type(e).__name__}）：{e}",
                  file=sys.stderr, flush=True)
            sys.exit(1)
        print(f"probe：回复 {len((reply or '').strip())} 字",
              file=sys.stderr, flush=True)
        if reply and reply.strip():
            print(reply, flush=True)
        else:
            print("测通了但回复是空的（接口返回了空内容，"
                  "多半签名参数过期，重新复制一cURL再试）", flush=True)
        sys.exit(0)
    print(__doc__)
