#!/usr/bin/env python3
"""大脑切换 + 凭证管理（专属菜单逻辑，2026-12-26）。

文件结构（providers/ 下，全部不进仓，.gitignore 挡）：
  paste.<site>.txt        一站一份cURL（豆包 paste.doubao.txt）
  paste.<site>.2.txt      备用份，菜单显示「cookie · 豆包2」，.3 豆包3
  session.<site>.local.json / state.<site>.local.json
  paste.txt               旧兜底，读到会提示改名
扫描 paste.*.txt 自动生成菜单项，新放一份多一项、删掉少一项。

口径：
- 菜单只在主人私信显示；群里指令生效不显示菜单、结果私信确认，
  别人发安静吞掉（认账号不认昵称，身份由调用方 ctx 给）。
- 群里 /大脑 只回五站状态表，/大脑帮助 回取 cookie/API 帮助（无凭证）。
- 切换写回 config.json（模式/site/paste 文件名），写失败不切换。
- 上传走私信 txt：cURL 含 cookie，凭证会经聊天服务器，默认关，
  config 里 upload_enabled 打开才可用，仅主人私信。
纯本地逻辑，不联网；probe 由调用方注入。
"""
import json
import os
import re
import time

SITES = {  # site -> (显示名, 状态, 说明)
    "doubao": ("豆包", "实验不稳定", "新鲜 cURL单发曾通、多轮未解"),
    "deepseek": ("DeepSeek（大肥鱼）", "已验证通过", "大肥鱼也能当大脑了"),
    "kimi": ("Kimi", "已验证通过", "会话复用、refresh 自动续命"),
    "qwen": ("千问", "实验不可用", "WAF/captcha 拦死"),
    "yuanbao": ("元宝", "实验不可用", "QIMEI 签名绑指纹"),
}
SITE_ORDER = ["deepseek", "kimi", "doubao", "qwen", "yuanbao"]
ALIASES = {"豆包": "doubao", "大肥鱼": "deepseek", "深度求索": "deepseek", "千问": "qwen",
           "元宝": "yuanbao", "智能体": "agent", "纯本地": "local",
           "智谱": "api", "api": "api", "agent": "agent", "local": "local"}
_PASTE_RE = re.compile(r"^paste\.([a-z]+)(?:\.(\d+))?\.txt$")
_API_RE = re.compile(r"^api\.([a-z0-9_-]+)(?:\.(\d+))?\.txt$")
API_NAMES = {"zhipu": "智谱", "deepseek": "DeepSeek（大肥鱼）", "kimi": "Kimi",
             "moonshot": "Moonshot", "qwen": "千问", "doubao": "豆包",
             "openai": "OpenAI", "yuanbao": "元宝"}
_HOST_SITE = (("doubao.com", "doubao"), ("yuanbao.tencent.com", "yuanbao"),
              ("kimi.com", "kimi"), ("moonshot.cn", "kimi"),
              ("deepseek.com", "deepseek"), ("qwen.ai", "qwen"),
              ("qianwen.com", "qwen"))
PENDING_TTL = 600
MAX_PASTE_BYTES = 2 * 1024 * 1024


def detect_site(text):
    """从cURL认站点（只认域名/token 形状，不回显内容）。"""
    low = (text or "").lower()
    for host, site in _HOST_SITE:
        if host in low:
            return site
    if "refresh_token" in low and "access_token" in low:
        return "kimi"  # Kimi 控制台 token 对
    return ""


def paste_filename(site, index=1):
    return f"paste.{site}.txt" if index <= 1 else f"paste.{site}.{index}.txt"


def scan_pastes(providers_dir):
    """扫描 paste.*.txt -> [{site,index,filename,label,mtime}]。"""
    out = []
    try:
        names = os.listdir(providers_dir)
    except OSError:
        return out
    for name in names:
        m = _PASTE_RE.match(name)
        if not m or m.group(1) not in SITES:
            continue
        site, index = m.group(1), int(m.group(2) or 1)
        label = SITES[site][0] + (str(index) if index > 1 else "")
        try:
            mtime = os.path.getmtime(os.path.join(providers_dir, name))
        except OSError:
            mtime = 0
        out.append({"site": site, "index": index, "filename": name,
                    "label": label, "mtime": mtime})
    out.sort(key=lambda p: (SITE_ORDER.index(p["site"]), p["index"]))
    return out


def api_filename(name, index=1):
    return f"api.{name}.txt" if index <= 1 else f"api.{name}.{index}.txt"


# 已知平台预设: 只发 key(或 key+model)自动补 base_url/model, 回复明说
API_PRESETS = {
    "zhipu": {"base_url": "https://open.bigmodel.cn/api/paas/v4",
              "model": "glm-4-flash"},
    "deepseek": {"base_url": "https://api.deepseek.com",
                 "model": "deepseek-chat"},
    "kimi": {"base_url": "https://api.moonshot.cn/v1",
             "model": "moonshot-v1-8k"},
    "moonshot": {"base_url": "https://api.moonshot.cn/v1",
                 "model": "moonshot-v1-8k"},
    "qwen": {"base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
             "model": "qwen-turbo"},
    "openai": {"base_url": "https://api.openai.com/v1",
               "model": "gpt-4o-mini"},
    # 豆包方舟 model 是接入点 id, 不能猜, 只补 base_url 后追问 model
    "doubao": {"base_url": "https://ark.cn-beijing.volces.com/api/v3"},
}
API_FIELDS = ("api_key", "base_url", "model")


class MissingApiFields(ValueError):
    def __init__(self, partial, missing):
        super().__init__("缺 " + "/".join(missing))
        self.partial, self.missing = partial, missing


def parse_api_partial(text):
    """任意顺序解析三项(JSON/key=value/key: value/裸 key 一行)。
    只返回认出的项, 不校验齐全, 不回显 key。"""
    text = (text or "").strip()
    data = {}
    if text.startswith("{"):
        try:
            obj = json.loads(text)
        except Exception:
            raise ValueError("API 内容 JSON 解析不了，没存。")
        if isinstance(obj, dict):
            data = {k: str(obj.get(k) or "").strip()
                    for k in API_FIELDS if str(obj.get(k) or "").strip()}
        return data
    for line in text.splitlines():
        line = line.strip().strip(",")
        if not line or line.startswith("#"):
            continue
        m = re.match(r"^(api_key|base_url|model)\s*[=:]\s*(.+)$", line, re.I)
        if m:
            data[m.group(1).lower()] = m.group(2).strip().strip('"').strip("'")
        elif "=" not in line and ":" not in line and " " not in line \
                and len(line) >= 8 and "api_key" not in data:
            data["api_key"] = line.strip('"').strip("'")  # 裸 key
    return data


def parse_api_text(text, name=None, partial=None):
    """三项任意顺序; 已知平台自动补全; 缺项抛 MissingApiFields 追问。
    返回 (data, filled) filled=自动补的字段名。"""
    data = dict(partial or {})
    data.update(parse_api_partial(text))
    filled = []
    preset = API_PRESETS.get(name or "", {})
    for k, v in preset.items():
        if not data.get(k):
            data[k] = v
            filled.append(k)
    missing = [k for k in API_FIELDS if not data.get(k)]
    if missing:
        raise MissingApiFields(data, missing)
    if not data["base_url"].startswith(("http://", "https://")):
        raise ValueError("API base_url 不像网址，没存。")
    return data, filled


