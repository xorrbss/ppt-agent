"""Local reusable artwork. The source package owns all text and image bytes."""
from __future__ import annotations

import base64
import binascii
import hashlib
import math
import re
from io import BytesIO
from xml.etree import ElementTree as ET

from defusedxml.ElementTree import fromstring
from defusedxml.common import DefusedXmlException
from PIL import Image

from services.svg_templates.frame_ooxml import MAX_IMAGE_BYTES, MAX_IMAGE_PIXELS, SVG_NS

from ._svg_values import FONT_FAMILY as _FAMILY, format_svg_number_4dp as _fmt

_LAYERS = {"background", "decoration", "image", "content", "data", "brand"}
_RASTER = {"image": "photo", "table": "data", "chart": "data"}
_WEIGHT = re.compile(r"normal|bold|[1-9][0-9]{0,2}|1000")
_COLOR = re.compile(r"none|#[0-9a-fA-F]{6}")
_INVALID = "svg_template_asset_invalid"


def _number(value, low=-10_000_000, high=10_000_000) -> float:
    if type(value) not in (int, float) or not low <= value <= high or not math.isfinite(value):
        raise ValueError(_INVALID)
    return round(float(value), 4) or 0.0


def _color(style, key, default="none"):
    color = style.get(key, default)
    if not isinstance(color, str) or not _COLOR.fullmatch(color):
        raise ValueError(_INVALID)
    return color


def _token(page_index, object_id):
    return hashlib.sha256(f"{page_index}:{object_id}".encode()).hexdigest()[:24]


def _polygon(geometry, w, h, adj):
    def fraction(key, default=50000):
        return max(0, adj.get(key, default)) / 100000

    if geometry == "triangle":
        return [(min(1, fraction("adj")) * w, 0), (w, h), (0, h)]
    if geometry == "rtTriangle":
        return [(0, 0), (w, h), (0, h)]
    if geometry == "diamond":
        return [(w / 2, 0), (w, h / 2), (w / 2, h), (0, h / 2)]
    if geometry in {"chevron", "homePlate"}:
        depth = min(w, min(w, h) * fraction("adj"))
        points = [(0, 0), (w - depth, 0), (w, h / 2), (w - depth, h), (0, h)]
        if geometry == "chevron":
            points.append((depth, h / 2))
        return points
    if geometry in {"rightArrow", "leftArrow", "upArrow", "downArrow", "upDownArrow", "leftRightArrow"}:
        vertical = geometry in {"upArrow", "downArrow", "upDownArrow"}
        length, breadth = (h, w) if vertical else (w, h)
        double = geometry in {"upDownArrow", "leftRightArrow"}
        head = min(length / (2 if double else 1), min(w, h) * fraction("adj2"))
        shoulder = length - head
        inset = breadth * (1 - min(1, fraction("adj1"))) / 2
        points = [(shoulder, inset), (shoulder, 0), (length, breadth / 2),
                  (shoulder, breadth), (shoulder, breadth - inset)]
        if double:
            points.extend([(head, breadth - inset), (head, breadth), (0, breadth / 2),
                           (head, 0), (head, inset)])
        else:
            points.extend([(0, breadth - inset), (0, inset)])
        if geometry in {"leftArrow", "upArrow"}:
            points = [(length - u, v) for u, v in points]
        return [(v, u) for u, v in points] if vertical else points
    return None


def round_rect_radius(w, h, adjustments):
    return min(w, h) * min(50000, max(0, adjustments.get("adj", 16667))) / 100000


