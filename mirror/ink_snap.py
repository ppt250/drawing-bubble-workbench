# -*- coding: utf-8 -*-
"""把模型给的大致坐标，吸附到图纸上真实的字形墨迹。

为什么需要：DeepSeek 视觉模型只能"目测"标注在哪，点位误差经常有几个字宽；
直接用固定尺寸的框套上去，看起来就是"标注乱飞"。图纸是纯黑白矢量渲染，
文字是连续墨迹，可以算出真实外框 —— 这一步不依赖模型，纯几何。

做法：
1. 在预测点附近开窗，二值化取墨迹；
2. 连通域标号，得到每个字形块的 bbox；
3. 把间距很小、行列对齐的字形块合并成"一行字"（水平或竖排都支持）；
4. 选离预测点最近、尺寸像文字的那组，输出它的外框。
"""
import math

import numpy as np


def _binarize(gray):
    """图纸是白底黑线：低于阈值的算墨迹。"""
    return gray < 160


def _label(mask):
    """连通域标号（8 邻域）。有 OpenCV 就用它，纯 Python 兜底只适合小窗口。"""
    try:
        import cv2
        n, labels = cv2.connectedComponents(mask.astype(np.uint8), connectivity=8)
        return labels.astype(np.int32), n - 1
    except Exception:
        pass
    h, w = mask.shape
    labels = np.zeros((h, w), dtype=np.int32)
    parent = [0]

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    nxt = 0
    for y in range(h):
        row = mask[y]
        if not row.any():
            continue
        for x in range(w):
            if not row[x]:
                continue
            neigh = []
            for dy, dx in ((-1, -1), (-1, 0), (-1, 1), (0, -1)):
                yy, xx = y + dy, x + dx
                if 0 <= yy < h and 0 <= xx < w and labels[yy, xx]:
                    neigh.append(labels[yy, xx])
            if not neigh:
                nxt += 1
                parent.append(nxt)
                labels[y, x] = nxt
            else:
                lab = min(neigh)
                labels[y, x] = lab
                for nb in neigh:
                    union(nb, lab)
    if nxt == 0:
        return labels, 0
    flat = labels.reshape(-1)
    remap = np.zeros(nxt + 1, dtype=np.int32)
    for i in range(1, nxt + 1):
        remap[i] = find(i)
    return remap[flat].reshape(h, w), nxt


def _components(mask, min_area=6):
    """返回 [{x1,y1,x2,y2,area,cx,cy}]。"""
    labels, n = _label(mask)
    out = []
    if n == 0:
        return out
    ys, xs = np.nonzero(labels)
    labs = labels[ys, xs]
    order = np.argsort(labs, kind="stable")
    ys, xs, labs = ys[order], xs[order], labs[order]
    bounds = np.flatnonzero(np.diff(labs)) + 1
    starts = np.concatenate(([0], bounds))
    ends = np.concatenate((bounds, [len(labs)]))
    for s, e in zip(starts, ends):
        if e - s < min_area:
            continue
        yy, xx = ys[s:e], xs[s:e]
        out.append({"x1": int(xx.min()), "y1": int(yy.min()),
                    "x2": int(xx.max()) + 1, "y2": int(yy.max()) + 1,
                    "area": int(e - s)})
    return out


def _gap(a, b):
    """两个框之间的空隙（重叠时为 0）。"""
    dx = max(0, max(a["x1"], b["x1"]) - min(a["x2"], b["x2"]))
    dy = max(0, max(a["y1"], b["y1"]) - min(a["y2"], b["y2"]))
    return dx, dy


def _merge_line(comps, gap_px=6):
    """把相邻且对齐的字形块并成一行（横向或竖排），返回合并后的框。"""
    parent = list(range(len(comps)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i, j):
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[max(ri, rj)] = min(ri, rj)

    for i in range(len(comps)):
        for j in range(i + 1, len(comps)):
            a, b = comps[i], comps[j]
            dx, dy = _gap(a, b)
            aw, ah = a["x2"] - a["x1"], a["y2"] - a["y1"]
            bw, bh = b["x2"] - b["x1"], b["y2"] - b["y1"]
            ha, hb = min(ah, bh), max(ah, bh)
            wa, wb = min(aw, bw), max(aw, bw)
            row_ok = dy <= gap_px and dx <= gap_px and hb <= ha * 2.2
            col_ok = dx <= gap_px and dy <= gap_px and wb <= wa * 2.2
            if row_ok or col_ok:
                union(i, j)

    groups = {}
    for i in range(len(comps)):
        groups.setdefault(find(i), []).append(comps[i])
    merged = []
    for members in groups.values():
        merged.append({
            "x1": min(m["x1"] for m in members), "y1": min(m["y1"] for m in members),
            "x2": max(m["x2"] for m in members), "y2": max(m["y2"] for m in members),
            "area": sum(m["area"] for m in members), "n": len(members),
        })
    return merged


def _text_like(box, win_w, win_h):
    w = box["x2"] - box["x1"]
    h = box["y2"] - box["y1"]
    if w < 3 or h < 4:
        return False
    if h > win_h * 0.95 or w > win_w * 0.98:      # 整窗都是线框/图元
        return False
    if max(w, h) > min(w, h) * 26:                 # 细长直线
        return False
    fill = box["area"] / float(w * h)
    return 0.04 <= fill <= 0.95


def snap(gray, cx, cy, win=90, hint_h=None):
    """把点 (cx,cy) 吸附到附近文字的墨迹外框。

    返回 dict(x1,y1,x2,y2,snapped) —— 坐标为原图绝对像素。找不到合适墨迹时返回 snapped=False。
    """
    h, w = gray.shape
    x0, y0 = max(0, int(cx - win)), max(0, int(cy - win))
    x1, y1 = min(w, int(cx + win)), min(h, int(cy + win))
    if x1 - x0 < 8 or y1 - y0 < 8:
        return {"snapped": False}
    crop = gray[y0:y1, x0:x1]
    mask = _binarize(crop)
    if not mask.any():
        return {"snapped": False}
    comps = _components(mask)
    if not comps:
        return {"snapped": False}
    groups = _merge_line(comps)
    px, py = cx - x0, cy - y0
    best, best_score = None, None
    for g in groups:
        gx, gy = (g["x1"] + g["x2"]) / 2.0, (g["y1"] + g["y2"]) / 2.0
        gw, gh = g["x2"] - g["x1"], g["y2"] - g["y1"]
        inside = g["x1"] - 4 <= px <= g["x2"] + 4 and g["y1"] - 4 <= py <= g["y2"] + 4
        dist = math.hypot(gx - px, gy - py)
        if not inside and dist > win * 0.55:
            continue
        if not _text_like(g, x1 - x0, y1 - y0):
            continue
        # 优先：点落在框内 > 离得近 > 行高与提示接近
        score = (0 if inside else 1) * 1000 + dist
        if hint_h:
            score += abs(gh - hint_h) * 0.5
        if best_score is None or score < best_score:
            best, best_score = g, score
    if not best:
        return {"snapped": False}
    return {"x1": best["x1"] + x0, "y1": best["y1"] + y0,
            "x2": best["x2"] + x0, "y2": best["y2"] + y0,
            "snapped": True, "chars": best.get("n", 1)}
