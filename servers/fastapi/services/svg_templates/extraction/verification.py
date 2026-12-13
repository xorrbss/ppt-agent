"""Read back extracted SVG in memory. Reports contain only counts and fixed codes."""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass, field
from xml.etree.ElementTree import Element, ParseError, tostring

from defusedxml.ElementTree import fromstring


_SVG = "{http://www.w3.org/2000/svg}"
_XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
_TOLERANCE = 0.02  # Logical canvas units, allowing for serialized coordinate rounding.
_ELEMENTS = {_SVG + tag for tag in ("svg", "g", "rect", "line", "ellipse", "text", "image", "polygon", "tspan")}
_INVALID = (AttributeError, LookupError, TypeError, ValueError, OverflowError, ParseError, NotImplementedError)
_RASTER = {"image", "table", "chart"}
_PRIMITIVE = {
    "rect": "rect", "roundRect": "rect", "text": "rect", "textBox": "rect",
    "line": "line", "straightConnector1": "line", "ellipse": "ellipse",
    "triangle": "polygon", "rtTriangle": "polygon", "diamond": "polygon",
    "rightArrow": "polygon", "leftArrow": "polygon", "upArrow": "polygon",
    "downArrow": "polygon", "chevron": "polygon", "homePlate": "polygon",
    "leftRightArrow": "polygon", "upDownArrow": "polygon",
}
_PROBES = {
    "short": 0.5,
    "long": 1.5,
    "escaped": """<&>"'""",
}


def _report(checks: dict, counts: dict, unverified: set[str], *, partial: bool = False) -> dict:
    passed = sum(checks.values())
    failed = len(checks) - passed
    return {
        "status": "failed" if failed else "partial" if partial else "passed" if checks else "not_applicable",
        "passed": passed,
        "failed": failed,
        "checks": checks,
        "counts": counts,
        "unverified": sorted(unverified | {"visual_fidelity", "office_rendering"}),
    }


def _number(value) -> float:
    if isinstance(value, bool):
        raise ValueError
    result = float(value)
    if not math.isfinite(result):
        raise ValueError
    return result


def _box(values) -> tuple[float, ...]:
    if isinstance(values, str):
        values = re.split(r"[\s,]+", values.strip())
    x, y, width, height = map(_number, values)
    if width < 0 or height < 0:
        raise ValueError
    return x, y, width, height


def _same(actual, expected) -> bool:
    return len(actual) == len(expected) and all(abs(a - b) <= _TOLERANCE for a, b in zip(actual, expected))


def _index(items: list, key: str) -> dict:
    indexed = {}
    for item in items:
        name = item[key]
        if not isinstance(name, str) or not name or name in indexed:
            raise ValueError
        indexed[name] = item
    return indexed


def _canvas_matches(root: Element, page: dict) -> bool:
    width, height = _number(page["width"]), _number(page["height"])
    return (
        width > 0 and height > 0
        and _same(_box(root.get("viewBox")), (0, 0, width, height))
        and _same((_number(root.get("width")), _number(root.get("height"))), (width, height))
    )


def _parse(svg: str) -> Element:
    if not isinstance(svg, str) or len(svg) > 8 * 1024 * 1024:
        raise ValueError
    root = fromstring(svg, forbid_dtd=True)
    if root.tag != _SVG + "svg":
        raise ValueError
    ids = set()
    for element in root.iter():
        if element.tag not in _ELEMENTS:
            raise ValueError
        if "id" in element.attrib:
            name = element.get("id")
            if not name or name in ids:
                raise ValueError
            ids.add(name)
        for key, value in element.attrib.items():
            attr = key.rsplit("}", 1)[-1].lower()
            if attr.startswith("on") or attr in {"style", "href", "src", "base"} or "url(" in value.lower():
                raise ValueError
    return root


