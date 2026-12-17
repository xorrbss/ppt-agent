"""Offline SVG triage. Coordinates are viewBox units. Never emit input strings."""
import argparse
import json
import math
import re
import unicodedata
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from statistics import quantiles


def number(value):
    n = float(str(value).strip().removesuffix("px"))
    if not math.isfinite(n):
        raise ValueError
    return n


def numbers(value):
    return [number(v) for v in re.split(r"[\s,]+", value.strip()) if v]


def transform(parent, raw):
    sx, sy, tx, ty = parent
    while raw.strip():
        match = re.match(r"[\s,]*(translate|scale|matrix)\(([^()]*)\)", raw)
        if not match:
            raise ValueError
        op, args = match.groups()
        values = numbers(args)
        if op == "matrix":
            a, b, c, d, x, y = values
            if b or c:
                raise ValueError
        elif op == "translate":
            x, y = values + ([0] if len(values) == 1 else [])
            a = d = 1
        else:
            a, d = values * 2 if len(values) == 1 else values
            x = y = 0
        if min(a, d) <= 0:
            raise ValueError
        tx, ty = tx + sx*x, ty + sy*y
        sx, sy = sx*a, sy*d
        raw = raw[match.end():]
    return sx, sy, tx, ty


@dataclass(frozen=True)
class Box:
    x: float
    y: float
    w: float
    h: float

    def overlap(self, other):
        return (min(self.x+self.w, other.x+other.w) - max(self.x, other.x),
                min(self.y+self.h, other.y+other.h) - max(self.y, other.y))

    def inside(self, other):
        w, h = self.overlap(other)
        return w >= self.w*.9 and h >= self.h*.9

    def mapped(self, matrix):
        sx, sy, tx, ty = matrix
        return Box(self.x*sx+tx, self.y*sy+ty, self.w*sx, self.h*sy)


def tag(node):
    return node.tag.split("}")[-1]


def style(node, parent):
    attrs = {k: parent[k] for k in ("font-size", "text-anchor", "fill", "stroke",
                                    "visibility", "fill-opacity", "stroke-opacity")
             if k in parent}
    attrs.update(node.attrib)
    for rule in node.get("style", "").split(";"):
        key, _, value = rule.partition(":")
        if key.strip():
            attrs[key.strip()] = value.strip()
    return attrs


def visible(attrs):
    return (attrs.get("display") != "none" and attrs.get("visibility") not in ("hidden", "collapse")
            and number(attrs.get("opacity", 1)) > 0)


def advance(text):
    return sum(0 if unicodedata.combining(c) else
               .3 if c.isspace() or c in "ilI.,:!|" else
               1 if unicodedata.east_asian_width(c) in ("W", "F") else
               .8 if c in "MWmw" else .52 for c in text)


def lines(node, attrs, matrix):
    # Collect inline spans before anchoring each separately positioned chunk.
    x = y = width = size = letters = characters = 0
    anchor = "start"

    def chunk():
        left = x - width * {"middle": .5, "end": 1}.get(anchor, 0)
        return Box(left, y-.76*size, width, .92*size).mapped(matrix), letters, characters

    def walk(element, a):
        nonlocal x, y, width, size, letters, characters, anchor
        if not visible(a):
            return
        if "x" in a or "y" in a or "dy" in a or "dx" in a:
            if width:
                yield chunk()
            x = number(a.get("x", x+width)) + number(a.get("dx", 0))
            y = number(a.get("y", y)) + number(a.get("dy", 0))
            width = size = letters = characters = 0
        if not width:
            anchor = a.get("text-anchor", "start")
        font = number(a.get("font-size", 16))

        def append(value):
            nonlocal width, size, letters, characters
            if value and value.strip() and font > 0:
                width += advance(re.sub(r"\s+", " ", value)) * font
                size = max(size, font)
                letters += sum(c.isalpha() for c in value)
                characters += sum(not c.isspace() for c in value)

        append(element.text)
        for child in element:
            if tag(child) != "tspan" or child.get("transform"):
                raise ValueError
            yield from walk(child, style(child, a))
            append(child.tail)

    yield from walk(node, attrs)
    if width:
        yield chunk()


