"""Resolve just p:bg. Canvas-sized shapes stay in the normal object stack."""

import math
import re
from xml.etree import ElementTree as ET

from services.source_content.errors import SourceContentError
from services.source_content.pptx_extraction_constants import A_NS, NS
from services.svg_templates.frame_ooxml import SVG_NS

_A = f"{{{A_NS}}}"
_SVG = f"{{{SVG_NS}}}"
_RGB = re.compile(r"#[0-9a-fA-F]{6}")
_MAX_STOPS = 64


def _color(context, node, part, placeholder=None):
    if node is None or len(node) > 32:
        raise ValueError
    if node.tag == _A + "schemeClr" and not re.fullmatch(
        r"(?:bg[12]|tx[12]|lt[12]|dk[12]|accent[1-6]|hlink|folHlink|phClr)", node.get("val", "")
    ):
        raise ValueError
    value = context.color(node, part, placeholder=placeholder)
    if not _RGB.fullmatch(value):
        raise ValueError
    return value.upper()


def _resolve(context, bg, part):
    props = bg.find("p:bgPr", NS)
    ref = bg.find("p:bgRef", NS)
    placeholder = None
    if props is not None and ref is None:
        # An empty effect list is conventional, applied effects need review.
        paints = [child for child in props if child.tag != _A + "effectLst" or len(child)]
        if len(paints) != 1 or props.get("shadeToTitle", "0") not in {"0", "false", "off"}:
            raise ValueError
        fill = paints[0]
    elif ref is not None and props is None:
        index = int(ref.get("idx", ""))
        if index in (0, 1000):
            return {"kind": "none"}
        category, base = ("bgFillStyleLst", 1001) if index > 1000 else ("fillStyleLst", 1)
        theme = context.theme(part)
        if theme is None:
            raise ValueError
        styles = theme.find("a:themeElements/a:fmtScheme/a:" + category, NS)
        if styles is None or not 0 <= index - base < len(styles) or len(ref) > 1:
            raise ValueError
        fill = styles[index - base]
        if len(ref):
            placeholder = _color(context, ref[0], part)
    else:
        raise ValueError

    if fill.tag == _A + "noFill":
        return {"kind": "none"}
    if fill.tag == _A + "solidFill" and len(fill) == 1:
        return {"kind": "solid", "color": _color(context, fill[0], part, placeholder)}
    if fill.tag != _A + "gradFill":
        issue = "background_image_unsupported" if fill.tag == _A + "blipFill" else "background_fill_unsupported"
        return {"kind": "unsupported", "issues": [issue]}

    linear = fill.find("a:lin", NS)
    stops = fill.find("a:gsLst", NS)
    if (linear is None or stops is None or not 2 <= len(stops) <= _MAX_STOPS
            or fill.get("flip", "none") != "none"
            or any(child not in (linear, stops) and
                   (child.tag != _A + "tileRect" or any(int(v) for v in child.attrib.values()))
                   for child in fill)):
        raise ValueError
    scaled = linear.get("scaled", "1")
    if scaled not in {"0", "false", "off", "1", "true", "on"}:
        raise ValueError
    colors = []
    for stop in stops:
        if stop.tag != _A + "gs" or len(stop) != 1:
            raise ValueError
        position = int(stop.get("pos", ""))
        if not 0 <= position <= 100000 or (colors and position < colors[-1]["position"]):
            raise ValueError
        colors.append({"position": position, "color": _color(context, stop[0], part, placeholder)})
    angle = int(linear.get("ang", "0"))
    if not 0 <= angle < 21600000:
        raise ValueError
    return {"kind": "linear", "angle": angle / 60000, "scaled": scaled in {"1", "true", "on"},
            "stops": colors}


def read_background(context, part) -> dict:
    """The nearest declaration wins, even when its paint cannot be reproduced."""
    source = "slide"
    try:
        for source, owner in zip(("slide", "layout", "master"), context.ancestry(part)):
            bg = context.root(owner).find("p:cSld/p:bg", NS)
            if bg is not None:
                # Inherited colors still use the slide's effective color mapping.
                return {"source": source, "issues": [], **_resolve(context, bg, part)}
    except (SourceContentError, ValueError, KeyError, TypeError, SyntaxError, RecursionError, OverflowError):
        return {"source": source, "kind": "unsupported", "issues": ["background_unresolved"]}
    return {"source": "implicit", "kind": "solid", "color": "#FFFFFF", "issues": []}


def _gradient(background, width, height, identifier):
    """Project the canvas corners onto the gradient axis in user space."""
    angle, scaled, stops = (background.get(key) for key in ("angle", "scaled", "stops"))
    if (type(angle) not in (float, int) or not 0 <= angle < 360 or type(scaled) is not bool
            or not isinstance(stops, list) or not 2 <= len(stops) <= _MAX_STOPS):
        raise ValueError("invalid_background_gradient")
    dx, dy = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    if scaled:
        dx, dy = dx * width, dy * height
    extent = (abs(dx) * width + abs(dy) * height) / (dx * dx + dy * dy)
    dx, dy = dx * extent, dy * extent
    gradient = ET.Element(_SVG + "linearGradient", id=identifier, gradientUnits="userSpaceOnUse",
                          x1=str((width - dx) / 2), y1=str((height - dy) / 2),
                          x2=str((width + dx) / 2), y2=str((height + dy) / 2))
    previous = 0
    for stop in stops:
        if not isinstance(stop, dict):
            raise ValueError("invalid_background_stop")
        position, color = stop.get("position"), stop.get("color")
        if (type(position) is not int or not previous <= position <= 100000
                or not isinstance(color, str) or not _RGB.fullmatch(color)):
            raise ValueError("invalid_background_stop")
        ET.SubElement(gradient, _SVG + "stop", offset=str(position / 100000), **{"stop-color": color})
        previous = position
    return gradient


def apply_background(root, background) -> None:
    """Prepend paint only to the materialized, zero-origin SVG canvas."""
    if not background or background.get("kind") in {"none", "unsupported"}:
        return
    if "viewBox" in root.attrib:
        x, y, width, height = map(float, root.get("viewBox").replace(",", " ").split())
    else:
        x = y = 0
        width, height = (float(root.get(key, "0")) for key in ("width", "height"))
    if (root.tag != _SVG + "svg" or x or y
            or not all(0.0001 <= n <= 1e7 for n in (width, height))):
        raise ValueError("invalid_background_canvas")
    defs = None
    if background.get("kind") == "linear":
        ids = {node.get("id") for node in root.iter()}
        identifier = next(f"page-bg-{i}" for i in range(len(ids) + 1) if f"page-bg-{i}" not in ids)
        defs = ET.Element(_SVG + "defs")
        defs.append(_gradient(background, width, height, identifier))
        paint = f"url(#{identifier})"
    else:
        paint = background.get("color")
        if background.get("kind") != "solid" or not isinstance(paint, str) or not _RGB.fullmatch(paint):
            raise ValueError("invalid_background_paint")
    rect = ET.Element(_SVG + "rect", x="0", y="0", width=str(width), height=str(height), fill=paint)
    root.insert(0, rect)
    if defs is not None:
        root.insert(0, defs)
