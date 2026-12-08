"""造一个大尺寸、多标注的假任务，用于复现「编辑后气泡散乱」。"""
import os
import sys

from PIL import Image, ImageDraw

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "mirror"))
import dingtalk_auth as dta  # noqa: E402

JOB_ID = "vt-giant-0002"
W, H = 1600, 1130

os.makedirs(dta.UPLOAD_DIR, exist_ok=True)
img = Image.new("RGB", (W, H), "white")
d = ImageDraw.Draw(img)
# 图框 + 5 个视图框，模拟真实图纸
d.rectangle([40, 30, W - 40, H - 60], outline="black", width=3)
views = [
    (90, 90, 720, 480),
    (760, 90, 1160, 400),
    (1200, 90, 1520, 380),
    (110, 540, 700, 950),
    (740, 540, 1150, 950),
]
for v in views:
    d.rectangle(v, outline="gray", width=2)
img.save(os.path.join(dta.UPLOAD_DIR, JOB_ID + ".png"))

# 每个视图里撒一批"尺寸文字"，位置全部落在视图框内
dims = []
n = 0
for vi, (x1, y1, x2, y2) in enumerate(views):
    cols, rows = 5, 4
    for r in range(rows):
        for c in range(cols):
            n += 1
            cx = x1 + (x2 - x1) * (c + 0.5) / cols
            cy = y1 + (y2 - y1) * (r + 0.5) / rows
            bw, bh = 46, 16
            dims.append({
                "page": 1,
                "bubble_number": n,
                "bbox": [round(cx - bw / 2), round(cy - bh / 2), round(cx + bw / 2), round(cy + bh / 2)],
                "text": "%d.5±0.1" % (20 + n),
                "nominal": "%d.5" % (20 + n),
                "upper": "+0.1",
                "lower": "-0.1",
                "gage": "",
                "category": "linear",
                "annotation_type": "linear",
                "confidence": 0.9,
                "review_status": "confirmed",
                "source": "synthetic",
            })

dims.insert(0, {
    "page": 1, "bubble_number": 0, "bbox": [0, 0, W, H], "text": "技术要求：未注公差按GB/T1804-m",
    "nominal": "技术要求", "upper": "", "lower": "", "gage": "", "category": "note",
    "annotation_type": "note", "confidence": 0.9, "review_status": "confirmed", "source": "synthetic",
})
for i, d0 in enumerate(dims, 1):
    d0["bubble_number"] = i

payload = {
    "job_id": JOB_ID,
    "status": "done",
    "progress": 100,
    "message": "合成任务，用于布局复现",
    "original_filename": "synthetic-big-drawing.pdf",
    "summary": {"pages": 1, "ocr_items": len(dims), "dimensions": len(dims),
                "tolerances": len(dims), "gdt_dimensions": len(dims), "gdt_candidates": 0},
    "excel_url": "/api/jobs/%s/excel" % JOB_ID,
    "page_artifacts": [{
        "page": 1,
        "original_image_url": "/uploads/%s.png" % JOB_ID,
        "ocr_image_url": "/uploads/%s.png" % JOB_ID,
        "width": W, "height": H, "preprocessed": False,
    }],
    "gdt_dimensions": dims,
    "gdt_candidates": [],
    "ocr_items": [{"page": 1, "text": d0["text"], "confidence": 0.9, "bbox": d0["bbox"]} for d0 in dims],
    "annotation_state": {},
    "diagnostics": {},
}

dta.init_storage()
owner = dta.identify("local-audit", "本地验证")
dta.JobStore().save(JOB_ID, payload, user_id=owner["dingtalk_userid"], filename=payload["original_filename"])
print("seeded", JOB_ID, "dims", len(dims), "owner", owner["dingtalk_userid"])