def scan_apis(providers_dir):
    """扫描 api.*.txt -> [{name,index,filename,label,model,has_key,mtime}]
    状态只带模型名与 key 有无，绝不带 key 本身。"""
    out = []
    try:
        names = os.listdir(providers_dir)
    except OSError:
        return out
    for name in names:
        m = _API_RE.match(name)
        if not m:
            continue
        api_name, index = m.group(1), int(m.group(2) or 1)
        label = API_NAMES.get(api_name, api_name) + (str(index) if index > 1 else "")
        model, has_key = "", False
        try:
            with open(os.path.join(providers_dir, name),
                      encoding="utf-8", errors="ignore") as f:
                parsed = parse_api_text(f.read(100000))[0]
            model, has_key = parsed["model"], bool(parsed["api_key"])
        except Exception:
            pass
        try:
            mtime = os.path.getmtime(os.path.join(providers_dir, name))
        except OSError:
            mtime = 0
        out.append({"name": api_name, "index": index, "filename": name,
                    "label": label, "model": model, "has_key": has_key,
                    "mtime": mtime})
    out.sort(key=lambda a: (a["name"] != "zhipu", a["name"], a["index"]))
    return out


def resolve_paste_path(providers_dir, site, explicit="", selected=""):
    """优先级：--paste 显式 > config 选中的 paste 文件 > paste.<site>.txt
    > 旧 paste.txt 兜底。返回 (path, 来源说明)。"""
    if explicit:
        p = explicit if os.path.isabs(explicit) else os.path.join(
            providers_dir, explicit)
        return p, "显式指定"
    if selected:
        p = os.path.join(providers_dir, os.path.basename(selected))
        if os.path.exists(p):
            return p, "config 选中"
    p = os.path.join(providers_dir, paste_filename(site))
    if os.path.exists(p):
        return p, "按站点"
    legacy = os.path.join(providers_dir, "paste.txt")
    if os.path.exists(legacy):
        return legacy, "旧 paste.txt 兜底（建议改名为 paste.%s.txt）" % site
    return p, "按站点（文件不存在）"


def check_paste_site(filename, text):
    """防串站：文件名站点与cURL 认出的站点不一致报错。"""
    m = _PASTE_RE.match(os.path.basename(filename or ""))
    if not m:
        return ""
    want, got = m.group(1), detect_site(text)
    if got and got != want:
        return (f"{os.path.basename(filename)} 里装的是 "
                f"{SITES[got][0]} 的 cURL，不是 {SITES[want][0]} 的，"
                "已拒收防串站。")
    return ""


def load_config(config_path):
    try:
        with open(config_path, encoding="utf-8-sig") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _chat(cfg):
    return ((cfg.get("capabilities") or {}).get("chat") or {})


def current_brain(cfg):
    """当前大脑：agent / api / cookie:<site>[:index] / local。"""
    if cfg.get("brain"):
        return str(cfg["brain"])
    mode = str(cfg.get("brain_mode") or _chat(cfg).get("brain_mode")
               or "").lower()
    if mode == "api":
        m = _API_RE.match(os.path.basename(_chat(cfg).get("api_file") or ""))
        if m:
            idx = int(m.group(2) or 1)
            return f"api:{m.group(1)}" + (f":{idx}" if idx > 1 else "")
        return "api"
    if mode in ("agent", "local"):
        return mode
    if mode in ("semi_cookie", "cookie"):
        site = _chat(cfg).get("site") or "doubao"
        idx = _paste_index(_chat(cfg).get("paste_file") or "")
        return f"cookie:{site}" + (f":{idx}" if idx > 1 else "")
    # 旧配置推断：api_key 填了走 API，enabled+site 走 cookie，否则智能体
    chat = _chat(cfg)
    if str(chat.get("api_key") or "").strip():
        return "api"
    if chat.get("enabled") and chat.get("site"):
        return f"cookie:{chat['site']}"
    return "agent"


def _paste_index(filename):
    m = _PASTE_RE.match(os.path.basename(filename or ""))
    return int(m.group(2) or 1) if m else 1


# ---- config 状态化：只装状态不装凭证（2026-12-26）----
# config.json 只存 brain/auto_switch/fallback_order/upload_enabled/
# display；凭证拆到 paste.<site>.txt / api.<name>.txt。旧 config 的
# api_key 三项自动迁移成 api.zhipu.txt，brain_mode/site/paste_file
# 转成 brain key。fallback_order 扫描新文件自动追加同类末尾、
# 文件删了清理残留、已排顺序不动。
_CRED_KEYS = ("api_key", "base_url", "model", "cookie", "paste")


def _scanned_keys(providers_dir):
    keys = ["agent"]
    apis = scan_apis(providers_dir)
    if apis:
        keys += [f"api:{a['name']}" + (f":{a['index']}" if a["index"] > 1
                                       else "") for a in apis]
    else:
        keys.append("api")
    keys += [f"cookie:{p['site']}" + (f":{p['index']}" if p["index"] > 1
                                       else "")
             for p in scan_pastes(providers_dir)]
    keys.append("local")
    return keys


def _kind_of(key):
    return key.split(":")[0] if ":" in key else key


def sync_fallback_order(order, providers_dir):
    """已排顺序不动；残留引用清理；新扫描项追加同类末尾。"""
    scanned = _scanned_keys(providers_dir)
    out = []
    for key in order or []:
        key = str(key)
        if key == "api" and "api" not in scanned:
            key = next((k for k in scanned if k.startswith("api:")), key)
        if key in scanned and key not in out:
            out.append(key)
    for key in scanned:
        if key in out:
            continue
        kind = _kind_of(key)
        pos = max([i for i, k in enumerate(out)
                   if _kind_of(k) == kind], default=-1)
        if pos >= 0:
            out.insert(pos + 1, key)
        elif key == "local":
            out.append(key)
        else:
            out.insert(len(out) - 1 if out and out[-1] == "local"
                       else len(out), key)
    return out


def _migrate_api_file(providers_dir, chat):
    """旧 config api_key 三项 -> api.zhipu.txt（已有不同内容用 .2/.3）。"""
    trio = {k: str(chat.get(k) or "").strip()
            for k in ("api_key", "base_url", "model")}
    if not trio["api_key"] or trio["api_key"].startswith("YOUR"):
        return ""
    trio["base_url"] = trio["base_url"] or \
        "https://open.bigmodel.cn/api/paas/v4"
    trio["model"] = trio["model"] or "glm-4-flash"
    body = "".join(f"{k}={trio[k]}\n"
                   for k in ("api_key", "base_url", "model"))
    os.makedirs(providers_dir, exist_ok=True)
    for index in range(1, 10):
        path = os.path.join(providers_dir, api_filename("zhipu", index))
        if os.path.exists(path):
            try:
                with open(path, encoding="utf-8", errors="ignore") as f:
                    if parse_api_text(f.read(100000))[0] == trio:
                        return f"api:zhipu" + (f":{index}" if index > 1
                                                else "")
            except Exception:
                pass
            continue
        with open(path, "w", encoding="utf-8") as f:
            f.write(body)
        os.chmod(path, 0o600)
        return "api:zhipu" + (f":{index}" if index > 1 else "")
    return "api"


