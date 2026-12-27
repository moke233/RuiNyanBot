#!/usr/bin/env python3
"""主人跨平台通知 + 新群批准 + 专属运维命令(2026-12-24)。

1) notify(): 扫码登录/持续夺舍新地址/源挂/验证码/批准新群等主人通知,
   QQ/TG/DC/微信能发哪边发哪边(各桥既有主人私信出口), 不只 QQ。
   微信小号 paused.flag 存在时扫码类通知全渠道拦截(不改走其他渠道推码)。
   日志只记 kind/平台/状态, 不记正文(可能含地址/口令)。
2) 新群批准: 被拉进未批准群 register_group() 登记并私信主人附平台/群名,
   主人私信 /批准群 <编号> 或 /拒绝群 <编号>; 没批准群里安静(各桥原口径)。
3) 专属命令(私信指定的人): /信任名单 /重启桥接 /清缓存 /备份导出 /怼人目标。
纯本地可跑; 路径可用环境变量覆盖(OWNER_OPS_DATA_DIR 等), 公开仓默认空配置不误跑。
"""
import hashlib, json, os, shutil, subprocess, sys, tarfile, time
BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(BASE)
DATA = os.environ.get("OWNER_OPS_DATA_DIR") or os.path.join(BASE, "data")
def _p(env, *parts): return os.environ.get(env) or os.path.join(*parts)
QQ_DIR = _p("QQ_BRIDGE_DIR", BASE if os.path.exists(os.path.join(BASE, "qq.mjs")) else os.path.join(ROOT, "qq-bridge"))
TG_DIR = _p("TG_BRIDGE_DIR", ROOT, "telegram-bridge")
DC_DIR = _p("DC_BRIDGE_DIR", ROOT, "discord-bridge")
WX_DIR = _p("WX_BRIDGE_DIR", ROOT, "wechat-bridge")
APPROVALS = os.path.join(DATA, "group_approvals.json")
LOG = os.path.join(DATA, "owner_notify_log.jsonl")
KINDS = {"qr": "扫码登录", "possession": "持续夺舍", "source_down": "源挂了",
         "captcha": "验证码", "group_approve": "批准新群", "general": "通知"}
def _load(path, default):
    try:
        with open(path, encoding="utf-8") as f: return json.load(f)
    except Exception: return default
def _save(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f: json.dump(obj, f, ensure_ascii=False, indent=1)
    os.chmod(tmp, 0o600); os.replace(tmp, path)
def designated(ctx):
    return bool(ctx.get("is_owner") or ctx.get("rule_break") or ctx.get("from_owner"))
def is_dm(ctx): return ctx.get("group_kind") == "c2c" or (not ctx.get("group_key") and ctx.get("group_kind") in (None, "", "c2c"))
def _log(kind, platform, status):
    try:
        os.makedirs(DATA, exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": int(time.time()), "kind": kind,
                                "platform": platform, "status": status}) + "\n")
    except Exception: pass
def _run(cmd, text, timeout=60):
    if os.environ.get("OWNER_NOTIFY_DRY_RUN") == "1":
        return "dry_run"
    try:
        r = subprocess.run(cmd, input=text, capture_output=True, text=True, timeout=timeout)
        out = (r.stdout or "").strip()
        try:
            st = json.loads(out.splitlines()[-1]).get("status", "")
        except Exception: st = ""
        if st in ("sent", "ok", "dry_run"): return "sent"
        if st: return st[:40]
        return "sent" if r.returncode == 0 else f"exit{r.returncode}"
    except subprocess.TimeoutExpired: return "timeout_uncertain"
    except Exception as e: return type(e).__name__
def _senders(text, file=None, force=False):
    """各平台主人私信出口; 没配/没绑定就跳过(能发哪边发哪边)。"""
    out = []
    if os.path.exists(os.path.join(QQ_DIR, "qq.mjs")):
        cmd = ["node", os.path.join(QQ_DIR, "qq.mjs"), "notify-owner"]
        if file: cmd += ["--file", file]
        if force: cmd += ["--owner-initiated"]
        out.append(("qq", cmd))
    cred = _load(os.path.join(TG_DIR, "data", "credentials.json"), {})
    if cred.get("owner_id") and os.path.exists(os.path.join(TG_DIR, "telegram.py")):
        out.append(("tg", [sys.executable, os.path.join(TG_DIR, "telegram.py"),
                           "send-chat", str(cred["owner_id"])]))
    allow = _load(os.path.join(DC_DIR, "data", "allow.json"), {})
    if allow.get("owner_id") and os.path.exists(os.path.join(DC_DIR, "discord.mjs")):
        out.append(("dc", ["node", os.path.join(DC_DIR, "discord.mjs"), "send"]))
    if os.path.exists(os.path.join(WX_DIR, "ilink.py")) and \
            os.path.exists(os.path.join(WX_DIR, "data", "session.json")):
        cmd = [sys.executable, os.path.join(WX_DIR, "ilink.py"),
               "send-media" if file else "send"]
        if file: cmd += ["--file", file]
        out.append(("wx", cmd))
    return out
