# -*- coding: utf-8 -*-
"""物料知识库 + 历史图纸库关联 的接口验收（真实 HTTP）。"""
import json
import os
import subprocess
import sys
import time
import urllib.request
import uuid

BASE = r"C:\Users\demo\WorkBuddy\2026-11-09-12-33-22\bubble-replica"
DATA = os.path.join(BASE, "e2e-data")
MIRROR = os.path.join(BASE, "mirror")
PORT = 8907
sys.path.insert(0, MIRROR)
os.environ["DB_DATA_DIR"] = DATA

import dingtalk_auth as dta  # noqa: E402

dta.init_storage()
row = dta.set_user("verify-user", "验收员", "admin")
sid = dta.create_session(row["id"])

env = dict(os.environ)
env["PORT"] = str(PORT)
env["DB_DATA_DIR"] = DATA
proc = subprocess.Popen([sys.executable, "server.py"], env=env, cwd=MIRROR,
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
time.sleep(4)
P, F = [], []


def ok(name, cond, extra=""):
    (P if cond else F).append(name)
    print(("PASS " if cond else "FAIL ") + name, "" if cond else extra)


def call(path, method="GET", payload=None, headers=None):
    data = None
    hdrs = {"X-Session-Id": sid}
    if payload is not None:
        data = json.dumps(payload).encode()
        hdrs["Content-Type"] = "application/json"
    hdrs.update(headers or {})
    req = urllib.request.Request("http://127.0.0.1:%d%s" % (PORT, path),
                                data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode() or "{}")
        except Exception:
            return e.code, {}


try:
    st, cfg = call("/api/config")
    mat = cfg.get("materials") or {}
    initial_total = mat.get("total", 0)
    ok("config 带物料统计", st == 200 and initial_total > 0, (st, mat))
    ok("物料总数非空", initial_total > 0, initial_total)

    st, d = call("/api/materials/search?q=" + urllib.parse.quote("DEMO PART A") + "&limit=5")
    items = d.get("items") or []
    ok("分词搜索命中", st == 200 and len(items) >= 2, (st, d))
    ok("搜到上壳左成品/毛坯", any("上壳" in (i.get("name") or "") for i in items), items[:2])

    st, d = call("/api/materials/search?q=DEMO-CODE-001")
    ok("按物料编码精确查", st == 200 and (d.get("items") or [{}])[0].get("code") == "DEMO-CODE-001", d)

    st, d = call("/api/materials/suggest?filename=" + urllib.parse.quote("DEMO-MAT-001  PART-A(2).pdf"))
    ok("按图纸名推荐物料", st == 200 and len(d.get("items") or []) >= 1, (st, d.get("terms")))
    first = (d.get("items") or [{}])[0]
    ok("推荐首位是上壳左", "上壳左" in (first.get("spec") or ""), first)

    # 先把已有任务的物料关联清掉，保证「未关联」断言可重复
    store = dta.JobStore()
    for meta in store.list(limit=100):
        job0 = store.get(meta["job_id"]) or {}
        if job0.get("material"):
            job0.pop("material", None)
            store.save(meta["job_id"], job0)

    # 找一个已有任务；没有就造两条，保证验收可重复
    st, d = call("/api/jobs?limit=5")
    jobs = d.get("jobs") or []
    if not jobs:
        store = dta.JobStore()
        for idx, fn in enumerate(["DEMO-MAT-001  PART-A(2).pdf", "DEMO-BOX.pdf"]):
            jid0 = "vt-material-%02d" % idx
            store.save(jid0, {
                "job_id": jid0, "status": "done", "progress": 100,
                "message": "验收任务", "original_filename": fn,
                "summary": {"dimensions": 3},
                "gdt_dimensions": [{"page": 1, "text": "176±0.1", "bbox": [10, 10, 60, 30]},
                                   {"page": 1, "text": "Ø18", "bbox": [10, 40, 50, 60]},
                                   {"page": 1, "text": "3.2", "bbox": [10, 70, 40, 90]}],
                "page_artifacts": [{"page": 1, "width": 1600, "height": 1131}],
                "gdt_candidates": [], "ocr_items": [], "annotation_state": {}, "diagnostics": {},
            }, user_id="verify-user", filename=fn)
        st, d = call("/api/jobs?limit=5")
        jobs = d.get("jobs") or []
    ok("任务列表可读", st == 200 and len(jobs) > 0, st)
    if not jobs:
        raise SystemExit("没有可测试的任务")
    jid = jobs[0]["job_id"]
    ok("列表未关联时 material 为空", jobs[0].get("material") in (None, {}), jobs[0].get("material"))
    ok("列表带 dimensions 字段", "dimensions" in jobs[0], list(jobs[0].keys()))

    st, d = call("/api/jobs/%s/material" % jid, "PUT", {"code": "DEMO-CODE-001"})
    ok("关联物料 200", st == 200 and (d.get("material") or {}).get("code") == "DEMO-CODE-001", (st, d))
    ok("关联返回物料名与规格",
       (d.get("material") or {}).get("name") and (d.get("material") or {}).get("spec"), d.get("material"))

    st, d = call("/api/jobs?limit=5")
    row0 = next((j for j in (d.get("jobs") or []) if j["job_id"] == jid), {})
    ok("列表回显已关联物料", (row0.get("material") or {}).get("code") == "DEMO-CODE-001", row0.get("material"))

    st, d = call("/api/jobs/%s" % jid)
    ok("任务详情带物料", (d.get("material") or {}).get("code") == "DEMO-CODE-001", (st, d.get("material")))

    st, d = call("/api/jobs/%s/material" % jid, "PUT", {"code": "999999999999"})
    ok("不存在的物料编码 404", st == 404, (st, d))

    st, d = call("/api/jobs/%s/material" % jid, "PUT", {"code": ""})
    ok("取消关联", st == 200 and d.get("material") is None, (st, d))
    st, d = call("/api/jobs?limit=5")
    row0 = next((j for j in (d.get("jobs") or []) if j["job_id"] == jid), {})
    ok("取消后列表为空", row0.get("material") is None, row0.get("material"))

    # ------------------------------------------------ 物料三字段 → Excel
    # 让任务处于可写状态，再把三字段写进图纸信息（等同面板里的手工填写）
    store = dta.JobStore()
    job0 = store.get(jid) or {}
    job0["status"] = "done"
    job0["progress"] = 100
    job0["gdt_dimensions"] = [
        {"page": 1, "text": "176±0.1", "bbox": [10, 10, 60, 30], "bubble_number": 1},
        {"page": 1, "text": "Ø18", "bbox": [10, 40, 50, 60], "bubble_number": 2},
    ]
    store.save(jid, job0)
    st, _ = call("/api/jobs/%s/annotations" % jid, "PUT", {
        "gdt_dimensions": job0["gdt_dimensions"],
        "drawing_metadata": {
            "material_code": "DEMO-CODE-001",
            "material_name": "上壳 左_成品",
            "material_spec": "DEMO-PART-A-SPEC",
            "drawing_number": "DEMO-MAT-001",
            "part_name": "DEMO-PART-A",
        },
    })
    ok("图纸信息可写回", st == 200, st)

    st, det = call("/api/jobs/%s" % jid)
    saved_meta = (det.get("annotation_state") or {}).get("drawing_metadata") or {}
    ok("物料三字段已持久化",
       saved_meta.get("material_code") == "DEMO-CODE-001" and saved_meta.get("material_spec"), saved_meta)

    import io as _io
    from openpyxl import load_workbook

    def fetch_xlsx(template):
        req = urllib.request.Request(
            "http://127.0.0.1:%d/api/jobs/%s/excel?template=%s" % (PORT, jid, template),
            headers={"X-Session-Id": sid})
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.read()

    for tpl in ("size_report", "standard"):
        blob = fetch_xlsx(tpl)
        ok("%s 是真 xlsx" % tpl, blob[:2] == b"PK", blob[:8])
        wb = load_workbook(_io.BytesIO(blob))
        ws = wb.active
        cells = [str(c.value or "") for row in ws.iter_rows() for c in row]
        ok("%s 导出含物料号" % tpl, "DEMO-CODE-001" in cells)
        ok("%s 导出含物料名" % tpl, "上壳 左_成品" in cells)
        ok("%s 导出含规格" % tpl, any("PANTONE 427C" in c for c in cells))
        ok("%s 名义值未被 ± 粘错" % tpl, "176.000" in cells and "1760.100" not in cells)
        # 表头行要跟着下移，否则物料行吃掉数据表头
        head = [str(c.value or "") for c in ws[7 if tpl == "size_report" else 6]]
        ok("%s 表头行位置正确" % tpl, any("气泡号" in h for h in head), head[:3])

    # 未登录访问物料库
    req = urllib.request.Request("http://127.0.0.1:%d/api/materials/search?q=a" % PORT)
    try:
        urllib.request.urlopen(req, timeout=20)
        anon = 200
    except urllib.error.HTTPError as e:
        anon = e.code
    ok("匿名查物料 401", anon == 401, anon)

    # 物料 CSV 不能被当静态文件下载
    req = urllib.request.Request("http://127.0.0.1:%d/data/materials.csv" % PORT,
                                 headers={"X-Session-Id": sid})
    try:
        urllib.request.urlopen(req, timeout=20)
        raw_status = 200
    except urllib.error.HTTPError as e:
        raw_status = e.code
    ok("物料 CSV 不可直接下载", raw_status == 403, raw_status)

    # 导入接口（管理员）
    csv_path = os.path.join(MIRROR, "data", "materials.csv")
    with open(csv_path, "rb") as fh:
        blob = fh.read()
    bnd = "----vm" + uuid.uuid4().hex
    body = (("--%s\r\nContent-Disposition: form-data; name=\"file\"; filename=\"m.csv\"\r\n"
             "Content-Type: text/csv\r\n\r\n") % bnd).encode() + blob + ("\r\n--%s--\r\n" % bnd).encode()
    req = urllib.request.Request("http://127.0.0.1:%d/api/materials/import" % PORT, data=body,
                                 headers={"X-Session-Id": sid,
                                          "Content-Type": "multipart/form-data; boundary=" + bnd},
                                 method="POST")
    with urllib.request.urlopen(req, timeout=120) as r:
        imp = json.loads(r.read().decode())
    ok("重复导入不产生新增", imp.get("added") == 0 and imp.get("updated") == initial_total, imp)
finally:
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except Exception:
        proc.kill()

print("\n=== %d passed, %d failed ===" % (len(P), len(F)))
if F:
    print("FAILED:", F)