def ensure_state_config(config_path, providers_dir):
    """读 config 并状态化：迁移凭证、同步 fallback_order，变了写回。
    返回状态化 cfg。写失败抛错由调用方决定。"""
    cfg = load_config(config_path)
    chat = _chat(cfg)
    brain = current_brain(cfg)
    migrated = _migrate_api_file(providers_dir, chat)
    if migrated and brain in ("api",) :
        brain = migrated
    auto = cfg.get("auto_switch")
    auto_dict = dict(auto) if isinstance(auto, dict) else {
        "enabled": bool(auto)}
    order = sync_fallback_order(
        cfg.get("fallback_order") or auto_dict.get("order")
        or DEFAULT_AUTO_ORDER, providers_dir)
    auto_dict["order"] = order
    auto_dict.setdefault("preferred", brain)
    state = {
        "brain": brain,
        "auto_switch": auto_dict,
        "fallback_order": order,
        "upload_enabled": bool(cfg.get("upload_enabled")
                               or chat.get("upload_enabled")),
        "display": cfg.get("display") or chat.get("display") or "text",
    }
    # 保留非凭证的 capabilities 其他段（image/video/voice），chat 段去掉
    caps = {k: v for k, v in (cfg.get("capabilities") or {}).items()
            if k != "chat"}
    if caps:
        state["capabilities"] = caps
    if state != cfg:
        os.makedirs(providers_dir, exist_ok=True)
        _save_config(config_path, state)
    return state


def chat_config_from_state(cfg, providers_dir):
    """状态化 config -> cookie_web 用的 chat dict（凭证现读文件）。"""
    brain = current_brain(cfg)
    if brain.startswith("api"):
        parts = brain.split(":")
        name = parts[1] if len(parts) > 1 else "zhipu"
        index = int(parts[2]) if len(parts) > 2 else 1
        fname = api_filename(name, index)
        chat = {"provider": "openai_compat", "enabled": True,
                "api_file": fname, "site": "doubao"}
        try:
            with open(os.path.join(providers_dir, fname),
                      encoding="utf-8", errors="ignore") as f:
                chat.update(parse_api_text(f.read(100000))[0])
        except Exception:
            pass
        return chat
    if brain.startswith("cookie:"):
        parts = brain.split(":")
        site = parts[1]
        index = int(parts[2]) if len(parts) > 2 else 1
        return {"provider": "cookie_web", "site": site, "enabled": True,
                "paste_file": paste_filename(site, index)}
    return {"provider": "cookie_web", "site": "doubao", "enabled": False}



def menu_items(cfg, providers_dir):
    items = [{"key": "agent", "label": "智能体（默认）"}]
    apis = scan_apis(providers_dir)
    if apis:
        for a in apis:
            items.append({"key": f"api:{a['name']}"
                                 + (f":{a['index']}" if a["index"] > 1 else ""),
                          "label": f"官方 API · {a['label']}",
                          "api_name": a["name"], "index": a["index"],
                          "filename": a["filename"]})
    else:
        items.append({"key": "api", "label": "官方 API · 智谱"})
    for p in scan_pastes(providers_dir):
        items.append({"key": f"cookie:{p['site']}"
                             + (f":{p['index']}" if p["index"] > 1 else ""),
                      "label": f"cookie · {p['label']}",
                      "site": p["site"], "index": p["index"],
                      "filename": p["filename"]})
    items.append({"key": "local", "label": "纯本地"})
    return items


def render_menu(cfg, providers_dir):
    cur = current_brain(cfg)
    items = menu_items(cfg, providers_dir)
    cur_label = next((i["label"] for i in items if i["key"] == cur), cur)
    lines = [f"【大脑切换】当前：{cur_label}"]
    for n, item in enumerate(items, 1):
        mark = " ←当前" if item["key"] == cur else ""
        lines.append(f"{n}. {item['label']}{mark}")
    lines += ["回复编号切换；/大脑 <名> 直达（如 /大脑 deepseek、/大脑 豆包2）",
              "回复「删 编号」删除对应cURL（二次确认）",
              "/上传Cookie <平台> 传 cookie，/上传API <平台> 传 API，"
              "/凭证状态 看文件，/测大脑 测当前站",
              "/大脑帮助 看取 cookie方法，/大脑帮助 智谱 看链接和可复制值",
              render_auto(cfg, providers_dir)]
    return "\n".join(lines)


def render_status_table():
    lines = ["cookie 五站真测状态（没测过的不冒充通过）："]
    for site in ("doubao", "kimi", "deepseek", "qwen", "yuanbao"):
        name, status, desc = SITES[site]
        lines.append(f"· {name}：{status}，{desc}")
    lines.append("官方 API 档（智谱）已真测通，稳定保底。")
    return "\n".join(lines)


def help_sections():
    """帮助图片版数据：(小节, [(左文, 右徽章), ...])，智谱只概览，
    链接/可复制值走 /大脑帮助 智谱 文字子命令。"""
    return [
        ("取 cookie（cookie 档）", [
            ("豆包 · F12 过滤 completion 复制 cURL", "实验不稳定"),
            ("存 paste.doubao.txt 后立刻用，签名放久过期", ""),
            ("DeepSeek（大肥鱼）· 过滤 completion 复制 cURL", "已验证"),
            ("存 paste.deepseek.txt", ""),
            ("Kimi · 控制台 copy token 对存 paste.kimi.txt", "已验证"),
            ("控制台命令发 /大脑帮助 Kimi 看文字版", "文字版"),
            ("千问 · 过滤 completions 存 paste.qwen.txt", "实验不可用"),
            ("元宝 · QIMEI 签名绑指纹，不用折腾", "实验不可用"),
        ]),
        ("存文件与切换", [
            ("一站一份 paste.<site>.txt，备用 .2/.3", ""),
            ("或私信 /上传Cookie、/上传API 后发 txt 或直接发内容", "需开上传"),
            ("多份 API 存 api.<name>.txt 并列切换", ""),
            ("/大脑 编号或名字切换，写回 config.json", ""),
            ("cURL 含 cookie，只存本地、不发群不进仓", ""),
        ]),
        ("智谱 API（概览）", [
            ("控制台建标准 API Key，填 api.zhipu.txt 三项", "已真测通"),
            ("链接和可复制值发 /大脑帮助 智谱", "文字版"),
        ]),
    ]


def render_help():
    """帮助总览文本（图片版渲染失败/文本模式时的退路）。"""
    lines = ["【大脑帮助】取 cookie 和填 API"]
    for title, rows in help_sections():
        lines.append(f"— {title}")
        for left, badge in rows:
            lines.append("· " + left + (f"（{badge}）" if badge else ""))
    lines.append("智谱链接和可复制值：/大脑帮助 智谱；"
                 "Kimi 控制台命令：/大脑帮助 Kimi")
    return "\n".join(lines)


def render_help_zhipu():
    """智谱专属文字版：链接与可复制值单独成行方便长按复制。"""
    return "\n".join([
        "【大脑帮助 · 智谱】官方 API 填法",
        "1. 打开控制台（右上角菜单 → API Key → 标准 API Key）：",
        "https://open.bigmodel.cn/console",
        "2. 新建后复制 API Key，只填本地、绝不发聊天/不进仓。",
        "3. 存 providers/api.zhipu.txt（备用 api.zhipu.2.txt），内容三项：",
        "api_key=你的key",
        "base_url=https://open.bigmodel.cn/api/paas/v4",
        "model=glm-4-flash",
        "也可私信 /上传API zhipu 后发 txt 或直接发三项文本"
        "（需 config 打开 upload_enabled）。",
        "4. 发 /大脑 智谱 切换；多份 API 菜单并列、按需切。",
        "config.json 只存状态不装 key，key 只在 api.zhipu.txt。",
    ])


