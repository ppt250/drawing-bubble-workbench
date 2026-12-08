"""Source evidence for CAD dimensions in vector PDF drawings."""

from dataclasses import dataclass
from itertools import combinations
from math import atan2, degrees, floor, hypot, isclose, isfinite
from re import compile as regex
from statistics import median


NUMBER = r"(?:\d+(?:\.\d+)?|\.\d+)"
DIMENSION = regex(
    rf"^(?P<prefix>[ØR])?(?P<value>{NUMBER})(?P<angle>°)?"
    rf"(?:(?:±(?P<sym>{NUMBER}))|(?P<upper>[+-]{NUMBER})/(?P<lower>[+-]{NUMBER}|0))?$"
)
SYMBOLS = str.maketrans({"φ": "Ø", "Φ": "Ø", "⌀": "Ø", "ø": "Ø", "−": "-", "＋": "+",
                         "﹣": "-", "º": "°", "，": ".", ",": ".", "／": "/"})


def normalized(text):
    return "".join(str(text or "").translate(SYMBOLS).split()).upper()


@dataclass(frozen=True)
class Readout:
    kind: str
    value: float
    precision: int
    upper: float | None
    lower: float | None
    tol_precision: int


def parse(text):
    match = DIMENSION.fullmatch(normalized(text))
    if not match:
        return None
    labels = match.groupdict()
    if labels["sym"]:
        labels["upper"] = labels["sym"]
        labels["lower"] = "-" + labels["sym"]
    precision = len(labels["value"].partition(".")[2])
    tol_precision = max(len((labels[k] or "").partition(".")[2]) for k in ("upper", "lower"))
    if max(precision, tol_precision) > 8:
        return None
    kind = "angular" if labels["angle"] else {None: "linear", "Ø": "diameter", "R": "radius"}[labels["prefix"]]
    if labels["angle"] and labels["prefix"]:
        return None
    nominal = float(labels["value"])
    upper = float(labels["upper"]) if labels["upper"] is not None else None
    lower = float(labels["lower"]) if labels["lower"] is not None else None
    if (not isfinite(nominal) or nominal <= 0 or (kind == "angular" and nominal >= 360)
            or (upper is not None and (not isfinite(upper) or not isfinite(lower) or upper < lower))):
        return None
    return Readout(kind, nominal, precision, upper, lower, tol_precision)


def _gap(point, other):
    return hypot(point[0] - other[0], point[1] - other[1])


@dataclass(frozen=True)
class Arrow:
    tip: tuple
    tail: tuple
    length: float


@dataclass(frozen=True)
class Geometry:
    kind: str
    source: frozenset
    origin1: tuple
    origin2: tuple
    line_at: tuple
    axis: int | None
    measure: float
    extents: tuple


def _line(drawing, transform):
    items = drawing["items"]
    if drawing.get("fill") is not None or len(items) != 1 or items[0][0] != "l":
        return None
    return tuple(tuple(point * transform) for point in items[0][1:])


def _arrow(drawing, transform):
    items = drawing["items"]
    if drawing.get("fill") != (0.0, 0.0, 0.0) or not all(item[0] == "l" for item in items):
        return None
    corners = list(dict.fromkeys(tuple(p * transform) for item in items for p in item[1:]))
    if len(corners) != 3:
        return None
    sides = sorted((_gap(corners[a], corners[b]), a, b) for a, b in ((0, 1), (0, 2), (1, 2)))
    width, a, b = sides[0]
    c = 3 - a - b
    tail = tuple((x + y) / 2 for x, y in zip(corners[a], corners[b]))
    length = _gap(corners[c], tail)
    if not (.6 <= length <= 20 and .12 * length <= width <= .65 * length):
        return None
    if abs(sides[1][0] - sides[2][0]) > .12 * length:
        return None
    return Arrow(corners[c], tail, length)


