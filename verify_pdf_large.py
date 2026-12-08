# -*- coding: utf-8 -*-
"""大幅面 PDF 解析验收：300dpi 下会超过 Pillow decompression-bomb 阈值的页面。

旧实现固定按 dpi 渲染，一张 A0+ 图纸能到 3 亿像素 → Image.open 直接抛
"Image size exceeds limit ... decompression bomb"，整张图纸连打开都失败。
"""
import io
import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(BASE, "mirror"))
os.environ.setdefault("DB_DATA_DIR", os.path.join(BASE, "e2e-data"))

import fitz  # noqa: E402

import server  # noqa: E402

PASS, FAIL = [], []


def ok(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  " + str(extra)[:240]))


def make_pdf(width_pt, height_pt):
    doc = fitz.open()
    page = doc.new_page(width=width_pt, height=height_pt)
    # 画点内容，模拟图纸
    page.draw_rect(fitz.Rect(50, 50, width_pt - 50, height_pt - 50), color=(0, 0, 0), width=3)
    for i in range(12):
        y = 200 + i * 200
        page.draw_line(fitz.Point(100, y), fitz.Point(width_pt - 100, y), color=(0.2, 0.2, 0.2), width=2)
        page.insert_text(fitz.Point(140, y - 12), "M10x1.5 176±0.1 R13.25 Ø7.8", fontsize=28)
    return doc.tobytes()


# 4320x4000 pt ≈ 1524x1411 mm，300dpi 渲染 = 18000x16667 = 3.0 亿像素
big = make_pdf(4320, 4000)
print("PDF 字节数: %.1f KB" % (len(big) / 1024))

# 先算出旧实现会撞到的像素规模
doc = fitz.open(stream=big, filetype="pdf")
rect = doc[0].rect
old_px = (rect.width * 300 / 72) * (rect.height * 300 / 72)
doc.close()
print("300dpi 原始渲染像素: %.0f（Pillow 阈值 178,956,970）" % old_px)
ok("用例确实超过 bomb 阈值", old_px > 178_956_970, old_px)

try:
    disp = server.prepare_image(big, "big.pdf")
    ok("大幅面 PDF 显示图解析成功", True)
    ok("显示图长边 <= 1600", max(disp.size) <= 1600, disp.size)
    print("   显示图:", disp.size)
except Exception as exc:
    ok("大幅面 PDF 显示图解析成功", False, exc)
    print("   显示图:", exc)

try:
    ana = server.prepare_analysis(big, "big.pdf")
    ok("大幅面 PDF 识别图解析成功", True)
    ok("识别图长边 <= 5200", max(ana.size) <= 5200, ana.size)
    ok("识别图长边 >= 3000（精度够用）", max(ana.size) >= 3000, ana.size)
    print("   识别图:", ana.size)
except Exception as exc:
    ok("大幅面 PDF 识别图解析成功", False, exc)
    print("   识别图:", exc)

# 常规 A3 图纸：不能被像素上限压得太低（精度回归）
a3 = make_pdf(1190, 842)
ana3 = server.prepare_analysis(a3, "a3.pdf")
ok("A3 识别图仍是 300dpi（≈4958 宽）", 4600 <= ana3.width <= 5200, ana3.size)
print("   A3 识别图:", ana3.size)

# 普通位图不受影响
from PIL import Image  # noqa: E402

buf = io.BytesIO()
Image.new("RGB", (900, 600), (255, 255, 255)).save(buf, "PNG")
try:
    png = server.prepare_image(buf.getvalue(), "x.png")
    ok("普通位图解析正常", png.size[0] == 900, png.size)
except Exception as exc:
    ok("普通位图解析正常", False, exc)

print("\n=== %d passed, %d failed ===" % (len(PASS), len(FAIL)))