def render_help_kimi():
    """Kimi 专属文字版：控制台命令可复制，含粘贴限制解除。"""
    return "\n".join([
        "【大脑帮助 · Kimi】控制台取 token 对",
        "1. 浏览器登录 Kimi 网页版，按 F12 切到「控制台」。",
        "2. 第一次往控制台粘贴，Chrome 会拦粘贴限制：先手动输入"
        "下面这句（手打、不能粘）回车，解除粘贴限制：",
        "allow pasting",
        "3. 再粘下面这一行回车，剪贴板里就是 token 对 JSON：",
        "copy(JSON.stringify({access_token:localStorage.getItem("
        "'access_token'),refresh_token:localStorage.getItem("
        "'refresh_token')}))",
        "4. 把剪贴板内容存 providers/paste.kimi.txt（覆盖保存，"
        "不是追加）；或私信 /上传Cookie kimi 后发 txt 或直接发 token 对文本"
        "（需 config 打开 upload_enabled）。",
        "5. 发 /大脑 kimi 切换。access 约 15 分钟过期会自动用 "
        "refresh 续命；刷新也失败就重走一遍上面步骤。",
        "token 对含凭证，只存本地、不发群不进仓。",
    ])


def _save_config(config_path, cfg):
    tmp = config_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, config_path)


def switch_brain(config_path, providers_dir, choice):
    """按编号/名字/key 切换并写回 config；写失败不切换。返回确认文本。"""
    cfg = load_config(config_path)
    items = menu_items(cfg, providers_dir)
    item = None
    choice = str(choice or "").strip()
    if choice.isdigit() and 1 <= int(choice) <= len(items):
        item = items[int(choice) - 1]
    else:
        low = choice.lower().replace(" ", "")
        for it in items:
            names = {it["key"].lower(), it["label"].lower().replace(" ", "")}
            if it.get("site"):
                names.add(it["site"] + (str(it["index"])
                                         if it["index"] > 1 else ""))
                names.add(SITES[it["site"]][0]
                          + (str(it["index"]) if it["index"] > 1 else ""))
            if it.get("api_name"):
                names.add(it["api_name"] + (str(it["index"])
                                            if it["index"] > 1 else ""))
                names.add(API_NAMES.get(it["api_name"], it["api_name"])
                          + (str(it["index"]) if it["index"] > 1 else ""))
                names.add("api" + it["api_name"]
                          + (str(it["index"]) if it["index"] > 1 else ""))
            if low in names or ALIASES.get(choice) == it["key"] or \
                    (it.get("site") and ALIASES.get(choice) == it["site"]
                     and it["index"] == 1) or \
                    (choice in ("智谱", "api") and it.get("api_name") == "zhipu"
                     and it["index"] == 1):
                item = it
                break
        if item is None and ALIASES.get(choice) in ("agent", "api", "local"):
            item = next(i for i in items if i["key"] == ALIASES[choice])
    if item is None:
        # 站点名直达但没cookie 文件：明说先上传/放文件
        site = ALIASES.get(choice) or (choice.lower()
                                       if choice.lower() in SITES else "")
        if site in SITES:
            raise ValueError(
                f"还没有 {SITES[site][0]} 的cookie 文件 "
                f"{paste_filename(site)}，先 /上传Cookie {site} "
                "或本地放好文件再切换。")
        raise ValueError("没认出要切哪个大脑，发 /大脑 看编号列表。")
    cfg = ensure_state_config(config_path, providers_dir)
    cfg["brain"] = item["key"]
    cfg["fallback_order"] = sync_fallback_order(
        cfg.get("fallback_order"), providers_dir)
    if isinstance(cfg.get("auto_switch"), dict):
        cfg["auto_switch"]["order"] = cfg["fallback_order"]
    _save_config(config_path, cfg)  # 写失败抛错，上层报不切换
    return f"已切换大脑：{item['label']}（已写回 config.json）"


def upload_enabled(cfg):
    return bool(_chat(cfg).get("upload_enabled")
                or cfg.get("upload_enabled"))


def save_uploaded_paste(providers_dir, site, index, text):
    """校验站点一致后自动命名存盘，旧份备份。返回确认文本。"""
    if site not in SITES:
        raise ValueError("平台不认识，可选：" + "/".join(SITES))
    raw = (text or "").encode("utf-8", "ignore")
    if not raw.strip():
        raise ValueError("文件是空的，没存。")
    if len(raw) > MAX_PASTE_BYTES:
        raise ValueError("文件太大了，不像cURL，没存。")
    got = detect_site(text)
    if got and got != site:
        raise ValueError(f"这份cURL 认出是 {SITES[got][0]} 的，"
                         f"跟你选的 {SITES[site][0]} 对不上，已拒收防串站。")
    if not got:
        raise ValueError("这份文件没认出是哪家的 cURL，已拒收；"
                         "确认复制的是发消息请求的 cURL。")
    name = paste_filename(site, index)
    path = os.path.join(providers_dir, name)
    os.makedirs(providers_dir, exist_ok=True)
    backup = ""
    if os.path.exists(path):
        backup = f"{name}.bak-{int(time.time())}"
        os.replace(path, os.path.join(providers_dir, backup))
    with open(path, "wb") as f:
        f.write(raw)
    os.chmod(path, 0o600)
    label = SITES[site][0] + (str(index) if index > 1 else "")
    return (f"已存为 {name}（cookie · {label}）"
            + (f"，旧份备份为 {backup}" if backup else "")
            + "。发 /大脑 看编号切换。")


def save_uploaded_api(providers_dir, name, index, text, partial=None):
    parsed, filled = parse_api_text(text, name, partial)  # 不回显 key
    text = "".join(f"{k}={parsed[k]}\n" for k in API_FIELDS)
    fname = api_filename(name, index)
    path = os.path.join(providers_dir, fname)
    os.makedirs(providers_dir, exist_ok=True)
    backup = ""
    if os.path.exists(path):
        backup = f"{fname}.bak-{int(time.time())}"
        os.replace(path, os.path.join(providers_dir, backup))
    with open(path, "w", encoding="utf-8") as f:
        f.write(text if text.endswith("\n") else text + "\n")
    os.chmod(path, 0o600)
    label = API_NAMES.get(name, name) + (str(index) if index > 1 else "")
    return (f"已存为 {fname}（官方 API · {label}，模型 {parsed['model']}，"
            "key 已填打码不显示）"
            + (f"，自动补全 {'/'.join(filled)}（不对可重传改）"
               if filled else "")
            + (f"，旧份备份为 {backup}" if backup else "")
            + "。发 /大脑 看编号切换。")


def render_paste_status(providers_dir):
    pastes = scan_pastes(providers_dir)
    lines = ["【凭证状态】"]
    if not pastes and not scan_apis(providers_dir):
        lines.append("还没有cURL/API 文件。/上传Cookie <平台> 传，或本地放 "
                     "providers/paste.<site>.txt、api.<name>.txt。")
    for p in pastes:
        path = os.path.join(providers_dir, p["filename"])
        try:
            with open(path, encoding="utf-8", errors="ignore") as f:
                got = detect_site(f.read(200000))
        except OSError:
            got = ""
        when = time.strftime("%m-%d %H:%M", time.localtime(p["mtime"])) \
            if p["mtime"] else "?"
        lines.append(f"· {p['filename']}（cookie · {p['label']}）"
                     f"{when} 更新，认出："
                     f"{SITES[got][0] if got else '没认出'}")
    for a in scan_apis(providers_dir):
        when = time.strftime("%m-%d %H:%M", time.localtime(a["mtime"])) \
            if a["mtime"] else "?"
        lines.append(f"· {a['filename']}（官方 API · {a['label']}）"
                     f"{when} 更新，模型 {a['model'] or '没认出'}，"
                     f"key {'已填（打码）' if a['has_key'] else '未填'}")
    if os.path.exists(os.path.join(providers_dir, "paste.txt")):
        lines.append("· paste.txt（旧兜底，建议改名为 paste.<site>.txt）")
    return "\n".join(lines)


