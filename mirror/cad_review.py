"""Validate reviewed dimension choices against the original PDF geometry."""

from math import hypot, isclose, isfinite
import re
from statistics import mean

from cad_dimension_evidence import Geometry, _bearing, parse


def point(value, page):
    if (not isinstance(value, (tuple, list)) or len(value) != 2
            or not all(isinstance(x, (int, float)) and not isinstance(x, bool) and isfinite(x) for x in value)):
        raise ValueError("请在原图上选取有效测量点。")
    x, y = value
    if not (0 <= x <= page.width and 0 <= y <= page.height):
        raise ValueError("测量点超出了原图范围。")
    return float(x), float(y)


def label_box(value, page):
    if not isinstance(value, (tuple, list)) or len(value) != 4:
        raise ValueError("请框选原图中该尺寸的文字。")
    x0, y0 = point(value[:2], page)
    x1, y1 = point(value[2:], page)
    x0, x1 = sorted((x0, x1))
    y0, y1 = sorted((y0, y1))
    if min(x1 - x0, y1 - y0) < .3 or max(x1 - x0, y1 - y0) > 120:
        raise ValueError("请只框选这条尺寸的数字、公差和单位符号。")
    return x0, y0, x1, y1


def _distance(p, q):
    return hypot(p[0] - q[0], p[1] - q[1])


def _segment_point(p, a, b):
    dx = b[0] - a[0]
    dy = b[1] - a[1]
    length = dx * dx + dy * dy
    if not length:
        return a
    t = max(0., min(1., ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / length))
    return a[0] + t * dx, a[1] + t * dy


def _snap(p, primitives):
    best_vertex = None
    best_line = None
    for primitive in primitives:
        if primitive["filled"]:
            continue
        kind = primitive["kind"]
        points = list(primitive["pts"])
        if kind in ("circle", "arc"):
            points.append(primitive["center"])
        for candidate in points:
            distance = _distance(p, candidate)
            if distance <= .8 and (best_vertex is None or distance < best_vertex[0]):
                best_vertex = distance, tuple(candidate)
        if kind == "line":
            foot = _segment_point(p, points[0], points[-1])
            distance = _distance(p, foot)
            if distance <= 2 and (best_line is None or distance < best_line[0]):
                best_line = distance, foot
    best = best_vertex or best_line
    if best is None:
        raise ValueError("选点未靠近原图矢量几何，请放大后点在实际轮廓或尺寸界线上。")
    return best[1]


def _scale(anchors, page, primitives, witness, text_box):
    if not isinstance(anchors, list) or len(anchors) != 2:
        raise ValueError("请先在同一视图校准两个独立的已知尺寸。")
    values = []
    authoring_points = []
    for anchor in anchors:
        if not isinstance(anchor, dict):
            raise ValueError("比例基准格式有误。")
        value = anchor.get("value")
        pair = anchor.get("points")
        if (not isinstance(value, (float, int)) or isinstance(value, bool) or not isfinite(value) or value <= 0
                or not isinstance(pair, list) or len(pair) != 2):
            raise ValueError("两个比例基准都须包含真实长度和两个原图测量点。")
        a, b = [_snap(point(p, page), primitives) for p in pair]
        span = _distance(a, b)
        if span <= 1:
            raise ValueError("比例基准的两个测量点必须分开。")
        values.append(value / span)
        authoring_points.append({a, b})
    if authoring_points[0] == authoring_points[1]:
        raise ValueError("两个比例基准需要使用不同的测量跨度。")
    if set(witness) in authoring_points:
        raise ValueError("不能用当前尺寸本身校准比例。")
    if not isclose(*values, rel_tol=.002):
        raise ValueError("两个比例基准推得的视图比例不一致。")
    envelope = max(_distance(a, b) for pair in authoring_points for a in pair for b in pair)
    center = ((text_box[0] + text_box[2]) / 2, (text_box[1] + text_box[3]) / 2)
    if min(_distance(center, p) for pair in authoring_points for p in pair) > envelope * 2.5:
        raise ValueError("比例基准离这条标注过远，请在同一视图内重选。")
    return mean(values)


