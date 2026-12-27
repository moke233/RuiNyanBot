#!/usr/bin/env python3
"""夺舍隧道单次/持续模式 + QQ 私聊 /夺舍 子菜单 (项目口径)。

夺舍后端本体（go-cqhttp 兼容 OneBot HTTP 接口：只绑 127.0.0.1、
token 鉴权、虚拟联系人管理窗口白名单、积压按会话保留最近30条）
规格见 adapters/onebot/POSSESSION.md，参考实现随适配器开源；
本文件是其配套的隧道开关/子菜单逻辑，不含真实地址与配置。
token 只读本地 data/onebot_token.txt（0600，不入仓）或环境变量
ONEBOT_TOKEN；隧道地址只出现在主人私聊回执里，不写日志。

默认单次: 约60分钟到期自动关, 不推新地址. 持续: 显式开启,
过期自动重连换地址并推主人私聊, 直到手动关.
模式状态落盘 data/onebot_tunnel_mode.json (0600),
adapters/onebot/tunnel/run_pinggy.sh 每轮读它决定重连与推送;
本模块负责开/关/切换与回执文案. 数据目录可由
ONEBOT_TUNNEL_DATA_DIR 覆盖（自测指临时目录）.

多平台夺舍: 平台模式落盘 data/onebot_platform_mode.json (0600),
与 possession_backend.mjs 网关共用, 网关每轮 poll/发送时重读热
生效. 默认 qq; 可切 tg/dc/合并/qq+dc 等组合. 只主人本人: 调用方
dispatch 先核身份, 本模块再按 ctx 复核一层, 普通人/信任名单里
的人一律拦下.
"""
import argparse
import json
import os
import subprocess
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # repo root
DATA = Path(os.environ.get("ONEBOT_TUNNEL_DATA_DIR") or ROOT / "data")
MODE_FILE = DATA / "onebot_tunnel_mode.json"
PLATFORM_MODE_FILE = DATA / "onebot_platform_mode.json"  # 默认平台 (永久, 仅 /夺舍 默认 改)
PLATFORM_SESSION_FILE = DATA / "onebot_platform_session.json"  # 本次临时平台
PLATFORMS = ["qq", "tg", "dc"]
PLATFORM_LABEL = {"qq": "QQ", "tg": "TG", "dc": "DC"}
ADDR_FILE = DATA / "onebot_pinggy_addr.txt"
TOKEN_FILE = DATA / "onebot_token.txt"
SYSTEMCTL = os.environ.get("SYSTEMCTL_BIN") or "systemctl"
SYSTEMD_RUN = os.environ.get("SYSTEMD_RUN_BIN") or "systemd-run"
UNIT = "onebot-pinggy"
STOP_TIMER = "onebot-tunnel-single-stop"
TTL = 3600


def now():
    return int(time.time())


def load_mode():
    try:
        d = json.loads(MODE_FILE.read_text())
        if isinstance(d, dict) and d.get("mode") in ("single", "continuous", "off"):
            return d
    except Exception:
        pass
    return {"mode": "off"}


def save_mode(mode, opened_at=None, expires_at=None, suppress_notify_until=None):
    DATA.mkdir(parents=True, exist_ok=True)
    d = {"mode": mode}
    if opened_at:
        d["opened_at"] = int(opened_at)
    if expires_at:
        d["expires_at"] = int(expires_at)
    if suppress_notify_until:
        d["suppress_notify_until"] = int(suppress_notify_until)
    tmp = MODE_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False))
    os.chmod(tmp, 0o600)
    os.replace(tmp, MODE_FILE)
    try:
        os.chmod(MODE_FILE, 0o600)
    except Exception:
        pass
    return d


def _run(cmd, timeout=30):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout or "").strip()
    except Exception:
        return 1, ""


