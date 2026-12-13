"""Relative raster evidence for an isolated style edit, never an Office fidelity claim."""

from __future__ import annotations

from base64 import b64decode
from copy import deepcopy
from hashlib import sha256
import math
import re
from xml.etree.ElementTree import ParseError

from defusedxml.ElementTree import fromstring
from defusedxml.common import DefusedXmlException

from .assets import SVG_NS, build_assets, materialize_page
from .design_variants import _intersects, _is_text, _text_styles, _valid_box


_SVG = f"{{{SVG_NS}}}"
_UNPROVEN = "svg_template_raster_unproven"


def _paint_box(obj):
    box = obj["box"]
    if not _valid_box(box) or min(box[2:]) <= 0:
        raise ValueError(_UNPROVEN)
    if "corners" in obj:
        # Rotation, reflection and inherited transforms use the four original
        # corners. Never trust a disjoint envelope for a different transform.
        p, q, r, s = obj["corners"]
        for axis in (0, 1):
            values = [point[axis] for point in (p, q, r, s)]
            if (not all(map(math.isfinite, values))
                    or abs(p[axis] + r[axis] - q[axis] - s[axis]) > .001
                    or abs(min(values) - box[axis]) > .001
                    or abs(max(values) - box[axis] - box[axis+2]) > .001):
                raise ValueError(_UNPROVEN)
        if abs((q[0]-p[0]) * (s[1]-p[1]) - (s[0]-p[0]) * (q[1]-p[1])) < .0001:
            raise ValueError(_UNPROVEN)
    elif obj["style"].get("rotation") or obj.get("flip_h") or obj.get("flip_v"):
        raise ValueError(_UNPROVEN)
    return box


def _image_boxes(page):
    boxes = []
    groups = set()
    canvas = [0, 0, page["width"], page["height"]]
    if type(page["source_page"]) is not int or page["source_page"] < 0:
        raise ValueError(_UNPROVEN)
    if "slots" in page and any((slot["object_id"], slot["kind"]) != (obj["id"], obj["kind"])
                               for slot, obj in zip(page["slots"], page["objects"], strict=True)):
        raise ValueError(_UNPROVEN)
    for z, obj in enumerate(page["objects"]):
        if obj["z"] != z or ("parent_id" in obj and obj["parent_id"] not in groups):
            raise ValueError(_UNPROVEN)
        if obj["kind"] == "group":
            groups.add(obj["id"])
        if obj["kind"] != "image":
            if obj.get("asset_hash"):
                raise ValueError(_UNPROVEN)
            continue
        # The current replay contract paints whole rectangular PNG/JPEGs.
        # An omitted OOXML effect or crop is not evidence of its preservation.
        box = _paint_box(obj)
        if (obj["issues"] or not obj["source_id"]
                or not re.fullmatch(r"sha256:[0-9a-f]{64}", obj["source_xml_digest"])
                or not re.fullmatch(r"[0-9a-f]{64}", obj["asset_hash"])
                or any(obj.get(k) for k in ("crop", "fill_rect", "tiled", "effects", "mask", "clip", "clip_path"))
                or obj["style"].get("opacity", 1) <= 0
                or not _intersects(box, canvas)):
            raise ValueError(_UNPROVEN)
        boxes.append(box)
    return boxes


def _isolated_changes(source, candidate, boxes):
    # Groups are flattened by the reader. Keep the entire ancestor chain,
    # paint order and all non-style fields, even for fully occluded objects.
    for key in ("source_page", "width", "height", "background", "slots", "groups", "relations"):
        if source.get(key) != candidate.get(key):
            raise ValueError(_UNPROVEN)
    changed_text = set()
    for old, new in zip(source["objects"], candidate["objects"], strict=True):
        if old == new:
            continue
        text = _is_text(old)
        if text and old.get("typography"):
            changed_text.add(old["id"])
        elif text or old["kind"] != "shape":
            raise ValueError(_UNPROVEN)
        allowed = ("text_color", "font_size", "font_weight") if text else ("fill", "stroke", "stroke_width")
        restored = deepcopy(new)
        for before, after in zip(_text_styles(old), _text_styles(restored), strict=True):
            for key in allowed:
                if key in before:
                    after[key] = before[key]
                else:
                    after.pop(key, None)
        if restored != old:
            raise ValueError(_UNPROVEN)
        box = _paint_box(old)
        margin = max(obj["style"].get("stroke_width", 0) for obj in (old, new)) / 2 + 1
        if any(_intersects(box, image, margin) for image in boxes):
            raise ValueError(_UNPROVEN)
    return changed_text


def _readback(page, svg, changed_text, source_values):
    asset = page["asset"]
    if (not isinstance(svg, str) or not svg or len(svg) > 64 * 1024 * 1024
            or asset["unsupported"] or asset != build_assets(page)):
        raise ValueError(_UNPROVEN)
    root = fromstring(svg, forbid_dtd=True)
    nodes = {}
    for node in root.iter():
        if key := node.get("id"):
            if key in nodes:
                raise ValueError(_UNPROVEN)
            nodes[key] = node

    objects = {o["id"]: o for o in page["objects"]}
    values = {}
    for binding in asset["bindings"]:
        oid, kind = binding["object_id"], binding["kind"]
        obj, node = objects[oid], nodes[binding["slot_id"]]
        if kind == "image" and node.tag == _SVG + "image":
            value = node.attrib["href"]
            raw = b64decode(value.split(",", 1)[1], validate=True)
            if sha256(raw).hexdigest() != obj["asset_hash"]:
                raise ValueError(_UNPROVEN)
        elif kind == "chart" and source_values is not None:
            from .chart_preview import verify_chart
            value = source_values[oid]
            if not verify_chart(root, node, value, obj):
                raise ValueError(_UNPROVEN)
        elif kind == "table" and node.tag == _SVG + "svg" and obj["grid"]["valid"]:
            # Use the same merged-cell anchors as source capture. Compare the
            # frozen content hash before reconstructing the complete SVG below.
            value = {}
            for cell in obj["grid"]["cells"]:
                if cell["covered_by"]:
                    continue
                anchor = nodes[binding["slot_id"] + "-" + cell["id"]]
                copy = "".join(anchor.itertext())
                if (sha256(copy.encode()).hexdigest() if copy else "") != cell["text_hash"]:
                    raise ValueError(_UNPROVEN)
                if copy:
                    value[cell["id"]] = copy
        elif kind == "text" and node.tag == _SVG + "text":
            value = "".join(node.itertext())
            if (sha256(value.encode()).hexdigest() != obj["text_hash"]
                    or (oid in changed_text and node.get("data-fit") != "ok")):
                raise ValueError(_UNPROVEN)
        else:
            raise ValueError(_UNPROVEN)
        values[oid] = value
    # The replay emitter verifies media type and decodes the raster. Require
    # its exact output, covering every ancestor transform, clip, opacity,
    # stacking position and any extra unbound paint, including on the source.
    if materialize_page(page, values) != svg:
        raise ValueError(_UNPROVEN)
    return values


def raster_preserved(source, candidate, source_svg: str, candidate_svg: str, *, source_values=None) -> bool:
    """Prove unchanged real raster paints between two source replays only."""
    try:
        boxes = _image_boxes(source)
        if not boxes:
            return False
        changed_text = _isolated_changes(source, candidate, boxes)
        return _readback(source, source_svg, changed_text, source_values) == _readback(
            candidate, candidate_svg, changed_text, source_values
        )
    except (ValueError, TypeError, AttributeError, ArithmeticError,
            ParseError, DefusedXmlException, RecursionError, OSError, LookupError):
        return False
