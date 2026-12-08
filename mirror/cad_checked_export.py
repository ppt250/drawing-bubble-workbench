"""Generate editable CAD only from dimensions supported by the current PDF."""

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from hashlib import sha256
from io import StringIO
from math import atan2, degrees, isclose
import re
from statistics import median

import ezdxf

from cad_dimension_evidence import _point_at, find_groups, label_near, normalized, parse, scale_for, view_components
from cad_review import checked_dimension, reviewed_readout


@dataclass(frozen=True)
class Label:
    text: str
    box: tuple
    origin: tuple
    size: float
    rotation: float
    bubble: int | None = None


def _pdf_labels(page, fitz):
    transform = page.rotation_matrix
    zero = fitz.Point(0, 0) * transform
    for block in page.get_text("dict", flags=fitz.TEXTFLAGS_TEXT)["blocks"]:
        for line in block.get("lines", ()):
            spans = [s for s in line["spans"] if s["text"].strip()]
            if not spans:
                continue
            box = tuple(fitz.Rect(line["bbox"]) * transform)
            vector = fitz.Point(*line["dir"]) * transform - zero
            origin = tuple(fitz.Point(*spans[0]["origin"]) * transform)
            yield Label("".join(span["text"] for span in spans), box, origin, spans[0]["size"],
                        degrees(atan2(-vector.y, vector.x)))


def _ocr_labels(annotations, page_width, page_artifacts):
    width = float((page_artifacts or [{}])[0].get("width") or 0)
    if not width:
        return
    factor = page_width / width
    for item in annotations:
        if item.get("page", 1) != 1 or len(item.get("bbox") or ()) != 4:
            continue
        box = tuple(value * factor for value in item["bbox"])
        text = str(item.get("text") or "").strip()
        if text:
            yield Label(text, box, (box[0], box[3]), min(box[2] - box[0], box[3] - box[1]),
                        float(item.get("rot") or 0), item.get("bubble_number"))


def _overlaps(a, b):
    width = min(a[2], b[2]) - max(a[0], b[0])
    height = min(a[3], b[3]) - max(a[1], b[1])
    return width > 0 and height > 0 and width * height >= .5 * min(
        (a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))


def _dimension_fragment(text):
    value = normalized(text)
    return bool(re.match(r"^(?:[+\-±ØR°]|\d)", value)) and any(c.isdigit() for c in value)


def _verify_outlined_label(view, fitz, label, drawing_paths):
    """Confirm an OCR read locally and identify the exact glyph paths to replace."""
    import ocr_boxes
    from PIL import Image

    box = fitz.Rect(label.box)
    if box.is_empty:
        return None
    expected = normalized(label.text)
    short = min(box.width, box.height)
    anchor = box + (-.45 * short, -.45 * short, .72 * short, .45 * short)
    glyphs = None
    for zoom in (6, 11):
        image = view.get_pixmap(matrix=fitz.Matrix(zoom, zoom), clip=anchor, alpha=False)
        if not image.width or not image.height:
            return None
        local = Image.frombytes("RGB", (image.width, image.height), image.samples)
        angle = int(label.rotation) % 360
        detected = []
        for result in ocr_boxes.read(local, angles=(angle,), min_score=.80):
            local_box = tuple((coord + (image.x if i % 2 == 0 else image.y)) / zoom
                              for i, coord in enumerate(result["bbox"]))
            if _overlaps(label.box, local_box):
                detected.append((normalized(result["text"]), local_box))
        if len(detected) != 1 or detected[0][0] != expected:
            return None
        verified_box = fitz.Rect(detected[0][1]) + (-.28, -.28, .28, .28)
        selected = {
            number for number, rect in drawing_paths.items()
            if verified_box.x0 <= rect.x0 <= rect.x1 <= verified_box.x1
            and verified_box.y0 <= rect.y0 <= rect.y1 <= verified_box.y1
        }
        glyphs = selected if glyphs is None else glyphs & selected
    return frozenset(glyphs) if glyphs else None


