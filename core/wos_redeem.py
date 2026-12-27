#!/usr/bin/env python3
"""寒霜启示录自动兑换（自研实现，接口逻辑只读参考公开仓库 justncodes/wos-giftcode）。

只兑群里公开报过玩家ID+区号并明确要求自动兑换的人（登记表为准）；
私聊登记只放行主人/信任名单且须带游戏名，兼顾寒霜+无尽的群
没带游戏名先追问选哪个、不猜（登记入口在桥接层，本脚本只认登记表）。
凭证不入仓：签名密钥只存本地文件/环境变量，登记表 0600。
2026-12 当前接口：POST /api/gift_code，参数 fid/kid(州号)/cdk/time + sign，
旧 /api/player 登录与 /api/captcha 验证码接口已下线；若服务端重新要求验证码，
走验证码+ tesseract OCR 兜底重试。
签名密钥只存 data/wos_sign_key.txt(0600)，绝不打印。
"""
import argparse, base64, hashlib, io, json, os, re, subprocess, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # core/ 兄弟脚本
import urllib.request

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root
DATA = os.environ.get("RUINYAN_DATA_DIR") or os.path.join(BASE, "data")
REG_F = os.environ.get("WOS_REDEEM_REGISTRY_PATH") or os.path.join(
    DATA, "wos_redeem_registry.json")
LOG_F = os.path.join(DATA, "wos_redeem_log.jsonl")
KEY_F = os.environ.get("WOS_SIGN_KEY_PATH") or os.path.join(
    DATA, "wos_sign_key.txt")
NAME_CACHE_F = os.path.join(DATA, "wos_game_names.json")
NAME_CACHE_TTL = 24 * 3600  # 游戏昵称缓存1天, 改名后最多晚1天跟上
API = "https://wos-giftcode-api.centurygame.com/api"
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36",
      "Content-Type": "application/json",
      "Origin": "https://wos-giftcode.centurygame.com",
      "Referer": "https://wos-giftcode.centurygame.com/"}


def load_reg():
    try:
        return json.load(open(REG_F))
    except FileNotFoundError:
        return []
    except Exception:
        raise RuntimeError("登记文件损坏，已停下没敢覆盖，找主人处理。")


def save_reg(reg):
    os.makedirs(DATA, exist_ok=True)
    tmp = f"{REG_F}.tmp.{os.getpid()}"
    with open(tmp, "w") as f:
        json.dump(reg, f, ensure_ascii=False, indent=1)
    os.chmod(tmp, 0o600)
    os.replace(tmp, REG_F)


def _load_name_cache():
    try:
        d = json.load(open(NAME_CACHE_F))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save_name_cache(cache):
    try:
        os.makedirs(DATA, exist_ok=True)
        tmp = f"{NAME_CACHE_F}.tmp.{os.getpid()}"
        with open(tmp, "w") as f:
            json.dump(cache, f, ensure_ascii=False)
        os.chmod(tmp, 0o600)
        os.replace(tmp, NAME_CACHE_F)
    except Exception:
        pass  # 缓存写失败不挡登记/兑换


def fetch_game_name(player_id, kid="", fetcher=None):
    """Whiteout Stats 按玩家ID查游戏昵称; 区号对不上不采信(防ID填错串人)。
    fetcher 可注入 mock, 签名同 wos_player.fetch_player。查不到回 ''。"""
    try:
        if fetcher is None:
            import wos_player
            fetcher = wos_player.fetch_player
        player, err = fetcher(str(player_id))
    except Exception:
        return ""
    if err or not isinstance(player, dict):
        return ""
    pkid = str(player.get("kid") or "").strip()
    if kid and pkid and pkid != str(kid).strip():
        return ""
    return str(player.get("nick_name") or "").strip()


