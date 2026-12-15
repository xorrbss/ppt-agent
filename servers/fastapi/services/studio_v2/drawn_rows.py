"""Keep drawn cell backgrounds and rules with their reflowed body rows."""
from __future__ import annotations

from dataclasses import dataclass
from itertools import groupby
from math import isfinite

# Same one-pixel edge tolerance as the slot solver. Source coordinates have
# already been projected, but individual PPTX edges round independently.
_EDGE = 1.0


def _right(item):
    return item["x"] + item["w"]


def _bottom(item):
    return item["y"] + item["h"]


def _center(rule):
    return rule["y"] + rule["h"] / 2


def _same_span(a, b):
    return abs(a["x"] - b["x"]) <= _EDGE and abs(_right(a) - _right(b)) <= _EDGE


def _valid(box):
    return all(map(isfinite, box)) and min(box[2:]) >= 0


def _rule(item):
    if item["h"] > _EDGE or item["w"] <= 2 * _EDGE:
        return False
    if item["kind"] == "line":
        return True
    return item["kind"] == "shape" and (
        item.get("connector") or item.get("primitive") == "line"
        or (item.get("primitive") == "rect" and bool(item.get("fill")))
    )


def _lanes(items):
    lanes = []
    for rule in sorted(filter(_rule, items), key=lambda s: (s["x"], _right(s), s["y"])):
        for lane in lanes:
            if _same_span(rule, lane[0]):
                lane.append(rule)
                break
        else:
            lanes.append([rule])
    for lane in lanes:
        if len(lane) < 3:
            continue
        lane.sort(key=_center)
        # Coincident separators have no unique ownership.
        if all(_center(b) - _center(a) > 2 * _EDGE for a, b in zip(lane, lane[1:])):
            yield lane


@dataclass
class _Band:
    upper: dict
    lower: dict
    cells: list[dict]
    owners: list[dict]
    top: float
    bottom: float
    start_shift: float
    end_shift: float


def _band(upper, lower, items, final):
    left, right = upper["x"], _right(upper)
    top, bottom = _center(upper), _center(lower)
    inside = [s for s in items if s["x"] >= left - _EDGE and _right(s) <= right + _EDGE
              and s["y"] >= top - _EDGE and _bottom(s) <= bottom + _EDGE]
    owners = [s for s in inside if s["kind"] in ("text", "image")]
    texts = [s for s in owners if s["kind"] == "text"]
    cells = [s for s in inside if s["kind"] == "shape" and s.get("fill")
             and s.get("primitive") in ("rect", "roundRect") and not s.get("connector")
             and abs(s["y"] - top) <= _EDGE and abs(_bottom(s) - bottom) <= _EDGE
             and any(t["x"] >= s["x"] - _EDGE and _right(t) <= _right(s) + _EDGE
                     and t["y"] >= s["y"] - _EDGE and _bottom(t) <= _bottom(s) + _EDGE
                     for t in texts)]
    # Multiple overlapping fills would make ownership ambiguous.
    cells.sort(key=lambda s: s["x"])
    if not cells or any(_right(a) > b["x"] + _EDGE for a, b in zip(cells, cells[1:])):
        return None
    slots = [final[id(s)] for s in owners]
    if any(min(w, h) <= 0 or x < left - _EDGE or x + w > right + _EDGE
           for x, _, w, h in slots):
        return None
    start = min(y for _, y, _, _ in slots)
    stop = max(y + h for _, y, _, h in slots)
    return _Band(upper, lower, cells, owners, start, stop,
                 start - min(s["y"] for s in owners), stop - max(map(_bottom, owners)))