def notify(kind, text, file=None, platforms=None, force=False):
    # force=主人主动指令拉的(如/微信登录), 绕过 paused 拦截; 自动催扫码仍拦
    kind = kind if kind in KINDS else "general"
    if kind == "qr" and not force and os.path.exists(os.path.join(ROOT, "wechat-desktop", "paused.flag")):
        _log(kind, "-", "blocked_wechat_paused")
        return {"ok": False, "status": "blocked_wechat_paused", "results": {}}
    cfg = _load(os.path.join(DATA, "owner_notify.json"), {})
    want = platforms or cfg.get("platforms") or ["qq", "tg", "dc", "wx"]
    results = {}
    for plat, cmd in _senders(text, file, force):
        if plat not in want: continue
        # 图片只 QQ/微信出口支持; TG/DC 发文字说明, 不丢通知
        results[plat] = _run(cmd, text)
        _log(kind, plat, results[plat])
    return {"ok": any(v in ("sent", "dry_run") for v in results.values()),
            "kind": kind, "results": results}
# ---------------- 新群批准 ----------------
def _gid(platform, key):
    return hashlib.sha256(f"{platform}:{key}".encode()).hexdigest()[:8]
def register_group(platform, key, name="", notify_owner=True):
    key = str(key or "").strip()
    if not key: return {"ok": False, "error": "no key"}
    store = _load(APPROVALS, {"pending": []})
    gid = _gid(platform, key)
    for e in store["pending"]:
        if e["id"] == gid:
            e["count"] = e.get("count", 1) + 1; e["last_at"] = int(time.time())
            if name: e["name"] = name
            _save(APPROVALS, store)
            return {"ok": True, "id": gid, "new": False}
    entry = {"id": gid, "platform": platform, "key": key, "name": name or "",
             "ts": int(time.time()), "count": 1, "status": "pending"}
    store["pending"].append(entry); _save(APPROVALS, store)
    if notify_owner:
        plat = {"qq": "QQ", "tg": "Telegram", "dc": "Discord", "wx": "微信"}.get(platform, platform)
        notify("group_approve",
               f"被拉进未批准的{plat}群「{name or '群名拿不到'}」，还没开始服务。\n"
               f"批准发 /批准群 {gid}，拒绝发 /拒绝群 {gid}（私信发就行）。")
    return {"ok": True, "id": gid, "new": True}
def _apply_approve(entry):
    plat, key = entry["platform"], entry["key"]
    try:
        if plat == "qq":
            p = os.path.join(QQ_DIR, "data", "allow.json"); a = _load(p, {})
            a.setdefault("approved_groups", [])
            if key not in a["approved_groups"]: a["approved_groups"].append(key)
            _save(p, a)
        elif plat == "tg":
            p = os.path.join(TG_DIR, "data", "allow.json"); a = _load(p, {})
            a.setdefault("approved_chats", [])
            k = int(key)
            if k not in a["approved_chats"]: a["approved_chats"].append(k)
            _save(p, a)
        elif plat == "dc":
            p = os.path.join(DC_DIR, "data", "allow.json"); a = _load(p, {})
            a.setdefault("approved_channels", [])
            if str(key) not in [str(x) for x in a["approved_channels"]]:
                a["approved_channels"].append(str(key))
            _save(p, a)
    except Exception as e:
        return f"批准记录好了，但写{plat}批准名单失败（{type(e).__name__}），稍后再试一次。"
    return ""
def handle_approval(ctx, arg, action):
    if not is_dm(ctx): return "这个在私聊里处理，群里不聊这个。"
    if not designated(ctx): return "这个暂时只给指定的人用哦。"
    store = _load(APPROVALS, {"pending": []})
    pend = [e for e in store["pending"] if e.get("status") == "pending"]
    if action == "list":
        if not pend: return "没有待批准的新群。"
        lines = ["待批准新群："]
        for e in pend:
            lines.append(f"· {e['platform']}「{e.get('name') or '群名拿不到'}」"
                         f" /批准群 {e['id']} /拒绝群 {e['id']}")
        return "\n".join(lines)
    gid = (arg or "").strip().split()[0] if (arg or "").strip() else ""
    if not gid and len(pend) == 1: gid = pend[0]["id"]
    hit = next((e for e in pend if e["id"] == gid), None)
    if not hit:
        return "没找到这个编号，发 /待批准群 看列表。" if gid else \
            "有多个待批准，发 /待批准群 看编号再批准。"
    hit["status"] = "approved" if action == "approve" else "rejected"
    hit["decided_at"] = int(time.time()); _save(APPROVALS, store)
    if action == "reject":
        return f"好，{hit['platform']}群「{hit.get('name') or hit['id']}」不批准，继续安静。"
    err = _apply_approve(hit)
    return err or f"批准了，{hit['platform']}群「{hit.get('name') or hit['id']}」开始服务。"