def tunnel_active():
    if os.environ.get("ONEBOT_TUNNEL_FAKE_ACTIVE"):
        return os.environ["ONEBOT_TUNNEL_FAKE_ACTIVE"] == "1"
    rc, out = _run([SYSTEMCTL, "is-active", UNIT], 10)
    return rc == 0 and out == "active"


def read_addr():
    try:
        return ADDR_FILE.read_text().strip()
    except Exception:
        return ""


def verify_addr(addr):
    if os.environ.get("ONEBOT_TUNNEL_SKIP_VERIFY") == "1":
        return bool(addr)
    if not addr:
        return False
    token = os.environ.get("ONEBOT_TOKEN") or ""
    if not token:
        try:
            token = TOKEN_FILE.read_text().strip()
        except Exception:
            token = ""
    req = urllib.request.Request(
        addr.rstrip("/") + "/get_status",
        headers={"Authorization": "Bearer " + token})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            d = json.loads(r.read().decode())
        return bool(d.get("data", {}).get("online"))
    except Exception:
        return False


def _cancel_stop_timer():
    _run([SYSTEMCTL, "stop", STOP_TIMER + ".timer"], 10)
    _run([SYSTEMCTL, "stop", STOP_TIMER + ".service"], 10)


def _arm_stop_timer(expires_at):
    """单次到期自动关的保险: 即使隧道脚本是旧版/卡住, 到期也停服务.
    新版 run_pinggy.sh 自己也会在单次到期后停, 两边幂等."""
    _cancel_stop_timer()
    delay = max(1, int(expires_at) - now())
    _run([SYSTEMD_RUN, "--unit=" + STOP_TIMER,
          f"--on-active={delay}s", SYSTEMCTL, "stop", UNIT], 15)


def ensure_unit():
    """隧道 unit 按需服务, 不在看门狗常驻安装名单里; VM 换机后
    /etc/systemd/system 里的 unit 会丢, systemctl start 直接失败
    (2026-12-22 实测). 开隧道前自检: 缺失/内容过期就按本机脚本
    路径重写 unit 并 daemon-reload."""
    script = None
    for cand in (ROOT / "tunnel" / "run_pinggy.sh",
                 ROOT / "adapters" / "onebot" / "tunnel" / "run_pinggy.sh"):
        if cand.exists():
            script = cand
            break
    if script is None:
        return False
    unit_text = (
        "[Unit]\n"
        "Description=OneBot plain-HTTP public tunnel (pinggy TCP)\n"
        "After=network.target onebot-http.service\n\n"
        "[Service]\n"
        "EnvironmentFile=/etc/environment\n"
        f"ExecStart=/bin/bash {script}\n"
        "Restart=always\nRestartSec=5\n\n"
        "[Install]\nWantedBy=default.target\n")
    dest = Path(os.environ.get("ONEBOT_UNIT_DIR") or "/etc/systemd/system") \
        / (UNIT + ".service")
    try:
        if dest.exists() and dest.read_text() == unit_text:
            return True
        dest.write_text(unit_text)
    except Exception:
        return False
    _run([SYSTEMCTL, "daemon-reload"], 15)
    return True


def parse_platform_mode(raw):
    s = "".join(str(raw or "").strip().lower().split())
    if s in ("合并", "全部", "all", "qq+tg+dc"):
        return list(PLATFORMS)
    parts = [p for p in s.split("+") if p]
    if not parts or any(p not in PLATFORMS for p in parts):
        return None
    return [p for p in PLATFORMS if p in parts]


def mode_key(platforms):
    return "all" if len(platforms) == 3 else "+".join(platforms)


def mode_label(platforms):
    if len(platforms) == 3:
        return "合并"
    return "+".join(PLATFORM_LABEL[p] for p in platforms)


def load_platform_mode():
    try:
        d = json.loads(PLATFORM_MODE_FILE.read_text())
        raw = "+".join(d["platforms"]) if isinstance(d.get("platforms"), list) \
            else d.get("mode")
        platforms = parse_platform_mode(raw)
        if platforms:
            return platforms
    except Exception:
        pass
    return ["qq"]


