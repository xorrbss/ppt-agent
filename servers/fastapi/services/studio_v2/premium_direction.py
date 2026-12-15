"""Small structural brief for premium design. Coordinates never cross scene boundaries."""
from __future__ import annotations

import re
from collections import Counter
from math import isfinite
from typing import NamedTuple


class _Block(NamedTuple):
    key: int
    x: float
    y: float
    w: float
    h: float
    lines: tuple[str, ...]


def _lines(values):
    return tuple(line.strip() for value in values if isinstance(value, str)
                 for line in value.splitlines() if line.strip())


def _rows(blocks):
    """Find peers on a common horizontal axis without treating nested labels as columns."""
    rows = []
    for b in sorted(blocks, key=lambda v: (v.y + v.h / 2, v.x)):
        if rows:
            first = rows[-1][0]
            if abs(b.y + b.h / 2 - first.y - first.h / 2) <= min(first.h, b.h) * .3:
                rows[-1].append(b)
                continue
        rows.append([b])
    for row in rows:
        row.sort(key=lambda b: b.x)
        if len(row) >= 2 and all(a.x + a.w <= b.x + 1 for a, b in zip(row, row[1:])):
            yield row


def _relation(blocks, plan, links):
    rows = list(_rows(blocks))
    for row in rows:
        numbers = [re.match(r"^(\d{1,3})[.)、]\s*\D", b.lines[0]) for b in row]
        if all(numbers) and all(int(b[1]) == int(a[1]) + 1 for a, b in zip(numbers, numbers[1:])):
            return "progression", "Follow the visible numbering; keep each step with its supporting detail.", row

    if rows and (plan.get("flow") is True or plan.get("role") == "flow"):
        return "flow", "Guide the eye through aligned groups. Follow only existing links and directions.", max(rows, key=len)

    for upper, lower in zip(rows, rows[1:]):
        if len(upper) == len(lower) and all(
            abs(a.x - b.x) <= min(a.w, b.w) * .1 and abs(a.w - b.w) <= min(a.w, b.w) * .2
            for a, b in zip(upper, lower)
        ):
            return "matrix", "Align repeated tracks and preserve row membership; keep labels beside their evidence.", [
                block for pair in zip(upper, lower) for block in pair
            ]

    metrics = [b for b in blocks if any(re.fullmatch(
        r"(?:[$€£₩¥]\s*[+-]?\d[\d,.]*|[+-]?\d[\d,.]*\s*[%‰])", line) for line in b.lines)]
    if len(metrics) >= 2:
        return "metric_evidence", "Align values at a common baseline with their units and captions; do not rank them.", metrics

    if rows:
        row = max(rows, key=len)
        if links:
            top = min(child.y for child in row)
            parents = [b for b in blocks if b.y + b.h < top
                       and row[0].x < b.x + b.w / 2 < row[-1].x + row[-1].w
                       and any(abs(link["y"] - (b.y + b.h)) <= 2 and link["h"] > link["w"]
                               and abs(link["y"] + link["h"] - top) <= 2
                               and b.x <= link["x"] <= b.x + b.w for link in links)]
            if len(parents) == 1:
                return "hierarchy", "Keep the shared heading above aligned peers; retain only evidenced links.", parents + row
        if max(b.w for b in row) <= 1.5 * min(b.w for b in row):
            return "comparison", "Align peers for scanning with equal visual weight; avoid implied winners or sequence.", row

    return "editorial", "Build one clear entry point with supporting groups; avoid unsupported links or order.", blocks


def _geometry(item):
    return all(type(item.get(k)) in (float, int) and isfinite(item[k])
               for k in ("x", "y", "w", "h"))


def design_direction(raw, plan):
    """Infer from source coordinates, refer only to unambiguous measured box indices.

    Never send additional excerpts, source ids or original coordinates to the model.
    The returned indices describe associations, not movement permission.
    """
    boxes = plan["body_boxes"]
    items = raw["items"]
    counts = Counter(s.get("id") for s in items if type(s.get("id")) in (int, str))
    sources = {s["id"]: s for s in items
               if type(s.get("id")) in (int, str) and counts[s["id"]] == 1}
    keys = [b.get("source_id", b.get("id")) if isinstance(b, dict) else None for b in boxes]
    occurrences = Counter(k for k in keys if type(k) in (int, str))
    group_sizes = {g[0]: len(g) for g in plan.get("fixed_text_groups", ())
                   if g and all(keys[i] == keys[g[0]] for i in g)}
    blocks, native = [], []
    for i, (box, key) in enumerate(zip(boxes, keys)):
        if not isinstance(box, dict):
            continue
        if box.get("role") in ("locked_chart", "locked_table"):
            native.append(i)
            continue
        if type(key) not in (int, str) or occurrences[key] != group_sizes.get(i, 1):
            continue
        s = sources.get(key)
        if (not s or s.get("kind") != "text" or box.get("kind") != "text"
                or s.get("role") in ("footer", "background", "decorative")
                or s.get("rotation") or not _geometry(s) or s["w"] <= 0 or s["h"] <= 0):
            continue
        lines = _lines([s.get("text")])
        if lines:
            blocks.append(_Block(i, s["x"], s["y"], s["w"], s["h"], lines))

    # Older vector-only scenes do not identify native groups by index.
    kinds = [boxes[i]["role"].removeprefix("locked_") for i in native]
    if not kinds:
        kinds = [s["kind"] for s in items if s.get("kind") in ("chart", "table")]
    if kinds:
        relation = "metric_evidence" if "chart" in kinds else "matrix"
        intent = "Lead with native data. Preserve labels, units and series. Keep commentary outside its bounds."
        indices = native
    else:
        blocks.sort(key=lambda b: (b.y, b.x))
        if plan.get("role") in ("cover", "section", "contents"):
            relation, anchors = "editorial", blocks
            intent = "Lead with the existing heading. Preserve listed order and subordinate supporting context."
        elif len(blocks) < 2:
            return None
        else:
            links = [s for s in items if s.get("connector") and _geometry(s)]
            relation, intent, anchors = _relation(blocks, plan, links)
        if plan.get("focus") is not None:
            anchors = sorted(anchors, key=lambda b: keys[b.key] != plan["focus"])
        indices = [b.key for b in anchors]
    if plan.get("density") == "compact":
        intent += " Use tight alignment and clear gutters."
    return {"relation": relation, "intent": intent, "related_boxes": indices[:6]}