def _bounds(element: Element) -> tuple[float, ...] | None:
    def coords(*names):
        return tuple(_number(element.get(name, 0)) for name in names)

    if element.tag in {_SVG + "rect", _SVG + "image"}:
        return _box(coords("x", "y", "width", "height"))
    if element.tag == _SVG + "ellipse":
        cx, cy, rx, ry = coords("cx", "cy", "rx", "ry")
        return _box((cx - rx, cy - ry, 2 * rx, 2 * ry))
    if element.tag == _SVG + "line":
        x1, y1, x2, y2 = coords("x1", "y1", "x2", "y2")
        return min(x1, x2), min(y1, y2), abs(x2 - x1), abs(y2 - y1)
    if element.tag == _SVG + "polygon":
        points = [pair.split(",") for pair in element.get("points", "").split()]
        xs, ys = (list(map(_number, values)) for values in zip(*points, strict=True))
        return min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)
    return None


def _layers(root: Element) -> dict:
    result = {}
    for layer in root:
        key = layer.get("id")
        if layer.tag != _SVG + "g" or not key or key in result:
            raise ValueError
        result[key] = layer
    return result


def _source_layers(page: dict, source: dict) -> dict:
    slots = _index(page.get("slots", []), "object_id")
    result = {}
    for key, obj in source.items():
        if obj["kind"] == "group":
            continue
        slot = slots.get(key, {}).get("id", "")
        if re.fullmatch(r"slot-[0-9a-f]{16}", slot):
            token = slot[5:]
        else:
            token = hashlib.sha256(f"{page['source_page']}:{key}".encode()).hexdigest()[:24]
        layer_id = "object-" + token
        if layer_id in result:
            raise ValueError
        result[layer_id] = obj
    return result


def _slot_kind(obj: dict) -> str | None:
    kind = obj["kind"]
    if kind == "shape" and (obj.get("text_hash") or obj.get("chars")):
        return "text"
    return kind if kind == "text" or kind in _RASTER else None


def _matches_slot(layer: Element, obj: dict, binding: dict) -> bool:
    kind = _slot_kind(obj)
    slots = [node for node in layer if node.tag in {_SVG + "text", _SVG + "image"}]
    if not kind:
        return not slots and not binding
    expected = "slot-" + layer.get("id").removeprefix("object-")
    return (
        len(slots) == 1
        and slots[0].tag == _SVG + ("text" if kind == "text" else "image")
        and slots[0].get("id") == expected == binding.get("slot_id")
        and binding.get("kind") == kind
        and binding.get("layer") == obj["layer"]
        and _same(_box(binding["box"]), _box(obj["box"]))
    )


def _local_box(obj: dict) -> tuple[float, ...]:
    if "corners" not in obj:
        return _box(obj["box"])
    p, q, _, s = obj["corners"]
    return _box((0, 0, math.dist(p, q), math.dist(p, s)))


def _matches_transform(layer: Element, obj: dict, box: tuple) -> bool:
    x, y, w, h = box
    transform = layer.get("transform", "")
    if "corners" in obj:
        match = re.fullmatch(r"matrix\(([^()]+)\)", transform)
        if not match:
            return False
        a, b, c, d, e, f = map(_number, match[1].split())
        # Account for the four decimal places of the serialized matrix coefficients.
        tolerance = _TOLERANCE + (w + h) * 0.00005
        for (u, v), (px, py) in zip(((0, 0), (w, 0), (w, h), (0, h)), obj["corners"], strict=True):
            if abs(a * u + c * v + e - px) > tolerance or abs(b * u + d * v + f - py) > tolerance:
                return False
        xs, ys = zip(*obj["corners"], strict=True)
        return _same((min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)), _box(obj["box"]))
    rotation = _number(obj.get("style", {}).get("rotation", 0))
    if not rotation:
        return not transform
    match = re.fullmatch(r"rotate\(([^()]+)\)", transform)
    return bool(match) and _same(tuple(map(_number, match[1].split())), (rotation, x + w / 2, y + h / 2))


