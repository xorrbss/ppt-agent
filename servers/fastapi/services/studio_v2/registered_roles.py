"""Identify source headings on native opening pages without painting new furniture."""
from __future__ import annotations

from dataclasses import replace

from .composition import Composition


NATIVE_ROLES = frozenset({"cover", "contents"})


def shared_section_id(candidates, shared_body_frame_id):
    """Only an opt-in caller may project a section onto the declared common frame."""
    from services.svg_templates.generation import automatic_frame_id

    candidates = tuple(candidates)
    if any(item["role"] == "section" for item in candidates):
        raise ValueError("studio_frame_role_unsupported")
    if not isinstance(shared_body_frame_id, str) or not shared_body_frame_id.strip():
        raise ValueError("studio_frame_shared_missing")
    matches = [f for f in candidates if f["frame_id"] == shared_body_frame_id]
    if len(matches) != 1 or matches[0]["role"] != "body":
        raise ValueError("studio_frame_shared_invalid")
    selected = automatic_frame_id(candidates, 0, role="section",
                                  shared_body_frame_id=shared_body_frame_id)
    if selected != shared_body_frame_id:
        raise ValueError("studio_frame_shared_invalid")
    return selected


def _heading(rows, role):
    from .feature_pages import _source_size

    explicit = [item for row in rows for item in row if item.get("role") == "title"]
    if len(explicit) > 1:
        raise ValueError("studio_frame_title_ambiguous")
    if explicit:
        title = explicit[0]
    elif role in {"cover", "section"}:
        # The title may be centred well below the top heading band. Do not
        # mistake the widest line, the date or the position in the deck for it.
        candidates = [item for row in rows for item in row if not item["text"].strip().isdecimal()]
        size = max(map(_source_size, candidates), default=0)
        prominent = [item for item in candidates if _source_size(item) == size]
        if len(prominent) != 1:
            raise ValueError("studio_frame_title_ambiguous")
        title = prominent[0]
    elif (len(rows) > 1 and len(rows[0]) == 1
          and (len(rows[1]) > 1 or _source_size(rows[0][0]) > max(map(_source_size, rows[1])))):
        title = rows[0][0]
    else:
        # A list can begin with an entry instead of a heading.
        return ()
    heading = (dict(title, role="title"),)
    if role == "cover":
        above = [row for row in rows if all(s["y"] + s["h"] <= title["y"] for s in row)]
        if above and len(above[-1]) == 1:
            label = above[-1][0]
            if (label["x"] < title["x"] + title["w"] and title["x"] < label["x"] + label["w"]
                    and title["y"] - label["y"] - label["h"] <= title["h"]):
                heading = (label, *heading)
    return heading


def _pairs(rows):
    # Contents often use overlapping text boxes (a short label over a wide
    # description box). Give each pair one baseline and a real column break
    # before the registered renderer measures line demand with the pinned face.
    pairs = [row for row in rows if len(row) == 2 and row[0]["x"] < row[1]["x"]]
    if len(pairs) < 2:
        return {}
    result = {}
    for label, detail in pairs:
        if label.get("fill") or detail.get("fill"):
            continue
        top = min(label["y"], detail["y"])
        height = max(item["y"] + item["h"] for item in (label, detail)) - top
        width = min(label["w"], (detail["x"] - label["x"]) * .94)
        result[label["id"]] = dict(label, w=width, y=top, h=height)
        result[detail["id"]] = dict(detail, y=top, h=height)
    return result


def role_page(page: Composition, role: str) -> Composition:
    """Move exact original occurrences between heading and body, keeping all IDs."""
    if role not in NATIVE_ROLES and role != "section":
        return page
    from .feature_pages import _rows

    items = page.heading + ((page.lead,) if page.lead else ()) + page.elements
    rows = _rows([item for item in items if item["kind"] == "text"
                  and item.get("role") != "footer" and item["text"].strip()])
    heading = _heading(rows, role)
    selected = {item["id"] for item in heading}
    adjusted = _pairs(rows) if role == "contents" else {}
    body = tuple(adjusted.get(s["id"], s) for s in items if s["id"] not in selected)
    return replace(page, heading=heading, lead=None, elements=body)
