"""Read compatible master and layout scrims, in their original paint order."""
from __future__ import annotations

import re

from PIL import Image


def _rgba(node):
    rgb = node.findall("{*}srgbClr")
    if len(rgb) != 1 or not re.fullmatch(r"[0-9a-fA-F]{6}", rgb[0].get("val", "")):
        return None
    opacity = rgb[0].find("{*}alpha")
    if len(rgb[0]) != int(opacity is not None):
        return None
    a = float(opacity.get("val", "100000")) / 100000 if opacity is not None else 1
    if not 0 <= a <= 1:
        raise ValueError("Invalid fill transparency")
    return [*bytes.fromhex(rgb[0].get("val")), round(255*a)]


def rectangle_fill(shape):
    """Only flat, axis-aligned rectangles are composited onto picture backdrops."""
    node = shape.element
    if (node.xpath("./p:spPr/a:prstGeom/@prst") != ["rect"] or shape.rotation
            or node.xpath("./p:nvSpPr/p:nvPr/p:ph | ./p:txBody//a:t[text()]")):
        return None
    solid = node.xpath("./p:spPr/a:solidFill")
    if solid:
        color = _rgba(solid[0])
        return {"stops": [(0, color)], "angle": 0} if color else None
    angles = node.xpath("./p:spPr/a:gradFill/a:lin/@ang")
    if not angles or int(angles[0]) % 5400000:
        return None
    stops = []
    for stop in node.xpath("./p:spPr/a:gradFill/a:gsLst/a:gs"):
        color = _rgba(stop)
        pos = int(stop.get("pos", "-1"))/100000
        if color is None or not 0 <= pos <= 1:
            return None
        stops.append((pos, color))
    if len(stops) >= 2:
        return {"stops": sorted(stops, key=lambda t: t[0]), "angle": int(angles[0])//60000 % 360}
    return None


def _color_at(stops, position):
    a, start = stops[0]
    if position <= a:
        return tuple(start)
    for b, end in stops[1:]:
        if a < position <= b:
            return tuple(round(u + (v-u)*(position-a)/(b-a)) for u, v in zip(start, end))
        a, start = b, end
    return tuple(start)


def apply_fills(image, bounds, fills):
    """Blend just the picture and its decorative masks. Text remains editable."""
    x, y, w, h = bounds
    sx, sy = image.width/w, image.height/h
    for fill in fills:
        ox, oy = (fill["x"]-x)*sx, (fill["y"]-y)*sy
        fw, fh = fill["w"]*sx, fill["h"]*sy
        left, top = max(0, round(ox)), max(0, round(oy))
        right, bottom = min(image.width, round(ox+fw)), min(image.height, round(oy+fh))
        if left >= right or top >= bottom:
            continue
        vertical = fill["angle"] in (90, 270)
        size, start, origin, span = ((bottom-top, top, oy, fh) if vertical else (right-left, left, ox, fw))
        band = Image.new("RGBA", (1, size) if vertical else (size, 1))
        colors = []
        for i in range(size):
            t = (start+i+0.5-origin)/span
            colors.append(_color_at(fill["stops"], 1-t if fill["angle"] in (180, 270) else t))
        band.putdata(colors)
        overlay = band.resize((right-left, bottom-top), Image.Resampling.NEAREST)
        image.alpha_composite(overlay, dest=(left, top))
