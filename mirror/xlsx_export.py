# -*- coding: utf-8 -*-
"""按原站两套模板生成真实的 .xlsx。

原站导出的两份文件是带版式的 Excel：
  尺寸报告 → 工作表「尺寸检测报告」，17 列，含标题区 + 上/下极限值 + No.1~No.5 实测列
  标准版   → 工作表「检测数据」，11 列，含标题区 + 实测值/偏差/判定结果
共同版式：18pt 深蓝标题、11pt 加粗白字深蓝表头、虚线边框、冻结表头、固定列宽、隐藏间隔行。
"""
import io
import re
import time

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

NAVY = "1F4E78"
WHITE = "FFFFFF"
DASH_GRAY = "7F7F7F"

_DASH = Side(style="dashed", color=DASH_GRAY)
BOX = Border(left=_DASH, right=_DASH, top=_DASH, bottom=_DASH)

F_TITLE = Font(name="宋体", size=18, bold=True, color=NAVY)
F_LABEL = Font(name="宋体", size=11, bold=True)
F_VALUE = Font(name="宋体", size=11)
F_HEAD = Font(name="宋体", size=11, bold=True, color=WHITE)
FILL_HEAD = PatternFill("solid", fgColor=NAVY)

A_TITLE = Alignment(horizontal="center", vertical="center", wrap_text=True)
A_LABEL = Alignment(horizontal="left", vertical="center", wrap_text=True)
A_HEAD = Alignment(horizontal="center", vertical="center", wrap_text=True)
A_TEXT = Alignment(horizontal="left", vertical="center", wrap_text=True)
A_NUM = Alignment(horizontal="center", vertical="center", wrap_text=True)

CONTROLLED = "受控文件\nQD-QC-001"

REPORT_COLS = [
    ("气泡号\nBubble No.", 10.0),
    ("检验要求\nRequirement", 22.0),
    ("尺寸类型\nType", 15.0),
    ("名义值\nNominal", 12.0),
    ("上偏差\nUpper Dev.", 10.0),
    ("下偏差\nLower Dev.", 10.0),
    ("上极限值\nUpper Limit", 12.0),
    ("下极限值\nLower Limit", 12.0),
    ("单位\nUnit", 8.0),
    ("No.1", 10.0),
    ("No.2", 10.0),
    ("No.3", 10.0),
    ("No.4", 10.0),
    ("No.5", 10.0),
    ("工具\nInstrument", 15.0),
    ("判定\nJudgment", 12.0),
    ("备注\nRemark", 20.0),
]

STANDARD_COLS = [
    ("气泡号\nBubble No.", 10.0),
    ("检验要求\nRequirement", 22.0),
    ("尺寸类型\nType", 15.0),
    ("名义值\nNominal", 12.0),
    ("上偏差\nUpper Dev.", 10.0),
    ("下偏差\nLower Dev.", 10.0),
    ("单位\nUnit", 8.0),
    ("实测值\nMeasured", 12.0),
    ("偏差\nDev.", 10.0),
    ("判定结果\nJudgment", 12.0),
    ("备注\nRemark", 20.0),
]

GDT_MARKS = ("//", "⌖", "⌭", "⌯", "⌓", "⟂", "∥", "⊕", "⊘", "⌰", "◎", "⌒")


def _put(ws, coord, value="", font=F_VALUE, align=A_TEXT, fill=None):
    c = ws[coord]
    c.value = value
    c.font = font
    c.alignment = align
    c.border = BOX
    if fill is not None:
        c.fill = fill
    return c


def _to_float(v):
    s = str(v if v is not None else "").strip()
    for ch in ("Ø", "ø", "±", "+", " "):
        s = s.replace(ch, "")
    if not s:
        return None
    return float(s) if re.fullmatch(r"-?\d+(?:\.\d+)?", s) else None


def _num(v):
    """名义值统一三位小数（与原站一致）；非数值留空，原文已在「检验要求」列。"""
    s = str(v if v is not None else "").strip()
    # 只有原文没拆开时才会走到这里（如「176±0.1」），先把公差截掉再取数
    if "±" in s:
        s = s.split("±")[0]
    f = _to_float(s)
    return ("%.3f" % f) if f is not None else ""