def _matches_geometry(layer: Element, obj: dict) -> bool:
    box = _local_box(obj)
    x, y, width, height = box
    style = obj.get("style", {})
    geometry = obj.get("geometry") or "rect"
    if obj["kind"] == "line" and geometry == "rect":
        geometry = "line"
    primitive = _PRIMITIVE.get(geometry)
    if not (width or height) or (not (width and height) and primitive != "line"):
        return False
    if not _matches_transform(layer, obj, box):
        return False
    if not len(layer) or layer.get("data-layer") != obj["layer"]:
        return False
    shapes = 0
    for node in layer:
        if node.tag == _SVG + "text":
            # Text has an anchor, not a serialized width or height. Its box lives on the binding.
            size = _number(node.get("font-size"))
            if size <= 0 or not _same((_number(node.get("x")), _number(node.get("y"))), (x, y + size * 0.85)):
                return False
            if "font_size" in style and not _same((size,), (_number(style["font_size"]),)):
                return False
        else:
            actual = _bounds(node)
            if actual is None or not _same(actual, box):
                return False
            if node.tag != _SVG + "image":
                if not primitive or node.tag != _SVG + primitive:
                    return False
                if primitive == "rect" and ("rx" in node.attrib) != (geometry == "roundRect"):
                    return False
                shapes += 1
    if obj["kind"] in _RASTER:
        return len(layer) == 1
    if _slot_kind(obj) == "text":
        painted = style.get("fill", "none") != "none" or (
            style.get("stroke", "none") != "none" and _number(style.get("stroke_width", 1)) > 0
        )
        return shapes == int(painted)
    return shapes == 1


def _check_geometry(objects, layers, bindings, checks, counts, unverified):
    matches = mismapped = fit = images = grids = tables = 0
    for layer_id, obj in objects.items():
        layer = layers[layer_id]
        matched = _matches_geometry(layer, obj)
        matches += int(matched)
        mismapped += int(not _matches_slot(layer, obj, bindings.get(obj["id"], {})))
        if not obj.get("corners") and obj.get("style", {}).get("rotation"):
            unverified.add("transformed_geometry")
        kind = _slot_kind(obj)
        if kind == "text":
            unverified.add("glyph_fit")
        if kind in _RASTER:
            images += 1
            node = layer.find(_SVG + "image")
            fit += int(matched and node is not None and node.get("preserveAspectRatio") == "xMidYMid meet")
            # Table previews are placeholders. Their anchors and merged cells
            # have a separate vector round trip below.
            if kind == "image":
                unverified.add("raster_content_and_crop")
        if kind == "table":
            tables += 1
            grids += int(all(type(obj.get(k)) is int and obj[k] > 0 for k in ("rows", "cols")))
            unverified.add("table_cells_and_merges")
        if kind == "chart":
            unverified.add("chart_data")
    counts.update(geometry_checked=len(objects), geometry_matched=matches, mismapped=mismapped)
    checks["geometry"] = matches == len(objects)
    checks["slot_mapping"] = not mismapped
    if images:
        counts.update(raster_slots=images, raster_fit=fit)
        checks["raster_fit"] = fit == images
    if tables:
        counts.update(tables=tables, source_grids=grids)
        checks["source_table_dimensions"] = grids == tables


def _table_round_trip(obj: dict, svg: str) -> bool:
    from .tables import table_svg

    grid = obj["grid"]
    anchors = {cell["id"]: cell for cell in grid["cells"] if not cell["covered_by"]}
    values = {key: key for key in anchors}
    blank = fromstring(svg, forbid_dtd=True)
    filled = fromstring(table_svg(grid, obj["box"], values), forbid_dtd=True)
    if (blank.tag != _SVG + "svg" or blank.attrib != filled.attrib
            or not _same(_box(blank.get("viewBox")), obj["box"])
            or list(blank.itertext()) or len(blank) != len(anchors) or len(filled) != len(anchors)):
        return False
    for before, after, (key, cell) in zip(blank, filled, anchors.items(), strict=True):
        if (before.tag != _SVG + "g" or before.attrib != after.attrib or after.get("id") != key
                or after.get("data-row-span") != str(cell["row_span"])
                or after.get("data-col-span") != str(cell["col_span"])
                or before[0].attrib != after[0].attrib or "".join(after.itertext()) != key):
            return False
    return True