def _extending_line(tip, axis, size, lines):
    keys = []
    orthogonal = 1 - axis
    spot = max(.18, .12 * size)
    for seq, (p, q) in lines:
        if abs(p[axis] - q[axis]) > spot or abs((p[axis] + q[axis]) / 2 - tip[axis]) > spot:
            continue
        lo, hi = sorted((p[orthogonal], q[orthogonal]))
        if hi - lo >= size and lo - spot <= tip[orthogonal] <= hi + spot:
            far = max((p, q), key=lambda ref: abs(ref[orthogonal] - tip[orthogonal]))
            keys.append((seq, far))
    return keys[0] if len(keys) == 1 else None


def _linear(a, b, local_lines, source):
    dx, dy = (abs(p - q) for p, q in zip(a.tip, b.tip))
    axis = 0 if dx > dy else 1
    ortho = 1 - axis
    size = (a.length + b.length) / 2
    error = max(.2, .12 * size)
    if min(dx, dy) > error or max(dx, dy) < 2 * error or any(
        abs(arrow.tip[ortho] - arrow.tail[ortho]) > error for arrow in (a, b)
    ):
        return None
    lo, hi = sorted((a.tip[axis], b.tip[axis]))
    outer = (a.tail[axis] - a.tip[axis]) * (b.tail[axis] - b.tip[axis]) < 0
    if not outer:
        return None
    first = _extending_line(a.tip, axis, size, local_lines)
    second = _extending_line(b.tip, axis, size, local_lines)
    if first is None or second is None or first[0] == second[0]:
        return None
    line_coord = (a.tip[ortho] + b.tip[ortho]) / 2
    direction = (first[1][ortho] - line_coord) * (second[1][ortho] - line_coord)
    if direction <= 0:
        return None
    middle = (lo + hi) / 2
    baselines = [
        seq for seq, (p, q) in local_lines
        if max(abs(p[ortho] - line_coord), abs(q[ortho] - line_coord)) <= error
        and min(p[axis], q[axis]) - error <= middle <= max(p[axis], q[axis]) + error
        and max(p[axis], q[axis]) - min(p[axis], q[axis]) >= (hi - lo) * .3
    ]
    if len(baselines) != 1:
        return None
    point = (middle, line_coord) if axis == 0 else (line_coord, middle)
    return Geometry("linear", frozenset((*source, first[0], second[0], baselines[0])),
                    first[1], second[1], point, axis, hi - lo, (lo, hi, size))


def _bearing(center, point):
    return degrees(atan2(center[1] - point[1], point[0] - center[0])) % 360


def _point_at(center, radius, angle):
    from math import cos, radians, sin

    return center[0] + radius * cos(radians(angle)), center[1] - radius * sin(radians(angle))


def _angular(a, b, nearby, lines, extract, page, source):
    # Require an actual dimension arc ending at both arrowheads and one
    # source ray for each arrowhead before interpreting the arc as a dimension.
    for d in nearby:
        if not any(item[0] == "c" for item in d["items"]):
            continue
        for arc in extract(page, (d,)):
            if arc["kind"] != "arc" or arc["filled"]:
                continue
            center = arc["center"]
            ends = arc["pts"]
            error = max(.30, .20 * min(a.length, b.length))
            if min(max(_gap(a.tip, ends[0]), _gap(b.tip, ends[-1])),
                   max(_gap(a.tip, ends[-1]), _gap(b.tip, ends[0]))) > error:
                continue
            rays = []
            for arrow in (a, b):
                candidates = [
                    seq for seq, (p, q) in lines
                    if min(_gap(p, center) + _gap(q, arrow.tip), _gap(q, center) + _gap(p, arrow.tip)) <= 2 * error
                ]
                if len(candidates) != 1:
                    break
                rays.append(candidates[0])
            if len(rays) != 2 or rays[0] == rays[1]:
                continue
            start, end = a.tip, b.tip
            mid_angle, start_angle, end_angle = (_bearing(center, p) for p in (arc["mid"], start, end))
            size = (end_angle - start_angle) % 360
            if (mid_angle - start_angle) % 360 > size:
                start, end = end, start
                start_angle = end_angle
                size = 360 - size
            if 0 < size < 360:
                return Geometry("angular", frozenset((*source, d["seqno"])), start, end, center,
                                None, size, (start_angle, size, arc["radius"]))
    return None


