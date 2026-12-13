"""Extract object paint, representative style and text metrics in logical canvas units."""
from __future__ import annotations

from copy import deepcopy

from services.source_content.pptx_extraction_constants import NS
from services.svg_templates.extraction.text_metadata import read_text_metadata


def _paint(context, shape, part, key, style, issues):
    line = key == "stroke"
    try:
        color, props = context.fill(shape, part, "line" if line else "fill")
    except (ValueError, TypeError, IndexError, RecursionError, SyntaxError):
        # Frame drawing rejects translucent colors. For inventory we can keep
        # their RGB and alpha separately without touching the source tree.
        path = "p:spPr/a:ln" if line else "p:spPr"
        props = shape.find(path, NS)
        solid = props.find("a:solidFill", NS) if props is not None else None
        alpha = solid.find("*/a:alpha", NS) if solid is not None else None
        if alpha is None:
            raise
        opacity = int(alpha.get("val", "-1")) / 100000
        if not 0 <= opacity <= 1:
            raise ValueError("invalid_alpha")
        paint = deepcopy(solid)
        marker = paint.find("*/a:alpha", NS)
        marker.getparent().remove(marker)
        color = context.color(paint, part)
        style["stroke_opacity" if line else "opacity"] = opacity
    style[key] = color
    if line and color != "none":
        local = shape.find("p:spPr/a:ln", NS)
        width = local.get("w") if local is not None else None
        if width is None and props is not None:
            width = props.get("w")
        if width is not None:
            units = int(width) / context.scale
            if units < 0:
                issues.append("invalid_stroke_width")
            else:
                style["stroke_width"] = round(units, 4)


def read_style(context, shape, part, item):
    """Preserve the first nonblank run as the representative object style."""
    style, issues = item["style"], item["issues"]
    for key in ("fill", "stroke"):
        if key == "fill" and item["kind"] in {"line", "image"}:
            continue
        try:
            _paint(context, shape, part, key, style, issues)
        except (ValueError, TypeError, OverflowError, IndexError, RecursionError, SyntaxError):
            issues.append(key + "_unresolved")
    if item["kind"] == "text":
        try:
            read_text_metadata(context, shape, part, item)
        except (ValueError, TypeError, OverflowError, IndexError, RecursionError, SyntaxError):
            issues.append("text_style_unresolved")