def _verify_media(page: dict, checks: dict, counts: dict) -> None:
    """Change image aspect ratios and fill every available table anchor in the same case."""
    from base64 import b64encode
    from io import BytesIO
    from PIL import Image
    from .assets import materialize_page

    objects = {o["id"]: o for o in page["objects"]}
    images = [s for s in page["asset"]["bindings"] if s["kind"] == "image"]
    tables = [s for s in page["asset"]["bindings"] if s["kind"] == "table"
              and objects[s["object_id"]].get("grid", {}).get("valid")]
    if not (images or tables):
        return
    values = {}
    for binding in tables:
        oid = binding["object_id"]
        values[oid] = {c["id"]: c["id"] for c in objects[oid]["grid"]["cells"] if not c["covered_by"]}
    probes = {}
    for binding in images:
        oid = binding["object_id"]
        w, h = _local_box(objects[oid])[2:]
        size = (1, 3) if w >= h else (3, 1)
        if size not in probes:
            stream = BytesIO()
            Image.new("RGB", size).save(stream, format="PNG")
            probes[size] = "data:image/png;base64," + b64encode(stream.getvalue()).decode("ascii")
        values[oid] = probes[size]
    root = fromstring(materialize_page(page, values), forbid_dtd=True)
    nodes = {}
    for node in root.iter():
        if key := node.get("id"):
            if key in nodes:
                raise ValueError("duplicate_materialized_id")
            nodes[key] = node
    matched = 0
    for binding in images:
        node = nodes[binding["slot_id"]]
        oid = binding["object_id"]
        matched += int(node.tag == _SVG + "image" and node.get("href") == values[oid]
                       and node.get("preserveAspectRatio") == "xMidYMid meet"
                       and _same(_bounds(node), _local_box(objects[oid])))
    if images:
        counts["image_replacements"] = matched
        checks["image_replacement"] = matched == len(images)
    for binding in tables:
        slot = binding["slot_id"]
        grid = nodes[slot]
        oid = binding["object_id"]
        if (grid.tag != _SVG + "svg" or not _same(_box(grid.get("viewBox")), _local_box(objects[oid]))
                or [c.get("id") for c in grid] != [f"{slot}-{key}" for key in values[oid]]
                or ["".join(cell.itertext()) for cell in grid] != list(values[oid].values())):
            checks["vector_tables"] = False
            return
    if tables:
        checks["vector_tables"] = True


def verify_asset(page: dict, asset: dict) -> dict:
    """Check object coverage and geometry against the selected source page."""
    checks, counts, unverified = {}, {}, set()
    try:
        from .assets import materialize_asset

        source = _index(page["objects"], "id")
        objects = _source_layers(page, source)
        counts.update(objects=len(source), groups=len(source) - len(objects))
        bindings = _index(asset["bindings"], "object_id")
        unsupported = set(asset["unsupported"])
        counts["unsupported"] = len(unsupported)
        checks["unsupported_ids"] = unsupported <= source.keys() and len(unsupported) == len(asset["unsupported"])
        root = _parse(asset["svg"])
        checks["svg_parsed"] = True
        checks["canvas"] = _canvas_matches(root, page)
        checks["empty_template"] = not any(part.strip() for part in root.itertext())
        layers = _layers(root)
        present = {k: obj for k, obj in objects.items() if k in layers}
        missing = {obj["id"] for k, obj in objects.items() if k not in layers}
        expected_slots = {obj["id"] for obj in present.values() if _slot_kind(obj)}
        counts.update(missing=len(missing), unexpected=len(layers.keys() - objects.keys()),
                      elements=len(layers), bindings=len(bindings), expected_bindings=len(expected_slots))
        checks["element_ids"] = missing <= unsupported and not counts["unexpected"]
        checks["binding_ids"] = expected_slots == bindings.keys()
        checks["z_order"] = list(present) == list(layers)
        if unsupported:
            unverified.add("unsupported_objects")
        if not present:
            unverified.add("no_drawable_objects")
        else:
            _check_geometry(present, layers, bindings, checks, counts, unverified)
        if "table_assets" in page:
            _verify_media(page, checks, counts)
            tables = [o for o in source.values() if o["kind"] == "table"]
            if tables:
                table_assets = page["table_assets"]
                counts["tables_verified"] = sum(
                    o["id"] in table_assets and _table_round_trip(o, table_assets[o["id"]])
                    for o in tables
                )
                checks["table_cells_and_merges"] = counts["tables_verified"] == len(tables) == len(table_assets)
                if checks["table_cells_and_merges"]:
                    unverified.discard("table_cells_and_merges")
        checks["reconstruction"] = _structure(root) == _structure(_parse(materialize_asset(asset, {})))
    except _INVALID + (ImportError,):
        checks["readback"] = False
        unverified.add("object_coverage")
    return _report(checks, counts, unverified, partial=bool(unverified - {"glyph_fit"}))


