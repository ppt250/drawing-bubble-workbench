# -*- coding: utf-8 -*-
"""把 PDF 出成可编辑 DXF（尺寸层 / 标注层分开）。

用法：python build_dxf.py <pdf> <out.dxf> [--plain]
  --plain  保真模式：保留原始字形轮廓，不重建文字（尺寸层会空）
"""
import os
import sys
import time

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(BASE, "mirror"))

import ocr_boxes  # noqa: E402
import dxf_export  # noqa: E402
import server as srv  # noqa: E402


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


def main():
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    pdf, out = sys.argv[1], sys.argv[2]
    rebuild = "--plain" not in sys.argv[3:]

    name = os.path.basename(pdf)
    raw = open(pdf, "rb").read()
    t0 = time.time()
    disp = srv.prepare_image(raw, name)
    ana = srv.prepare_analysis(raw, name)
    anns = anns_for(disp, ana)
    print("OCR %.0fs  %d 段文字" % (time.time() - t0, len(anns)))

    job = {
        "job_id": "build", "original_filename": name,
        "page_artifacts": [{"page": 1, "width": disp.width, "height": disp.height}],
        "gdt_dimensions": anns, "annotation_state": {},
    }
    t1 = time.time()
    data, rep = dxf_export.build(job, pdf, include_bubbles=False, rebuild_text=rebuild)
    open(out, "wb").write(data)
    print("写出 %s  %.1f MB  %.0fs" % (out, len(data) / 1048576.0, time.time() - t1))
    print("比例 %s（命中 %d）｜尺寸层 原生 %d + 文字 %d ｜标注层 %d ｜降级 %d"
          % (rep["scale_source"], rep["scale_matches"],
             rep["editable"]["native_dims"], rep["editable"]["dim_text"],
             rep["editable"]["note_text"], len(rep["downgraded"])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
