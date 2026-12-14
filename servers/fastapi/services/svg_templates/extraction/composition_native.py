"""Bind only server-painted v8 data to the ordinary authored native contract."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import json
from xml.etree import ElementTree as ET

from services.generation_core.drivers.svg.native_declarations import (
    CHART_ATTRIBUTE, TABLE_ATTRIBUTE, NativeDecline,
)
from services.generation_core.drivers.svg.native_geometry import normalize_cell, normalize_text
from utils.hashing import canonical_json_digest
from utils.svg_validation import SVG_NS, validate_svg
from .vector_graphics import svg_number

_NS = "{" + SVG_NS + "}"


@dataclass(frozen=True)
class NativePlan:
    attribute: str
    group_id: str
    declaration: str
    children: tuple[ET.Element, ...] = ()


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _table(candidate, page, fields, group):
    rows = [page["columns"], *page["rows"]]
    cells = candidate.cells
    children = list(candidate.layer)
    by_key = {key: node for node, key in fields.items() if node.get("id") in cells}
    overlays = []
    cursor = 0
    for i, row in enumerate(rows):
        keys = [f"rows.{i-1}.{j}" if i else f"columns.{j}" for j in range(len(row))]
        boxes = [cells[by_key[key].get("id")] for key in keys]
        band = children[cursor]
        cursor += 1
        left, top, _, height = boxes[0]
        end = boxes[-1][0] + boxes[-1][2]
        reason = "native_table_component_grid_unproven"
        _require(band.tag == "rect" and set(band.attrib) == {"x", "y", "width", "height", "fill"}
                 and (band.get("x"), band.get("y"), band.get("height")) ==
                 tuple(map(svg_number, (left, top, height))), reason)
        # One partitioned row supplies the grid for publication and Office
        # styling. Keep all other bands continuous, especially the header.
        # Rules and data bars remain SVG overlays outside the table.
        if i != len(rows) - 1:
            group.append(ET.Element(_NS + "rect", {**band.attrib, "width": svg_number(end - left)}))
        edge = left
        for key, value, (x, y, width, h) in zip(keys, row, boxes, strict=True):
            _require(normalize_cell(value) == value, "native_table_component_text_inexact")
            _require((x, y, h) == (edge, top, height) and width > 0, reason)
            edge += width
            if i == len(rows) - 1:
                group.append(ET.Element(_NS + "rect", {**band.attrib, "x": svg_number(x),
                                                       "width": svg_number(width)}))
            if i:
                rule = children[cursor]
                cursor += 1
                _require(rule.tag == "rect" and (rule.get("x"), rule.get("y"), rule.get("width")) ==
                         tuple(map(svg_number, (x, y, width))) and 0 < float(rule.get("height")) < h, reason)
                overlays.append(rule)
                if children[cursor].tag == "rect":
                    # V8 can draw a full-length track beneath the value.
                    # Require the same origin and thickness and prove both
                    # paints occupy only the reserved lane of this cell.
                    track = children[cursor]
                    if track.get("data-source-field") is None:
                        cursor += 1
                        overlays.append(track)
                    bar = children[cursor]
                    cursor += 1
                    bx, by, bw, bh = (float(bar.get(k)) for k in ("x", "y", "width", "height"))
                    lane = float(track.get("width"))
                    _require(bar.tag == "rect" and bar.get("data-source-field") == key
                             and all(track.get(k) == bar.get(k) for k in ("x", "y", "height"))
                             and x <= bx and y <= by and by + bh <= y + h and 0 < bw <= lane
                             and bx + lane <= candidate.bounds[by_key[key].get("id")][0],
                             "native_table_component_bar_unproven")
                    overlays.append(bar)
            _require(children[cursor] is by_key[key], reason)
            group.append(children[cursor])
            cursor += 1
        # A calculated share is neither an input column nor an editable source value.
        tail = float(band.get("width")) - (end - left)
        if candidate.derived:
            share = f"derived.share.{i-1}" if i else "derived.share.heading"
            _require(tail > 0 and fields.get(children[cursor]) == share, reason)
            overlays.append(ET.Element(_NS + "rect", {**band.attrib, "x": svg_number(end),
                                                      "width": svg_number(tail)}))
            overlays.append(children[cursor])
            cursor += 1
        else:
            _require(abs(tail) < .001, reason)
    _require(len(by_key) == sum(map(len, rows)), "native_table_component_cells_unproven")
    return {"rows": rows, "headerRows": 1}, [group, *overlays, *children[cursor:]]


def _chart(candidate, choice, fields, group):
    page = choice.page
    if choice.name != "ranked_bars":
        raise ValueError({
            "period_line": "native_chart_segmented_line_unsupported",
            "paired_dumbbell": "native_chart_dumbbell_unsupported",
            "signed_focus": "native_chart_signed_geometry_unsupported",
        }.get(choice.name, "native_chart_type_unsupported"))
    children = list(candidate.layer)
    categories = [item["label"] for item in page["series"]]
    values = [item["value"] for item in page["series"]]
    unit = page["unit"]
    _require(all(normalize_text(s) == s for s in [unit, *categories]) and
             all(type(v) in (int, float) and float(v) == v and v > 0 for v in values),
             "native_chart_component_value_inexact")
    reason = "native_chart_component_marks_unproven"
    _require(fields.get(children[0]) == "unit", reason)
    group.append(children[0])
    backgrounds, shares = [], []
    cursor = 1
    if candidate.derived:
        _require(fields.get(children[cursor]) == "derived.share.heading", reason)
        shares.append(children[cursor])
        cursor += 1
    for i in range(len(values)):
        # Exactly one mark immediately precedes each row's bound labels.
        # Other row paint stays behind the chart, notes and bands stay outside.
        start = cursor
        while children[cursor].tag in ("rect", "line"):
            cursor += 1
        _require(cursor > start and children[cursor-1].tag == "rect", reason)
        backgrounds.extend(children[start:cursor-1])
        group.append(children[cursor-1])
        if candidate.derived:
            _require(fields.get(children[cursor]) == f"derived.share.{i}", reason)
            shares.append(children[cursor])
            cursor += 1
        for field in ("label", "value"):
            _require(fields.get(children[cursor]) == f"series.{i}.{field}", reason)
            group.append(children[cursor])
            cursor += 1
    raw = {"chartType": "bar", "categories": categories,
           "series": [{"name": unit, "values": values}],
           "categoryOrder": "topToBottom", "markers": False,
           "valueLabels": {"shown": True, "position": "outsideEnd"}}
    return raw, [*backgrounds, group, *shares, *children[cursor:]]


def capture_native(candidate, choice, content, context):
    """Capture paths before projection. References follow the same in-place
    font and attribute sanitization as the ordinary layer, including overlays.
    """
    kind = choice.page["type"]
    if kind not in ("table", "chart"):
        return None
    attribute = TABLE_ATTRIBUTE if kind == "table" else CHART_ATTRIBUTE
    digest = canonical_json_digest({"content": content, "page": context["page_index"],
                                    "frame": context["frame_digest"], "pattern": choice.name})
    group_id = f"body-native-{kind}-" + digest.removeprefix("sha256:")[:24]
    group = ET.Element(_NS + "g", id=group_id)
    try:
        fields = {n: candidate.bindings[n.get("id")] for n in candidate.layer if n.tag == "text"}
        if kind == "table":
            raw, children = _table(candidate, choice.page, fields, group)
        else:
            raw, children = _chart(candidate, choice, fields, group)
        data = json.dumps(raw, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    except (ValueError, KeyError, IndexError, TypeError, OverflowError) as exc:
        reason = str(exc) if str(exc).startswith("native_") else "native_component_binding_unproven"
        return NativePlan(attribute, group_id, NativeDecline(reason))
    return NativePlan(attribute, group_id, data, tuple(children))


def attach_native(plan, scratch, placeholder, marker, canvas):
    """Commit only after the unmodified marker and merged page passed validation."""
    if not plan.children:
        marker.set(plan.attribute, plan.declaration)
        return False
    placeholder.extend(deepcopy(plan.children))
    try:
        validate_svg(ET.tostring(scratch, encoding="unicode"), width=canvas[0], height=canvas[1],
                     allow_system_page_number=False)
    except (ValueError, TypeError, RecursionError):
        marker.set(plan.attribute, NativeDecline("native_component_group_invalid"))
        return False
    group = next(child for child in placeholder if child.get("id") == plan.group_id)
    group.set(plan.attribute, plan.declaration)
    marker.extend(placeholder)
    return True