def _sign(v):
    """偏差带符号：0.1 → +0.1；-0.05 保持原样。"""
    s = str(v or "").strip()
    if not s:
        return ""
    f = _to_float(s)
    if f is None:
        return s
    if f == 0:
        return "0"
    return "%+.3f" % f


def _tol(item):
    """偏差列：优先用已拆好的 upper/lower，缺了再从原文里解析 ±x、+a/-b、(-c)。"""
    upper = _sign(item.get("upper"))
    lower = _sign(item.get("lower"))
    if upper or lower:
        return upper, lower
    text = str(item.get("text") or "")
    m = re.search(r"±\s*([\d.]+)", text)
    if m:
        return _sign("+" + m.group(1)), _sign("-" + m.group(1))
    m = re.search(r"\+\s*([\d.]+)\s*/\s*[-−]?\s*([\d.]+)", text)
    if m:
        return _sign("+" + m.group(1)), _sign(m.group(2))
    m = re.search(r"\(\s*[-−]\s*([\d.]+)\s*\)", text)
    if m:
        return "", _sign("-" + m.group(1))
    m = re.search(r"[-−]\s*(0?\.\d+)\s*/\s*[-−]?\s*(0?\.\d+)", text)
    if m:
        return _sign("-" + m.group(1)), _sign("-" + m.group(2))
    return "", ""


def _limits(nominal, upper, lower):
    n, up, low = _to_float(nominal), _to_float(upper), _to_float(lower)
    if n is None:
        return "", ""
    return (("%.3f" % (n + up)) if up is not None else "",
            ("%.3f" % (n + low)) if low is not None else "")


# 量具编码 → 报告上的中文名。库和接口里存的是 caliper 这类稳定代码（改语言不影响数据），
# 中文只在展示层翻译；导出给检验员看的报告同样属于展示层，必须落到中文。
GAGE_BY_CODE = {
    "caliper": "卡尺",
    "micrometer": "千分尺",
    "height_gage": "高度规",
    "pin_gage": "针规/塞规",
    "thread_gage": "螺纹规",
    "roughness_tester": "粗糙度仪",
    "cmm": "CMM/三坐标",
    "protractor": "万能角度尺",
    "visual": "目视/图纸确认",
}
# 历史数据里存过前端的英文标签（切换成 English 界面时保存过的任务），一并认回来，
# 否则老任务导出还是一串英文。
GAGE_BY_LABEL = {
    "caliper": "卡尺",
    "vernier caliper": "卡尺",
    "micrometer": "千分尺",
    "outside micrometer": "千分尺",
    "height gage": "高度规",
    "height gauge": "高度规",
    "pin/plug gage": "针规/塞规",
    "pin gage": "针规/塞规",
    "plug gage": "针规/塞规",
    "thread gage": "螺纹规",
    "thread gauge": "螺纹规",
    "roughness tester": "粗糙度仪",
    "cmm": "CMM/三坐标",
    "cmm/三坐标": "CMM/三坐标",
    "protractor": "万能角度尺",
    "bevel protractor": "万能角度尺",
    "visual": "目视/图纸确认",
}

_GAGE_LOOKUP = {}
for _src in (GAGE_BY_CODE, GAGE_BY_LABEL):
    for _k, _cn in _src.items():
        _k = _k.strip().lower()
        _GAGE_LOOKUP[_k] = _cn
        _GAGE_LOOKUP[_k.replace("_", " ")] = _cn


def cn_gage(value):
    """量具代码转中文。认不出来的值原样返回，不吞自定义量具。"""
    v = _text(value)
    if not v:
        return ""
    return _GAGE_LOOKUP.get(v.lower(), v)