def _paint(parent, geometry, box, style, adjustments, *, text):
    """Return False when the shape can't be represented, even if it has a text slot."""
    x, y, w, h = box
    line = geometry in {"line", "straightConnector1"}
    stroke = _color(style, "stroke")
    width = _number(style.get("stroke_width", 1), 0)
    fill = "none" if line else _color(style, "fill")
    if fill == "none" and (stroke == "none" or not width):
        return text and geometry in {"", "text", "textBox", "rect", "roundRect", "ellipse"}
    attrs = {"fill": fill, "stroke": stroke, "stroke-width": _fmt(width)}
    for key, attr in (("opacity", "fill-opacity"), ("stroke_opacity", "stroke-opacity")):
        if key in style:
            attrs[attr] = _fmt(_number(style[key], 0, 1))
    if line:
        ET.SubElement(parent, "line", attrs, x1=_fmt(x), y1=_fmt(y),
                      x2=_fmt(x + w), y2=_fmt(y + h))
    elif geometry in {"rect", "roundRect"} or (text and geometry in {"", "text", "textBox"}):
        if geometry == "roundRect":
            attrs["rx"] = _fmt(round_rect_radius(w, h, adjustments))
        ET.SubElement(parent, "rect", attrs, x=_fmt(x), y=_fmt(y), width=_fmt(w), height=_fmt(h))
    elif geometry == "ellipse":
        ET.SubElement(parent, "ellipse", attrs, cx=_fmt(x + w / 2), cy=_fmt(y + h / 2),
                      rx=_fmt(w / 2), ry=_fmt(h / 2))
    elif points := _polygon(geometry, w, h, adjustments):
        ET.SubElement(parent, "polygon", attrs, points=" ".join(f"{_fmt(x+a)},{_fmt(y+b)}" for a, b in points))
    else:
        return False
    return True


def _text_slot(parent, slot_id, box, style):
    x, y, _, h = box
    size = _number(style.get("font_size", min(16, h)), 0.0001)
    attrs = {"font-size": _fmt(size), "fill": _color(style, "text_color", "#000000")}
    family = style.get("font_family")
    if family:
        if not isinstance(family, str) or not _FAMILY.fullmatch(family):
            raise ValueError(_INVALID)
        attrs["font-family"] = family
    if "font_weight" in style:
        weight = str(style["font_weight"])
        if not _WEIGHT.fullmatch(weight):
            raise ValueError(_INVALID)
        attrs["font-weight"] = weight
    ET.SubElement(parent, "text", attrs, id=slot_id, x=_fmt(x), y=_fmt(y + size * 0.85))


def _drawing_box(obj, box, parent):
    # The reader returns an axis-aligned envelope and the four transformed
    # corners. Reapplying the rotation to the envelope would change its size.
    if "corners" in obj:
        p, q, _, s = [[_number(v) for v in point] for point in obj["corners"]]
        w, h = math.dist(p, q), math.dist(p, s)
        if not (w or h):
            return [0, 0, 0, 0]
        if w:
            a, b = (q[0] - p[0]) / w, (q[1] - p[1]) / w
        if h:
            c, d = (s[0] - p[0]) / h, (s[1] - p[1]) / h
        if not w:
            a, b = d, -c
        if not h:
            c, d = -b, a
        matrix = " ".join(map(_fmt, (a, b, c, d, *p)))
        parent.set("transform", f"matrix({matrix})")
        return [0, 0, w, h]
    x, y, w, h = box
    rotation = _number(obj.get("style", {}).get("rotation", 0))
    if rotation:
        parent.set("transform", f"rotate({_fmt(rotation)} {_fmt(x + w/2)} {_fmt(y + h/2)})")
    return box


def _title_candidate(objects, slots, height):
    """Prefer a declared title. Otherwise use a prominent top text slot as a hint only."""
    candidates = []
    for obj in objects:
        if obj["kind"] != "text" or obj["layer"] != "content":
            continue
        role = slots.get(obj["id"], {}).get("role") or obj.get("role")
        if role == "title":
            return obj["id"]
        size = obj.get("style", {}).get("font_size", 0)
        if not role and size and obj["box"][1] < height * 0.3:
            candidates.append(obj)
    if candidates:
        return max(candidates, key=lambda obj: (obj["style"]["font_size"], -obj["box"][1]))["id"]
    return None


