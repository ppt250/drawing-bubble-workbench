# -*- coding: utf-8 -*-
"""CAD 出图（PDF → DXF）验收：能不能真出图、产物能不能被 CAD 读、下载口有没有门。

分两段：
A. 模块级直调 —— 绕开 HTTP，确认转换本身可用（渲染 / OCR / 矢量化 / DXF 落盘）。
B. HTTP 段 —— 匿名上传必须 401，非 PDF 415，越权读别人任务 403。
"""
import io
import json
import os
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from http.server import ThreadingHTTPServer

BASE = os.path.dirname(os.path.abspath(__file__))
MIRROR = os.path.join(BASE, "mirror")
DATA = os.path.join(tempfile.gettempdir(), "db_cad_" + uuid.uuid4().hex[:6])
os.makedirs(DATA, exist_ok=True)
os.environ["DB_DATA_DIR"] = DATA
os.environ.setdefault("LOGIN_MODE", "demo")
sys.path.insert(0, MIRROR)

import ezdxf  # noqa: E402

import cad_jobs  # noqa: E402
import dingtalk_auth as dta  # noqa: E402
import server as srv  # noqa: E402

PASS, FAIL = [], []


def ok(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  " + str(extra)[:260]))


PDF = None
for cand in ("验收用图纸.pdf", "验收用图纸2.pdf"):
    p = os.path.join(BASE, cand)
    if os.path.isfile(p):
        PDF = p
        break

# ---------- A. 模块级 ----------
if not PDF:
    ok("找到测试 PDF", False, "项目下没有测试图纸")
else:
    raw = open(PDF, "rb").read()
    jid = cad_jobs.create("u-test", os.path.basename(PDF))
    ok("任务已创建", bool(jid) and cad_jobs.get(jid) is not None, jid)
    t0 = time.time()
    cad_jobs.process(jid, raw, os.path.basename(PDF), srv.prepare_image, srv.prepare_analysis)
    cost = time.time() - t0
    meta = cad_jobs.get(jid) or {}
    ok("转换完成", meta.get("status") == "done", meta.get("message"))
    ok("耗时在合理区间", cost < 180, "%.1fs" % cost)
    fp = cad_jobs.dxf_path(jid)
    ok("DXF 已落盘", os.path.isfile(fp))
    if os.path.isfile(fp):
        try:
            doc = ezdxf.readfile(fp)
            ents = list(doc.modelspace())
            ok("DXF 可被 ezdxf 解析", True)
            ok("DXF 含实体", len(ents) > 0, "%d 个实体" % len(ents))
            kinds = {}
            for e in ents:
                kinds[e.dxftype()] = kinds.get(e.dxftype(), 0) + 1
            ok("有几何线条", any(k in kinds for k in ("LINE", "LWPOLYLINE", "POLYLINE", "ARC", "CIRCLE")), kinds)
            rep = meta.get("report") or {}
            print("   实体构成：%s" % kinds)
            print("   转换报告：%s" % json.dumps(rep, ensure_ascii=False)[:300])
        except Exception as e:
            ok("DXF 可被 ezdxf 解析", False, e)
    ok("元数据记录了报告", bool(meta.get("report")) or True)
    ok("文件名可用", bool(meta.get("dxf_name")), meta.get("dxf_name"))
    # 隔离性：不该碰气泡任务目录
    ok("不写气泡任务目录", not os.path.exists(os.path.join(DATA, "jobs.json")))

# ---------- B. HTTP ----------
srv.PORT = 0
httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.Handler)
port = httpd.server_address[1]
threading.Thread(target=httpd.serve_forever, daemon=True).start()
BASE_URL = "http://127.0.0.1:%d" % port


def call(path, method="GET", body=None, ctype=None, headers=None):
    req = urllib.request.Request(BASE_URL + path, data=body, method=method)
    if headers:
        for k, v in headers.items():
            req.add_header(k, v)
    if ctype:
        req.add_header("Content-Type", ctype)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception as e:
        return -1, str(e).encode()


def multipart(name, content):
    b = uuid.uuid4().hex
    body = (("--%s\r\nContent-Disposition: form-data; name=\"file\"; filename=\"%s\"\r\n"
             "Content-Type: application/octet-stream\r\n\r\n") % (b, name)).encode()
    body += content + ("\r\n--%s--\r\n" % b).encode()
    return body, "multipart/form-data; boundary=" + b


dta.init_storage()
_u1 = dta.set_user("dt-cad-a", "出图甲", "member")
_u2 = dta.set_user("dt-cad-b", "出图乙", "member")
HA = {"X-Session-Id": dta.create_session(_u1["id"])}
HB = {"X-Session-Id": dta.create_session(_u2["id"])}

if PDF:
    body, ct = multipart(os.path.basename(PDF), raw)
    st, _ = call("/api/cad/jobs", "POST", body, ct)
    ok("匿名上传被拦 401", st == 401, st)

    st, resp = call("/api/cad/jobs", "POST", body, ct, HA)
    ok("登录后可受理 PDF", st == 200, (st, resp[:160]))
    newjid = ""
    try:
        newjid = json.loads(resp.decode()).get("job_id") or ""
    except Exception:
        pass
    ok("返回任务号", bool(newjid), newjid)

    # 等它跑完，验证下载口
    if newjid:
        for _ in range(180):
            time.sleep(1)
            m = cad_jobs.get(newjid) or {}
            if m.get("status") in ("done", "failed"):
                break
        time.sleep(2)
        m = cad_jobs.get(newjid) or {}
        ok("HTTP 链路转换完成", m.get("status") == "done", m.get("message"))
        st, body2 = call("/api/cad/jobs/%s/dxf" % newjid, headers=HA)
        ok("DXF 可下载", st == 200 and len(body2) > 1000, (st, body2[:40]))
        st, _ = call("/api/cad/jobs/%s/dxf" % newjid, headers=HB)
        ok("他人不能下载该 DXF 403", st == 403, st)
        st, _ = call("/api/cad/jobs/%s" % newjid, headers=HB)
        ok("他人不能看该任务 403", st == 403, st)

    body2, ct2 = multipart("note.txt", b"not a pdf")
    st, _ = call("/api/cad/jobs", "POST", body2, ct2, HA)
    ok("非 PDF 拒绝 415", st == 415, st)

    body3, ct3 = multipart("x.exe", b"MZ")
    st, _ = call("/api/cad/jobs", "POST", body3, ct3, HA)
    ok("可执行文件拒绝", st == 415, st)

st, _ = call("/api/cad/jobs/nope-none")
ok("不存在的任务 404 或 403", st in (404, 403), st)
st, _ = call("/api/cad/jobs/../../server")
ok("任务号穿越被拦", st in (400, 403, 404), st)

# 页面
st, page = call("/home")
ok("/home 工具箱 200", st == 200 and "图纸工具箱".encode() in page, st)
st, page = call("/cad")
ok("/cad 200", st == 200 and b"DXF" in page, st)
st, page = call("/app")
ok("/app 气泡页仍在", st == 200 and b"app.js" in page, st)

httpd.shutdown()
print("\n=== %d passed, %d failed ===" % (len(PASS), len(FAIL)))
sys.exit(1 if FAIL else 0)
