#!/usr/bin/env python3
"""官方 API 档对话 provider：OpenAI 兼容 chat completions 适配器。

base_url + key + 模型名全部自填，纯标准库 urllib，不绑死一家。
常见 OpenAI 兼容端点（以各家官方文档为准，填之前自己核对一遍）：
- DeepSeek：      https://api.deepseek.com            模型如 deepseek-chat
- 千问（百炼）：  https://dashscope.aliyuncs.com/compatible-mode/v1
- 豆包（火山方舟）：https://ark.cn-beijing.volces.com/api/v3
- 元宝（腾讯混元）：https://api.hunyuan.cloud.tencent.com/v1

key 只存本地私有配置（providers/config.json 或私有覆盖层，
见 docs/private-overlay.md），绝不进仓、绝不写进代码。
费用与限流按所选服务商的规则走：调用前先想清楚单价和配额，
429 会以 kind=rate_limited 抛出，上层应退避或回退，不要猛重试。

离线自测（注入假 opener，不联网）：python3 providers/openai_compat.py --selftest
"""
import json
import sys
import urllib.error
import urllib.request

try:
    from .base import ChatProvider, ProviderError, RateLimiter
except ImportError:  # 直接当脚本跑时
    import os
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from base import ChatProvider, ProviderError, RateLimiter


class OpenAICompatChatProvider(ChatProvider):
    name = "openai_compat"

    def __init__(self, base_url, api_key, model, timeout=60,
                 min_interval_seconds=0, opener=None):
        self.base_url = (base_url or "").rstrip("/")
        self.api_key = api_key or ""
        self.model = model or ""
        self.timeout = timeout
        self._limiter = RateLimiter(min_interval_seconds)
        self._opener = opener or urllib.request.urlopen

    @classmethod
    def from_config(cls, cfg):
        return cls(
            base_url=cfg.get("base_url", ""),
            api_key=cfg.get("api_key", ""),
            model=cfg.get("model", ""),
            timeout=cfg.get("timeout_seconds", 60),
            min_interval_seconds=cfg.get("min_interval_seconds", 0),
        )

    def _check_config(self):
        missing = [k for k, v in (("base_url", self.base_url),
                                  ("api_key", self.api_key),
                                  ("model", self.model)) if not v
                   or str(v).startswith("YOUR_")]
        if missing:
            raise ProviderError(
                "官方 API 档还没填好：" + "、".join(missing) +
                "。在本地私有配置里填（providers/config.example.json 有模板），"
                "key 不要提交进仓库。",
                kind="not_configured")

    def build_request(self, messages, temperature=None, max_tokens=None):
        """组装请求（单独拆出来方便离线核对，不发网络）。"""
        payload = {"model": self.model, "messages": messages}
        if temperature is not None:
            payload["temperature"] = temperature
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        req = urllib.request.Request(
            self.base_url + "/chat/completions",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            method="POST",
        )
        return req

    def chat(self, messages, **kw):
        self._check_config()
        self._limiter.wait()
        req = self.build_request(messages, **kw)
        try:
            with self._opener(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read().decode("utf-8", "replace")[:300]
            except Exception:
                pass
            kind = "rate_limited" if e.code == 429 else \
                "expired" if e.code in (401, 403) else "upstream"
            raise ProviderError(
                f"官方 API 返回 HTTP {e.code}：{body or e.reason}"
                + ("（key 可能无效或过期，检查本地配置）" if kind == "expired" else ""),
                kind=kind)
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise ProviderError(f"连不上官方 API（{self.base_url}）：{e}",
                                kind="timeout")
        try:
            return data["choices"][0]["message"]["content"].strip()
        except (KeyError, IndexError, TypeError, AttributeError):
            raise ProviderError(
                f"官方 API 返回看不懂：{str(data)[:300]}", kind="bad_response")


def _selftest():
    captured = {}

    class FakeResp:
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def read(self):
            return json.dumps({"choices": [{"message": {
                "content": "你好呀～"}}]}).encode("utf-8")

    def fake_opener(req, timeout=None):
        captured["url"] = req.full_url
        captured["auth"] = req.headers.get("Authorization")
        captured["payload"] = json.loads(req.data.decode("utf-8"))
        return FakeResp()

    p = OpenAICompatChatProvider(
        "https://api.example.com/v1/", "YOUR_TEST_KEY", "test-model",
        opener=fake_opener)
    # YOUR_ 占位符视为没填，不许真发
    try:
        p.chat([{"role": "user", "content": "hi"}])
        raise AssertionError("占位符 key 应报错")
    except ProviderError as e:
        assert e.kind == "not_configured"

    test_key = "test-" + "key-not-real"
    p.api_key = test_key
    out = p.chat([{"role": "system", "content": "你是群友"},
                  {"role": "user", "content": "hi"}], temperature=0.7)
    assert out == "你好呀～"
    assert captured["url"] == "https://api.example.com/v1/chat/completions"
    assert captured["auth"] == f"Bearer {test_key}"
    assert captured["payload"]["model"] == "test-model"
    assert captured["payload"]["temperature"] == 0.7

    # 429 -> rate_limited；401 -> expired
    import io
    def make_http_error(code):
        def opener(req, timeout=None):
            raise urllib.error.HTTPError(
                req.full_url, code, "err", {}, io.BytesIO(b"detail"))
        return opener
    for code, kind in ((429, "rate_limited"), (401, "expired"), (500, "upstream")):
        p2 = OpenAICompatChatProvider("https://api.example.com/v1",
                                      test_key, "m", opener=make_http_error(code))
        try:
            p2.chat([{"role": "user", "content": "hi"}])
            raise AssertionError(f"HTTP {code} 应报错")
        except ProviderError as e:
            assert e.kind == kind, (code, e.kind)

    print("openai_compat selftest OK：请求组装 / 占位符拦截 / 429·401·500 分类"
          "（假 opener，未联网）")
    return 0


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    print(__doc__)
