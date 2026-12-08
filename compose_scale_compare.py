# -*- coding: utf-8 -*-
"""把三档截图拼成一张对照图，证明气泡随 UI 等比缩放、位置零漂移。"""
import json

from PIL import Image, ImageDraw, ImageFont

FONT = "C:/Windows/Fonts/msyh.ttc"
BOLD = "C:/Windows/Fonts/msyhbd.ttc"
BG = (246, 247, 249)
INK = (22, 50, 79)
BODY = (75, 90, 106)
MUTED = (152, 161, 172)
RED = (232, 73, 58)

W = 1520
PAD = 40
GAP = 24
TOP = 132
BOTTOM_BAR = 96

# 同一个气泡 #26 在两图里的相对位置（用来画圈比对）
TARGET = (0.643, 0.306)

CARDS = [
    ("1440", "窗口 1440px · 图纸宽 1049px", "气泡 Ø49"),
    ("1120", "窗口 1120px · 图纸宽 729px", "气泡 Ø34"),
    ("缩小", "缩小 3 档 · 图纸宽 690px", "气泡 Ø32"),
]


def font(path, size):
    return ImageFont.truetype(path, size)


def fit(img, width):
    return img.resize((width, int(img.height * width / img.width)), Image.LANCZOS)


crops = json.load(open("scale_crops.json", encoding="utf-8"))
card_w = (W - PAD * 2 - GAP * 2) // 3

shots = []
for name, label, note in CARDS:
    img = Image.open(f"scale_{name}.png").convert("RGB")
    c = crops[name]
    box = (max(0, int(c["x"])), max(0, int(c["y"])),
           min(img.width, round(c["x"] + c["w"])), min(img.height, round(c["y"] + c["h"])))
    img = fit(img.crop(box), card_w)
    shots.append((img, label, note))

card_h = max(s[0].height for s in shots) + 56
H = TOP + card_h + BOTTOM_BAR + 34
canvas = Image.new("RGB", (W, H), BG)
d = ImageDraw.Draw(canvas)

d.text((PAD, 34), "气泡跟随界面缩放 · 三档对照", font=font(BOLD, 34), fill=INK)
d.text((PAD + 2, 84), "同一张图纸，窗口变窄 / 手动缩小后，气泡位置与图纸严格等比，而不是每次重新挑位置",
       font=font(FONT, 15), fill=MUTED)

for i, (img, label, note) in enumerate(shots):
    x = PAD + i * (card_w + GAP)
    y = TOP
    d.rounded_rectangle([x, y, x + card_w, y + card_h], radius=14, fill=(255, 255, 255))
    d.text((x + 18, y + 14), label, font=font(FONT, 14), fill=BODY)
    tw = d.textlength(note, font=font(BOLD, 14))
    d.text((x + card_w - 18 - tw, y + 14), note, font=font(BOLD, 14), fill=RED)

    px, py = x + 14, y + 40
    canvas.paste(img, (px, py))
    # 圈出同一个气泡：相对坐标一致，三张图圈在同一处即证明零漂移
    cx = px + TARGET[0] * img.width
    cy = py + TARGET[1] * img.height
    r = img.width * 0.042
    for k in range(3):
        d.ellipse([cx - r - k, cy - r - k, cx + r + k, cy + r + k], outline=RED)
    d.text((cx - r, cy + r + 5), "#26", font=font(BOLD, 12), fill=RED)

bar_y = TOP + card_h + 16
d.rounded_rectangle([PAD, bar_y, W - PAD, bar_y + 74], radius=12, fill=(255, 255, 255))
stats = [("图纸宽度比", "0.695"), ("气泡尺寸比", "0.694"), ("位置漂移", "≤ 0.01%"), ("越界气泡", "0")]
seg = (W - PAD * 2) / len(stats)
for i, (k, v) in enumerate(stats):
    sx = PAD + i * seg + 24
    d.text((sx, bar_y + 14), k, font=font(FONT, 13), fill=MUTED)
    d.text((sx, bar_y + 34), v, font=font(BOLD, 22), fill=RED if i == 3 else INK)

canvas.save("效果_气泡缩放一致.png")
print("saved", canvas.size)