def shape(kind, a):
    def n(key):
        return number(a.get(key, 0))

    if kind in ("rect", "image"):
        return Box(n("x"), n("y"), n("width"), n("height"))
    if kind in ("circle", "ellipse"):
        w, h = (n("r"),)*2 if kind == "circle" else (n("rx"), n("ry"))
        return Box(n("cx")-w, n("cy")-h, 2*w, 2*h)
    if kind == "line":
        xs, ys = [n("x1"), n("x2")], [n("y1"), n("y2")]
    else:
        points = numbers(a["points"])
        xs, ys = points[::2], points[1::2]
    return Box(min(xs), min(ys), max(xs)-min(xs), max(ys)-min(ys))


def bars(rects, tolerance):
    # Require three disjoint, similarly thick bars with a common baseline
    # and varying lengths. Check both orientations.
    for horizontal in (False, True):
        groups = {}
        for r in rects:
            x, y, w, h = (r.y, r.x, r.h, r.w) if horizontal else (r.x, r.y, r.w, r.h)
            if w <= tolerance or h <= tolerance:
                continue
            for base in (y, y+h):
                key = (round(base/tolerance), round(w/tolerance))
                groups.setdefault(key, []).append((x, w, h))
        for group in groups.values():
            end, heights = -math.inf, []
            for x, w, h in sorted(group):
                if x >= end:
                    heights.append(h)
                    end = x+w
            if len(heights) >= 3 and max(heights) > 1.2*min(heights):
                return True
    return False


