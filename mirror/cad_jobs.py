# -*- coding: utf-8 -*-
"""CAD 出图模块：与气泡标注流程完全独立。

气泡那条线是「上传 → 视觉模型识别 → 人工核对 → 气泡图/检测表」；
这条线是「上传 PDF → 本地 OCR 读标注文字 → 矢量几何 + 原生尺寸重建 → DXF」。

不调用 DeepSeek、不写气泡任务表、不碰气泡的上传目录，两边数据互不可见。
任务只落在数据目录的 cad/ 子目录里，超过 KEEP_JOBS 个自动清理。
"""
import json
import os
import re
import threading
import time
import uuid

import dingtalk_auth as dta

CAD_DIR = os.path.join(dta.DATA_DIR, "cad")
KEEP_JOBS = 20
_LOCK = threading.RLock()
_ID_RE = re.compile(r"[A-Za-z0-9_-]+")


def _ensure():
    os.makedirs(CAD_DIR, exist_ok=True)


def _meta_path(jid):
    return os.path.join(CAD_DIR, jid + ".json")


def pdf_path(jid):
    return os.path.join(CAD_DIR, jid + ".pdf")


def _drawing_path(jid, revision, extension):
    prefix = jid if revision == 0 else f"{jid}.{revision}"
    return os.path.join(CAD_DIR, prefix + "." + extension)


def dxf_path(jid, revision=0):
    return _drawing_path(jid, revision, "dxf")


def dwg_path(jid, revision=0):
    return _drawing_path(jid, revision, "dwg")


def preview_path(jid):
    return os.path.join(CAD_DIR, jid + ".png")


def _input_path(jid):
    return os.path.join(CAD_DIR, jid + ".input")


def _write(jid, meta):
    with _LOCK:
        tmp = _meta_path(jid) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(meta, fh, ensure_ascii=False)
        os.replace(tmp, _meta_path(jid))


def create(user_id, filename, editable=True):
    _ensure()
    jid = "cad-%s-%s" % (time.strftime("%H%M%S"), uuid.uuid4().hex[:6])
    _write(jid, {
        "job_id": jid, "status": "running", "progress": 5,
        "message": "已接收图纸，准备解析…",
        "user_id": user_id, "filename": filename, "created_at": time.time(),
        "editable": bool(editable), "revision": 0,
    })
    return jid