def _split_angle(a, b, nearby, transform, source):
    """Recover CAD-style angular arcs written as separate polylines."""
    import numpy as np

    arcs = []
    for path in nearby:
        items = path["items"]
        if path.get("fill") is not None or len(items) < 5 or not all(item[0] == "l" for item in items):
            continue
        if any(_gap(tuple(p[2]), tuple(q[1])) > .06 for p, q in zip(items, items[1:])):
            continue
        points = [tuple(items[0][1] * transform)] + [tuple(item[2] * transform) for item in items]
        coords = np.asarray(points)
        mean = coords.mean(axis=0)
        offset = coords - mean
        matrix = np.column_stack((2 * offset, np.ones(len(offset))))
        result, _, rank, _ = np.linalg.lstsq(matrix, (offset ** 2).sum(axis=1), rcond=None)
        center = tuple(result[:2] + mean)
        distances = [_gap(p, center) for p in points]
        radius = median(distances)
        if rank != 3 or radius < min(a.length, b.length) or max(abs(r - radius) for r in distances) > .17:
            continue
        sweep = (_bearing(center, points[-1]) - _bearing(center, points[0])) % 360
        if not 4 < min(sweep, 360 - sweep) < 105:
            continue
        arcs.append((path["seqno"], center, radius, points))

    accepted = []
    for (first, c1, r1, points), (second, c2, r2, rest) in combinations(arcs, 2):
        error = max(.35, min(a.length, b.length) * .10)
        if _gap(c1, c2) > error or abs(r1 - r2) > error:
            continue
        center = tuple((p + q) / 2 for p, q in zip(c1, c2))
        radius = (r1 + r2) / 2
        if any(abs(_gap(x.tip, center) - radius) > error for x in (a, b)):
            continue
        if min(max(min(_gap(a.tip, p) for p in points), min(_gap(b.tip, p) for p in rest)),
               max(min(_gap(b.tip, p) for p in points), min(_gap(a.tip, p) for p in rest))) > error * 2:
            continue
        if any(abs((_bearing(center, x.tip) - _bearing(x.tail, x.tip)) % 180 - 90) > 20
               for x in (a, b)):
            continue
        start, end = a.tip, b.tip
        arc_start, arc_end = _bearing(center, start), _bearing(center, end)
        sweep = (arc_end - arc_start) % 360
        if sweep > 180:
            start, end, arc_start, sweep = end, start, arc_end, 360 - sweep
        middle = _point_at(center, radius, arc_start + sweep / 2)
        if not any(_gap(middle, p) <= max(error, a.length, b.length * 1.5) for p in points + rest):
            continue
        accepted.append(Geometry("angular", frozenset((*source, first, second)), start, end,
                                 center, None, sweep, (arc_start, sweep, radius)))
    return accepted[0] if len(accepted) == 1 else None