def save_platform_mode(platforms, by="qq-private"):
    DATA.mkdir(parents=True, exist_ok=True)
    d = {"mode": mode_key(platforms), "platforms": platforms,
         "updated_at": now(), "updated_by": by}
    tmp = PLATFORM_MODE_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False))
    os.chmod(tmp, 0o600)
    os.replace(tmp, PLATFORM_MODE_FILE)
    try:
        os.chmod(PLATFORM_MODE_FILE, 0o600)
    except Exception:
        pass
    return platforms


def load_session_platform():
    """本次隧道会话的临时平台; 隧道关/单次到期后失效, 回默认."""
    try:
        d = json.loads(PLATFORM_SESSION_FILE.read_text())
        raw = "+".join(d["platforms"]) if isinstance(d.get("platforms"), list) \
            else d.get("mode")
        platforms = parse_platform_mode(raw)
        if not platforms:
            return None
        st = load_mode()
        if st.get("mode") in (None, "off"):
            return None
        exp = int(d.get("expires_at") or 0)
        if exp and now() > exp:
            return None
        return platforms
    except Exception:
        return None


def save_session_platform(platforms, expires_at=None, by="qq-private"):
    DATA.mkdir(parents=True, exist_ok=True)
    d = {"mode": mode_key(platforms), "platforms": platforms,
         "updated_at": now(), "updated_by": by}
    if expires_at:
        d["expires_at"] = int(expires_at)
    tmp = PLATFORM_SESSION_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False))
    os.chmod(tmp, 0o600)
    os.replace(tmp, PLATFORM_SESSION_FILE)
    try:
        os.chmod(PLATFORM_SESSION_FILE, 0o600)
    except Exception:
        pass
    return platforms


def clear_session_platform():
    try:
        PLATFORM_SESSION_FILE.unlink()
    except Exception:
        pass


def effective_platform():
    return load_session_platform() or load_platform_mode()


def platform_status_text():
    sess = load_session_platform()
    default = load_platform_mode()
    if sess:
        return (f"本次 {mode_label(sess)}（临时，关隧道后回默认 "
                f"{mode_label(default)}）")
    return f"{mode_label(default)}（默认）"


def switch_platform(want):
    """临时切换: 只管本次隧道会话, 不改默认. 隧道关着就按目标
    平台单次开启一次; 已开着就切本次会话."""
    platforms = parse_platform_mode(want)
    if not platforms:
        return (f"没这个夺舍模式「{want}」，可切 qq/tg/dc/合并/qq+dc，"
                f"当前{platform_status_text()}。")
    default = load_platform_mode()
    if tunnel_active():
        st = load_mode()
        exp = int(st.get("expires_at") or 0) or None
        if st.get("mode") == "continuous":
            exp = None
        save_session_platform(platforms, exp)
        return (f"本次临时切到 {mode_label(platforms)}，网关热生效不用重启；"
                f"默认仍是 {mode_label(default)}，关隧道后下次 /夺舍 开 回默认。"
                "锐喵CQ 好友/群列表可能要断开重连才刷新；"
                "关着期间攒的消息按每会话最近30条补进来。")
    return open_tunnel("single", platforms)


def set_default_platform(want):
    platforms = parse_platform_mode(want)
    if not platforms:
        return (f"没这个夺舍模式「{want}」，默认可设 qq/tg/dc/合并/qq+dc，"
                f"当前默认 {mode_label(load_platform_mode())}。")
    # 隧道开着且没临时会话时, 先把本次钉在旧有效平台, 改默认只影响下次开
    if tunnel_active() and not load_session_platform():
        st = load_mode()
        exp = None if st.get("mode") == "continuous" \
            else (int(st.get("expires_at") or 0) or None)
        save_session_platform(effective_platform(), exp)
    save_platform_mode(platforms)
    return (f"默认平台已改成 {mode_label(platforms)}，下次 /夺舍 开 按这个开；"
            f"本次{platform_status_text()}。")


