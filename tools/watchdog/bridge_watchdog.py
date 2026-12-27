#!/usr/bin/env python3
"""跨渠道看门狗：每分钟巡检各桥接健康，掉线自动重启，只在状态变化时喊人。

为什么需要它（实测教训）：
- 桥接进程活着 ≠ 在线：网关断了、心跳还在刷，群里就是没反应。
  所以健康判断要看网关连接状态，不能只看进程/心跳文件。
- QQ 官方机器人会回落沙箱环境：网关连着、健康看着正常，但群事件
  收不到。检测 api_base 是沙箱时，节流重启逼它重试正式环境。
- 机器更换/重启后 /etc/systemd/system 里的 unit 会丢，服务静默消失。
  重启前先从 workspace 里的 unit 文件重装，unit 自愈。
- 机器切换会造成短暂抖动，掉线先自动重启自愈，持续掉线超过
  10 分钟才喊人，恢复了只在报过警时才报恢复，防刷屏。

用法：
  cp watchdog_config.example.json watchdog_config.json  # 改成自己的
  python3 bridge_watchdog.py --config watchdog_config.json
  python3 bridge_watchdog.py --config watchdog_config.json --dry-run

输出一行：quiet（无事）或 WAKE <说明>（状态变化，需要喊人/agent）。
外层脚本（bridge-watchdog.sh / systemd timer / cron）负责每分钟跑一次，
看到 WAKE 再通知。配置格式见 watchdog_config.example.json 与 README.md。
"""
import argparse
import json
import pathlib
import subprocess
import sys
import time

DEFAULTS = {
    "state_dir": "~/.local/state/bridge-watchdog",
    "heartbeat_max_age_secs": 180,
    "poll_max_age_secs": 600,
    "restart_wait_secs": 6,
    "alert_after_secs": 600,       # 持续掉线多久才喊人
    "alert_repeat_secs": 7200,     # 重复报警最小间隔
    "sandbox_retry_interval_secs": 300,  # 沙箱回落重试节流，防限频
}


def run(cmd, timeout=20):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.stdout.strip()
    except Exception:
        return ""


def health_json(cmd):
    """health 命令约定：stdout 最后一行是 JSON。"""
    out = run(cmd)
    try:
        return json.loads(out.splitlines()[-1]) if out else {}
    except Exception:
        return {}


def expand(p):
    return str(pathlib.Path(p).expanduser()) if p else p


