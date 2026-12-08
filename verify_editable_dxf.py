# -*- coding: utf-8 -*-
"""验收：出图是否真的"可编辑"。

四条要求逐条落成断言：
  1. 尺寸数字是 DIMENSION 实体、文本为 <>（实测值），不是打字打上去的 → 拖夹点会重算
  2. 有公差的尺寸，公差写进了 DIMENSION 的样式替代（属性面板可改）
  3. 说明文字是 MTEXT（双击可改），且方向与原文一致
  4. 认不准的地方绝不硬编：实测值与图上数字不符的尺寸必须被丢弃、退回文字

用法：python verify_editable_dxf.py [pdf ...]
"""
import math
import os
import sys
import time

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(BASE, "mirror"))

import ezdxf  # noqa: E402
import ocr_boxes  # noqa: E402
import dxf_export  # noqa: E402
import server as srv  # noqa: E402

PASS = FAIL = 0
FAILS = []


def ok(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        FAILS.append("%s %s" % (name, detail))
        print("  FAIL  %s  %s" % (name, detail))


def anns_for(pdf, disp, ana):
    scale = disp.width / float(ana.width)
    boxes = ocr_boxes.read(ana, angles=(0, 90, 270), min_score=0.5)
    out = []
    for i, b in enumerate(boxes, 1):
        x1, y1, x2, y2 = [v * scale for v in b["bbox"]]
        out.append({
            "page": 1, "bubble_number": i,
            "bbox": [round(x1), round(y1), round(x2), round(y2)],
            "text": b["text"], "nominal": b["text"], "upper": "", "lower": "",
            "gage": "", "category": ("diameter" if any(c in b["text"] for c in "ØΦ⌀φ")
                                     else ("radius" if b["text"].strip().upper().startswith("R")
                                           else "linear")),
            "annotation_type": "linear", "confidence": b.get("score", 0.9),
            "review_status": "auto", "source": "ocr", "rot": b.get("rot", 0),
        })
    return out


def run(pdf):
    name = os.path.basename(pdf)
    print("\n=== %s" % name)
    raw = open(pdf, "rb").read()
    t0 = time.time()
    disp = srv.prepare_image(raw, name)
    ana = srv.prepare_analysis(raw, name)
    anns = anns_for(pdf, disp, ana)
    print("  OCR %.0fs  %d 段文字" % (time.time() - t0, len(anns)))

    job = {
        "job_id": "verify", "original_filename": name,
        "page_artifacts": [{"page": 1, "width": disp.width, "height": disp.height}],
        "gdt_dimensions": anns, "annotation_state": {},
    }

    t1 = time.time()
    data, rep = dxf_export.build(job, pdf, include_bubbles=False, rebuild_text=True)
    print("  出图 %.0fs  %.1f MB" % (time.time() - t1, len(data) / 1048576.0))
    open(os.path.join(BASE, "_verify_edit.dxf"), "wb").write(data)

    doc = ezdxf.readfile(os.path.join(BASE, "_verify_edit.dxf"))
    msp = doc.modelspace()
    dims = [e for e in msp if e.dxftype() == "DIMENSION"]
    mts = [e for e in msp if e.dxftype() == "MTEXT"]
    lines = [e for e in msp if e.dxftype() == "LINE"]
    circles = [e for e in msp if e.dxftype() == "CIRCLE"]

    # 1. 尺寸 = 原生 DIMENSION，文本 <>:: 数值由标注点实测
    # 有些图纸的标注值是对图形的"手工改字"，实测永远对不上——那就一个都不建，
    # 但必须说明是主动降级（每条都有理由），而不是悄悄丢了。
    ok("有原生尺寸（或全部主动降级且给出理由）",
       len(dims) >= 1 or (bool(rep["downgraded"]) and all(d.get("reason") for d in rep["downgraded"])),
       (len(dims), len(rep["downgraded"])))
    ok("尺寸文本为 <>", all((e.dxf.text or "") in ("<>", "")for e in dims),
       [e.dxf.text for e in dims[:5]])
    ok("尺寸读数 > 0", all(e.get_measurement() > 0 for e in dims))
    ok("尺寸在专用图层", all(e.dxf.layer == dxf_export.L_DIM for e in dims),
       sorted({e.dxf.layer for e in dims}))
    # 读数与图上数字一致（这就是"实测"的含义）
    bad = []
    for item, e in zip(rep["dimensions"], dims):
        nom = float(item["nominal"])
        if abs(e.get_measurement() - nom) > max(0.01 * nom, 0.1):
            bad.append((item["text"], round(e.get_measurement(), 2)))
    ok("读数与图上数字一致", not bad, bad[:4])

    # 2. 公差进属性：带 ± 的尺寸必须有 DIMTOL=1 与上下偏差
    def xdata_overrides(dim):
        try:
            tags = dim.get_xdata("ACAD")
        except Exception:
            return {}
        out, key = {}, None
        for tag in tags:
            if tag[0] == 1070 and key is not None:
                out[key] = tag[1]
                key = None
            elif tag[0] == 1070:
                out[tag[1]] = None
            elif tag[0] == 1040 and len(out) and list(out)[-1] is not None:
                pass
            if tag[0] == 1002:
                continue
        # 上面的简化解析不够稳，用线性扫描重做一遍：1070 是变量号，1070/1040 跟着是值
        out = {}
        tags = list(tags)
        i = 0
        while i < len(tags):
            code, val = tags[i]
            if code == 1070 and i + 1 < len(tags):
                nxt_code, nxt_val = tags[i + 1]
                if nxt_code == 1040:
                    out[val] = nxt_val
                    i += 2
                    continue
                if nxt_code == 1070:
                    out[val] = nxt_val
                    i += 2
                    continue
            i += 1
        return out

    tol_dims = 0
    tol_bad = []
    for item, e in zip(rep["dimensions"], dims):
        text = str(item.get("text") or "")
        if "±" in text:
            tol_dims += 1
            ov = xdata_overrides(e)
            # 71=DIMTOL 47=DIMTP 48=DIMTM
            if ov.get(71) != 1 or 47 not in ov or 48 not in ov:
                tol_bad.append((text, ov))
    ok("公差写进属性（本次有公差尺寸 %d 个）" % tol_dims, not tol_bad, tol_bad[:2])
    if tol_dims == 0:
        print("  note  这张图没有带公差的尺寸建成了原生标注，跳过该项")

    # 3. 说明文字 = MTEXT，方向只允许 0/90/270，且字高合理
    ok("有可编辑 MTEXT", len(mts) >= 20, len(mts))
    ok("MTEXT 非空", all(e.text.strip() for e in mts))
    ok("MTEXT 方向合法", all(round(e.dxf.rotation) in (0, 90, 270) for e in mts),
       sorted({round(e.dxf.rotation) for e in mts}))
    ok("MTEXT 字高在 1~8mm", all(1.0 <= e.dxf.char_height <= 8.0 for e in mts),
       (min(e.dxf.char_height for e in mts), max(e.dxf.char_height for e in mts)))
    ok("MTEXT 落在图幅内", all(-5 <= e.dxf.insert.x <= 600 and -5 <= e.dxf.insert.y <= 430 for e in mts))

    # 4. 不硬编：被丢弃的尺寸必须有理由，且退回文字
    ok("降级尺寸都带理由", all(d.get("reason") for d in rep["downgraded"]),
       [d for d in rep["downgraded"] if not d.get("reason")][:2])
    ok("降级尺寸退回了文字", len(rep["notes"]) >= len(rep["dimensions"]))
    ok("报告给出可编辑统计", set(rep["editable"]) >= {"native_dims", "mtext", "kept_glyph"})
    ok("几何是原生实体", len(lines) > 1000 and len(circles) >= 1, (len(lines), len(circles)))

    # 5. 文件本身要干净
    audit = doc.audit()
    ok("DXF 结构无错", len(audit.errors) == 0, len(audit.errors))
    ok("单位为 mm", doc.header.get("$INSUNITS") == 4)

    print("  原生尺寸 %d · MTEXT %d · 保留原字形 %d · 降级 %d"
          % (len(dims), len(mts), rep["editable"]["kept_glyph"], len(rep["downgraded"])))
    return rep


def main():
    pdfs = sys.argv[1:]
    if not pdfs:
        pdfs = [r"sample-housing.pdf"]
    for p in pdfs:
        if not os.path.isfile(p):
            print("跳过（不存在）：%s" % p)
            continue
        run(p)

    # 公差映射函数本身
    print("\n=== 公差解析")
    ok("_tol_values 解析 +0.05/-0.02", dxf_export._tol_values("+0.05", "-0.02") == (0.05, 0.02),
       dxf_export._tol_values("+0.05", "-0.02"))
    ok("_tol_values 解析 0.1 单边", dxf_export._tol_values("0.1", "") == (0.1, 0.0),
       dxf_export._tol_values("0.1", ""))
    ok("竖排判定（高窄框）", dxf_export._ann_rot({"rot": 270, "bbox": [0, 0, 20, 90]}) == 90.0)
    ok("横排纠偏（宽扁框）", dxf_export._ann_rot({"rot": 270, "bbox": [0, 0, 200, 30]}) == 0.0)

    print("\n%d 项通过，%d 项失败" % (PASS, FAIL))
    for f in FAILS:
        print("  - " + f)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
