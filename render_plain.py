# -*- coding: utf-8 -*-
"""不依赖 ezdxf 渲染后端，自己遍历实体画图，用于客观比对几何还原度。"""
import math
import sys

import ezdxf
import fitz
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.collections import LineCollection
from PIL import Image


def dxf_lines(path):
    doc = ezdxf.readfile(path)
    msp = doc.modelspace()
    segs = []
    kinds = {}
    texts = []
    for e in msp:
        t = e.dxftype()
        kinds[t] = kinds.get(t, 0) + 1
        if t == "MTEXT":
            try:
                txt = e.plain_text()
                ins = e.dxf.insert
                h = float(e.dxf.char_height or 2.5)
                rot = 0.0
                try:
                    rot = float(e.dxf.get('rotation', 0) or 0)
                except Exception:
                    pass
                texts.append((ins.x, ins.y, txt, h, rot))
            except Exception:
                pass
        if t == "LINE":
            segs.append([(e.dxf.start.x, e.dxf.start.y), (e.dxf.end.x, e.dxf.end.y)])
        elif t == "LWPOLYLINE":
            pts = [(p[0], p[1]) for p in e.get_points()]
            if e.closed and pts:
                pts.append(pts[0])
            for i in range(len(pts) - 1):
                segs.append([pts[i], pts[i + 1]])
        elif t == "CIRCLE":
            c, r = e.dxf.center, e.dxf.radius
            n = 48
            pts = [(c.x + r * math.cos(2 * math.pi * i / n), c.y + r * math.sin(2 * math.pi * i / n))
                   for i in range(n + 1)]
            for i in range(n):
                segs.append([pts[i], pts[i + 1]])
        elif t == "ARC":
            c, r = e.dxf.center, e.dxf.radius
            a1, a2 = math.radians(e.dxf.start_angle), math.radians(e.dxf.end_angle)
            if a2 <= a1:
                a2 += 2 * math.pi
            n = max(8, int((a2 - a1) / (2 * math.pi) * 48))
            pts = [(c.x + r * math.cos(a1 + (a2 - a1) * i / n),
                    c.y + r * math.sin(a1 + (a2 - a1) * i / n)) for i in range(n + 1)]
            for i in range(n):
                segs.append([pts[i], pts[i + 1]])
        elif t == "SPLINE":
            try:
                cp = [(p[0], p[1]) for p in e.control_points]
            except Exception:
                cp = []
            if len(cp) >= 4:
                n = 16
                for i in range(n):
                    t0, t1 = i / float(n), (i + 1) / float(n)
                    segs.append([_bez(cp, t0), _bez(cp, t1)])
    return segs, kinds, texts


def _bez(cp, t):
    # 三次贝塞尔（4 控制点）
    p0, p1, p2, p3 = cp[0], cp[1], cp[2], cp[3]
    mt = 1 - t
    return (mt**3*p0[0] + 3*mt*mt*t*p1[0] + 3*mt*t*t*p2[0] + t**3*p3[0],
            mt**3*p0[1] + 3*mt*mt*t*p1[1] + 3*mt*t*t*p2[1] + t**3*p3[1])


def plot(segs, texts, out, title):
    fig = plt.figure(figsize=(14, 10), facecolor="white")
    ax = fig.add_subplot(111)
    if segs:
        ax.add_collection(LineCollection(segs, colors="#111111", linewidths=0.35))
        xs = [p[0] for s in segs for p in s]
        ys = [p[1] for s in segs for p in s]
        ax.set_xlim(min(xs) - 5, max(xs) + 5)
        ax.set_ylim(min(ys) - 5, max(ys) + 5)
    for (x, y, t, h, rot) in texts:
        ax.text(x, y, t, fontsize=max(2.5, min(9, h * 2.2)), color="#111111",
                ha="left", va="bottom", family="DejaVu Sans",
                rotation=rot, rotation_mode="anchor")
    ax.set_aspect("equal")
    ax.axis("off")
    ax.set_title(title, fontsize=12, color="#333")
    fig.tight_layout()
    fig.savefig(out, dpi=130, facecolor="white")
    plt.close(fig)


pdf, dxf, out = sys.argv[1], sys.argv[2], sys.argv[3]

# PDF
d = fitz.open(pdf)
pix = d[0].get_pixmap(matrix=fitz.Matrix(3, 3))
png_pdf = out.replace(".png", "_pdf.png")
pix.save(png_pdf)
d.close()

segs, kinds, texts = dxf_lines(dxf)
png_dxf = out.replace(".png", "_dxf.png")
plot(segs, texts, png_dxf, "DXF entities: %s" % ", ".join("%s=%d" % kv for kv in sorted(kinds.items())))

a, b = Image.open(png_pdf), Image.open(png_dxf)
W = 1400
def fit(im):
    return im.resize((W, int(im.height * W / float(im.width))), Image.LANCZOS)
a, b = fit(a), fit(b)
H = max(a.height, b.height)
canvas = Image.new("RGB", (W * 2 + 20, H), "white")
canvas.paste(a, (0, 0))
canvas.paste(b, (W + 20, 0))
canvas.save(out)
print("对比图：%s  (%dx%d)  实体：%s" % (out, canvas.width, canvas.height, kinds))
