# -*- coding: utf-8 -*-
"""把已识别完成的图纸任务导出成可编辑 CAD（DXF）。

为什么不是"描图"：图纸 PDF 里的线条本身就是矢量，直接提取成 LINE / ARC / CIRCLE /
LWPOLYLINE，放大到任何倍数都是一条干净的线，不是像素碎线。

三条硬规矩（违反就不交付）：
1. 比例必须实测标定。标题栏写的比例不等于 PDF 纸面比例，用图上已知直径的圆反解
   pt→mm 系数，并交叉验证；标不出来就按纸面 1:1 出图并把尺寸全部降级成文字。
2. 尺寸只有"实测值与名义值吻合"才建成原生 DIMENSION。吻合不上的降级成 MTEXT，
   并在报告里逐条列出，绝不硬编一个数字上去。
3. 文字说明一律建成可双击编辑的 MTEXT，放在独立图层。
4. 尺寸和标注必须分两层、不同颜色：建不成原生 DIMENSION 的尺寸数字也进尺寸层，
   不许和工艺说明混在一起——否则一处"关闭图层"就分不开。

图层约定（颜色一律 ByLayer，编号决定图层管理器里的排列顺序）：
    01_OUTLINE   轮廓粗实线（白）      零件可见轮廓
    02_DETAIL    细实线（白）          细节 / 圆角 / 小特征
    03_FILL      填充灰（灰）          剖面填充与未重建的字形轮廓
    04_DIM       尺寸（黄）            原生 DIMENSION + 保留的尺寸原文
    05_NOTE      标注（青）            技术要求 / 孔深 / 倒角 / 材料等说明
    06_BUBBLE    气泡号（绿）          与网页标注一一对应的圆圈号
"""
import io
import math
import re

MM_PER_PT_PAPER = 25.4 / 72.0

LAYERS = (
    # 名称, ACI 颜色, 线宽(1/100 mm), 图层说明（中文，CAD 图层管理器里可见）
    ("01_OUTLINE", 7, 50, "轮廓（粗实线）"),
    ("02_DETAIL", 7, 25, "细线（细节/圆角）"),
    ("03_FILL", 8, 13, "填充（剖面/字形）"),
    ("04_DIM", 2, 18, "尺寸（原生标注+尺寸原文）"),
    ("05_NOTE", 4, 18, "标注（技术要求/工艺说明）"),
    ("06_BUBBLE", 3, 18, "气泡号"),
)

# 图层名做成常量，免得改一处漏一处
L_OUTLINE, L_DETAIL, L_FILL, L_DIM, L_NOTE, L_BUBBLE = (x[0] for x in LAYERS)

CN_STYLE = "CAD_CN"
DIMSTYLE = "CAD_EXPORT"

NUM_RE = re.compile(r"[-+]?\d+(?:\.\d+)?")


# ---------------------------------------------------------------- 小工具

def _num(text):
    """从标注文本里取第一个数字（Ø28 H7 → 28，2-M4 → 2，R13.25 → 13.25）。"""
    m = NUM_RE.search(str(text or "").replace(",", "."))
    if not m:
        return None
    try:
        return float(m.group(0))
    except ValueError:
        return None


def _leading_value(text):
    """取"尺寸值"本身：跳过前面带 ± + - 的公差数字。

    "164 +0.3/+0.1" → 164；"±0.1" → None；"+0.046" → None；"Ø28 H7" → 28。
    标定比例和建标注都只用这个，避免把公差当成尺寸。
    """
    s = str(text or "").replace(",", ".")
    m = re.search(r"(?<![±+\-\d.])\d+(?:\.\d+)?", s)
    if not m:
        return None
    try:
        return float(m.group(0))
    except ValueError:
        return None


def _decimals(text):
    """保留原图的小数位，避免 20 变成 20.00。"""
    m = re.search(r"\d+\.(\d+)", str(text or ""))
    return len(m.group(1)) if m else 0


def _value_decimals(text):
    """尺寸值本身有几位小数（"4-M2.5-6" 里的小数不算）。"""
    s = str(text or "").replace(",", ".")
    m = re.search(r"(?<![±+\-\d.])(\d+(?:\.\d+)?)", s)
    if not m:
        return 0
    tok = m.group(1)
    return len(tok.split(".")[1]) if "." in tok else 0


DIM_PREFIXES = ("Ø", "Φ", "⌀", "φ", "R", "SR")
DIM_BODY_RE = re.compile(
    r"^\d+(?:\.\d+)?(?:\s*±\s*\d+(?:\.\d+)?)?"
    r"(?:\s*[+\-]\s*\d*\.?\d+\s*/\s*[+\-]?\s*\d*\.?\d+)?")


def _is_dim_text(text):
    """这串字是不是一个纯尺寸（允许 Ø/Φ/R 前缀）。

    "A1"（孔位代号）、"M4"（螺纹）、"C0.5"（倒角）、"4-M2.5-6"（数量-螺纹-深度）
    里都有数字，但它们不是长度尺寸，拿它们建 DIMENSION 会得到一条莫名其妙的标注。
    """
    s = str(text or "").replace(",", ".").strip()
    m = re.search(r"(?<![±+\-\d.])\d+(?:\.\d+)?", s)
    if not m:
        return False
    prefix = s[:m.start()].strip()
    if prefix and prefix not in DIM_PREFIXES:
        return False
    body = s[m.start():].strip()
    return bool(DIM_BODY_RE.fullmatch(body))


def _is_frame_text(text):
    """这串字是不是形位公差框被连读出来的（"ø0.05 B A" → "00.05BA"）。

    公差框是多格表格，OCR 会把"⊕ | ø0.05 | B | A"念成一串。这串字既是错字、
    字高又只能量到整框高度（比格里真字大两倍多），画上去就是压住整框的巨号乱码。
    框线本身已经是矢量线，原字样样留着，所以这类一律不重建。
    """
    t = re.sub(r"^[^0-9A-Za-z]+", "", str(text or "").strip())
    if not t:
        return False
    # ø 被念成 0：数值前面多出一个 0（0.05 → 00.05）
    if re.match(r"^0\d[.,]\d{1,4}", t):
        return True
    # 数值后面直接跟着基准字母（0.05 → 0.05BA）
    if re.match(r"^\d{1,2}[.,]\d{1,4}[A-Z]{1,2}$", t):
        return True
    return False


PHI_MISS_RE = re.compile(r"^([Vv\u25bd\u25b7]?)\s*0(?=\d{1,3}[^A-Za-z]*[.,]\d)")


def _fix_phi(text):
    """把被读成 0 的 ø 还原回去。

    PDF 里的 ø 是个小圆加斜杠，OCR 十有八九念成数字 0：
    "ø58.5±0.1" → "058.5±0.1"，排到图上就是"058.5±0.1"，
    看着像多了一个 0。判断依据：开头那个 0 后面紧跟着"数字+小数点"
    （0 后面直接是小数点的不动，那是真的零点几）。
    """
    t = str(text or "")
    m = PHI_MISS_RE.match(t)
    if not m:
        return t
    return m.group(1) + "Ø" + t[m.end():]


def _in_block(tb, page_w, page_h):
    """落在标题栏/图号栏里没有。

    标题栏是一整张表格，一格一格的文字被 OCR 拆成碎片（"共张第"、"片青"），
    重建出来比原图还乱，而且原字形清不干净时会和新字叠成重影。
    这一块统一保留原字形——它本来就没几处要改，图上"看着对"比"能双击"更重要。
    """
    if page_w <= 0 or page_h <= 0:
        return False
    return tb[0] > 0.50 * page_w and tb[1] > 0.80 * page_h


def _is_dim_value_text(text):
    """这串字是不是"尺寸数字"，该进尺寸层（哪怕建不成原生标注）。

    尺寸层只收长度/直径/半径的数字；下面几类数字虽然长得像尺寸，其实是标注：
      Ra 3.2 / 1.6 / 0.8        表面粗糙度
      0.015 / 0.005 / 0.02      形位公差框里的公差值
      100315000015              图号
    判据：带 Ø/R 前缀或带公差的肯定是尺寸；裸数字小于 6.3 的一律当工艺标注，
    超过 1000 的纯整数当编号。
    """
    t = str(text or "").strip()
    if not t or _looks_like_note(t) or not _is_dim_text(t):
        return False
    core = _leading_value(t)
    if core is None:
        return False
    if str(t)[:1] in DIM_PREFIXES or _tol_from_text(t):
        return True
    if core <= 6.3:
        return False
    if core >= 1000 and "." not in t:
        return False
    return True


def _display_matches(measured, text):
    """标注真正显示出来的数字，必须就是图上写的那个数字。

    光用"相对误差小于 0.8%"不够：27.72 和 27.5 差 0.8%，可它在图上是两个数字。
    这里按图上的小数位四舍五入，再把结果和图上数字比——一致才算过。
    """
    nominal = _leading_value(text)
    if nominal is None:
        return False
    dec = min(_value_decimals(text), 3)
    try:
        shown = round(float(measured), dec)
    except (TypeError, ValueError):
        return False
    return abs(shown - nominal) <= 10.0 ** (-dec) / 2.0 + 1e-6


