"""Follow reflowed foreground with its repeated column fills, without moving ink."""
from __future__ import annotations

from typing import NamedTuple


class _Box(NamedTuple):
    x: float
    y: float
    w: float
    h: float

    @property
    def right(self):
        return self.x + self.w

    @property
    def bottom(self):
        return self.y + self.h

    def contains(self, other):
        return (self.x - 1 <= other.x and other.right <= self.right + 1
                and self.y - 1 <= other.y and other.bottom <= self.bottom + 1)

    def overlaps(self, other):
        return (min(self.right, other.right) - max(self.x, other.x) > 1
                and min(self.bottom, other.bottom) - max(self.y, other.y) > 1)

    def same_track(self, other):
        return abs(self.x - other.x) <= 1 and abs(self.right - other.right) <= 1


def _column(panel, shapes, content, original, final, end):
    box = original[id(panel)]
    inside = [s for s in content if box.overlaps(original[id(s)])]
    if any(not box.contains(original[id(s)]) or s["kind"] not in {"text", "image"} for s in inside):
        return None
    pictures = [s for s in inside if s["kind"] == "image"]
    labels = [s for s in inside if s["kind"] == "text"]
    if len(pictures) != 1 or len(labels) < 3:
        return None
    icon = original[id(pictures[0])]
    if icon.right > box.x + box.w * .3 or icon.y > box.y + box.h * .35:
        return None
    side = [s for s in labels if original[id(s)].x >= icon.right]
    below = [s for s in labels if original[id(s)].y >= icon.bottom
             and original[id(s)].w >= box.w * .75]
    if (len(side) != 2 or not below or len({id(s) for s in side + below}) != len(labels)
            or max(original[id(s)].bottom for s in side) > min(original[id(s)].y for s in below) + 1):
        return None

    # Clip the permissible expansion to the actual gap to adjacent foreground.
    bounds = final[id(panel)]
    owners = {id(s) for s in inside}
    top = min(final[k].y for k in owners)
    bottom = max(final[k].bottom for k in owners)
    if bottom > end or any(final[k].x < bounds.x - 1 or final[k].right > bounds.right + 1
                           for k in owners):
        return None
    start = bounds.y
    for s in content:
        other = final[id(s)]
        if id(s) in owners or min(bounds.right, other.right) - max(bounds.x, other.x) <= 1:
            continue
        if other.bottom <= top:
            start = max(start, other.bottom + min(1, (top - other.bottom) / 2))
        elif other.y < bottom:
            return None
    if start > top or bottom > bounds.bottom + box.h * .5:
        return None

    parts = [s for s in shapes if s is not panel and box.contains(original[id(s)])]
    picture = final[id(pictures[0])]
    changes = {}
    if bottom > bounds.bottom:
        changes[id(panel)] = _Box(bounds.x, start, bounds.w, bottom - start)
    caps = [s for s in parts if s["primitive"] in {"rect", "roundRect"}
            and box.same_track(original[id(s)]) and abs(original[id(s)].y - box.y) <= 1
            and original[id(s)].h <= box.h * .4 and s["fill"] != panel["fill"]]
    if len(caps) == 1:
        cap = caps[0]
        band = original[id(cap)]
        if not all(band.contains(original[id(s)]) for s in pictures + side):
            return None
        # A square-ended strip can be layered over a rounded band. Both
        # must stop in the same gap, or the second fill still covers ink.
        strips = [s for s in parts if s is not cap and s["primitive"] == "rect"
                  and s["fill"] == cap["fill"] and band.same_track(original[id(s)])
                  and abs(original[id(s)].bottom - band.bottom) <= 1
                  and band.contains(original[id(s)])]
        last = max(picture.bottom, *(final[id(s)].bottom for s in side))
        first = min(final[id(s)].y for s in below)
        edge = (last + first) / 2
        if len(strips) > 1 or last > first or edge >= final[id(cap)].bottom:
            return None
        for s in [cap, *strips]:
            fill = final[id(s)]
            if edge <= fill.y + 1:
                return None
            changes[id(s)] = fill._replace(h=edge - fill.y)
        _move_pointer(box, shapes, original, final, changes, bottom, below)
        return "band", changes

    badges = [s for s in parts if s["primitive"] == "ellipse" and original[id(s)].contains(icon)]
    if not changes or caps or len(badges) != 1 or len(below) != 1:
        return None
    badge = final[id(badges[0])]
    if badge.y < start:
        # Retain the centre of the icon within the badge and clear the
        # preceding caption. A badge must still surround its picture.
        if picture.y < start + 2 or not badge.contains(picture):
            return None
        changes[id(badges[0])] = badge._replace(y=start, h=badge.bottom - start)
    return "badge", changes