# ---------------- 专属运维命令 ----------------
def _trusted_path(): return os.path.join(DATA, "trusted_users.json")
def handle_trusted(ctx, arg):
    parts = (arg or "").strip().split()
    data = _load(_trusted_path(), {"trusted": []})
    trusted = data.get("trusted") or []
    if not parts or parts[0] in ("列表", "list"):
        if not trusted: return "信任名单是空的。加人：/信任名单 加 <昵称>（账号标识在群记录里对上才生效）"
        return "信任名单：\n" + "\n".join(
            f"· {t.get('name') or '未命名'}" for t in trusted) + \
            "\n加：/信任名单 加 <昵称>　删：/信任名单 删 <昵称>"
    if parts[0] in ("加", "添加", "add") and len(parts) > 1:
        name = parts[1]
        if any(t.get("name") == name for t in trusted): return f"「{name}」已经在信任名单里了。"
        # 账号标识靠群记录昵称解析(同 diss resolve), 对不上不硬加防冒充
        hashes = []
        try:
            sys.path.insert(0, BASE); import diss
            hashes = list(diss.resolve_nickname(name) or [])
        except Exception: pass
        if len(hashes) != 1:
            return f"群记录里叫「{name}」的账号候选{len(hashes)}个，对不上不硬加，确认是哪个群的谁再说。"
        trusted.append({"name": name, "uid_hash": hashes[0],
                        "scope": "专属命令增删(2026-12-24)", "added_at": int(time.time())})
        data["trusted"] = trusted; _save(_trusted_path(), data)
        return f"「{name}」加进信任名单了。"
    if parts[0] in ("删", "删除", "remove", "del") and len(parts) > 1:
        name = parts[1]; before = len(trusted)
        data["trusted"] = [t for t in trusted if t.get("name") != name]
        if len(data["trusted"]) == before: return f"信任名单里没有「{name}」。"
        _save(_trusted_path(), data); return f"「{name}」从信任名单删了。"
    return "用法：/信任名单（看）/信任名单 加 <昵称>/信任名单 删 <昵称>"
BRIDGES = {"qq": "qq-bridge", "tg": "telegram-bridge", "dc": "discord-bridge",
           "微信": "wechat-bridge", "wx": "wechat-bridge"}
def handle_restart(ctx, arg):
    name = (arg or "").strip().lower()
    targets = [BRIDGES[name]] if name in BRIDGES else list(dict.fromkeys(BRIDGES.values()))
    if name and name not in BRIDGES:
        return "用法：/重启桥接（全部）或 /重启桥接 qq|tg|dc|微信"
    if os.environ.get("OWNER_OPS_DRY_RUN") == "1":
        return "（演练）会重启：" + "、".join(targets)
    done, fail = [], []
    for unit in targets:
        try:
            r = subprocess.run(["systemctl", "restart", unit],
                               capture_output=True, text=True, timeout=60)
            (done if r.returncode == 0 else fail).append(unit)
        except Exception: fail.append(unit)
    return ("重启好了：" + "、".join(done) if done else "") + \
           ("\n没重启成：" + "、".join(fail) + "（看门狗会兜底拉起）" if fail else "")
CACHE_PATTERNS = ("*_cache.json", "caps_cache.json", "image_reuse_index.json")
def handle_clear_cache(ctx, arg):
    import glob
    freed, n = 0, 0
    for pat in CACHE_PATTERNS:
        for p in glob.glob(os.path.join(DATA, pat)):
            try:
                freed += os.path.getsize(p); os.remove(p); n += 1
            except Exception: pass
    for d in ("__pycache__",):
        p = os.path.join(BASE, d)
        if os.path.isdir(p):
            shutil.rmtree(p, ignore_errors=True); n += 1
    return f"缓存清了（{n}项，约{freed//1024}KB），下次用会自动重建。"