def reviewed_readout(text):
    """Keep reference brackets, fit codes and repeat counts as CAD formatting."""
    if not isinstance(text, str) or not 0 < len(text) <= 110:
        return None, None
    raw = "".join(text.split())
    reference = raw.startswith("(") and raw.endswith(")")
    if reference:
        raw = raw[1:-1]
    repeated = ""
    if parse(raw) is None:
        count = re.match(r"^(\d{1,3})([-×xX])(.+)", raw)
        if count and re.match(r"^(?:[ØΦφ⌀Rr]|.*°)", count[3]):
            repeated = count[1] + count[2]
            raw = count[3]
    fit_code = ""
    fit = re.match(r"^([ØΦφ⌀]?\d+(?:[.,]\d+)?)([A-Za-z]{1,2}\d{1,2})(?=[+−\-±]|$)", raw)
    if fit:
        fit_code = fit[2]
        raw = fit[1] + raw[fit.end():]
    spec = parse(raw)
    if spec is None:
        return None, None
    caption = repeated + "<>" + fit_code
    if reference:
        caption = "(" + caption + ")"
    return spec, caption


def checked_dimension(decision, item, inferred, page, primitives, auto_scale=None):
    text = decision.get("text")
    spec, caption = reviewed_readout(text)
    if spec is None:
        raise ValueError("请按原图录入完整尺寸，例如 38±0.03、45°、Ø65-0.05/-0.08 或 R4。")
    box = label_box(decision.get("box") or item["bbox_pt"], page)
    center = ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)
    layout = decision.get("layout") or "source"
    wanted = "radial" if spec.kind in ("diameter", "radius") else spec.kind
    if layout == "source":
        if inferred is None or inferred.kind != wanted:
            raise ValueError("这条尺寸没有唯一的原图测量点，请手动在原图上选点。")
        shape = inferred
    else:
        count = 3 if spec.kind == "angular" else 2
        supplied = decision.get("points")
        if not isinstance(supplied, list) or len(supplied) != count:
            raise ValueError(f"该尺寸需要在原图上选择 {count} 个测量点。")
        raw = [point(p, page) for p in supplied]
        candidates = frozenset() if inferred is None or inferred.kind != wanted else inferred.source
        if spec.kind == "angular" and layout == "angular":
            vertex, a, b = [_snap(p, primitives) for p in raw]
            if min(_distance(vertex, a), _distance(vertex, b)) <= 1:
                raise ValueError("请先点角度顶点，再分别点两条角度边。")
            first = _bearing(vertex, a)
            end = _bearing(vertex, b)
            sweep = (end - first) % 360
            if (_bearing(vertex, center) - first) % 360 > sweep:
                a, b, first, sweep = b, a, end, 360 - sweep
            shape = Geometry(wanted, candidates, a, b, vertex, None, sweep,
                             (first, sweep, max(4., _distance(vertex, center))))
        elif spec.kind in ("radius", "diameter") and layout == "radial":
            c, rim = raw
            candidates_by_shape = {
                (round(p["center"][0], 3), round(p["center"][1], 3), round(p["radius"], 3)): p
                for p in primitives
                if p["kind"] in ("circle", "arc") and not p["filled"] and _distance(c, p["center"]) <= 2
                and abs(_distance(rim, p["center"]) - p["radius"]) <= 1.2
            }
            if len(candidates_by_shape) != 1:
                raise ValueError("原图中没有唯一对应的圆或圆弧，请重新确认圆心和圆边。")
            arc = next(iter(candidates_by_shape.values()))
            shape = Geometry(wanted, candidates, tuple(arc["center"]), rim, center, None, arc["radius"], ())
        elif spec.kind in ("linear", "diameter") and layout in ("horizontal", "vertical"):
            axis = 0 if layout == "horizontal" else 1
            a, b = [_snap(p, primitives) for p in raw]
            if abs(a[axis] - b[axis]) < .1:
                raise ValueError("两个测量点在选定方向上没有有效跨度。")
            shape = Geometry("linear", candidates, a, b, center, axis, abs(a[axis] - b[axis]), ())
            if spec.kind == "diameter":
                caption = caption.replace("<>", "%%c<>")
        else:
            raise ValueError("选择的测量方向与输入的尺寸类型不匹配。")

    if shape.kind == "angular":
        scale = 1.
        source = "角度实测"
    elif decision.get("calibration"):
        scale = _scale(decision["calibration"], page, primitives, (shape.origin1, shape.origin2), box)
        source = "双基准复核"
    elif layout == "source" and auto_scale is not None:
        scale, _ = auto_scale
        source = "同视图自动比例"
    else:
        raise ValueError("请先为这条尺寸选择同一视图的两个比例基准。")
    return shape, spec, scale, box, text, source, caption