# ---- 等文件 / 删除确认状态（本地 state 文件，10 分钟过期）----
def _state_path(providers_dir):
    return os.path.join(providers_dir, "state.brain_menu.local.json")


def _load_state(providers_dir):
    try:
        with open(_state_path(providers_dir), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_state(providers_dir, state):
    os.makedirs(providers_dir, exist_ok=True)
    path = _state_path(providers_dir)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)
    os.chmod(path, 0o600)


def _pending(providers_dir, kind):
    st = _load_state(providers_dir).get(kind) or {}
    if st.get("ts", 0) + PENDING_TTL < time.time():
        return {}
    return st


def parse_platform(arg):
    """「deepseek」「豆包2」「kimi 2」-> (site, index)。"""
    arg = str(arg or "").strip()
    m = re.match(r"^(.+?)\s*(\d+)?$", arg)
    if not m:
        return "", 1
    name, index = m.group(1).strip(), int(m.group(2) or 1)
    site = ALIASES.get(name) or (name.lower() if name.lower() in SITES
                                 else "")
    return (site if site in SITES else ""), index



def parse_upload_target(arg):
    """上传目标: 「deepseek」「豆包2」cookie; 「api zhipu」「智谱API」
    「api.deepseek」「api zhipu 2」API。返回 (kind, name, index)。"""
    arg = str(arg or "").strip()
    low = arg.lower().replace(" ", "")
    m = re.match(r"^api\.([a-z0-9_-]+)(?:\.(\d+))?$", low)
    if m:
        return "api", m.group(1), int(m.group(2) or 1)
    m = re.match(r"^api[:：]?([a-z0-9_-]+?)(\d+)?$", low)
    if m and m.group(1) in API_NAMES:
        return "api", m.group(1), int(m.group(2) or 1)
    for zh, name in (("智谱", "zhipu"), ("深度求索", "deepseek"),
                     ("千问", "qwen"), ("豆包", "doubao")):
        m = re.match(rf"^{zh}(?:api)?(\d+)?$", arg.replace(" ", ""), re.I)
        if m and ("api" in low or arg.replace(" ", "").lower().endswith("api")
                  or re.search(r"api\d*$", low)):
            return "api", name, int(m.group(1) or 1)
    site, index = parse_platform(arg)
    return ("cookie", site, index) if site else ("", "", 1)


# ---- 自动切换（按需开启，默认关）----
DEFAULT_AUTO_ORDER = ["agent", "api", "cookie:deepseek", "cookie:kimi",
                      "cookie:doubao", "local"]
AUTO_FAIL_KINDS = {"risk", "rate_limited", "expired", "auth", "bad_response"}


def auto_config(cfg):
    raw = cfg.get("auto_switch")
    a = dict(raw) if isinstance(raw, dict) else {"enabled": bool(raw)}
    return {"enabled": bool(a.get("enabled")),
            "order": cfg.get("fallback_order") or a.get("order")
            or list(DEFAULT_AUTO_ORDER),
            "preferred": a.get("preferred") or "agent",
            "fail_threshold": int(a.get("fail_threshold") or 2),
            "min_dwell_seconds": int(a.get("min_dwell_seconds") or 300),
            "cooldown_seconds": int(a.get("cooldown_seconds") or 600)}


def _key_label(key, cfg, providers_dir):
    for it in menu_items(cfg, providers_dir):
        if it["key"] == key:
            return it["label"]
    if key.startswith("api:"):
        parts = key.split(":")
        label = API_NAMES.get(parts[1], parts[1])
        return "官方 API · " + label + (parts[2] if len(parts) > 2 else "")
    if key.startswith("cookie:"):
        site = key.split(":")[1]
        return "cookie · " + SITES.get(site, (site,))[0]
    return {"agent": "智能体", "api": "官方 API · 智谱",
            "local": "纯本地"}.get(key, key)


def render_auto(cfg, providers_dir):
    a = auto_config(cfg)
    order = " > ".join(_key_label(k, cfg, providers_dir)
                       for k in sync_fallback_order(a["order"],
                                                    providers_dir))
    return ("自动切换：" + ("开" if a["enabled"] else "关")
            + f"（/自动切换 开|关）\n兜底顺序：{order}"
            + f"\n首选：{_key_label(a['preferred'], cfg, providers_dir)}，"
            f"连续失败 {a['fail_threshold']} 次切下一家，"
            f"最小驻留 {a['min_dwell_seconds']} 秒，"
            f"冷却 {a['cooldown_seconds']} 秒后切回首选。\n"
            "改顺序：/自动切换 顺序 智能体,智谱,大肥鱼,Kimi,豆包,纯本地")


def set_auto_switch(config_path, providers_dir, arg):
    cfg = ensure_state_config(config_path, providers_dir)
    a = auto_config(cfg)
    arg = str(arg or "").strip()
    if arg in ("开", "on", "打开"):
        a["enabled"] = True
        a["preferred"] = current_brain(cfg)
        cfg["auto_switch"] = a
        _save_config(config_path, cfg)
        st = _load_state(providers_dir)
        st.pop("manual_override", None)
        _save_state(providers_dir, st)
        return "自动切换已开，首选记为当前大脑。\n" + render_auto(cfg, providers_dir)
    if arg in ("关", "off", "关闭"):
        a["enabled"] = False
        cfg["auto_switch"] = a
        _save_config(config_path, cfg)
        return "自动切换已关，手动切换为准。"
    if arg.startswith("顺序"):
        names = [x.strip() for x in re.split(r"[,，>、\s]+", arg[2:].strip()) if x.strip()]
        order = []
        for name in names:
            key = ALIASES.get(name) or name.lower()
            if key in SITES:
                key = f"cookie:{key}"
            if key in DEFAULT_AUTO_ORDER and key not in order:
                order.append(key)
        if len(order) < 2:
            raise ValueError("顺序至少认出两家，如 /自动切换 顺序 智能体,智谱,大肥鱼,Kimi,豆包,纯本地")
        a["order"] = order
        cfg["auto_switch"] = a
        cfg["fallback_order"] = order
        _save_config(config_path, cfg)
        return "兜底顺序已更新。\n" + render_auto(cfg, providers_dir)
    return render_auto(cfg, providers_dir)


