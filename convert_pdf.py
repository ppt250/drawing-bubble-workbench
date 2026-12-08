# -*- coding: utf-8 -*-
"""把一张 PDF 走系统同一条链路转成 DXF，产物直接写到指定路径。

用法：python convert_pdf.py <输入.pdf> <输出.dxf>
"""
import json
import os
import sys
import time

BASE = os.path.dirname(os.path.abspath(__file__))
MIRROR = os.path.join(BASE, "mirror")
sys.path.insert(0, MIRROR)

import ocr_boxes  # noqa: E402
import dxf_export  # noqa: E402
import server as srv  # noqa: E402

src = sys.argv[1]
dst = sys.argv[2]

raw = open(src, "rb").read()
name = os.path.basename(src)

t0 = time.time()
display = srv.prepare_image(raw, name)
analysis = srv.prepare_analysis(raw, name)
scale = display.width / float(analysis.width)
print("渲染 %.1fs  display=%s analysis=%s scale=%.4f" % (time.time() - t0, display.size, analysis.size, scale))

t1 = time.time()
if not ocr_boxes.available():
    raise SystemExit("本机没有 OCR 引擎")
boxes = ocr_boxes.read(analysis, angles=(0, 90, 270), min_score=0.5)
print("OCR %.1fs  识别 %d 段文字" % (time.time() - t1, len(boxes)))

anns = []
for i, b in enumerate(boxes, 1):
    x1, y1, x2, y2 = [v * scale for v in b["bbox"]]
    text = b["text"]
    cat = "diameter" if any(c in text for c in ("Ø", "Φ", "⌀", "φ")) else ("radius" if text.strip().upper().startswith("R") else "linear")
    anns.append({
        "page": 1, "bubble_number": i,
        "bbox": [round(x1), round(y1), round(x2), round(y2)],
        "text": text, "nominal": text, "upper": "", "lower": "",
        "gage": "", "category": cat, "annotation_type": "linear",
        "confidence": b.get("score", 0.9), "review_status": "auto", "source": "ocr",
        "rot": b.get("rot", 0),
    })

job = {
    "job_id": "local-convert",
    "original_filename": name,
    "page_artifacts": [{"page": 1, "width": display.width, "height": display.height}],
    "gdt_dimensions": anns,
    "annotation_state": {},
}

t2 = time.time()
data, report = dxf_export.build(job, src, include_bubbles=False,
                                rebuild_text=(os.environ.get("DXF_FAITHFUL") != "1"))
print("矢量重建 %.1fs  产出 %.1f KB" % (time.time() - t2, len(data) / 1024.0))
with open(dst, "wb") as fh:
    fh.write(data)

print("\n--- 报告 ---")
print(json.dumps(report, ensure_ascii=False, indent=2)[:2500])
print("\n输出：%s" % dst)
