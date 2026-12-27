#!/usr/bin/env python3
"""生图 / 生视频 provider：接口层 + cookie/API 成品抓取闭环骨架。

三选一，菜单指令不变：本地实现 / 智能体实现 / API（或 cookie 网页版）实现。
生图走单独的生图 provider，不走语言 API；cookie 站点生图可带参考图。
智能体模式默认用自身能力，也可按需手动切到这里的外接 provider
（如生视频额度紧时切网页版），默认不切，失败回退并如实说明。

抓取闭环（本文件的核心，别省步骤）：
1. 提交任务，拿到任务 ID；
2. 轮询任务状态直到完成/失败/超时（限频、退避，不猛刷）；
3. 拿到图片/视频链接后立刻下载转存本地——链接可能过期或带水印，
   过期就重新轮询拿新链接再下，实在不行如实报错，不装成功；
4. 把本地文件交给桥接发群里，绝不把临时链接直接甩群里。

key / cookie 只存本地私有配置，不进仓。费用与限流按所选服务商规则：
生图/生视频通常按次或按额度计费，配置里留 daily_limit 由上层
生成设置统一管（见 core/generation-settings.md），本层只管抓取闭环。

transport 由使用者注入：transport(method, url, headers, body)
-> (status, bytes_or_text)。骨架不绑死任何一家，未真机验证；
真接哪家，按该家当前接口改 submit/poll 的字段映射后自行验证。

离线自测（假 transport，不联网）：python3 providers/media.py --selftest
"""
import json
import os
import sys
import tempfile
import time

try:
    from .base import MediaProvider, ProviderError
except ImportError:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from base import MediaProvider, ProviderError

try:
    from .cookie_web import check_response_text
except ImportError:
    from cookie_web import check_response_text


