"""Compile one panel-relative JSON accent against final, absolute ink bounds."""
from __future__ import annotations

import re
from collections.abc import Sequence
from xml.etree import ElementTree as ET

from . import premium_layers as layers


PANEL_VECTOR_GUIDE = """Accent JSON only {"path":[["M",x,y],["Q",cx,cy,x,y]],"stroke":"blue","width":2}.
Use 2-32 arrays: initial M x y, then L x y, Q cx cy x y or C x1 y1 x2 y2 x y,
optional final Z. Panel-local numbers 0..1000 from top left. Width 1..8px.
Stroke: navy|blue|ink|tint|stripe|accent|highlight|strong. No extra keys or markup.
Keep stroke edges >1.5px from panel boundary and all text/images. Place vertices
within 20px of two distinct panel boxes or within 20px of one and entirely
within 48px of it. Span >=4px, length <=6x bounding diagonal, <=256 flattened
points. Avoid collapsed segments."""


def _absolute_path(path, region):
    left, top, right, bottom = region
    scale = (right - left, bottom - top)
    layers._require(type(path) is list and 2 <= len(path) <= 32)
    commands = []
    for command in path:
        layers._require(type(command) is list and 1 <= len(command) <= 7
                        and type(command[0]) is str and command[0] in ("M", "L", "Q", "C", "Z"))
        converted = [command[0]]
        for i, value in enumerate(command[1:]):
            coordinate = layers._num(value)
            layers._require(0 <= coordinate <= 1000)
            axis = i % 2
            converted.append(region[axis] + scale[axis] * coordinate / 1000)
        commands.append(converted)
    return commands


def panel_vector(spec, *, rect, obstacles, palette) -> str:
    """Return one checked path, with no provider markup or caller-supplied anchors."""
    layers._require(type(spec) is dict and spec.keys() == {"path", "stroke", "width"})
    role = spec["stroke"]
    layers._require(type(role) is str and role in layers._ROLES)
    color = palette.get(role) if isinstance(palette, dict) else getattr(palette, role, None)
    layers._require(type(color) is str and re.fullmatch(r"#[0-9a-fA-F]{6}", color))
    width = layers._num(spec["width"])
    layers._require(1 <= width <= 8)
    region = layers._rect(rect)
    left, top, right, bottom = region
    layers._require(left >= 0 and top >= 0 and right <= 100000 and bottom <= 100000)
    layers._require(isinstance(obstacles, Sequence) and 1 <= len(obstacles) <= 512)
    boxes = []
    for item in obstacles:
        layers._require(isinstance(item, dict))
        boxes.append(layers._rect([item.get(key) for key in ("x", "y", "w", "h")]))

    path = _absolute_path(spec["path"], region)
    vertices = [(round(x, 3), round(y, 3)) for x, y in layers._path(path)]
    # A panel may contain just one label. Never count duplicate ink or external
    # neighbors as a second anchor, but protect all boxes from the stroke.
    anchors = []
    for index, box in enumerate(boxes):
        x, y, r, b = box
        if x >= right or y >= bottom or r <= left or b <= top:
            continue
        if anchors and box == boxes[anchors[0]]:
            continue
        if any(layers._clearance(point, box) <= 20 for point in vertices):
            anchors.append(index)
            if len(anchors) == 2:
                break

    # The parent seals the fragment. Deck-level scene IDs and connectivity
    # requirements do not apply to an individual panel accent.
    scene = layers._Scene(region, {role: color}, tuple(boxes), binding="")
    shape = {"path": path, "stroke": role, "width": round(width, 3), "anchors": anchors}
    built = layers._shape(scene, shape, selecting=True)
    layers._require(built is not None)
    nodes, *_ = built
    return ET.tostring(nodes[0], encoding="unicode")


def panel_accents(body, boxes, region, fixed_lines, palette):
    """Only mark repeated, light cards with a distinct heading and a clear gutter."""
    from .premium_groups import measured_panels
    from utils.color_contrast import contrast_ratio

    projected, groups = measured_panels(body, boxes, region, fixed_lines)
    if not 2 <= len(groups) <= 8:
        return ""
    colors = palette if isinstance(palette, dict) else {k: getattr(palette, k) for k in layers._ROLES}
    fills = [body[projected[g[0]]["node_index"]].get("fill") for g in groups]
    role = next((k for k in ("accent", "blue", "navy")
                 if all(contrast_ratio(colors[k], fill) >= 3 for fill in fills)), None)
    if not role:
        return ""
    paths = []
    for plate, *children in groups:
        card = projected[plate]
        node = body[card["node_index"]]
        if min(bytes.fromhex(node.get("fill")[1:])) < 220:
            return ""
        texts = sorted((projected[i] for i in children), key=lambda b: b["y"])
        heading = texts[0]
        if (len(texts) < 2 or heading["anchor"] != "start"
                or heading["font"] < 1.1 * max(b["font"] for b in texts[1:])):
            return ""
        gap = heading["x"] - card["x"]
        if gap < 14 or heading["h"] < 10 or heading["y"] < card["y"] + 6:
            return ""
        x = 1000 * (gap - 8) / card["w"]
        start = 1000 * (heading["y"] + 2 - card["y"]) / card["h"]
        end = start + 1000 * min(heading["h"] - 4, 30) / card["h"]
        spec = {"path": [["M", x, start], ["L", x, end]], "width": 3, "stroke": role}
        try:
            paths.append(panel_vector(spec, rect=[card[k] for k in ("x", "y", "w", "h")],
                                      obstacles=texts, palette=palette))
        except ValueError:
            return ""
    return '<g id="body-premium-panel-accents-v1">' + "".join(paths) + "</g>"
