"""Measure the main reading area separately from detached notes.

Only new, explicitly requested layouts may be adjusted. Each connected set
of annotations and text keeps its relative geometry. Replays are immutable.
"""
from __future__ import annotations

from .premium_text import envelope


def _body(region, boxes, final, shapes):
    left, top, right, bottom = region
    threshold = top + (bottom - top) * .82
    linked = {i for s in shapes for i in s["anchors"]}
    # A low last row in a diagram is not a footer. Require evidence in both
    # the source and the proposal, and no explicit connection to other ink.
    notes = {i for i, b in enumerate(final)
             if i not in linked and b["kind"] == "text"
             and b["y"] >= threshold and boxes[i]["y"] >= threshold
             and b["h"] <= .065 * (bottom - top)}
    main = set(range(len(final))) - notes
    if notes:
        bottom = min(final[i]["y"] for i in notes)
    return main, (left, top, right, bottom)


def reading_area(region, boxes, final, shapes):
    """Reward readable coverage on both axes without encouraging edge filling."""
    main, (l, t, r, b) = _body(region, boxes, final, shapes)
    if not main:
        return 0.
    bounds = envelope([final[i] for i in main])
    score = 0.
    for axis, size, start, end in (("x", "w", l, r), ("y", "h", t, b)):
        span = end - start
        lead = bounds[axis] - start
        tail = end - bounds[axis] - bounds[size]
        score += min(1., bounds[size] / (.65 * span))
        score -= max(0., (max(lead, tail) - .25 * span) / span)
    return score / 2


def _clusters(shapes):
    clusters = []
    for shape in shapes:
        group = set(shape["anchors"])
        for previous in clusters[:]:
            if not previous.isdisjoint(group):
                group.update(previous)
                clusters.remove(previous)
        clusters.append(group)
    return clusters


def has_open_space(plan):
    """Cheap history hint. The write path replays and verifies the saved seal."""
    if not plan or plan.get("premium_state") != "completed":
        return False
    saved = plan.get("premium_layer") or {}
    if not saved.get("free_layout") or not all(b.get("movable") for b in saved["boxes"]):
        return False
    final = list(saved["boxes"])
    for i, x, y, px, ink in saved["layer"]["moves"]:
        item = final[i]
        scale = px / item["px"]
        final[i] = dict(item, x=x, y=y, px=px, ink=ink, w=item["w"]*scale, h=item["h"]*scale)
    return _tracks(saved["region"], saved["boxes"], final, saved["layer"]["shapes"]) is not None


def _transform(shape, dx, dy, scale):
    def point(x, y):
        return [x * scale + dx, y * scale + dy]

    if "rect" in shape:
        x, y, w, h = shape["rect"]
        return {**shape, "rect": [*point(x, y), w * scale, h * scale]}
    path = []
    for cmd, *coords in shape["path"]:
        if cmd == "A":
            rx, ry, rotation, large, sweep, x, y = coords
            path.append([cmd, rx * scale, ry * scale, rotation, large, sweep, *point(x, y)])
        else:
            path.append([cmd, *(v for pair in zip(coords[::2], coords[1::2]) for v in point(*pair))])
    result = {**shape, "path": path}
    if "width" in shape:
        result["width"] = min(8., shape["width"] * scale)
    return result


def _tracks(region, boxes, final, shapes):
    if not all(b.get("movable") for b in boxes):
        return None
    main, (l, t, r, b) = _body(region, boxes, final, shapes)
    groups = _clusters(shapes)
    if len(groups) < 2 or any(len(g) < 2 for g in groups) or set().union(*groups) != main:
        return None
    tracks = [(g, envelope([final[i] for i in g])) for g in groups]
    tracks.sort(key=lambda p: p[1]["x"])
    area = envelope([band for _, band in tracks])
    height, width = b - t, r - l
    # Preserve asymmetric layouts, staggered paths and intentionally dense pages.
    if (area["h"] > .60 * height
            or abs(area["y"] + area["h"]/2 - (b+t)/2) < .13 * height
            or any(band["h"] < .85 * area["h"] for _, band in tracks)
            or any(a["x"] + a["w"] >= z["x"] for (_, a), (_, z) in zip(tracks, tracks[1:]))):
        return None
    pitch = width / len(tracks)
    if any(abs(band["x"] + band["w"]/2 - (l + (k+.5)*pitch)) > .25 * pitch
           for k, (_, band) in enumerate(tracks)):
        return None
    return main, tracks, area, height, pitch


def balance(region, boxes, final, shapes, max_gap):
    """Return one conservative alternative for sparse, repeated columns."""
    layout = _tracks(region, boxes, final, shapes)
    if layout is None:
        return None
    main, tracks, area, height, pitch = layout
    l, t, _, _ = region
    limit = min(min(96., boxes[i]["px"]*2.4) / final[i]["px"] for i in main)
    widest = max(band["w"] for _, band in tracks)
    scale = max(1., min(1.22, limit, .80 * pitch / widest, .60 * height / area["h"],
                        19.8 / max(1., max_gap)))
    dy = t + .48 * (height - scale * area["h"]) - scale * area["y"]
    shifts = {}
    for k, (group, band) in enumerate(tracks):
        dx = l + k*pitch + (pitch - widest*scale)/2 - scale*band["x"]
        shifts.update(dict.fromkeys(group, dx))
    moves = []
    for i, item in enumerate(final):
        x, y, px = item["x"], item["y"], item["px"]
        if i in main:
            x, y, px = x*scale + shifts[i], y*scale + dy, px*scale
        else:
            # Keep notes in their own band, aligned with the first track.
            first = tracks[0][1]["x"]
            if abs(x-first) < 2:
                x = l + (pitch - widest*scale)/2
            px = max(px, min(px*scale, 96., boxes[i]["px"]*2.4, min(final[j]["px"] for j in main)))
        moves.append([i, x, y, px, item["ink"]])
    vectors = [_transform(s, shifts[s["anchors"][0]], dy, scale) for s in shapes]
    return {"moves": moves, "shapes": vectors}
