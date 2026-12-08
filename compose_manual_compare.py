# -*- coding: utf-8 -*-
"""生成「手工框选：修复前 vs 修复后」对照图。"""
from PIL import Image, ImageDraw, ImageFont

FONT_PATH = r"C:\Windows\Fonts\msyh.ttc"
BOLD_PATH = r"C:\Windows\Fonts\msyhbd.ttc"


def font(size, bold=False):
    try:
        return ImageFont.truetype(BOLD_PATH if bold else FONT_PATH, size)
    except Exception:
        return ImageFont.load_default()


BG = (246, 247, 249)
INK = (22, 50, 79)
MUTED = (152, 161, 172)
GREEN = (21, 181, 99)
FILL = (67, 224, 137, 34)
RED = (217, 39, 39)

SRC = "fresh-data/uploads/ds-173141-805286.png"
FULL = [337, 287, 378, 302]
FRAG = [351, 287, 364, 302]
AFTER = [338, 288, 375, 301]

im0 = Image.open(SRC).convert("RGB")
PAD = 30
BOX = (FULL[0] - PAD, FULL[1] - PAD - 26, FULL[2] + PAD, FULL[3] + PAD)
ZOOM = 5
w = (BOX[2] - BOX[0]) * ZOOM
h = (BOX[3] - BOX[1]) * ZOOM


def panel(rect, label, note, bubble=False):
    crop = im0.crop(BOX).resize((w, h), Image.LANCZOS)
    x1 = (rect[0] - BOX[0]) * ZOOM
    y1 = (rect[1] - BOX[1]) * ZOOM
    x2 = (rect[2] - BOX[0]) * ZOOM
    y2 = (rect[3] - BOX[1]) * ZOOM
    overlay = Image.new("RGBA", crop.size, (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    od.rectangle([x1, y1, x2, y2], fill=(67, 224, 137, 46), outline=GREEN, width=3)
    crop = Image.alpha_composite(crop.convert("RGBA"), overlay).convert("RGB")
    d = ImageDraw.Draw(crop)
    if bubble:
        cx = (x1 + x2) / 2
        r = 46
        by = y1 - 18 - r
        d.ellipse([cx - r, by - r, cx + r, by + r], fill=(255, 255, 255), outline=RED, width=4)
        d.ellipse([cx - r + 9, by - r + 9, cx + r - 9, by + r - 9], outline=(232, 96, 96), width=2)
        d.text((cx, by), "1", font=font(38, True), fill=RED, anchor="mm")
        d.line([(cx, by + r), (cx, y1)], fill=RED, width=3)
    return crop


CARD_W = w
CARD_H = h + 96
GAP = 26
MARGIN = 40
W = MARGIN * 2 + CARD_W * 2 + GAP
H = 190 + CARD_H + 96

canvas = Image.new("RGB", (W, H), BG)
d = ImageDraw.Draw(canvas)

d.text((MARGIN, 46), "手工框选：框必须盖住整串尺寸", font=font(38, True), fill=INK)
d.text((MARGIN + 2, 100),
       "OCR 常把「176±0.1」这类尺寸拆成几段，模型也只给一个偏小的框 —— 用户框住整串，气泡却只压住中间两个字符",
       font=font(16), fill=MUTED)

for i, (rect, title, note, bubble) in enumerate([
    (FRAG, "修复前", "气泡框只盖住中间两个字符，指向不明", False),
    (AFTER, "修复后", "按墨迹长回整串尺寸，气泡指向清楚", True),
]):
    x = MARGIN + i * (CARD_W + GAP)
    y = 150
    d.rounded_rectangle([x, y, x + CARD_W, y + CARD_H], radius=16, fill=(255, 255, 255))
    crop = panel(rect, title, note, bubble)
    canvas.paste(crop, (x, y))
    color = (216, 74, 58) if i == 0 else (47, 165, 95)
    d.text((x + 20, y + h + 16), title, font=font(20, True), fill=color)
    d.text((x + 20, y + h + 50), note, font=font(15), fill=(75, 90, 106))

d.text((MARGIN, H - 58),
       "判定依据：绿色方框 = 标注 bbox 实际绘制范围；修复后按图纸墨迹生长，受「框选范围」和「字间空隙」双重限制，不会串到旁边的尺寸",
       font=font(13), fill=MUTED)

canvas.save("效果_手工框整串.png")
print("saved", canvas.size)
