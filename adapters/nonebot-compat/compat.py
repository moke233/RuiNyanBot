#!/usr/bin/env python3
"""NoneBot 插件兼容层骨架：事件转换、指令冲突判定、配置加载。

定位：按需加装、默认不带、默认关。真有人要装第三方 NoneBot 插件时，
独立进程跑 NoneBot2（自己的虚拟环境），桥接只把批准群事件转成
OneBot 格式喂兼容层，插件回复转回桥接发送。本文件是规格的
可执行骨架：转换与判定逻辑可离线测；真拉起 NoneBot2 的部分在
run_compat.py，且只在配置打开、虚拟环境就绪时才走。

口径（写死在骨架里）：
- 只喂批准群事件；未批准群事件直接丢弃，连主人发的也不例外
  （与各桥接适配器的未批准群口径一致）。
- 同名指令内置优先；外装插件要覆盖内置指令，须在配置里逐条开。
- 插件定时/主动发言走同一套批准群与防刷屏口径（见 ReplyGate）。
- 插件拿不到凭证与私人状态：喂进去的事件不带 token/cookie/账本，
  插件目录与虚拟环境都隔离在兼容层目录下。
- 崩了只重启兼容层，不拖垮本体（进程隔离，见 run_compat.py）。

注意与 adapters/nonebot/ 的区别：那个是「把秒回核心做成 NoneBot
插件」装进别人的 NoneBot 项目；本目录是反过来「在本体内宿主
第三方 NoneBot 插件」。两者别混。

离线自测：python3 adapters/nonebot-compat/compat.py --selftest
"""
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))

DEFAULT_CONFIG = {
    "enabled": False,               # 默认关，配置打开才拉起兼容层
    "approved_groups": [],          # 只喂这些群（平台群 id / group_openid）
    "builtin_commands": [],         # 内置指令名（不带斜杠），同名默认内置优先
    "override_commands": [],        # 逐条允许外装覆盖的指令名
    "plugins_dir": "plugins",       # 第三方插件放兼容层目录下 plugins/
    "venv_dir": ".venv",            # 兼容层自己的虚拟环境
    "reply_min_interval_seconds": 3,  # 插件回复防刷屏：同群最小间隔
    "proactive_enabled": False,     # 插件主动发言默认关，另行逐群批准
}


def load_config(path=None):
    """读兼容层配置，缺文件/缺字段用默认值（默认关）。"""
    path = path or os.path.join(HERE, "config.json")
    cfg = dict(DEFAULT_CONFIG)
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            cfg.update(json.load(f))
    return cfg


def bridge_event_to_onebot(event, config):
    """桥接事件 -> OneBot v11 群消息事件。未批准群返回 None（丢弃）。

    入参 event 是桥接层统一形状：
    {platform, group_id, user_id, nickname, text, message_id, at_bot}
    只带插件需要的字段，不带任何凭证/私人状态。
    """
    group_id = str(event.get("group_id", ""))
    approved = {str(g) for g in config.get("approved_groups", [])}
    if group_id not in approved:
        return None
    text = event.get("text", "")
    segments = []
    if event.get("at_bot"):
        segments.append({"type": "at", "data": {"qq": "self"}})
    segments.append({"type": "text", "data": {"text": text}})
    return {
        "time": int(event.get("time") or time.time()),
        "self_id": "self",
        "post_type": "message",
        "message_type": "group",
        "sub_type": "normal",
        "message_id": event.get("message_id", ""),
        "group_id": group_id,
        "user_id": str(event.get("user_id", "")),
        "message": segments,
        "raw_message": text,
        "sender": {"user_id": str(event.get("user_id", "")),
                   "nickname": event.get("nickname", "")},
        "_bridge_platform": event.get("platform", ""),
    }


def resolve_command(text, config):
    """指令冲突判定。返回 (归属, 指令名)：归属 builtin / plugin / none。

    同名指令内置优先；配置 override_commands 逐条打开的才归插件。
    非斜杠文本归 none（普通聊天不进指令判定）。
    """
    t = (text or "").strip()
    if not t.startswith("/"):
        return "none", ""
    name = t[1:].split()[0] if t[1:].split() else ""
    builtin = set(config.get("builtin_commands", []))
    overrides = set(config.get("override_commands", []))
    if name in builtin and name not in overrides:
        return "builtin", name
    return "plugin", name


class ReplyGate:
    """插件回复出口闸门：批准群 + 防刷屏 + 主动发言开关。

    插件的 send_group_msg 等动作先过这里，过了才转回桥接发送；
    没过的直接拦下并给出原因（记日志，不发进群）。
    """

    def __init__(self, config, now=time.time):
        self.config = config
        self._now = now
        self._last_sent = {}  # group_id -> 时间戳

    def check(self, group_id, proactive=False):
        approved = {str(g) for g in self.config.get("approved_groups", [])}
        if str(group_id) not in approved:
            return False, "unapproved_group"
        if proactive and not self.config.get("proactive_enabled"):
            return False, "proactive_disabled"
        interval = self.config.get("reply_min_interval_seconds", 3)
        last = self._last_sent.get(str(group_id))
        if last is not None and self._now() - last < interval:
            return False, "rate_limited"
        return True, "ok"

    def record_sent(self, group_id):
        self._last_sent[str(group_id)] = self._now()