def _text_risk(text: Element, value: str, box: tuple[float, ...]) -> bool | None:
    """Keep measured layout distinct from estimates for older, unmeasured slots."""
    if "data-fit" in text.attrib:
        return {"overflow": True, "ok": False}.get(text.get("data-fit"))
    if "font-size" not in text.attrib:
        return None
    size = _number(text.get("font-size"))
    if size <= 0:
        return None
    _, _, width, height = box
    advance = 0.6 if value.isascii() else 1.0
    return size * len(value) * advance > width or size * 1.2 > height


def _structure(root: Element, *, reflow: bool = False) -> list:
    # Include child counts so moving a node between parents also changes the result.
    result = []
    for node in root.iter():
        if reflow and node.tag == _SVG + "tspan":
            continue
        if reflow and node.tag == _SVG + "text":
            if any(child.tag != _SVG + "tspan" for child in node.iter() if child is not node):
                raise ValueError("invalid_text_reflow")
            result.append((node.tag, node.get("id")))
            continue
        attrs = node.attrib.copy()
        # The materializer preserves whitespace on replaced text only.
        if node.tag == _SVG + "text" and node.text and attrs.get(_XML_SPACE) == "preserve":
            del attrs[_XML_SPACE]
        result.append((node.tag, attrs, len(node)))
    return result


def _expected_reflow(asset: dict, layers: dict, structure: list) -> list:
    """Check label backplates against the precomputed reservation, not the observed paint."""
    from .assets import _fmt

    expected = None
    for binding in asset["bindings"]:
        panel = binding.get("reflow_panel")
        if not panel:
            continue
        slot = binding["slot_id"]
        label = layers["object-" + slot[5:]].find(_SVG + "text")
        if label is None or "data-reflow-box" not in label.attrib:
            continue
        box = binding["reflow_box"]
        if label.get("data-reflow-box") != " ".join(map(_fmt, box)) or label.get("data-fit") != "ok":
            raise ValueError("invalid_label_reservation")
        if expected is None:
            original = _parse(asset["svg"])
            expected = _layers(original)
        group = expected[panel]
        if (len(group) != 1 or group[0].tag != _SVG + "rect" or group.get("data-layer") != "decoration"
                or not _same(_bounds(group[0]), _box(binding["box"]))):
            raise ValueError("invalid_label_panel")
        group[0].set("x", _fmt(box[0]))
        group[0].set("width", _fmt(box[2]))
    return structure if expected is None else _structure(original, reflow=True)


@dataclass
class ReplacementEvidence:
    """Ephemeral, per-probe paint witnesses. Never serialize into the registration."""
    risks: dict[str, set[str]] = field(default_factory=dict)
    layers: dict[str, dict[str, bytes]] = field(default_factory=dict)

    def preserves(self, other: ReplacementEvidence, changed: set[str]) -> bool:
        if self.risks != other.risks or self.layers.keys() != other.layers.keys():
            return False
        for probe, before in self.layers.items():
            after = other.layers[probe]
            if before.keys() != after.keys() or any(
                before[key] != after[key] for key in before.keys() - changed
            ):
                return False
        return True


