"""Read selected slides from a trusted local PPTX into Studio's pixel canvas."""

from __future__ import annotations

import math
from pathlib import Path

from pptx import Presentation
from pptx.oxml.ns import qn

from services.document_canvas import document_canvas_from_source_slide_size
from services.source_content.pptx_geometry import (
    _apply_affine,
    _compose_affine,
    _group_child_transform,
)


def _bounds(shape, transform) -> dict:
    x, y, w, h = shape.left, shape.top, shape.width, shape.height
    if None in (x, y, w, h):
        raise ValueError("Missing shape geometry")
    angle = math.radians(shape.rotation)
    c, s = math.cos(angle), math.sin(angle)
    points = [
        _apply_affine(transform, x + w / 2 + c * dx - s * dy, y + h / 2 + s * dx + c * dy)
        for dx in (-w / 2, w / 2)
        for dy in (-h / 2, h / 2)
    ]
    xs, ys = zip(*points)
    return {"x": min(xs), "y": min(ys), "w": max(xs) - min(xs), "h": max(ys) - min(ys)}


def _chart(chart) -> dict:
    if len(chart.plots) != 1 or len(chart.series) != 1:
        raise ValueError("Expected one category plot with a single series")
    series = chart.series[0]
    categories = chart.plots[0].categories
    if not categories or categories.depth != 1:
        raise ValueError("Expected a single level of category labels")
    labels = [category.label for category in categories]
    values = list(series.values)
    if len(labels) != len(values) or any(v is None or not math.isfinite(v) for v in values):
        raise ValueError("Missing or invalid category values")
    title = ""
    if chart.has_title:
        source = chart.chart_title
        if source.has_text_frame:
            title = source.text_frame.text
        else:
            title = "".join(source._element.xpath("./c:tx/c:strRef/c:strCache/c:pt/c:v/text()"))
            if not title:
                raise ValueError("Unresolved linked chart title")
    return {
        "kind": "chart",
        "chart_type": chart.chart_type.name.lower(),
        "title": title or series.name,
        "series_name": series.name,
        "labels": labels,
        "values": values,
    }


def _scaled_sizes(sizes: list[int], extent: float) -> list[float]:
    total = sum(sizes)
    if total <= 0 or any(size < 0 for size in sizes):
        raise ValueError("Invalid table grid dimensions")
    return [extent * size / total for size in sizes]


def _table(table, width: float, height: float) -> dict:
    rows, merges = [], []
    for r, row in enumerate(table.rows):
        texts = []
        for c, cell in enumerate(row.cells):
            texts.append(cell.text)
            if cell.is_merge_origin:
                merges.append([r, c, cell.span_height, cell.span_width])
        rows.append(texts)
    return {
        "kind": "table",
        "rows": rows,
        "widths": _scaled_sizes([col.width for col in table.columns], width),
        "heights": _scaled_sizes([row.height for row in table.rows], height),
        "merges": merges,
    }


def _content(shape, width: float, height: float) -> dict:
    element = shape.element
    if shape.has_table:
        return _table(shape.table, width, height)
    if shape.has_chart:
        return _chart(shape.chart)
    if element.tag == qn("p:cxnSp"):
        return {"kind": "line"}
    if element.tag not in (qn("p:sp"), qn("p:pic")):
        raise ValueError("Unsupported slide object")
    text = shape.text if shape.has_text_frame else ""
    blips = element.xpath("./p:blipFill/a:blip | ./p:spPr/a:blipFill/a:blip")
    if blips:
        rid = blips[0].get(qn("r:embed"))
        if not rid or text or element.xpath("./p:nvPicPr/p:nvPr/a:videoFile | ./p:nvPicPr/p:nvPr/a:audioFile"):
            raise ValueError("Unsupported external image, media or mixed image and text")
        part = shape.part.related_part(rid)
        return {"kind": "image", "blob": part.blob, "mime": part.content_type}
    if element.tag == qn("p:pic"):
        raise ValueError("Missing picture data")
    item = {"kind": "text", "text": text} if text else {"kind": "shape"}
    colors = element.xpath("./p:spPr/a:solidFill/a:srgbClr/@val")
    if not colors and element.xpath("./p:spPr/a:grpFill"):
        # A custom icon may inherit a solid paint from the nearest group.
        parent = element.getparent()
        while parent is not None and parent.tag == qn("p:grpSp"):
            colors = parent.xpath("./p:grpSpPr/a:solidFill/a:srgbClr/@val")
            if colors or not parent.xpath("./p:grpSpPr/a:grpFill"):
                break
            parent = parent.getparent()
    if colors:
        item["fill"] = "#" + colors[0]
    return item


def _leaves(shapes, transform, prefix, footer_height=None, group_id=None):
    for index, shape in enumerate(shapes):
        key = f"{prefix}-{shape.shape_id}-{index}"
        if shape.element.tag == qn("p:grpSp"):
            child = _compose_affine(transform, _group_child_transform(shape.element))
            yield from _leaves(shape.shapes, child, key, footer_height, group_id=key)
            continue
        if footer_height is not None and not shape.element.xpath(
            "./p:blipFill/a:blip | ./p:spPr/a:blipFill/a:blip"
        ):
            continue
        try:
            item = {"id": key, **_bounds(shape, transform)}
            if footer_height is not None:
                # Layout artwork is inherited only for images centered in the bottom 15%.
                if item["y"] + item["h"] / 2 < 0.85 * footer_height:
                    continue
                item["role"] = "footer"
            item.update(_content(shape, item["w"], item["h"]))
            if group_id is not None:
                item["group_id"] = group_id
            if item["kind"] in {"shape", "text", "line", "image"}:
                item["connector"] = shape.element.tag == qn("p:cxnSp")
                presets = shape.element.xpath("./p:spPr/a:prstGeom/@prst")
                if presets:
                    item["primitive"] = presets[0]
                elif shape.element.xpath("./p:spPr/a:custGeom"):
                    item["primitive"] = "custom"
                    if item["kind"] == "shape" and item.get("fill"):
                        from services.source_content.pptx_custom_geometry import extract_custom_geometry
                        item["geometry"] = extract_custom_geometry(shape.element)
        except (ValueError, KeyError, AttributeError, NotImplementedError) as exc:
            raise ValueError(f"Cannot read PPTX object {key}: {exc}") from exc
        yield item


def read_pages(path: str | Path, pages: list[int]) -> list[dict]:
    """Return slide leaves in paint order, retaining requested order and repeats."""
    return read_deck_pages(Presentation(str(path)), pages)


def read_deck_pages(deck, pages: list[int]) -> list[dict]:
    """Read a bounded window from an already preflighted, open deck."""
    width, height = deck.slide_width, deck.slide_height
    canvas = document_canvas_from_source_slide_size(width_emu=width, height_emu=height)
    w, h = canvas.width_px, canvas.height_px
    transform = (w / width, 0.0, 0.0, h / height, 0.0, 0.0)
    result = []
    for number in pages:
        if type(number) is not int or not 1 <= number <= len(deck.slides):
            raise ValueError(f"Invalid 1-based slide number: {number!r}")
        slide = deck.slides[number - 1]
        items = []
        if slide._element.get("showMasterSp", "1") not in ("0", "false"):
            items.extend(_leaves(slide.slide_layout.shapes, transform, f"p{number}-layout", h))
        items.extend(_leaves(slide.shapes, transform, f"p{number}"))
        result.append({"number": number, "width": w, "height": h, "items": items,
                       "width_emu": width, "height_emu": height})
    return result
