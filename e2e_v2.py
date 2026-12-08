# -*- coding: utf-8 -*-
"""端到端（真实 HTTP）：上传真实 PDF → 新流水线识别 → 落盘结果与叠加图。"""
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
import uuid

BASE = r"C:\Users\demo\WorkBuddy\2026-11-09-12-33-22\bubble-replica"
MIRROR = os.path.join(BASE, "mirror")
SANDBOX = os.path.join(BASE, "e2e-v2-data")
PORT = 8896
PDF = r"sample-drawing.pdf"

shutil.rmtree(SANDBOX, ignore_errors=True)
os.makedirs(SANDBOX, exist_ok=True)
os.environ["DB_DATA_DIR"] = SANDBOX
sys.path.insert(0, MIRROR)
import dingtalk_auth as dta  # noqa: E402

dta.init_storage()
row = dta.set_user("e2e-user", "E2E 测试", "admin")
sid = dta.create_session(row["id"])

env = dict(os.environ)
env["PORT"] = str(PORT)
env["DB_DATA_DIR"] = SANDBOX
env.pop("DEEPSEEK_API_URL", None)
proc = subprocess.Popen([sys.executable, "server.py"], env=env, cwd=MIRROR,
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
time.sleep(3)
try:
    data = open(PDF, "rb").read()
    boundary = "----e2e" + uuid.uuid4().hex
    body = (
        "--%s\r\nContent-Disposition: form-data; name=\"file\"; filename=\"DEMO-MAT-001  PART-A(2).pdf\"\r\n"
        "Content-Type: application/pdf\r\n\r\n" % boundary
    ).encode() + data + ("\r\n--%s--\r\n" % boundary).encode()
    req = urllib.request.Request(
        "http://127.0.0.1:%d/api/process" % PORT, data=body,
        headers={"Content-Type": "multipart/form-data; boundary=" + boundary,
                 "X-Session-Id": sid}, method="POST")
    t0 = time.time()
    jid = json.loads(urllib.request.urlopen(req, timeout=120).read().decode())["job_id"]
    print("job:", jid)
    last = None
    job = {}
    while True:
        time.sleep(3)
        g = urllib.request.Request("http://127.0.0.1:%d/api/jobs/%s" % (PORT, jid),
                                   headers={"X-Session-Id": sid})
        job = json.loads(urllib.request.urlopen(g, timeout=30).read().decode())
        if (job.get("status"), job.get("progress"), job.get("message")) != last:
            print("  %-8s %3s%% %s" % (job.get("status"), job.get("progress"), job.get("message")))
            last = (job.get("status"), job.get("progress"), job.get("message"))
        if job.get("status") in ("done", "failed"):
            break
        if time.time() - t0 > 900:
            print("TIMEOUT")
            break

    dims = job.get("gdt_dimensions") or []
    print("总耗时 %.1fs 状态=%s 条数=%d" % (time.time() - t0, job.get("status"), len(dims)))
    if job.get("status") == "failed":
        print("失败原因:", job.get("message"))
    else:
        json.dump(job, open(os.path.join(BASE, "e2e_job.json"), "w", encoding="utf-8"),
                  ensure_ascii=False, indent=1)
        diag = job.get("diagnostics") or {}
        print("诊断:", json.dumps({k: diag.get(k) for k in ("analysis_size", "display_size", "reres", "stats", "elapsed_ms")},
                                ensure_ascii=False))
        # 叠加图：用服务端存下来的显示图 + bbox
        from PIL import Image, ImageDraw
        img_path = os.path.join(SANDBOX, "uploads", jid + ".png")
        alt = os.path.join(dta.UPLOAD_DIR, jid + ".png")
        src = img_path if os.path.isfile(img_path) else alt
        im = Image.open(src).convert("RGB")
        d = ImageDraw.Draw(im)
        for dim in dims:
            x1, y1, x2, y2 = dim["bbox"]
            d.rectangle([x1, y1, x2, y2], outline=(0, 160, 0), width=1)
            d.text((x1, max(0, y1 - 9)), str(dim["bubble_number"]), fill=(200, 0, 0))
        out = os.path.join(BASE, "e2e_overlay.png")
        im.save(out)
        print("叠加图:", out, im.size)
        print("样例:", " | ".join(x["text"] for x in dims[:20]))
finally:
    proc.terminate()
    try:
        out = proc.communicate(timeout=8)[0]
    except Exception:
        out = ""
    if out:
        print("--- server log ---")
        print(out[-2500:])
