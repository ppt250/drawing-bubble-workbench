# -*- coding: utf-8 -*-
"""把 PDF 原图和生成的 DXF 并排渲染成对比图，用于判断矢量还原度。"""
import os
import sys

import fitz
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import ezdxf
from ezdxf.addons.drawing import RenderContext, Frontend
from ezdxf.addons.drawing.matplotlib import MatplotlibBackend

pdf = sys.argv[1]
dxf = sys.argv[2]
out = sys.argv[3]

# --- PDF 渲染 ---
doc = fitz.open(pdf)
pg = doc[0]
pix = pg.get_pixmap(matrix=fitz.Matrix(3, 3))
pdf_png = out.replace(".png", "_pdf.png")
pix.save(pdf_png)
doc.close()

# --- DXF 渲染 ---
d = ezdxf.readfile(dxf)
msp = d.modelspace()
fig = plt.figure(figsize=(18, 18 / 1.414), facecolor="white")
ax = fig.add_axes([0, 0, 1, 1])
ax.set_facecolor("white")
ctx = RenderContext(d)
Frontend(ctx, MatplotlibBackend(ax)).draw_layout(msp, finalize=True)
dxf_png = out.replace(".png", "_dxf.png")
fig.savefig(dxf_png, dpi=140, facecolor="white")
plt.close(fig)

# --- 拼图 ---
from PIL import Image
a = Image.open(pdf_png)
b = Image.open(dxf_png)
W = 1500
def fit(im):
    r = W / float(im.width)
    return im.resize((W, int(im.height * r)), Image.LANCZOS)
a, b = fit(a), fit(b)
canvas = Image.new("RGB", (W * 2 + 24, max(a.height, b.height)), "white")
canvas.paste(a, (0, 0))
canvas.paste(b, (W + 24, 0))
canvas.save(out)
print("对比图：%s  (%dx%d)" % (out, canvas.width, canvas.height))