def onebot_action_to_bridge(action, gate):
    """OneBot 动作（send_group_msg）-> 桥接发送 dict；被闸门拦下返回
    (None, 原因)。只支持群文本消息骨架，其余动作如实返回不支持。"""
    if action.get("action") != "send_group_msg":
        return None, f"unsupported_action:{action.get('action')}"
    params = action.get("params") or {}
    group_id = str(params.get("group_id", ""))
    ok, reason = gate.check(group_id,
                            proactive=bool(params.get("_proactive")))
    if not ok:
        return None, reason
    message = params.get("message", "")
    if isinstance(message, list):  # OneBot 段数组只抽文本段骨架
        message = "".join(seg.get("data", {}).get("text", "")
                          for seg in message
                          if seg.get("type") == "text")
    gate.record_sent(group_id)
    return {"type": "send_group_text", "group_id": group_id,
            "text": message}, "ok"


def list_plugins(config):
    """列 plugins/ 下的第三方插件文件名（只列名，不 import、不执行）。"""
    plugins_dir = os.path.join(HERE, config.get("plugins_dir", "plugins"))
    if not os.path.isdir(plugins_dir):
        return []
    return sorted(f for f in os.listdir(plugins_dir)
                  if f.endswith(".py") and not f.startswith("_"))


def _selftest():
    cfg = dict(DEFAULT_CONFIG)
    cfg.update({"approved_groups": ["g1"],
                "builtin_commands": ["运势", "签到"],
                "override_commands": ["签到"]})

    # 事件转换：批准群转 OneBot 形状，未批准群丢弃
    ev = bridge_event_to_onebot(
        {"platform": "qq", "group_id": "g1", "user_id": "u1",
         "nickname": "小明", "text": "/运势", "message_id": "m1",
         "at_bot": True}, cfg)
    assert ev["post_type"] == "message" and ev["group_id"] == "g1"
    assert ev["message"][0]["type"] == "at"
    assert ev["sender"]["nickname"] == "小明"
    assert bridge_event_to_onebot(
        {"group_id": "g999", "user_id": "u1", "text": "hi"}, cfg) is None

    # 指令冲突：内置优先，逐条覆盖才归插件，非指令归 none
    assert resolve_command("/运势", cfg) == ("builtin", "运势")
    assert resolve_command("/签到", cfg) == ("plugin", "签到")
    assert resolve_command("/外装指令 参数", cfg) == ("plugin", "外装指令")
    assert resolve_command("大家好", cfg) == ("none", "")

    # 回复闸门：未批准群拦、主动发言默认拦、防刷屏拦
    clock = [1000.0]
    gate = ReplyGate(cfg, now=lambda: clock[0])
    out, reason = onebot_action_to_bridge(
        {"action": "send_group_msg",
         "params": {"group_id": "g999", "message": "hi"}}, gate)
    assert out is None and reason == "unapproved_group"
    out, reason = onebot_action_to_bridge(
        {"action": "send_group_msg",
         "params": {"group_id": "g1", "message": "hi",
                    "_proactive": True}}, gate)
    assert out is None and reason == "proactive_disabled"
    out, reason = onebot_action_to_bridge(
        {"action": "send_group_msg",
         "params": {"group_id": "g1",
                    "message": [{"type": "text",
                                 "data": {"text": "插件回复"}}]}}, gate)
    assert out == {"type": "send_group_text", "group_id": "g1",
                   "text": "插件回复"}
    out, reason = onebot_action_to_bridge(
        {"action": "send_group_msg",
         "params": {"group_id": "g1", "message": "连发"}}, gate)
    assert out is None and reason == "rate_limited"
    clock[0] += 10
    out, _ = onebot_action_to_bridge(
        {"action": "send_group_msg",
         "params": {"group_id": "g1", "message": "间隔够了"}}, gate)
    assert out["text"] == "间隔够了"
    out, reason = onebot_action_to_bridge(
        {"action": "delete_msg", "params": {}}, gate)
    assert out is None and reason.startswith("unsupported_action")

    # 配置默认值：默认关；插件目录占位可列
    assert load_config(os.path.join(HERE, "不存在.json"))["enabled"] is False
    assert isinstance(list_plugins(cfg), list)

    print("nonebot-compat selftest OK：批准群事件转换/未批准丢弃、"
          "指令冲突内置优先+逐条覆盖、回复闸门（批准/主动/防刷屏）")
    return 0


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    print(__doc__)
