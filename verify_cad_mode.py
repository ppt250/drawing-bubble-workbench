# -*- coding: utf-8 -*-
"""验收：出图模式的开关真的生效（?editable=0/1 走两条不同的出图路径）。

只看两件事：
  1. 两种模式的产物不一样，且各自符合自己的定义（可编辑版有 MTEXT/DIMENSION，保真版没有重建文字）
  2. 任务元数据里记下了这次用的模式，下载口取到的就是那份文件
"""
import io
import json
import os
import sys
import tempfile
import threading
import time
import urllib.request
import uuid
from http.server import ThreadingHTTPServer

BASE = os.path.dirname(os.path.abspath(__file__))
MIRROR = os.path.join(BASE, "mirror")
DATA = os.path.join(tempfile.gettempdir(), "db_mode_" + uuid.uuid4().hex[:6])
os.makedirs(DATA, exist_ok=True)
os.environ["DB_DATA_DIR"] = DATA
os.environ.setdefault("LOGIN_MODE", "demo")
sys.path.insert(0, MIRROR)

import ezdxf  # noqa: E402

import dingtalk_auth as dta  # noqa: E402
import app_store as fb  # noqa: E402
import server as srv  # noqa: E402

PASS, FAIL = [], []


def ok(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  " + str(extra)[:300]))


PDF = None
for cand in ("验收用图纸.pdf", "验收用图纸2.pdf"):
    p = os.path.join(BASE, cand)
    if os.path.isfile(p):
        PDF = p
        break
if not PDF:
    print("没有测试图纸，退出")
    sys.exit(1)

dta.init_storage()
fb.init()
user = dta.set_user("dt-mode", "模式甲", "member")
SID = dta.create_session(user["id"])
HDRS = {"X-Session-Id": SID}

srv.PORT = 0
httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.Handler)
PORT = httpd.server_address[1]
threading.Thread(target=httpd.serve_forever, daemon=True).start()
time.sleep(0.4)
BASEURL = "http://127.0.0.1:%d" % PORT


def post_upload(editable):
    body = open(PDF, "rb").read()
    b = uuid.uuid4().hex
    payload = (("--%s\r\nContent-Disposition: form-data; name=\"file\"; filename=\"%s\"\r\n"
                "Content-Type: application/pdf\r\n\r\n") % (b, os.path.basename(PDF))).encode()
    payload += body + ("\r\n--%s--\r\n" % b).encode()
    req = urllib.request.Request(BASEURL + "/api/cad/jobs?editable=" + editable,
                                 data=payload, headers=dict(HDRS, **{
                                     "Content-Type": "multipart/form-data; boundary=" + b}))
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode()).get("job_id")


def wait_done(jid, limit=240):
    t0 = time.time()
    while time.time() - t0 < limit:
        req = urllib.request.Request(BASEURL + "/api/cad/jobs/" + jid, headers=HDRS)
        with urllib.request.urlopen(req, timeout=30) as r:
            job = json.loads(r.read().decode())
        if job.get("status") in ("done", "failed"):
            return job
        time.sleep(1.5)
    return job


def fetch_dxf(jid):
    req = urllib.request.Request(BASEURL + "/api/cad/jobs/" + jid + "/dxf", headers=HDRS)
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def kinds(data):
    doc = ezdxf.read(io.StringIO(data.decode("utf-8", "ignore")))
    out = {}
    for e in doc.modelspace():
        out[e.dxftype()] = out.get(e.dxftype(), 0) + 1
    return out


jobs = {}
for mode in ("1", "0"):
    jid = post_upload(mode)
    ok("上传受理（editable=%s）" % mode, bool(jid), jid)
    job = wait_done(jid)
    ok("出图完成（editable=%s）" % mode, job.get("status") == "done", job.get("message"))
    ok("模式记进任务元数据（editable=%s）" % mode, bool(job.get("editable")) == (mode == "1"),
       job.get("editable"))
    jobs[mode] = (jid, job, fetch_dxf(jid))

k_edit = kinds(jobs["1"][2])
k_faith = kinds(jobs["0"][2])
print("  可编辑版实体:", k_edit)
print("  保真版实体:", k_faith)

ok("可编辑版有 MTEXT", k_edit.get("MTEXT", 0) >= 1, k_edit.get("MTEXT"))
ok("保真版没有重建文字", k_faith.get("MTEXT", 0) == 0, k_faith.get("MTEXT"))
ok("可编辑版尺寸不少于保真版",
   k_edit.get("DIMENSION", 0) >= k_faith.get("DIMENSION", 0),
   (k_edit.get("DIMENSION"), k_faith.get("DIMENSION")))
ok("保真版不建尺寸", k_faith.get("DIMENSION", 0) == 0, k_faith.get("DIMENSION"))
ok("两版几何规模相当（弧/圆不因模式变化）",
   abs(k_edit.get("ARC", 0) - k_faith.get("ARC", 0)) <= 5 and
   abs(k_edit.get("CIRCLE", 0) - k_faith.get("CIRCLE", 0)) <= 5,
   (k_edit.get("ARC"), k_faith.get("ARC"), k_edit.get("CIRCLE"), k_faith.get("CIRCLE")))
ok("两版文件不同", jobs["1"][2] != jobs["0"][2])

print("\n%d 项通过，%d 项失败" % (len(PASS), len(FAIL)))
sys.exit(0 if not FAIL else 1)
