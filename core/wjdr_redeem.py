#!/usr/bin/env python3
"""无尽冬日自动兑换（复用寒霜 wos_redeem 框架，官方兑换中心接口）。

官方兑换中心 https://wjdr-giftcode.wjdr.cn/ 表单：角色ID+王国+兑换码，
不用登录。后端 https://wjdr-giftcode-api.campfiregames.cn/api
POST /gift_code（fid/kid/cdk/time + sign，form-urlencoded），
与寒霜同构；验证码只在服务端要求时出现（err_code 40102 触发 /captcha，
40100 为验证码状态），走 tesseract OCR 兜底（复用 wos_redeem.ocr_captcha）。
签名密钥只存 data/wjdr_sign_key.txt(0600)，绝不打印。
只兑群里公开报过角色ID+王国并明确要求自动兑换的人（登记表为准）；
私聊登记只放行主人/信任名单且须带游戏名，兼顾寒霜+无尽的群
没带游戏名先追问选哪个、不猜（登记入口在桥接层，本脚本只认登记表）。
凭证不入仓：签名密钥只存本地文件/环境变量，登记表 0600。
"""
import argparse, base64, hashlib, json, os, re, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # core/ 兄弟脚本(wos_redeem)
import urllib.error, urllib.parse, urllib.request

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root
DATA = os.environ.get("RUINYAN_DATA_DIR") or os.path.join(BASE, "data")
REG_F = os.environ.get("WJDR_REDEEM_REGISTRY_PATH") or os.path.join(
    DATA, "wjdr_redeem_registry.json")
LOG_F = os.path.join(DATA, "wjdr_redeem_log.jsonl")
KEY_F = os.environ.get("WJDR_SIGN_KEY_PATH") or os.path.join(
    DATA, "wjdr_sign_key.txt")
API = "https://wjdr-giftcode-api.campfiregames.cn/api"
# 请求头须带完整浏览器 UA/Accept，缺了服务端会挂起不回（2026-12-20 实测）
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/131.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Content-Type": "application/x-www-form-urlencoded",
    "Origin": "https://wjdr-giftcode.wjdr.cn",
    "Referer": "https://wjdr-giftcode.wjdr.cn/",
}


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


def sign_payload(data):
    key = os.environ.get("WJDR_SIGN_KEY") or open(KEY_F).read().strip()
    s = "&".join(
        f"{k}={json.dumps(data[k], ensure_ascii=False) if isinstance(data[k], dict) else urllib.parse.quote(str(data[k]), safe='')}"
        for k in sorted(data))
    return {"sign": hashlib.md5(f"{s}{key}".encode()).hexdigest(), **data}