def _probe(asset: dict, targets: dict, probe: str | float, structure: list, *,
           witnesses: tuple[set[str], dict[str, bytes]] | None = None) -> dict:
    from .assets import materialize_asset

    values = {}
    for i, obj in enumerate(targets.values(), 1):
        if isinstance(probe, str):
            value = f"{probe}{i}"
        else:
            size = max(1, min(65536, round((obj.get("chars") or 8) * probe)))
            value = chr(0xAC00 + i % 11172) * size
        values[obj["id"]] = value
    root = _parse(materialize_asset(asset, values))
    layers = _layers(root)
    if witnesses is not None:
        # Compare every unchanged text layer and every backplate after line
        # breaking and reflow, not just the set of overflowing bindings.
        for layer_id, layer in layers.items():
            key = targets[layer_id]["id"] if layer_id in targets else "panel:" + layer_id
            witnesses[1][key] = hashlib.sha256(tostring(layer)).digest()
    replaced = risk = unknown = longer = 0
    for key, obj in targets.items():
        value = values[obj["id"]]
        if key not in layers:
            continue
        texts = list(layers[key].iter(_SVG + "text"))
        if len(texts) != 1 or "".join(texts[0].itertext()) != value:
            continue
        replaced += 1
        chars = obj.get("chars", 0)
        longer += int(isinstance(chars, int) and 0 < chars < len(value))
        estimate = _text_risk(texts[0], value, _local_box(obj))
        if witnesses is not None and estimate is True:
            witnesses[0].add(obj["id"])
        risk += int(estimate is True)
        unknown += int(estimate is None)
    return {
        "parsed": True,
        "structure_preserved": _structure(root, reflow=True) == _expected_reflow(asset, layers, structure) and
        ["".join(node.itertext()) for node in root.iter(_SVG + "text")] == list(values.values()),
        "replaced": replaced,
        "longer_than_source": longer,
        "overflow_risk": risk,
        "fit_unknown": unknown,
    }


def verify_variants(page: dict, asset: dict, *, proof: ReplacementEvidence | None = None) -> dict:
    """Read back independently marked replacements without retaining any probe text."""
    checks, counts, cases = {}, {}, {}
    unverified = set()
    try:
        objects = _index(page["objects"], "id")
        targets = {k: obj for k, obj in _source_layers(page, objects).items() if _slot_kind(obj) == "text"}
        counts["text_slots"] = len(targets)
        if not targets:
            return _report({}, counts, {"no_text_slots"})
        unverified.add("glyph_fit")
        root = _parse(asset["svg"])
        layers = _layers(root)
        bindings = _index(asset["bindings"], "object_id")
        unsupported = set(asset["unsupported"])
        counts["unsupported"] = sum(obj["id"] in unsupported for obj in targets.values())
        if counts["unsupported"]:
            unverified.add("unsupported_objects")
        mapped = {key: obj for key, obj in targets.items() if key in layers
                  and _matches_slot(layers[key], obj, bindings.get(obj["id"], {}))
                  and _matches_geometry(layers[key], obj)}
        counts["unmapped"] = len(targets) - len(mapped)
        checks["source_mapping"] = not counts["unmapped"]
        if not mapped:
            return _report(checks, counts, unverified | {"text_replacement"})
        structure = _structure(root, reflow=True)
    except _INVALID:
        return _report({"variant_input": False}, counts, {"text_replacement"})

    for name, probe in _PROBES.items():
        try:
            witnesses = None
            if proof is not None:
                proof.risks[name] = set()
                proof.layers[name] = {}
                witnesses = proof.risks[name], proof.layers[name]
            case = _probe(asset, mapped, probe, structure, witnesses=witnesses)
        except _INVALID + (ImportError,):
            case = {"parsed": False, "replaced": 0}
        cases[name] = case
        checks[name] = case["replaced"] == len(mapped) and case.get("structure_preserved", False)
    counts["overflow_risk"] = sum(case.get("overflow_risk", 0) for case in cases.values())
    counts["fit_unknown"] = sum(case.get("fit_unknown", 0) for case in cases.values())
    if counts["fit_unknown"]:
        unverified.add("font_size")
    if not all(checks.values()):
        unverified.add("text_replacement")
    partial = bool(counts["overflow_risk"] or counts["fit_unknown"] or counts["unsupported"])
    return {**_report(checks, counts, unverified, partial=partial), "cases": cases}
