#!/usr/bin/env python3
"""Provider 接口层：对话 / 生图 / 生视频 / 语音按能力分档，可混搭。

三套模式共用这一层（见 providers/README.md 的对比表）：
- 智能体模式：默认用智能体自身能力；也可按需手动切 cookie/API provider
  （比如生视频额度紧时切网页版），默认不切，失败回退并如实说明。
- 半智能体模式：cookie 网页版或官方 API 当大脑，本地当手脚。
- 纯本地模式：本地规则/模板/数据直接跑；现场生成类功能可外接 API 兜底，
  使用者自己在本地配置填 key 和服务地址，选开不开、用哪家。

架构口径（别反过来）：本地掌握身份、记忆、群规矩、账本、权限，
负责执行与拍板；模型只是被本地标签喂上下文、出主意的可替换大脑。
换模型不换本体。key / cookie 只存本地私有配置，绝不进仓
（见 docs/private-overlay.md）。

纯标准库。离线自测：python3 providers/base.py --selftest
"""
import json
import os
import sys
import time

CAPABILITIES = ("chat", "image", "video", "voice")


class ProviderError(Exception):
    """Provider 失败。kind 供上层决定回退还是停下如实报错。

    kind 取值：not_configured（没填配置）/ rate_limited（限流）/
    risk（验证码/风控，必须停下，不要绕过）/ expired（链接或 cookie 过期）/
    timeout / upstream（对方服务错误）/ bad_response（返回看不懂）。
    """

    def __init__(self, message, kind="upstream"):
        super().__init__(message)
        self.kind = kind


class ChatProvider:
    """对话 provider 接口：messages 进，回复文本出。

    messages 是 OpenAI 风格 [{"role": "system|user|assistant", "content": str}]；
    cookie 网页版没有 function calling，靠 prompts/ 里的动作标记协议
    在回复文本里带 [[action:...]]，由 action_parse.py 本地解析校验。
    """

    name = "chat-base"

    def chat(self, messages, **kw):
        raise NotImplementedError


class MediaProvider:
    """生图/生视频 provider 接口。生图走单独的生图 provider，不走语言 API。

    generate() 必须返回已下载转存到本地的文件路径，不许把临时链接
    直接甩回群里（链接可能过期或带水印）。ref_image 是可选参考图本地路径，
    cookie 站点生图可带参考图上传。
    """

    name = "media-base"
    capability = "image"  # 或 "video"

    def generate(self, prompt, ref_image=None, **kw):
        raise NotImplementedError


class VoiceProvider:
    """语音（TTS）provider 接口：文本进，本地音频文件路径出。

    本地实现 / 智能体实现 / API 实现三选一，菜单指令不变。
    """

    name = "voice-base"

    def synthesize(self, text, **kw):
        raise NotImplementedError


class NotConfiguredProvider:
    """没配 provider 时的占位：被调用就如实报错，不装成功。"""

    def __init__(self, capability):
        self.capability = capability
        self.name = f"{capability}-not-configured"

    def _fail(self):
        raise ProviderError(
            f"{self.capability} 还没配 provider：在本地私有配置里选一家并填好"
            f"（见 providers/README.md 与 providers/config.example.json），"
            f"或切回智能体/纯本地实现。",
            kind="not_configured",
        )

    chat = generate = synthesize = lambda self, *a, **kw: self._fail()


# ---------------------------------------------------------------- 身份标签
# 本地喂上下文时给每条消息打身份标签，模型靠标签认人，不靠猜昵称。
# 认人依据是本地掌握的稳定身份（平台 id / openid 等），标签里只露
# 昵称 + id 后 4 位 + 角色，不把完整 id 喂给模型。

def format_tagged_message(nickname, user_id, role, text, group=None, when=None):
    """拼一条带身份标签的消息，如 [群:示例群][小明|id后4:1234|群友] 大家好。

    role 取值建议：主人 / 管理员 / 信任名单 / 群友 / 机器人自己。
    """
    tail = str(user_id)[-4:] if user_id else "????"
    head = f"[{nickname}|id后4:{tail}|{role}]"
    if group:
        head = f"[群:{group}]" + head
    if when:
        head += f"[{when}]"
    return f"{head} {text}"


def build_context_messages(system_prompt, tagged_history, current_tagged):
    """组装发给对话 provider 的 messages：系统提示 + 历史 + 当前一条。"""
    msgs = [{"role": "system", "content": system_prompt}]
    for line in tagged_history:
        msgs.append({"role": "user", "content": line})
    msgs.append({"role": "user", "content": current_tagged})
    return msgs


