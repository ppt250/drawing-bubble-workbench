"""验证报告导出里的量具是否已转成中文（走真实 HTTP 接口）。"""
import io
import os
import sys
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "mirror"))

import dingtalk_auth as dta
from openpyxl import load_workbook

B = "http://127.0.0.1:8908"
JID = "vt-gage-cn-01"
SID = sys.argv[1] if len(sys.argv) > 1 else "c756d0ea033e4b0d89b8ddb0909704abc99b88fb"

# 归属校验比的是 unionid，不是自增 id
row = dta.identify("gage-test", "量具导出验证")
store = dta.JobStore()
job = store.get(JID)
if job:
    store.save(JID, dict(job), user_id=row["dingtalk_userid"], filename=job.get("original_filename", ""))
    print("owner ->", row["dingtalk_userid"])


def fetch(path):
    req = urllib.request.Request(B + path, headers={"Cookie": "db_sid=" + SID})
    r = urllib.request.urlopen(req, timeout=30)
    return r.status, r.read(), dict(r.headers)


st, data, hd = fetch("/api/jobs/%s/excel?template=size_report" % JID)
print("HTTP", st, len(data), "bytes", hd.get("Content-Type"))
wb = load_workbook(io.BytesIO(data))
ws = wb.active
print("表头:", repr(ws["O7"].value))
bad = 0
for r in range(8, 8 + 12):
    no, text, gage = ws.cell(r, 1).value, ws.cell(r, 2).value, ws.cell(r, 15).value
    flag = ""
    if gage and any(ch.isascii() and ch.isalpha() for ch in str(gage)) and str(gage) not in ("CMM/三坐标",):
        flag = "  <-- 疑似未翻译"
        bad += 1
    print("  %-3s | %-12s | %s%s" % (no, text, gage, flag))
print("未翻译条数:", bad)
