"""Exact narrative ownership for structured redesigns, never for source-preserving jobs."""
from __future__ import annotations

from xml.etree import ElementTree as ET


def structured_fields(content):
    from .composition_input import _structured

    if not isinstance(content, str) or len(content) > 65536 or not content.lstrip().startswith("{"):
        return None
    try:
        page = _structured(content)
        if page is not None:
            return {k: page[k] for k in ("title", "lead", "kicker", "takeaway")}
    except (ValueError, TypeError, RecursionError, OverflowError):
        pass
    return None


def visible_fields(frame, values, rendered, fields, *, include_takeaway=False):
    """A header declaration alone is not proof that the frame painted a field."""
    from services.svg_templates.header_fields import field_dependencies

    root = ET.fromstring(rendered)
    visible = set()
    for element in frame.elements:
        if element.kind != "text":
            continue
        dependencies = (field_dependencies(element.header_field) if element.header_field is not None
                        else {element.dynamic_key})
        if any(not values.get(key) for key in dependencies):
            continue
        object_id = ET.fromstring(element.svg).get("id")
        hits = [n for n in root.iter() if object_id and n.get("id") == object_id]
        if len(hits) != 1:
            continue
        rendered_text = "".join(hits[0].itertext()).strip()
        if (include_takeaway and "governing" in dependencies
                and fields.get("takeaway") and fields["takeaway"] != fields.get("lead")
                and rendered_text == values.get("governing") == fields["takeaway"]):
            visible.add("takeaway")
        for key, roles in (("title", {"title"}), ("lead", {"governing"}),
                           ("kicker", {"chapter_title", "breadcrumb"})):
            if dependencies & roles and rendered_text == fields[key]:
                visible.add(key)
    return sorted(visible)


def add_narrative(painter, context, edges, page, minimum):
    """Use only the unused bands of the approved body. The frame stays immutable."""
    x, y, w, h = painter.box
    top, bottom = edges["top"], edges["bottom"]
    full = [x, top, w, bottom - top]
    owns = set(context.get("rendered_narrative", ()))
    if "title" not in owns:
        return None
    colors = painter.colors
    above = y - top - 6
    below = bottom - y - h - 6
    if min(above, below) < 2 * minimum:
        return None
    painter.box = full
    labels = {}
    if "kicker" not in owns:
        labels["kicker"] = page["kicker"]
        painter.text("kicker", page["kicker"], [x+4, top, w-8, above*.36],
                     max(minimum, min(20, above*.22)), weight=700, color=colors["section"])
    if "lead" not in owns:
        start = top + (above*.36 if "kicker" in labels else 0)
        labels["lead"] = page["lead"]
        painter.text("lead", page["lead"], [x+4, start, w-8, top+above-start],
                     max(minimum, min(22, above*.225)), color=colors["text"])
    labels["takeaway"] = page["takeaway"]
    painter.rect(x, bottom-below, w, below, colors["section"], radius=min(22, below*.42))
    painter.text("takeaway", page["takeaway"], [x+20, bottom-below+2, w-40, below-4],
                 max(minimum, min(21, below*.34)), align="center", weight=700, color=colors["paper"])
    return labels