def record_brain_result(config_path, providers_dir, ok, kind="",
                        now=None):
    """大脑调用结果记账：连续失败达阈值且驻留够久自动切下一家；
    成功清计数；冷却结束切回首选。手动切换优先（manual_override
    期间不自动切）。返回切换通知文本或空串（调用方私信主人）。"""
    now = time.time() if now is None else now
    cfg = load_config(config_path)
    a = auto_config(cfg)
    if not a["enabled"]:
        return ""
    st = _load_state(providers_dir)
    cur = current_brain(cfg)
    if ok:
        st["fail_count"] = 0
        _save_state(providers_dir, st)
        if cur != a["preferred"] and now >= st.get("cooldown_until", 0) \
                and not st.get("manual_override"):
            switch_brain(config_path, providers_dir, a["preferred"])
            return (f"冷却结束，已自动切回首选："
                    f"{_key_label(a['preferred'], cfg, providers_dir)}")
        return ""
    if kind and kind not in AUTO_FAIL_KINDS:
        return ""
    st["fail_count"] = st.get("fail_count", 0) + 1
    dwell_ok = now - st.get("last_switch_ts", 0) >= a["min_dwell_seconds"]
    if st["fail_count"] < a["fail_threshold"] or not dwell_ok \
            or st.get("manual_override"):
        _save_state(providers_dir, st)
        return ""
    order = a["order"]
    idx = order.index(cur) if cur in order else -1
    nxt = order[idx + 1] if 0 <= idx < len(order) - 1 else None
    if not nxt:
        _save_state(providers_dir, st)
        return ""
    try:
        switch_brain(config_path, providers_dir, nxt)
    except Exception:
        _save_state(providers_dir, st)
        return ""
    st.update({"fail_count": 0, "last_switch_ts": now,
               "cooldown_until": now + a["cooldown_seconds"]})
    _save_state(providers_dir, st)
    return (f"{_key_label(cur, cfg, providers_dir)} 连续失败，"
            f"已自动切换到 {_key_label(nxt, cfg, providers_dir)}"
            f"（冷却 {a['cooldown_seconds']} 秒后切回首选）")


def handle_command(cmd, arg, ctx, providers_dir, config_path,
                   attachment_text=None, probe_fn=None):
    """统一指令入口。ctx: is_owner/from_owner, group_kind(c2c/group)。
    返回 {ok,text,private_text?,silent?,notify_owner?}。"""
    cmd = str(cmd or "").strip().lstrip("/")
    arg = str(arg or "").strip()
    is_owner = bool(ctx.get("from_owner") or ctx.get("is_owner"))
    is_dm = ctx.get("group_kind") in (None, "", "c2c")
    cfg = load_config(config_path)
    if is_owner and cmd in ("大脑", "自动切换", "凭证状态", "上传Cookie", "上传API",
                            "删除凭证", "删"):
        try:
            cfg = ensure_state_config(config_path, providers_dir)
        except Exception:
            pass

    if cmd in ("大脑帮助", "brain-help"):
        if arg.replace(" ", "").lower() in ("智谱", "zhipu", "api",
                                            "智谱api"):
            return {"ok": True, "text": render_help_zhipu()}
        if arg.replace(" ", "").lower() in ("kimi", "月之暗面"):
            return {"ok": True, "text": render_help_kimi()}
        return {"ok": True, "text": render_help(), "help_image": True}
    if cmd in ("大脑", "brain"):
        if not arg:
            if not is_dm:
                return {"ok": True, "text": render_status_table()}
            if not is_owner:
                return {"ok": True, "text": render_status_table()}
            return {"ok": True, "text": render_menu(cfg, providers_dir)}
        if not is_owner:
            return {"ok": True, "silent": True, "text": ""}
        try:
            msg = switch_brain(config_path, providers_dir, arg)
            _st = _load_state(providers_dir)
            _st["manual_override"] = True
            _st["last_switch_ts"] = time.time()
            _save_state(providers_dir, _st)
        except Exception as e:
            msg = f"没切换：{e}"
        if is_dm:
            return {"ok": True, "text": msg}
        return {"ok": True, "text": "好的。", "private_text": msg,
                "notify_owner": msg}
    if cmd in ("自动切换", "brain-auto"):
        if not is_owner:
            return {"ok": True, "silent": True, "text": ""}
        try:
            msg = set_auto_switch(config_path, providers_dir, arg)
        except Exception as e:
            msg = f"没改：{e}"
        return {"ok": True, "text": msg if is_dm else "好的。",
                **({} if is_dm else {"private_text": msg,
                                     "notify_owner": msg})}
    if cmd in ("凭证状态", "paste-status"):
        if not is_owner:
            return {"ok": True, "silent": True, "text": ""}
        text = render_paste_status(providers_dir)
        return {"ok": True, "text": text if is_dm else "好的。",
                **({} if is_dm else {"private_text": text,
                                     "notify_owner": text})}
    if cmd in ("上传Cookie", "上传API", "paste-upload", "api-upload"):
        if not is_owner:
            return {"ok": True, "silent": True, "text": ""}
        if not is_dm:
            msg = "上传凭证走私信发 txt 或直接发内容，群里不传。"
            return {"ok": True, "text": "好的。", "private_text": msg,
                    "notify_owner": msg}
        if not upload_enabled(cfg):
            return {"ok": True, "text":
                    "上传凭证默认关：cURL 含 cookie、经私信传文件凭证会过"
                    "聊天服务器。确认风险后在 config.json 的 "
                    "config.json 里把 upload_enabled 打开再用。"}
        kind, site, index = parse_upload_target(arg)
        if cmd == "上传API":
            # /上传API zhipu / deepseek / 智谱 都认
            m = __import__("re").match(r"^(.+?)(\d+)?$",
                                       arg.replace(" ", ""))
            nm = {"智谱": "zhipu", "深度求索": "deepseek"}.get(
                m.group(1), m.group(1).lower()) if m else ""
            if nm and re.fullmatch(r"[a-z0-9_-]+", nm):
                kind, site = "api", nm
                index = int(m.group(2) or 1) if m else 1
            elif site:
                kind = "api"
        if cmd == "上传Cookie" and kind == "api":
            return {"ok": True, "text":
                    "API 凭证用 /上传API <平台>，cookie 用 /上传Cookie <平台>。"}
        if not site:
            return {"ok": True, "text":
                    "传哪家的？cookie 平台：deepseek / kimi / "
                    "doubao / qwen / yuanbao，备用加序号如 豆包2；"
                    "API 用 /上传API zhipu。然后发任意名 txt，或直接发内容文本。"}
        if attachment_text is not None:
            try:
                fn = save_uploaded_api if kind == "api" else save_uploaded_paste
                return {"ok": True, "text": fn(
                    providers_dir, site, index, attachment_text)}
            except MissingApiFields as e:
                st = _load_state(providers_dir)
                st["upload"] = {"kind": kind, "site": site, "index": index,
                                "partial": e.partial, "ts": time.time()}
                _save_state(providers_dir, st)
                return {"ok": True, "text": "还缺 " + "/".join(e.missing)
                        + "，补发这一项就行，10 分钟内有效。"}
            except ValueError as e:
                return {"ok": True, "text": str(e)}
        st = _load_state(providers_dir)
        st["upload"] = {"kind": kind, "site": site, "index": index,
                        "ts": time.time()}
        _save_state(providers_dir, st)
        if kind == "api":
            label = "官方 API · " + API_NAMES.get(site, site) + \
                (str(index) if index > 1 else "")
            fname = api_filename(site, index)
            return {"ok": True, "text":
                    f"好，传 {label}：发任意名 txt，或直接发文本，"
                    "api_key/base_url/model 任意顺序（已知平台只发 key "
                    "自动补全，缺项我会追问），"
                    f"校验后自动命名为 {fname}（10 分钟内有效）。"}
        label = SITES[site][0] + (str(index) if index > 1 else "")
        return {"ok": True, "text":
                f"好，传 {label} 的 cURL：发任意名字的 txt 文件，或直接把 "
                f"cURL/fetch/请求头/token 对文本发过来，我校验站点后"
                f"自动命名为 {paste_filename(site, index)}"
                "（10 分钟内有效）。"}
    if cmd in ("删除凭证", "paste-delete") or \
            (cmd == "删" and arg.isdigit()):
        if not is_owner:
            return {"ok": True, "silent": True, "text": ""}
        items = [i for i in menu_items(cfg, providers_dir)
                 if i.get("filename")]
        if arg in ("确认", "确认删除"):
            pend = _pending(providers_dir, "delete")
            if not pend.get("filename"):
                return {"ok": True, "text": "没有待确认的删除，先发 "
                        "/删除凭证 选编号。"}
            name = os.path.basename(pend["filename"])
            if not (_PASTE_RE.match(name) or _API_RE.match(name)):
                return {"ok": True, "text": "这个文件不在可删白名单里。"}
            path = os.path.join(providers_dir, name)
            try:
                os.remove(path)
            except OSError as e:
                return {"ok": True, "text": f"没删掉：{e}"}
            st = _load_state(providers_dir)
            st.pop("delete", None)
            _save_state(providers_dir, st)
            msg = f"已删除 {name}。"
            if current_brain(cfg) == pend.get("key") or \
                    _chat(cfg).get("paste_file") == name or \
                    _chat(cfg).get("api_file") == name:
                switch_brain(config_path, providers_dir, "agent")
                msg += "正在用的就是这份，已自动切回智能体。"
            return {"ok": True, "text": msg if is_dm else "好的。",
                    **({} if is_dm else {"private_text": msg,
                                         "notify_owner": msg})}
        # 选编号：arg 是菜单编号或文件名
        target = None
        if arg.isdigit():
            all_items = menu_items(cfg, providers_dir)
            n = int(arg)
            if 1 <= n <= len(all_items):
                target = all_items[n - 1]
        elif arg:
            target = next((i for i in items
                           if i["filename"] == os.path.basename(arg)), None)
        if target is None or not target.get("filename"):
            lines = ["【删除凭证】可删的cookie 文件："]
            all_items = menu_items(cfg, providers_dir)
            for n, it in enumerate(all_items, 1):
                if it.get("filename"):
                    lines.append(f"{n}. {it['label']}（{it['filename']}）")
            lines.append("发 /删除凭证 编号 选，确认步骤走私信。")
            text = "\n".join(lines)
            return {"ok": True, "text": text if is_dm else "好的。",
                    **({} if is_dm else {"private_text": text,
                                         "notify_owner": text})}
        st = _load_state(providers_dir)
        st["delete"] = {"filename": target["filename"],
                        "key": target["key"], "ts": time.time()}
        _save_state(providers_dir, st)
        msg = (f"确认删除 {target['filename']}（{target['label']}）？"
               "私信回「/删除凭证 确认」真删，10 分钟内有效。")
        return {"ok": True, "text": msg if is_dm else "好的。",
                **({} if is_dm else {"private_text": msg,
                                     "notify_owner": msg})}
    if cmd in ("测大脑", "brain-probe"):
        if not is_owner:
            return {"ok": True, "silent": True, "text": ""}
        st = _load_state(providers_dir)
        last = st.get("last_probe_ts", 0)
        if time.time() - last < 60:
            return {"ok": True, "text":
                    f"测大脑限频：{int(60 - (time.time() - last))} 秒后再测。"}
        st["last_probe_ts"] = time.time()
        _save_state(providers_dir, st)
        if probe_fn is None:
            return {"ok": True, "text":
                    "当前站 probe 入口未接（本地跑 providers/cookie_web.py "
                    "--probe \"你好\" 一条）。"}
        try:
            reply = probe_fn()
            msg = f"测通了，回复 {len((reply or '').strip())} 字。"
        except Exception as e:
            msg = f"没测通：{e}"
        return {"ok": True, "text": msg if is_dm else "好的。",
                **({} if is_dm else {"private_text": msg,
                                     "notify_owner": msg})}
    return {"ok": False, "unknown": True}


