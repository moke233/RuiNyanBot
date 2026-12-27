#!/usr/bin/env python3
"""无 @ 插话的本地预筛：先在本地收紧，再决定要不要惊动模型。

半智能体/纯本地模式下，每条群消息都发给模型既贵又吵。
本地预筛规则（宁可漏接，不要乱接话刷屏）：
- 批准群之外一律不插话（未批准群直接无视，见各桥接适配器口径）。
- 明显喊机器人名字 / @ 到机器人 / 机器人刚发言后的短跟问，才放行。
- 冷却期内不重复插话；冷却期内的相关消息由上层攒批合并。
- 斜杠指令走本地秒回通道，不进这里（见 core/）。
- 异步指令（/说、/语音回、/唱歌、/编曲等）不触发
  「这个功能刚才没响应」类误报：它们本来就要等，等待提示已发。

提示词侧的对应口径见 providers/prompts/system-prompt.md。
离线自测：python3 providers/ambient.py --selftest
"""
import sys
import time

# 异步指令名单：发了等待提示后要等一会儿是正常的，
# 桥接层的「没响应」看门狗必须把它们排除在外。
ASYNC_COMMANDS = ("/说", "/说话", "/语音回", "/唱歌", "/编曲",
                  "/唱歌编曲", "/生图", "/生视频",
                  "/sing", "/arrange", "/image", "/video",
                  "/歌う", "/編曲", "/画像", "/動画")


def is_async_command(text):
    t = (text or "").strip()
    return any(t == c or t.startswith(c + " ") or t.startswith(c)
               and len(t) > len(c) and not t[len(c)].isascii()
               for c in ASYNC_COMMANDS)


def should_consider(text, bot_names, approved=True, at_bot=False,
                    seconds_since_bot_spoke=None, followup_window=120,
                    cooldown_until=0, now=None):
    """返回 (是否放行给模型, 原因)。原因供日志排查，不发进群。"""
    now = time.time() if now is None else now
    t = (text or "").strip()
    if not approved:
        return False, "unapproved_group"
    if not t:
        return False, "empty"
    if t.startswith("/"):
        return False, "slash_command_local_fast_path"
    if now < cooldown_until:
        return False, "cooldown"
    if at_bot:
        return True, "at_bot"
    if any(name and name in t for name in bot_names):
        return True, "called_by_name"
    if seconds_since_bot_spoke is not None \
            and seconds_since_bot_spoke <= followup_window:
        # 机器人刚说过话，短跟问大概率是接它的话；太长的闲聊不算跟问
        if len(t) <= 60:
            return True, "short_followup"
        return False, "long_message_not_followup"
    return False, "not_addressed_to_bot"


def _selftest():
    names = ["测试喵"]
    assert should_consider("测试喵在吗", names)[0]
    assert should_consider("在吗", names, at_bot=True)[0]
    assert should_consider("然后呢", names, seconds_since_bot_spoke=30)[0]
    assert not should_consider("今天天气不错", names)[0]
    assert not should_consider("测试喵在吗", names, approved=False)[0]
    assert not should_consider("/运势", names)[0]
    assert not should_consider("测试喵在吗", names,
                               cooldown_until=9999, now=100)[0]
    assert not should_consider("这是一条很长的闲聊" * 10, names,
                               seconds_since_bot_spoke=30)[0]
    assert is_async_command("/唱歌 主题")
    assert is_async_command("/说 你好")
    assert not is_async_command("/运势")
    print("ambient selftest OK：喊名字/@/短跟问放行，未批准群/指令/冷却/闲聊拦截，"
          "异步指令名单")
    return 0


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    print(__doc__)
