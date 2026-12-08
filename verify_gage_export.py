"""量具导出中文化验收。

背景：库里和接口里存的是 caliper / micrometer 这类稳定代码（切语言不影响数据），
中文只在前端翻译。导出给检验员看的报告属于展示层，历史上直接把代码写进单元格，
导致报告上出现 "caliper"。本脚本锁住导出侧的中文转换。

覆盖：9 个标准编码、历史英文标签、自定义量具（必须原样保留）、空值、xlsx 与 csv 两条导出路径。
不依赖服务：直接调 xlsx_export.build 与 server.csv_for_job。
"""
import io
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "mirror"))

from openpyxl import load_workbook

import server
import xlsx_export

PASS, FAIL = [], []


def check(name, got, want):
    if got == want:
        PASS.append(name)
    else:
        FAIL.append("%s: 期望 %r，实际 %r" % (name, want, got))


# --- 1. 标准编码 -------------------------------------------------------------
STANDARD = [
    ("caliper", "卡尺"),
    ("micrometer", "千分尺"),
    ("height_gage", "高度规"),
    ("pin_gage", "针规/塞规"),
    ("thread_gage", "螺纹规"),
    ("roughness_tester", "粗糙度仪"),
    ("cmm", "CMM/三坐标"),
    ("protractor", "万能角度尺"),
    ("visual", "目视/图纸确认"),
]
for code, cn in STANDARD:
    check("编码 %s" % code, xlsx_export.cn_gage(code), cn)

# --- 2. 历史数据里的英文标签 -------------------------------------------------
LEGACY = [
    ("Caliper", "卡尺"),
    ("Micrometer", "千分尺"),
    ("Height gage", "高度规"),
    ("Pin/plug gage", "针规/塞规"),
    ("Thread gage", "螺纹规"),
    ("Roughness tester", "粗糙度仪"),
    ("CMM", "CMM/三坐标"),
    ("Protractor", "万能角度尺"),
    ("Visual", "目视/图纸确认"),
]
for raw, cn in LEGACY:
    check("历史标签 %s" % raw, xlsx_export.cn_gage(raw), cn)

# --- 3. 自定义 / 空值必须原样保留 --------------------------------------------
check("自定义量具", xlsx_export.cn_gage("自定义塞规X1"), "自定义塞规X1")
check("未知代码", xlsx_export.cn_gage("laser_scanner"), "laser_scanner")
check("空值", xlsx_export.cn_gage(""), "")
check("None", xlsx_export.cn_gage(None), "")

# --- 4. xlsx 报告：量具列落到中文 --------------------------------------------
items = []
for i, (code, _) in enumerate(STANDARD, 1):
    items.append({"bubble_number": i, "text": "%d" % i, "nominal": str(i),
                  "upper": "", "lower": "", "gage": code})
items.append({"bubble_number": 10, "text": "Caliper 老数据", "nominal": "10",
              "upper": "", "lower": "", "gage": "Caliper"})
items.append({"bubble_number": 11, "text": "自定义", "nominal": "11",
              "upper": "", "lower": "", "gage": "自定义塞规X1"})
items.append({"bubble_number": 12, "text": "未设置", "nominal": "12",
              "upper": "", "lower": "", "gage": ""})

job = {"original_filename": "量具验收 DEMO-PART-A.pdf", "gdt_dimensions": items}
wb = load_workbook(io.BytesIO(xlsx_export.build(job, "size_report")))
ws = wb.active
GAGE_COL = 15  # 报告第 15 列为「工具 / Instrument」

want_xlsx = [cn for _, cn in STANDARD] + ["卡尺", "自定义塞规X1", None]
for idx, want in enumerate(want_xlsx):
    got = ws.cell(8 + idx, GAGE_COL).value
    check("xlsx 第 %d 行量具" % (idx + 1), got, want)

leaked = [ws.cell(8 + i, GAGE_COL).value for i in range(len(items))
          if ws.cell(8 + i, GAGE_COL).value in {c for c, _ in STANDARD}]
check("xlsx 无残留英文编码", leaked, [])

# --- 5. CSV：量具列落到中文 --------------------------------------------------
csv_job = {"gdt_dimensions": [
    {"bubble_number": 1, "page": 1, "text": "120.00", "nominal": "120", "upper": "",
     "lower": "", "category": "linear", "gage": "caliper", "review_status": "", "source": "ocr"},
    {"bubble_number": 2, "page": 1, "text": "Ø25", "nominal": "25", "upper": "",
     "lower": "", "category": "diameter", "gage": "micrometer", "review_status": "", "source": "ocr"},
]}
rows = server.csv_for_job(csv_job).splitlines()
check("CSV 表头含量具", rows[0].split(",")[7], "量具")
check("CSV 第 1 行量具", rows[1].split(",")[7], "卡尺")
check("CSV 第 2 行量具", rows[2].split(",")[7], "千分尺")

# --- 汇总 --------------------------------------------------------------------
total = len(PASS) + len(FAIL)
print("量具导出中文化：%d/%d 通过" % (len(PASS), total))
for f in FAIL:
    print("  ✗", f)
if FAIL:
    sys.exit(1)
print("  标准编码 %d · 历史标签 %d · 自定义保留 · xlsx · csv 全部正确" % (len(STANDARD), len(LEGACY)))