def build_assets(page: dict) -> dict:
    """Build one value-free SVG. Input boxes are already in absolute canvas coordinates."""
    w, h = (_number(page[k], 0.0001) for k in ("width", "height"))
    root = ET.Element("svg", xmlns=SVG_NS, width=_fmt(w), height=_fmt(h),
                      viewBox=f"0 0 {_fmt(w)} {_fmt(h)}")
    bindings, unsupported = [], []
    slots = {slot["object_id"]: slot for slot in page.get("slots", [])}
    from .reflow import reserve_whitespace
    panels = {}
    reservations = reserve_whitespace(page, slots, panels=panels) if slots else {}
    title = _title_candidate(page["objects"], slots, h)
    groups = {}
    for group in page.get("groups", []):
        for member in group["object_ids"]:
            groups.setdefault(member, []).append(group["id"])
    seen, tokens = set(), set()
    for obj in page["objects"]:
        oid, kind, layer = obj["id"], obj["kind"], obj["layer"]
        if (not isinstance(oid, str) or not re.fullmatch(r"[\w:-]{1,128}", oid)
                or oid in seen or layer not in _LAYERS):
            raise ValueError(_INVALID)
        seen.add(oid)
        style = obj.get("style", {})
        geometry = obj.get("geometry", "")
        envelope = [_number(v) for v in obj["box"]]
        issues = obj.get("issues", [])
        incomplete = (any(obj.get(k) for k in ("effects", "crop", "fill_rect", "tiled", "text_clipped"))
                      or any(s.endswith("_unsupported") for s in issues)
                      or (kind in {"text", "shape"} and obj.get("asset_hash")))
        if kind == "group":
            # Children are independently positioned and ordered by the reader.
            if incomplete or "group_transform_invalid" in issues or style.get("opacity", 1) != 1:
                unsupported.append(oid)
            continue
        if kind == "line" and geometry in {"", "rect"}:
            geometry = "line"
        slot = slots.get(oid, {})
        token = _token(page["source_page"], oid)
        if re.fullmatch(r"slot-[0-9a-f]{16}", slot.get("id", "")):
            token = slot["id"][5:]
        if token in tokens:
            raise ValueError(_INVALID)
        tokens.add(token)
        parent = ET.Element("g", {"id": f"object-{token}", "data-layer": layer})
        x, y, width, height = box = _drawing_box(obj, envelope, parent)
        if (width < 0 or height < 0 or not (width or height)
                or ((not width or not height) and geometry not in {"line", "straightConnector1"})):
            unsupported.append(oid)
            continue
        if incomplete:
            unsupported.append(oid)
        if kind in _RASTER and "opacity" in style:
            parent.set("opacity", _fmt(_number(style["opacity"], 0, 1)))
        text = kind == "text" or (kind == "shape" and bool(obj.get("text_hash") or obj.get("chars")))
        if kind == "line" and geometry not in {"line", "straightConnector1"}:
            unsupported.append(oid)
        elif kind in {"text", "shape", "line"}:
            if not _paint(parent, geometry, box, style, obj.get("adjustments", {}), text=text):
                unsupported.append(oid)
        elif kind == "image" and geometry not in {"", "rect", "image", "picture", "pic"}:
            unsupported.append(oid)
        elif kind not in _RASTER:
            unsupported.append(oid)
            continue
        if text or kind in _RASTER:
            slot_id = f"slot-{token}"
            if text:
                _text_slot(parent, slot_id, box, style)
            else:
                ET.SubElement(parent, "image", id=slot_id, x=_fmt(x), y=_fmt(y),
                              width=_fmt(width), height=_fmt(height), preserveAspectRatio="xMidYMid meet")
            role = "body" if text else _RASTER[kind]
            if text and oid == title:
                role = "title"
            if layer in {"brand", "data"}:
                role = layer
            binding = {"object_id": oid, "slot_id": slot_id, "kind": "text" if text else kind,
                       "role": role, "layer": layer, "box": envelope}
            if text and obj.get("typography"):
                binding.update(typography=obj["typography"], text_hash=obj.get("text_hash"),
                               local_box=list(box), style=style)
                if oid in reservations:
                    if oid not in panels:
                        binding["reflow_box"] = reservations[oid]
                    elif (len(root) and root[-1].get("data-layer") == "decoration"
                          and len(root[-1]) == 1 and root[-1][0].tag == "rect"
                          and "transform" not in root[-1].attrib and "transform" not in parent.attrib
                          and all(root[-1][0].get(k) == _fmt(v)
                                  for k, v in zip(("x", "y", "width", "height"), envelope))):
                        binding["reflow_box"] = reservations[oid]
                        binding["reflow_panel"] = root[-1].get("id")
            if oid in groups:
                binding["group_ids"] = groups[oid]
            bindings.append(binding)
        if len(parent):
            root.append(parent)
    return {"svg": ET.tostring(root, encoding="unicode"), "bindings": bindings, "unsupported": list(dict.fromkeys(unsupported))}