def status_line():
    st = load_mode()
    if not tunnel_active():
        return "隧道关"
    mode = st.get("mode")
    if mode == "continuous":
        return "隧道开（持续，过期自动换地址）"
    exp = int(st.get("expires_at") or 0)
    if exp:
        mins = max(0, round((exp - now()) / 60))
        return f"隧道开（单次，约{mins}分钟后自动关）"
    return "隧道开（单次，约60分钟后自动关）"


def submenu_text():
    return "\n".join([
        "夺舍 · 锐喵CQ",
        f"状态：后端待命 · {status_line()} · 平台 {platform_status_text()}",
        "/夺舍 开 — 按默认平台单次开隧道，约60分钟到期自动关，地址发到这里",
        "/夺舍 开 持续 — 按默认平台持续开，过期自动换新地址推你，直到关",
        "/夺舍 关 — 关隧道（临时平台随之失效）",
        "/夺舍 qq/tg/dc/合并/qq+dc — 按目标平台临时开一次/切本次会话，不改默认（关着的平台继续攒，重开每会话补最近30条）",
        "/夺舍 默认 qq/tg/dc/合并 — 改默认平台（永久，下次开生效）",
        "管理联系人：锐喵CQ 好友列表里的「锐喵管理」",
    ])


def open_tunnel(mode, platforms=None):
    """mode: single|continuous. platforms 给定=本次临时平台;
    不给=回默认平台. 返回回执文案 (含地址, 只给主人私聊)."""
    st = load_mode()
    default = load_platform_mode()
    plat_note = (f"本次临时平台 {mode_label(platforms)}（默认仍 "
                 f"{mode_label(default)}，关后下次开回默认）。"
                 if platforms else f"平台 {mode_label(default)}（默认）。")
    if tunnel_active():
        addr = read_addr()
        # 已开着: 只切模式, 不重复开. 单次沿用本轮到期时间.
        opened = int(st.get("opened_at") or now())
        exp = int(st.get("expires_at") or opened + TTL)
        if platforms:
            save_session_platform(platforms,
                                  exp if mode == "single" else None)
        else:
            clear_session_platform()
        if mode == "single":
            save_mode("single", opened, exp)
            _arm_stop_timer(exp)
            mins = max(0, round((exp - now()) / 60))
            return (f"隧道已经开着，已切单次模式，约{mins}分钟后自动关，"
                    f"不会再推新地址。{plat_note}\n锐喵CQ 连这个地址：\n{addr}")
        save_mode("continuous", opened, exp)
        _cancel_stop_timer()
        return (f"隧道已经开着，已切持续模式，过期会自动换新地址推你，"
                f"发 /夺舍 关 停。{plat_note}\n锐喵CQ 连这个地址：\n{addr}")
    # 新开: 先写模式 (抑制脚本首轮重复推送, 地址由本回执给), 再启服务
    opened = now()
    exp = opened + TTL
    save_mode(mode, opened, exp, suppress_notify_until=opened + 180)
    if platforms:
        save_session_platform(platforms, exp if mode == "single" else None)
    else:
        clear_session_platform()
    ensure_unit()
    prev_mtime = ADDR_FILE.stat().st_mtime if ADDR_FILE.exists() else 0
    rc, _ = _run([SYSTEMCTL, "start", UNIT], 30)
    if rc != 0:
        save_mode("off")
        clear_session_platform()
        return "隧道没开起来，服务启动失败，稍后再试一次。"
    addr = ""
    deadline = time.time() + 60
    while time.time() < deadline:
        if ADDR_FILE.exists() and ADDR_FILE.stat().st_mtime > prev_mtime:
            cand = read_addr()
            if cand and verify_addr(cand):
                addr = cand
                break
        time.sleep(2)
    if not addr:
        return ("隧道服务已启动，但地址还没就绪/验证没通，"
                f"{plat_note}等一会儿发 /夺舍 看状态，或再发一次 /夺舍 开。")
    # 地址就绪时间才是本轮起点, 修正到期估算
    opened = now()
    exp = opened + TTL
    save_mode(mode, opened, exp, suppress_notify_until=opened + 180)
    if platforms:
        save_session_platform(platforms, exp if mode == "single" else None)
    if mode == "single":
        _arm_stop_timer(exp)
        return (f"隧道已开（单次），{plat_note}锐喵CQ 连这个地址：\n{addr}\n"
                "约60分钟后自动关，不会再推新地址。")
    _cancel_stop_timer()
    return (f"隧道已开（持续），{plat_note}锐喵CQ 连这个地址：\n{addr}\n"
            "过期会自动换新地址推你，发 /夺舍 关 停。")