def _radial(arrow, path, neighbors, rounds, transform):
    radial_length = arrow.length
    error = max(.20, .10 * radial_length)
    candidates = {}
    for circle in rounds:
        center, radius = circle["center"], circle["radius"]
        if abs(_gap(arrow.tip, center) - radius) > error:
            continue
        direction = (_bearing(center, arrow.tip) - _bearing(arrow.tail, arrow.tip)) % 180
        if min(direction, 180 - direction) > 5:
            continue
        if circle["kind"] == "arc":
            first, last = (_bearing(center, p) for p in circle["pts"])
            middle = _bearing(center, circle["mid"])
            if (middle - first) % 360 > (last - first) % 360:
                first, last = last, first
            if (_bearing(center, arrow.tip) - first) % 360 > (last - first) % 360:
                continue
        key = (round(center[0], 2), round(center[1], 2), round(radius, 2))
        candidates[key] = circle
    if len(candidates) != 1:
        return None

    leaders = []
    for candidate in neighbors:
        items = candidate["items"]
        if candidate.get("fill") is not None or not 1 <= len(items) <= 2 or not all(
            item[0] == "l" for item in items
        ):
            continue
        pts = [(tuple(s * transform), tuple(t * transform)) for _, s, t in items]
        if len(pts) == 2 and _gap(pts[0][1], pts[1][0]) > error:
            continue
        p1, p2 = pts[0][0], pts[-1][1]
        near, far = sorted((p1, p2), key=lambda p: _gap(p, arrow.tail))
        if _gap(near, arrow.tail) <= error and _gap(far, arrow.tail) >= radial_length * 1.5:
            leaders.append((candidate["seqno"], far))
    if len(leaders) != 1:
        return None
    leader, end = leaders[0]
    circle = next(iter(candidates.values()))
    return Geometry("radial", frozenset((path["seqno"], leader)), circle["center"],
                    arrow.tip, end, None, circle["radius"], ())


def find_groups(page, drawings, extract):
    transform = page.rotation_matrix
    arrows = [(i, arrow) for i, path in enumerate(drawings) if (arrow := _arrow(path, transform))]
    geometry = []
    for (i, a), (j, b) in zip(arrows, arrows[1:]):
        # Both arrowheads must belong to a short sequence of PDF vector paths.
        if j - i > 5:
            continue
        pair = (drawings[i]["seqno"], drawings[j]["seqno"])
        before = drawings[max(0, i - 5):j]
        extension_after = drawings[max(0, i - 1):j + 3]
        evidence = [
            (paths, [(path["seqno"], value) for path in paths if (value := _line(path, transform))])
            for paths in (before, extension_after)
        ]
        linear = {_linear(a, b, lines, pair) for _, lines in evidence} - {None}
        if len(linear) == 1:
            geometry.append(linear.pop())
            continue
        angular = _angular(a, b, before, evidence[0][1], extract, page, pair)
        if angular is None:
            angular = _split_angle(a, b, before, transform, pair)
        if angular is not None:
            geometry.append(angular)
    used = set().union(*(g.source for g in geometry))
    rounds = [p for p in extract(page, (path for path in drawings if path.get("fill") is None
                                       and any(item[0] == "c" for item in path["items"])))
              if p["kind"] in ("circle", "arc") and p["radius"] >= 2]
    for i, arrow in arrows:
        if drawings[i]["seqno"] in used:
            continue
        radial = _radial(arrow, drawings[i], drawings[max(0, i - 4):i + 3], rounds, transform)
        if radial is not None:
            geometry.append(radial)
    return geometry


def label_near(group, box):
    x0, y0, x1, y1 = box
    point = ((x0 + x1) / 2, (y0 + y1) / 2)
    if group.kind == "radial":
        end = group.line_at
        dx = max(x0 - end[0], 0, end[0] - x1)
        dy = max(y0 - end[1], 0, end[1] - y1)
        return hypot(dx, dy) <= max(3., 1.4 * min(x1 - x0, y1 - y0))
    if group.kind == "angular":
        start, sweep, radius = group.extents
        angle = _bearing(group.line_at, point)
        gap = abs(_gap(point, group.line_at) - radius)
        return gap <= max(3., min(x1 - x0, y1 - y0) * 1.5) and (angle - start) % 360 <= sweep
    axis = group.axis
    lo, hi, size = group.extents
    height = (y1 - y0) if axis == 0 else (x1 - x0)
    return (lo - size <= point[axis] <= hi + size
            and abs(group.line_at[1 - axis] - point[1 - axis]) <= max(3., 1.6 * height))