def _tol_values(upper, lower):
    """把 "+0.3"/"-0.1"/"" 解析成 (dimtp, dimtm)。

    DXF 的 DIMTM 是"负偏差量"，所以下限是正偏差时必须填负值，
    否则 +0.3/+0.1 会被显示成 +0.3/-0.1。
    """
    def val(s):
        s = str(s or "").strip()
        if not s:
            return None
        try:
            return float(s)
        except ValueError:
            return None

    up, low = val(upper), val(lower)
    dimtp = abs(up) if up is not None else 0.0
    if low is None:
        dimtm = 0.0
    else:
        # lower 为正 → 实际是"下限 +x"，DIMTM 要填 -x；lower 为负 → DIMTM 填 |x|
        dimtm = -low if low > 0 else abs(low)
    return dimtp, dimtm


def _apply(matrix, pt):
    """按 PyMuPDF 的 Matrix 布局做仿射变换。

    PyMuPDF 的 Matrix(a, b, c, d, e, f) 排布是：
        | a  b  0 |
        | c  d  0 |
        | e  f  1 |
    即 x' = a*x + c*y + e，y' = b*x + d*y + f。
    早先按「a b c / d e f」读，把平移量当成了 b、c —— 对 rotation=270 的图纸，
    d 和 e 都是 0、f 是页高，结果所有点的 y 恒等于同一个值，整张图塌成一条线。
    """
    x, y = pt
    return (matrix.a * x + matrix.c * y + matrix.e,
            matrix.b * x + matrix.d * y + matrix.f)


def _bezier(p0, p1, p2, p3, n=14):
    out = []
    for i in range(1, n + 1):
        t = i / float(n)
        mt = 1.0 - t
        out.append((
            mt ** 3 * p0[0] + 3 * mt * mt * t * p1[0] + 3 * mt * t * t * p2[0] + t ** 3 * p3[0],
            mt ** 3 * p0[1] + 3 * mt * mt * t * p1[1] + 3 * mt * t * t * p2[1] + t ** 3 * p3[1],
        ))
    return out


def _fit_circle(pts):
    """最小二乘拟合圆，返回 (cx, cy, r, 最大残差)。点数不足返回 None。"""
    import numpy as np

    a = np.asarray(pts, dtype=float)
    if len(a) < 6:
        return None
    x, y = a[:, 0], a[:, 1]
    mat = np.c_[2 * x, 2 * y, np.ones(len(x))]
    try:
        sol, _, _, _ = np.linalg.lstsq(mat, x ** 2 + y ** 2, rcond=None)
    except Exception:
        return None
    cx, cy, c = float(sol[0]), float(sol[1]), float(sol[2])
    r2 = c + cx * cx + cy * cy
    if r2 <= 0:
        return None
    r = math.sqrt(r2)
    d = np.sqrt((x - cx) ** 2 + (y - cy) ** 2)
    return cx, cy, r, float(np.max(np.abs(d - r)))


def _bbox(pts):
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def _arc_span_deg(pts, c):
    """拟合点相对圆心的角度跨度（度）。

    取所有点角度排序后最大的那段空隙，剩下的就是实际覆盖的角度。
    对整圆接近 360；对一条近直线的短曲线只有几度。
    """
    angs = sorted(math.degrees(math.atan2(p[1] - c[1], p[0] - c[0])) % 360.0 for p in pts)
    if len(angs) < 2:
        return 0.0
    gaps = [angs[i + 1] - angs[i] for i in range(len(angs) - 1)]
    gaps.append(360.0 - (angs[-1] - angs[0]))
    return 360.0 - max(gaps)


def _plausible_arc(fit, pts, closed):
    """判断一次圆拟合结果是不是「真的弧」，而不是把短曲线硬掰成巨圆。

    关键一道：圆心可以离得很远、半径可以很大，残差按半径 1% 算反而永远通过。
    所以先拿包围盒当尺子 —— 一段曲线的半径不可能比它自身的包围盒大出一个量级。
    """
    if not fit:
        return False
    cx, cy, r, resid = fit
    if r <= 0.2:
        return False
    x0, y0, x1, y1 = _bbox(pts)
    diag = math.hypot(x1 - x0, y1 - y0)
    # 半径上限：包围盒对角线的 2 倍。真弧的半径与自身跨度同量级，巨圆必然超标。
    if r > max(diag * 2.0, 20.0):
        return False
    if resid > max(0.01 * r, 0.05):
        return False
    span = _arc_span_deg(pts, (cx, cy))
    if closed:
        return span >= 300.0
    return 12.0 <= span <= 350.0


# ---------------------------------------------------------------- 几何提取