def _source_mask_label(group, view, fitz, drawings, rects):
    """Some CAD publishers put a tight white text mask over each dimension."""
    import numpy as np
    import ocr_boxes
    from PIL import Image, ImageOps

    finish = max(group.source)
    masks = [
        path for path in drawings
        if finish < path["seqno"] <= finish + 4 and path.get("fill") == (1., 1., 1.)
        and label_near(group, rects[path["seqno"]])
    ]
    if len(masks) != 1:
        return None
    mask = masks[0]
    box = rects[mask["seqno"]]
    if min(box.width, box.height) < 1 or max(box.width, box.height) > 100:
        return None
    engine = ocr_boxes.engine()
    if not engine:
        return None
    angles = (90, 270) if group.axis == 1 else (0,)
    recovered = []
    for zoom in (7, 12):
        pic = view.get_pixmap(matrix=fitz.Matrix(zoom, zoom),
                              clip=box + (-.16, -.16, .16, .16), alpha=False)
        if not pic.width or not pic.height:
            return None
        image = Image.frombytes("RGB", (pic.width, pic.height), pic.samples)
        readouts = set()
        for angle in angles:
            crop = ImageOps.expand(image.rotate(angle, expand=True), (4, 5, 4, 5), fill="white")
            result, _ = engine(np.asarray(crop), use_det=False, use_cls=False, use_rec=True)
            for text, confidence in result or ():
                if confidence >= .85 and parse(text):
                    readouts.add(normalized(text))
        if len(readouts) != 1:
            return None
        recovered.append(readouts.pop())
    if recovered[0] != recovered[1]:
        return None
    spec = parse(recovered[0])
    if spec.kind != group.kind and not (group.kind == "radial" and spec.kind in ("radius", "diameter")):
        return None
    glyphs = {mask["seqno"]}
    for path in drawings:
        if path["seqno"] <= mask["seqno"]:
            continue
        if path.get("fill") == (1., 1., 1.) or not (box + (-.36, -.36, .36, .36)).contains(rects[path["seqno"]]):
            break
        glyphs.add(path["seqno"])
    if len(glyphs) <= 1:
        return None
    origin = (box.x0, box.y1)
    return Label(recovered[0], tuple(box), origin, min(box.width, box.height), 90 if group.axis == 1 else 0), spec, frozenset(glyphs)


def _measured(group, scale, spec):
    if group.kind == "angular":
        return group.measure
    if group.kind == "radial":
        return group.measure * scale * (2 if spec.kind == "diameter" else 1)
    return abs(group.origin1[group.axis] - group.origin2[group.axis]) * scale


def _matches(measured, spec):
    # The same precision is used to render the actual CAD dimension.
    places = max(spec.precision, spec.tol_precision)
    return round(measured, places) == spec.value


def _render(msp, geometry, spec, label, to_model, scale, canvas_scale, dim_layer, caption=None):
    digits = max(spec.precision, spec.tol_precision)
    height = max(.8, min(label.size * canvas_scale * .68, 3.5))
    style = {"dimtxt": height, "dimasz": height * .8, "dimgap": height * .23,
             "dimexo": 0, "dimexe": height * .27, "dimdec": digits, "dimadec": digits,
             "dimtdec": spec.tol_precision, "dimzin": 0, "dimazin": 0, "dimtzin": 0,
             "dimtfac": .65, "dimtad": 1, "dimtmove": 2, "dimdsep": 46,
             "dimtih": 0, "dimtoh": 0, "dimclrd": 256, "dimclre": 256, "dimclrt": 256}
    if spec.upper is not None:
        style.update(dimtol=1, dimtp=spec.upper, dimtm=-spec.lower)
    if caption and caption != "<>":
        style["dimpost"] = caption
    attrs = {"layer": dim_layer}
    if geometry.kind == "angular":
        start, sweep, radius = geometry.extents
        middle = _point_at(geometry.line_at, radius, start + sweep / 2)
        override = msp.add_angular_dim_3p(to_model(middle), to_model(geometry.line_at),
                                          to_model(geometry.origin1), to_model(geometry.origin2),
                                          dimstyle="CAD_CHECKED", override=style, dxfattribs=attrs)
        factor = 1.0
    elif geometry.kind == "radial":
        factor = scale / canvas_scale
        origin = to_model(geometry.origin1)
        tip = to_model(geometry.origin2)
        angle = degrees(atan2(tip[1] - origin[1], tip[0] - origin[0]))
        style["dimlfac"] = factor
        create = msp.add_diameter_dim if spec.kind == "diameter" else msp.add_radius_dim
        override = create(center=origin, radius=geometry.measure * canvas_scale,
                          angle=angle, dimstyle="CAD_CHECKED", override=style, dxfattribs=attrs)
        override.set_location(to_model(label.origin), leader=True)
    else:
        factor = scale / canvas_scale
        style["dimlfac"] = factor
        override = msp.add_linear_dim(to_model(geometry.line_at), to_model(geometry.origin1),
                                      to_model(geometry.origin2), angle=90 * geometry.axis,
                                      dimstyle="CAD_CHECKED", override=style, dxfattribs=attrs)
    override.render()
    entity = override.dimension
    result = entity.get_measurement() * factor
    if entity.dxf.text not in ("", "<>") or not _matches(result, spec):
        raise RuntimeError(f"CAD 尺寸渲染校验失败：{label.text}")
    return entity, result