def view_components(groups, drawings, transform):
    """Connect verified witnesses that touch the same projected part outline."""
    dim_paths = set().union(*(g.source for g in groups))
    widths = [d["width"] for d in drawings if d["seqno"] in dim_paths and d.get("width")]
    if not widths:
        return {}
    outline_width = median(widths) * 1.15
    cells = {}
    links = []
    segments = []
    tolerance = .65

    def root(i):
        while i != links[i]:
            links[i] = links[links[i]]
            i = links[i]
        return i

    def join(i, j):
        links[root(j)] = root(i)

    def vertex(p):
        x, y = (floor(v / tolerance) for v in p)
        i = len(links)
        links.append(i)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for q, j in cells.get((x + dx, y + dy), ()):
                    if _gap(p, q) <= tolerance:
                        join(i, j)
        cells.setdefault((x, y), []).append((p, i))
        return i

    for path in drawings:
        if (path["seqno"] in dim_paths or path.get("fill") is not None
                or (path.get("width") or 0) < outline_width):
            continue
        for item in path["items"]:
            if item[0] == "l":
                a, b = (tuple(p * transform) for p in item[1:])
            elif item[0] == "c":
                a, b = tuple(item[1] * transform), tuple(item[4] * transform)
            else:
                continue
            index = vertex(a)
            join(index, vertex(b))
            segments.append((index, a, b, item[0] == "l"))

    def near(point):
        candidates = {}
        for index, a, b, straight in segments:
            if not (min(a[0], b[0]) - 1 <= point[0] <= max(a[0], b[0]) + 1
                    and min(a[1], b[1]) - 1 <= point[1] <= max(a[1], b[1]) + 1):
                continue
            gap = min(_gap(point, a), _gap(point, b))
            if straight and a != b:
                x, y = b[0] - a[0], b[1] - a[1]
                t = ((point[0] - a[0]) * x + (point[1] - a[1]) * y) / (x*x + y*y)
                if 0 <= t <= 1:
                    gap = min(gap, _gap(point, (a[0] + t*x, a[1] + t*y)))
            if gap <= 1:
                key = root(index)
                candidates[key] = min(candidates.get(key, 1), gap)
        ordered = sorted((distance, key) for key, distance in candidates.items())
        if ordered and (len(ordered) == 1 or ordered[1][0] - ordered[0][0] > .2):
            return {ordered[0][1]}
        return set()

    return {group: near(group.origin1) | near(group.origin2) for group in groups}


def scale_for(target, labelled, components=None):
    """Estimate scale from other dimensions with physically shared witnesses."""
    visited = {target}
    components = components or {}
    queue = [target]
    while queue:
        group = queue.pop()
        for other in labelled.keys() - visited:
            if group.kind == "angular" or other.kind != "linear":
                continue
            a = (group.origin1, group.origin2)
            b = (other.origin1, other.origin2)
            shared = any(_gap(p, q) <= 1.1 for p in a for q in b)
            on_circle = group.kind == "radial" and any(
                abs(_gap(group.origin1, p) - group.measure) <= .6 for p in b
            )
            same_outline = bool(components.get(group, set()) & components.get(other, set()))
            if shared or on_circle or same_outline:
                visited.add(other)
                queue.append(other)
    visited.remove(target)
    values = sorted((labelled[g].value / _gap_axis(g), g.source) for g in visited if g.kind == "linear")
    clusters = []
    for value, ids in values:
        if not clusters or not isclose(value, clusters[-1][0][0], rel_tol=.002):
            clusters.append([])
        if not any(ids & other for _, other in clusters[-1]):
            clusters[-1].append((value, ids))
    clusters.sort(key=len, reverse=True)
    if not clusters or len(clusters[0]) < 2 or (len(clusters) > 1 and len(clusters[0]) == len(clusters[1])):
        return None
    return median(value for value, _ in clusters[0]), len(clusters[0])


def _gap_axis(group):
    return abs(group.origin2[group.axis] - group.origin1[group.axis])