def handle_attachment(ctx, providers_dir, config_path, attachment_text):
    """等上传状态下私信收到 txt 或直接发文本内容：自动命名存盘。
    无待上传返回 None。直发文本与 txt 同校验/备份/打码口径。"""
    if not (ctx.get("from_owner") or ctx.get("is_owner")):
        return None
    if ctx.get("group_kind") not in (None, "", "c2c"):
        return None
    pend = _pending(providers_dir, "upload")
    if not pend.get("site"):
        return None
    cfg = load_config(config_path)
    if not upload_enabled(cfg):
        return {"ok": True, "text": "上传凭证已关闭，这份内容没存。"}
    try:
        if pend.get("kind") == "api":
            msg = save_uploaded_api(providers_dir, pend["site"],
                                    pend.get("index", 1), attachment_text,
                                    pend.get("partial"))
        else:
            msg = save_uploaded_paste(providers_dir, pend["site"],
                                      pend.get("index", 1), attachment_text)
    except MissingApiFields as e:
        st = _load_state(providers_dir)
        st["upload"] = {**pend, "partial": e.partial, "ts": time.time()}
        _save_state(providers_dir, st)
        return {"ok": True, "text":
                "还缺 " + "/".join(e.missing) + "，补发这一项就行"
                "（如 model=xxx），我合并存文件；10 分钟内有效，"
                "超时自动取消。已收到的不重复发。"}
    except ValueError as e:
        st = _load_state(providers_dir)
        st.pop("upload", None)
        _save_state(providers_dir, st)
        return {"ok": True, "text": str(e)}
    st = _load_state(providers_dir)
    st.pop("upload", None)
    _save_state(providers_dir, st)
    return {"ok": True, "text": msg}


# 私信直接发文本内容与发 txt 同一条路
def handle_text(ctx, providers_dir, config_path, text):
    return handle_attachment(ctx, providers_dir, config_path, text)