def extract_prims(page, drawings=None):
    """把 PDF 页面里的矢量路径拆成基本图元（页面显示坐标系，单位 pt）。

    返回的每个图元：
        {"kind": "line"|"poly"|"arc"|"circle", "pts": [...], "width": w,
         "filled": bool, "bbox": (x0, y0, x1, y1), 弧/圆另有 center/radius}
    """
    rot = page.rotation_matrix if getattr(page, "rotation", 0) else None

    def P(p):
        pt = (float(p.x), float(p.y)) if hasattr(p, "x") else (float(p[0]), float(p[1]))
        return _apply(rot, pt) if rot else pt

    prims = []
    for d in page.get_drawings() if drawings is None else drawings:
        width = float(d.get("width") or 0.0)
        filled = d.get("fill") is not None
        pieces = []
        for it in (d.get("items") or []):
            op = it[0]
            if op == "l":
                pieces.append(("line", P(it[1]), P(it[2])))
            elif op == "c":
                pieces.append(("curve", P(it[1]), P(it[2]), P(it[3]), P(it[4])))
            elif op == "re":
                r = it[1]
                x0, y0, x1, y1 = float(r.x0), float(r.y0), float(r.x1), float(r.y1)
                corners = [P((x0, y0)), P((x1, y0)), P((x1, y1)), P((x0, y1))]
                pieces.append(("poly", corners, True))
            elif op == "qu":
                q = it[1]
                pieces.append(("poly", [P(q.ul), P(q.ur), P(q.lr), P(q.ll)], True))

        if not pieces:
            continue

        # 整条路径都是曲线且首尾相接 → 可能是整圆或圆弧
        if all(p[0] == "curve" for p in pieces) and len(pieces) >= 2:
            pts = [pieces[0][1]]
            for p in pieces:
                pts.extend(_bezier(p[1], p[2], p[3], p[4]))
            fit = _fit_circle(pts)
            if fit and fit[2] > 0.2 and fit[3] <= max(0.01 * fit[2], 0.05):
                cx, cy, r, _ = fit
                closed = math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) <= max(0.02 * r, 0.5)
                if _plausible_arc(fit, pts, closed):
                    prims.append({
                        "kind": "circle" if closed else "arc",
                        "pts": [pts[0], pts[-1]], "width": width, "filled": filled,
                        "bbox": _bbox(pts), "center": (cx, cy), "radius": r,
                        "mid": pts[len(pts) // 2],
                    })
                    continue

        for p in pieces:
            if p[0] == "line":
                pts = [p[1], p[2]]
                prims.append({"kind": "line", "pts": pts, "width": width,
                              "filled": filled, "bbox": _bbox(pts)})
            elif p[0] == "poly":
                pts = p[1]
                prims.append({"kind": "poly", "pts": pts, "width": width,
                              "filled": filled, "bbox": _bbox(pts), "closed": True})
            else:
                pts = [p[1]] + _bezier(p[1], p[2], p[3], p[4])
                fit = _fit_circle(pts)
                cx, cy, r = (fit[0], fit[1], fit[2]) if fit else (0.0, 0.0, 0.0)
                closed = math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) <= max(0.02 * r, 0.5)
                if _plausible_arc(fit, pts, closed):
                    prims.append({"kind": "arc", "pts": [pts[0], pts[-1]], "width": width,
                                  "filled": filled, "bbox": _bbox(pts),
                                  "center": (cx, cy), "radius": r,
                                  "mid": pts[len(pts) // 2]})
                else:
                    # 不是弧就保留真贝塞尔：控制点原样带进 DXF，曲率在 CAD 里仍可编辑。
                    # 折成 14 段小直线虽然能画，但改曲率就只能一段段拖，等于不可编辑。
                    prims.append({"kind": "spline", "ctrl": [p[1], p[2], p[3], p[4]],
                                  "pts": pts, "width": width, "filled": filled,
                                  "bbox": _bbox(pts), "closed": False})
    return prims


def _stroke_widths(prims):
    ws = sorted(p["width"] for p in prims if not p["filled"] and p["width"] > 0)
    return ws


def _thin_limit(prims):
    """细线阈值：尺寸线/引线/剖面线都比轮廓线细。"""
    ws = _stroke_widths(prims)
    if not ws:
        return 0.0
    return ws[-1] * 0.6


# ---------------------------------------------------------------- 比例标定

def _collinear_runs(prims, thin, gap=2.0, min_len=4.0):
    """把被 PDF 切碎的共线短段串成连续段。

    这张图的尺寸线在 PDF 里是几千段 1~2pt 的碎片，单段长度毫无意义；
    串起来之后它才是"一条尺寸线"。返回 {'h': [(y, lo, hi)], 'v': [(x, lo, hi)]}。
    """
    out = {"h": [], "v": []}
    for horiz in (True, False):
        buckets = {}
        for p in prims:
            if p["kind"] != "line" or p["filled"]:
                continue
            if thin is not None and p["width"] > thin:
                continue
            (ax, ay), (bx, by) = p["pts"][0], p["pts"][-1]
            ang = math.degrees(math.atan2(by - ay, bx - ax)) % 180.0
            if not ((ang <= 3.0 or ang >= 177.0) if horiz else abs(ang - 90.0) <= 3.0):
                continue
            key = round(((ay + by) / 2.0 if horiz else (ax + bx) / 2.0), 1)
            lo, hi = (sorted((ax, bx)) if horiz else sorted((ay, by)))
            buckets.setdefault(key, []).append((lo, hi))
        for key, segs in buckets.items():
            segs.sort()
            cur_lo, cur_hi = segs[0]
            for lo, hi in segs[1:]:
                if lo - cur_hi <= gap:
                    cur_hi = max(cur_hi, hi)
                else:
                    if cur_hi - cur_lo >= min_len:
                        out["h" if horiz else "v"].append((key, cur_lo, cur_hi))
                    cur_lo, cur_hi = lo, hi
            if cur_hi - cur_lo >= min_len:
                out["h" if horiz else "v"].append((key, cur_lo, cur_hi))
    return out


def _dim_candidates(tb, runs, window, vertical=None):
    """文字附近的候选尺寸跨度：来自串好的连续段，返回 [(跨度, 是否水平, p1, p2)]。"""
    x0, y0, x1, y1 = tb
    cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    out = []
    if vertical is not True:
        for key, lo, hi in runs["h"]:
            if not (lo - 3.0 <= cx <= hi + 3.0):
                continue
            gap = 0.0 if y0 <= key <= y1 else min(abs(y0 - key), abs(y1 - key))
            if gap <= window:
                out.append((hi - lo, True, (lo, key), (hi, key)))
    if vertical is not False:
        for key, lo, hi in runs["v"]:
            if not (lo - 3.0 <= cy <= hi + 3.0):
                continue
            gap = 0.0 if x0 <= key <= x1 else min(abs(x0 - key), abs(x1 - key))
            if gap <= window:
                out.append((hi - lo, False, (key, lo), (key, hi)))
    return out


def _distinct_diameters(prims):
    """去重后的圆直径（pt）。同一张图上同规格的孔会重复几十个，
    不去重的话"命中数"会被重复圆刷高，标定就容易选到错的系数。"""
    raw = sorted(2.0 * p["radius"] for p in prims
                 if p["kind"] == "circle" and not p["filled"])
    out = []
    for d in raw:
        if not out or abs(d - out[-1]) > max(0.004 * d, 0.02):
            out.append(d)
    return out


def _adjacent_lines(tb, prims, thin, vertical=None):
    """标注文字附近、方向水平或竖直的细线：尺寸线的候选。

    返回 [(长度, 是否水平, p1, p2)]。只做几何邻接判断，不看长度是否等于名义值，
    这样标定阶段可以拿它来反推比例。

    vertical 给定时只收那个方向的线：竖排的数字挂竖的尺寸线，横排的挂横的。
    "附近"按文字的厚度算（横排取字高、竖排取字宽），以前拿字框最大边长算，
    竖排长串的半径能有三十几毫米，隔壁零件的线全被当成候选。
    """
    x0, y0, x1, y1 = tb
    th = max(min(x1 - x0, y1 - y0), 1.0)
    cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    out = []
    for p in prims:
        if p["kind"] != "line" or p["filled"] or p["width"] > thin:
            continue
        (ax, ay), (bx, by) = p["pts"][0], p["pts"][-1]
        length = math.hypot(bx - ax, by - ay)
        if length <= 1.0:
            continue
        ang = math.degrees(math.atan2(by - ay, bx - ax)) % 180.0
        horiz = ang <= 3.0 or ang >= 177.0
        vert = abs(ang - 90.0) <= 3.0
        if not (horiz or vert):
            continue
        if horiz and vertical is True:
            continue
        if vert and vertical is False:
            continue
        if horiz:
            ly = (ay + by) / 2.0
            gap = 0.0 if y0 <= ly <= y1 else min(abs(y0 - ly), abs(y1 - ly))
            lx0, lx1 = sorted((ax, bx))
            if gap > 3.0 * th or lx1 < x0 - 2 or lx0 > x1 + 2:
                continue
            if not (lx0 - 0.25 * (lx1 - lx0) <= cx <= lx1 + 0.25 * (lx1 - lx0)):
                continue
        else:
            lx = (ax + bx) / 2.0
            gap = 0.0 if x0 <= lx <= x1 else min(abs(x0 - lx), abs(x1 - lx))
            ly0, ly1 = sorted((ay, by))
            if gap > 3.0 * th or ly1 < y0 - 2 or ly0 > y1 + 2:
                continue
            if not (ly0 - 0.25 * (ly1 - ly0) <= cy <= ly1 + 0.25 * (ly1 - ly0)):
                continue
        out.append((length, horiz, (ax, ay), (bx, by)))
    return out


def _text_orientation(tb):
    """文字是竖排(True)、横排(False)，还是方框看不出(None)。"""
    w, h = tb[2] - tb[0], tb[3] - tb[1]
    if h > 1.6 * w:
        return True
    if w > 1.6 * h:
        return False
    return None


def calibrate(prims, items, thin):
    """反解 pt→mm 系数：尺寸线长度与圆径双重投票。

    单一证据都不可靠：只看圆会被重复孔和粗糙度数字骗到；只看尺寸线会撞上图框线。
    所以把两个证据放在一起打分——正确的系数应当同时让"尽量多的标注在文字旁边
    找到长度吻合的尺寸线"和"尽量多的不同圆径对上名义值"。

    items 为 [(标注, 文字框pt, 文本)]。返回 (k, source, 命中标注数)。
    source 为 "circles" 表示实测标定成功，"paper" 表示只能按纸面 1:1 出图。
    """
    per_ann = []
    for ann, tb, _text in items:
        n = _leading_value(ann.get("nominal") or ann.get("text"))
        if not n or n < 1.0:
            continue
        lens = [L for (L, _h, _p1, _p2) in _adjacent_lines(tb, prims, thin)]
        if lens:
            per_ann.append((n, lens))

    diams = _distinct_diameters(prims)
    big = sorted({v for v in (_leading_value(a.get("nominal") or a.get("text"))
                              for a, _tb, _t in items) if v and v >= 5.0})

    cands = set()
    for n, lens in per_ann:
        for L in lens:
            k = n / L
            if 0.2 <= k <= 15.0:
                cands.add(round(k, 3))
    for d in diams:
        for m in big:
            k = m / d
            if 0.2 <= k <= 15.0:
                cands.add(round(k, 3))
    if not cands:
        return MM_PER_PT_PAPER, "paper", 0

    best = None
    for k in sorted(cands):
        ann_hits, resid = 0, 0.0
        for n, lens in per_ann:
            tol = max(0.01 * n, 0.05)
            err = min(abs(L * k - n) for L in lens)
            if err <= tol:
                ann_hits += 1
                resid += err / max(n, 1e-6)
        circ_hits = 0
        for d in diams:
            v = d * k
            if not big:
                break
            m = min(big, key=lambda x: abs(x - v))
            if abs(v - m) <= max(0.006 * m, 0.05):
                circ_hits += 1
        score = (ann_hits, circ_hits, -resid)
        if best is None or score > best[0]:
            best = (score, k, ann_hits, circ_hits)

    if not best:
        return MM_PER_PT_PAPER, "paper", 0
    _score, k, ann_hits, circ_hits = best
    need = max(4, int(0.3 * len(per_ann)))
    if not (ann_hits >= need and (circ_hits >= 2 or ann_hits >= 2 * need)):
        return MM_PER_PT_PAPER, "paper", ann_hits

    # 精修：按命中的 (名义值, 线长) 做最小二乘，把 0.2% 的系统偏差压掉，
    # 这样后面建出来的标注读数才和图上写的数字真正对得上。
    num, den = 0.0, 0.0
    for n, lens in per_ann:
        tol = max(0.01 * n, 0.05)
        L = min(lens, key=lambda x: abs(x * k - n))
        if abs(L * k - n) <= tol:
            num += n * L
            den += L * L
    if den > 0:
        k = num / den
    return k, "circles", ann_hits


CJK_RE = re.compile(r"[\u4e00-\u9fff]")

TOL_PM_RE = re.compile(r"±\s*([0-9]+(?:\.[0-9]+)?)")
TOL_ASYM_RE = re.compile(r"([+\-]\s*[0-9]*\.?[0-9]+)\s*/\s*([+\-]?\s*[0-9]*\.?[0-9]+)")


def _tol_from_text(text):
    """从图上文字里读出公差。

    38±0.03        → (0.03, 0.03)
    112+0.3/+0.1   → (0.3, 0.1)
    112+0.3/0      → (0.3, 0.0)
    这条流程拿到的公差只在文字里（没有独立的上下偏差字段），不解析就等于把
    公差丢成图上的死字，属性面板里也看不到。
    """
    s = str(text or "")
    m = TOL_ASYM_RE.search(s)
    if m:
        tp, tm = _tol_values(m.group(1), m.group(2))
        if tp or tm:
            return (tp, tm)
    m = TOL_PM_RE.search(s)
    if not m:
        return None
    try:
        v = float(m.group(1))
    except (TypeError, ValueError):
        return None
    if v <= 0 or v > 10:
        return None
    return (v, v)


def _looks_like_note(text):
    """含中文、角度或百分号的文本是说明/技术要求，不是尺寸。"""
    t = str(text or "")
    return bool(CJK_RE.search(t)) or "°" in t or "%" in t


FRAGMENT_RE = re.compile(r"^[\u4e00-\u9fff]$")


def _is_fragment(text):
    """OCR 把整行中文切成的单个字（"量""张""第"）。

    这种片段一旦替换掉原字形，图上就只剩一个字，还不如留着原始轮廓。
    """
    t = str(text or "").strip()
    return bool(FRAGMENT_RE.match(t))


def _ann_rot(ann):
    """标注文字的书写方向。

    OCR 的 rot 是"把图转过多少度才读成横排"：270 表示原文竖排自下而上，
    映射到 DXF 就是 90°；90 表示原文自上而下，对应 DXF 270°。
    多方向 OCR 偶尔会把横排读成竖排（一长条中文尤其容易），所以再用字框的
    长宽比纠一次：宽扁的框一定是横排，高窄的框一定是竖排。
    """
    try:
        r = int(ann.get("rot") or 0)
    except (TypeError, ValueError):
        r = 0
    if r % 360 == 270:
        rot = 90.0
    elif r % 360 == 90:
        rot = 270.0
    else:
        rot = 0.0
    bb = ann.get("bbox") or []
    if len(bb) == 4:
        w = abs(float(bb[2]) - float(bb[0]))
        h = abs(float(bb[3]) - float(bb[1]))
        if w > 1.6 * h:
            return 0.0
        if h > 1.6 * w and rot == 0.0:
            return 90.0
    return rot


def _mtext_anchor(tb, rot, page_h, k):
    """MTEXT 插入点：一律取文字自身左下角，再交给 attachment=7。

    旋转后字身朝上/朝下长，所以基线所在的边跟着换——竖排的文字基线是左右那条边。
    """
    x0, y0, x1, y1 = tb
    if abs(rot - 90.0) < 0.01:
        return (x1 * k, (page_h - y1) * k)
    if abs(rot - 270.0) < 0.01:
        return (x0 * k, (page_h - y0) * k)
    return (x0 * k, (page_h - y1) * k)


def _has_ext_lines(p1, p2, horiz, prims):
    """尺寸线两端必须各有尺寸界线穿过，否则就是撞上了别的线。

    这是把"长度碰巧对得上"的假尺寸挡掉的关键一道。
    """
    need_vert = horiz
    for q in (p1, p2):
        hit = False
        for p in prims:
            if p["kind"] != "line" or p["filled"]:
                continue
            (ax, ay), (bx, by) = p["pts"][0], p["pts"][-1]
            if math.hypot(bx - ax, by - ay) < 2.0:
                continue
            ang = math.degrees(math.atan2(by - ay, bx - ax)) % 180.0
            perp = abs(ang - 90.0) <= 3.0 if need_vert else (ang <= 3.0 or ang >= 177.0)
            if not perp:
                continue
            if need_vert:
                if abs(q[0] - (ax + bx) / 2.0) > 0.8:
                    continue
                lo, hi = sorted((ay, by))
                axis = q[1]
            else:
                if abs(q[1] - (ay + by) / 2.0) > 0.8:
                    continue
                lo, hi = sorted((ax, bx))
                axis = q[0]
            if lo - 0.8 <= axis <= hi + 0.8:
                hit = True
                break
        if not hit:
            return False
    return True


# ---------------------------------------------------------------- 标注重建

def _ann_bbox_pt(ann, px_per_pt):
    bb = ann.get("bbox") or []
    if len(bb) != 4:
        return None
    x1, y1, x2, y2 = [float(v) / px_per_pt for v in bb]
    return x1, y1, x2, y2


def _find_dim_span(tb, nominal, k, runs):
    """在串好的连续段里挑"长度和名义值吻合"的那条，作为尺寸线。

    两条硬约束，缺一条就会把文字挂到隔壁零件的尺寸线上：
      · 方向要对——竖排的数字配竖的尺寸线，横排的配横的；
      · 距离要近——尺寸线就在字的旁边（贴着字或隔一个字高），
        以前拿"文字框最大边长 × 1.6"当搜索半径，十几毫米外的一条线也能配上，
        结果 58.5 这种竖排尺寸被建成一条横跨半张图的横尺寸，红字全压在一起。
    """
    x0, y0, x1, y1 = tb
    thick = min(x1 - x0, y1 - y0)          # 文字的"厚度"：横排是字高，竖排是字宽
    window = max(4.0, 3.0 * thick)
    vertical = (y1 - y0) > 1.6 * (x1 - x0)
    horiz_text = (x1 - x0) > 1.6 * (y1 - y0)
    only = True if vertical else (False if horiz_text else None)
    tol = max(0.012 * nominal, 0.06)
    best = None
    for span, horiz, p1, p2 in _dim_candidates(tb, runs, window, only):
        err = abs(span * k - nominal)
        if err <= tol and (best is None or err < best[0]):
            best = (err, p1, p2, horiz)
    return best


def _has_ext_runs(p1, p2, horiz, runs):
    """尺寸线两端各要有尺寸界线穿过，否则只是撞上了一条长度相近的线。"""
    keys = runs["v"] if horiz else runs["h"]
    for q in (p1, p2):
        ok = False
        for key, lo, hi in keys:
            if abs((q[1] if horiz else q[0]) - key) > 1.2:
                continue
            if lo - 2.5 <= (q[0] if horiz else q[1]) <= hi + 2.5:
                ok = True
                break
        if not ok:
            return False
    return True


def _find_dim_line(tb, nominal, k, prims, thin):
    """在标注文字附近找尺寸线。

    返回 (误差, p1, p2, 水平?) 或 None。尺寸线被文字断开时，用共线两段的外端点。
    """
    x0, y0, x1, y1 = tb
    cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    tol = max(0.01 * nominal, 0.05)
    best = None

    for length, horiz, p1, p2 in _adjacent_lines(tb, prims, thin, _text_orientation(tb)):
        err = abs(length * k - nominal)
        if err <= tol * 3 and (best is None or err < best[0]):
            best = (err, p1, p2, horiz)
    if best is not None:
        return best

    # 尺寸线被文字打断：找共线两段，用外端点
    lines = [p for p in prims if p["kind"] == "line" and not p["filled"] and p["width"] <= thin]
    th = max(min(x1 - x0, y1 - y0), 1.0)
    orient = _text_orientation(tb)
    for horiz in (True, False):
        if horiz and orient is True:
            continue
        if not horiz and orient is False:
            continue
        groups = {}
        for p in lines:
            (ax, ay), (bx, by) = p["pts"][0], p["pts"][-1]
            ang = math.degrees(math.atan2(by - ay, bx - ax)) % 180.0
            ok = (ang <= 3.0 or ang >= 177.0) if horiz else abs(ang - 90.0) <= 3.0
            if not ok:
                continue
            key = round(((ay + by) / 2.0 if horiz else (ax + bx) / 2.0) * 2) / 2.0
            lo, hi = sorted((ax, bx)) if horiz else sorted((ay, by))
            groups.setdefault(key, []).append((lo, hi))
        for key, segs in groups.items():
            if len(segs) < 2:
                continue
            # 这一段必须就在文字旁边：竖排数字配横的尺寸线，几百毫米外也能"长度吻合"，
            # 那样建出来的尺寸线会横穿半张图，字也被搬到别处
            if horiz:
                gap = 0.0 if y0 <= key <= y1 else min(abs(y0 - key), abs(y1 - key))
            else:
                gap = 0.0 if x0 <= key <= x1 else min(abs(x0 - key), abs(x1 - key))
            if gap > 3.0 * th:
                continue
            segs.sort()
            for i in range(len(segs)):
                for j in range(i + 1, len(segs)):
                    lo = min(segs[i][0], segs[j][0])
                    hi = max(segs[i][1], segs[j][1])
                    span = hi - lo
                    if span <= 0:
                        continue
                    text_mid = cx if horiz else cy
                    if not (lo <= text_mid <= hi):
                        continue
                    err = abs(span * k - nominal)
                    if err > tol * 3:
                        continue
                    p1, p2 = ((lo, key), (hi, key)) if horiz else ((key, lo), (key, hi))
                    if best is None or err < best[0]:
                        best = (err, p1, p2, horiz)
    return best


def _find_circle_for(tb, nominal, k, prims, thin, radius_mode=False):
    """直径/半径标注：找尺寸吻合的圆，并要求有引线把文字和圆连起来。"""
    tol = max(0.01 * nominal, 0.05)
    x0, y0, x1, y1 = tb
    target = nominal if radius_mode else nominal
    cands = []
    for p in prims:
        if p["kind"] != "circle" or p["filled"]:
            continue
        size = p["radius"] * k * (1.0 if radius_mode else 2.0)
        if abs(size - target) <= tol:
            cands.append(p)
    if not cands:
        return None
    lines = [p for p in prims if p["kind"] == "line" and not p["filled"] and p["width"] <= thin]
    for c in cands:
        cx, cy = c["center"]
        r = c["radius"]
        for p in lines:
            (ax, ay), (bx, by) = p["pts"][0], p["pts"][-1]
            near_text = (x0 - 3 <= ax <= x1 + 3 and y0 - 3 <= ay <= y1 + 3) or \
                        (x0 - 3 <= bx <= x1 + 3 and y0 - 3 <= by <= y1 + 3)
            if not near_text:
                continue
            for (px, py) in ((ax, ay), (bx, by)):
                if abs(math.hypot(px - cx, py - cy) - r) <= max(0.06 * r, 0.6):
                    return c
    return None


def _arrow_tips(prims):
    """箭头尖：小的实心三角/细长填充块，取长轴两端各作一个候选尖。

    图纸导出成 PDF 后尺寸线常被切成上千段 1~2pt 的碎片，靠线长反推尺寸根本
    拼不出来；但箭头是实心的、形状完整，反而能把"标注点在哪"直接给出来。
    """
    tips = []
    for p in prims:
        if not p["filled"]:
            continue
        x0, y0, x1, y1 = p["bbox"]
        w, h = x1 - x0, y1 - y0
        long_side, short_side = max(w, h), min(w, h)
        if long_side < 1.6 or long_side > 24.0:
            continue
        if short_side < 0.6 or short_side > 0.75 * long_side:
            continue
        if w >= h:
            tips.append(((x1 + x0) / 2.0 + w / 2.0, (y0 + y1) / 2.0))
            tips.append(((x1 + x0) / 2.0 - w / 2.0, (y0 + y1) / 2.0))
        else:
            tips.append(((x0 + x1) / 2.0, (y0 + y1) / 2.0 + h / 2.0))
            tips.append(((x0 + x1) / 2.0, (y0 + y1) / 2.0 - h / 2.0))
    return tips


def _find_dim_by_arrows(tb, nominal, k, prims, tips):
    """用一对箭头尖反推标注点。尺寸线碎掉时这是唯一还站得住的证据。

    搜索半径按文字的厚度算，并且只认同方向的箭头对：以前按字框最大边长 ×2.2，
    竖排长串的半径有二十几毫米，能把半张图之外的箭头配成一对。
    """
    x0, y0, x1, y1 = tb
    cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    thick = max(min(x1 - x0, y1 - y0), 1.0)
    win = max(6.0, 3.0 * thick)
    orient = _text_orientation(tb)
    tol = max(0.012 * nominal, 0.06)
    best = None
    for a in tips:
        for b in tips:
            dx, dy = b[0] - a[0], b[1] - a[1]
            if abs(dx) <= 1.2 and abs(dy) >= 4.0:
                if orient is False:
                    continue
                horiz = False
                if not (min(a[1], b[1]) - 3 <= cy <= max(a[1], b[1]) + 3):
                    continue
                gap = abs((a[0] + b[0]) / 2.0 - cx)
                span = abs(dy)
                p1, p2 = (a[0], a[1]), (b[0], b[1])
            elif abs(dy) <= 1.2 and abs(dx) >= 4.0:
                if orient is True:
                    continue
                horiz = True
                if not (min(a[0], b[0]) - 3 <= cx <= max(a[0], b[0]) + 3):
                    continue
                gap = abs((a[1] + b[1]) / 2.0 - cy)
                span = abs(dx)
                p1, p2 = (a[0], a[1]), (b[0], b[1])
            else:
                continue
            if gap > win:
                continue
            err = abs(span * k - nominal)
            if err <= tol and (best is None or err < best[0]):
                best = (err, p1, p2, horiz)
    return best


def _drop_dim(doc, msp, dim):
    """删掉校验没通过的标注，连同它渲染出来的匿名块，避免留下错数字。"""
    block = None
    try:
        block = dim.dxf.get("geometry", None)
    except Exception:
        block = None
    try:
        msp.delete_entity(dim)
    except Exception:
        pass
    if block and block in doc.blocks:
        try:
            doc.blocks.delete_block(block)
        except Exception:
            pass


# ---------------------------------------------------------------- 主流程

def _annotations(job):
    state = job.get("annotation_state") or {}
    anns = state.get("gdt_dimensions")
    if not isinstance(anns, list) or not anns:
        anns = job.get("gdt_dimensions") or []
    return [a for a in anns if isinstance(a, dict)]


def _dec_of_tol(raw, value, has_tol):
    """公差写几位小数：原文写 0.05 就两位，不能按 "%.6f" 撑成六位。"""
    if not has_tol:
        return 2
    txt = str(raw or "").strip()
    if txt:
        m = re.search(r"\d+\.(\d+)", txt)
        if m:
            return max(len(m.group(1)), 1)
    s = ("%.10f" % abs(float(value))).rstrip("0")
    return max(len(s.split(".")[1]) if "." in s else 0, 1)


def _ink_box(prims, tb):
    """标注框里真实笔迹的包围盒（pt），永远不超出 OCR 框。

    OCR 的框比真笔迹略松；但框里常混进半截尺寸线/引线。所以只收"整段都在框内"
    的笔画，再和框求交——这样量出来的高度顶多是框高，不会冒出"巨号数字"。
    框里一个笔画都收不到（框偏了）就返回 None，上层退回按框高估。
    """
    x0, y0, x1, y1 = tb
    if (x1 - x0) <= 0.5 or (y1 - y0) <= 0.5:
        return None

    def union(pad):
        xs, ys = [], []
        for p in prims:
            px0, py0, px1, py1 = p["bbox"]
            if px0 < x0 - pad or px1 > x1 + pad or py0 < y0 - pad or py1 > y1 + pad:
                continue
            xs.extend((px0, px1))
            ys.extend((py0, py1))
        return xs, ys

    xs, ys = union(0.6)
    if len(xs) < 4:
        xs, ys = union(1.5)
    if len(xs) < 2:
        return None
    return (max(min(xs), x0), max(min(ys), y0), min(max(xs), x1), min(max(ys), y1))


def _cap_ratio(text):
    """实高 → 字号的换算系数。

    汉字几乎占满字身（约 0.90 em），数字和字母只有大写高（约 0.72 em）。
    量到的是笔迹实高，要反算回 MTEXT 的 char_height，就得按内容类型除一下，
    否则中文会被做小一成、数字会被做胖一成。
    """
    t = str(text or "")
    if not t:
        return 0.85
    cjk = sum(1 for ch in t if CJK_RE.match(ch))
    return 0.90 if cjk * 2 >= len(t) else 0.72


def _overlap_ratio(a, b):
    """a 有多大比例落在 b 里（0~1）。用来做"一个框包住另一个框"的抑制。"""
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    if ix <= 0 or iy <= 0:
        return 0.0
    area = (a[2] - a[0]) * (a[3] - a[1])
    return (ix * iy) / area if area > 1e-6 else 0.0


def add_primitive(msp, p, layer, to_dxf, k):
    attrs = {"layer": layer}
    if p["kind"] == "line":
        msp.add_line(to_dxf(p["pts"][0]), to_dxf(p["pts"][-1]), dxfattribs=attrs)
    elif p["kind"] == "circle":
        msp.add_circle(to_dxf(p["center"]), p["radius"] * k, dxfattribs=attrs)
    elif p["kind"] == "arc":
        center = to_dxf(p["center"])

        def angle(point):
            x, y = to_dxf(point)
            return math.degrees(math.atan2(y - center[1], x - center[0])) % 360

        start, end = (angle(point) for point in p["pts"])
        mid = angle(p.get("mid") or p["pts"][0])
        if (mid - start) % 360 > (end - start) % 360:
            start, end = end, start
        msp.add_arc(center, p["radius"] * k, start, end, dxfattribs=attrs)
    elif p["kind"] == "spline":
        ctrl = [to_dxf(q) for q in p["ctrl"]]
        try:
            msp.add_open_spline(ctrl, degree=3, dxfattribs=attrs)
        except Exception:
            pts = [to_dxf(q) for q in p["pts"]]
            if len(pts) >= 2:
                msp.add_lwpolyline(pts, dxfattribs=attrs)
    else:
        pts = [to_dxf(q) for q in p["pts"]]
        if len(pts) >= 2:
            msp.add_lwpolyline(pts, close=bool(p.get("closed")), dxfattribs=attrs)


def build(job, pdf_path, include_bubbles=True, rebuild_text=None):
    """生成 DXF。返回 (dxf_bytes, report)。

    rebuild_text: 是否把图上文字重建成可双击编辑的 MTEXT。
        None → 跟随 include_bubbles（气泡线重建，纯出图线不重建）。
        不重建时保留 PDF 里的原始字形轮廓——尺寸数字、标题栏、技术要求都按原样
        留在图里（它们是矢量曲线，能被选中、能编辑，只是改字要靠炸开）。
        这样打开就是完整图纸；如果走 OCR 重建而识别有偏差，反而会把原文毁掉。
    """
    if rebuild_text is None:
        rebuild_text = bool(include_bubbles)
    if rebuild_text and not include_bubbles:
        import cad_checked_export

        return cad_checked_export.build(job, pdf_path, _annotations(job), extract_prims,
                                        add_primitive, LAYERS)
    try:
        import pymupdf
    except ImportError:
        # 老版本 PyMuPDF 只有 fitz 这个名字；托管沙箱里装的是哪个版本不一定
        import fitz as pymupdf
    import ezdxf
    from ezdxf import units as ez_units

    doc_pdf = pymupdf.open(pdf_path)
    try:
        page = doc_pdf[0]
        prims = extract_prims(page)
        page_w, page_h = float(page.rect.width), float(page.rect.height)
    finally:
        doc_pdf.close()

    artifacts = job.get("page_artifacts") or [{}]
    disp_w = float(artifacts[0].get("width") or 0) or 1.0
    px_per_pt = disp_w / page_w if page_w else 1.0

    anns = _annotations(job)
    thin = _thin_limit(prims)

    # 先把标注框定下来：标定比例要用，框内的字形轮廓也要清掉（否则和真文字叠成重影）
    items = []
    for ann in anns:
        tb = _ann_bbox_pt(ann, px_per_pt)
        # ø 被 OCR 念成 0（"058.5±0.1"）的，先还原成 "Ø58.5±0.1"：
        # 这一处后面所有判断（是不是尺寸、要不要建直径标注）都靠它
        text = _fix_phi(str(ann.get("text") or "").strip())
        if tb and text:
            items.append((ann, tb, text))

    k, scale_source, hits = calibrate(prims, items, thin)

    # 字高要跟原图走，但不能全图一个数（以前固定 4.5mm，大字压小字）。
    # 量法分两类：
    #   · 横排/竖排规矩的框 —— 直接量框里笔迹的高度，准；
    #   · 斜排、方框（沿圆周的标注）—— 量出来的是对角线，会大两三倍，直接不用，
    #     退到全图中位字高。
    ink_box_by_id = {}
    boxh_by_id = {}
    ink_by_id = {}      # 笔迹高度（pt）；-1 表示这条量不准，别用
    inks = []
    for ann, tb, _t in items:
        rot = _ann_rot(ann)
        vertical = abs(rot - 90.0) < 0.01 or abs(rot - 270.0) < 0.01
        ib = _ink_box(prims, tb) or tb
        bw, bh = ib[2] - ib[0], ib[3] - ib[1]
        span = bw if vertical else bh
        aspect = (bw / bh) if bh > 0.5 else 0.0
        plausible = (aspect > 1.5) if not vertical else (aspect < 0.67)
        if not plausible or span <= 0.5:
            span = -1.0
        ink_box_by_id[id(ann)] = ib
        ink_by_id[id(ann)] = span
        boxh_by_id[id(ann)] = bh
        if span > 0:
            inks.append(span)
    inks.sort()
    med_h_pt = inks[int(len(inks) * 0.5)] if inks else 4.0
    text_h_mm = min(max(med_h_pt * k, 1.0), 8.0)
    char_mm = sorted(ink_by_id[id(a)] * k / max(_cap_ratio(t), 0.6)
                     for a, _tb, t in items if ink_by_id[id(a)] > 0)
    med_char_mm = char_mm[int(len(char_mm) * 0.5)] if char_mm else text_h_mm

    box_hs = sorted(v for v in boxh_by_id.values() if v > 0)
    med_box_h = box_hs[int(len(box_hs) * 0.5)] if box_hs else 0.0

    def char_height(ann, text):
        """这条文字的字号。

        工程图里字号是成体系的（尺寸 3.5、标题栏 2.5、标题 5），不是每条都不一样。
        所以这里用全图中位字高，只给"明显小一号的表格/标题栏格子"降一档——
        这样既跟得上原图比例，又不会因为某条量歪了冒出一个巨号。
        """
        bh = boxh_by_id.get(id(ann), med_box_h)
        if med_box_h and bh < 0.78 * med_box_h:
            return round(med_char_mm * 0.75, 3)
        return round(med_char_mm, 3)

    def width_factor(run_len_mm, em, ch_mm):
        """按原图这串字的实际长度反算宽度因子。

        原图用的是窄体工程字，同高的黑体要宽三成，直接排过去就压到邻居身上；
        但靠"缩字号"来防溢出，整片字就比原图小了两三成。
        改成高度不动、宽度收窄：两个方向都跟得上原图。0.55 是下限，再窄就不像字了。
        """
        want = em * ch_mm
        if want <= 0.2 or run_len_mm <= 0.2:
            return 1.0
        return round(min(max(run_len_mm / want, 0.55), 1.05), 2)

    def factor_for(ann, tb, text, ch_mm):
        rot = _ann_rot(ann)
        vertical = abs(rot - 90.0) < 0.01 or abs(rot - 270.0) < 0.01
        ib = ink_box_by_id.get(id(ann)) or tb
        run_len = ((ib[3] - ib[1]) if vertical else (ib[2] - ib[0])) * k
        em = sum(1.0 if CJK_RE.match(ch) else 0.55 for ch in text) or 1.0
        # 汉字本来就是全角的，原图和黑体一样宽——给中文也压宽度因子会把人写成瘦子。
        # 只有纯数字/符号串才收窄（那才是原图窄体工程字和黑体差最多的地方）。
        if CJK_RE.search(text):
            return 1.0
        return width_factor(run_len, em, ch_mm)

    # 只跳过真正的多行段落/表格块：既不建文字也不清轮廓，保持原图样子。
    # 两行高的公差框（如 090JS6(±0.011)）不能跳——那正是最该建成原生标注的尺寸，
    # 跳了就丢了公差属性。
    render_items = []
    skipped = []
    dropped_boxes = []  # 被包含抑制吃掉的框：字形也要一起清，否则重影还在
    candidates = []
    for ann, tb, text in items:
        bh = tb[3] - tb[1]
        tall = bh > 6.0 * med_h_pt
        para = _looks_like_note(text) and bh > 2.5 * med_h_pt
        if tall or para:
            skipped.append(text)
            continue
        candidates.append((ann, tb, text))

    # OCR 常把同一处文字吐两遍（"第" 和 "共1张第1张"、"未注圆角R2" 和整行）。
    # 旧逻辑用 IoU>0.6 去重，长短不一的两个框永远过不了阈值，两句话就原地叠成重影。
    # 改成"长句优先 + 包含抑制"：文字多的先占位，被它盖掉大半的短框一律丢。
    for ann, tb, text in sorted(candidates, key=lambda x: -len(x[2])):
        covered = False
        key = re.sub(r"\s+", "", text)
        for _a2, tb2, _t2 in render_items:
            if _overlap_ratio(tb, tb2) > 0.55 or _overlap_ratio(tb2, tb) > 0.55:
                covered = True
                break
            # 同一句话被 OCR 吐了两遍、只差半个字位置：同一个地方算重复。
            # 位置差得远的照样保留——粗糙度 0.8、圆角 R4 本来就重复出现很多次。
            if re.sub(r"\s+", "", _t2) == key:
                dx = abs((tb[0] + tb[2]) / 2 - (tb2[0] + tb2[2]) / 2)
                dy = abs((tb[1] + tb[3]) / 2 - (tb2[1] + tb2[3]) / 2)
                if dx < 2.2 * (tb[3] - tb[1]) and dy < 1.2 * (tb[3] - tb[1]):
                    covered = True
                    break
        if covered:
            dropped_boxes.append(tb)
            continue
        render_items.append((ann, tb, text))

    # 可编辑模式：正文重建为 MTEXT（双击即可改字）；切碎的中文碎片留着原字形，
    # 换成 MTEXT 只会剩一个字，还不如不动。保真模式则全部保留原字形。
    # 形位公差框（OCR 连读成 "00.05BA"）和标题栏整块也不重建：前者是错字 + 巨号，
    # 后者是表格，逐格重建只会更乱。这两类连字形都不上色，保持原图的黑字。
    mtext_items, keep_items = [], []
    plain_keep = set()      # 保留原样、不换图层的（公差框 / 标题栏）
    for ann, tb, text in render_items:
        if not rebuild_text or _is_fragment(text):
            keep_items.append((ann, tb, text))
        elif _is_frame_text(text):
            keep_items.append((ann, tb, text))
            plain_keep.add(id(ann))
        elif _in_block(tb, page_w, page_h):
            keep_items.append((ann, tb, text))
            plain_keep.add(id(ann))
        else:
            mtext_items.append((ann, tb, text))

    # 诚实闸门：OCR 有时把一串数字念长（"37.6±0.05" 读成 "37.6±0.05000"）。
    # 这种串按真实字高排出来会比原笔迹宽三成以上，画上去就是一行字压满半张图。
    # 遇到就退回原字形——图上不能出现错字，"能不能双击改"排在这条后面。
    kept_overflow = []
    overflow_ids = set()
    overflow_items = []
    if rebuild_text:
        keep_mt = []
        for ann, tb, text in mtext_items:
            r = _ann_rot(ann)
            vertical = abs(r - 90.0) < 0.01 or abs(r - 270.0) < 0.01
            run_box = ((tb[3] - tb[1]) if vertical else (tb[2] - tb[0])) * k
            em = sum(1.0 if CJK_RE.match(ch) else 0.55 for ch in text) or 1.0
            ch_mm = char_height(ann, text)
            need = em * ch_mm
            # 这串字按算出来的字号排，宽度得和 OCR 的框对得上；对不上说明
            # 要么字高量歪了，要么字串被念长了（"37.6±0.05" → "37.6±0.05000"）。
            # 这时不重建，保留原字形 —— 图上宁可不给改，也不能多出错误的一行字。
            # 短串（"42.5"、"A"、单个符号）没几个字，按框缩一点就够，一律重建。
            # 长串才可能被 OCR 念长：算出来要塞进原框还得缩到七折以下，
            # 说明字串本身不对（多读了几个 0），这时保留原字形。
            fit_h = (run_box / em) if em else 0.0
            # 公差被读成三四位小数（"±0.05000"）是最典型的一种念长，专门认一下
            tol_junk = re.search(r"[±\u00b1]\s*[+\-]?\d*[.,]\d{3,}", text) is not None
            if len(text) >= 6 and run_box > 0.4 and (
                    fit_h < 0.6 * ch_mm or tol_junk):
                kept_overflow.append({"text": text, "need_mm": round(need, 2),
                                      "box_mm": round(run_box, 2)})
                keep_items.append((ann, tb, text))
                overflow_ids.add(id(ann))
                overflow_items.append((ann, tb, text))
                continue
            keep_mt.append((ann, tb, text))
        mtext_items = keep_mt

    # 纯出图模式：不重建文字，也就不要清字形轮廓。比例标定已经用完 items，这里可以放下。
    if not rebuild_text:
        skipped = [text for _a, _tb, text in render_items]
    # 闸门挡下来的那批：不建 MTEXT，但仍要进标注循环——尺寸该建原生 DIMENSION
    # 的照建（那是拖动夹点就重算的正路），只是不再叠一层文字上去。
    items = mtext_items + overflow_items

    doc = ezdxf.new("R2010", setup=True)
    doc.units = ez_units.MM
    doc.header["$INSUNITS"] = 4
    for name, color, lw, desc in LAYERS:
        if name not in doc.layers:
            layer = doc.layers.add(name, color=color, lineweight=lw)
            try:
                layer.description = desc
            except Exception:
                pass
    if CN_STYLE not in doc.styles:
        doc.styles.add(CN_STYLE, font="simhei.ttf")
    width_styles = {}

    def width_style(wf):
        """按宽度因子取一个文字样式，同因子的共用。

        不用 MTEXT 的 \\W 内联码：那样文字内容里会混进控制符，别的程序读 DXF
        拿到的是 "{\\W0.62;25.1}"，不是图上的字。样式宽度因子是干净的。
        """
        q = min(max(int(round(wf * 20)) / 20.0, 0.55), 1.0)
        if abs(q - 1.0) < 0.01:
            return CN_STYLE
        name = "CN_W%02d" % int(round(q * 100))
        if name not in width_styles:
            if name not in doc.styles:
                st = doc.styles.add(name, font="simhei.ttf")
                try:
                    st.dxf.width = q
                except Exception:
                    pass
            width_styles[name] = name
        return name
    dimstyle = doc.dimstyles.add(DIMSTYLE) if DIMSTYLE not in doc.dimstyles else doc.dimstyles.get(DIMSTYLE)
    dimstyle.dxf.dimtxsty = CN_STYLE
    dimstyle.dxf.dimscale = 1.0
    # 小数分隔符必须是 "."：某些查看器/模板默认带 ","，尺寸会显示成 "52,2"
    try:
        dimstyle.dxf.dimdsep = 46
    except Exception:
        pass
    dimstyle.dxf.dimlfac = 1.0
    dimstyle.dxf.dimtad = 1
    dimstyle.dxf.dimtih = 0
    dimstyle.dxf.dimtoh = 0
    # 尺寸的线、界线、文字全部跟随尺寸层颜色（ByLayer 之外再显式给一次，
    # 免得某些查看器把尺寸样式里的默认色当成"不随层"显示成白色）
    dim_color = next(c for n, c, _lw, _d in LAYERS if n == L_DIM)
    dimstyle.dxf.dimclrd = dim_color
    dimstyle.dxf.dimclre = dim_color
    dimstyle.dxf.dimclrt = dim_color

    msp = doc.modelspace()

    def to_dxf(pt):
        return (pt[0] * k, (page_h - pt[1]) * k)

    report = {
        "scale_mm_per_pt": round(k, 6),
        "scale_source": scale_source,
        "scale_matches": hits,
        "text_height_mm": round(text_h_mm, 3),
        "geometry": {"line": 0, "poly": 0, "arc": 0, "circle": 0},
        "dimensions": [], "notes": [], "downgraded": [], "skipped": [], "warnings": [],
        "kept_overflow": kept_overflow,
    }
    report["skipped"] = skipped
    report["text_mode"] = "rebuilt" if rebuild_text else "original"
    report["editable"] = {"native_dims": 0, "mtext": 0, "kept_glyph": len(keep_items),
                          "kept_overflow": len(kept_overflow)}
    report["layers"] = [{"name": n, "color": c, "lineweight": lw, "desc": d}
                        for n, c, lw, d in LAYERS]
    report["layer_texts"] = {L_DIM: 0, L_NOTE: 0}
    if scale_source != "circles":
        report["warnings"].append(
            "比例未用圆特征标定上（命中 %d 处），按纸面 1:1 出图；"
            "尺寸仍逐个实测复核，对不上图上数字的一律保留为文字。" % hits)

    # ---- 标注框定下来：框内的字形轮廓必须清掉，否则原字形（白）和新 MTEXT（红/青）
    # 会叠成重影；更糟的是那些"白数字"留在轮廓层上，关掉 04_DIM 照样看得见，
    # 观感上就是"没分层"。清的范围就用上面量到的笔迹盒，和文字落点完全一致。
    kill_boxes = []
    for _a, tb, _t in list(items) + [(None, b, "") for b in dropped_boxes]:
        ib = ink_box_by_id.get(id(_a)) if _a is not None else None
        if not ib:
            ib = _ink_box(prims, tb)
        if ib:
            kill_boxes.append((ib[0] - 1.0, ib[1] - 1.0, ib[2] + 1.0, ib[3] + 1.0))

    # 没重建的文字：字形原样留着（位置和字号都是原图的），但按角色换到对应图层。
    # 这样"关掉尺寸层"对它们也有效——分层不能只对重建过的文字生效。
    # 只给"正常大小"的文字框上色：OCR 偶尔把整段/整格框进来，那个框里是轮廓线，
    # 跟着染色就会把零件线刷成青色。
    glyph_max_pt = 2.6 * med_char_mm / k if k else 10.0
    kept_zones = []
    for ann, _tb, text in keep_items:
        if id(ann) in plain_keep:
            continue
        ib = ink_box_by_id.get(id(ann))
        if not ib:
            continue
        if max(ib[2] - ib[0], ib[3] - ib[1]) > 8.0 * med_char_mm / k:
            continue
        kept_zones.append((ib, L_DIM if _is_dim_value_text(text) else L_NOTE))

    def is_glyph(p):
        """落在某个笔迹盒里的小图元 = 那个标注的字形轮廓。"""
        x0, y0, x1, y1 = p["bbox"]
        w, h = x1 - x0, y1 - y0
        if w * h <= 0:
            # 纯水平/纯竖直的线段包围盒厚度是 0，面积比恒为 0，按下面的判据永远
            # 清不掉——字里的横竖笔画就全留在纸上，和新字叠成重影。改用端点判断。
            pts = p.get("pts") or []
            if not pts:
                return False
            ends = ((pts[0][0], pts[0][1]), (pts[-1][0], pts[-1][1]))
            for bx0, by0, bx1, by1 in kill_boxes:
                if all(bx0 - 0.6 <= ex <= bx1 + 0.6 and by0 - 0.6 <= ey <= by1 + 0.6
                       for ex, ey in ends):
                    return True
            return False
        for bx0, by0, bx1, by1 in kill_boxes:
            if w > 1.2 * (bx1 - bx0) or h > 1.2 * (by1 - by0):
                continue
            ix = max(0.0, min(x1, bx1) - max(x0, bx0))
            iy = max(0.0, min(y1, by1) - max(y0, by0))
            if ix <= 0 or iy <= 0:
                continue
            if (ix * iy) / (w * h) >= 0.8:
                return True
        return False

    # ---- 几何
    for p in prims:
        if kill_boxes and is_glyph(p):
            continue
        layer = L_FILL if p["filled"] else (L_OUTLINE if p["width"] > thin else L_DETAIL)
        if kept_zones:
            gx = (p["bbox"][0] + p["bbox"][2]) / 2.0
            gy = (p["bbox"][1] + p["bbox"][3]) / 2.0
            gm = max(p["bbox"][2] - p["bbox"][0], p["bbox"][3] - p["bbox"][1])
            for zb, zl in (kept_zones if gm <= glyph_max_pt else ()):
                if zb[0] - 1.5 <= gx <= zb[2] + 1.5 and zb[1] - 1.5 <= gy <= zb[3] + 1.5:
                    layer = zl
                    break
        add_primitive(msp, p, layer, to_dxf, k)
        report["geometry"][p["kind"]] = report["geometry"].get(p["kind"], 0) + 1

    # ---- 标注
    tips = _arrow_tips(prims)
    runs = _collinear_runs(prims, thin)
    for ann, tb, text in items:
        nominal = _leading_value(ann.get("nominal") or text) or _num(ann.get("nominal"))
        cat = str(ann.get("category") or "").lower()
        bubble = ann.get("bubble_number")
        dimtp, dimtm = _tol_values(ann.get("upper"), ann.get("lower"))
        has_tol = bool(ann.get("upper") or ann.get("lower"))
        if not has_tol:
            # 图上的公差是写在文字里的（38±0.03），解析出来才能进尺寸的属性
            parsed = _tol_from_text(text)
            if parsed:
                dimtp, dimtm = parsed
                has_tol = True

        made = False
        reason = ""
        if _looks_like_note(text):
            reason = "说明性文字"
        elif not nominal or nominal < 0.5:
            reason = "非数值标注"
        elif cat not in ("linear", "diameter", "radius"):
            reason = "该类型不建尺寸"
        elif not _is_dim_text(text):
            reason = "不是纯尺寸文字（代号/螺纹/倒角）"
        else:
            if cat == "linear":
                found = _find_dim_span(tb, nominal, k, runs)
                if found and not _has_ext_runs(found[1], found[2], found[3], runs):
                    found = None
                    reason = "尺寸线两端没有尺寸界线"
                if not found:
                    found = _find_dim_line(tb, nominal, k, prims, thin)
                    if found and not _has_ext_runs(found[1], found[2], found[3], runs):
                        found = None
                if not found:
                    # 尺寸线被导出成上千段碎片时，箭头尖是唯一可靠的标注点
                    pair = _find_dim_by_arrows(tb, nominal, k, prims, tips)
                    if pair:
                        found = pair
                        reason = ""
                    elif not reason:
                        reason = "未找到长度吻合的尺寸线或箭头"
                if not found:
                    reason = reason or "未找到长度吻合的尺寸线或箭头"
                else:
                    err, p1, p2, horiz = found
                    # 公差显示几位小数，按原文（0.05 → 两位）来。
                    # 以前这里用 "%.6f" 兜底，公差被排成 0.050000，尺寸串一下子长一倍，
                    # 画面上的"数字又长又叠"有一半是这么来的。
                    tol_dec = _dec_of_tol(ann.get("upper") or ann.get("lower"), dimtp, has_tol)
                    ch_mm = max(char_height(ann, text), 0.9)
                    override = {
                        "dimtxt": round(ch_mm, 3),
                        "dimdec": _decimals(text),
                        "dimtdec": min(tol_dec, 3),
                        "dimtmove": 1,
                        # 尺寸文字也用同一个宽度因子，否则尺寸层比标注层宽三成
                        "dimtfac": factor_for(ann, tb, text, ch_mm),
                        "dimtih": 0,
                        "dimtoh": 0,
                    }
                    if has_tol:
                        override.update({"dimtol": 1, "dimtp": dimtp, "dimtm": dimtm})
                    # 尺寸线摆在哪：原图的尺寸线是引到零件外面、贴着数字的。
                    # 以前拿 p1/p2（两个界线原点）的中点当 base，尺寸线正好压在
                    # 被测的那条轮廓线上，整片区域看着全是红线穿过零件。
                    # 改成用这条文字在原图上的位置当 base，尺寸线就回到外面。
                    ib = ink_box_by_id.get(id(ann)) or tb
                    base_pt = ((ib[0] + ib[2]) / 2.0, (ib[1] + ib[3]) / 2.0)
                    # 有个 Ø 前缀的，尺寸文字不能只用 "<>"：那样只显示测量值，
                    # 直径符号就丢了。写成 "Ø<>" 保留前缀，读数仍由标注点算。
                    dpre = "Ø" if text[:1] in ("Ø", "Φ", "⌀", "φ") else ""
                    ovr = msp.add_linear_dim(
                        base=to_dxf(base_pt),
                        p1=to_dxf(p1), p2=to_dxf(p2),
                        angle=0.0 if horiz else 90.0,
                        text=(dpre + "<>"), dimstyle=DIMSTYLE, override=override,
                        dxfattribs={"layer": L_DIM})
                    ovr.render()
                    dim = ovr.dimension
                    # 文字摆回原图那个位置：默认它会贴在尺寸线中间，密集区里
                    # 十几条尺寸的字全叠在一条竖线上，看着就是"一团红字"。
                    try:
                        dim.dxf.text_midpoint = to_dxf(
                            ((ib[0] + ib[2]) / 2.0, (ib[1] + ib[3]) / 2.0))
                        dim.dxf.dimtype = int(dim.dxf.dimtype) | 128
                    except Exception:
                        pass
                    try:
                        measured = float(dim.get_measurement())
                    except Exception:
                        measured = None
                    if measured is not None and _display_matches(measured, text):
                        report["dimensions"].append({
                            "bubble": bubble, "text": text, "nominal": nominal,
                            "measured": round(measured, 4), "kind": "linear"})
                        made = True
                    else:
                        _drop_dim(doc, msp, dim)
                        reason = "实测值与图上数字不符"
            else:
                radius_mode = (cat == "radius")
                circ = _find_circle_for(tb, nominal, k, prims, thin, radius_mode=radius_mode)
                if not circ:
                    reason = "未找到尺寸吻合且有引线的圆"
                else:
                    c = to_dxf(circ["center"])
                    r = circ["radius"] * k
                    override = {"dimtxt": round(max(char_height(ann, text), 0.9), 3),
                                "dimdec": _decimals(text), "dimtdec": 2,
                                "dimtfac": factor_for(
                                    ann, tb, text, max(char_height(ann, text), 0.9))}
                    if has_tol:
                        override.update({"dimtol": 1, "dimtp": dimtp, "dimtm": dimtm})
                    if radius_mode:
                        ovr = msp.add_radius_dim(
                            center=c, radius=r, angle=45.0, text="<>",
                            dimstyle=DIMSTYLE, override=override,
                            dxfattribs={"layer": L_DIM})
                    else:
                        ovr = msp.add_diameter_dim(
                            center=c, radius=r, angle=45.0, text="<>",
                            dimstyle=DIMSTYLE, override=override,
                            dxfattribs={"layer": L_DIM})
                    ovr.render()
                    dim = ovr.dimension
                    try:
                        measured = float(dim.get_measurement())
                    except Exception:
                        measured = None
                    expect = nominal
                    if measured is not None and _display_matches(measured, text):
                        report["dimensions"].append({
                            "bubble": bubble, "text": text, "nominal": nominal,
                            "measured": round(measured, 4),
                            "kind": "radius" if radius_mode else "diameter"})
                        made = True
                    else:
                        _drop_dim(doc, msp, dim)
                        reason = "实测值与图上数字不符"

        if made:
            continue
        if id(ann) in overflow_ids:
            continue

        # 文字方向要跟着原图走，否则竖排尺寸会横着压在零件上
        rot = _ann_rot(ann)
        vertical = abs(rot - 90.0) < 0.01 or abs(rot - 270.0) < 0.01
        # 落点用笔迹盒（不是 OCR 框）：OCR 框偏半个字，照着它摆就会歪到邻居身上
        ib = ink_box_by_id.get(id(ann)) or tb
        run_len = ((ib[3] - ib[1]) if vertical else (ib[2] - ib[0])) * k
        em = sum(1.0 if CJK_RE.match(ch) else 0.55 for ch in text) or 1.0
        # 字高按这条文字自己的实测笔画高度走（不再全图 4.5）。
        # 只上两道保险：不低于 1mm（再小在 CAD 里糊成一片），
        # 不超过全图中位的 1.35 倍（个别框被尺寸线撑大，会量出巨号）。
        ink_mm = char_height(ann, text)
        note_h = min(max(ink_mm, 1.0), 1.35 * med_char_mm)
        # 宽度：原图用的是窄体工程字（gbenor 那一路），同高的黑体要宽三成，
        # 直接排过去就压到邻居身上——以前靠"缩字号"来防溢出，结果整片字比原图
        # 小了两三成（中位只有 0.74 倍），看着就是"字高没跟缩放走"。
        # 现在高度照实测、宽度用 MTEXT 的 \W 宽度因子收回去，两个方向都对得上。
        wf = factor_for(ann, tb, text, note_h)
        # 尺寸数字进尺寸层，说明文字进标注层：两层不同颜色，关掉一层就能分开看
        note_layer = L_DIM if _is_dim_value_text(text) else L_NOTE
        msp.add_mtext(text, dxfattribs={
            "layer": note_layer, "style": width_style(wf), "char_height": note_h,
            # 宽度给 0 = 不自动换行：按原框宽折行会把长句压成好几层叠在一起
            "width": 0,
            "insert": _mtext_anchor(ib, rot, page_h, k),
            "rotation": rot,
            "attachment_point": 7,
        })
        report["notes"].append({"bubble": bubble, "text": text,
                                "layer": note_layer,
                                # 字高和落点也写进报告：出图后要能逐条核对
                                # "这个字的字号跟原图差多少"，不能只靠肉眼看
                                "height_mm": round(note_h, 3),
                                "rotation": rot,
                                "at": [round(v, 1) for v in _mtext_anchor(ib, rot, page_h, k)],
                                "ink_mm": round(ink_mm, 3)})
        report["layer_texts"][note_layer] = report["layer_texts"].get(note_layer, 0) + 1
        if nominal and cat in ("linear", "diameter", "radius") and not _looks_like_note(text):
            report["downgraded"].append({"bubble": bubble, "text": text,
                                         "reason": reason or "未找到可验证的尺寸线/圆"})

    # ---- 气泡号
    if include_bubbles:
        positions = (job.get("annotation_state") or {}).get("bubble_positions") or {}
        for ann in anns:
            num = ann.get("bubble_number")
            tb = _ann_bbox_pt(ann, px_per_pt)
            if not num or not tb:
                continue
            pos = positions.get(str(num)) or {}
            try:
                x_pct = float(pos.get("xPercent"))
                y_pct = float(pos.get("yPercent"))
                anchor = (x_pct * page_w, y_pct * page_h)
            except (TypeError, ValueError):
                anchor = (tb[2] + (tb[3] - tb[1]) * 0.9, tb[1] - (tb[3] - tb[1]) * 0.9)
            r_mm = min(max((tb[3] - tb[1]) * k * 0.9, 1.2), 3.0)
            c = to_dxf(anchor)
            msp.add_circle(c, r_mm, dxfattribs={"layer": L_BUBBLE})
            msp.add_text(str(num), dxfattribs={
                "layer": L_BUBBLE, "style": CN_STYLE, "height": r_mm * 1.0,
                "insert": (c[0] - r_mm * 0.55 * len(str(num)) * 0.5, c[1] - r_mm * 0.5),
            })

    report["editable"] = {
        "native_dims": len(report["dimensions"]),
        "mtext": len(report["notes"]),
        "kept_glyph": len(keep_items),
        "downgraded": len(report["downgraded"]),
        "dim_text": report["layer_texts"].get(L_DIM, 0),
        "note_text": report["layer_texts"].get(L_NOTE, 0),
    }

    stream = io.StringIO()
    doc.write(stream)
    return stream.getvalue().encode("utf-8"), report


def filename(job):
    stem = str(job.get("original_filename") or "drawing")
    stem = re.sub(r"\.[^.]+$", "", stem)
    stem = re.sub(r'[\\/:*?"<>|]+', "_", stem).strip() or "drawing"
    import datetime
    return "%s_CAD_%s.dxf" % (stem[:80], datetime.date.today().strftime("%Y%m%d"))