def audit(root):
    if tag(root) != "svg":
        raise ValueError
    canvas = (Box(*numbers(root.get("viewBox"))) if "viewBox" in root.attrib
              else Box(0, 0, number(root.get("width")), number(root.get("height"))))
    if min(canvas.w, canvas.h) <= 0 or not math.isfinite(canvas.w*canvas.h):
        raise ValueError
    shapes, runs, warnings = [], [], Counter()
    unit = canvas.h / 1000

    def visit(node, parent, matrix, chart=False):
        kind = tag(node)
        if kind in ("defs", "metadata", "title", "desc", "symbol", "clipPath", "mask"):
            return
        a = style(node, parent)
        try:
            if not visible(a):
                return
            matrix = transform(matrix, a.get("transform", ""))
            chart = chart or any(k.startswith("data-chart") for k in a) or bool(
                re.search(r"\b(chart|plot)\b", a.get("class", ""), re.I))
            if node is root or kind in ("g", "a"):
                for child in node:
                    visit(child, a, matrix, chart)
            elif kind == "text" and a.get("fill") in ("none", "transparent") and a.get("stroke", "none") == "none":
                return
            elif kind == "text":
                runs.extend((box, count, chart, chars) for box, count, chars in lines(node, a, matrix))
            elif kind in ("rect", "image", "line", "circle", "ellipse", "polygon", "polyline"):
                if kind != "image" and all(
                    a.get(key, default) in ("none", "transparent") or number(a.get(key+"-opacity", 1)) <= 0
                    for key, default in (("fill", "black"), ("stroke", "none"))
                ):
                    return
                box = shape(kind, a).mapped(matrix)
                if min(box.w, box.h) >= 0 and max(box.w, box.h) > 0:
                    shapes.append((kind, box, chart))
            else:
                warnings["unsupported_elements"] += 1
        except (ValueError, KeyError, TypeError, OverflowError):
            warnings["unsupported_geometry"] += 1

    visit(root, {}, (1, 1, 0, 0))
    counts = dict(empty_panels=0, chart_panels=0, overflow=0, text_overlaps=0, small_body=0)
    examples = {}

    def flag(key, box):
        counts[key] += 1
        examples.setdefault(key, [round(v, 2) for v in (box.x, box.y, box.w, box.h)])

    for kind, panel, marked in shapes:
        if (kind != "rect" or panel.w < .15*canvas.w or panel.h < .15*canvas.h
                or not .04 <= panel.w*panel.h/(canvas.w*canvas.h) <= .85):
            continue
        contents = [(k, b, c) for k, b, c in shapes if b != panel and b.inside(panel)]
        labels = [(b, c) for b, _, c, _ in runs if b.inside(panel)]
        if (marked or any(c for _, _, c in contents) or any(c for _, c in labels)
                or bars([b for k, b, _ in contents if k == "rect"], 2*unit)):
            counts["chart_panels"] += 1
        elif not labels and not any(
            b.w*b.h > .015*panel.w*panel.h or k == "image" for k, b, _ in contents
        ) and len(contents) < 3:
            if warnings:
                warnings["uncertain_panels"] += 1
            else:
                flag("empty_panels", panel)

    def overflow(box, tolerance):
        w, h = box.overlap(canvas)
        if box.w-w > tolerance or box.h-h > tolerance:
            flag("overflow", box)

    for kind, box, _ in shapes:
        if kind == "image" or not canvas.inside(box):
            overflow(box, 3*unit)
    active = []
    for box, count, chart, chars in sorted(runs, key=lambda run: run[0].y):
        if not chart and .1 < (box.y-canvas.y)/canvas.h < .91:
            counts["body_characters"] = counts.get("body_characters", 0) + chars
        overflow(box, max(2*unit, .35*box.h))
        if (not chart and count >= 6 and box.h/.92 < 14*unit
                and .1 < (box.y-canvas.y)/canvas.h < .91):
            flag("small_body", box)
        active = [b for b in active if b.y+b.h > box.y]
        for other in active:
            w, h = box.overlap(other)
            if h > .35*min(box.h, other.h) and w > .55*min(box.h, other.h):
                flag("text_overlaps", box)
        active.append(box)
    counts.setdefault("body_characters", 0)
    return dict(lines=len(runs), **counts, first_xywh=examples, skipped=warnings)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="+", type=Path)
    results = []
    for index, path in enumerate(parser.parse_args().files, 1):
        try:
            data = path.read_text(encoding="utf-8-sig")
            if "<!DOCTYPE" in data:
                raise ValueError
            result = audit(ET.fromstring(data))
            json.dumps(result, allow_nan=False)
        except (OSError, ET.ParseError, ValueError, TypeError, OverflowError, RecursionError, LookupError):
            result = {"error": "unreadable_or_invalid_svg"}
        results.append({"page": index, **result})
    # Review unusually dense pages within one deck without rejecting valid tables.
    sizes = [r["body_characters"] for r in results if r.get("body_characters")]
    if len(sizes) >= 4:
        q1, _, q3 = quantiles(sizes, n=4, method="inclusive")
        for result in results:
            if "body_characters" in result:
                result["dense_body_review"] = result["body_characters"] > q3 + 1.5 * (q3 - q1)
    print(json.dumps({
        "pages": results,
        "limitations": [
            "Estimated glyph widths and baselines; no font shaping, CSS sheets, clipping or stroke extents.",
            "Unitless coordinates or px; positive axis-aligned transforms only. Unsupported geometry suppresses empty-panel calls.",
            "Canvas overflow only. Empty rectangles and chart markers or aligned bars are heuristics.",
            "Body proxy: six letters in central band below 1.4% of canvas height. Review visually.",
            "Run one deck per batch. Density flags non-chart body character counts above Q3 + 1.5 IQR with at least four nonempty pages. Includes digits and punctuation.",
        ],
    }, separators=(",", ":"), allow_nan=False))
    return int(any("error" in result for result in results))


if __name__ == "__main__":
    raise SystemExit(main())
