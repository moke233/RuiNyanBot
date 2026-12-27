#!/usr/bin/env python3
"""/微信登录(专属, 私信指定的人, 2026-12-24)。

主人主动发指令才拉 Agent WeChat 扫码二维码推主人私信(跨平台);
过期再发 /微信登录 即可。掉线重推开关默认关:
  /微信登录            拉二维码(过期可再发)
  /微信登录 状态       看登录/重推状态(不启动登录)
  /微信登录 重推 开|关 掉线自动重推二维码(默认关)
机制只做机制: 没人发指令绝不自动启动登录、不推二维码;
check-repush 供看门狗/cron 调, 重推关时直接 no-op。
路径可用环境变量覆盖(AGENT_WECHAT_DIR/WX_LOGIN_DATA_DIR), 公开仓默认空配置不误跑。
"""
import json, os, subprocess, sys, time
BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("WX_LOGIN_DATA_DIR") or os.path.join(BASE, "data")
CFG = os.path.join(DATA, "wx_login.json")
QR_PNG = os.path.join(DATA, "wx_login_qr.png")
WX_DIR = os.environ.get("AGENT_WECHAT_DIR") or os.path.join(os.path.dirname(BASE), "agent-wechat")
REPUSH_COOLDOWN = 1800  # 掉线重推最短间隔秒, 防刷屏
def _load():
    try:
        with open(CFG, encoding="utf-8") as f: return json.load(f)
    except Exception: return {}
def _save(cfg):
    os.makedirs(DATA, exist_ok=True)
    tmp = CFG + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f: json.dump(cfg, f, ensure_ascii=False, indent=1)
    os.chmod(tmp, 0o600); os.replace(tmp, CFG)
def designated(ctx):
    return bool(ctx.get("is_owner") or ctx.get("rule_break") or ctx.get("from_owner"))
def is_dm(ctx): return ctx.get("group_kind") == "c2c" or not ctx.get("group_key")
def _wx(): return os.path.join(WX_DIR, "wx")
def _dry(): return os.environ.get("WX_LOGIN_DRY_RUN") == "1"
def _status():
    """只读状态, 不启动 daemon/登录。拿不到就说未知, 不猜。"""
    if _dry(): return "dry_run"
    if not os.path.exists(_wx()): return "not_installed"
    try:
        r = subprocess.run([_wx(), "--json", "auth", "status"],
                           capture_output=True, text=True, timeout=20)
        out = (r.stdout + r.stderr).lower()
        if any(k in out for k in ("logged_in", "signed_in", '"online"', "已登录")): return "online"
        if any(k in out for k in ("logged_out", "signed_out", "not_logged", "未登录")): return "offline"
        return "unknown"
    except Exception: return "unknown"
def _start_worker(reason):
    """后台拉码: daemon start + auth login --qr-output, 二维码出来推主人私信。
    只在主人发指令或重推开着且掉线时调用。"""
    if _dry():
        return "dry_run"
    cfg = _load(); cfg["last_qr_at"] = int(time.time()); cfg["last_reason"] = reason; _save(cfg)
    log = open(os.path.join(DATA, "wx_login_worker.log"), "ab")
    subprocess.Popen([sys.executable, os.path.abspath(__file__), "--worker"],
                     cwd=BASE, stdout=log, stderr=log, start_new_session=True)
    return "started"
def _daemon_env():
    """daemon 启动环境: 有 wx_chain_preload.so 就带 LD_PRELOAD 走路由器出口。

    WX_CHAIN_ROUTER 优先环境变量、其次 wx_login.json 的 router 字段,
    都没有就不设(交给 preload 自身默认/fail-closed, 不写死真实地址)。
    明确不设 WX_CHAIN_TUNNEL: 让 preload 自己从 HTTPS_PROXY 解析 host。
    坑(2026-12-25 实测): HTTPS_PROXY 带 userinfo(用户名:密码@host)时
    简单切字符串会把用户名当 host 填进 tunnel, 登录直接失败; preload
    内部已正确去 userinfo, 外面不要再手动提取。"""
    env = dict(os.environ)
    env.pop("WX_CHAIN_TUNNEL", None)
    so = os.path.join(WX_DIR, "wx_chain_preload.so")
    if os.path.exists(so):
        old = env.get("LD_PRELOAD", "")
        if so not in old.split(":"):
            env["LD_PRELOAD"] = (old + ":" + so) if old else so
        router = os.environ.get("WX_CHAIN_ROUTER") or _load().get("router")
        if router:
            env["WX_CHAIN_ROUTER"] = str(router)
        else:
            env.pop("WX_CHAIN_ROUTER", None)
    return env