class TaskMediaProvider(MediaProvider):
    """异步任务型生图/生视频的抓取闭环骨架（API 与 cookie 站点通用）。

    子类/配置需提供字段映射：submit_url、poll_url 模板（含 {task_id}）、
    以及从响应里抽 task_id / status / result_url 的键名。
    """

    name = "task_media"

    def __init__(self, capability="image", submit_url="", poll_url="",
                 api_key="", cookie="", enabled=True,
                 task_id_key="task_id", status_key="status",
                 result_url_key="result_url",
                 done_values=("done", "succeeded", "success", "completed"),
                 failed_values=("failed", "error", "cancelled"),
                 max_polls=60, poll_interval_seconds=5,
                 download_retries=2, out_dir=None,
                 transport=None, sleep=time.sleep):
        self.capability = capability
        self.submit_url = submit_url
        self.poll_url = poll_url
        self.api_key = api_key or ""
        self.cookie = cookie or ""
        self.enabled = bool(enabled)
        self.task_id_key = task_id_key
        self.status_key = status_key
        self.result_url_key = result_url_key
        self.done_values = done_values
        self.failed_values = failed_values
        self.max_polls = max_polls
        self.poll_interval = poll_interval_seconds
        self.download_retries = download_retries
        self.out_dir = out_dir or os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "downloads")
        self.transport = transport
        self._sleep = sleep

    # ---- 可覆写的字段映射（默认按上面配置的键名抽）----
    def build_submit_body(self, prompt, ref_image=None, **kw):
        body = {"prompt": prompt}
        if kw.get("negative"):
            body["negative"] = kw["negative"]
        if ref_image:
            # 参考图上传：骨架传文件名+字节数占位；真接时按目标站要求
            # 改成 multipart 或 base64 字段。文件不存在先如实报错。
            if not os.path.exists(ref_image):
                raise ProviderError(f"参考图不存在：{ref_image}",
                                    kind="not_configured")
            body["ref_image_name"] = os.path.basename(ref_image)
            body["ref_image_bytes"] = os.path.getsize(ref_image)
        return body

    def _headers(self):
        h = {"Content-Type": "application/json"}
        if self.api_key and not self.api_key.startswith("YOUR_"):
            h["Authorization"] = f"Bearer {self.api_key}"
        if self.cookie and not self.cookie.startswith("YOUR_"):
            h["Cookie"] = self.cookie
        return h

    def _call_json(self, method, url, body=None):
        status, raw = self.transport(
            method, url, self._headers(),
            json.dumps(body, ensure_ascii=False).encode("utf-8")
            if body is not None else None)
        text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
        check_response_text(text)  # 风控/过期立刻停下，不绕过
        if status >= 400:
            kind = "rate_limited" if status == 429 else \
                "expired" if status in (401, 403) else "upstream"
            raise ProviderError(
                f"{self.capability} 服务返回 HTTP {status}：{text[:200]}",
                kind=kind)
        try:
            return json.loads(text)
        except ValueError:
            raise ProviderError(
                f"{self.capability} 服务返回不是 JSON：{text[:200]}",
                kind="bad_response")

    def _download(self, url, task_id):
        """下载成品转存本地。链接过期（403/404/410）返回 None，
        由上层重新轮询拿新链接；其它失败抛错如实说明。"""
        status, raw = self.transport("GET", url, {}, None)
        if status in (403, 404, 410):
            return None
        if status >= 400:
            raise ProviderError(
                f"下载{self.capability}成品失败 HTTP {status}，"
                "任务可能已生成但链接拿不到，请稍后重试或换 provider。",
                kind="upstream")
        data = raw if isinstance(raw, bytes) else raw.encode("utf-8")
        if not data:
            raise ProviderError(f"下载到的{self.capability}成品是空的，不装成功。",
                                kind="bad_response")
        ext = ".mp4" if self.capability == "video" else ".png"
        for cand in (".png", ".jpg", ".jpeg", ".webp", ".mp4", ".webm"):
            if url.lower().split("?")[0].endswith(cand):
                ext = cand
                break
        os.makedirs(self.out_dir, exist_ok=True)
        path = os.path.join(self.out_dir, f"{self.capability}_{task_id}{ext}")
        with open(path, "wb") as f:
            f.write(data)
        return path

    def generate(self, prompt, ref_image=None, **kw):
        if not self.enabled:
            raise ProviderError(
                f"{self.capability} 外接 provider 默认关：确认费用/风险后"
                "在本地私有配置里打开，或切回智能体/本地实现。",
                kind="not_configured")
        if self.transport is None or not self.submit_url \
                or "YOUR_" in self.submit_url:
            raise ProviderError(
                f"{self.capability} 外接 provider 还没接好：按目标服务当前"
                "接口填 submit/poll 地址与字段映射、注入 transport，"
                "key/cookie 只存本地私有配置。骨架未真机验证。",
                kind="not_configured")

        # 1) 提交
        data = self._call_json(
            "POST", self.submit_url,
            self.build_submit_body(prompt, ref_image=ref_image, **kw))
        task_id = data.get(self.task_id_key)
        if not task_id:
            # 有些服务同步返回结果链接：直接走下载
            url = data.get(self.result_url_key)
            if url:
                path = self._download(url, "sync")
                if path:
                    return path
                raise ProviderError(
                    f"{self.capability} 同步返回的链接已过期，"
                    "请重新提交一次。", kind="expired")
            raise ProviderError(
                f"提交{self.capability}任务没拿到任务 ID：{str(data)[:200]}",
                kind="bad_response")

        # 2) 轮询 + 3) 下载转存（链接过期重新轮询拿新链接）
        downloads_tried = 0
        for attempt in range(self.max_polls):
            if attempt:
                self._sleep(self.poll_interval)
            data = self._call_json(
                "GET", self.poll_url.format(task_id=task_id))
            status = str(data.get(self.status_key, "")).lower()
            if status in self.failed_values:
                raise ProviderError(
                    f"{self.capability} 任务失败（状态 {status}）："
                    f"{str(data)[:200]}。不装成功，可换个说法重试。",
                    kind="upstream")
            if status in self.done_values:
                url = data.get(self.result_url_key)
                if not url:
                    raise ProviderError(
                        f"{self.capability} 任务显示完成但没给成品链接，"
                        "不装成功。", kind="bad_response")
                path = self._download(url, task_id)
                if path:
                    return path
                downloads_tried += 1
                if downloads_tried > self.download_retries:
                    raise ProviderError(
                        f"{self.capability} 成品链接反复过期，下载不到本地文件，"
                        "请稍后重试或换 provider。", kind="expired")
                # 链接过期：继续轮询拿新链接
        raise ProviderError(
            f"{self.capability} 任务轮询 {self.max_polls} 次还没完成，"
            f"已超时停下（任务 ID {task_id}，可凭它去服务方后台核对）。",
            kind="timeout")


