#!/usr/bin/env python3
"""脱敏扫描：提交/发布前扫一遍仓库，找疑似密钥与私人信息。

用法：python3 tools/scan_secrets.py [目录]（默认仓库根）
逐行报告命中（文件:行号 [规则] 片段），退出码 0=无命中，1=有命中需人工核查。
占位符（YOUR_...、空字符串、example）不算命中；规则名本身出现在
代码/文档里（如变量名 access_token）只要后面没跟实际值就不报。
"""
import os
import re
import sys

RULES = [
    ("密钥赋值", re.compile(
        r"(?i)(token|secret|password|passwd|api[_-]?key|cookie|app[_-]?secret)"
        r"\s*[:=]\s*[\"'](?!(?:|YOUR_[A-Z_]+|example|placeholder|xxx+)[\"'])"
        r"[^\"'\s]{8,}[\"']")),
    ("Bearer令牌", re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]{16,}")),
    ("邮箱", re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")),
    ("手机号", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")),
    ("长十六进制ID", re.compile(r"(?<![0-9a-fA-F])[0-9a-fA-F]{32,}(?![0-9a-fA-F])")),
    ("本机绝对路径", re.compile(r"/(?:home|Users)/[A-Za-z0-9._\-]+/")),
]
SKIP_DIRS = {".git", "__pycache__", "vendor", "engines", "private"}
# 已知误报：隧道 SSH 目标、示例域名不是邮箱
EMAIL_ALLOW = ("@free.pinggy.io", "@example.com", "@example.org")
# 已知误报：Ed25519 曲线常数（公开数学常数，不是 ID）
LINE_ALLOW = ("27742317777372353535851937790883648493",)
SKIP_FILES = {"scan_secrets.py"}  # 本文件含规则正则本身
TEXT_EXT = {".py", ".md", ".json", ".txt", ".yml", ".yaml", ".toml", ".cfg",
            ".ini", ".sh", ".mjs", ".js", ""}


def main():
    root = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(
        os.path.dirname(os.path.abspath(__file__)))
    hits = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for fn in sorted(filenames):
            if fn in SKIP_FILES or os.path.splitext(fn)[1] not in TEXT_EXT:
                continue
            path = os.path.join(dirpath, fn)
            try:
                lines = open(path, encoding="utf-8").read().splitlines()
            except (UnicodeDecodeError, OSError):
                continue
            for i, line in enumerate(lines, 1):
                for name, pat in RULES:
                    m = pat.search(line)
                    if m and not any(a in line for a in LINE_ALLOW) and not (
                            name == "邮箱" and any(
                                a in line for a in EMAIL_ALLOW)):
                        hits += 1
                        rel = os.path.relpath(path, root)
                        print(f"{rel}:{i} [{name}] {line.strip()[:120]}")
    print(f"扫描完成：{hits} 处命中" + ("，请逐个核查" if hits else "，干净"))
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