def _worker():
    os.makedirs(DATA, exist_ok=True)
    for p in (QR_PNG,):
        try: os.remove(p)
        except Exception: pass
    # 已在跑的 daemon 可能没带 preload 占着, 先 stop 再带环境 start;
    # stop 只停进程不登出, 登录态在 data 目录里不受影响。
    subprocess.run([_wx(), "daemon", "stop"], capture_output=True, text=True, timeout=60)
    subprocess.run([_wx(), "daemon", "start"], capture_output=True, text=True,
                   timeout=120, env=_daemon_env())
    proc = subprocess.Popen(
        [_wx(), "--json", "auth", "login", "--strategy", "qr",
         "--qr-output", QR_PNG, "--qr-refresh", "auto", "--max-refreshes", "3",
         "--timeout", "300"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    pushed = set()
    deadline = time.time() + 330
    while time.time() < deadline:
        # 二维码文件出现/刷新(-N 后缀)就推主人私信, 过期刷新自动再推
        cands = [QR_PNG] + [QR_PNG[:-4] + f"-{i}.png" for i in range(1, 4)]
        for p in cands:
            try: sig = (p, int(os.path.getmtime(p)))
            except Exception: continue
            if sig in pushed or os.path.getsize(p) == 0: continue
            pushed.add(sig)
            try:
                sys.path.insert(0, BASE)
                import owner_ops
                # 主人主动指令拉的码: force 绕过 paused 拦截; 重推开着同理(主人已授权)
                owner_ops.notify("qr",
                    "Agent WeChat 登录二维码来了，微信扫码确认登录。过期了发 /微信登录 再拉一张。",
                    file=p, force=True)
            except Exception: pass
        if proc.poll() is not None: break
        time.sleep(2)
    try: proc.wait(timeout=10)
    except Exception:
        try: proc.kill()
        except Exception: pass
    cfg = _load(); cfg["last_login_rc"] = proc.returncode; _save(cfg)
    if proc.returncode == 0:
        try:
            sys.path.insert(0, BASE)
            import owner_ops
            owner_ops.notify("general", "Agent WeChat 登录好了。", force=True)
        except Exception: pass
def check_repush():
    """看门狗/cron 调: 重推关(默认)直接 no-op; 开着且掉线且过冷却才拉码。"""
    cfg = _load()
    if not cfg.get("repush"): return {"ok": True, "status": "repush_off"}
    if _status() == "online": return {"ok": True, "status": "online"}
    if time.time() - cfg.get("last_qr_at", 0) < REPUSH_COOLDOWN:
        return {"ok": True, "status": "cooldown"}
    return {"ok": True, "status": _start_worker("repush")}
def handle(ctx, arg=""):
    if not is_dm(ctx) or not designated(ctx):
        return "这个在私聊里看哦。" if not is_dm(ctx) else "这个暂时只给指定的人看哦。"
    a = (arg or "").strip()
    cfg = _load()
    if a.startswith("重推"):
        rest = a[2:].strip()
        if rest in ("开", "開啟", "开启", "on"):
            cfg["repush"] = True; _save(cfg)
            return "掉线重推已开：Agent WeChat 掉线会自动拉二维码推你私信（半小时最多一次）。"
        if rest in ("关", "關", "关闭", "off"):
            cfg["repush"] = False; _save(cfg)
            return "掉线重推已关：掉线不自动推码，要登录发 /微信登录。"
        return f"掉线重推现在{'开着' if cfg.get('repush') else '关着'}（默认关）。/微信登录 重推 开|关"
    if a in ("状态", "狀態", "status"):
        st = {"online": "已登录", "offline": "未登录/已掉线",
              "not_installed": "没找到 Agent WeChat", "dry_run": "干跑",
              "unknown": "状态拿不到（daemon 可能没在跑）"}[_status()]
        return (f"Agent WeChat：{st}；掉线重推{'开着' if cfg.get('repush') else '关着'}。\n"
                "/微信登录 拉二维码，/微信登录 重推 开|关")
    if a and a not in ("二维码", "二維碼", "再发", "再發", "刷新", "qr"):
        return "用法：/微信登录 拉二维码；/微信登录 状态；/微信登录 重推 开|关（默认关）"
    if not _dry() and not os.path.exists(_wx()):
        return "❌ 没找到 Agent WeChat（agent-wechat/wx），先装好再登录。"
    if _status() == "online":
        return "Agent WeChat 已经登录着，不用扫码。要看状态发 /微信登录 状态。"
    _start_worker("owner_cmd")
    return ("正在拉 Agent WeChat 登录二维码，好了推你私信，微信扫码确认就行。"
            "过期了再发 /微信登录。")
if __name__ == "__main__":
    if sys.argv[1:] == ["--worker"]: _worker()
    elif sys.argv[1:] == ["check-repush"]: print(json.dumps(check_repush(), ensure_ascii=False))
    else: print(handle({"group_kind": "c2c", "is_owner": True}, " ".join(sys.argv[1:])))