def post(path, data, timeout=25):
    req = urllib.request.Request(
        API + path,
        data=urllib.parse.urlencode(sign_payload(data)).encode(),
        headers=HEADERS, method="POST")
    proxy = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
    opener = (urllib.request.build_opener(
        urllib.request.ProxyHandler({"https": proxy, "http": proxy}))
        if proxy else urllib.request.build_opener())
    try:
        with opener.open(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        try:
            return json.loads(body)
        except Exception:
            raise RuntimeError(f"HTTP {e.code}")


# err_code -> (status, 大白话说明)；文案据官方兑换中心 errorMsgMap
# （2026-12-20 从页面公开资源核对）。status 与寒霜共用一套，
# codes_watch 汇总文案按游戏区分标题。
ERR_MAP = {
    20000: ("success", "兑换成功，奖励发到游戏邮箱"),
    40001: ("wrong_state", "未找到该角色ID，ID或王国对不上"),
    40020: ("wrong_state", "角色信息不正确，ID或王国对不上"),
    40009: ("wrong_state", "请先登录对应的角色再兑换（角色信息对不上）"),
    40008: ("already", "已领取过这个礼包"),
    40011: ("already", "同类型兑换码只能兑换一次"),
    40007: ("expired", "超出兑换时间，码已过期"),
    40005: ("used_up", "超出领取次数"),
    40014: ("bad_code", "兑换码不存在，检查大小写"),
    40006: ("not_eligible", "大熔炉等级不够"),
    40017: ("not_eligible", "账号暂不符合兑换要求"),
    40012: ("not_eligible", "账号注册时长不满足要求"),
    40018: ("not_eligible", "这个码仅限已开通管家服务的账号（氪佬专属），兑不了"),
    40002: ("rate_limited", "请求过于频繁"),
    40019: ("rate_limited", "操作过于频繁"),
    40004: ("transient", "服务器繁忙"),
    40101: ("transient", "服务器繁忙"),
    40016: ("success", "服务器繁忙，奖励将稍后发送"),
    40102: ("captcha", "需要验证码"),
    40103: ("captcha", "验证码错误"),
    40100: ("captcha", "验证码刷新过于频繁"),
    40015: ("failed", "兑换码未知错误"),
    40003: ("bad_code", "兑换码为空"),
}


def classify(resp):
    code = resp.get("err_code")
    if code in ERR_MAP:
        status, detail = ERR_MAP[code]
        if code == 40006:
            tips = ((resp.get("data") or {}).get("tips")
                    if isinstance(resp.get("data"), dict) else None)
            if tips:
                detail = f"大熔炉到达{tips}级才可使用"
        return status, detail
    msg = str(resp.get("msg") or resp.get("message") or "")
    if "SUCCESS" in msg.upper():
        return "success", msg
    return "failed", msg or json.dumps(resp, ensure_ascii=False)[:200]


def fetch_captcha(fid):
    """服务端要求验证码时取图。返回图片 bytes 或 None。"""
    r = post("/captcha", {"fid": fid, "time": int(time.time())})
    d = r.get("data") or {}
    img = d.get("img") or d.get("captcha") or r.get("img") \
        if isinstance(d, dict) else None
    if not img:
        return None
    if isinstance(img, str) and img.startswith("data:"):
        img = img.split(",", 1)[1]
    return base64.b64decode(img)


def redeem_one(entry, code):
    fid, kid = str(entry["player_id"]), str(entry.get("kid") or "")
    if not kid:
        return "failed", "缺王国kid，未登记完整"
    transient_retries = 0
    captcha_tries = 0
    captcha_code = ""
    for attempt in range(12):
        data = {"fid": fid, "kid": kid, "cdk": code,
                "time": int(time.time())}
        if captcha_code:
            data["captcha_code"] = captcha_code
        try:
            resp = post("/gift_code", data)
        except Exception as e:
            if transient_retries < 3:
                transient_retries += 1
                time.sleep(10 * transient_retries)
                continue
            return "failed", f"网络错误 {type(e).__name__}"
        status, detail = classify(resp)
        if status == "transient":
            if transient_retries < 3:
                transient_retries += 1
                time.sleep(10 * transient_retries)
                continue
            return "failed", detail
        if status == "rate_limited":
            if attempt < 9:
                time.sleep(60)
                continue
            return status, detail
        if status == "captcha":
            if captcha_tries >= 5:
                return "failed", "验证码重试超限"
            captcha_tries += 1
            try:
                import wos_redeem
                img = fetch_captcha(fid)
                cap = wos_redeem.ocr_captcha(img) if img else None
            except Exception:
                cap = None
            if not cap:
                time.sleep(3)
                continue
            captcha_code = cap
            continue
        return status, detail
    return "failed", "重试超限"


def _identity(a):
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
        print("角色ID格式不对（应为纯数字）")
        return 1
    if a.kid and not re.fullmatch(r"\d{1,6}", a.kid):
        print("王国格式不对（应为纯数字）")
        return 1
    reg = load_reg()
    for e in reg:
        if str(e["player_id"]) == a.player_id:
            e.update({"nickname": a.nickname, "source_group": a.source,
                      **({"kid": a.kid} if a.kid else {})})
            _merge_identity(e, _identity(a))
            save_reg(reg)
            print(f"已更新无尽登记：{a.nickname}")
            return 0
    entry = {"nickname": a.nickname, "player_id": a.player_id,
             "kid": a.kid or "", "source_group": a.source,
             "registered_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    _merge_identity(entry, _identity(a))
    reg.append(entry)
    save_reg(reg)
    print(f"已登记无尽：{a.nickname}" + ("" if a.kid else "（还缺王国，补上才能兑）"))
    return 0


def cmd_unregister(a):
    reg = [e for e in load_reg()
           if str(e["player_id"]) != a.player_id and e["nickname"] != a.nickname]
    save_reg(reg)
    print("已取消无尽登记")
    return 0


def cmd_list(a):
    reg = load_reg()
    print(f"无尽登记 {len(reg)} 人")
    for e in reg:
        n = len(e.get("identities") or [])
        print(f"- {e['nickname']} 王国{e.get('kid') or '?'} 来源:{e.get('source_group','')} "
              f"身份:{'已绑'+str(n) if n else '未绑(自查查不到)'}")
    return 0


def cmd_redeem(a):
    reg = load_reg()
    if not reg:
        print("无尽登记表为空，跳过自动兑换")
        return 0
    results = []
    for i, e in enumerate(reg):
        if i:
            time.sleep(3)
        # 无尽无公开昵称查询接口，称呼用登记昵称+ID后4位
        name = str(e.get("nickname") or "").strip()
        status, detail = redeem_one(e, a.code)
        rec = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "code": a.code,
               "nickname": name, "player_id": e["player_id"],
               "status": status, "detail": detail}
        with open(LOG_F, "a") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        os.chmod(LOG_F, 0o600)
        results.append(rec)
        print(f"{name} ...{str(e['player_id'])[-4:]}: {status} {detail}")
        if status in ("expired", "bad_code", "used_up"):
            print("码本身不可用，停止给其他人兑")
            break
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
    print("classify:", classify(resp))
    return 0


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("register")
    r.add_argument("--nickname", required=True)
    r.add_argument("--player-id", required=True)
    r.add_argument("--kid", default="")
    r.add_argument("--source", required=True)
    r.add_argument("--platform", default="")
    r.add_argument("--uid", default="")
    r.add_argument("--raw-hash", default="")
    r.add_argument("--allow-no-identity", action="store_true")
    r.set_defaults(fn=cmd_register)
    u = sub.add_parser("unregister")
    u.add_argument("--nickname", default="")
    u.add_argument("--player-id", default="")
    u.set_defaults(fn=cmd_unregister)
    li = sub.add_parser("list")
    li.set_defaults(fn=cmd_list)
    rd = sub.add_parser("redeem")
    rd.add_argument("--code", required=True)
    rd.set_defaults(fn=cmd_redeem)
    pr = sub.add_parser("probe")
    pr.add_argument("--player-id", default="000000")
    pr.add_argument("--kid", default="0")
    pr.set_defaults(fn=cmd_probe)
    a = ap.parse_args()
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