def _selftest():
    tmp = tempfile.mkdtemp(prefix="media-selftest-")
    ref = os.path.join(tmp, "ref.png")
    with open(ref, "wb") as f:
        f.write(b"fake-ref")

    # 场景一：提交 -> 轮询 pending -> done，链接过期一次后拿新链接下载成功
    polls = {"n": 0}
    def transport1(method, url, headers, body):
        if url.endswith("/submit"):
            payload = json.loads(body.decode("utf-8"))
            assert payload["ref_image_name"] == "ref.png", "参考图应带上"
            return 200, json.dumps({"task_id": "t1"})
        if "/poll/" in url:
            polls["n"] += 1
            if polls["n"] == 1:
                return 200, json.dumps({"status": "pending"})
            return 200, json.dumps(
                {"status": "done",
                 "result_url": f"https://cdn.example.com/a{polls['n']}.png"})
        if url.endswith("a2.png"):
            return 410, "gone"  # 第一个链接过期
        if url.endswith("a3.png"):
            return 200, b"PNGDATA"
        raise AssertionError(url)
    p = TaskMediaProvider(
        submit_url="https://api.example.com/submit",
        poll_url="https://api.example.com/poll/{task_id}",
        out_dir=tmp, transport=transport1, sleep=lambda s: None)
    path = p.generate("一只猫", ref_image=ref)
    assert path.endswith("image_t1.png") and open(path, "rb").read() == b"PNGDATA"

    # 场景二：任务失败如实报错
    def transport2(method, url, headers, body):
        if url.endswith("/submit"):
            return 200, json.dumps({"task_id": "t2"})
        return 200, json.dumps({"status": "failed", "reason": "内容不合规"})
    p2 = TaskMediaProvider(
        submit_url="https://api.example.com/submit",
        poll_url="https://api.example.com/poll/{task_id}",
        out_dir=tmp, transport=transport2, sleep=lambda s: None)
    try:
        p2.generate("x")
        raise AssertionError("失败任务应报错")
    except ProviderError as e:
        assert "不装成功" in str(e)

    # 场景三：轮询超时、未接好、参考图不存在
    def transport3(method, url, headers, body):
        if url.endswith("/submit"):
            return 200, json.dumps({"task_id": "t3"})
        return 200, json.dumps({"status": "pending"})
    p3 = TaskMediaProvider(
        capability="video",
        submit_url="https://api.example.com/submit",
        poll_url="https://api.example.com/poll/{task_id}",
        max_polls=3, out_dir=tmp, transport=transport3, sleep=lambda s: None)
    try:
        p3.generate("x")
        raise AssertionError("超时应报错")
    except ProviderError as e:
        assert e.kind == "timeout"
    try:
        TaskMediaProvider().generate("x")
        raise AssertionError("未接好应报错")
    except ProviderError as e:
        assert e.kind == "not_configured"
    try:
        p.generate("x", ref_image=os.path.join(tmp, "nope.png"))
        raise AssertionError("参考图不存在应报错")
    except ProviderError:
        pass

    print("media selftest OK：提交/轮询/链接过期重拿/下载转存本地、"
          "带参考图、失败与超时如实报错（假 transport，未联网）")
    return 0


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    print(__doc__)