class Watchdog:
    def __init__(self, cfg, dry_run=False):
        self.cfg = {**DEFAULTS, **cfg}
        self.dry_run = dry_run
        self.state_dir = pathlib.Path(expand(self.cfg["state_dir"]))
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.actions = []  # dry-run/日志用：本轮打算或实际执行的重启

    # ---------- 重启（含 unit 自愈） ----------
    def restart(self, ch):
        unit = ch.get("unit")
        if not unit:
            return
        self.actions.append(f"restart {unit}")
        if self.dry_run:
            return
        unit_file = expand(ch.get("unit_file"))
        if unit_file and pathlib.Path(unit_file).exists():
            # 机器更换后 unit 可能已丢：每次重启前都从 workspace 重装，
            # 保证 unit 永远和仓库里那份一致。
            run(["cp", unit_file, f"/etc/systemd/system/{unit}"], 10)
            run(["systemctl", "daemon-reload"], 15)
        run(["systemctl", "restart", unit], 25)
        if ch.get("enable_after_restart"):
            run(["systemctl", "enable", unit], 15)

    # ---------- 各类型健康判断 ----------
    def check_gateway(self, ch):
        """QQ/Discord 类：bound/setup + gateway_connected + 心跳新鲜。"""
        h = health_json([expand(c) for c in ch["health_cmd"]])
        ready_key = ch.get("ready_key", "bound")
        hb_max = ch.get("heartbeat_max_age_secs",
                        self.cfg["heartbeat_max_age_secs"])
        ok = bool(h.get("gateway_connected")) and \
            (h.get("daemon_heartbeat_age_secs") or 999) < hb_max
        if h.get(ready_key) and not ok:
            self.restart(ch)
            if not self.dry_run:
                time.sleep(self.cfg["restart_wait_secs"])
                h = health_json([expand(c) for c in ch["health_cmd"]])
                ok = bool(h.get("gateway_connected"))
        # 沙箱回落（QQ 官方机器人）：网关连着但群事件可能收不到，
        # api_base 是沙箱且距上次正式重试超过节流间隔，清重试计时
        # 并重启逼它重试正式环境。节流防把限频越打越重；
        # 重启瞬间可能漏一条群消息，取舍是漏一瞬好过整段收不到。
        sb = ch.get("sandbox_recovery")
        if sb and h.get(ready_key) and \
                "sandbox" in str(h.get(sb.get("api_base_key", "api_base")) or ""):
            state_file = pathlib.Path(expand(sb["state_file"]))
            try:
                st = json.loads(state_file.read_text())
            except Exception:
                st = {}
            key = sb.get("retry_key", "formal_retry_at")
            interval = sb.get("interval_secs",
                              self.cfg["sandbox_retry_interval_secs"])
            if int(time.time()) - int(st.get(key) or 0) > interval:
                self.actions.append(f"sandbox-retry {ch['name']}")
                if not self.dry_run:
                    st[key] = 0
                    try:
                        state_file.write_text(
                            json.dumps(st, ensure_ascii=False))
                    except Exception:
                        pass
                self.restart(ch)
                if not self.dry_run:
                    time.sleep(self.cfg["restart_wait_secs"])
                    h = health_json([expand(c) for c in ch["health_cmd"]])
                    ok = bool(h.get("gateway_connected"))
        return ok

    def check_telegram(self, ch):
        """Telegram 类：心跳不够，daemon 轮询失败时心跳照样刷，
        必须看 connected；断开后给 180 秒宽限等首个长轮询完成。"""
        def tg_ok(h):
            hb_max = ch.get("heartbeat_max_age_secs",
                            self.cfg["heartbeat_max_age_secs"])
            if not h.get(ch.get("ready_key", "bound")) or \
                    (h.get("daemon_heartbeat_age_secs") or 999) >= hb_max:
                return False
            if h.get("connected"):
                return True
            age = h.get("disconnected_age_secs")
            return age is not None and age < hb_max

        h = health_json([expand(c) for c in ch["health_cmd"]])
        ok = tg_ok(h)
        if h.get(ch.get("ready_key", "bound")) and not ok:
            self.restart(ch)
            if not self.dry_run:
                time.sleep(self.cfg["restart_wait_secs"])
                h = health_json([expand(c) for c in ch["health_cmd"]])
                ok = tg_ok(h)
        return ok

    def check_poll(self, ch):
        """轮询类（如微信 ClawBot hook 轮询）：只看 last_poll 新鲜度，
        不自动重启（重启解决不了 hook/机器问题），靠报警喊人。"""
        h = health_json([expand(c) for c in ch["health_cmd"]])
        age = int(time.time()) - int(h.get(ch.get("poll_key", "last_poll_at")) or 0)
        ready = h.get(ch.get("ready_key", "logged_in"))
        return bool(ready) and age < ch.get(
            "poll_max_age_secs", self.cfg["poll_max_age_secs"])

    def check_systemd(self, ch):
        """纯 systemd 服务（如本地待命的 OneBot 后端）：不在线就
        重装 unit 并拉起。注意按需开启的隧道不要放进这里自动开。"""
        unit = ch["unit"]
        ok = run(["systemctl", "is-active", unit]) == "active"
        if not ok:
            self.restart(ch)
            if not self.dry_run:
                time.sleep(3)
                ok = run(["systemctl", "is-active", unit]) == "active"
        return ok

    CHECKERS = {
        "gateway": check_gateway,
        "telegram": check_telegram,
        "poll": check_poll,
        "systemd": check_systemd,
    }

    # ---------- 主巡检 + 报警节流 ----------
    def run_once(self):
        channels = {}
        for ch in self.cfg.get("channels", []):
            if not ch.get("enabled", True):
                continue
            checker = self.CHECKERS.get(ch.get("type", "gateway"))
            if checker is None:
                continue
            try:
                channels[ch["name"]] = bool(checker(self, ch))
            except Exception:
                channels[ch["name"]] = False

        notify_file = self.state_dir / "notify.json"
        try:
            meta = json.loads(notify_file.read_text())
        except Exception:
            meta = {}
        now = int(time.time())
        changes = []
        for name, ok in channels.items():
            m = meta.setdefault(name, {})
            if ok:
                if m.get("reported"):
                    changes.append(f"{name}恢复在线")
                m.pop("down_since", None)
                m["reported"] = False
            else:
                m.setdefault("down_since", now)
                if now - int(m["down_since"]) >= self.cfg["alert_after_secs"] \
                        and now - int(m.get("last_alert") or 0) \
                        >= self.cfg["alert_repeat_secs"]:
                    m["last_alert"] = now
                    m["reported"] = True
                    changes.append(f"{name}掉线超过"
                                   f"{self.cfg['alert_after_secs'] // 60}分钟"
                                   "（已尝试自动重启）")
        if not self.dry_run:
            notify_file.write_text(json.dumps(meta, ensure_ascii=False))
            (self.state_dir / "state.json").write_text(
                json.dumps(channels, ensure_ascii=False))
        return channels, changes


def main():
    ap = argparse.ArgumentParser(description="跨渠道桥接看门狗")
    ap.add_argument("--config", default="watchdog_config.json")
    ap.add_argument("--dry-run", action="store_true",
                    help="只判断不重启、不写状态，打印打算执行的动作")
    args = ap.parse_args()
    cfg = json.loads(pathlib.Path(args.config).read_text())
    wd = Watchdog(cfg, dry_run=args.dry_run)
    channels, changes = wd.run_once()
    if args.dry_run:
        print(json.dumps({"channels": channels, "actions": wd.actions,
                          "changes": changes}, ensure_ascii=False))
        return
    if changes:
        print("WAKE " + "；".join(changes) + "。当前状态：" +
              "、".join(f"{k}{'在线' if v else '离线'}"
                        for k, v in channels.items()))
    else:
        print("quiet")


if __name__ == "__main__":
    main()
