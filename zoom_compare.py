# -*- coding: utf-8 -*-
"""按同一块毫米窗口，把原 PDF 和 DXF 并排放大对比。

用法：python zoom_compare.py <pdf> <dxf> <out.png> <x0> <y0> <x1> <y1>
      坐标是"从纸面左上角量起的毫米"。两幅图用同一个窗口，能直接比字高、比位置，
      比整页对比图靠谱得多（整页缩下来一两毫米的字根本看不清）。
"""
import sys

import ezdxf
import fitz
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from PIL import Image

plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False

import render_layers as R

K = 25.4 / 72.0        # pt → mm（DXF 里的坐标已经是毫米）


def flip(segs, texts, page_mm_h):
    """DXF 的 y 轴朝上，翻成"纸面从上往下"，才好和 PDF 图用同一个窗口对齐。"""
    fs = {}
    for layer, ss in segs.items():
        fs[layer] = [[(a[0], page_mm_h - a[1]), (b[0], page_mm_h - b[1])] for a, b in ss]
    ft = [(x, page_mm_h - y, t, h, -rot, layer) for (x, y, t, h, rot, layer) in texts]
    return fs, ft


def main():
    pdf, dxf, out = sys.argv[1:4]
    x0, y0, x1, y1 = [float(v) for v in sys.argv[4:8]]

    doc = fitz.open(pdf)
    page = doc[0]
    page_mm_h = float(page.rect.height) * K
    zoom = 8
    pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom))
    png = out.replace(".png", "_p.png")
    pix.save(png)
    pw_mm = pix.width / zoom * K        # 像素 → pt → mm
    ph_mm = pix.height / zoom * K
    doc.close()

    segs, texts, _msp = R.dxf_layers(dxf)
    d = ezdxf.readfile(dxf)
    for l in d.layers:
        R._layer_color[l.dxf.name] = l.dxf.color
    fsegs, ftexts = flip(segs, texts, page_mm_h)

    fig = plt.figure(figsize=(15, 7.2), facecolor="white")
    # 两边各占一半、上下留白固定：tight_layout 碰上 equal aspect 会算不出来，
    # 直接把位置钉死，免得两个面板互相压住
    ax0 = fig.add_axes([0.02, 0.04, 0.47, 0.88])
    ax1 = fig.add_axes([0.51, 0.04, 0.47, 0.88])
    axes = [ax0, ax1]
    axes[0].imshow(Image.open(png), extent=(0, pw_mm, ph_mm, 0))
    axes[0].axis("off")
    axes[0].set_xlim(x0, x1)
    axes[0].set_ylim(y1, y0)

    R.plot_panel(axes[1], fsegs, ftexts, "DXF 重建（尺寸=红 / 标注=青 / 轮廓=黑）",
                 xlim=(x0, x1), ylim=(y1, y0))
    axes[0].set_title("原图 PDF", fontsize=11, color="#333")
    axes[1].set_title("DXF 重建", fontsize=11, color="#333")
    fig.savefig(out, dpi=150, facecolor="white")
    plt.close(fig)
    xs = [p[0] for s in fsegs.values() for seg in s for p in seg]
    print("DXF x %.1f~%.1f  y %.1f~%.1f mm" % (min(xs), max(xs),
          min(p[1] for s in fsegs.values() for seg in s for p in seg),
          max(p[1] for s in fsegs.values() for seg in s for p in seg)))
    print("放大对比：%s ｜窗口 %.1f,%.1f - %.1f,%.1f mm ｜纸面 %.1fx%.1f mm"
          % (out, x0, y0, x1, y1, pw_mm, ph_mm))


if __name__ == "__main__":
    main()