def resolve_game_name(entry, fetcher=None, now=None, allow_fetch=True):
    """登记条目 -> 游戏昵称。优先条目里存的 game_nickname(未过期),
    其次本地缓存, 都没有/过期才查 Whiteout Stats 并回写条目+缓存。
    查不到回 ''(汇总回退登记昵称)。allow_fetch=False 时只读本地不联网。"""
    now = time.time() if now is None else now
    pid = str(entry.get("player_id") or "")
    kid = str(entry.get("kid") or "")
    name = str(entry.get("game_nickname") or "").strip()
    at = entry.get("game_name_at") or 0
    if name and now - at < NAME_CACHE_TTL:
        return name
    cache = _load_name_cache()
    c = cache.get(pid) or {}
    cname = str(c.get("name") or "").strip()
    if cname and now - (c.get("at") or 0) < NAME_CACHE_TTL \
            and (not kid or not c.get("kid") or str(c["kid"]) == kid):
        entry["game_nickname"], entry["game_name_at"] = cname, c.get("at") or now
        return cname
    if not allow_fetch:
        return name or cname
    fresh = fetch_game_name(pid, kid, fetcher=fetcher)
    if fresh:
        entry["game_nickname"], entry["game_name_at"] = fresh, now
        cache[pid] = {"name": fresh, "kid": kid, "at": now}
        _save_name_cache(cache)
        return fresh
    return name or cname  # 查不到用旧缓存兜底, 再没有回 ''


def display_name(entry, fetcher=None, allow_fetch=True):
    """汇总称呼: 游戏昵称优先, 查不到回退登记昵称(Discord/QQ名)。"""
    return resolve_game_name(entry, fetcher=fetcher,
                             allow_fetch=allow_fetch) \
        or str(entry.get("nickname") or "").strip()


def sign_payload(data):
    key = os.environ.get("WOS_SIGN_KEY") or open(KEY_F).read().strip()
    s = "&".join(f"{k}={json.dumps(data[k]) if isinstance(data[k], dict) else data[k]}"
                 for k in sorted(data))
    return {"sign": hashlib.md5(f"{s}{key}".encode()).hexdigest(), **data}


