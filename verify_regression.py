# -*- coding: utf-8 -*-
"""回归：确认补齐功能没有破坏原有链路（页面、识别、任务、权限、静态安全）。"""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MIRROR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mirror")
DATA = os.path.join(tempfile.gettempdir(), "db_regr_" + uuid.uuid4().hex[:6])
os.makedirs(DATA, exist_ok=True)
os.environ["DB_DATA_DIR"] = DATA
sys.path.insert(0, MIRROR)
PASS, FAIL = [], []


def ok(n, c, x=""):
    (PASS if c else FAIL).append(n)
    print(("PASS " if c else "FAIL ") + n + ("  " + str(x)[:200] if not c and x else ""))


class Mock(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(n)
        payload = {"items": [{"text": "320", "value": "320", "tolerance": "", "type": "linear",
                              "x": 0.5, "y": 0.5}]}
        raw = json.dumps({"choices": [{"message": {"content": json.dumps(payload)},
                                       "finish_reason": "stop"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


mp = ThreadingHTTPServer(("127.0.0.1", 8902), Mock)
threading.Thread(target=mp.serve_forever, daemon=True).start()

import dingtalk_auth as dta
import app_store as fb
from PIL import Image

dta.init_storage()
fb.init()
admin = dta.set_user("dt-admin", "管理员甲", "admin")
member = dta.set_user("dt-member", "成员乙", "member")
sid_admin = dta.create_session(admin["id"])
sid_member = dta.create_session(member["id"])
HA = {"X-Session-Id": sid_admin}
HM = {"X-Session-Id": sid_member}

PORT = 8895
env = dict(os.environ)
env.update({"PORT": str(PORT), "DB_DATA_DIR": DATA, "DEEPSEEK_API_KEY": "test-key",
            "DEEPSEEK_API_URL": "http://127.0.0.1:8902/chat/completions",
            "DB_DT_CORPID": "dingtestcorp", "DB_DT_AGENTID": "123456",
            "DB_DT_APPKEY": "fakekey", "DB_DT_APPSECRET": "fakesecret"})
proc = subprocess.Popen([sys.executable, "server.py"], env=env, cwd=MIRROR,
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


def call(path, method="GET", body=None, headers=None, raw=None, ctype=None):
    h = dict(headers or {})
    data = None
    if raw is not None:
        data = raw
        if ctype:
            h["Content-Type"] = ctype
    elif body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    req = urllib.request.Request("http://127.0.0.1:%d%s" % (PORT, path), data=data,
                                 method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception as e:
        return 0, str(e).encode()


def jc(path, method="GET", body=None, headers=None):
    s, b = call(path, method, body, headers)
    try:
        return s, json.loads(b)
    except Exception:
        return s, {}


try:
    for _ in range(60):
        if call("/api/config")[0] == 200:
            break
        time.sleep(0.15)

    # 页面
    for p in ["/", "/app", "/app/", "/app.", "/index.html", "/people"]:
        ok("页面可访问 " + p, call(p)[0] == 200, call(p)[0])
    # 反馈后台是管理员页：壳子也不该给匿名用户（否则等于告诉对方这儿有个后台）
    ok("/admin/feedback 匿名 403", call("/admin/feedback")[0] == 403, call("/admin/feedback")[0])
    ok("/admin/feedback 管理员 200", call("/admin/feedback", headers=HA)[0] == 200,
       call("/admin/feedback", headers=HA)[0])
    ok("/appq 之类不再被当工作台", call("/apple")[0] == 403, call("/apple")[0])
    ok("/app.db 不再被 SPA 吞掉", call("/app.db")[0] == 403, call("/app.db")[0])

    # 静态安全
    for p in ["/server.py", "/dingtalk.json", "/dingtalk_auth.py", "/app_store.py",
              "/.env.local", "/uploads/../server.py"]:
        ok("敏感文件被拦 " + p, call(p)[0] == 403, call(p)[0])
    ok("静态资源正常", call("/static/app.js")[0] == 200)
    ok("登录层脚本正常", call("/static/dingtalk-auth.js")[0] == 200)

    # 未登录门
    ok("匿名 /api/auth/me 401", call("/api/auth/me")[0] == 401)
    ok("匿名人员表 403", call("/api/admin/users")[0] == 403)
    ok("匿名上传 401", call("/api/process", "POST", raw=b"--x", ctype="multipart/form-data; boundary=x")[0] == 401)

    # 完整识别链路（用真实图纸局部：纯白图里没有尺寸标注，识别为空是正确行为）
    sample = os.path.join(os.path.dirname(os.path.abspath(__file__)), "verify_sample.png")
    with open(sample, "rb") as fh:
        png = fh.read()
    src_w, src_h = Image.open(sample).size
    bnd = "----rg" + uuid.uuid4().hex
    body = (("--%s\r\nContent-Disposition: form-data; name=\"file\"; filename=\"sample.png\"\r\n"
             "Content-Type: image/png\r\n\r\n") % bnd).encode() + png + ("\r\n--%s--\r\n" % bnd).encode()
    st, raw = call("/api/process", "POST", raw=body,
                   ctype="multipart/form-data; boundary=" + bnd, headers=HM)
    ok("上传识别 200", st == 200, (st, raw[:150]))
    jid = json.loads(raw).get("job_id") if st == 200 else ""
    job = {}
    for _ in range(120):
        time.sleep(1.0)
        s, job = jc("/api/jobs/%s" % jid, headers=HM)
        if job.get("status") in ("done", "failed"):
            break
    ok("识别完成", job.get("status") == "done", job.get("message"))
    ok("得到 1 条标注", len(job.get("gdt_dimensions") or []) >= 1, job.get("gdt_dimensions"))
    ok("页码与图尺寸就绪", (job.get("page_artifacts") or [{}])[0].get("width") == src_w)
    st, raw = call("/api/jobs/%s/excel" % jid, headers=HM)
    ok("Excel 可导出", st == 200 and raw[:2] == b"PK", (st, raw[:20]))
    st, _ = call("/api/jobs/%s" % jid, headers=HA)
    ok("管理员可看他人任务", st == 200, st)
    st, _ = call("/api/jobs/%s" % jid)
    ok("匿名看任务 401 或 403", st in (401, 403), st)
    st, j = jc("/api/jobs", headers=HM)
    ok("任务列表按人返回", st == 200 and len(j.get("jobs") or []) == 1, j)

    # 对该任务框选
    st, j = jc("/api/jobs/%s/region-ocr" % jid, "POST", {"page": 1, "bbox": [50, 50, 250, 200]}, HM)
    ok("对新任务框选可用", st == 200 and len(j.get("gdt_dimensions") or []) >= 1, (st, j))

    # 标注保存
    st, raw = call("/api/jobs/%s/annotations" % jid, "PUT",
                   {"gdt_dimensions": [{"page": 1, "text": "改过的", "bbox": [1, 2, 3, 4]}]}, HM)
    ok("标注保存 200", st == 200, st)
    s, job2 = jc("/api/jobs/%s" % jid, headers=HM)
    ok("标注已写入任务", (job2.get("gdt_dimensions") or [{}])[0].get("text") == "改过的")

    # 示例图纸
    ok("示例图纸可取", call("/api/sample-drawing")[0] == 200)
    # 密钥/人员
    st, j = jc("/api/admin/secret", headers=HA)
    ok("密钥状态接口可用", st == 200 and j.get("configured") is True, (st, j))
    st, j = jc("/api/admin/users", headers=HA)
    ok("人员表可读", st == 200 and len(j.get("users") or []) >= 2, st)
    # 配置
    st, cfg = jc("/api/config")
    ok("config 为钉钉模式", cfg.get("auth", {}).get("mode") == "dingtalk", cfg.get("auth"))
    # 数据目录绝对路径属于内网巡检信息，只对登录用户给
    ok("config 匿名不泄漏存储信息",
       "storage" not in cfg and "materials" not in cfg, list(cfg))
    st, cfg_admin = jc("/api/config", headers=HA)
    ok("config 持久化标记", cfg_admin.get("storage", {}).get("persistent") is True,
       cfg_admin.get("storage"))

finally:
    proc.terminate()
    try:
        proc.communicate(timeout=8)
    except Exception:
        proc.kill()
        proc.communicate(timeout=4)
    mp.shutdown()
    shutil.rmtree(DATA, ignore_errors=True)

print("\n=== %d passed, %d failed ===" % (len(PASS), len(FAIL)))
if FAIL:
    print("FAILED:", FAIL)
