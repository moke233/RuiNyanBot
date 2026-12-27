#!/usr/bin/env python3
"""数据同步工具：从哔哩哔哩游戏 Wiki 同步原神/星铁/绝区零/崩坏三角色数据集与别名表。

用法：
  python3 tools/sync_data.py            # 同步全部（等价 core/guide.py sync all）
  python3 tools/sync_data.py genshin    # 只同步原神（starrail/zzz/bh3 同理，中文游戏名也认）
  python3 tools/sync_data.py --check    # 只看本地数据集规模与更新时间，不联网

同步保留 data/plugin/aliases.json 里学到的别名（learned 段）；
角色数异常跌幅时拒绝覆盖，避免源站抽风把本地数据冲掉。
建议每周跑一次（cron 示例见 tools/README.md）。
"""
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def check():
    for game, label in (("genshin", "原神"), ("starrail", "星铁"),
                        ("zzz", "绝区零"), ("bh3", "崩坏三")):
        p = os.path.join(ROOT, "data", "plugin", f"{game}_characters.json")
        d = json.load(open(p, encoding="utf-8"))
        print(f"{label}: {len(d.get('characters', []))} 个角色，"
              f"来源 {d.get('source')}，更新于 {d.get('updated_at')}")
    p = os.path.join(ROOT, "data", "plugin", "aliases.json")
    a = json.load(open(p, encoding="utf-8"))
    print("别名表: " + " / ".join(
        f"{label} {len(a.get(game, {}))} 条" for game, label in
        (("genshin", "原神"), ("starrail", "星铁"),
         ("zzz", "绝区零"), ("bh3", "崩坏三")))
        + f"，更新于 {a.get('updated_at')}")


def main():
    arg = sys.argv[1] if len(sys.argv) > 1 else "all"
    if arg == "--check":
        check()
        return 0
    if arg not in ("all", "genshin", "starrail", "zzz", "bh3",
                   "原神", "星铁", "绝区零", "崩坏三", "崩坏3", "崩三"):
        print(__doc__)
        return 2
    p = subprocess.run([sys.executable, os.path.join(ROOT, "core", "guide.py"),
                        "sync", arg], cwd=ROOT)
    if p.returncode == 0:
        check()
    return p.returncode


if __name__ == "__main__":
    sys.exit(main())