def cn_size_type(item):
    """linear/diameter/radius/angle → 原站的中文分类。

    以标注文本为准、模型给的类型只作兜底：像「6-M4 ↧6.5」模型常标成 diameter，
    但它其实是螺纹孔标注，直接当直径会让报告失真。
    """
    text = str(item.get("text") or "")
    cat = str(item.get("category") or item.get("annotation_type") or "").lower()
    up = text.upper()
    if any(m in text for m in GDT_MARKS):
        return "几何公差"
    if "Ø" in text or "⌀" in text:
        return "直径"
    if re.match(r"^R\s?\d", up):
        return "半径"
    if "°" in text or re.search(r"\d\s*DEG", up):
        return "角度"
    if re.match(r"^\d*\s*[-X×]\s*M\d", up) or re.search(r"M\d+(\.\d+)?\s*[-X×]", up) or "↧" in text or "深" in text:
        return "工程标注"
    if re.fullmatch(r"\d+(\.\d+)?", text.strip()):
        return "线性尺寸"
    if cat == "diameter":
        return "直径"
    if cat == "radius":
        return "半径"
    if cat == "angle":
        return "角度"
    if cat == "linear":
        return "线性尺寸"
    return "工程标注"


def _meta(job):
    meta = job.get("drawing_metadata")
    if not isinstance(meta, dict):
        meta = (job.get("annotation_state") or {}).get("drawing_metadata") or {}
    return meta if isinstance(meta, dict) else {}


def _text(v):
    return str(v or "").strip()


def _clean_stem(stem):
    """文件名是 `DEMO-MAT-001  PART-A(2).pdf` 这种：压缩空白、去掉重复的 (2)。"""
    s = re.sub(r"\s+", " ", _text(stem)).strip()
    return s


def _guess_meta(stem):
    """标题区没填时，从 `编号 名称` 里拆出图纸编号与零件名称。"""
    s = _clean_stem(stem)
    m = re.match(r"^([0-9][0-9.]{4,})\s+(.+)$", s)
    if m:
        name = re.sub(r"(\s*[（(]\s*\d+\s*[)）])+\s*$", "", m.group(2)).strip()
        return m.group(1), (name or m.group(2))
    return "", s


def _draw_rows(ws, cols, head_row, items):
    for i, (title, _) in enumerate(cols, 1):
        c = ws.cell(row=head_row, column=i, value=title)
        c.font = F_HEAD
        c.alignment = A_HEAD
        c.fill = FILL_HEAD
        c.border = BOX
    ws.row_dimensions[head_row].height = 45

    report = len(cols) > 11
    for idx, item in enumerate(items):
        r = head_row + 1 + idx
        nominal = _num(item.get("nominal") or item.get("text"))
        upper, lower = _tol(item)
        stype = cn_size_type(item)
        if report:
            hi, lo = _limits(nominal, upper, lower)
            vals = [item.get("bubble_number") or idx + 1, _text(item.get("text")), stype,
                    nominal, upper, lower, hi, lo, "mm",
                    "", "", "", "", "", cn_gage(item.get("gage")), "", ""]
        else:
            vals = [item.get("bubble_number") or idx + 1, _text(item.get("text")), stype,
                    nominal, upper, lower, "mm", "", "", "", ""]
        for i, v in enumerate(vals, 1):
            c = ws.cell(row=r, column=i, value=v)
            c.font = F_VALUE
            c.border = BOX
            c.alignment = A_TEXT if i == 2 else A_NUM


def _material(meta, job):
    """物料三字段：优先用图纸信息里手填/知识库回填的值，其次用任务上关联的物料快照。"""
    snap = job.get("material") or {}
    code = _text(meta.get("material_code")) or _text(snap.get("code"))
    name = _text(meta.get("material_name")) or _text(snap.get("name"))
    spec = _text(meta.get("material_spec")) or _text(snap.get("spec"))
    return code, name, spec


