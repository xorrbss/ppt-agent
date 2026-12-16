"""Find repeated panel interiors in a complete, paint-ordered body measurement.

Each result begins with a fixed rectangle, never a translation target. The
caller binds all indices to the sealed nodes, attests independent panel images
and excludes any external dependencies not represented by the boxes. Preserve
the exact occurrences and remeasure containment and separation after reflow.
"""

import re
from collections import Counter

_FIELDS = {"node_index", "kind", "x", "y", "w", "h", "role", "source_id", "movable", "px",
           "simple", "solid", "font", "anchor"}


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
                or any(type(box.get(k, False)) is not bool for k in ("simple", "solid", "movable"))
                or (kind != "text" and box.get("movable"))
                or not _number(box.get("font", 0)) or box.get("font", 0) < 0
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


def _contains(outer, inner, inset=0):
    x, y, r, b = outer
    u, v, end, base = inner
    return x+inset <= u and y+inset <= v and end <= r-inset and base <= b-inset


def _gap(a, b):
    return max(a[0]-b[2], b[0]-a[2], a[1]-b[3], b[1]-a[3])


def _ancestor(box, region):
    """Only a static enclosing surface painted before the panel may underlie it."""
    if not box.get("simple"):
        return False
    if box["kind"] == "rect":
        return box.get("role") in (None, "background")
    # A registered body can have a full-width locked backdrop. It stays
    # outside every group, even when it contains several smaller plates.
    left, top, right, bottom = region
    return (box["kind"] == "image" and box.get("role") == "locked_image"
            and box["w"] >= .85 * (right-left) and box["h"] >= .5 * (bottom-top))


def _icon(plate, image, texts):
    """A single attested icon must sit beside or above the text block."""
    x, y, r, b = image
    if (r-x)*(b-y) > plate["w"] * plate["h"] / 4:
        return False
    left, top = min(t[0] for t in texts), min(t[1] for t in texts)
    right, end = max(t[2] for t in texts), max(t[3] for t in texts)
    return ((b < top and left <= (x+r)/2 <= right)
            or ((r < left or x > right) and top <= (y+b)/2 <= end))


def _interior(i, boxes, bounds, region, sources):
    outer = bounds[i]
    children, texts = [], []
    image = None
    for j, box in enumerate(boxes):
        other = bounds[j]
        if j == i or _gap(outer, other) >= 1:
            continue
        if j < i and _contains(other, outer, 1) and _ancestor(box, region):
            continue
        # Include all intersecting ink or reject the panel. A nested plate
        # can be considered separately, never stripped out of its parent.
        if (j < i or not _contains(outer, other, 1) or not box.get("simple")
                or ("source_id" in box and sources[box["source_id"]] != 1)
                or any(_gap(other, bounds[k]) <= 0 for k in children)):
            return ()
        if (box["kind"] == "text" and box.get("solid") and box.get("font", 0) > 0
                and box.get("anchor") in ("start", "middle", "end")
                and box.get("role") in (None, "body", "content", "text")):
            texts.append(other)
        elif box["kind"] == "image" and box.get("role") == "panel_image" and image is None:
            image = other
        else:
            return ()
        children.append(j)
    if not texts or (image is not None and not _icon(boxes[i], image, texts)):
        return ()
    return (i, *children)


def _peers(a, b, *, vertical=False):
    """Match nearby, similarly sized plates on one row or column."""
    axis, span = ("y", "h") if vertical else ("x", "w")
    cross, depth = ("x", "w") if vertical else ("y", "h")
    size = min(a[span], b[span])
    thickness = min(a[depth], b[depth])
    gap = max(a[axis]-b[axis]-b[span], b[axis]-a[axis]-a[span])
    return (0 < gap <= size / 2 and abs(a[span]-b[span]) <= size * .1
            and abs(a[depth]-b[depth]) <= thickness * .1
            and abs(a[cross]-b[cross]) <= max(2, thickness * .03))


def panel_groups(boxes, region):
    """Return disjoint (fixed plate, *content) indices in original box order."""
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
    # Keep governing strips and the footer zone fixed even without role hints.
    plates = [i for i, b in enumerate(boxes)
              if b["kind"] == "rect" and b.get("solid") and b.get("simple")
              and "role" not in b and _contains(region, bounds[i])
              and b["w"] < .8 * (right-left) and b["y"] < bottom - .1 * (bottom-top)]
    candidates = []
    for i in plates:
        group = _interior(i, boxes, bounds, region, sources)
        if not group:
            continue
        plate = boxes[i]
        fonts = [boxes[j]["font"] for j in group[1:] if boxes[j]["kind"] == "text"]
        single = len(group) == 2
        # Single labels need a repeated comparison row, not a matrix of
        # individual cells. Check vertical repetition even in rejected peers.
        if single and (plate["h"] < 2 * fonts[0] or any(
                _peers(plate, boxes[j], vertical=True) for j in plates if i != j)):
            continue
        has_icon = any(boxes[j]["kind"] == "image" for j in group[1:])
        candidates.append((group, single, has_icon, max(fonts)))

    groups = []
    for group, single, icon, font in candidates:
        plate = boxes[group[0]]
        for other, lone, picture, size in candidates:
            if (other == group or single != lone or icon != picture
                    or max(font, size) > 1.25 * min(font, size)):
                continue
            peer = boxes[other[0]]
            if (_peers(plate, peer)
                    or (not single and _peers(plate, peer, vertical=True))):
                groups.append(group)
                break
    return tuple(groups)


def measured_panels(body, boxes, region, fixed_lines):
    """Project sealed source lines onto fixed plates without changing layout indices."""
    from .premium_text import envelope

    counts = Counter(b["source_id"] for b in boxes if "source_id" in b)
    runs = {}
    for group in fixed_lines:
        if len(group) < 2:
            continue
        if list(group) != list(range(group[0], group[0] + len(group))):
            continue
        items = [boxes[i] for i in group]
        key = items[0].get("source_id")
        if key is not None and counts[key] == len(items) and all(
                b.get("source_id") == key and b["kind"] == "text" and not b.get("movable")
                and b["node_index"] == items[0]["node_index"] + j for j, b in enumerate(items)):
            runs[group[0]] = items

    projected = []
    skip = 0
    for i, b in enumerate(boxes):
        if i < skip:
            continue
        run = runs.get(i, [b])
        skip = i + len(run)
        nodes = [body[item["node_index"]] for item in run]
        node = nodes[0]
        item = {k: v for k, v in b.items() if k in _FIELDS}
        projected.append(item)
        if len(run) > 1:
            item.update(envelope(run))
        if b.get("movable") or any(len(n) or any(k in n.attrib for k in (
                "transform", "clip-path", "mask", "filter", "style", "class", "rotate", "dx", "dy")) for n in nodes):
            continue
        item["simple"] = True
        item["solid"] = all(re.fullmatch(r"#[0-9a-fA-F]{6}", n.get("fill", ""))
                            and n.get("fill-opacity", "1") == "1" and n.get("opacity", "1") == "1"
                            for n in nodes)
        if b["kind"] == "text" and "source_id" in b:
            if any(n.get("font-size") != node.get("font-size")
                   or n.get("text-anchor") != node.get("text-anchor") for n in nodes):
                continue
            try:
                item["font"] = float(node.get("font-size", "0"))
            except ValueError:
                continue
            item["anchor"] = node.get("text-anchor", "start")
    return projected, panel_groups(projected, region)
