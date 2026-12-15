"""Conservative rigid translation candidates for measured premium body scenes.

The caller must bind these boxes to the complete visible scene in paint order
and verify the original nodes. Bounds cannot prove a filled backplate, absence
of transforms, locks or external group/connector links, or source ownership.
Only supply source IDs for complete, uniquely matched occurrences. A locked
image without an independent ownership proof is never eligible.

Recompute on the original scene at replay. Translate every member together,
preserve paint order, then check final clearance, coverage and measured ink.
"""

from collections import Counter

_FIELDS = {"node_index", "kind", "x", "y", "w", "h", "role", "source_id", "movable", "px"}


def _number(value):
    # Match premium_layers' bounded coordinates, including rejection of bool and NaN.
    return type(value) in (int, float) and -100000 <= value <= 100000


def _bounds(boxes):
    bounds = []
    last = -1
    for box in boxes:
        if not isinstance(box, dict) or not box.keys() <= _FIELDS:
            return ()
        node = box.get("node_index")
        if type(node) is not int or node <= last:
            return ()
        last = node
        kind = box.get("kind")
        if (not isinstance(kind, str) or not kind.strip()
                or type(box.get("movable", False)) is not bool
                or ("role" in box and not isinstance(box["role"], str))):
            return ()
        if "source_id" in box:
            source = box["source_id"]
            if type(source) is not int and (
                    type(source) is not str or not source or source != source.strip()):
                return ()
        if "px" in box and (kind != "text" or not _number(box["px"]) or box["px"] <= 0):
            return ()
        coords = tuple(box.get(k) for k in ("x", "y", "w", "h"))
        if not all(map(_number, coords)):
            return ()
        x, y, w, h = coords
        if not (x < x+w and y < y+h):
            return ()
        bounds.append((x, y, x+w, y+h))
    return bounds


def _inside(outer, inner):
    x, y, r, b = outer
    u, v, end, base = inner
    return x+4 <= u and y+4 <= v and end <= r-4 and base <= b-4


def _gap(a, b):
    return max(a[0]-b[2], b[0]-a[2], a[1]-b[3], b[1]-a[3])


def _cluster(index, boxes, bounds, sources):
    outer = bounds[index]
    children = []
    for i, box in enumerate(boxes):
        if i == index or _gap(outer, bounds[i]) >= 6:
            continue
        # A near neighbour, partial overlap, nested frame or connector
        # invalidates the entire candidate. Never extract a safe-looking subset.
        if (i < index or not _inside(outer, bounds[i]) or box["kind"] not in ("text", "image")
                or box.get("role") not in (None, "body", "content", box["kind"])
                or box.get("movable") or "px" in box or "source_id" not in box
                or sources[box["source_id"]] != 1 or min(box["w"], box["h"]) <= 1):
            return ()
        if any(_gap(bounds[j], bounds[i]) <= 0 for j in children):
            return ()
        children.append(i)
    if not children or (len(children) > 1 and any(boxes[i]["kind"] == "image" for i in children)):
        return ()
    return (index, *children)


def rigid_groups(boxes, region):
    """Return isolated backplate and child box indices in measurement order."""
    if (not isinstance(region, (list, tuple)) or len(region) != 4 or not all(map(_number, region))
            or not isinstance(boxes, (list, tuple)) or not 2 <= len(boxes) <= 512):
        return ()
    left, top, right, bottom = region
    if not (0 <= left < right and 0 <= top < bottom):
        return ()
    bounds = _bounds(boxes)
    if not bounds:
        return ()
    sources = Counter(b["source_id"] for b in boxes if "source_id" in b)
    groups = []
    for i, box in enumerate(boxes):
        # Exclude thin dividers and page-spanning bands. Apply the scene's
        # wash thresholds per axis even if a strip encloses a source label.
        if (box["kind"] != "rect" or "role" in box or box.get("movable")
                or ("source_id" in box and sources[box["source_id"]] != 1)
                or not _inside(region, bounds[i])
                or min(box["w"], box["h"]) * 10 <= max(box["w"], box["h"])
                or box["w"] >= .85 * (right-left) or box["h"] >= .8 * (bottom-top)):
            continue
        group = _cluster(i, boxes, bounds, sources)
        if group:
            groups.append(group)
    return tuple(groups)