def _align(rows, items, final):
    # Require a repeated column of explicit, text-bearing cells. Plain rules
    # separating unrelated sections never establish a table by themselves.
    if len(rows) < 2 or not any(
            all(any(_same_span(cell, other) for other in row.cells) for row in rows[1:])
            for cell in rows[0].cells):
        return {}
    first, last = rows[0], rows[-1]
    rules = [first.upper, *(row.lower for row in rows)]
    plates = [cell for row in rows for cell in row.cells]
    members = {id(s) for row in rows for s in row.owners}
    members.update(map(id, rules + plates))
    # Uniformly translated tables already line up. Preserve their exact insets.
    shift = final[id(first.upper)][1] - first.upper["y"]
    if all(abs(final[id(s)][1] - s["y"] - shift) < 1e-6
           and abs(final[id(s)][3] - s["h"]) < 1e-6 for s in items if id(s) in members):
        return {}

    # Preserve source padding where possible. Outer edges cannot expand past
    # both the prior rule and the last occupied slot, even without canvas bounds.
    old_top = final[id(first.upper)][1]
    _, y, _, h = final[id(last.lower)]
    start = min(first.top, max(old_top, _center(first.upper) + first.start_shift))
    stop = max(last.bottom, min(y + h, _center(last.lower) + last.end_shift))
    edges = [start]
    for before, after in zip(rows, rows[1:]):
        rule = before.lower
        half = final[id(rule)][3] / 2
        lo, hi = before.bottom + half, after.top - half
        if hi < lo:
            return {}
        preferred = _center(rule) + (before.end_shift + after.start_shift) / 2
        edges.append(max(lo, min(hi, preferred)))
    edges.append(stop)
    if any(b <= a for a, b in zip(edges, edges[1:])):
        return {}

    # A spanning or newly intersected foreign object invalidates the whole run.
    left, right = first.upper["x"], _right(first.upper)
    for item in items:
        if id(item) in members:
            continue
        x, y, w, h = final[id(item)]
        if x + w <= left or x >= right or y + h <= start or y >= stop:
            continue
        if (item["kind"] in ("text", "image") or _bottom(item) <= _center(first.upper)
                or item["y"] >= _center(last.lower)):
            return {}

    changes = {}
    for rule, edge in zip(rules, edges, strict=True):
        x, _, w, h = final[id(rule)]
        changes[id(rule)] = (x, max(start, min(stop-h, edge-h/2)), w, h)
    for row, a, b in zip(rows, edges, edges[1:]):
        for cell in row.cells:
            x, _, w, _ = final[id(cell)]
            changes[id(cell)] = (x, a, w, b-a)
    return changes


def _inset_lane(lane, labels, obstacles, placed):
    """Prove the two owners of every divider before moving the series."""
    changes = {}
    previous = None
    for rule in lane:
        if rule.get("connector") or rule.get("primitive") != "line":
            return {}
        middle = _center(rule)
        above = [s for s in labels if abs(_bottom(s) - middle) <= _EDGE]
        below = [s for s in labels if abs(s["y"] - middle) <= _EDGE]
        if len(above) != 1 or len(below) != 1:
            return {}
        a, b = above[0], below[0]
        if a is b or (previous is not None and a is not previous) or not _same_span(a, b):
            return {}
        previous = b
        x, y, w, h = placed(rule)
        before, after = placed(a), placed(b)
        if not all(_valid(box) for box in ((x, y, w, h), before, after)):
            return {}
        if any(left > x or left + width < x + w for left, _, width, _ in (before, after)):
            return {}
        start, stop = before[1] + before[3], after[1]
        if stop - start < h or stop - start > min(before[3], after[3]) / 2:
            return {}
        target = (start + stop - h) / 2
        # Never move through an independent label, picture or native object.
        top, bottom = min(target, y), max(target, y) + h
        for item, (ox, oy, ow, oh) in obstacles:
            if item is not a and item is not b and ox < x + w and ox + ow > x and oy < bottom and oy + oh > top:
                return {}
        changes[id(rule)] = (x, target, w, h)
    return changes


def align_inset_rules(remaining, placed, grids):
    """Follow one-column text rows even when a native table shares the page."""
    items = tuple(remaining)
    lanes = list(_lanes(items))
    if not lanes:
        return placed
    obstacles = [(s, placed(s)) for s in items if s["kind"] in ("text", "image", "chart")]
    obstacles.extend((None, (grid.x, y, grid.w, height)) for grid, y, height in grids)
    changes = {}
    for lane in lanes:
        # A rule must sit strictly inside both edges of every source label.
        left, right = lane[0]["x"], _right(lane[0])
        labels = [s for s in items if s["kind"] == "text"
                  and s["x"] < left - _EDGE and _right(s) > right + _EDGE]
        changes.update(_inset_lane(lane, labels, obstacles, placed))
    return _adjusted(items, changes, placed)


def align_drawn_rows(remaining, placed):
    """Wrap final placement for proven drawn rows only. Never mutate source items."""
    items = tuple(remaining)
    if any(s["kind"] in ("table", "chart") or s.get("role") == "footer"
           or not _valid((s["x"], s["y"], s["w"], s["h"])) for s in items):
        return placed
    lanes = list(_lanes(items))
    if not lanes:
        return placed
    final = {id(s): placed(s) for s in items}
    if not all(map(_valid, final.values())):
        return placed
    changes = {}
    for lane in lanes:
        bands = (_band(a, b, items, final) for a, b in zip(lane, lane[1:]))
        for eligible, run in groupby(bands, key=bool):
            if eligible:
                updates = _align(list(run), items, final)
                if updates.keys() & changes.keys():
                    return placed
                changes.update(updates)
    return _adjusted(items, changes, placed)


def _adjusted(items, changes, placed):
    if not changes:
        return placed

    # Retain the exact objects. Neither copied IDs nor reused coordinates may
    # transfer an adjustment to a different graphic.
    adjusted = {id(s): (s, changes[id(s)]) for s in items if id(s) in changes}

    def aligned(item):
        entry = adjusted.get(id(item))
        return entry[1] if entry is not None and entry[0] is item else placed(item)

    return aligned

