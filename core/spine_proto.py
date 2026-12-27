#!/usr/bin/env python3
"""Spine 式骨骼动画原型 (自研 rig, 非 Spine 官方运行时)。

分层素材 + 骨骼层级 + FK 旋转: 头/马尾/躯干/双臂/双腿各成图层,
绕肩/髋/颈枢轴旋转, 动画曲线驱动 (待机/挥手/走路)。
与动态漫切层 rig 的区别: 素材按骨骼专门分层、底图补洞、
动作是骨骼角度曲线而不是整图位移, 更接近游戏骨骼动画。
边界: 单张立绘切分, 无肘/膝关节二级骨骼, 转身需另备侧面素材。
"""
import json
import math
import os
import subprocess
import sys

from PIL import Image, ImageDraw, ImageFont

ASSETS = (os.environ.get("MOTION_COMIC_ASSET_DIR")
          or os.environ.get("MANJU_ASSET_DIR") or os.path.join(
              os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
              "data", "motion_comic_assets"))  # repo root data/

# 骨骼定义: name -> (parent, pivot(x,y) 素材坐标, polygons)
# walk 素材 pose_walk.png 436x919 (侧面), wave 素材 expr_happy.png 384x996
WALK_BONES = {
    "ponytail": ("head", (140, 60),
                 [[(15, 5), (150, 0), (155, 90), (110, 200),
                   (40, 195), (20, 90)]]),
    "head": ("torso", (215, 195),
             [[(130, 0), (300, 0), (300, 210), (190, 215),
               (135, 150)]]),
    "arm_far": ("torso", (270, 315),
                [[(250, 295), (305, 320), (348, 455), (335, 512),
                  (282, 502), (248, 400)]]),
    "leg_far": ("torso", (165, 580),
                [[(115, 565), (205, 575), (155, 705), (82, 832),
                  (98, 918), (2, 918), (8, 845), (68, 715)]]),
    "leg_near": ("torso", (240, 580),
                 [[(200, 565), (280, 575), (318, 722), (362, 852),
                   (432, 855), (435, 918), (338, 918), (298, 758),
                   (248, 638)]]),
    "arm_near": ("torso", (178, 222),
                 [[(148, 198), (208, 212), (192, 432), (168, 502),
                   (102, 502), (92, 428), (118, 258)],
                  [(0, 488), (128, 492), (132, 712), (0, 712)]]),
}
# 底图补洞: (polygon, fill RGBA) 躯干被臂/腿/头遮住处先填近似色
WALK_PATCHES = [
    ([(128, 195), (300, 195), (300, 235), (150, 235)],
     (245, 245, 248, 255)),                      # 领口白衬衫
    ([(138, 208), (212, 218), (198, 442), (108, 442), (112, 258)],
     (216, 188, 148, 255)),                      # 马甲米色
]
WAVE_BONES = {
    "arm_wave": ("torso", (142, 332),
                 [[(0, 0), (88, 0), (98, 92), (152, 252),
                   (168, 342), (112, 362), (68, 218), (32, 98)]]),
}
WAVE_PATCHES = [
    ([(95, 245), (170, 260), (172, 350), (105, 350)],
     (245, 245, 248, 255)),                      # 袖根白衬衫
]


def _mask(size, polys):
    m = Image.new("L", size, 0)
    d = ImageDraw.Draw(m)
    for poly in polys:
        d.polygon(poly, fill=255)
    return m


def build_rig(asset, bones, patches):
    """切分层 + 底图补洞, 返回 (base, {name: layer})。"""
    im = Image.open(os.path.join(ASSETS, asset)).convert("RGBA")
    layers = {}
    erase = Image.new("L", im.size, 0)
    for name, (_parent, _pivot, polys) in bones.items():
        m = _mask(im.size, polys)
        layer = Image.new("RGBA", im.size, (0, 0, 0, 0))
        layer.paste(im, (0, 0), m)
        layers[name] = layer
        erase.paste(255, (0, 0), m)
    base = im.copy()
    # 补洞先画, 再把骨骼区域外擦除: 补洞只填骨骼遮住的底图
    patch_im = Image.new("RGBA", im.size, (0, 0, 0, 0))
    pd = ImageDraw.Draw(patch_im)
    for poly, fill in patches:
        pd.polygon(poly, fill=fill)
    from PIL import ImageChops as _IC
    # 补洞只填原图不透明处, 否则多边形里的透明背景会被填成色块
    base.paste(patch_im, (0, 0), _IC.multiply(erase, im.getchannel("A")))
    # 骨骼区域内补洞没盖到的地方擦成透明 (如腿间背景)
    hole = Image.new("RGBA", im.size, (0, 0, 0, 0))
    covered = Image.composite(
        Image.new("L", im.size, 255), Image.new("L", im.size, 0),
        patch_im.getchannel("A"))
    from PIL import ImageChops
    remain = ImageChops.subtract(erase, covered)
    base.paste(hole, (0, 0), remain)
    return base, layers


def _rot(layer, pivot, angle):
    if abs(angle) < 0.05:
        return layer
    return layer.rotate(angle, resample=Image.BILINEAR,
                        center=pivot, expand=False)


def compose_walk(base, layers, ang):
    """FK 合成: 远臂/远腿 -> 躯干 -> 近腿 -> 头/马尾 -> 近臂。"""
    canvas = Image.new("RGBA", (base.width + 240, base.height + 80),
                       (0, 0, 0, 0))
    off = (120, 40)

    def put(im):
        canvas.alpha_composite(im, off)

    put(_rot(layers["arm_far"], WALK_BONES["arm_far"][1],
             ang.get("arm_far", 0)))
    put(_rot(layers["leg_far"], WALK_BONES["leg_far"][1],
             ang.get("leg_far", 0)))
    put(base)
    put(_rot(layers["leg_near"], WALK_BONES["leg_near"][1],
             ang.get("leg_near", 0)))
    head_ang = ang.get("head", 0)
    put(_rot(layers["head"], WALK_BONES["head"][1], head_ang))
    put(_rot(layers["ponytail"], WALK_BONES["ponytail"][1],
             head_ang + ang.get("ponytail", 0)))
    put(_rot(layers["arm_near"], WALK_BONES["arm_near"][1],
             ang.get("arm_near", 0)))
    return canvas


