"""跑一次真实识别，检查气泡框是否贴合文字、编号是否按阅读顺序。

用法：python fresh_check.py <sid> [port]
"""
import json
import mimetypes
import os
import sys
import time
import urllib.request
import uuid

PORT = int(sys.argv[2]) if len(sys.argv) > 2 else 8911
SID = sys.argv[1]
BASE = "http://127.0.0.1:%d" % PORT
IMG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "real_drawing.png")


def post_file(path):
    boundary = "----wb" + uuid.uuid4().hex
    name = os.path.basename(path)
    ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
    body = []
    body.append(("--%s\r\n" % boundary).encode())
    body.append(('Content-Disposition: form-data; name="file"; filename="%s"\r\n' % name).encode())
    body.append(("Content-Type: %s\r\n\r\n" % ctype).encode())
    body.append(open(path, "rb").read())
    body.append(("\r\n--%s--\r\n" % boundary).encode())
    data = b"".join(body)
    req = urllib.request.Request(BASE + "/api/process", data=data, method="POST")
    req.add_header("Content-Type", "multipart/form-data; boundary=%s" % boundary)
    req.add_header("X-Session-Id", SID)
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read().decode())


def get(path):
    req = urllib.request.Request(BASE + path)
    req.add_header("X-Session-Id", SID)
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode())


t0 = time.time()
res = post_file(IMG)
jid = res["job_id"]
print("job", jid, flush=True)
last = ""
while time.time() - t0 < 600:
    time.sleep(3)
    j = get("/api/jobs/%s" % jid)
    p = "%s %s%% %s" % (j.get("status"), j.get("progress"), (j.get("progress_message") or j.get("message") or "")[:40])
    if p != last:
        print("%5.0fs %s" % (time.time() - t0, p), flush=True)
        last = p
    if j.get("status") in ("done", "failed", "error"):
        break

j = get("/api/jobs/%s" % jid)
print("status:", j.get("status"), "耗时 %.0fs" % (time.time() - t0))
st = (j.get("diagnostics") or {}).get("stats") or {}
print("stats:", json.dumps(st, ensure_ascii=False))
dims = j.get("gdt_dimensions") or []
print("标注数:", len(dims))
print("--- 前 15 条（编号 / 文本 / 框尺寸）---")
for d in dims[:15]:
    b = d["bbox"]
    print("%3d  %-18s %5.1f x %5.1f  (%d,%d)" % (
        d["bubble_number"], d["text"][:18], b[2] - b[0], b[3] - b[1], b[0], b[1]))
ws = sorted(round(d["bbox"][2] - d["bbox"][0]) for d in dims)
hs = sorted(round(d["bbox"][3] - d["bbox"][1]) for d in dims)
if ws:
    print("框宽 中位 %d / 最小 %d / 最大 %d" % (ws[len(ws) // 2], ws[0], ws[-1]))
    print("框高 中位 %d / 最小 %d / 最大 %d" % (hs[len(hs) // 2], hs[0], hs[-1]))
print("JOB_ID=" + jid)
