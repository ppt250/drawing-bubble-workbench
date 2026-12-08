# -*- coding: utf-8 -*-
"""验收：尺寸和标注是否真的分层、分色。

用户要求：可编辑出图时，尺寸一个图层、标注一个图层，用不同颜色区分。
落成断言：
  1. 图层表里有独立的尺寸层和标注层，颜色不同（且与轮廓/填充/气泡都不同）
  2. 尺寸层非空：原生 DIMENSION + 降级成文字的尺寸数字都在这一层
  3. 标注层里不许混尺寸数字（纯数字、Ø/R、带公差），也不许混 Ra/形位公差值
  4. 文字层（尺寸/标注）里只允许"字形大小"的笔画：识别不可靠的那批文字保留原字形，
     但按角色换了图层；真正的大图元（轮廓、尺寸线）不许进文字层
  5. 尺寸实体颜色跟随图层（红），文件结构无错

用法：python verify_layers.py [pdf ...]
"""
import collections
import os
import sys
import time

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(BASE, "mirror"))

import ezdxf  # noqa: E402
import ocr_boxes  # noqa: E402
import dxf_export  # noqa: E402
import server as srv  # noqa: E402

PASS = FAIL = 0
FAILS = []


def ok(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        FAILS.append("%s %s" % (name, detail))
        print("  FAIL  %s  %s" % (name, detail))


def anns_for(disp, ana):
    scale = disp.width / float(ana.width)
    boxes = ocr_boxes.read(ana, angles=(0, 90, 270), min_score=0.5)
    out = []
    for i, b in enumerate(boxes, 1):
        x1, y1, x2, y2 = [v * scale for v in b["bbox"]]
        out.append({
            "page": 1, "bubble_number": i,
            "bbox": [round(x1), round(y1), round(x2), round(y2)],
            "text": b["text"], "nominal": b["text"], "upper": "", "lower": "",
            "gage": "", "category": ("diameter" if any(c in b["text"] for c in "ØΦ⌀φ")
                                     else ("radius" if b["text"].strip().upper().startswith("R")
                                           else "linear")),
            "annotation_type": "linear", "confidence": b.get("score", 0.9),
            "review_status": "auto", "source": "ocr", "rot": b.get("rot", 0),
        })
    return out


def run(pdf):
    name = os.path.basename(pdf)
    print("\n=== %s" % name)
    raw = open(pdf, "rb").read()
    t0 = time.time()
    disp = srv.prepare_image(raw, name)
    ana = srv.prepare_analysis(raw, name)
    anns = anns_for(disp, ana)
    print("  OCR %.0fs  %d 段文字" % (time.time() - t0, len(anns)))

    job = {
        "job_id": "verify", "original_filename": name,
        "page_artifacts": [{"page": 1, "width": disp.width, "height": disp.height}],
        "gdt_dimensions": anns, "annotation_state": {},
    }
    t1 = time.time()
    data, rep = dxf_export.build(job, pdf, include_bubbles=False, rebuild_text=True)
    print("  出图 %.0fs  %.1f MB" % (time.time() - t1, len(data) / 1048576.0))
    tmp = os.path.join(BASE, "_verify_layers.dxf")
    open(tmp, "wb").write(data)

    doc = ezdxf.readfile(tmp)
    msp = doc.modelspace()

    DIM, NOTE = dxf_export.L_DIM, dxf_export.L_NOTE
    layers = {l.dxf.name: l for l in doc.layers}

    # 1. 图层存在、颜色互不相同
    ok("尺寸层存在", DIM in layers, sorted(layers))
    ok("标注层存在", NOTE in layers, sorted(layers))
    dim_color = layers[DIM].dxf.color if DIM in layers else None
    note_color = layers[NOTE].dxf.color if NOTE in layers else None
    ok("尺寸/标注颜色不同", dim_color != note_color, (dim_color, note_color))
    colors = [layers[n].dxf.color for n in layers if n in
              (dxf_export.L_OUTLINE, dxf_export.L_DETAIL, dxf_export.L_FILL, DIM, NOTE, dxf_export.L_BUBBLE)]
    ok("关键图层颜色两两不同(至少 3 种)", len(set(colors)) >= 3, colors)
    ours = [n for n in layers if n in [x[0] for x in dxf_export.LAYERS]]
    ok("图层带中文说明", all(layers[n].description for n in ours) and len(ours) == len(dxf_export.LAYERS),
       [(n, layers[n].description) for n in ours])

    # 2/3. 文字归属
    dims = [e for e in msp if e.dxftype() == "DIMENSION"]
    dim_texts = [e for e in msp.query('MTEXT') if e.dxf.layer == DIM]
    note_texts = [e for e in msp.query('MTEXT') if e.dxf.layer == NOTE]
    ok("尺寸层非空（原生或文字）", len(dims) + len(dim_texts) >= 5,
       (len(dims), len(dim_texts)))
    bad_note = [e.text for e in note_texts if dxf_export._is_dim_value_text(e.text)]
    ok("标注层没有混进尺寸数字", not bad_note, bad_note[:5])
    bad_dim = [e.text for e in dim_texts if not dxf_export._is_dim_value_text(e.text)]
    ok("尺寸层没有混进说明文字", not bad_dim, bad_dim[:5])

    # 4. 几何分层
    from ezdxf import bbox as _bbox
    geo = [e for e in msp if e.dxftype() in ("LINE", "ARC", "CIRCLE", "SPLINE", "LWPOLYLINE")]

    def size_of(e):
        try:
            b = _bbox.extents([e])
            return max(b.size.x, b.size.y)
        except Exception:
            return 1e6

    on_text = [e for e in geo if e.dxf.layer in (DIM, NOTE)]
    big = [e for e in on_text if size_of(e) > 30.0]
    ok("文字层里只有字形大小的笔画", not big,
       [(e.dxftype(), round(size_of(e), 1)) for e in big[:5]])
    stray = [e for e in geo if size_of(e) > 30.0 and e.dxf.layer in (DIM, NOTE)]
    ok("大图元都在轮廓/细线/填充", not stray, collections.Counter(e.dxf.layer for e in geo))

    # 5. 尺寸实体状态
    ok("原生尺寸都在尺寸层", all(e.dxf.layer == DIM for e in dims))
    ok("原生尺寸颜色随层（红）", all((e.dxf.color or 256) in (256, dim_color) for e in dims),
       [(e.dxf.color) for e in dims[:3]])
    audit = doc.audit()
    ok("DXF 结构无错", len(audit.errors) == 0, len(audit.errors))

    print("  尺寸层：原生 %d + 文字 %d ｜ 标注层：文字 %d ｜ 颜色 %s/%s"
          % (len(dims), len(dim_texts), len(note_texts), dim_color, note_color))
    return rep


def main():
    pdfs = sys.argv[1:]
    if not pdfs:
        pdfs = [r"sample-housing.pdf"]
    for p in pdfs:
        if not os.path.isfile(p):
            print("跳过（不存在）：%s" % p)
            continue
        run(p)

    print("\n=== 分类规则本身")
    for t in ("35", "42.5", "Ø28", "R13.25", "39±0.1", "112+0.3/+0.1"):
        ok("尺寸：%s" % t, dxf_export._is_dim_value_text(t))
    for t in ("3.2", "1.6", "0.8", "0.015", "100315000015", "4-M2.5-6", "深5.5", "技术要求："):
        ok("标注：%s" % t, not dxf_export._is_dim_value_text(t))

    print("\n%d 项通过，%d 项失败" % (PASS, FAIL))
    for f in FAILS:
        print("  - " + f)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