def close_tunnel():
    _cancel_stop_timer()
    was = tunnel_active()
    _run([SYSTEMCTL, "stop", UNIT], 30)
    save_mode("off")
    clear_session_platform()
    return "夺舍隧道已关，后端本地待命。想用发 /夺舍 开。" if was \
        else "夺舍隧道本来就关着。想用发 /夺舍 开。"


def handle_arg(arg):
    arg = (arg or "").strip()
    if arg in ("", "状态", "菜单", "帮助"):
        return submenu_text()
    if arg in ("开", "开 单次", "单次"):
        return open_tunnel("single")
    if arg in ("开 持续", "持续", "开 永久", "永久"):
        return open_tunnel("continuous")
    if arg in ("关", "关闭", "停"):
        return close_tunnel()
    # 平台切换主形式 /夺舍 qq (项目口径: 「模式/平台」二字不必加,
    # 参数是平台名与开/关/状态不冲突); /夺舍 平台 qq、/夺舍 模式 qq 别名兼容.
    if arg == "默认" or arg.startswith("默认 "):
        want = arg[2:].strip().lower()
        if not want:
            return (f"默认平台：{mode_label(load_platform_mode())}；"
                    f"本次{platform_status_text()}。"
                    "改默认发 /夺舍 默认 qq、/夺舍 默认 dc 等。")
        return set_default_platform(want)
    want = arg.lower()
    for prefix in ("平台", "模式"):
        if want.startswith(prefix):
            want = want[len(prefix):].strip()
            break
    if parse_platform_mode(want):
        return switch_platform(want)
    if arg.startswith(("平台", "模式")) and not want:
        return (f"当前平台{platform_status_text()}。"
                "发 /夺舍 qq、/夺舍 tg、/夺舍 dc、/夺舍 合并 或 /夺舍 qq+dc "
                "临时开一次/切本次；改默认发 /夺舍 默认 dc。")
    return "没听懂这个夺舍指令。\n" + submenu_text()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("action", nargs="?", default="cmd")
    p.add_argument("--ctx", default="{}")
    p.add_argument("--arg", default="")
    a = p.parse_args()
    # 主人闸门复核 (dispatch 已核一层): ctx 带身份字段时必须对得上,
    # 普通人/信任名单里的人一律拦. 无 ctx 的本地手动调用放行.
    try:
        ctx = json.loads(a.ctx or "{}")
    except Exception:
        ctx = {}
    if isinstance(ctx, dict) and ctx:
        if "from_owner" in ctx and not ctx.get("from_owner"):
            print(json.dumps({"ok": True, "text": "这个暂时只给指定的人用哦。"},
                             ensure_ascii=False))
            return
        raw_id = ctx.get("raw_id")
        if raw_id:
            try:
                allow = json.loads((DATA / "allow.json").read_text())
                owners = allow.get("owner_openids") or []
            except Exception:
                owners = []
            if owners and raw_id not in owners:
                print(json.dumps({"ok": True, "text": "这个暂时只给指定的人用哦。"},
                                 ensure_ascii=False))
                return
    print(json.dumps({"ok": True, "text": handle_arg(a.arg)},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