def post(path, data, timeout=20):
    req = urllib.request.Request(API + path,
                                 data=json.dumps(sign_payload(data)).encode(),
                                 headers=UA, method="POST")
    proxy = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
    opener = (urllib.request.build_opener(
        urllib.request.ProxyHandler({"https": proxy, "http": proxy}))
        if proxy else urllib.request.build_opener())
    with opener.open(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def ocr_captcha(img_bytes):
    """tesseract OCR 4位验证码：放大+灰度+二值化，多 psm 试。"""
    from PIL import Image, ImageOps
    im = Image.open(io.BytesIO(img_bytes)).convert("L")
    im = ImageOps.autocontrast(im).resize((im.width * 4, im.height * 4),
                                          Image.LANCZOS)
    im = im.point(lambda p: 255 if p > 160 else 0)
    buf = io.BytesIO(); im.save(buf, "PNG")
    for psm in ("7", "8", "6"):
        p = subprocess.run(["tesseract", "stdin", "stdout", "--psm", psm,
                            "-c", "tessedit_char_whitelist="
                            "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"],
                           input=buf.getvalue(), capture_output=True, timeout=30)
        t = re.sub(r"[^A-Za-z0-9]", "", p.stdout.decode("utf-8", "replace"))
        if len(t) == 4:
            return t
    return None


def fetch_captcha(fid):
    """旧验证码接口（已下线时抛错/返回无图）。返回图片 bytes 或 None。"""
    r = post("/captcha", {"fid": fid, "time": int(time.time())})
    d = r.get("data") or {}
    img = d.get("img") or d.get("captcha") or r.get("img")
    if not img:
        return None
    if isinstance(img, str) and img.startswith("data:"):
        img = img.split(",", 1)[1]
    return base64.b64decode(img)


def classify(resp):
    msg = str(resp.get("msg") or resp.get("message") or "").upper()
    code = resp.get("err_code") or resp.get("code")
    if "SUCCESS" in msg or "SAME TYPE" in msg:
        return "success", msg
    if "RECEIVED" in msg or "ALREADY" in msg:
        return "already", msg
    if "TIME ERROR" in msg or "EXPIRED" in msg:
        return "expired", msg
    if "TOO FREQUENT" in msg or code == 40019:
        return "rate_limited", msg
    if "RECHARGE_MONEY" in msg:
        # 多半是氪佬专属码资格不够(项目说明: 氪到一定程度
        # 专属客服给的码, 普通账号兑不了); 可以同轮试几次防偶发误判,
        # 但不无脑补兑: 同轮最多重试2次, 仍失败归 not_eligible, 不跨轮补
        return "recharge_error", "这个码可能是氪佬专属，你的账号兑不了"
    if "TIMEOUT" in msg:
        # 服务器忙时的临时失败(2026-12-19 实测 TIMEOUT RETRY.),
        # 隔一会儿重试通常能成, 不要直接判失败
        return "transient", msg
    if "CAPTCHA" in msg:
        return "captcha", msg
    if "USER INFO" in msg or code == 40020:
        return "wrong_state", "玩家ID与区号对不上"
    if "NOT FOUND" in msg:
        return "bad_code", msg
    if "USED" in msg:
        return "used_up", msg
    return "failed", msg or json.dumps(resp, ensure_ascii=False)[:200]


def redeem_one(entry, code):
    fid, kid = str(entry["player_id"]), str(entry.get("kid") or "")
    if not kid:
        return "failed", "缺区号kid，未登记完整"
    transient_retries = 0
    recharge_retries = 0
    for attempt in range(12):  # 验证码/临时失败/限频共用上限, 各自另有次数封顶
        data = {"fid": fid, "kid": kid, "cdk": code,
                "time": int(time.time())}
        try:
            resp = post("/gift_code", data)
        except Exception as e:
            if transient_retries < 3:
                transient_retries += 1
                time.sleep(10 * transient_retries); continue
            return "failed", f"网络错误 {type(e).__name__}"
        status, detail = classify(resp)
        if status == "recharge_error":
            if recharge_retries < 2:
                recharge_retries += 1
                time.sleep(10 * recharge_retries); continue
            return "not_eligible", detail
        if status == "transient":
            if transient_retries < 3:
                transient_retries += 1
                time.sleep(10 * transient_retries); continue
            return "failed", detail
        if status == "rate_limited":
            if attempt < 9:
                time.sleep(60); continue
            return status, detail
        if status == "captcha" and attempt < 5:
            try:
                img = fetch_captcha(fid)
                cap = ocr_captcha(img) if img else None
            except Exception:
                cap = None
            if not cap:
                time.sleep(3); continue
            data["captcha_code"] = cap
            try:
                resp = post("/gift_code", data)
            except Exception as e:
                return "failed", f"网络错误 {type(e).__name__}"
            status, detail = classify(resp)
            if status == "transient" and transient_retries < 3:
                transient_retries += 1
                time.sleep(10 * transient_retries); continue
            if status == "recharge_error" and recharge_retries < 2:
                recharge_retries += 1
                time.sleep(10 * recharge_retries); continue
            if status != "captcha":
                if status == "transient":
                    return "failed", detail
                if status == "recharge_error":
                    return "not_eligible", detail
                return status, detail
            continue
        return status, detail
    return "failed", "验证码重试超限"


def _identity(a):
    """请求者账号身份(自查匹配用): platform + uid(跨平台主账号哈希)
    + raw_hash(本平台 openid/账号id 哈希)。只存哈希, 不存原始 openid。"""
    ident = {}
    if getattr(a, "platform", ""):
        ident["platform"] = a.platform
    if getattr(a, "uid", ""):
        ident["uid"] = a.uid
    if getattr(a, "raw_hash", ""):
        ident["raw_hash"] = a.raw_hash
    return ident or None


def _merge_identity(entry, ident):
    if not ident:
        return
    idents = entry.get("identities") or []
    if ident not in idents:
        idents.append(ident)
    entry["identities"] = idents


def cmd_register(a):
    if not _identity(a) and not getattr(a, "allow_no_identity", False):
        print("缺请求者身份(--platform/--uid/--raw-hash)，拒绝登记：没身份之后自查查不到。确需无身份登记加 --allow-no-identity")
        return 2
    if not re.fullmatch(r"\d{5,12}", a.player_id):
        print("玩家ID格式不对（应为纯数字）"); return 1
    if a.kid and not re.fullmatch(r"\d{1,6}", a.kid):
        print("区号格式不对（应为纯数字）"); return 1
    reg = load_reg()
    for e in reg:
        if str(e["player_id"]) == a.player_id:
            # 更新/绑身份: 保留原 registered_at, identities 合并去重
            e.update({"nickname": a.nickname, "source_group": a.source,
                      **({"kid": a.kid} if a.kid else {})})
            resolve_game_name(e)  # 登记时尽量存游戏昵称, 汇总不用平台名
            _merge_identity(e, _identity(a))
            save_reg(reg); print(f"已更新登记：{a.nickname}"); return 0
    entry = {"nickname": a.nickname, "player_id": a.player_id,
             "kid": a.kid or "", "source_group": a.source,
             "registered_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    resolve_game_name(entry)  # 登记时尽量存游戏昵称, 查不到汇总再补查
    _merge_identity(entry, _identity(a))
    reg.append(entry)
    save_reg(reg)
    print(f"已登记：{a.nickname}" + ("" if a.kid else "（还缺区号，补上才能兑）"))
    return 0


def cmd_unregister(a):
    reg = [e for e in load_reg()
           if str(e["player_id"]) != a.player_id and e["nickname"] != a.nickname]
    save_reg(reg); print("已取消登记"); return 0


def cmd_list(a):
    reg = load_reg()
    print(f"登记 {len(reg)} 人")
    for e in reg:
        n = len(e.get("identities") or [])
        print(f"- {e['nickname']} {e.get('kid') or '?'}区 来源:{e.get('source_group','')} "
              f"身份:{'已绑'+str(n) if n else '未绑(自查查不到)'}")
    return 0


def cmd_redeem(a):
    reg = load_reg()
    if not reg:
        print("登记表为空，跳过自动兑换"); return 0
    # 汇总称呼用游戏昵称(缓存/补查), 不用 Discord/QQ 平台名; 后4位保留
    names = [display_name(e) for e in reg]
    try:
        save_reg(reg)  # 回写补查到的 game_nickname
    except Exception:
        pass
    results = []
    for i, e in enumerate(reg):
        if i:
            time.sleep(3)
        status, detail = redeem_one(e, a.code)
        rec = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "code": a.code,
               "nickname": names[i], "player_id": e["player_id"],
               "status": status, "detail": detail}
        with open(LOG_F, "a") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        os.chmod(LOG_F, 0o600)
        results.append(rec)
        print(f"{names[i]} ...{str(e['player_id'])[-4:]}: {status} {detail}")
        if status in ("expired", "bad_code", "used_up"):
            print("码本身不可用，停止给其他人兑"); break
    ok = sum(r["status"] == "success" for r in results)
    already = sum(r["status"] == "already" for r in results)
    fail = [r for r in results if r["status"] not in ("success", "already")]
    print(f"汇总：成功{ok} 已兑过{already} 失败{len(fail)}")
    for r in fail:
        print(f"失败 {r['nickname']}: {r['status']} {r['detail']}")
    return 0


def cmd_probe(a):
    """只测接口连通/签名：假ID+假码提交，预期被拒，不给真人兑。"""
    resp = post("/gift_code", {"fid": a.player_id, "kid": a.kid,
                               "cdk": "PROBEINVALIDCODE",
                               "time": int(time.time())})
    print(json.dumps(resp, ensure_ascii=False)[:500])
    return 0


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("register"); r.add_argument("--nickname", required=True)
    r.add_argument("--player-id", required=True); r.add_argument("--kid", default="")
    r.add_argument("--source", required=True)
    r.add_argument("--platform", default=""); r.add_argument("--uid", default="")
    r.add_argument("--raw-hash", default=""); r.add_argument("--allow-no-identity", action="store_true"); r.set_defaults(fn=cmd_register)
    u = sub.add_parser("unregister"); u.add_argument("--nickname", default="")
    u.add_argument("--player-id", default=""); u.set_defaults(fn=cmd_unregister)
    li = sub.add_parser("list"); li.set_defaults(fn=cmd_list)
    rd = sub.add_parser("redeem"); rd.add_argument("--code", required=True)
    rd.set_defaults(fn=cmd_redeem)
    pr = sub.add_parser("probe"); pr.add_argument("--player-id", default="12345678")
    pr.add_argument("--kid", default="340"); pr.set_defaults(fn=cmd_probe)
    a = ap.parse_args()
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
