"""Bind opt-in AI art direction to the exact admitted source canvas.

The model selects existing object IDs and enumerated treatments. It never supplies
markup, text, colors or geometry. Source values are not part of the brief.
"""
from __future__ import annotations

from utils.hashing import canonical_json_digest

_COMPOSITIONS = ("editorial", "blueprint", "spotlight", "quiet")
_TREATMENTS = ("ink", "accent", "tint", "paper", "outline")
_FIELDS = {"page", "fingerprint", "composition", "focus", "headings", "surfaces"}
_INVALID = "svg_template_direction_invalid"


def _fingerprint(page: dict) -> str:
    return canonical_json_digest({
        key: page.get(key) for key in ("source_page", "width", "height", "background", "objects")
    })


def direction_brief(page: dict) -> dict:
    """Compact positional key for the accompanying rendered slide, in paint order."""
    items = []
    for obj in page["objects"]:
        kind = obj["kind"]
        if kind not in ("shape", "text"):
            continue
        style = obj.get("style", {})
        items.append([
            obj["id"], kind, *(round(v) for v in obj["box"]),
            style.get("fill", "none"), style.get("font_size") if kind == "text" else obj.get("geometry"),
        ])
    return {
        "page": page["source_page"] + 1, "fingerprint": _fingerprint(page),
        "canvas": [page["width"], page["height"]], "objects": items,
    }


def validate_direction(page: dict, plan: dict) -> None:
    if (not isinstance(plan, dict) or set(plan) != _FIELDS
            or type(plan["page"]) is not int or plan["page"] != page["source_page"] + 1
            or plan["fingerprint"] != _fingerprint(page)
            or plan["composition"] not in _COMPOSITIONS):
        raise ValueError(_INVALID)
    by_id = {o["id"]: o["kind"] for o in page["objects"]}
    selected = set()
    for key, limit in (("focus", 12), ("headings", 32), ("surfaces", 48)):
        values = plan[key]
        if not isinstance(values, list) or len(values) > limit:
            raise ValueError(_INVALID)
        for value in values:
            if key == "surfaces":
                if (not isinstance(value, dict) or set(value) != {"id", "treatment"}
                        or value["treatment"] not in _TREATMENTS):
                    raise ValueError(_INVALID)
                value = value["id"]
            expected = "shape" if key == "surfaces" else "text"
            if not isinstance(value, str) or by_id.get(value) != expected or value in selected:
                raise ValueError(_INVALID)
            selected.add(value)
    if not selected:
        raise ValueError(_INVALID)


def bind_directions(pages: list[dict], plans: list[dict]) -> dict[int, dict]:
    """Require one matching plan for every requested page in source order."""
    if not pages or not isinstance(plans, list) or len(pages) != len(plans):
        raise ValueError(_INVALID)
    result = {}
    for page, plan in zip(pages, plans, strict=True):
        validate_direction(page, plan)
        index = page["source_page"]
        if index in result:
            raise ValueError(_INVALID)
        result[index] = plan
    return result
