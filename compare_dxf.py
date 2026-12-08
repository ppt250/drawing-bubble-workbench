# -*- coding: utf-8 -*-
"""三栏对比：原图 PDF ｜ 对方 DWG ｜ 我们出的 DXF。

用法：python compare_dxf.py <pdf> <their.dxf> <ours.dxf> <out.png>
"""
import math
import sys

import ezdxf
import fitz
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.collections import LineCollection
from matplotlib.lines import Line2D
from PIL import Image

plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False

ACI = {7: "#1a1a1a", 1: "#d32f2f", 2: "#c99700", 3: "#2e7d32",
       4: "#0097a7", 5: "#1565c0", 8: "#9e9e9e", 9: "#c8c8c8"}


def _bez(cp, t):
    p0, p1, p2, p3 = cp[0], cp[1], cp[2], cp[3]
    mt = 1 - t
    return (mt**3*p0[0] + 3*mt*mt*t*p1[0] + 3*mt*t*t*p2[0] + t**3*p3[0],
            mt**3*p0[1] + 3*mt*mt*t*p1[1] + 3*mt*t*t*p2[1] + t**3*p3[1])


def _segs(e, out):
    t = e.dxftype()
    if t == "LINE":
        out.append([(e.dxf.start.x, e.dxf.start.y), (e.dxf.end.x, e.dxf.end.y)])
    elif t == "LWPOLYLINE":
        pts = [(p[0], p[1]) for p in e.get_points()]
        if e.closed and pts:
            pts.append(pts[0])
        for i in range(len(pts) - 1):
            out.append([pts[i], pts[i + 1]])
    elif t == "CIRCLE":
        c, r = e.dxf.center, e.dxf.radius
        n = 48
        pts = [(c.x + r * math.cos(2 * math.pi * i / n), c.y + r * math.sin(2 * math.pi * i / n))
               for i in range(n + 1)]
        for i in range(n):
            out.append([pts[i], pts[i + 1]])
    elif t == "ARC":
        c, r = e.dxf.center, e.dxf.radius
        a1, a2 = math.radians(e.dxf.start_angle), math.radians(e.dxf.end_angle)
        if a2 <= a1:
            a2 += 2 * math.pi
        n = max(8, int((a2 - a1) / (2 * math.pi) * 48))
        pts = [(c.x + r * math.cos(a1 + (a2 - a1) * i / n),
                c.y + r * math.sin(a1 + (a2 - a1) * i / n)) for i in range(n + 1)]
        for i in range(n):
            out.append([pts[i], pts[i + 1]])
    elif t == "SPLINE":
        try:
            cp = [(p[0], p[1]) for p in e.control_points]
        except Exception:
            cp = []
        if len(cp) >= 4:
            n = 16
            for i in range(n):
                out.append([_bez(cp, i / float(n)), _bez(cp, (i + 1) / float(n))])


def load(path):
    doc = ezdxf.readfile(path)
    msp = doc.modelspace()
    colors = {l.dxf.name: l.dxf.color for l in doc.layers}
    segs, texts = [], []
    for e in msp:
        t = e.dxftype()
        if t in ("HATCH", "DIMENSION") and t == "HATCH":
            continue
        if t == "MTEXT":
            try:
                rot = float(e.dxf.get("rotation", 0) or 0)
            except Exception:
                rot = 0.0
            texts.append((e.dxf.insert.x, e.dxf.insert.y, e.plain_text(),
                          float(e.dxf.char_height or 2.5), rot, e.dxf.layer))
        elif t == "DIMENSION":
            try:
                for v in e.virtual_entities():
                    if v.dxftype() in ("MTEXT", "TEXT"):
                        txt = v.plain_text() if v.dxftype() == "MTEXT" else v.dxf.text
                        h = float(v.dxf.char_height if v.dxftype() == "MTEXT" else v.dxf.height)
                        rot = float(v.dxf.get("rotation", 0) or 0)
                        texts.append((v.dxf.insert.x, v.dxf.insert.y, txt, h, rot, e.dxf.layer))
                    else:
                        tmp = []
                        _segs(v, tmp)
                        segs += [(s, e.dxf.layer) for s in tmp]
            except Exception:
                pass
        else:
            tmp = []
            _segs(e, tmp)
            segs += [(s, e.dxf.layer) for s in tmp]
    return segs, texts, colors, len(msp)


def panel(ax, segs, texts, colors, title):
    by_layer = {}
    for s, layer in segs:
        by_layer.setdefault(layer, []).append(s)
    for layer, ss in by_layer.items():
        ax.add_collection(LineCollection(ss, colors=ACI.get(colors.get(layer, 7), "#333"),
                                         linewidths=0.35))
    for (x, y, t, h, rot, layer) in texts:
        ax.text(x, y, t, fontsize=max(2.2, min(7, h * 1.7)),
                color=ACI.get(colors.get(layer, 7), "#333"),
                ha="left", va="bottom", rotation=rot, rotation_mode="anchor")
    xs = [p[0] for s, _ in segs for p in s]
    ys = [p[1] for s, _ in segs for p in s]
    if xs:
        ax.set_xlim(min(xs) - 5, max(xs) + 5)
        ax.set_ylim(min(ys) - 5, max(ys) + 5)
    ax.set_aspect("equal")
    ax.axis("off")
    ax.set_title(title, fontsize=11, color="#333")


def main():
    pdf, their, ours, out = sys.argv[1:5]

    d = fitz.open(pdf)
    pix = d[0].get_pixmap(matrix=fitz.Matrix(3, 3))
    png = out.replace(".png", "_pdf.png")
    pix.save(png)
    d.close()

    ts, tt, tc, tn = load(their)
    os_, ot, oc, on = load(ours)
    tdim = sum(1 for t in tt if t[5] == "NATIVE_DIMENSIONS")

    fig, axes = plt.subplots(1, 3, figsize=(22, 8), facecolor="white")
    axes[0].imshow(Image.open(png))
    axes[0].axis("off")
    axes[0].set_title("原图 PDF", fontsize=11, color="#333")
    panel(axes[1], ts, tt, tc, "对方 DWG：%d 个实体 / %d 个原生尺寸 / %d 段文字"
          % (tn, tdim, len(tt) - tdim))
    panel(axes[2], os_, ot, oc, "我们的 DXF：%d 个实体 / 0 个原生尺寸 / %d 段文字"
          % (on, len(ot)))

    handles = [Line2D([0], [0], color=ACI.get(2), lw=2.2, label="原生尺寸（他们黄 / 我们红）"),
               Line2D([0], [0], color=ACI.get(4), lw=2.2, label="标注文字（青）"),
               Line2D([0], [0], color=ACI.get(7), lw=2.2, label="轮廓（黑）")]
    fig.legend(handles=handles, loc="lower center", ncol=3, fontsize=10, frameon=False)
    fig.tight_layout(rect=(0, 0.04, 1, 1))
    fig.savefig(out, dpi=150, facecolor="white")
    plt.close(fig)
    print("对比图：%s" % out)


if __name__ == "__main__":
    main()
