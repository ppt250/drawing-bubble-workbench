# -*- coding: utf-8 -*-
"""图纸标注识别流水线：OCR 定框 + 视觉模型定语义。

为什么这样分工：
- 视觉模型能看懂 Ø/±/↧/H7 这些符号，也能判断哪块是标题栏，但它只能"目测"坐标，
  单点误差常常有好几个字宽，直接拿它给的框画上去就是"标注乱飞"。
- OCR 检测器给出的外框是逐像素贴合字形的，但读符号容易出错（Ø 读成 0、± 读成 +）。

所以：先跑 OCR 拿到"哪里有哪些字"，再让模型给出"该有哪些标注、分别是什么类型"，
两边按文本相似度 + 距离配对。配对上的用 OCR 的框、模型的语义；OCR 多出来的按规则补，
模型多出来的回退到墨迹吸附。
"""
import math
import re

import ocr_boxes
import ink_snap

# ---------------------------------------------------------------- 提示词

# 尺寸/公差的判定规则：模型给的是清单，OCR 给的是位置，最终还要能各自兜底
DIM_RE = re.compile(
    r"""(?ix)^\s*
    (?:\d+\s*[-x×]\s*)?                     # 6-M4 / 4x
    (?:
        [Ø⌀φΦ]\s*\d+(?:\.\d+)?              # Ø28
      | [SR]{1,2}\s*\d+(?:\.\d+)?           # R2 / SR4
      | M\s?\d+(?:\.\d+)?                   # M4
      | \d+(?:\.\d+)?                       # 156 / 3.2
    )
    (?:\s*[±+\-]\s*\d+(?:\.\d+)?(?:\s*/\s*[+\-]?\d+(?:\.\d+)?)?)?   # 公差
    (?:\s*°)?                                # 角度
    (?:\s*[HhKkGgFf]\d+(?:/[a-z]{1,2}\d+)?)? # 配合 H7 / h6
    (?:\s*[↧↓]\s*\d+(?:\.\d+)?)?             # 深度
    (?:\s*[x×]\s*\d+(?:\.\d+)?)?
    \s*$"""
)

CJK_RE = re.compile(r"[\u4e00-\u9fff]")

# 明显不是尺寸的：日期、比例、图号、料号、页码
NOT_DIM_RE = re.compile(
    r"(?i)(^\d{4}[-./]\d{1,2}[-./]\d{1,2}$)|(^\d+\s*[:：]\s*\d+$)|(^\d+(\.\d+){2,}$)"
)

TILE_PROMPT = """你是工程图纸尺寸标注识别器。输入是一张机械图纸的局部截图（可能整体旋转了 90°/180°，照常读）。请列出这块区域里每一处「尺寸/公差/技术要求文字」。

【必须提取】
1. 基本尺寸：156、3.2、0.5、20
2. 带公差：176±0.1、8.6 -0.1、Ø18 +0.1/0、20 +0.05/-0.02
3. 直径/半径：Ø28、φ6.3、R2、SR4
4. 角度：32°、45°±0.5°
5. 螺纹/孔组：6-M4 ↧6.5、4xM3、3-M37、2-Ø10.1、M30x2(-0.4)两处
6. 配合：Ø28 H7、轴 g6
7. 备注/技术要求类文字块：整块算一条，如「接地的这个柱子只能往下光0.2」

【绝不提取】
- 标题栏：零件名称、图号、材质、重量、比例、日期、设计/审核/批准签名、单位、幅面
- 视图名、剖视字母、页码、公司名、料号、批次号、红章、水印
- 被区域边界切断、看不全的文字（宁可漏，不要猜）

【输出】只输出 JSON，不要解释：
{"items":[{"text":"176±0.1","x":0.42,"y":0.35,"type":"linear"}]}

x/y 是这段文字在这块图里的相对位置（0~1，中心点即可，不必精确到像素）。
type 只能是 linear / diameter / radius / angle / thread / gdt / note。

【一条的边界】数值和它的公差、符号是同一处标注，必须写进同一条：
- 对：「Ø18 +0.1/0」「6-M4 ↧6.5」「2-Ø10.1」；错：拆成「Ø18」和「+0.1/0」两条
- 上下叠写的公差照位置顺序连起来写；竖排文字按竖排顺序连成一条
【自检】同一处文字只出现一次；只抄你真看清的字，没看清就整条不列，绝不凭印象补；
这块区域最多 40 条。不要在思考过程里逐条复述清单，看完直接给 JSON。"""


