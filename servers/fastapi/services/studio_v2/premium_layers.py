"""Pure, versioned SVG underlays for already laid out Studio bodies.

Coordinates are absolute canvas pixels. region is (left, top, right, bottom).
boxes is the complete, ordered set of protected final ink/reservation rectangles
(x, y, w, h), or mappings with those keys and optional role and source_id.
Include text, pictures, native objects and existing foreground geometry. Never
use raw, pre-projection bounds. Insert render_layer's fragment before the body,
inside its frame. Caller owns source revision binding and full slide admission.

Store the selected command stream, never model markup. Circular SVG arcs and
Bezier curves lower to line segments (<= .25px chord error); axial colour ramps
are explicitly authored as 16 solid bands. No SVG paint servers or fonts.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from xml.etree import ElementTree as ET

_VERSION = "studio-premium-vector/v1"
_ROLES = ("navy", "blue", "ink", "tint", "stripe", "accent", "highlight", "strong")
_EPS = .25


def _require(ok):
    if not ok:
        raise ValueError("studio_premium_geometry_invalid")


def _num(x):
    _require(type(x) in (int, float) and -100000 <= x <= 100000)
    return float(x)


def _rect(args):
    _require(isinstance(args, (tuple, list)) and len(args) == 4)
    x, y, w, h = map(_num, args)
    _require(w > 0 and h > 0)
    return x, y, x+w, y+h


def _digest(value):
    data = json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


@dataclass(frozen=True)
class _Scene:
    region: tuple
    colors: dict
    boxes: tuple
    binding: str


def _scene(region, palette, boxes):
    _require(isinstance(region, (list, tuple)) and len(region) == 4)
    l, t, r, b = map(_num, region)
    _require(0 <= l < r and 0 <= t < b)
    colors = {k: palette.get(k) if isinstance(palette, dict) else getattr(palette, k, None)
              for k in _ROLES}
    _require(all(isinstance(c, str) and re.fullmatch(r"#[0-9A-Fa-f]{6}", c)
                 for c in colors.values()))
    _require(isinstance(boxes, (tuple, list)) and 2 <= len(boxes) <= 512)
    bounds, ids = [], []
    for item in boxes:
        if isinstance(item, dict):
            ids.append(item.get("source_id", item.get("id")))
            item = [item.get(k) for k in ("x", "y", "w", "h")]
        else:
            ids.append(None)
        bounds.append(_rect(item))
    area = l, t, r, b
    _require(sum(x < r and y < b and right > l and bottom > t
                 for x, y, right, bottom in bounds) >= 2)
    return _Scene(area, colors, tuple(bounds), _digest([_VERSION, area, colors, bounds, ids]))


def _arc(start, args):
    rx, ry, angle, large, sweep, x, y = args
    _require(0 < rx == ry <= 8192 and angle == 0 and large in (0, 1) and sweep in (0, 1))
    dx, dy = x - start[0], y - start[1]
    chord = math.hypot(dx, dy)
    _require(0 < chord <= 2*rx)
    offset = math.sqrt(max(0, rx*rx - chord*chord/4)) / chord
    if large == sweep:
        offset = -offset
    cx, cy = start[0] + dx/2 - dy*offset, start[1] + dy/2 + dx*offset
    theta = math.atan2(start[1]-cy, start[0]-cx)
    span = 2*math.asin(chord / (2*rx))
    if large:
        span = math.tau - span
    if not sweep:
        span = -span
    steps = max(2, math.ceil(abs(span)*math.sqrt(rx/(8*_EPS))))
    _require(steps <= 192)
    for i in range(1, steps):
        a = theta + span*i/steps
        yield cx + rx*math.cos(a), cy + rx*math.sin(a)
    yield x, y


def _curve(control, depth=0):
    # Convex hull of control-point errors relative to the linear interpolant.
    a, z = control[0], control[-1]
    if all(math.dist(p, tuple(x+(y-x)*i/(len(control)-1) for x, y in zip(a, z))) <= _EPS
           for i, p in enumerate(control[1:-1], 1)):
        yield z
        return
    _require(depth < 10)
    left, right = [a], [z]
    while len(control) > 1:
        control = [((x+u)/2, (y+v)/2) for (x, y), (u, v) in zip(control, control[1:])]
        left.append(control[0])
        right.append(control[-1])
    yield from _curve(left, depth+1)
    yield from _curve(right[::-1], depth+1)


def _path(commands):
    _require(isinstance(commands, list) and 2 <= len(commands) <= 32)
    points = []
    for index, cmd in enumerate(commands):
        _require(isinstance(cmd, list) and 1 <= len(cmd) <= 8 and type(cmd[0]) is str)
        op, args = cmd[0], list(map(_num, cmd[1:]))
        _require({"M": 2, "L": 2, "Q": 4, "C": 6, "A": 7, "Z": 0}.get(op) == len(args))
        _require((op == "M") == (index == 0))
        if op == "Z":
            _require(index == len(commands)-1 and len(points) >= 3)
            if points[-1] != points[0]:
                points.append(points[0])
        elif op in ("M", "L"):
            points.append(tuple(args))
        elif op == "A":
            points.extend(_arc(points[-1], args))
        else:
            points.extend(_curve([points[-1], *zip(args[::2], args[1::2])]))
        _require(len(points) <= 256)
    return points


def _overlap(p, q, bounds, pad):
    """Closed segment vs expanded box. Touching counts as a collision."""
    low, high = 0., 1.
    for a, z, l, r in zip(p, q, bounds[:2], bounds[2:]):
        if a == z:
            if not l-pad <= a <= r+pad:
                return False
        else:
            u, v = (l-pad-a)/(z-a), (r+pad-a)/(z-a)
            low, high = max(low, min(u, v)), min(high, max(u, v))
            if high < low:
                return False
    return True


def _inside(p, points):
    x, y = p
    # SVG's default fill rule is nonzero, including contours traced twice.
    winding = 0
    for (a, b), (c, d) in zip(points, points[1:]):
        if (b > y) != (d > y) and x < a+(y-b)*(c-a)/(d-b):
            winding += 1 if d > b else -1
    return winding != 0


def _clearance(p, box):
    x, y = p
    l, t, r, b = box
    return math.hypot(max(l-x, x-r, 0), max(t-y, y-b, 0))


def _paint(colors, key):
    _require(type(key) is str and key in colors)
    return colors[key]


def _bands(box, fill, colors):
    _require(isinstance(fill, list) and len(fill) == 3 and fill[2] in ("x", "y"))
    start, end = [bytes.fromhex(_paint(colors, c)[1:]) for c in fill[:2]]
    l, t, r, b = box
    w, h = r-l, b-t
    vertical = fill[2] == "y"
    _require(start != end and min(w, h) >= 1 and (h if vertical else w) >= 16)
    for i in range(16):
        color = "#" + bytes(round(a+(z-a)*i/15) for a, z in zip(start, end)).hex()
        x, y, width, height = ((l, t+h*i/16, w, h/16) if vertical
                               else (l+w*i/16, t, w/16, h))
        yield ET.Element("rect", x=f"{x:.3f}", y=f"{y:.3f}", width=f"{width:.3f}",
                         height=f"{height:.3f}", fill=color)


def _shape(scene, shape, *, selecting=False):
    _require(isinstance(shape, dict))
    anchors = shape.get("anchors")
    _require(isinstance(anchors, list) and 1 <= len(anchors) <= 8
             and all(type(i) is int and 0 <= i < len(scene.boxes) for i in anchors)
             and len(set(anchors)) == len(anchors))
    stroke = "stroke" in shape
    pad = 1.5
    if "rect" in shape:
        _require(shape.keys() == {"anchors", "rect", "fill"})
        box = _rect(shape["rect"])
        l, t, r, b = box
        points = [(l, t), (r, t), (r, b), (l, b), (l, t)]
        nodes = list(_bands(box, shape["fill"], scene.colors))
    else:
        if stroke:
            _require(shape.keys() == {"anchors", "path", "stroke", "width"})
            width = _num(shape["width"])
            _require(1 <= width <= 8)
            pad += width/2
            paint = {"stroke": _paint(scene.colors, shape["stroke"]), "fill": "none",
                     "stroke-width": f"{width:.3f}", "stroke-linejoin": "round",
                     "stroke-linecap": "round"}
        else:
            _require(shape.keys() == {"anchors", "path", "fill"})
            paint = {"fill": _paint(scene.colors, shape["fill"])}
        points = _path(shape["path"])
        closed = shape["path"][-1][0] == "Z"
        _require(stroke or closed)
        d = " ".join(f"{'L' if i else 'M'} {x:.3f} {y:.3f}"
                     for i, (x, y) in enumerate(points[:-1] if closed else points))
        nodes = [ET.Element("path", d=d + (" Z" if closed else ""), **paint)]
    # Check the quantized output too. Reject tiny segments that collapse in SVG.
    points = [(round(x, 3), round(y, 3)) for x, y in points]
    _require(all(a != z for a, z in zip(points, points[1:])))
    xs, ys = zip(*points)
    left, top, right, bottom = min(xs), min(ys), max(xs), max(ys)
    l, t, r, b = scene.region
    _require(l+pad <= left and right <= r-pad and t+pad <= top and bottom <= b-pad)
    length = sum(math.dist(a, z) for a, z in zip(points, points[1:]))
    span = math.hypot(right-left, bottom-top)
    _require(span >= 4 and length <= 6*span)
    if not stroke:
        area = sum(x*v-y*u for (x, y), (u, v) in zip(points, points[1:]))
        _require(abs(area) >= 8)
    for box in scene.boxes:
        if (box[2] < left-pad or box[0] > right+pad
                or box[3] < top-pad or box[1] > bottom+pad):
            continue
        _require(not any(_overlap(a, z, box, pad) for a, z in zip(points, points[1:])))
        if not stroke:
            _require(not _inside(box[:2], points))
    gaps = [min(_clearance(p, scene.boxes[i]) for p in points) for i in anchors]
    _require(max(gaps) <= 20)
    # New proposals only. A single local accent must not turn into a rule
    # across the page. Frozen layers still replay with the original geometry.
    if selecting and len(anchors) == 1 and any(
            _clearance(p, scene.boxes[anchors[0]]) > 48 for p in points):
        return None
    return nodes, anchors, gaps, length, len(points)


def _compile(scene, shapes, *, accepted=None):
    _require(isinstance(shapes, list) and 1 <= len(shapes) <= 24)
    root = ET.Element("g", id="body-premium-" + scene.binding[:16])
    connected, seen = set(), set()
    gaps, length, vertices = [], 0., 0
    for shape in shapes:
        built = _shape(scene, shape, selecting=accepted is not None)
        if built is None:
            continue
        i = len(seen)
        nodes, anchors, distances, size, count = built
        vertices += count
        _require(vertices <= 768 and len(root)+len(nodes) <= 96)
        signature = tuple((node.get("d"), node.get("x"), node.get("y"),
                           node.get("width"), node.get("height")) for node in nodes)
        _require(signature not in seen)
        seen.add(signature)
        if accepted is not None:
            accepted.append(shape)
        for j, node in enumerate(nodes):
            node.set("id", f"{root.get('id')}-{i}-{j}")
            root.append(node)
        gaps.extend(distances)
        length += size
        if len(anchors) > 1:
            connected.update(anchors)
    # A collection of unrelated marks is not an infographic.
    _require(connected)
    fragment = ET.tostring(root, encoding="unicode")
    # Favour connected source coverage, anchor proximity, then visual economy.
    score = (len(connected), -max(gaps), -length)
    return fragment, score, frozenset(seen)


def select_layer(candidates, *, region, palette, boxes):
    """Validate competing original vector compositions, retaining only the winner."""
    scene = _scene(region, palette, boxes)
    _require(isinstance(candidates, list) and len(candidates) == 2)
    valid = {}
    for shapes in candidates:
        try:
            accepted = []
            fragment, score, geometry = _compile(scene, shapes, accepted=accepted)
        except ValueError:
            continue
        if geometry in valid:
            raise ValueError("studio_premium_duplicate_design")
        valid[geometry] = (score, fragment, accepted)
    if not valid:
        raise ValueError("studio_premium_no_safe_design")
    _, fragment, shapes = max(valid.values(), key=lambda item: item[0])
    return {"version": _VERSION, "binding": scene.binding, "shapes": shapes,
            "digest": _digest([scene.binding, shapes, fragment])}


def render_layer(layer, *, region, palette, boxes):
    """Replay one selected JSON layer against the same immutable final scene."""
    scene = _scene(region, palette, boxes)
    _require(isinstance(layer, dict) and layer.keys() == {"version", "binding", "shapes", "digest"})
    _require(layer["version"] == _VERSION and layer["binding"] == scene.binding)
    fragment, _, _ = _compile(scene, layer["shapes"])
    _require(layer["digest"] == _digest([scene.binding, layer["shapes"], fragment]))
    return fragment