def _selftest():
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        cfg_path = os.path.join(td, "config.json")
        with open(cfg_path, "w", encoding="utf-8") as f:
            json.dump({"capabilities": {"chat": {
                "provider": "cookie_web", "site": "doubao",
                "enabled": False, "upload_enabled": True}}}, f)
        for name, body in (("paste.doubao.txt", "curl https://www.doubao.com/chat/completion"),
                           ("paste.doubao.2.txt", "curl https://www.doubao.com/x"),
                           ("paste.deepseek.txt", "curl https://chat.deepseek.com/x")):
            with open(os.path.join(td, name), "w") as f:
                f.write(body)
        pastes = scan_pastes(td)
        assert [p["label"] for p in pastes] == ["DeepSeek（大肥鱼）", "豆包", "豆包2"]
        menu = render_menu(load_config(cfg_path), td)
        assert "cookie · 豆包2" in menu and "【大脑切换】" in menu
        assert "completion" in render_help() and "/大脑帮助 智谱" in render_help()
        owner_dm = {"from_owner": True, "group_kind": "c2c"}
        owner_group = {"from_owner": True, "group_kind": "group"}
        member_group = {"from_owner": False, "group_kind": "group"}
        # 群里非主人切换安静吞掉，状态表可看
        assert handle_command("大脑", "deepseek", member_group, td,
                              cfg_path)["silent"]
        assert "五站" in handle_command("大脑", "", member_group, td,
                                        cfg_path)["text"]
        # 主人切换写回 config
        r = handle_command("大脑", "豆包2", owner_dm, td, cfg_path)
        cfg = load_config(cfg_path)
        assert cfg["brain"] == "cookie:doubao:2"
        assert "capabilities" not in cfg or "chat" not in cfg["capabilities"]
        assert current_brain(cfg) == "cookie:doubao:2"
        # 群里主人切换：群里只回好的，详情私信
        r = handle_command("大脑", "deepseek", owner_group, td, cfg_path)
        assert r["text"] == "好的。" and "DeepSeek" in r["private_text"]
        # 上传：等文件 -> 任意名 txt 自动命名；串站拒收
        handle_command("上传Cookie", "kimi", owner_dm, td, cfg_path)
        r = handle_attachment(owner_dm, td, cfg_path,
                              '{"access_token":"x","refresh_token":"y"}')
        assert os.path.exists(os.path.join(td, "paste.kimi.txt"))
        handle_command("上传Cookie", "deepseek", owner_dm, td, cfg_path)
        r = handle_attachment(owner_dm, td, cfg_path,
                              "curl https://www.doubao.com/x")
        assert "拒收" in r["text"]
        # 直发文本也认: cookie token 对 + API 三项, 旧份备份
        handle_command("上传Cookie", "kimi", owner_dm, td, cfg_path)
        r = handle_text(owner_dm, td, cfg_path,
                        '{"access_token":"x2","refresh_token":"y2"}')
        assert "paste.kimi.txt" in r["text"] and "备份" in r["text"]
        handle_command("上传API", "zhipu", owner_dm, td, cfg_path)
        r = handle_text(owner_dm, td, cfg_path,
                        "api_key=<redacted>\nbase_url=https://open.bigmodel.cn/api/paas/v4\nmodel=glm-4-flash")
        assert "api.zhipu.txt" in r["text"] and "sk-direct" not in r["text"]
        # 任意顺序 + 只发 key 自动补全 + 缺项追问合并
        handle_command("上传API", "zhipu", owner_dm, td, cfg_path)
        r = handle_text(owner_dm, td, cfg_path, "sk-onlykey")
        assert "自动补全" in r["text"] and "glm-4-flash" in r["text"]
        handle_command("上传API", "customx", owner_dm, td, cfg_path)
        r = handle_text(owner_dm, td, cfg_path,
                        "model=m1\napi_key=<redacted>")
        assert "还缺 base_url" in r["text"]
        r = handle_text(owner_dm, td, cfg_path,
                        "base_url=https://x.example/v1")
        assert "api.customx.txt" in r["text"]
        # 非主人/群里直发不接
        assert handle_text(member_group, td, cfg_path, "curl x") is None
        # 删除确认 + 删正在用的切回智能体
        handle_command("大脑", "kimi", owner_dm, td, cfg_path)
        items = menu_items(load_config(cfg_path), td)
        n = next(i for i, it in enumerate(items, 1)
                 if it.get("filename") == "paste.kimi.txt")
        handle_command("删除凭证", str(n), owner_dm, td, cfg_path)
        r = handle_command("删除凭证", "确认", owner_dm, td, cfg_path)
        assert not os.path.exists(os.path.join(td, "paste.kimi.txt"))
        assert current_brain(load_config(cfg_path)) == "agent"
        # 防串站与优先级
        assert check_paste_site("paste.deepseek.txt",
                                "https://www.doubao.com/x")
        # 自动切换：开后连续失败切下一家，冷却后成功切回首选
        set_auto_switch(cfg_path, td, "开")
        assert record_brain_result(cfg_path, td, False, "risk",
                                   now=2000000000) == ""
        msg = record_brain_result(cfg_path, td, False, "risk", now=2000000001)
        assert "自动切换" in msg
        assert current_brain(load_config(cfg_path)).startswith("api")
        msg = record_brain_result(cfg_path, td, True, now=2000000001 + 601)
        assert "切回首选" in msg
        assert current_brain(load_config(cfg_path)) == "agent"
        # API 多份: 上传自动命名/菜单并列/切换写 config/状态打码
        handle_command("上传API", "zhipu", owner_dm, td, cfg_path)
        r = handle_attachment(owner_dm, td, cfg_path,
                              "api_key=sk-test\nbase_url=https://open.bigmodel.cn/api/paas/v4\nmodel=glm-4-flash")
        assert os.path.exists(os.path.join(td, "api.zhipu.txt"))
        assert "sk-test" not in r["text"]
        with open(os.path.join(td, "api.zhipu.2.txt"), "w") as f:
            f.write('{"api_key":"sk-2","base_url":"https://x.example/v1","model":"m2"}')
        menu = render_menu(load_config(cfg_path), td)
        assert "官方 API · 智谱2" in menu
        handle_command("大脑", "智谱2", owner_dm, td, cfg_path)
        cfg = load_config(cfg_path)
        assert cfg["brain"] == "api:zhipu:2"
        assert "sk-2" not in json.dumps(cfg)
        assert current_brain(cfg) == "api:zhipu:2"
        assert chat_config_from_state(cfg, td)["model"] == "m2"
        status = render_paste_status(td)
        assert "glm-4-flash" in status and "sk-test" not in status and "sk-2" not in status
        path, why = resolve_paste_path(td, "doubao")
        assert path.endswith("paste.doubao.txt")
    # config 状态化迁移 + fallback 自动追加/清理 + 智谱文字帮助
    with tempfile.TemporaryDirectory() as td2:
        cfg2 = os.path.join(td2, "config.json")
        with open(cfg2, "w", encoding="utf-8") as f:
            json.dump({"brain_mode": "api", "capabilities": {"chat": {
                "api_key": "sk-legacy", "base_url":
                "https://open.bigmodel.cn/api/paas/v4",
                "model": "glm-4-flash", "upload_enabled": True}}}, f)
        st = ensure_state_config(cfg2, td2)
        assert os.path.exists(os.path.join(td2, "api.zhipu.txt"))
        assert st["brain"] == "api:zhipu" and st["upload_enabled"]
        assert "sk-legacy" not in open(cfg2, encoding="utf-8").read()
        assert set(st) <= {"brain", "auto_switch", "fallback_order",
                           "upload_enabled", "display", "capabilities"}
        # 新文件自动追加同类末尾，已排顺序不动
        with open(os.path.join(td2, "paste.kimi.txt"), "w") as f:
            f.write('{"access_token":"x","refresh_token":"y"}')
        st = ensure_state_config(cfg2, td2)
        assert "cookie:kimi" in st["fallback_order"]
        assert st["fallback_order"].index("cookie:kimi") < \
            st["fallback_order"].index("local")
        order_before = list(st["fallback_order"])
        os.remove(os.path.join(td2, "paste.kimi.txt"))
        st = ensure_state_config(cfg2, td2)
        assert "cookie:kimi" not in st["fallback_order"]
        assert [k for k in order_before if k != "cookie:kimi"] == \
            st["fallback_order"]
    zh = render_help_zhipu()
    assert "https://open.bigmodel.cn/console" in zh
    assert "base_url=https://open.bigmodel.cn/api/paas/v4" in zh
    assert "model=glm-4-flash" in zh
    r = handle_command("大脑帮助", "智谱", {"group_kind": "group"},
                       td, cfg_path)
    assert "open.bigmodel.cn/console" in r["text"]
    r = handle_command("大脑帮助", "Kimi", {"group_kind": "group"},
                       td, cfg_path)
    assert "allow pasting" in r["text"]
    assert "copy(JSON.stringify" in r["text"]
    assert "paste.kimi.txt" in r["text"]
    r = handle_command("大脑帮助", "", {"group_kind": "group"},
                       td, cfg_path)
    assert r.get("help_image") and "智谱" in r["text"]
    print("brain_menu selftest OK：扫描映射/切换写config/上传命名校验/"
          "删除确认/防串站/群里非主人吞掉")
    return 0


if __name__ == "__main__":
    import sys
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    print(__doc__)
