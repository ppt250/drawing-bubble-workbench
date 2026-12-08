# -*- coding: utf-8 -*-
"""按图层颜色渲染 DXF，并与原 PDF 并排出对比图（验证分层是否肉眼可分）。

用法：python render_layers.py <pdf> <dxf> <out.png>
"""
import math
import sys

import ezdxf
import fitz
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

# 图上要写中文（尺寸/标注层名），默认 DejaVu 没有汉字，换成系统黑体
plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False
from matplotlib.collections import LineCollection
from matplotlib.lines import Line2D
from PIL import Image

# ACI → 显示色（白在黑底/白纸上都按深灰画，其余照图层色）
ACI = {7: "#1a1a1a", 1: "#d32f2f", 2: "#b8860b", 3: "#2e7d32",
       4: "#0097a7", 5: "#1565c0", 8: "#9e9e9e", 9: "#c8c8c8"}

NAMES = {
    "01_OUTLINE": "轮廓", "02_DETAIL": "细线", "03_FILL": "填充",
    "04_DIM": "尺寸", "05_NOTE": "标注", "06_BUBBLE": "气泡",
}


def _bez(cp, t):
    p0, p1, p2, p3 = cp[0], cp[1], cp[2], cp[3]
    mt = 1 - t
    return (mt**3*p0[0] + 3*mt*mt*t*p1[0] + 3*mt*t*t*p2[0] + t**3*p3[0],
            mt**3*p0[1] + 3*mt*mt*t*p1[1] + 3*mt*t*t*p2[1] + t**3*p3[1])


def _entity_segs(e, out):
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


def dxf_layers(path):
    doc = ezdxf.readfile(path)
    msp = doc.modelspace()
    segs = {}   # layer -> [seg]
    texts = []  # (x, y, text, h, rot, layer)
    for e in msp:
        layer = e.dxf.layer
        if e.dxftype() == "MTEXT":
            try:
                rot = float(e.dxf.get("rotation", 0) or 0)
            except Exception:
                rot = 0.0
            texts.append((e.dxf.insert.x, e.dxf.insert.y, e.plain_text(),
                          float(e.dxf.char_height or 2.5), rot, layer))
            continue
        if e.dxftype() == "DIMENSION":
            # 原生尺寸没有真实图元，取它的虚拟表示（尺寸线/界线/文字）
            try:
                for v in e.virtual_entities():
                    if v.dxftype() in ("MTEXT", "TEXT"):
                        txt = v.plain_text() if v.dxftype() == "MTEXT" else v.dxf.text
                        h = float(v.dxf.char_height if v.dxftype() == "MTEXT" else v.dxf.height)
                        rot = float(v.dxf.get("rotation", 0) or 0)
                        texts.append((v.dxf.insert.x, v.dxf.insert.y, txt, h, rot, layer))
                    else:
                        _entity_segs(v, segs.setdefault(layer, []))
            except Exception:
                pass
            continue
        _entity_segs(e, segs.setdefault(layer, []))
    return segs, texts, msp


def plot_panel(ax, segs, texts, title, xlim=None, ylim=None):
    for layer, s in segs.items():
        if not s:
            continue
        ax.add_collection(LineCollection(s, colors=ACI.get(
            _layer_color.get(layer, 7), "#333333"), linewidths=0.3))
    allp = [p for s in segs.values() for seg in s for p in seg]
    if xlim and ylim:
        # 放大对比要先给窗口：字号是按"1 个数据单位合多少点"反算的，
        # 视域定错了字就跟着错，必须在外面的 autoscale 之前定好
        ax.set_xlim(*xlim)
        ax.set_ylim(*ylim)
    elif allp:
        xs = [p[0] for p in allp]
        ys = [p[1] for p in allp]
        ax.set_xlim(min(xs) - 5, max(xs) + 5)
        ax.set_ylim(min(ys) - 5, max(ys) + 5)
    ax.set_aspect("equal")
    # 文字要按真实比例画：matplotlib 的 fontsize 是"点"，不是数据单位，
    # 以前按 h*2 拍脑袋给，字号跟图缩放完全脱钩，看对比图会误判大小。
    # 这里先定好视域，再把 1 个数据单位合多少点量出来，按 0.72 的大写高反算字号。
    fig = ax.figure
    ax.apply_aspect()
    p0 = ax.transData.transform((0.0, 0.0))
    p1 = ax.transData.transform((1.0, 0.0))
    pts_per_unit = abs(p1[0] - p0[0]) * 72.0 / fig.dpi
    for (x, y, t, h, rot, layer) in texts:
        ax.text(x, y, t, fontsize=max(0.6, h * pts_per_unit / 0.72),
                color=ACI.get(_layer_color.get(layer, 7), "#333"),
                ha="left", va="baseline", rotation=rot, rotation_mode="anchor")
    ax.axis("off")
    ax.set_title(title, fontsize=12, color="#333")


_layer_color = {}


def main():
    pdf, dxf, out = sys.argv[1], sys.argv[2], sys.argv[3]

    d = fitz.open(pdf)
    pix = d[0].get_pixmap(matrix=fitz.Matrix(3, 3))
    png_pdf = out.replace(".png", "_pdf.png")
    pix.save(png_pdf)
    d.close()

    segs, texts, msp = dxf_layers(dxf)
    doc = ezdxf.readfile(dxf)
    for l in doc.layers:
        _layer_color[l.dxf.name] = l.dxf.color

    fig, axes = plt.subplots(1, 2, figsize=(20, 8.5), facecolor="white")
    axes[0].imshow(Image.open(png_pdf))
    axes[0].axis("off")
    axes[0].set_title("原图 PDF（给的样子）", fontsize=12, color="#333")

    plot_panel(axes[1], segs, texts, "DXF 分层：尺寸=红 / 标注=青 / 轮廓=黑")
    handles = []
    for name in ("01_OUTLINE", "02_DETAIL", "03_FILL", "04_DIM", "05_NOTE"):
        if name in segs or any(t[5] == name for t in texts):
            handles.append(Line2D([0], [0], color=ACI.get(_layer_color.get(name, 7), "#333"),
                                  lw=2.4, label="%s · %s 层" % (NAMES[name], name)))
    if handles:
        # 图例放到画布下缘：原来压在图内左下角，正好盖住"技术要求"那一片，
        # 看上去像文字被画了两遍，实际是图例在捣乱
        axes[1].legend(handles=handles, loc="upper left", bbox_to_anchor=(0.0, -0.02),
                       fontsize=9, frameon=False, ncol=len(handles))
    fig.tight_layout()
    fig.savefig(out, dpi=150, facecolor="white")
    plt.close(fig)

    counts = {NAMES.get(k, k): len(v) for k, v in segs.items() if v}
    print("对比图：%s ｜图元：%s" % (out, counts))


if __name__ == "__main__":
    main()