def get(jid):
    if not jid or not _ID_RE.fullmatch(jid):
        return None
    try:
        with open(_meta_path(jid), "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def update(jid, **fields):
    with _LOCK:
        meta = get(jid)
        if meta is None:
            return None
        meta.update(fields)
        _write(jid, meta)
        return meta


def allowed(meta, user):
    """钉钉模式按人隔离；演示模式放开。"""
    if dta.login_mode() == "demo":
        return True
    if not user:
        return False
    if user.get("is_admin"):
        return True
    return (meta or {}).get("user_id") == user.get("unionid")


def prune():
    """只留最近 KEEP_JOBS 个任务，避免磁盘无限增长。"""
    try:
        items = sorted((os.path.getmtime(os.path.join(CAD_DIR, f)), f)
                       for f in os.listdir(CAD_DIR) if f.endswith(".json"))
    except OSError:
        return
    for _mtime, name in items[:-KEEP_JOBS]:
        jid = name[:-5]
        meta = get(jid)
        if meta is None or meta["status"] == "running":
            continue
        revisions = range(meta.get("revision", 0) + 1)
        files = [p(jid, rev) for rev in revisions for p in (dxf_path, dwg_path)]
        for p in [_meta_path(jid), pdf_path(jid), _input_path(jid), preview_path(jid), *files]:
            try:
                os.remove(p)
            except OSError:
                pass


def _category(text):
    t = text or ""
    if any(c in t for c in ("Ø", "Φ", "⌀", "φ")):
        return "diameter"
    if re.match(r"^\s*R\s*\d", t):
        return "radius"
    return "linear"


def _convert(jid, revision, report):
    from cad_dwg import DwgError, save_dwg

    update(jid, progress=85, message="正在用 AutoCAD 保存并重开核验 DWG…")
    try:
        count = (report.get("editable") or {}).get("native_dims", 0)
        save_dwg(dxf_path(jid, revision), dwg_path(jid, revision), count)
    except DwgError as exc:
        return {"dwg_available": False, "dwg_error": str(exc)}
    return {"dwg_available": True, "dwg_error": "", "dwg_bytes": os.path.getsize(dwg_path(jid, revision))}


def _build(jid, job, editable, revision):
    import dxf_export

    data, report = dxf_export.build(job, pdf_path(jid), include_bubbles=False, rebuild_text=editable)
    output = dxf_path(jid, revision)
    with open(output + ".tmp", "wb") as fh:
        fh.write(data)
    os.replace(output + ".tmp", output)

    validation = report.get("validation")
    pending = validation == "review_required"
    stem = os.path.splitext(dxf_export.filename(job))[0] + ("_待复核" if pending else "")
    converted = _convert(jid, revision, report)
    if converted["dwg_available"]:
        message = "已生成待复核 DWG" if pending else ("尺寸核验通过，DWG 已保存" if validation == "checked" else "DWG 已保存")
    else:
        message = "图纸已生成，DWG 保存待处理"
    update(jid, status="done", progress=100, message=message, revision=revision, review_error="",
           report=report, dxf_bytes=len(data), dxf_name=stem + ".dxf", dwg_name=stem + ".dwg",
           reviews=job.get("cad_reviews", {}), **converted)


def _review(jid, previous, reviews, coverage):
    try:
        with open(_input_path(jid), "r", encoding="utf-8") as fh:
            job = json.load(fh)
        job["cad_reviews"] = reviews
        job["cad_coverage_confirmed"] = coverage
        _build(jid, job, True, previous["revision"] + 1)
    except Exception as exc:
        previous["review_error"] = str(exc)
        _write(jid, previous)


def submit_review(jid, request):
    """Queue a revision and keep the previous deliverable on invalid input."""
    with _LOCK:
        meta = get(jid)
        if meta is None or meta.get("status") != "done":
            raise ValueError("CAD 正在处理，请等当前出图结束。")
        if not meta.get("editable") or not os.path.isfile(_input_path(jid)):
            raise ValueError("请选择可编辑模式重新生成本图，再提交复核。")
        if request.get("revision") != meta.get("revision", 0):
            raise ValueError("报告已经更新，请刷新页面上的任务结果。")
        batch = request.get("items", [])
        coverage = request.get("coverage_confirmed") is True
        if not isinstance(batch, list) or (not batch and not coverage):
            raise ValueError("请添加复核记录，或确认已核对整页尺寸。")
        known = {d["id"] for d in meta["report"].get("downgraded", []) if "id" in d}
        reviews = dict(meta.get("reviews", {}))
        for decision in batch:
            if not isinstance(decision, dict):
                raise ValueError("复核记录的格式无效。")
            item_id, action = decision.get("id"), decision.get("action")
            if not isinstance(item_id, str) or not (
                item_id in known or (re.fullmatch(r"new-[a-zA-Z0-9-]{1,40}", item_id)
                                     and action == "dimension" and decision.get("box"))
            ):
                raise ValueError("复核项已变化，请从最新报告选择。")
            if action not in ("dimension", "note") or item_id in reviews:
                raise ValueError("复核动作有误或重复。")
            reviews[item_id] = decision
        update(jid, status="running", progress=60, message="正在按复核记录重建尺寸…", review_error="")
        threading.Thread(target=_review, args=(jid, meta, reviews, coverage), daemon=True).start()


def _retry_dwg(jid, meta):
    try:
        converted = _convert(jid, meta.get("revision", 0), meta["report"])
        update(jid, status="done", progress=100,
               message="DWG 已保存" if converted["dwg_available"] else "DWG 保存待处理", **converted)
    except Exception as exc:
        update(jid, status="done", progress=100, dwg_available=False, dwg_error=str(exc))


def retry_dwg(jid):
    with _LOCK:
        meta = get(jid)
        if meta is None or meta.get("status") != "done" or not meta.get("report"):
            raise ValueError("当前没有可转换的图纸。")
        if not meta.get("dwg_name"):
            stem = os.path.splitext(meta.get("dxf_name") or "drawing.dxf")[0]
            if meta["report"].get("validation") != "checked" and not stem.endswith("_待复核"):
                stem += "_待复核"
            meta["dwg_name"] = stem + ".dwg"
        update(jid, status="running", progress=85, dwg_name=meta["dwg_name"])
        threading.Thread(target=_retry_dwg, args=(jid, meta), daemon=True).start()


def process(jid, raw, filename, prepare_image, prepare_analysis, editable=None):
    """后台线程：渲染 → OCR 读文字 → 矢量重建 → 写 DXF。

    渲染函数由 server 传进来，不在这里 import server：服务是 `python server.py`
    启动的，再 import 一次会多出一份模块副本。
    """
    try:
        import ocr_boxes
        update(jid, progress=10, message="正在渲染图纸…")
        display = prepare_image(raw, filename)
        analysis = prepare_analysis(raw, filename)
        scale = display.width / float(analysis.width)

        _ensure()
        with open(pdf_path(jid), "wb") as fh:
            fh.write(raw)
        analysis.convert("RGB").save(preview_path(jid), format="PNG")

        update(jid, progress=30, message="正在读取标注文字…")
        if not ocr_boxes.available():
            raise RuntimeError("本机未安装 OCR 引擎，无法读取标注文字。")
        boxes = ocr_boxes.read(analysis, angles=(0, 90, 270), min_score=0.5)

        anns = []
        for i, b in enumerate(boxes, 1):
            x1, y1, x2, y2 = [v * scale for v in b["bbox"]]
            text = b["text"]
            anns.append({
                "page": 1, "bubble_number": i,
                "bbox": [round(x1), round(y1), round(x2), round(y2)],
                "text": text, "nominal": text, "upper": "", "lower": "",
                "gage": "", "category": _category(text),
                "annotation_type": "linear", "confidence": b.get("score", 0.9),
                "review_status": "auto", "source": "ocr",
                # 书写方向：270/90 是竖排，重建文字时要按这个转
                "rot": b.get("rot", 0),
            })

        job = {
            "job_id": jid,
            "original_filename": filename,
            "page_artifacts": [{"page": 1, "width": display.width, "height": display.height}],
            "gdt_dimensions": anns,
            "annotation_state": {},
        }

        update(jid, progress=60, message="正在重建矢量几何与可编辑标注…")
        if editable is None:
            editable = bool((get(jid) or {}).get("editable", True))
        with open(_input_path(jid), "w", encoding="utf-8") as fh:
            json.dump(job, fh, ensure_ascii=False)
        _build(jid, job, bool(editable), 0)
    except Exception as exc:
        update(jid, status="failed", progress=100, message=str(exc))
    finally:
        try:
            prune()
        except Exception:
            pass
