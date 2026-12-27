#!/usr/bin/env python3
"""改图结果跨群复用缓存（项目口径）。

同一改图任务在多个群/频道发，直接复用已生成结果，不重复生成。
key = 原图 sha256（多图按顺序组合）+ 规范化改图要求文本。
scope 隔离：public 可跨群/频道复用、私聊也可查；private 只在私聊命中，
群里查 private 绝不命中（私聊改的图不往群里串，反过来 public 进私聊可以）。

用法：
  image_reuse.py lookup   --images a.png,b.png --prompt "把文字改成日文" --scope public
  image_reuse.py register --images a.png,b.png --prompt "把文字改成日文" \
      --results x.webp,y.webp --scope public --source "示例群A"
lookup 命中输出 {"hit": true, "results": [...], ...} exit 0；
未命中 {"hit": false} exit 1。索引条目成品文件已不存在时 lookup 剔除该条目不报错。
"""
import argparse
import hashlib
import json
import os
import re
import sys
import time
import unicodedata

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root
INDEX = os.environ.get("IMAGE_REUSE_INDEX_PATH") or os.path.join(
    BASE, "data", "image_reuse_index.json")


def normalize_prompt(text):
    t = unicodedata.normalize("NFKC", text or "").lower()
    t = re.sub(r"[\s，。、；：？！·…—\-_~～,.!?;:\"'“”‘’「」『』（）()【】\[\]<>《》/\\|@#￥$%^&*+=`]+", "", t)
    return t


def file_sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def make_key(images, prompt):
    hashes = [file_sha256(p) for p in images]
    combo = hashlib.sha256("|".join(hashes).encode()).hexdigest()
    return combo, normalize_prompt(prompt)


def load_index():
    try:
        with open(INDEX, encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and isinstance(d.get("entries"), list):
            return d
    except (OSError, ValueError):
        pass
    return {"entries": []}


def save_index(idx):
    os.makedirs(os.path.dirname(INDEX), exist_ok=True)
    tmp = INDEX + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(idx, f, ensure_ascii=False, indent=1)
    os.chmod(tmp, 0o600)
    os.replace(tmp, INDEX)
    os.chmod(INDEX, 0o600)


def split_list(s):
    return [p.strip() for p in (s or "").split(",") if p.strip()]


def cmd_lookup(args):
    images = split_list(args.images)
    for p in images:
        if not os.path.isfile(p):
            print(json.dumps({"hit": False, "reason": "原图不存在: " + p}, ensure_ascii=False))
            return 1
    combo, norm = make_key(images, args.prompt)
    idx = load_index()
    kept, hit = [], None
    for e in idx["entries"]:
        if not e.get("results") or not all(os.path.isfile(r) for r in e["results"]):
            continue
        kept.append(e)
        if hit is None and e.get("image_hash") == combo and e.get("prompt_norm") == norm:
            if args.scope == "public" and e.get("scope") != "public":
                continue
            hit = e
    if len(kept) != len(idx["entries"]):
        idx["entries"] = kept
        save_index(idx)
    if hit:
        print(json.dumps({"hit": True, "results": hit["results"], "scope": hit["scope"],
                          "source": hit.get("source"), "prompt": hit.get("prompt"),
                          "registered_at": hit.get("registered_at")}, ensure_ascii=False))
        return 0
    print(json.dumps({"hit": False}, ensure_ascii=False))
    return 1


def cmd_register(args):
    images = split_list(args.images)
    results = split_list(args.results)
    for p in images + results:
        if not os.path.isfile(p):
            print(json.dumps({"ok": False, "reason": "文件不存在: " + p}, ensure_ascii=False))
            return 1
    combo, norm = make_key(images, args.prompt)
    idx = load_index()
    entry = {
        "image_hash": combo,
        "image_hashes": [file_sha256(p) for p in images],
        "images": [os.path.abspath(p) for p in images],
        "prompt": args.prompt,
        "prompt_norm": norm,
        "results": [os.path.abspath(p) for p in results],
        "scope": args.scope,
        "source": args.source or "",
        "registered_at": int(time.time()),
    }
    idx["entries"] = [e for e in idx["entries"]
                      if not (e.get("image_hash") == combo and e.get("prompt_norm") == norm
                              and e.get("scope") == args.scope)]
    idx["entries"].append(entry)
    save_index(idx)
    print(json.dumps({"ok": True, "scope": args.scope, "results": entry["results"]},
                     ensure_ascii=False))
    return 0


def main():
    ap = argparse.ArgumentParser(description="改图结果复用缓存")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("lookup", "register"):
        p = sub.add_parser(name)
        p.add_argument("--images", required=True, help="原图路径，逗号分隔，多图按顺序")
        p.add_argument("--prompt", required=True, help="改图要求（用户原话）")
        p.add_argument("--scope", choices=("public", "private"), default="public")
        if name == "register":
            p.add_argument("--results", required=True, help="成品路径，逗号分隔")
            p.add_argument("--source", default="", help="首次来源，如 示例群A")
    args = ap.parse_args()
    return cmd_lookup(args) if args.cmd == "lookup" else cmd_register(args)


if __name__ == "__main__":
    sys.exit(main())