def _move_pointer(box, shapes, original, final, changes, bottom, below):
    """Keep a small downward join out of the last label when its gap closes."""
    for shape in shapes:
        arrow = original[id(shape)]
        if (shape["primitive"] != "downArrow" or not 0 < arrow.w <= box.w * .12
                or abs(arrow.x + arrow.w / 2 - box.x - box.w / 2) > 1
                or not 0 <= arrow.y - box.bottom <= 3 or final[id(shape)].y >= bottom):
            continue
        for target in shapes:
            slot = original[id(target)]
            if (target["primitive"] not in {"rect", "roundRect"} or not box.same_track(slot)
                    or not 0 <= slot.y - arrow.bottom <= 3):
                continue
            gap = final[id(target)].y - bottom
            if gap >= 3:
                height = min(arrow.h, gap - 1)
                changes[id(shape)] = arrow._replace(y=bottom + (gap - height) / 2, h=height)
            elif gap >= 0:
                # With no vertical channel, use only the empty inset alongside
                # the final text slots, keeping the pointer above its own strip.
                left = min(final[id(s)].x for s in below)
                width = min(arrow.w, left - box.x - 4)
                height = width * arrow.h / arrow.w
                if height >= 3 and height < bottom - max(final[id(s)].y for s in below):
                    changes[id(shape)] = _Box(box.x + 2, bottom - height, width, height)
            return


def align_label_panels(items, placed, top, end):
    """Extend a card behind its stacked labels only into unoccupied space."""
    boxes = [(s, _Box(s["x"], s["y"], s["w"], s["h"]), _Box(*placed(s))) for s in items]
    labels = [(original, final) for s, original, final in boxes if s["kind"] == "text"]
    updates = {}
    for panel, box, bounds in boxes:
        if (panel["kind"] != "shape" or panel.get("primitive") != "roundRect"
                or not panel.get("fill") or panel.get("geometry") or panel.get("connector")):
            continue
        content = [(source, target) for source, target in labels if box.overlaps(source)]
        rows = [(source, target) for source, target in content if source.w >= .75 * box.w]
        if len(rows) < 2 or any(
                not box.contains(source)
                or target.x < bounds.x - 1 or target.right > bounds.right + 1
                for source, target in content):
            continue
        rows.sort(key=lambda pair: pair[0].y)
        # A small step number can share the top of a card with an icon.
        # Only an isolated header may be excluded from the text stack.
        if any(source.w < .75 * box.w and (source.bottom > rows[0][0].y or target.bottom > rows[0][1].y)
               for source, target in content):
            continue
        if any(a.bottom > b.y + 1 for (a, _), (b, _) in zip(rows, rows[1:])):
            continue
        start = min(bounds.y, rows[0][1].y)
        stop = max(bounds.bottom, rows[-1][1].bottom)
        if (start == bounds.y and stop == bounds.bottom) or stop - start > bounds.h * 1.5:
            continue
        # Keep a gap to neighboring shapes as well as independent text.
        for _, original, other in boxes:
            if min(bounds.right, other.right) - max(bounds.x, other.x) <= 1:
                continue
            if original.bottom <= box.y:
                start = max(start, min(bounds.y, other.bottom + 2))
            elif original.y >= box.bottom:
                stop = min(stop, max(bounds.bottom, other.y - 2))
        start, stop = max(top, start), min(end, stop)
        if start <= bounds.y and stop >= bounds.bottom:
            updates[id(panel)] = bounds._replace(y=start, h=stop-start)
    if not updates:
        return placed

    def aligned(item):
        return updates[id(item)] if id(item) in updates else placed(item)

    return aligned


def align_panel_bounds(remaining, placed, end):
    """Apply only proven same-row repetitions. Unsupported scenes retain placed."""
    remaining = tuple(remaining)
    shapes = [s for s in remaining if s["kind"] == "shape" and s.get("fill")
              and s.get("primitive") in {"rect", "roundRect", "ellipse", "downArrow"}
              and not s.get("geometry") and not s.get("connector")]
    if not shapes or sum(s["kind"] == "image" for s in remaining) < 2:
        return placed
    content = [s for s in remaining if s["kind"] in {"text", "image", "table", "chart"}]
    original = {id(s): _Box(s["x"], s["y"], s["w"], s["h"]) for s in shapes + content}
    final = {id(s): _Box(*placed(s)) for s in shapes + content}
    icons = [original[id(s)] for s in content if s["kind"] == "image"]
    candidates = []
    for panel in shapes:
        if (panel["primitive"] not in {"rect", "roundRect"}
                or not any(original[id(panel)].contains(icon) for icon in icons)):
            continue
        result = _column(panel, shapes, content, original, final, end)
        if result:
            candidates.append((original[id(panel)], *result))

    updates = {}
    for box, kind, changes in candidates:
        if any(kind == mode and abs(box.y - peer.y) <= 2 and abs(box.h - peer.h) <= 2
               and abs(box.w - peer.w) <= 2 and not box.overlaps(peer)
               for peer, mode, _ in candidates):
            updates.update(changes)
    if not updates:
        return placed

    def aligned(item):
        return tuple(updates[id(item)]) if id(item) in updates else placed(item)

    return aligned
