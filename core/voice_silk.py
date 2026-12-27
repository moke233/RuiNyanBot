#!/usr/bin/env python3
"""任意音频 -> QQ 语音条 silk（腾讯格式）。ffmpeg 转 24kHz 单声道 PCM，pilk 编码。

用法: voice_silk.py <输入音频> <输出.silk>
输出 JSON: {"ok": true, "duration": 秒, "bytes": n}
pilk 装在仓库根 vendor/（在仓库根执行
pip install --target vendor pilk），不依赖系统包。
pilk/ffmpeg 缺失时输出 JSON 如实报错并指明装法, 不归因主动发言。
"""
import json
import os
import subprocess
import sys
import tempfile

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root
sys.path.insert(0, os.path.join(BASE, "vendor"))


def main():
    if len(sys.argv) != 3:
        print(json.dumps({"ok": False, "error": "usage: voice_silk.py in out.silk"}))
        return 2
    src, dst = sys.argv[1], sys.argv[2]
    if src.lower().endswith(".silk"):
        # 已是 silk 直接用（仍校验非空）
        data = open(src, "rb").read()
        if not data:
            print(json.dumps({"ok": False, "error": "empty silk"}))
            return 1
        if os.path.abspath(src) != os.path.abspath(dst):
            open(dst, "wb").write(data)
        print(json.dumps({"ok": True, "duration": None, "bytes": len(data), "passthrough": True}))
        return 0
    try:
        import pilk
    except ImportError:
        print(json.dumps({"ok": False, "error":
                          "pilk 没装: 在仓库根执行 pip install --target vendor pilk"}))
        return 1

    with tempfile.TemporaryDirectory() as td:
        pcm = os.path.join(td, "in.pcm")
        try:
            r = subprocess.run(
                ["ffmpeg", "-y", "-v", "error", "-i", src,
                 "-ar", "24000", "-ac", "1", "-f", "s16le", pcm],
                capture_output=True, text=True, timeout=120)
        except FileNotFoundError:
            print(json.dumps({"ok": False, "error": "ffmpeg 没装"}))
            return 1
        if r.returncode != 0 or not os.path.exists(pcm) or os.path.getsize(pcm) == 0:
            print(json.dumps({"ok": False, "error": "ffmpeg failed: " + (r.stderr or "")[:300]}))
            return 1
        duration = pilk.encode(pcm, dst, pcm_rate=24000, tencent=True)
    size = os.path.getsize(dst)
    print(json.dumps({"ok": True, "duration": duration, "bytes": size}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
