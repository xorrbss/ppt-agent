"""Select and replay free vector compositions over measured Studio body ink.

Region is absolute (left, top, right, bottom). Boxes stay in measurement order.
Only movable text gets new x, y, w, h, px and ink (a palette key). The caller
applies text changes to the original nodes and remeasures before publication.
The persisted JSON is detached from model data and sealed against input drift.
"""
from __future__ import annotations

from copy import deepcopy
from math import hypot

from .premium_balance import balance, reading_area
from .premium_layers import _compile, _digest, _num, _scene

_VERSION = "studio-premium-layout/v1"
_PARAGRAPH_VERSION = "studio-premium-layout/v2"
_INKS = ("navy", "blue", "ink", "strong")
_FIELDS = {"x", "y", "w", "h", "kind", "movable", "px", "source_id", "role", "node_index", "line_count"}


def _version(boxes):
    return _PARAGRAPH_VERSION if any("line_count" in box for box in boxes) else _VERSION


def _check(ok):
    if not ok:
        raise ValueError("studio_premium_layout_invalid")


def _inputs(region, palette, boxes):
    _check(isinstance(boxes, (list, tuple)) and 2 <= len(boxes) <= 512)
    movable, nodes = set(), set()
    for index, box in enumerate(boxes):
        _check(isinstance(box, dict) and box.keys() <= _FIELDS)
        _check(isinstance(box.get("kind"), str) and box["kind"].strip())
        _check(type(box.get("movable", False)) is bool)
        if "line_count" in box:
            _check(box.get("movable") and "node_index" in box and "source_id" in box
                   and type(box["line_count"]) is int and 2 <= box["line_count"] <= 512)
        if "node_index" in box:
            node = box["node_index"]
            _check(type(node) is int and node >= 0)
            span = range(node, node + box.get("line_count", 1))
            _check(nodes.isdisjoint(span))
            nodes.update(span)
            _check(len(nodes) <= 512)
        if "source_id" in box:
            _check(type(box["source_id"]) in (str, int))
        if "role" in box:
            _check(isinstance(box["role"], str))
        if "px" in box:
            _check(box["kind"] == "text" and _num(box["px"]) > 0)
        if box.get("movable"):
            _check(box["kind"] == "text" and "px" in box)
            movable.add(index)
    _check(movable)
    scene = _scene(region, palette, boxes)
    # The vector scene alone does not cover typography, locks, or SVG node order.
    colors = palette if isinstance(palette, dict) else scene.colors
    binding = _digest([_version(boxes), scene.binding, region, colors, boxes])
    return scene, movable, binding


def _legible(color):
    channels = [v / 255 for v in bytes.fromhex(color[1:])]
    linear = [v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4 for v in channels]
    luminance = sum(k * v for k, v in zip((.2126, .7152, .0722), linear))
    return 1.05 / (luminance + .05) >= 4.5


def _place(moves, boxes, scene, movable):
    _check(isinstance(moves, list) and len(moves) == len(movable))
    remaining = movable.copy()
    final = [dict(box) for box in boxes]
    left, top, right, bottom = scene.region
    for move in moves:
        _check(isinstance(move, list) and len(move) == 5)
        index, x, y, px, ink = move
        _check(type(index) is int and index in remaining)
        remaining.remove(index)
        x, y, px = _num(x), _num(y), _num(px)
        _check(ink in _INKS and _legible(scene.colors[ink]))
        item = final[index]
        old = item["px"]
        _check(max(14, old * 4 / 5) <= px <= min(96, old * 12 / 5))
        scale = px / old
        w, h = item["w"] * scale, item["h"] * scale
        _check(left + 4 <= x and x + w <= right - 4 and top + 4 <= y and y + h <= bottom - 4)
        item.update(x=x, y=y, w=w, h=h, px=px, ink=ink)
    _check(not remaining)
    return final


def _distinct(a, b, region):
    """Require a material change in relative positions, independent of paint.

    A common translation cancels. At least one pair of origins must change
    separation by 6% of the corresponding body dimension. Locked anchors count.
    """
    left, top, right, bottom = region
    for axis, size in (("x", right-left), ("y", bottom-top)):
        offsets = [after[axis] - before[axis] for before, after in zip(a, b, strict=True)]
        if max(offsets) - min(offsets) >= .06 * size:
            return True
    return False


def _clear_and_aligned(bounds, movable):
    """Check only pairs touched by a move. Original locked art may overlap."""
    aligned = set()
    for i in movable:
        x, y, r, b = bounds[i]
        for j, (u, v, end, base) in enumerate(bounds):
            if i == j or (j in movable and j < i):
                continue
            _check(max(u-r, x-end, v-b, y-base) >= 6)
            if min(abs(x-u), abs(r-end), abs(x+r-u-end)/2,
                   abs(y-v), abs(b-base), abs(y+b-v-base)/2) <= 2:
                aligned.add(i)
                aligned.add(j)
    return len(aligned & movable) / len(movable)


