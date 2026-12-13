"""Render verified, transient source charts as template previews only.

Use the server chart planner's bar layout and glyph measurements. A template
preview never grants native publication or permission to change the data.
"""
from __future__ import annotations

from math import isfinite
from xml.etree import ElementTree as ET

from services.generation_core.drivers.svg.server_chart import BOX_ATTRIBUTE, ServerChartUnsupported
from services.generation_core.drivers.svg.server_chart_v4 import _Plan, _bars, _sizes

from utils.hashing import canonical_json_digest

from . import font_metrics
from .assets import SVG_NS, _drawing_box, _fmt
from .chart_source import matches_chart

_SVG = "{" + SVG_NS + "}"
_UNPROVEN = "svg_template_chart_unproven"


def _require(test):
    if not test:
        raise ServerChartUnsupported(_UNPROVEN)


def _ink(text, box, occupied):
    """Verify the planner's estimates using the actual face and painted baseline."""
    weight = 700 if text.get("font-weight") == "bold" else 400
    face = font_metrics.resolve(text.attrib["font-family"], weight)
    size = float(text.attrib["font-size"])
    _require(face is not None and size > 0)
    text.set("font-weight", str(weight))
    x, y, width, height = box
    for span in list(text) or [text]:
        copy = span.text
        _require(copy and face.supports(copy))
        advance, left, top, right, bottom = face.measure(copy)
        offset = {"start": 0, "middle": .5, "end": 1}[text.get("text-anchor", "start")]
        origin = float(span.attrib["x"]) - offset * advance * size
        baseline = float(span.attrib["y"])
        a, b = origin + left * size, baseline + top * size
        c, d = origin + right * size, baseline + bottom * size
        _require(x <= a < c <= x + width and y <= b < d <= y + height)
        _require(not any(a < r and c > l and b < bot and d > t for l, t, r, bot in occupied))
        occupied.append((a, b, c, d))
    text.set("data-fit", "ok")


def _draw(value, obj, box, size):
    x, y, width, height = box
    paint = value.get("paint", {})
    # The auto-scaled value axis starts at zero. Labels must remain integral
    # for an integer source format. Never project a fixed or truncated scale.
    axis = value["axis"]
    _require(all(axis[k] is None for k in ("minimum", "maximum", "majorUnit")))
    _require(axis["orientation"] == "minMax" and axis["crosses"] == "autoZero")
    reserve = 8
    area = (x + reserve, y + reserve, width - 2 * reserve, height - 2 * reserve)
    node = ET.Element(_SVG + "g", {BOX_ATTRIBUTE: " ".join(map(_fmt, area))})
    horizontal = value["chartType"] == "bar"
    # OOXML minMax with a category axis on the left starts at the bottom.
    order = slice(None, None, -1 if horizontal else 1)
    series, = value["series"]
    categories = value["categories"][order]
    numbers = series["values"][order]
    labels = [str(n) for n in numbers]
    raw = {"chartType": value["chartType"], "categories": categories,
           "series": [{"name": series["name"], "values": numbers}],
           "valueLabels": {"shown": value["showValues"], "position": "outsideEnd"}}
    style = (font_metrics.FONT_FAMILY, paint.get("axis", "#344054"), size,
             (paint.get("series", "#225B98"),), {})
    plan = _Plan(node, raw, style)
    # A series name is metadata. It is not an implicit title or unit.
    plan.title, plan.suffix, plan.labels = None, "", [labels]
    info = _bars(plan, size, node, axis=True, labels=value["showValues"])
    _require(info["shown"] == value["showValues"] and info["axisMax"] >= max(numbers))
    if axis["numberFormat"] == "0":
        _require(info["majorUnit"] == int(info["majorUnit"]))
    node.attrib = {"data-template-chart": obj["chart_digest"]}
    lines = node.findall(_SVG + "line")
    for grid in lines[:-1]:
        if not value["gridlines"]:
            node.remove(grid)
        elif "grid" in paint:
            grid.set("stroke", paint["grid"])
    bars = node.findall(_SVG + "rect")
    positive = [amount for amount in numbers if amount > 0]
    _require(positive and len(bars) == len(positive))
    across, breadth, length = ("y", "height", "width") if horizontal else ("x", "width", "height")
    left, top, right, bottom = info["plot"]
    scale = (right - left if horizontal else bottom - top) / float(info["axisMax"])
    thickness = info["band"] * 100 / (100 + value["gapWidth"])
    occupied = []
    for bar, amount in zip(bars, positive, strict=True):
        extent = float(bar.get(length))
        _require(extent > 0 and abs(extent - scale * amount) < .01)
        center = float(bar.get(across)) + float(bar.get(breadth)) / 2
        bar.set(across, _fmt(center - thickness / 2))
        bar.set(breadth, _fmt(thickness))
        a, b, w, h = (float(bar.get(key)) for key in ("x", "y", "width", "height"))
        _require(w > 0 and h > 0 and x <= a and y <= b and a+w <= x+width and b+h <= y+height)
        occupied.append((a, b, a + w, b + h))
    texts = node.findall(_SVG + "text")
    n = len(categories)
    # The planner formats tick labels for general slide authoring (including
    # thousands separators). Project the source format before measuring ink.
    ticks = texts[:len(texts) - n * (1 + int(value["showValues"]))]
    step = info["majorUnit"]
    _require(len(ticks) >= 2 and step * (len(ticks) - 1) == info["axisMax"])
    for index, tick in enumerate(ticks):
        amount = step * index
        tick.text = str(int(amount)) if axis["numberFormat"] == "0" else format(amount.normalize(), "f")
    data = texts[-n:] if value["showValues"] else []
    names = texts[-2*n:-n] if data else texts[-n:]
    _require(len(names) == n and (not data or [t.text for t in data] == labels))
    for label, name in zip(names, categories, strict=True):
        _require("".join(label.itertext()) == name)
        if "category" in paint:
            label.set("fill", paint["category"])
    for t in texts:
        if t in data and "label" in paint:
            t.set("fill", paint["label"])
        _ink(t, box, occupied)
    return node


def chart_group(value, obj):
    if not matches_chart(value, obj):
        raise ValueError(_UNPROVEN)
    box = _drawing_box(obj, obj["box"], ET.Element("g"))
    _require(all(map(isfinite, box)) and min(box[2:]) > 0)
    _require(0 < len(value["categories"]) <= 64 and max(value["series"][0]["values"]) > 0)
    _require(obj.get("style", {}).get("opacity", 1) == 1)
    for size in _sizes(min(19, box[3] / 16)):
        try:
            return _draw(value, obj, box, size)
        except ServerChartUnsupported:
            continue
    raise ServerChartUnsupported(_UNPROVEN)


def supported_digest(value, obj):
    """Leave an unsupported or unmeasurable preview on the original review path."""
    digest = canonical_json_digest(value)
    try:
        chart_group(value, {**obj, "chart_digest": digest})
    except (ServerChartUnsupported, ArithmeticError, KeyError, TypeError):
        return None
    return digest


def verify_chart(root, node, value, obj):
    """Bind the entire paint, including the reader's inherited transform."""
    slot = node.attrib["id"]
    if not slot.startswith("slot-"):
        return False
    layer = next((group for group in root if node in group), None)
    if layer is None or len(layer) != 1:
        return False
    expected = ET.Element(_SVG + "g", {"id": "object-" + slot[5:], "data-layer": obj["layer"]})
    _drawing_box(obj, obj["box"], expected)
    chart = chart_group(value, obj)
    chart.set("id", slot)
    expected.append(chart)
    return ET.tostring(layer) == ET.tostring(expected)