# ---------------------------------------------------------------- 配置与选择
def load_provider_config(path=None):
    """读 provider 配置。path 缺省找环境变量 RUINYAN_PROVIDER_CONFIG，
    再缺省用同目录 config.json（本地私有，不进仓）；都没有返回空配置，
    各能力走 not_configured 占位，上层据此回退到智能体/纯本地。"""
    path = path or os.environ.get("RUINYAN_PROVIDER_CONFIG")
    if not path:
        cand = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
        path = cand if os.path.exists(cand) else None
    if not path or not os.path.exists(path):
        return {"mode": "local", "capabilities": {}}
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def select_provider(capability, config, factories):
    """按能力选 provider。factories: {provider名: callable(cfg)->provider}。

    配置里没选或选了未知名字，返回 NotConfiguredProvider（调用时如实报错），
    不在这里抛异常——纯本地模式本来就可以不配任何 provider。
    """
    if capability not in CAPABILITIES:
        raise ValueError(f"未知能力 {capability!r}，可选 {CAPABILITIES}")
    cfg = (config.get("capabilities") or {}).get(capability) or {}
    name = cfg.get("provider")
    if not name or name in ("none", "local", "agent"):
        # local/agent 表示用本地实现或智能体自身能力，由上层接，
        # 这里只给占位，避免误把请求发去外部服务。
        return NotConfiguredProvider(capability)
    factory = factories.get(name)
    if factory is None:
        raise ProviderError(
            f"{capability} 配置了未知 provider {name!r}，已注册：{sorted(factories)}",
            kind="not_configured",
        )
    return factory(cfg)


class FallbackChatProvider(ChatProvider):
    """主 provider 失败时回退到备用，并把回退原因带出来如实说明。

    risk（验证码/风控）不回退硬冲：直接抛，让上层停下报错，
    不要换个号/换条路绕过风控。
    """

    def __init__(self, primary, fallback=None):
        self.primary = primary
        self.fallback = fallback
        self.name = f"{primary.name}+fallback"
        self.last_fallback_reason = None

    def chat(self, messages, **kw):
        try:
            self.last_fallback_reason = None
            return self.primary.chat(messages, **kw)
        except ProviderError as e:
            if e.kind == "risk" or self.fallback is None:
                raise
            self.last_fallback_reason = str(e)
            return self.fallback.chat(messages, **kw)


class RateLimiter:
    """简单限频：同一 provider 两次调用至少间隔 interval 秒。

    cookie 网页版必须限频防刷；官方 API 也建议留间隔防 429。
    now/sleep 可注入，方便离线自测不真等。
    """

    def __init__(self, interval_seconds=0, now=time.monotonic, sleep=time.sleep):
        self.interval = float(interval_seconds)
        self._now = now
        self._sleep = sleep
        self._last = None

    def wait(self):
        if self.interval <= 0:
            return 0.0
        t = self._now()
        if self._last is not None:
            remain = self.interval - (t - self._last)
            if remain > 0:
                self._sleep(remain)
                t = self._now()
        self._last = t
        return self.interval


def _selftest():
    # 身份标签：只露 id 后 4 位
    line = format_tagged_message("小明", "YOUR_USER_ID_1234", "群友", "大家好", group="示例群")
    assert line == "[群:示例群][小明|id后4:1234|群友] 大家好", line
    msgs = build_context_messages("系统提示", ["[甲|id后4:0001|群友] hi"], line)
    assert [m["role"] for m in msgs] == ["system", "user", "user"]

    # 未配置 -> 占位 provider，调用如实报错
    p = select_provider("image", {"capabilities": {}}, {})
    try:
        p.generate("一只猫")
        raise AssertionError("未配置应报错")
    except ProviderError as e:
        assert e.kind == "not_configured"

    # 按能力选 + 未知名字报错
    class Dummy(ChatProvider):
        name = "dummy"
        def chat(self, messages, **kw):
            return "ok"
    cfg = {"capabilities": {"chat": {"provider": "dummy"}}}
    assert select_provider("chat", cfg, {"dummy": lambda c: Dummy()}).chat([]) == "ok"
    try:
        select_provider("chat", {"capabilities": {"chat": {"provider": "nope"}}}, {})
        raise AssertionError("未知 provider 应报错")
    except ProviderError:
        pass

    # 回退：普通失败回退并记录原因；risk 不回退
    class Boom(ChatProvider):
        name = "boom"
        def __init__(self, kind):
            self.kind = kind
        def chat(self, messages, **kw):
            raise ProviderError("挂了", kind=self.kind)
    fb = FallbackChatProvider(Boom("upstream"), Dummy())
    assert fb.chat([]) == "ok" and fb.last_fallback_reason == "挂了"
    fb2 = FallbackChatProvider(Boom("risk"), Dummy())
    try:
        fb2.chat([])
        raise AssertionError("risk 不应回退硬冲")
    except ProviderError as e:
        assert e.kind == "risk"

    # 限频：注入假时钟，不真等
    clock = [100.0]
    slept = []
    rl = RateLimiter(5, now=lambda: clock[0], sleep=lambda s: (slept.append(s), clock.__setitem__(0, clock[0] + s)))
    rl.wait()
    clock[0] += 2
    rl.wait()
    assert slept == [3.0], slept

    print("base selftest OK：身份标签 / 未配置占位 / 按能力选 / 回退与 risk 停下 / 限频")
    return 0


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    print(__doc__)
