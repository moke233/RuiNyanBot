#!/usr/bin/env python3
"""漫剧资产建库: 素材表 (src/*.webp) -> 裁切/抠图 -> motion_comic_assets/。

- 表情差分表 3x2: happy/thinking/surprised/proud/shy/walk(姿势)
- 背景表 2x2: classroom/street/riverside/bedroom
- 道具表 3x2: cat/cat_eat/bag/juice/phone/fish
纯品红底泛洪抠图 (复用 motion_comic._flood_cutout) + 去品红边。
重跑幂等; 新素材表放进 data/motion_comic_assets/src/ 后改 SHEETS 文件名再跑。
"""
import glob, json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # core/
import motion_comic

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # repo root
ASSET = os.path.join(BASE, "data", "motion_comic_assets")
SRC = os.path.join(ASSET, "src")

SHEETS = {
    "expr": ("*expression-sprite*", 3, 2,
             ["expr_happy", "expr_thinking", "expr_surprised",
              "expr_proud", "expr_shy", "pose_walk"]),
    "props": ("*prop-sprite*", 3, 2,
              ["prop_cat", "prop_cat_eat", "prop_bag",
               "prop_juice", "prop_phone", "prop_fish"]),
    "bg": ("*background-art*", 2, 2,
           ["bg_classroom", "bg_street", "bg_riverside", "bg_bedroom"]),
}


def _despill(im):
    px = im.load()
    for y in range(im.height):
        for x in range(im.width):
            r, g, b, a = px[x, y]
            if a and min(r, b) - g > 70:  # 品红边
                px[x, y] = (g + 40, g, g + 40, int(a * 0.35))
    return im


def main():
    from PIL import Image
    manifest = {}
    for kind, (pat, cols, rows, names) in SHEETS.items():
        hits = sorted(glob.glob(os.path.join(SRC, pat + ".webp")))
        if not hits:
            print("MISS", kind, pat); continue
        sheet = Image.open(hits[-1]).convert("RGB")
        W, H = sheet.size
        cw, ch = W // cols, H // rows
        for i, name in enumerate(names):
            cell = sheet.crop(((i % cols) * cw, (i // cols) * ch,
                               (i % cols + 1) * cw, (i // cols + 1) * ch))
            if kind == "bg":
                out = os.path.join(ASSET, name + ".jpg")
                cell.save(out, quality=90)
            else:
                cut = _despill(motion_comic._flood_cutout(cell, tol=48))
                out = os.path.join(ASSET, name + ".png")
                cut.save(out)
            os.chmod(out, 0o600)
            manifest[name] = out
            print(name, Image.open(out).size, os.path.getsize(out))
    with open(os.path.join(ASSET, "manifest.json"), "w",
              encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)
    print("manifest", len(manifest))


if __name__ == "__main__":
    main()