def build(job, pdf_path, annotations, extract, emit, layers):
    try:
        import pymupdf as fitz
    except ImportError:
        import fitz

    doc = ezdxf.new("R2010", units=4)
    doc.header["$DIMASSOC"] = 1
    for name, color, lw, _desc in layers:
        layer = doc.layers.add(name, color=color, lineweight=lw)
        layer.dxf.color = color
    outline, detail, fill, dimensions, notes, _ = (name for name, *_ in layers)
    doc.styles.add("CAD_CHECKED_FONT", font="simhei.ttf")
    doc.dimstyles.add("CAD_CHECKED", dxfattribs={"dimtxsty": "CAD_CHECKED_FONT"})
    model = doc.modelspace()

    flagged = []
    flagged_ids = set()
    review_geometries = {}
    warnings = []
    blocking = []
    matched = defaultdict(list)
    selected = {}
    kept_text = set()

    def flag(label, reason, observed=None, shape=None):
        identity = repr((normalized(label.text), tuple(round(v, 2) for v in label.box),
                         tuple(sorted(shape.source)) if shape else ()))
        key = sha256(identity.encode("utf-8")).hexdigest()[:16]
        if key in flagged_ids:
            return
        flagged_ids.add(key)
        item = {"id": key, "bubble": label.bubble, "text": label.text,
                "reason": reason, "bbox_pt": label.box}
        if shape is not None:
            item["geometry"] = {"kind": shape.kind, "axis": shape.axis}
            review_geometries[key] = shape
        if observed is not None:
            item["observed"] = round(observed, 6)
        flagged.append(item)

    with fitz.open(pdf_path) as source:
        page = source[0]
        page_size = {"width": page.rect.width, "height": page.rect.height}
        drawings = page.get_drawings()
        if not drawings:
            raise ValueError("第 1 页未找到可重建的 PDF 矢量图形。")
        groups = find_groups(page, drawings, extract)
        pdf_labels = list(_pdf_labels(page, fitz))
        raw_ocr = list(_ocr_labels(annotations, page.rect.width, job.get("page_artifacts")))
        ocr_labels = [label for label in raw_ocr if not any(_overlaps(label.box, typed.box) for typed in pdf_labels)]
        if len(source) > 1:
            blocking.append(f"PDF 共 {len(source)} 页。本次生成第 1 页，其他页待处理。")
        if page.get_image_info():
            blocking.append("PDF 含栅格内容。该部分的轮廓和尺寸需对照原 PDF 核对。")
        unit_markers = " ".join(label.text for label in pdf_labels + raw_ocr)
        imperial = bool(re.search(r"\b(?:INCH(?:ES)?|UNITS?\s*[:=]\s*(?:IN|FT))\b|英寸",
                                  unit_markers, re.IGNORECASE))
        if imperial:
            blocking.append("发现英制单位标记。保留图纸内容，待确认单位后重建。")

        # Source text wins over any overlapping OCR hypothesis. Two local
        # renders must corroborate outlined glyphs before replacing them.
        view = page.get_displaylist() if groups and ocr_labels and not imperial else None
        drawing_paths = {path["seqno"]: path["rect"] * page.rotation_matrix for path in drawings}
        direct = {}
        if view is not None:
            for group in groups:
                if any(label_near(group, label.box) for label in pdf_labels):
                    continue
                result = _source_mask_label(group, view, fitz, drawings, drawing_paths)
                if result is not None:
                    direct[group] = result
                    matched[group].append(result)
        ocr_labels = [label for label in ocr_labels
                      if not any(_overlaps(label.box, confirmed[0].box) for confirmed in direct.values())]
        ambiguous = set()
        for label in pdf_labels + ocr_labels:
            nearby = [g for g in groups if label_near(g, label.box)]
            spec = parse(label.text)
            if spec is None:
                numeric_fragment = bool(nearby and _dimension_fragment(label.text))
                manual_readout = label in pdf_labels and reviewed_readout(label.text)[0] is not None
                if numeric_fragment or manual_readout or (
                    label in ocr_labels and any(x in normalized(label.text) for x in ("°", "Ø", "±"))
                ):
                    flag(label, "尺寸格式需核对，已保留源图。")
                    ambiguous.update(nearby)
                    if label in pdf_labels:
                        kept_text.add(label)
                continue
            compatible = [g for g in nearby if g.kind == spec.kind
                          or (g.kind == "radial" and spec.kind in ("radius", "diameter"))]
            if not compatible and label in ocr_labels and spec.kind == "linear" and spec.upper is None:
                angular = [g for g in nearby if g.kind == "angular"]
                if len(angular) == 1:
                    # Recover a stripped degree sign only if the local OCR
                    # actually reads it on both verification renders.
                    compatible = angular
                    label = replace(label, text=label.text + "°")
                    spec = parse(label.text)
                    if spec is None:
                        compatible = []
            if len(compatible) != 1:
                flag(label, "未定位到唯一的同类型源图尺寸线和界线。")
                if label in pdf_labels:
                    kept_text.add(label)
                continue
            if imperial:
                flag(label, "请先核对图纸标注单位。")
                kept_text.add(label)
                continue
            glyphs = frozenset()
            if label not in pdf_labels:
                if view is None:
                    flag(label, "该 OCR 文字尚未通过局部复核。")
                    continue
                glyphs = _verify_outlined_label(view, fitz, label, drawing_paths)
                if glyphs is None:
                    flag(label, "轮廓字的局部复读未确认数字、符号和公差。", shape=compatible[0])
                    continue
            matched[compatible[0]].append((label, spec, glyphs))

        for group in groups:
            candidates = matched[group]
            if len(candidates) == 1 and group not in ambiguous:
                selected[group] = candidates[0]
            elif candidates:
                for label, _spec, _glyphs in candidates:
                    flag(label, "测量点附近有分离的公差或多处数字，需人工确认。", shape=group)
                    if label in pdf_labels:
                        kept_text.add(label)
            else:
                # A PDF dimension without reliable text still needs review.
                x, y = group.line_at
                flag(Label("源图尺寸", (x, y, x, y), (x, y), 0, 0),
                     "找到尺寸线，但图面数字尚未通过核验。", shape=group)

        specs = {group: data[1] for group, data in selected.items()}
        components = view_components(groups, drawings, page.rotation_matrix) if specs else {}
        verified = []
        sources = set()
        all_scales = []
        for group, (label, spec, glyphs) in selected.items():
            calibrated = (1., 0) if group.kind == "angular" else scale_for(group, specs, components)
            if not calibrated:
                flag(label, "缺少同一视图的两个独立比例基准。", shape=group)
                if label in pdf_labels:
                    kept_text.add(label)
                continue
            scale, n = calibrated
            measured = _measured(group, scale, spec)
            if not _matches(measured, spec):
                flag(label, "实测值按出图精度显示后与原图标称值不同。", measured, shape=group)
                if label in pdf_labels:
                    kept_text.add(label)
                continue
            if (group.source | glyphs) & sources:
                flag(label, "与另一条尺寸共用原图图元，需核对分界。", shape=group)
                if label in pdf_labels:
                    kept_text.add(label)
                continue
            verified.append((group, label, spec, scale, n, "自动核验", None))
            sources.update(group.source | glyphs)
            if group.kind == "linear":
                all_scales.append(scale)

        reviews = job.get("cad_reviews") or {}
        resolved = []
        replaced_boxes = []
        if reviews and imperial:
            raise ValueError("当前图纸含英制标记，须确认并统一单位后再复核。")
        primitives = extract(page, drawings) if any(r.get("action") == "dimension" for r in reviews.values()) else []
        flagged_by_id = {item["id"]: item for item in flagged}
        for key, decision in reviews.items():
            item = flagged_by_id.get(key)
            if item is None and key.startswith("new-") and decision["action"] == "dimension":
                item = {"id": key, "text": "", "bbox_pt": decision.get("box")}
            if item is None:
                raise ValueError("有复核项无法与当前原图匹配，请刷新出图报告。")
            if decision["action"] == "note":
                resolved.append({"id": key, "text": item["text"], "action": "保留原文"})
                continue
            inferred = review_geometries.get(key)
            supported = scale_for(inferred, specs, components) if inferred and inferred.kind != "angular" else None
            shape, spec, scale, box, text, confirmation, caption = checked_dimension(
                decision, item, inferred, page.rect, primitives, supported
            )
            measured = _measured(shape, scale, spec)
            if not _matches(measured, spec):
                raise ValueError(f"「{text}」的实测值为 {measured:.6g}。请核对原图测量点和比例基准。")
            if shape.source & sources or any(_overlaps(box, other.box) for _, other, *_ in verified):
                raise ValueError(f"「{text}」与现有原生尺寸重叠，请复核是否为重复项。")
            original_glyphs = {
                seq for seq, rect in drawing_paths.items()
                if box[0] <= rect.x0 <= rect.x1 <= box[2]
                and box[1] <= rect.y0 <= rect.y1 <= box[3]
            }
            if not original_glyphs and not any(_overlaps(box, old.box) for old in pdf_labels):
                raise ValueError(f"「{text}」未框选到原图数字，请重新框选。")
            sources.update(shape.source | original_glyphs)
            replaced_boxes.append(box)
            label = Label(text, box, (box[0], box[3]), min(box[2] - box[0], box[3] - box[1]), 0)
            verified.append((shape, label, spec, scale, 2 if decision.get("calibration") else 0,
                             confirmation, caption))
            resolved.append({"id": key, "text": text, "action": "原生尺寸", "method": confirmation})
            if shape.kind != "angular":
                all_scales.append(scale)

        flagged = [item for item in flagged if item["id"] not in reviews]
        for item in flagged:
            shape = review_geometries.get(item["id"])
            if shape and shape.kind != "angular":
                item["geometry"]["calibrated"] = bool(scale_for(shape, specs, components))

        canvas_scale = median(all_scales) if all_scales else 25.4 / 72
        mixed_scales = bool(all_scales) and not isclose(min(all_scales), max(all_scales), rel_tol=.002)
        if mixed_scales:
            warnings.append("不同视图比例存在差异。原生尺寸使用各自校准值，整张二维轮廓还需按视图复核。")
        if not all_scales:
            warnings.append("整页轮廓按纸面比例保留，尚无通过核验的线性尺寸比例。")
        if ocr_labels or direct:
            warnings.append("部分文字来自 PDF 轮廓字。正式发放前须核对 OCR 覆盖范围。")

        def to_model(point):
            return point[0] * canvas_scale, (page.rect.height - point[1]) * canvas_scale

        geometry = Counter()
        for primitive in extract(page, (d for d in drawings if d["seqno"] not in sources)):
            emit(model, primitive, fill if primitive["filled"] else
                 (outline if primitive["width"] >= .7 else detail), to_model, canvas_scale)
            geometry[primitive["kind"]] += 1

        native = []
        labels_removed = set()
        for group, label, spec, scale, supports, confirmation, caption in verified:
            entity, value = _render(model, group, spec, label, to_model, scale, canvas_scale, dimensions, caption)
            labels_removed.add(label)
            native.append({"bubble": label.bubble, "handle": entity.dxf.handle, "text": label.text,
                           "nominal": spec.value, "measured": round(value, 8), "kind": spec.kind,
                           "scale_matches": supports, "upper": spec.upper, "lower": spec.lower,
                           "verification": confirmation})
        note_rows = []
        for label in pdf_labels:
            if label in labels_removed or any(_overlaps(label.box, box) for box in replaced_boxes):
                continue
            layer = dimensions if label in kept_text else notes
            model.add_text(label.text, dxfattribs={"insert": to_model(label.origin), "layer": layer,
                                                  "style": "CAD_CHECKED_FONT",
                                                  "height": label.size * canvas_scale * .72,
                                                  "rotation": label.rotation})
            note_rows.append({"text": label.text, "layer": layer})

        doc.set_modelspace_vport(page.rect.height * canvas_scale * 1.05,
                                 center=to_model((page.rect.width / 2, page.rect.height / 2)))

    audit = doc.audit()
    if audit.errors or audit.fixes:
        raise RuntimeError("CAD 文件结构校验失败。")
    confirmed = bool(job.get("cad_coverage_confirmed"))
    needs_review = bool(flagged or blocking or (warnings and not confirmed) or not native)
    report = {
        "validation": "review_required" if needs_review else "checked",
        "scale_mm_per_pt": round(canvas_scale, 8),
        "scale_source": "evidence" if all_scales else "paper",
        "scale_matches": len(all_scales),
        "geometry": dict(geometry), "dimensions": native, "notes": note_rows,
        "warnings": blocking + warnings, "downgraded": flagged, "resolved": resolved,
        "source_page": page_size,
        "coverage_confirmed": confirmed,
        "editable": {"native_dims": len(native), "mtext": 0,
                     "note_text": sum(x["layer"] == notes for x in note_rows),
                     "dim_text": sum(x["layer"] == dimensions for x in note_rows),
                     "downgraded": len(flagged)},
        "layers": [{"name": n, "color": c, "lineweight": w, "desc": d} for n, c, w, d in layers],
    }
    stream = StringIO()
    doc.write(stream)
    return stream.getvalue().encode("utf-8"), report
