#!/usr/bin/env python3
"""音源设置 (2026-12-23 项目口径): 专属功能私聊入口。

默认音源 + 默认回退音源都在 data/sing_config.json(0600, local_sing 维护):
  default_voice        没点名音源唱歌时用; 可设非商用(主人拍板), 那样
                       没点名唱的歌索取音频/工程会走回退重渲/改工程名。
  fallback_voice       非商用旧歌索取音频/工程时换的可商用音源;
                       必须可商用, 设非商用直接拒绝不落盘。
  fallback_pick_seconds 索取音频时挑选回退音源的窗口, 默认 30 秒,
                       超时按 fallback_voice 走; 配置手填无效回退时
                       自动改用第一个可商用音源并提示, 不随机。

权限同生成设置: 指定的人(主人+信任名单)私聊可看, 只有主人能改,
群里/普通人不露。改法: 私聊自然语言, 如「默认音源改成 CHiAKi」
「回退音源设为绮萱」「默认音源三色零歌，回退音源绮萱」; 解析不确定
追问不乱改。AI 私信路径: voice_settings.py apply --text '<原话>'
--from-owner 1(身份由调用方按 ctx 核对后传旗)。
"""
import argparse, json, os, re, sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root
_CORE_DIR = os.path.dirname(os.path.abspath(__file__))
if _CORE_DIR not in sys.path:
    sys.path.insert(0, _CORE_DIR)  # 兄弟脚本同在 core/


def emit(obj):
    print(json.dumps(obj, ensure_ascii=False))
    sys.exit(0)


def _voice_name(key):
    import local_sing
    return local_sing.VOICES[key]["name"]


def render():
    import local_sing
    s = local_sing.voice_settings()
    commercial = "/".join(v["name"] for v in s["voices"] if v["commercial"])
    noncommercial = "/".join(v["name"] for v in s["voices"]
                              if not v["commercial"]) or "（无）"
    lines = [
        "/音源设置（私聊里直接说就能改）",
        "━━━━━━━━",
        f"默认音源：{s['default_name']}"
        f"（{'可商用' if s['default_commercial'] else '非商用'}）",
        f"默认回退音源：{s['fallback_name']}（可商用）",
        f"回退挑选：索取音频时 {s['fallback_pick_seconds']} 秒内可回音源名挑选，"
        "超时按默认回退音源走",
        f"可商用音源：{commercial}",
        f"非商用音源：{noncommercial}",
        "━━━━━━━━",
        "改法示例：「默认音源改成 CHiAKi」「回退音源设为绮萱」",
        "默认设成非商用也行：没点名唱的歌，索取音频/工程时会自动回退"
        "到可商用音源；回退音源只能选可商用的。",
    ]
    if s["fallback_invalid"]:
        lines.append("（配置里写的回退音源不可用，当前按第一个可商用音源走，"
                     "主人私聊改一下就能固定。）")
    return "\n".join(lines)


def _find_voice(text):
    """文本里找第一个音源名, 返回 key 或 None。"""
    import local_sing
    hits = []
    for key, v in local_sing.VOICES.items():
        m = re.search(v["aliases"], text or "", re.I)
        if m:
            hits.append((m.start(), key))
    return min(hits)[1] if hits else None


