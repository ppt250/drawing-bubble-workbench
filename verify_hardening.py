# -*- coding: utf-8 -*-
"""安全加固验收：越权 / 穿越 / 图纸鉴权 / gzip / 安全头 / 体积上限 / PDF 接口。

自带服务与数据目录，不依赖本机正在跑的实例：
    python312 verify_hardening.py
"""
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid

BASE = os.path.dirname(os.path.abspath(__file__))
MIRROR = os.path.join(BASE, "mirror")
DATA = os.path.join(tempfile.gettempdir(), "db_hard_" + uuid.uuid4().hex[:6])
os.makedirs(DATA, exist_ok=True)

PASS, FAIL = [], []


def ok(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + ("  " + str(extra)[:200] if not cond and extra else ""))


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


PORT = free_port()
B = "http://127.0.0.1:%d" % PORT


def req(path, cookie=None, headers=None, method="GET", body=None):
    h = {"User-Agent": "audit/1.0"}
    if cookie:
        h["Cookie"] = "db_sid=" + cookie
    h.update(headers or {})
    r = urllib.request.Request(B + path, headers=h, method=method, data=body)
    try:
        resp = urllib.request.urlopen(r, timeout=30)
        return resp.status, resp.read(), dict(resp.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read(), dict(e.headers)


def main():
    env = dict(os.environ)
    env["DB_DATA_DIR"] = DATA
    env["PORT"] = str(PORT)
    env["DEEPSEEK_API_KEY"] = "test-key-not-used"
    proc = subprocess.Popen([sys.executable, "server.py"], cwd=MIRROR, env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(60):
            try:
                if req("/api/health")[0] == 200:
                    break
            except Exception:
                pass
            time.sleep(0.25)
        run(env)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except Exception:
            proc.kill()
        shutil.rmtree(DATA, ignore_errors=True)
    print("\n=== %d passed, %d failed ===" % (len(PASS), len(FAIL)))
    if FAIL:
        print("FAILED:", FAIL)
        return 1
    return 0


def run(env):
    # 造一个已登录用户 + 一个有归属的任务（含真实图片文件）
    sys.path.insert(0, MIRROR)
    os.environ["DB_DATA_DIR"] = DATA
    import server as srv  # noqa: E402  （同进程导入只为复用签名与建号逻辑）
    srv.dta.init_storage()
    u = srv.dta.identify("hard-audit", "加固验收")
    sid_owner = srv.dta.create_session(u["id"])
    u2 = srv.dta.identify("hard-other", "另一个人")
    sid_other = srv.dta.create_session(u2["id"])

    jid = "ds-hard-000001"
    up = os.path.join(srv.dta.UPLOAD_DIR, jid + ".png")
    os.makedirs(srv.dta.UPLOAD_DIR, exist_ok=True)
    with open(os.path.join(MIRROR, "static", "demo-drawing.png"), "rb") as fh:
        png = fh.read()
    with open(up, "wb") as fh:
        fh.write(png)
    with srv.JOBS_LOCK:
        srv.JOBS.save(jid, {
            "job_id": jid, "status": "done", "progress": 100, "message": "done",
            "original_filename": "加固验收.png",
            "page_artifacts": [{"page": 1,
                                "original_image_url": "/uploads/%s.png" % jid,
                                "ocr_image_url": "/uploads/%s.png" % jid,
                                "width": 1200, "height": 840}],
        }, user_id=u.get("dingtalk_userid") or "", filename="加固验收.png")

    token = srv.upload_sig(jid)

    # ---------------- 1. 任务列表越权
    ok("匿名 /api/jobs 不给全表", req("/api/jobs")[0] == 401)
    st, body, _ = req("/api/jobs", cookie=sid_owner)
    jobs = json.loads(body).get("jobs", []) if st == 200 else []
    ok("登录后只看到自己的任务", st == 200 and all(j["job_id"] == jid for j in jobs), jobs)

    # ---------------- 2. 任务详情归属
    ok("他人看我的任务 403", req("/api/jobs/" + jid, cookie=sid_other)[0] == 403)
    st, body, _ = req("/api/jobs/" + jid, cookie=sid_owner)
    art = (json.loads(body).get("page_artifacts") or [{}])[0] if st == 200 else {}
    ok("我的任务详情带签名票", str(art.get("original_image_url", "")).find("?t=") > 0, art)

    # ---------------- 3. 图纸鉴权矩阵
    ok("匿名无票取图 403", req("/uploads/%s.png" % jid)[0] == 403)
    ok("他人无票取图 403", req("/uploads/%s.png" % jid, cookie=sid_other)[0] == 403)
    ok("本人无票取图 200", req("/uploads/%s.png" % jid, cookie=sid_owner)[0] == 200)
    st, body, _ = req("/uploads/%s.png?t=%s" % (jid, token))
    ok("签名票取图 200 且内容一致", st == 200 and body == png, (st, len(body)))
    ok("错票 403", req("/uploads/%s.png?t=%s" % (jid, "0" * 24))[0] == 403)
    ok("票不能换任务用", req("/uploads/%s.png?t=%s" % ("ds-hard-other", token))[0] == 403)

    # ---------------- 4. 路径穿越 / 静态白名单
    for p in ("/static/../dingtalk.json", "/static/../server.py", "/static/../.env.local",
              "/static/../data/app.db", "/static/../data/", "/static/%2e%2e/dingtalk.json",
              "/static/app.js.orig-20261117", "/static/../index.html"):
        ok("穿越被拦 %s" % p, req(p)[0] in (403, 404), req(p)[0])
    ok("正常静态资源 200", req("/static/styles.css")[0] == 200)
    ok("首页 200", req("/app")[0] == 200)
    ok("人员页 200", req("/people")[0] == 200)

    # ---------------- 5. gzip
    st, body, h = req("/static/app.js?v=x", headers={"Accept-Encoding": "gzip"})
    raw = os.path.getsize(os.path.join(MIRROR, "static", "app.js"))
    ok("app.js 走 gzip", h.get("Content-Encoding") == "gzip" and len(body) < raw * 0.4,
       (h.get("Content-Encoding"), len(body), raw))

    # ---------------- 6. 安全响应头
    _, _, h = req("/app")
    ok("CSP 存在", bool(h.get("Content-Security-Policy")))
    ok("nosniff 存在", h.get("X-Content-Type-Options") == "nosniff")
    ok("Referrer-Policy 存在", bool(h.get("Referrer-Policy")))

    # ---------------- 7. 请求体上限
    st, body, _ = req("/api/process", method="POST",
                      headers={"Content-Type": "multipart/form-data; boundary=x",
                               "Content-Length": str(200 * 1024 * 1024)},
                      body=b"x" * 1024)
    ok("超大请求体 413", st == 413, st)

    # ---------------- 8. PDF 预览接口要登录
    ok("匿名 /api/pdf-previews 401", req("/api/pdf-previews", method="POST",
                                        headers={"Content-Type": "multipart/form-data; boundary=x"},
                                        body=b"")[0] == 401)

    # ---------------- 9. 识别配额（同日超限应 429）
    for i in range(srv.DAILY_JOB_LIMIT + 1):
        with srv.JOBS_LOCK:
            srv.JOBS.save("ds-quota-%03d" % i, {"job_id": "q", "status": "done"},
                          user_id=u.get("dingtalk_userid") or "", filename="q.png")
    mp = ('--x\r\nContent-Disposition: form-data; name="file"; filename="a.png"\r\n'
          'Content-Type: image/png\r\n\r\n' + "x" * 64 + "\r\n--x--\r\n").encode()
    st, body, _ = req("/api/process", cookie=sid_owner, method="POST",
                      headers={"Content-Type": "multipart/form-data; boundary=x"}, body=mp)
    ok("超过每日配额 429", st == 429, (st, body[:120]))


if __name__ == "__main__":
    sys.exit(main())
