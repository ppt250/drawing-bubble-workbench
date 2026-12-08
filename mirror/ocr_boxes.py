# -*- coding: utf-8 -*-
"""用 OCR 拿"精确字形框"，补足视觉模型只能目测坐标的短板。

工程图纸里的尺寸文字方向很杂（水平、竖排、倒置都有），而商用 OCR 的检测器
基本只认横排，所以这里把同一块图转 0°/90°/180°/270° 各跑一遍，再把框映射回
原方向合并。180° 交给识别器的方向分类处理，通常 0°/90°/270° 三向就够。

输出统一为：{"text","bbox":[x1,y1,x2,y2],"score","rot"}，bbox 为原图绝对像素。
"""
import numpy as np

_ENGINE = None


def engine():
    """OCR 引擎比较重（onnx 模型），全局复用一份。"""
    global _ENGINE
    if _ENGINE is None:
        try:
            from rapidocr_onnxruntime import RapidOCR
            _ENGINE = RapidOCR()
        except Exception:
            _ENGINE = False
    return _ENGINE


def available():
    return bool(engine())


def _map_back(box, w, h, angle):
    """把旋转图上的框映射回原图坐标。

    PIL 的 rotate 是逆时针：90° 后图尺寸变成 (h, w)，270° 同理。
    """
    xs = [p[0] for p in box]
    ys = [p[1] for p in box]
    x1, y1, x2, y2 = min(xs), min(ys), max(xs), max(ys)
    if angle == 0:
        return x1, y1, x2, y2
    if angle == 90:      # 逆时针 90°：新 x = 原 y，新 y = w - 原 x
        return w - y2, x1, w - y1, x2
    if angle == 270:     # 顺时针 90°：新 x = h - 原 y，新 y = 原 x
        return y1, h - x2, y2, h - x1
    if angle == 180:
        return w - x2, h - y2, w - x1, h - y1
    return x1, y1, x2, y2


def _iou(a, b):
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    ix = max(0, min(ax2, bx2) - max(ax1, bx1))
    iy = max(0, min(ay2, by2) - max(ay1, by1))
    inter = ix * iy
    if inter <= 0:
        return 0.0
    area_a = (ax2 - ax1) * (ay2 - ay1)
    area_b = (bx2 - bx1) * (by2 - by1)
    return inter / float(area_a + area_b - inter)


def _norm(s):
    return "".join((s or "").split()).lower().replace("ø", "o").replace("φ", "o").replace("⌀", "o")


def read(image, angles=(0, 90, 270), min_score=0.45, offset=(0, 0)):
    """对一张图跑多方向 OCR，返回合并后的框列表。offset 用于把 tile 坐标换成整图坐标。"""
    eng = engine()
    if not eng:
        return []
    base = image.convert("RGB")
    w, h = base.size
    raw = []
    for angle in angles:
        img = base if angle == 0 else base.rotate(angle, expand=True)
        try:
            res, _ = eng(np.array(img))
        except Exception:
            continue
        for item in (res or []):
            box, text, score = item[0], str(item[1]), float(item[2])
            if score < min_score or not text.strip():
                continue
            bb = _map_back(box, w, h, angle)
            bb = (max(0, bb[0]), max(0, bb[1]), min(w, bb[2]), min(h, bb[3]))
            if bb[2] - bb[0] < 3 or bb[3] - bb[1] < 3:
                continue
            raw.append({"text": text.strip(), "bbox": bb, "score": score, "rot": angle})

    # 同一段字会被多个方向命中：按 IoU + 文本相似度合并，保留分高的那条
    raw.sort(key=lambda d: -d["score"])
    kept = []
    for it in raw:
        dup = False
        for k in kept:
            if _iou(it["bbox"], k["bbox"]) > 0.3 or (
                    _norm(it["text"]) == _norm(k["text"])
                    and _iou(it["bbox"], k["bbox"]) > 0.05):
                dup = True
                break
        if not dup:
            kept.append(it)
    ox, oy = offset
    for it in kept:
        x1, y1, x2, y2 = it["bbox"]
        it["bbox"] = (x1 + ox, y1 + oy, x2 + ox, y2 + oy)
    return kept