def _evaluate(candidate, scene, boxes, movable):
    _check(isinstance(candidate, dict) and candidate.keys() == {"moves", "shapes"})
    final = _place(candidate["moves"], boxes, scene, movable)
    _check(_distinct(boxes, final, scene.region))
    placed = _scene(scene.region, scene.colors, final)
    alignment = _clear_and_aligned(placed.boxes, movable)
    accepted = []
    fragment, vector_score, _ = _compile(placed, candidate["shapes"], accepted=accepted)
    return final, accepted, fragment, alignment, vector_score


def _score(region, boxes, final, movable, alignment, vector_score, shapes):
    """Reward clear type hierarchy and a readable spread without rewarding excess ink."""
    left, top, right, bottom = region
    width, height = right - left, bottom - top
    sizes = sorted(final[i]["px"] for i in movable)
    if len(sizes) > 1:
        emphasis = min(1., sizes[-1] / sizes[(len(sizes)-1)//2] - 1)
    else:
        original = boxes[next(iter(movable))]["px"]
        emphasis = min(1., sizes[0] / min(96, original * 12 / 5))
    # Existing fixed artwork should not dominate the silhouette of a new text layout.
    span = reading_area(region, boxes, final, shapes)
    coverage, neg_gap, neg_length = vector_score
    proximity = 1 + neg_gap / 20
    economy = 1 / (1 - neg_length / hypot(width, height))
    return 2*emphasis + 2*alignment + span + proximity + economy + coverage / len(final)


def _seal(binding, moves, shapes, fragment, version=_VERSION):
    return _digest([version, binding, moves, shapes, fragment])


def _sealed(boxes, binding, moves, shapes, fragment):
    moves = sorted(moves, key=lambda move: move[0])
    version = _version(boxes)
    return dict(version=version, binding=binding, moves=moves, shapes=shapes,
                digest=_seal(binding, moves, shapes, fragment, version))


def _refine(scene, boxes, movable, binding, result):
    final, shapes, _, _, vectors = result
    candidate = balance(scene.region, boxes, final, shapes, -vectors[1])
    if not candidate:
        return None
    try:
        adjusted = _evaluate(candidate, scene, boxes, movable)
    except ValueError:
        return None
    placed, accepted, fragment, _, _ = adjusted
    if (len(accepted) != len(shapes)
            or reading_area(scene.region, boxes, placed, accepted)
            <= reading_area(scene.region, boxes, final, shapes)):
        return None
    return _sealed(boxes, binding, candidate["moves"], accepted, fragment), adjusted


def rebalance_saved(saved, palette):
    """Only an explicit new revision may replace a previously sealed design."""
    _check(saved.get("free_layout") is True)
    boxes, region, layer = saved["boxes"], saved["region"], saved["layer"]
    scene, movable, binding = _inputs(region, palette, boxes)
    result = _verified(layer, scene, boxes, movable, binding)
    refined = _refine(scene, boxes, movable, binding, result)
    return {**saved, "layer": refined[0]} if refined else None


def select_composition(candidates, *, region, palette, boxes):
    """Choose one of two proposals. Never substitute an unchanged baseline."""
    _check(isinstance(candidates, list) and len(candidates) == 2)
    scene, movable, binding = _inputs(region, palette, boxes)
    valid = []
    for candidate in candidates:
        try:
            result = _evaluate(candidate, scene, boxes, movable)
        except ValueError:
            continue
        original = result[0]
        if valid and not _distinct(valid[0][1], original, scene.region):
            raise ValueError("studio_premium_duplicate_composition")
        refined = _refine(scene, boxes, movable, binding, result)
        if refined:
            selected, result = refined
        else:
            selected = _sealed(boxes, binding, candidate["moves"], result[1], result[2])
        final, shapes, _, alignment, vectors = result
        score = _score(scene.region, boxes, final, movable, alignment, vectors, shapes)
        valid.append(((score, selected["digest"]), original, selected))
    if not valid:
        raise ValueError("studio_premium_no_safe_composition")
    return deepcopy(max(valid, key=lambda proposal: proposal[0])[2])


def replay_composition(composition, *, region, palette, boxes):
    """Revalidate the sealed proposal against the original measured input."""
    scene, movable, binding = _inputs(region, palette, boxes)
    final, _, fragment, _, _ = _verified(composition, scene, boxes, movable, binding)
    return final, fragment


def _verified(composition, scene, boxes, movable, binding):
    _check(isinstance(composition, dict)
           and composition.keys() == {"version", "binding", "moves", "shapes", "digest"})
    version = _version(boxes)
    _check(composition["version"] == version and composition["binding"] == binding)
    moves, shapes = composition["moves"], composition["shapes"]
    candidate = {"moves": moves, "shapes": shapes}
    result = _evaluate(candidate, scene, boxes, movable)
    _, accepted, fragment, _, _ = result
    _check(len(shapes) == len(accepted) and [move[0] for move in moves] == sorted(movable))
    _check(composition["digest"] == _seal(binding, moves, shapes, fragment, version))
    return result