def handle_backup(ctx, arg):
    out_dir = os.path.join(DATA, "backups"); os.makedirs(out_dir, exist_ok=True)
    name = f"backup-{time.strftime('%Y%m%d%H%M%S')}.tar.gz"
    path = os.path.join(out_dir, name)
    skip = ("credentials", "cookie", "token", "secret", "session", "allow.json",
            "diss_config", "trusted_users", "backups", "chatlog", "queue")
    count = 0
    with tarfile.open(path, "w:gz") as tar:
        for root, dirs, files in os.walk(DATA):
            dirs[:] = [d for d in dirs if not any(s in d.lower() for s in skip)]
            for fn in files:
                if any(s in fn.lower() for s in skip): continue
                if not fn.endswith((".json", ".md", ".txt")): continue
                full = os.path.join(root, fn)
                tar.add(full, arcname=os.path.relpath(full, DATA)); count += 1
    os.chmod(path, 0o600)
    return (f"备份导出好了：data/backups/{name}（{count}个配置/状态文件，"
            "不含凭证/名单/聊天记录）。")
def handle_diss_target(ctx, arg):
    parts = (arg or "").strip().split()
    sys.path.insert(0, BASE)
    try: import diss
    except Exception: return "怼人模块没找到。"
    cfg = diss.load(); targets = cfg.get("targets") or []
    if not parts or parts[0] in ("列表", "list"):
        names = "、".join(t.get("nickname", "?") for t in targets) or "（空）"
        return f"怼人目标：{names}\n添加：/怼人目标 添加 <昵称>　删除：/怼人目标 删除 <昵称>"
    if parts[0] in ("加", "添加", "add") and len(parts) > 1:
        r = subprocess.run([sys.executable, os.path.join(BASE, "diss.py"),
                            "add-target", parts[1]], capture_output=True, text=True, timeout=30)
        try: return json.loads(r.stdout.strip().splitlines()[-1]).get("text") or \
                    json.loads(r.stdout.strip().splitlines()[-1]).get("error", "没加上。")
        except Exception: return "没加上，群记录里对不上这个昵称。"
    if parts[0] in ("删", "删除", "remove", "del") and len(parts) > 1:
        r = subprocess.run([sys.executable, os.path.join(BASE, "diss.py"),
                            "remove-target", parts[1]], capture_output=True, text=True, timeout=30)
        try:
            d = json.loads(r.stdout.strip().splitlines()[-1])
            return d.get("text") or d.get("error", "没删掉。")
        except Exception: return "没删掉。"
    return "用法：/怼人目标（看）/怼人目标 添加 <昵称>/怼人目标 删除 <昵称>"
def handle(ctx, cmd, arg):
    if not is_dm(ctx): return "这个在私聊里设置，群里不聊这个。"
    if not designated(ctx): return "这个暂时只给指定的人用哦。"
    if cmd in ("批准群",): return handle_approval(ctx, arg, "approve")
    if cmd in ("拒绝群",): return handle_approval(ctx, arg, "reject")
    if cmd in ("待批准群", "新群批准"): return handle_approval(ctx, arg, "list")
    if cmd == "信任名单": return handle_trusted(ctx, arg)
    if cmd == "重启桥接": return handle_restart(ctx, arg)
    if cmd == "清缓存": return handle_clear_cache(ctx, arg)
    if cmd == "备份导出": return handle_backup(ctx, arg)
    if cmd == "怼人目标": return handle_diss_target(ctx, arg)
    if cmd in ("怼人形式", "怼人冷却", "怼人文案池","怼人文案", "怼人开关", "怼人关键词"):
        sys.path.insert(0, BASE)
        try:
            import diss as _diss
            return _diss.handle_fixed_command(cmd, arg)
        except Exception:
            return "怼人模块没找到。"
    return "没这个专属命令。"
def main():
    import argparse
    p = argparse.ArgumentParser(); sub = p.add_subparsers(dest="cmd", required=True)
    n = sub.add_parser("notify"); n.add_argument("--kind", default="general")
    n.add_argument("--file", default=None); n.add_argument("--platforms", default="")
    r = sub.add_parser("register-group"); r.add_argument("--platform", required=True)
    r.add_argument("--key", required=True); r.add_argument("--name", default="")
    r.add_argument("--no-notify", action="store_true")
    a = p.parse_args()
    if a.cmd == "notify":
        text = sys.stdin.read().strip()
        print(json.dumps(notify(a.kind, text, a.file,
                                [x for x in a.platforms.split(",") if x] or None),
                         ensure_ascii=False))
    else:
        print(json.dumps(register_group(a.platform, a.key, a.name, not a.no_notify),
                         ensure_ascii=False))
if __name__ == "__main__":
    main()