def parse_change(text):
    """自然语言 -> (default_key, fallback_key, error)。含糊追问不乱改。"""
    text = (text or "").strip()
    if not text or re.fullmatch(
            r"(音源设置|音源設定|看看|查看|当前|现在|help|帮助|說明|说明)",
            text, re.I):
        return None, None, None  # 只看不改
    default = fallback = None
    # 先切回退段, 免得「默认回退音源」被默认段抢走
    fb_m = re.search(r"(?:默认)?回退音源|回退|フォールバック|fallback", text, re.I)
    df_m = re.search(r"默认音源|預設音源|デフォルト音源|default\s*voice", text, re.I)
    if fb_m:
        seg = text[fb_m.end():]
        if df_m and df_m.start() > fb_m.end():
            seg = text[fb_m.end():df_m.start()]
        fallback = _find_voice(seg)
        if not fallback:
            return None, None, ("回退音源想设成哪个？只能选可商用的，"
                                "比如「回退音源设为绮萱」。")
    if df_m and not (fb_m and df_m.start() >= fb_m.start()
                     and "回退" in text[df_m.start():df_m.start() + 8]):
        seg = text[df_m.end():]
        if fb_m and fb_m.start() > df_m.end():
            seg = text[df_m.end():fb_m.start()]
        default = _find_voice(seg)
        if not default:
            return None, None, ("默认音源想设成哪个？比如「默认音源改成 CHiAKi」"
                                "「默认音源改成三色零歌」。")
    if default is None and fallback is None:
        if _find_voice(text):
            return None, None, ("是改默认音源，还是改默认回退音源？"
                                "比如「默认音源改成 CHiAKi」"
                                "「回退音源设为绮萱」。")
        return None, None, ("没听清要改哪个音源。可以说「默认音源改成 CHiAKi」"
                            "或「回退音源设为绮萱」。")
    return default, fallback, None


def apply_change(text):
    import local_sing
    default, fallback, err = parse_change(text)
    if err:
        return {"ok": True, "text": err}
    if default is None and fallback is None:
        return {"ok": True, "text": render(),
                "settings": local_sing.voice_settings()}
    r = local_sing.update_voice_settings(default=default, fallback=fallback)
    if not r.get("ok"):
        s = local_sing.voice_settings()
        commercial = "/".join(v["name"] for v in s["voices"] if v["commercial"])
        return {"ok": True,
                "text": r.get("error", "没改成。")
                + f"可商用音源有：{commercial}，没改动原来的设置。"}
    s = r["settings"]
    parts = []
    if default is not None:
        parts.append(f"默认音源改成 {s['default_name']}"
                     f"（{'可商用' if s['default_commercial'] else '非商用'}）")
    if fallback is not None:
        parts.append(f"默认回退音源改成 {s['fallback_name']}（可商用）")
    lines = ["好，" + "，".join(parts) + "。"]
    if default is not None and not s["default_commercial"]:
        lines.append("提醒一句：默认是非商用音源，没点名唱的歌索取音频/工程时，"
                     f"会先给 {s['fallback_pick_seconds']} 秒挑选可商用音源，"
                     f"超时自动回退到 {s['fallback_name']}。")
    lines.append(f"现在：默认 {s['default_name']}，回退 {s['fallback_name']}，"
                 f"挑选窗口 {s['fallback_pick_seconds']} 秒。")
    return {"ok": True, "text": "\n".join(lines), "settings": s}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("action")
    p.add_argument("--ctx", default="{}")
    p.add_argument("--arg", default="")
    p.add_argument("--text", default="")
    p.add_argument("--from-owner", type=int, default=0)
    a = p.parse_args()
    try:
        ctx = json.loads(a.ctx)
    except Exception:
        ctx = {}
    import generation_gate as gg
    import local_sing

    if a.action == "show":
        # /音源设置 秒回: 指定的人私聊可看, 只有主人能改
        if ctx.get("group_kind") != "c2c":
            emit({"ok": True, "text": "这个在私聊里设置，群里不聊这个。"})
        if not gg.is_designated(ctx.get("uid"), ctx):
            emit({"ok": True, "text": "这个暂时只给指定的人用哦。"})
        text = (a.arg or "").strip()
        if text:
            if not gg.is_owner_ctx(ctx):
                emit({"ok": True, "text": "音源设置只有主人能改，你可以看当前口径：\n"
                                          + render(),
                      "settings": local_sing.voice_settings()})
            emit(apply_change(text))
        emit({"ok": True, "text": render(),
              "settings": local_sing.voice_settings()})

    if a.action == "apply":
        # AI 私信路径: 主人自然语言改设置, 身份由调用方按 ctx 核对后传旗
        if not a.from_owner and not gg.is_owner_ctx(ctx):
            emit({"ok": True, "text": "音源设置只有主人能改。"})
        emit(apply_change(a.text or a.arg))

    emit({"ok": False, "error": f"未知 action {a.action}"})


if __name__ == "__main__":
    main()