# Only the value-free grammar produced above is accepted. In particular a
# previously materialized SVG (href or text), CSS or linked content is invalid.
_NUM = r"-?[0-9]{1,8}(?:\.[0-9]{1,4})?"
_POINT = rf"{_NUM},{_NUM}"
_PAINT = "fill stroke stroke-width fill-opacity stroke-opacity"
_TAGS = {
    "svg": "width height viewBox",
    "g": "id data-layer transform opacity",
    "rect": f"x y width height rx {_PAINT}",
    "line": f"x1 y1 x2 y2 {_PAINT}",
    "ellipse": f"cx cy rx ry {_PAINT}",
    "polygon": f"points {_PAINT}",
    "text": "id x y font-size font-family font-weight fill",
    "image": "id x y width height preserveAspectRatio",
}
_ATTRS = {
    "id": re.compile(r"(?:object|slot)-[a-f0-9]{16}(?:[a-f0-9]{8})?"),
    "data-layer": re.compile("|".join(sorted(_LAYERS))),
    "viewBox": re.compile(rf"0 0 {_NUM} {_NUM}"),
    "transform": re.compile(rf"rotate\({_NUM} {_NUM} {_NUM}\)|matrix\({_NUM}(?: {_NUM}){{5}}\)"),
    "points": re.compile(rf"{_POINT}(?: {_POINT}){{2,9}}"),
    "preserveAspectRatio": re.compile("xMidYMid meet"),
    "fill": _COLOR,
    "stroke": _COLOR,
    "font-family": _FAMILY,
    "font-weight": _WEIGHT,
}
_NUMBER = re.compile(_NUM)


def _read_template(svg):
    if not isinstance(svg, str) or len(svg) > 8 * 1024 * 1024:
        raise ValueError(_INVALID)
    try:
        root = fromstring(svg, forbid_dtd=True)
    except (ET.ParseError, DefusedXmlException, UnicodeError, LookupError) as exc:
        raise ValueError(_INVALID) from exc

    def check(node, allowed):
        name = node.tag.removeprefix(f"{{{SVG_NS}}}")
        if node.tag != f"{{{SVG_NS}}}{name}" or name not in allowed or node.text or node.tail:
            raise ValueError(_INVALID)
        node.tag = name
        for key, value in node.attrib.items():
            if key not in _TAGS[name].split() or not _ATTRS.get(key, _NUMBER).fullmatch(value):
                raise ValueError(_INVALID)

    check(root, {"svg"})
    root.attrib = {"xmlns": SVG_NS, **root.attrib}
    slots = {}
    leaf_tags = _TAGS.keys() - {"svg", "g"}
    for group in root:
        check(group, {"g"})
        for node in group:
            check(node, leaf_tags)
            if len(node):
                raise ValueError(_INVALID)
            if node.tag in {"text", "image"}:
                key = node.get("id", "")
                if not key.startswith("slot-") or key in slots or group.get("id") != "object-" + key[5:]:
                    raise ValueError(_INVALID)
                slots[key] = node
    return root, slots