def compose_wave(base, layers, ang):
    canvas = Image.new("RGBA", (base.width + 240, base.height + 80),
                       (0, 0, 0, 0))
    off = (120, 40)
    canvas.alpha_composite(base, off)
    canvas.alpha_composite(
        _rot(layers["arm_wave"], WAVE_BONES["arm_wave"][1], ang), off)
    return canvas


def skeleton_json():
    return {
        "format": "ruimiao-spine-proto/1",
        "note": "自研骨骼原型, 非 Spine 官方格式; 骨骼/枢轴/动画曲线",
        "rigs": {
            "walk": {"asset": "pose_walk.png", "bones": {
                k: {"parent": v[0], "pivot": v[1]}
                for k, v in WALK_BONES.items()}},
            "wave": {"asset": "expr_happy.png", "bones": {
                k: {"parent": v[0], "pivot": v[1]}
                for k, v in WAVE_BONES.items()}},
        },
        "animations": {
            "idle": "整身呼吸缩放+上下浮动",
            "wave": "arm_wave 绕肩 sin 摆动 ±13°",
            "walk": "双腿反相 ±15°/双臂反相 ±11°/头 ±2°/"
                    "马尾滞后 ±6°/身体起伏",
        },
    }


def _font(size):
    for p in ("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"):
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                pass
    return ImageFont.load_default()


def render(out_mp4, dur=9.0, fps=24, w=540, h=960):
    walk_base, walk_layers = build_rig("pose_walk.png", WALK_BONES,
                                       WALK_PATCHES)
    wave_base, wave_layers = build_rig("expr_happy.png", WAVE_BONES,
                                       WAVE_PATCHES)
    front = Image.open(os.path.join(ASSETS, "ruimiao_front.png")
                       ).convert("RGBA")
    bg = Image.open(os.path.join(ASSETS, "bg_street.jpg")
                    ).convert("RGB")
    # 背景放大供走路滚动
    bg_big = bg.resize((int(w * 1.8), h), Image.BILINEAR)
    frames_dir = "/tmp/spine_proto_frames"
    os.makedirs(frames_dir, exist_ok=True)
    n = int(dur * fps)
    for i in range(n):
        t = i / fps
        # 背景滚动只在走路段
        scroll = 0
        if t >= 5.5:
            scroll = int((t - 5.5) / 3.5 * (bg_big.width - w))
        canvas = bg_big.crop((scroll, 0, scroll + w, h)).convert("RGBA")
        label = ""
        if t < 2.5:  # 待机
            label = "idle 待机"
            s = 0.78 + 0.006 * math.sin(t * 2.2)
            ch = front.resize((int(front.width * s * 1.55),
                               int(front.height * s * 1.55)),
                              Image.BILINEAR)
            x = (w - ch.width) // 2
            y = h - ch.height - 90 + int(4 * math.sin(t * 2.2))
            canvas.alpha_composite(ch, (x, y))
        elif t < 5.5:  # 挥手
            label = "wave 挥手 (arm 骨骼绕肩)"
            lt = t - 2.5
            ang = 13 * math.sin(lt * 5.2) * min(1.0, lt * 2)
            ch = compose_wave(wave_base, wave_layers, ang)
            ch = ch.resize((int(ch.width * 0.82), int(ch.height * 0.82)),
                           Image.BILINEAR)
            x = (w - ch.width) // 2
            y = h - ch.height - 70 + int(3 * math.sin(lt * 5.2))
            canvas.alpha_composite(ch, (x, y))
        else:  # 走路
            label = "walk 走路 (双腿/双臂反相骨骼)"
            lt = t - 5.5
            ph = lt * 6.4
            ang = {
                "leg_near": 15 * math.sin(ph),
                "leg_far": 15 * math.sin(ph + math.pi),
                "arm_near": 11 * math.sin(ph + math.pi),
                "arm_far": 11 * math.sin(ph),
                "head": 2 * math.sin(ph * 0.5),
                "ponytail": 6 * math.sin(ph - 0.9),
            }
            ch = compose_walk(walk_base, walk_layers, ang)
            ch = ch.resize((int(ch.width * 0.86), int(ch.height * 0.86)),
                           Image.BILINEAR)
            x = int(-40 + lt / 3.5 * 160)
            y = h - ch.height - 60 - int(abs(math.sin(ph)) * 10)
            canvas.alpha_composite(ch, (x, y))
        d = ImageDraw.Draw(canvas, "RGBA")
        d.rectangle([0, h - 64, w, h], fill=(18, 20, 28, 200))
        d.text((24, h - 48), label, font=_font(26),
               fill=(255, 255, 255, 255))
        canvas.convert("RGB").save(
            os.path.join(frames_dir, f"f{i:04d}.png"))
    subprocess.run(
        ["ffmpeg", "-y", "-framerate", str(fps), "-i",
         os.path.join(frames_dir, "f%04d.png"),
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "20",
         out_mp4], check=True, capture_output=True)
    return out_mp4


if __name__ == "__main__":
    if "--skeleton" in sys.argv:
        print(json.dumps(skeleton_json(), ensure_ascii=False, indent=1))
    else:
        out = sys.argv[1] if len(sys.argv) > 1 else "/tmp/spine_proto.mp4"
        print(render(out))