def _norm(s):
    s = "".join((s or "").split()).lower()
    for a, b in (("⌀", "ø"), ("φ", "ø"), ("Φ", "ø"), ("φ", "ø"), ("×", "x"), ("＊", "x"),
                 ("—", "-"), ("−", "-"), ("＋", "+"), ("↧", "↓"), ("深", "↓")):
        s = s.replace(a, b)
    return s


def _digits(s):
    return re.sub(r"[^0-9.]", "", s or "")


def _similarity(a, b):
    """两个识别结果的相似度：数字主干一致就给高分，符号差异容忍。"""
    na, nb = _norm(a), _norm(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    da, db = _digits(na), _digits(nb)
    if da and da == db:
        return 0.85
    if da and db and (da.startswith(db) or db.startswith(da)):
        return 0.6
    # 字符级重合度
    common = sum(1 for ch in set(na) & set(nb))
    return common / float(max(len(set(na)), len(set(nb))) or 1) * 0.5


NOTE_MARKERS = (
    "技术要求", "不允许", "不得", "未注", "喷塑", "喷涂", "电镀", "氧化",
    "飞边", "气孔", "砂眼", "毛刺", "断裂", "脱模", "数模", "三维图",
    "PANTONE", "潘通", "色号", "配合时", "公差按", "表面处理", "其余")
# 「6.3 其余」这类是粗糙度代号，检验是要测的，不能当说明文字剔掉
ROUGHNESS_RE = re.compile(r"^\d+(\.\d+)?\s*其余$")


def looks_like_note(text):
    """判断这条是不是"说明类文字"（技术要求、表面处理、缺陷要求）。

    这些不是可测量项，给它们打气泡号在图上就是指向一段段文字，
    检验气泡图里不该出现。真需要时用户可手动框选补标注。
    """
    t = (text or "").strip()
    if not t:
        return False
    compact = re.sub(r"\s+", " ", t)
    if ROUGHNESS_RE.match(compact):
        return False
    for marker in NOTE_MARKERS:
        if marker in compact:
            return True
    # 长句中文说明（>=8 个汉字且没有尺寸特征）也当说明处理
    if len(CJK_RE.findall(compact)) >= 8 and not re.search(r"[Ø⌀φ]\s*\d", compact):
        return True
    return False


def looks_like_dimension(text, bbox=None, page_size=None):
    """判断 OCR 出来的这段文字是不是尺寸标注（只用于补漏，不用于否定模型结果）。"""
    t = (text or "").strip().replace(" ", "")
    if not t or len(t) > 20:
        return False
    # OCR 把 Ø 读成 o/O 很常见，先归一化再判断
    if re.match(r"^[oO]\s*\d", t) and len(t) <= 8:
        t = "Ø" + t[1:]
    if CJK_RE.search(t):
        return False
    if NOT_DIM_RE.search(t):
        return False
    if not any(c.isdigit() for c in t):
        return False
    # 被截断的半截读数（"176±0."、"+0"）和小数点残渣，宁可不要
    if t.endswith((".", "±", "+", "-", "x", "ø", "(", "/")):
        return False
    if re.fullmatch(r"[0.]+", t):          # "00"、"0.0"
        return False
    # 标题栏在图纸右下角：那里的小数字多是日期、张数、比例，不当尺寸
    if bbox and page_size:
        px, py = _center(bbox)
        if px > page_size[0] * 0.72 and py > page_size[1] * 0.78:
            return False
    return bool(DIM_RE.match(t))


def split_value_tolerance(text):
    """把「176±0.1」拆成名义值「176」+ 公差串「±0.1」。

    导出 Excel 要用：名义值列只要数字本体，公差另列。
    """
    t = (text or "").strip()
    if not t:
        return "", ""
    # 括号里写公差：M30x2(-0.4)
    mp = re.search(r"\(\s*([+\-±]\s*[\d.]+(?:\s*/\s*[+\-]?[\d.]+)?)\s*\)", t)
    if mp:
        val = (t[:mp.start()] + t[mp.end():]).strip()
        return val, mp.group(1).strip()
    # 紧跟数字的公差：176±0.1 / Ø18 +0.1/0 / 8.6 -0.1（"6-M4" 的连字符不算）
    m = re.search(r"(?<=[0-9])\s*(±\s*[\d.]+|[+\-]\s*[\d.]+(?:\s*/\s*[+\-]?[\d.]+)?)", t)
    if m:
        return t[:m.start()].strip(), m.group(1).strip()
    return t, ""


def _type_of(text):
    t = _norm(text)
    if "ø" in t:
        return "diameter"
    if re.match(r"^s?r\s?\d", t):
        return "radius"
    if "°" in t:
        return "angle"
    if re.match(r"^(\d+\s*[-x])?\s*m\s?\d", t) or re.search(r"[x×]\s*m\s?\d", t):
        return "thread"
    return "linear"


def _center(bbox):
    return (bbox[0] + bbox[2]) / 2.0, (bbox[1] + bbox[3]) / 2.0


def _dist(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _bbox_iou(a, b):
    ix = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    if inter <= 0:
        return 0.0
    area = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / float(area or 1)


def _merge_boxes(boxes, iou_thr=0.35, dist_thr=8.0):
    """同一处文字被不同方向/不同块各读一遍：按框重叠合并，保留分高的文本。"""
    boxes = sorted(boxes, key=lambda d: -d["score"])
    kept = []
    for b in boxes:
        dup = None
        for k in kept:
            if _bbox_iou(b["bbox"], k["bbox"]) > iou_thr:
                dup = k
                break
            if _similarity(b["text"], k["text"]) > 0.8 and \
                    _dist(_center(b["bbox"]), _center(k["bbox"])) < dist_thr:
                dup = k
                break
        if dup is None:
            kept.append(dict(b))
    return kept


def collect_ocr(image, rows, cols, overlap=0.04, on_progress=None):
    """把整图切块跑多方向 OCR，返回整图坐标系下的字形框。"""
    w, h = image.size
    boxes = []
    total = rows * cols
    done = 0
    for r in range(rows):
        for c in range(cols):
            x1 = int(max(0, w * (c / cols - overlap)))
            x2 = int(min(w, w * ((c + 1) / cols + overlap)))
            y1 = int(max(0, h * (r / rows - overlap)))
            y2 = int(min(h, h * ((r + 1) / rows + overlap)))
            tile = image.crop((x1, y1, x2, y2))
            for it in ocr_boxes.read(tile, offset=(x1, y1)):
                boxes.append(it)
            done += 1
            if on_progress:
                on_progress("ocr", done, total)
    return _merge_boxes(boxes)


def match_items(items, ocr_items, radius):
    """把模型条目和 OCR 框配对。

    返回 (paired, unmatched_model)。paired 里每条都带上 OCR 的精确 bbox。
    """
    used = set()
    paired, unmatched = [], []
    # 先给"文字完全一致"的配对，再放宽到相似
    for it in items:
        px, py = it.get("x", 0.5), it.get("y", 0.5)
        best, best_score = None, None
        for idx, ob in enumerate(ocr_items):
            if idx in used:
                continue
            sim = _similarity(it["text"], ob["text"])
            if sim < 0.55:
                continue
            d = _dist((px, py), _center(ob["bbox"]))
            if d > radius:
                continue
            score = (1.0 - sim) * radius + d
            if best_score is None or score < best_score:
                best, best_score = idx, score
        if best is None:
            unmatched.append(it)
        else:
            used.add(best)
            ob = ocr_items[best]
            it = dict(it, bbox=ob["bbox"], ocr_text=ob["text"], match=round(_similarity(it["text"], ob["text"]), 2))
            paired.append(it)
    return paired, unmatched, used


# ---------------------------------------------------------------- 主流程

def _fallback_bbox(text, cx, cy, char_h):
    """没配上 OCR 时，按字数估一个框（后面还能被墨迹吸附修正）。"""
    n = max(1, len(text or ""))
    w = max(18.0, n * char_h * 0.62)
    h = char_h
    return (cx - w / 2.0, cy - h / 2.0, cx + w / 2.0, cy + h / 2.0)


def analyze(image, vlm_call, tile_rows=3, tile_cols=4, overlap=0.05,
            ocr_rows=4, ocr_cols=6, on_progress=None, stats=None):
    """跑完整流水线，返回 (items, errors)。

    items: [{"text","type","bbox":(x1,y1,x2,y2),"source","ocr_text","match"}]
    bbox 用的是传入 image 的像素坐标。
    """
    from concurrent.futures import ThreadPoolExecutor

    w, h = image.size
    diag = math.hypot(w, h)
    errors = []
    stats = stats if stats is not None else {}

    # ---- 1) 视觉模型：分块读语义
    tiles = []
    for r in range(tile_rows):
        for c in range(tile_cols):
            x1 = int(max(0, w * (c / tile_cols - overlap)))
            x2 = int(min(w, w * ((c + 1) / tile_cols + overlap)))
            y1 = int(max(0, h * (r / tile_rows - overlap)))
            y2 = int(min(h, h * ((r + 1) / tile_rows + overlap)))
            tiles.append((x1, y1, x2, y2))

    vlm_items = []
    total = len(tiles)
    done = [0]

    def work(box):
        x1, y1, x2, y2 = box
        try:
            raw = vlm_call(image.crop(box))
        except Exception as exc:
            errors.append("区域 %d,%d 识别失败：%s" % (x1, y1, exc))
            return []
        out = []
        for it in raw or []:
            try:
                rx = float(it.get("x", 0.5))
                ry = float(it.get("y", 0.5))
            except (TypeError, ValueError):
                continue
            text = str(it.get("text") or "").strip()
            if not text:
                continue
            out.append({"text": text,
                        "type": str(it.get("type") or "").strip(),
                        "x": x1 + rx * (x2 - x1),
                        "y": y1 + ry * (y2 - y1)})
        return out

    with ThreadPoolExecutor(max_workers=min(6, total)) as pool:
        for chunk in pool.map(work, tiles):
            vlm_items.extend(chunk)
            done[0] += 1
            if on_progress:
                on_progress("vlm", done[0], total)
    stats["vlm_raw"] = len(vlm_items)

    # 重叠区会重复：同文本且离得近就合并
    deduped = []
    for it in vlm_items:
        dup = False
        for k in deduped:
            if _similarity(it["text"], k["text"]) > 0.9 and \
                    _dist((it["x"], it["y"]), (k["x"], k["y"])) < diag * 0.012:
                dup = True
                break
        if not dup:
            deduped.append(it)
    stats["vlm_deduped"] = len(deduped)

    # ---- 2) OCR：拿精确字形框
    ocr_items = []
    if ocr_boxes.available():
        ocr_items = collect_ocr(image, ocr_rows, ocr_cols, overlap=0.03, on_progress=on_progress)
    stats["ocr_boxes"] = len(ocr_items)

    # ---- 3) 配对
    # 半径放到 2.8% 对角线：模型目测点位偏一两个字宽是常态，靠"文本相似 + 最近"配对，
    # 配上了就用 OCR 的像素框，位置精度不受模型误差影响。
    paired, unmatched, used = match_items(deduped, ocr_items, radius=max(80.0, diag * 0.028))
    stats["paired"] = len(paired)
    stats["vlm_only"] = len(unmatched)

    # 文字高度取 OCR 的中位数，用于估框和吸附
    heights = sorted(bb[3] - bb[1] for bb in (o["bbox"] for o in ocr_items)) or [26]
    char_h = float(heights[len(heights) // 2]) if heights else 26.0

    items = []
    for it in paired:
        items.append({"text": it["text"], "type": it.get("type") or _type_of(it["text"]),
                      "bbox": it["bbox"], "source": "vlm+ocr",
                      "ocr_text": it.get("ocr_text"), "match": it.get("match")})

    # 模型说有、OCR 没配上的：先吸附到真实墨迹，吸不上就丢掉。
    # 丢掉是安全的——OCR 已经做过全图扫描，那里没有字形就说明模型记错了位置或凭空补了一条。
    gray = None
    dropped = 0
    for it in unmatched:
        ok = False
        try:
            if gray is None:
                import numpy as np
                gray = np.array(image.convert("L"))
            hint = char_h * (1.6 if CJK_RE.search(it["text"]) else 1.0)
            win = int(max(char_h * 4.0, min(char_h * 8.0, len(it["text"]) * char_h * 0.75)))
            res = ink_snap.snap(gray, it["x"], it["y"], win=win, hint_h=hint)
            if res.get("snapped"):
                bb = (res["x1"], res["y1"], res["x2"], res["y2"])
                bw, bh = bb[2] - bb[0], bb[3] - bb[1]
                # 尺寸得跟「一行字」量级相当：太小是杂点/短线，太大是图元轮廓
                if char_h * 0.45 <= bh <= char_h * 2.6 and \
                        char_h * 0.4 <= bw <= max(char_h * 2.2 * len(it["text"]), char_h * 3.0):
                    items.append({"text": it["text"], "type": it.get("type") or _type_of(it["text"]),
                                  "bbox": bb, "source": "vlm", "ocr_text": None, "match": 0.0})
                    ok = True
        except Exception:
            ok = False
        if not ok:
            dropped += 1
    stats["vlm_dropped"] = dropped

    # ---- 4) 补漏：OCR 里有、模型没提的尺寸文字
    added = 0
    for idx, ob in enumerate(ocr_items):
        if idx in used:
            continue
        if not looks_like_dimension(ob["text"], ob["bbox"], (w, h)):
            continue
        items.append({"text": ob["text"], "type": _type_of(ob["text"]),
                      "bbox": ob["bbox"], "source": "ocr", "ocr_text": ob["text"], "match": 0.0})
        added += 1
    stats["ocr_only"] = added

    # ---- 5) 最终去重：同一处墨迹只留一条
    # 三种重复形态都要吃掉：框几乎重合、读数主干一致且挨得近、中文注释被截短/加字
    final = []
    for it in sorted(items, key=lambda d: (0 if d["source"] != "ocr" else 1, -len(d["text"]))):
        dup = False
        cx, cy = _center(it["bbox"])
        for k in final:
            kx, ky = _center(k["bbox"])
            gap = _dist((cx, cy), (kx, ky))
            if _bbox_iou(it["bbox"], k["bbox"]) > 0.30:
                dup = True
                break
            if gap < char_h * 1.3:
                da, db = _digits(_norm(it["text"])), _digits(_norm(k["text"]))
                if da and da == db:
                    dup = True
                    break
                na, nb = _norm(it["text"]), _norm(k["text"])
                if na and nb and (na in nb or nb in na):
                    dup = True
                    break
                if _similarity(it["text"], k["text"]) >= 0.8:
                    dup = True
                    break
        if not dup:
            final.append(it)

    # ---- 5.5) 剔掉"说明类文字"：技术要求、表面处理、缺陷要求这些不是可测量项，
    #           给它们打气泡号会指向一段段文字，图上看着就是"标到不知道哪里去了"
    kept = []
    for it in final:
        if looks_like_note(it["text"]):
            stats.setdefault("notes_skipped", 0)
            stats["notes_skipped"] += 1
            continue
        kept.append(it)
    final = kept

    # ---- 6) 编号顺序：按行从上到下、行内从左到右
    final.sort(key=lambda d: (round(_center(d["bbox"])[1] / (char_h * 1.8)), _center(d["bbox"])[0]))

    # ---- 7) 补名义值与公差：导出 Excel 时要用
    for it in final:
        val, tol = split_value_tolerance(it["text"])
        it["value"] = val
        it["tolerance"] = tol

    # 模型整块失败（返回空/超时）时的兜底：OCR 读到像尺寸的字就直接用，至少不出空结果
    if not final and ocr_items:
        for ob in ocr_items:
            if looks_like_dimension(ob["text"], ob["bbox"], (w, h)):
                val, tol = split_value_tolerance(ob["text"])
                final.append({"text": ob["text"], "type": _type_of(ob["text"]),
                              "bbox": ob["bbox"], "source": "ocr",
                              "ocr_text": ob["text"], "match": 0.0,
                              "value": val, "tolerance": tol})
        final.sort(key=lambda d: (round(_center(d["bbox"])[1] / (char_h * 1.8)), _center(d["bbox"])[0]))
        stats["ocr_fallback"] = len(final)

    stats["total"] = len(final)
    return final, errors