def build(job, template="size_report", inspector=""):
    """返回 .xlsx 二进制内容。template: size_report | standard"""
    report = template != "standard"
    cols = REPORT_COLS if report else STANDARD_COLS
    head_row = 7 if report else 6
    meta = _meta(job)
    mat_code, mat_name, mat_spec = _material(meta, job)
    items = job.get("gdt_dimensions") or []
    stem = _clean_stem(_text(job.get("original_filename")).rsplit(".", 1)[0])
    guess_no, guess_name = _guess_meta(stem)

    wb = Workbook()
    ws = wb.active
    ws.title = "尺寸检测报告" if report else "检测数据"
    for i, (_, width) in enumerate(cols, 1):
        ws.column_dimensions[get_column_letter(i)].width = width

    if report:
        for rng in ("A1:D1", "E1:M1", "N1:Q1",
                    "A2:B2", "C2:E2", "F2:G2", "H2:O2",
                    "A3:B3", "C3:E3", "F3:G3", "H3:O3",
                    "A4:B4", "C4:E4", "F4:G4", "H4:O4",
                    "A5:B5", "C5:E5", "F5:G5", "H5:L5", "M5:N5", "O5:Q5"):
            ws.merge_cells(rng)
        _put(ws, "E1", "尺寸检测报告\n(Dimensional Inspection Report)", F_TITLE, A_TITLE)
        _put(ws, "N1", CONTROLLED, F_TITLE, A_TITLE)
        labels = {
            "A2": "零件名称\nPart Name:", "F2": "图纸编号\nDrawing No.:", "P2": "版本\nRev:",
            "A3": "物料材质\nMaterial:", "F3": "订单编号\nOrder No.:", "P3": "检验日期\nDate:",
            "A4": "检验员\nInspector:", "F4": "审核员\nAuditor:", "P4": "审核结果\nJudgment:",
            "A5": "物料号\nMaterial No.:", "F5": "物料名\nMaterial Name:", "M5": "规格\nSpec:",
        }
        values = {
            "C2": _text(meta.get("part_name")) or guess_name,
            "H2": _text(meta.get("drawing_number")) or guess_no,
            "Q2": _text(meta.get("revision")),
            "C3": _text(meta.get("material")),
            "H3": _text(meta.get("document_number")),
            "Q3": _text(meta.get("inspection_date")) or time.strftime("%Y-%m-%d"),
            "C4": _text(inspector),
            "H4": "",
            "Q4": "",
            "C5": mat_code,
            "H5": mat_name,
            "O5": mat_spec,
        }
        ws.row_dimensions[1].height = 80
        for r in (2, 3, 4):
            ws.row_dimensions[r].height = 55
        ws.row_dimensions[5].height = 55
        ws.row_dimensions[6].height = 10
        freeze = "A8"
    else:
        for rng in ("A1:D1", "E1:G1", "H1:K1", "A2:B2", "C2:E2", "F2:G2", "H2:I2",
                    "A3:B3", "C3:E3", "F3:G3", "H3:K3", "A4:B4", "C4:K4"):
            ws.merge_cells(rng)
        _put(ws, "E1", "尺寸检测表 (标准型)\n(Dimensional Inspection Sheet)", F_TITLE, A_TITLE)
        _put(ws, "H1", CONTROLLED, F_TITLE, A_TITLE)
        labels = {
            "A2": "图纸编号\nDrawing No.:", "F2": "零件名称\nPart Name:", "J2": "版本\nRev:",
            "A3": "物料号\nMaterial No.:", "F3": "物料名\nMaterial Name:",
            "A4": "规格\nSpec:",
        }
        values = {
            "C2": _text(meta.get("drawing_number")) or guess_no,
            "H2": _text(meta.get("part_name")) or guess_name,
            "K2": _text(meta.get("revision")),
            "C3": mat_code,
            "H3": mat_name,
            "C4": mat_spec,
        }
        ws.row_dimensions[1].height = 80
        ws.row_dimensions[2].height = 55
        ws.row_dimensions[3].height = 55
        ws.row_dimensions[4].height = 45
        ws.row_dimensions[5].height = 10
        freeze = "A7"

    for coord, label in labels.items():
        _put(ws, coord, label, F_LABEL, A_LABEL)
    for coord, value in values.items():
        _put(ws, coord, value, F_VALUE, A_TEXT)

    _draw_rows(ws, cols, head_row, items)

    ws.freeze_panes = freeze
    ws.print_title_rows = "%d:%d" % (head_row, head_row)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def filename(job, template="size_report"):
    stem = _clean_stem(_text(job.get("original_filename")).rsplit(".", 1)[0]) or _text(job.get("job_id"))
    stem = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", stem).strip()[:80] or "drawing"
    variant = "尺寸报告" if template != "standard" else "标准版"
    return "%s_%s_%s.xlsx" % (stem, variant, time.strftime("%Y%m%d"))