def _approved_image(uri):
    header, _, payload = uri.partition(",")
    fmt = {"data:image/png;base64": "PNG", "data:image/jpeg;base64": "JPEG"}.get(header)
    if not fmt or len(payload) > 4 * ((MAX_IMAGE_BYTES + 2) // 3):
        raise ValueError(_INVALID)
    try:
        raw = base64.b64decode(payload, validate=True)
        if len(raw) > MAX_IMAGE_BYTES or base64.b64encode(raw).decode("ascii") != payload:
            raise ValueError(_INVALID)
        with Image.open(BytesIO(raw), formats=[fmt]) as image:
            if (max(image.size) > 8192 or image.width * image.height > MAX_IMAGE_PIXELS
                    or getattr(image, "is_animated", False)):
                raise ValueError(_INVALID)
            image.verify()
        with Image.open(BytesIO(raw), formats=[fmt]) as image:
            image.load()
    except (binascii.Error, OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError(_INVALID) from exc
    return uri


def materialize_asset(asset: dict, values: dict) -> str:
    """Replace supplied IDs only. Table and chart slots take raster previews."""
    root, slots = _read_template(asset["svg"])
    layers = {layer.get("id"): layer for layer in root}
    placements = []
    seen = set()
    budget = 32 * 1024 * 1024
    for binding in asset["bindings"]:
        oid, kind = binding["object_id"], binding["kind"]
        node = slots.pop(binding["slot_id"], None)
        if (oid in seen or node is None or kind not in {"text", *_RASTER}
                or node.tag != ("text" if kind == "text" else "image")):
            raise ValueError(_INVALID)
        seen.add(oid)
        if oid not in values:
            continue
        value = values[oid]
        if not isinstance(value, str) or len(value) > budget:
            raise ValueError(_INVALID)
        budget -= len(value)
        if kind != "text":
            node.set("href", _approved_image(value))
            continue
        if len(value) > 65536 or value.count("\n") + value.count("\r") > 2048:
            raise ValueError(_INVALID)
        if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]", value):
            raise ValueError(_INVALID)
        if binding.get("typography") and value:
            from .typeset import render_text

            normalized = value.replace("\r\n", "\n").replace("\r", "\n")
            changed = hashlib.sha256(normalized.encode("utf-8")).hexdigest() != binding.get("text_hash")
            ink = []
            report = render_text(node, normalized, binding, ink_bounds=ink)
            expanded = binding.get("reflow_box")
            if expanded and changed and (report["overflow"] or report["scale"] < 1):
                x, y, w, h = expanded
                local = binding["local_box"]
                target = [local[0] + x - binding["box"][0], local[1] + y - binding["box"][1], w, h]
                candidate = ET.Element("text", dict(node.attrib))
                trial = []
                retry = render_text(candidate, normalized, {**binding, "local_box": target},
                                    ink_bounds=trial)
                panel = binding.get("reflow_panel")
                if ((not retry["overflow"] and (report["overflow"] or retry["scale"] > report["scale"]))
                        or (not panel and report["overflow"] and retry["overflow"] and
                            (retry["lines"] < report["lines"] or
                             (retry["lines"] == report["lines"] and h > local[3])))):
                    report = retry
                    ink = trial
                    node.attrib = candidate.attrib
                    node.text = candidate.text
                    node[:] = list(candidate)
                    node.set("data-reflow-box", " ".join(map(_fmt, expanded)))
                    if panel:
                        layer = layers.get(panel)
                        ox, oy, ow, oh = binding["box"]
                        if (layer is None or len(layer) != 1 or layer[0].tag != "rect"
                                or layer.get("data-layer") != "decoration" or "transform" in layer.attrib
                                or any(layer[0].get(k) != _fmt(v) for k, v in zip(
                                    ("x", "y", "width", "height"), binding["box"]))
                                or (y, h) != (oy, oh) or x < 0 or x + w > float(root.get("width"))
                                or not 0 <= ox - x <= oh / 2 + .001
                                or not -.001 <= (x + w) - (ox + ow) <= oh / 2 + .001):
                            raise ValueError(_INVALID)
                        layer[0].set("x", _fmt(x))
                        layer[0].set("width", _fmt(w))
            style = binding.get("style", {})
            if (0 < len(ink) <= 32 and binding.get("layer") == "content"
                    and binding["local_box"] == binding.get("box") and not style.get("rotation")
                    and style.get("fill", "none") == "none" and style.get("stroke", "none") == "none"):
                placements.append((binding, node, normalized if changed else None, ink))
            if "".join(node.itertext()) != normalized:
                raise ValueError("svg_template_text_retention_mismatch")
            node.set("data-fit", "overflow" if report["overflow"] else
                     "unverified" if report["font_missing"] else "ok")
            continue
        lines = value.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        node.set("xml:space", "preserve")
        node.text = lines[0]
        for line in lines[1:]:
            ET.SubElement(node, "tspan", x=node.attrib["x"], dy="1.2em").text = line
    if slots or values.keys() - seen:
        raise ValueError(_INVALID)
    if placements:
        from .reflow import separate_rows

        separate_rows(placements)
    return ET.tostring(root, encoding="unicode")


def materialize_page(page: dict, values: dict) -> str:
    """Fill a design case by object ID, with nested cell maps for editable tables."""
    from .tables import table_svg

    asset = page["asset"]
    tables = {o["id"]: o for o in page["objects"] if o["kind"] == "table" and o.get("grid", {}).get("valid")}
    charts = {o["id"]: o for o in page["objects"]
              if o["kind"] == "chart" and isinstance(values.get(o["id"]), dict)}
    svg = materialize_asset(asset, {k: v for k, v in values.items() if k not in tables and k not in charts})
    if not tables and not charts and not page.get("background"):
        return svg
    root = fromstring(svg, forbid_dtd=True)
    nodes = {node.get("id"): node for node in root.iter(f"{{{SVG_NS}}}image")}
    for binding in asset["bindings"]:
        oid = binding["object_id"]
        if oid in charts:
            from .chart_preview import chart_group
            slot_id = binding["slot_id"]
            if binding["kind"] != "chart":
                raise ValueError(_INVALID)
            vector = chart_group(values[oid], charts.pop(oid))
            node = nodes[slot_id]
            node.tag = vector.tag
            node.attrib = {**vector.attrib, "id": slot_id}
            node.extend(vector)
            continue
        if oid not in tables:
            continue
        slot_id = binding["slot_id"]
        node = nodes[slot_id]
        box = [float(node.get(key)) for key in ("x", "y", "width", "height")]
        cells = values.get(oid, {})
        if binding["kind"] != "table" or not isinstance(cells, dict):
            raise ValueError(_INVALID)
        vector = fromstring(table_svg(tables.pop(oid)["grid"], box, cells), forbid_dtd=True)
        for cell in vector:
            cell.set("id", f"{slot_id}-{cell.attrib['id']}")
        node.tag = vector.tag
        node.attrib = {**vector.attrib, "id": slot_id}
        node.extend(vector)
    if tables or charts:
        raise ValueError(_INVALID)
    if page.get("background"):
        from .background import apply_background

        apply_background(root, page["background"])
    for element in root.iter():
        element.tag = element.tag.removeprefix(f"{{{SVG_NS}}}")
    root.set("xmlns", SVG_NS)
    return ET.tostring(root, encoding="unicode")
