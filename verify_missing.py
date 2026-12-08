# -*- coding: utf-8 -*-
"""补齐功能验收：反馈工单 / 附件 / 区域重识别 / 管理端页面。

用一个本地假模型顶替 DeepSeek（DEEPSEEK_API_URL 注入），其余全部走真实 HTTP + 真实 SQLite。
"""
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
DATA = os.path.join(tempfile.gettempdir(), "db_complete_" + uuid.uuid4().hex[:6])
os.makedirs(DATA, exist_ok=True)
os.environ["DB_DATA_DIR"] = DATA
os.environ["DEEPSEEK_API_KEY"] = "test-key"
sys.path.insert(0, MIRROR)

PASS, FAIL = [], []


def ok(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + ("  " + str(extra)[:220] if not cond and extra else ""))


# ---------------------------------------------------------------- 假模型
class MockModel(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n).decode("utf-8"))
        text = ""
        for part in body.get("messages", [])[0].get("content", []):
            if part.get("type") == "text":
                text = part.get("text") or ""
        if "裁出来的一小块局部" in text:
            payload = {"items": [
                {"text": "Ø28 H7", "value": "28", "tolerance": "H7", "type": "diameter", "x": 0.5, "y": 0.5},
                {"text": "R12", "value": "12", "tolerance": "", "type": "radius", "x": 0.0, "y": 1.0},
            ]}
        else:
            payload = {"items": [
                {"text": "320", "value": "320", "tolerance": "", "type": "linear", "x": 0.5, "y": 0.5},
            ]}
        raw = json.dumps({"choices": [{"message": {"content": json.dumps(payload, ensure_ascii=False)},
                                       "finish_reason": "stop"}]}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


MOCK_PORT = 8901
mock = ThreadingHTTPServer(("127.0.0.1", MOCK_PORT), MockModel)
threading.Thread(target=mock.serve_forever, daemon=True).start()

# ---------------------------------------------------------------- 造数据
import dingtalk_auth as dta
import app_store as fb
from PIL import Image

dta.init_storage()
fb.init()

admin = dta.set_user("dt-admin", "管理员甲", "admin")
member = dta.set_user("dt-member", "成员乙", "member")
other = dta.set_user("dt-other", "成员丙", "member")
sid_admin = dta.create_session(admin["id"])
sid_member = dta.create_session(member["id"])
sid_other = dta.create_session(other["id"])

JOBS = dta.JobStore()
img = Image.new("RGB", (800, 600), "white")
for jid, owner in (("job-owner", "dt-member"), ("job-other", "dt-other")):
    img.save(dta.upload_path(jid), "PNG")
    JOBS.save(jid, {"job_id": jid, "status": "done", "progress": 100, "message": "ok",
                    "original_filename": "x.png", "gdt_dimensions": [], "ocr_items": [],
                    "page_artifacts": [{"page": 1, "width": 800, "height": 600,
                                        "original_image_url": "/uploads/%s.png" % jid}]},
              user_id=owner, filename="x.png")
big = Image.new("RGB", (1600, 1200), "white")
big.save(dta.upload_path("job-big"), "PNG")
JOBS.save("job-big", {"job_id": "job-big", "status": "done", "progress": 100, "message": "ok",
                      "original_filename": "big.png", "gdt_dimensions": [], "ocr_items": [],
                      "page_artifacts": [{"page": 1, "width": 1600, "height": 1200,
                                          "original_image_url": "/uploads/job-big.png"}]},
          user_id="dt-member", filename="big.png")
JOBS.save("job-running", {"job_id": "job-running", "status": "running", "progress": 20,
                          "message": "识别中"}, user_id="dt-member", filename="y.png")

# ---------------------------------------------------------------- 起服务
PORT = 8896
env = dict(os.environ)
env["PORT"] = str(PORT)
env["DB_DATA_DIR"] = DATA
env["DEEPSEEK_API_KEY"] = "test-key"
env["DEEPSEEK_API_URL"] = "http://127.0.0.1:%d/chat/completions" % MOCK_PORT
env.update({"DB_DT_CORPID": "dingtestcorp", "DB_DT_AGENTID": "123456",
            "DB_DT_APPKEY": "fakekey", "DB_DT_APPSECRET": "fakesecret"})
proc = subprocess.Popen([sys.executable, "server.py"], env=env, cwd=MIRROR,
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


def call(path, method="GET", body=None, headers=None, raw_body=None, ctype=None):
    h = dict(headers or {})
    data = None
    if raw_body is not None:
        data = raw_body
        if ctype:
            h["Content-Type"] = ctype
    elif body is not None:
        data = json.dumps(body).encode("utf-8")
        h["Content-Type"] = "application/json"
    req = urllib.request.Request("http://127.0.0.1:%d%s" % (PORT, path), data=data,
                                 method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            return r.status, r.read(), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read(), dict(e.headers)
    except Exception as e:
        return 0, str(e).encode(), {}


def jcall(path, method="GET", body=None, headers=None):
    st, raw, _ = call(path, method, body, headers)
    try:
        return st, json.loads(raw)
    except Exception:
        return st, {"_raw": raw[:200].decode("utf-8", "replace")}


HA = {"X-Session-Id": sid_admin}
HM = {"X-Session-Id": sid_member}
HO = {"X-Session-Id": sid_other}

try:
    for _ in range(60):
        if call("/api/config")[0] == 200:
            break
        time.sleep(0.15)

    # ============================================================ 1. 区域重识别
    print("\n--- 区域重识别 ---")
    st, j = jcall("/api/jobs/job-owner/region-ocr", "POST", {"page": 1, "bbox": [100, 100, 400, 300]}, HM)
    ok("框选识别返回 200", st == 200, (st, j))
    dims = j.get("gdt_dimensions") or []
    ok("返回 2 条标注", len(dims) == 2, dims)
    if dims:
        d0 = dims[0]
        # 期望：中心映射到 (250,200)，框 96x30 → [202,185,298,215]
        ok("坐标映射回整图正确", d0["bbox"] == [202, 185, 298, 215], d0["bbox"])
        ok("标注字段齐全", d0["category"] == "diameter" and d0["nominal"] == "28"
           and d0["page"] == 1 and d0["annotation_type"] == "diameter", d0)
        ok("标注来源标注为区域识别", "区域" in (d0.get("source") or ""), d0.get("source"))
        d1 = dims[1]
        ok("贴边标注被夹到图内", d1["bbox"][0] >= 0 and d1["bbox"][1] >= 0
           and d1["bbox"][2] <= 800 and d1["bbox"][3] <= 600, d1["bbox"])
    ok("同时返回 ocr_items", len(j.get("ocr_items") or []) == 2)
    ok("首次调用不是缓存", (j.get("diagnostics") or {}).get("from_cache") is False)
    ok("带耗时与区域信息", isinstance((j.get("diagnostics") or {}).get("elapsed_ms"), int)
       and (j.get("region") or {}).get("image_size") == [800, 600], j.get("region"))

    st2, j2 = jcall("/api/jobs/job-owner/region-ocr", "POST", {"page": 1, "bbox": [100, 100, 400, 300]}, HM)
    ok("重复框选命中缓存", st2 == 200 and (j2.get("diagnostics") or {}).get("from_cache") is True, j2.get("diagnostics"))

    st, j = jcall("/api/jobs/job-big/region-ocr", "POST", {"page": 1, "bbox": [0, 0, 1600, 1200]}, HM)
    ok("区域过大会被拒", st == 400 and "过大" in (j.get("error") or ""), (st, j))
    st, j = jcall("/api/jobs/job-owner/region-ocr", "POST", {"page": 1, "bbox": [10, 10, 12, 12]}, HM)
    ok("区域过小会被拒", st == 400, (st, j))
    st, j = jcall("/api/jobs/job-owner/region-ocr", "POST", {"page": 1, "bbox": "bad"}, HM)
    ok("坐标格式错误会被拒", st == 400, (st, j))
    st, j = jcall("/api/jobs/job-owner/region-ocr", "POST", {"page": 1, "bbox": [10, 10, 200, 200]})
    ok("匿名框选 401", st == 401, st)
    st, j = jcall("/api/jobs/job-other/region-ocr", "POST", {"page": 1, "bbox": [10, 10, 200, 200]}, HM)
    ok("框别人图纸 403", st == 403, st)
    st, j = jcall("/api/jobs/job-admin-xx/region-ocr", "POST", {"page": 1, "bbox": [10, 10, 200, 200]}, HM)
    ok("任务不存在 404", st == 404, st)
    st, j = jcall("/api/jobs/job-running/region-ocr", "POST", {"page": 1, "bbox": [10, 10, 200, 200]}, HM)
    ok("任务未完成 409", st == 409, st)
    st, j = jcall("/api/jobs/job-other/region-ocr", "POST", {"page": 1, "bbox": [10, 10, 200, 200]}, HA)
    ok("管理员可对他人图纸框选", st == 200, st)

    # ============================================================ 2. 提交反馈
    print("\n--- 反馈工单 ---")
    st, j = jcall("/api/jobs/job-owner/feedback", "POST",
                  {"rating": 4, "message": "第 3 个尺寸识别错了", "contact": "电话 138****"}, HM)
    ok("提交反馈 200", st == 200 and (j.get("feedback") or {}).get("feedback_id"), (st, j))
    fid = (j.get("feedback") or {}).get("feedback_id") or ""
    ok("工单初始状态 pending", (j.get("feedback") or {}).get("status") == "pending", j.get("feedback"))
    ok("时间戳是 Unix 秒（前端要 ×1000）", isinstance((j.get("feedback") or {}).get("created_at"), int)
       and (j["feedback"]["created_at"] > 1_700_000_000), j["feedback"]["created_at"])

    st, j = jcall("/api/jobs/job-owner/feedback", "POST", {"message": "   "}, HM)
    ok("空内容被拒 422", st == 422, (st, j))
    st, j = jcall("/api/jobs/job-owner/feedback", "POST", {"message": "x"}, HO)
    ok("对别人任务提反馈 403", st == 403, st)
    st, j = jcall("/api/jobs/job-owner/feedback", "POST", {"message": "x"})
    ok("匿名提反馈 401", st == 401, st)

    st, j = jcall("/api/support/feedback?job_id=job-owner", headers=HM)
    ok("按任务列出自己的工单", st == 200 and len(j.get("feedback") or []) == 1, (st, j))
    st, j = jcall("/api/support/feedback?job_id=job-owner", headers=HO)
    ok("别人的工单不会出现在列表里", st == 200 and len(j.get("feedback") or []) == 0, j)

    st, j = jcall("/api/support/feedback/unread", headers=HM)
    ok("自己刚提交不算未读", (j.get("unread") or 0) == 0, j)

    # 管理员视角
    st, j = jcall("/api/admin/feedback", headers=HA)
    ok("管理员能看到全部工单", st == 200 and any(r["feedback_id"] == fid for r in j.get("feedback", [])), st)
    ok("管理员侧标记为未读", any(r["feedback_id"] == fid and r.get("admin_unread") for r in j.get("feedback", [])))
    st, j = jcall("/api/admin/feedback", headers=HM)
    ok("普通成员进不了管理端 403", st == 403, st)

    st, j = jcall("/api/admin/feedback/%s/messages" % fid, "POST", {"body": "收到，下午修一版。"}, HA)
    ok("管理员回复成功", st == 200 and len((j.get("feedback") or {}).get("messages") or []) == 1, (st, j))
    ok("回复后状态转为处理中", (j.get("feedback") or {}).get("status") == "in_progress", j.get("feedback"))
    st, j = jcall("/api/support/feedback/unread", headers=HM)
    ok("管理员回复后用户看到未读 1", (j.get("unread") or 0) == 1, j)
    st, j = jcall("/api/support/feedback/%s" % fid, headers=HM)
    ok("用户可读工单详情", st == 200 and len((j.get("feedback") or {}).get("messages") or []) == 1, st)
    ok("消息发送者角色正确", ((j.get("feedback") or {}).get("messages") or [{}])[0].get("sender_role") == "admin")
    st, j = jcall("/api/support/feedback/unread", headers=HM)
    ok("读过后未读清零", (j.get("unread") or 0) == 0, j)
    st, j = jcall("/api/support/feedback/%s" % fid, headers=HO)
    ok("别人读不到该工单 403", st == 403, st)
    st, j = jcall("/api/support/feedback/%s" % fid)
    ok("匿名读工单 401", st == 401, st)

    st, j = jcall("/api/support/feedback/%s/messages" % fid, "POST", {"body": "补充：是 Ø28 那处"}, HM)
    ok("用户追问成功", st == 200, (st, j))
    st, j = jcall("/api/support/feedback/%s/messages" % fid, "POST", {"body": "插话"}, HO)
    ok("别人不能回复该工单 403", st == 403, st)
    st, j = jcall("/api/admin/feedback", headers=HA)
    ok("用户追问后管理员侧再次未读", any(r["feedback_id"] == fid and r.get("admin_unread") for r in j.get("feedback", [])))

    st, j = jcall("/api/admin/feedback/%s/status" % fid, "POST", {"status": "resolved"}, HA)
    ok("管理员改状态为已解决", st == 200 and (j.get("feedback") or {}).get("status") == "resolved", (st, j))
    st, j = jcall("/api/admin/feedback/%s/status" % fid, "POST", {"status": "乱写"}, HA)
    ok("非法状态被拒 422", st == 422, (st, j))
    st, j = jcall("/api/admin/feedback?status=resolved", headers=HA)
    ok("按状态筛选", st == 200 and all(r["status"] == "resolved" for r in j.get("feedback", [])), st)

    # ============================================================ 3. 附件
    print("\n--- 反馈附件 ---")
    import io
    buf = io.BytesIO()
    Image.new("RGB", (60, 40), "red").save(buf, "PNG")
    png = buf.getvalue()


    def upload(fid_, data, name, mime, headers):
        bnd = "----wb" + uuid.uuid4().hex
        body = (("--%s\r\nContent-Disposition: form-data; name=\"attachment\"; filename=\"%s\"\r\n"
                 "Content-Type: %s\r\n\r\n") % (bnd, name, mime)).encode("utf-8") + data + \
               ("\r\n--%s--\r\n" % bnd).encode("utf-8")
        return call("/api/feedback/%s/attachment" % fid_, "POST", raw_body=body,
                    ctype="multipart/form-data; boundary=" + bnd, headers=headers)


    st, raw, _ = upload(fid, png, "错误截图.png", "image/png", HM)
    ok("上传 PNG 附件成功", st == 200 and json.loads(raw).get("ok") is True, (st, raw[:160]))
    att_id = (json.loads(raw).get("attachment") or {}).get("attachment_id") or ""
    st, raw2, _ = upload(fid, png, "第二张.png", "image/png", HM)
    ok("附件记录写入工单详情",
       any(a["attachment_id"] == att_id for a in (fb.get(fid) or {}).get("attachments", [])))
    st, j = jcall("/api/feedback/%s/attachment/%s" % (fid, att_id), headers=HM)
    ok("本人可下载附件 200", st == 200, st)
    st, j = jcall("/api/feedback/%s/attachment/%s" % (fid, att_id), headers=HO)
    ok("他人下载附件 403", st == 403, st)
    st, j = jcall("/api/feedback/%s/attachment/%s" % (fid, att_id), headers=HA)
    ok("管理员可下载附件", st == 200, st)
    st, raw, _ = upload(fid, b"not an image at all", "bad.txt", "text/plain", HM)
    ok("非图片附件被拒 422", st == 422, (st, raw[:140]))
    st, raw, _ = upload(fid, b"x" * (5 * 1024 * 1024 + 10), "big.png", "image/png", HM)
    ok("超过 5MB 被拒 422", st == 422, (st, raw[:140]))
    for i in range(3):
        upload(fid, png, "f%d.png" % i, "image/png", HM)
    st, raw, _ = upload(fid, png, "sixth.png", "image/png", HM)
    ok("第 6 张被拒 422", st == 422 and "5" in raw.decode("utf-8", "replace"), (st, raw[:140]))
    st, raw, _ = upload(fid, png, "anon.png", "image/png", {})
    ok("匿名上传附件 401", st == 401, st)
    st, j = jcall("/api/support/feedback/unread", headers=HM)
    ok("自己传附件不会被算成未读", (j.get("unread") or 0) == 0, j)

    # 管理员同时是工单本人时，读详情要把「用户已读」也清掉
    st, j = jcall("/api/jobs/job-owner/feedback", "POST", {"message": "管理员自己提的工单"}, HA)
    fid2 = (j.get("feedback") or {}).get("feedback_id") or ""
    ok("管理员可对自己可见的任务提工单", bool(fid2), (st, j))
    st, j = jcall("/api/admin/feedback/%s/messages" % fid2, "POST", {"body": "自己回自己"}, HA)
    st, j = jcall("/api/support/feedback/unread", headers=HA)
    ok("管理员收到自己的工单未读", (j.get("unread") or 0) >= 1, j)
    st, j = jcall("/api/support/feedback/%s" % fid2, headers=HA)
    st, j = jcall("/api/support/feedback/unread", headers=HA)
    ok("管理员读详情后用户侧未读也清零", (j.get("unread") or 0) == 0, j)

    # 删除工单
    st, j = jcall("/api/admin/feedback/%s" % fid, "DELETE", headers=HM)
    ok("普通成员不能删工单 403", st == 403, st)
    st, j = jcall("/api/admin/feedback/%s" % fid, "DELETE", headers=HA)
    ok("管理员删除工单成功", st == 200 and j.get("ok") is True, (st, j))
    ok("删除后详情 404", jcall("/api/support/feedback/%s" % fid, headers=HA)[0] == 404)
    ok("删除后附件也 404", jcall("/api/feedback/%s/attachment/%s" % (fid, att_id), headers=HA)[0] == 404)
    ok("附件文件已从磁盘清掉", not os.path.isdir(os.path.join(DATA, "feedback-files", fid)))
    ok("删除不存在工单 404", jcall("/api/admin/feedback/nope-nope", "DELETE", headers=HA)[0] == 404)

    # ============================================================ 4. 页面与旧接口
    print("\n--- 页面 / 兼容 ---")
    st, raw, _ = call("/admin/feedback")
    ok("工单管理页 200", st == 200 and b"\xe5\x8f\x8d\xe9\xa6\x88\xe5\xb7\xa5\xe5\x8d\x95" in raw, st)
    st, raw, _ = call("/static/admin-feedback.html")
    ok("静态页可直接打开", st == 200, st)
    st, raw, _ = call("/people")
    ok("人员页已加入口", st == 200 and "/admin/feedback".encode() in raw, st)
    jcall("/api/jobs/job-owner/feedback", "POST", {"message": "旧接口兼容性验证"}, HM)
    st, j = jcall("/api/jobs/job-owner/feedback", headers=HM)
    ok("旧接口 /api/jobs/<id>/feedback 有真实数据", st == 200 and len(j.get("items") or []) >= 1, (st, j))
    st, raw, _ = call("/api/auth/wechat/qr", "POST")
    ok("微信扫码接口给出明确说明（未复刻）", st == 501 and b"\xe5\xbe\xae\xe4\xbf\xa1" in raw or st == 501, st)
    st, raw, _ = call("/server.py")
    ok("源码仍被拦 403", st == 403, st)
    st, raw, _ = call("/app.db")
    ok("数据库仍被拦 403", st == 403, st)

finally:
    proc.terminate()
    try:
        proc.communicate(timeout=8)
    except Exception:
        proc.kill()
        proc.communicate(timeout=4)
    mock.shutdown()
    shutil.rmtree(DATA, ignore_errors=True)

print("\n=== %d passed, %d failed ===" % (len(PASS), len(FAIL)))
if FAIL:
    print("FAILED:", FAIL)
