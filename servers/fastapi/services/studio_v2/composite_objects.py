"""Editable object painters for the Studio composite SVG pipeline."""
from __future__ import annotations

import base64
import json
import math
import re
from dataclasses import dataclass
from xml.sax.saxutils import quoteattr

from .composition import Grid, LayoutError
from .design import _Canvas, _width


@dataclass(frozen=True)
class Palette:
    navy: str = "#0B305F"
    blue: str = "#00558A"
    ink: str = "#102C4D"
    tint: str = "#E6F1FA"
    stripe: str = "#F2F6FA"
    accent: str = "#FF9C18"
    highlight: str = "#FFF0D9"
    strong: str = "#984700"

    def __post_init__(self):
        if not all(re.fullmatch(r"#[0-9a-fA-F]{6}", v) for v in vars(self).values()):
            raise LayoutError("Colors must be six-digit RGB values")


def _color(value, palette):
    if not value or value == "#FFFFFF":
        return "#FFFFFF"
    r, g, b = bytes.fromhex(value.lstrip("#"))
    if r > b + 10:
        return palette.highlight if g >= 170 else palette.strong
    if max(r, g, b) < 155:
        return palette.navy
    if r < 105:
        return palette.blue
    return palette.tint if r < 241 else palette.stripe


def _picture(c, source, bounds):
    if source["mime"] not in {"image/png", "image/jpeg", "image/gif", "image/webp"}:
        raise LayoutError("Unsupported picture type")
    x, y, w, h = map(round, bounds)
    if min(x, y) < 0 or min(w, h) <= 0 or x + w > c.width or y + h > c.height:
        raise LayoutError("Picture outside the visible canvas")
    data = base64.b64encode(source["blob"]).decode("ascii")
    c.parts.append(f'<image x="{x}" y="{y}" width="{w}" height="{h}" '
                   f'preserveAspectRatio="xMidYMid meet" href="data:{source["mime"]};base64,{data}"/>')


def _plain(value):
    # PowerPoint's soft break may put an inline middle dot at the start of
    # a run. Keep it with the preceding word so it cannot become a list bullet.
    value = re.sub(r"(?<=\S)\v·(?=\S)", "·\v", value)
    return value.replace("\v", "\n").replace("\t", "    ").strip()


def _begin(c, kind, index, payload):
    declaration = quoteattr(json.dumps(payload, ensure_ascii=False, allow_nan=False,
                                       separators=(",", ":")))
    c.parts.append(f'<g id="native-{kind}-{index}" data-native-{kind}={declaration}>')


def _highlight(rows):
    # Select a total only when multiple rows prove the sum relationship.
    for i in range(1, len(rows[0]) - 2):
        totals = []
        for row in rows[1:]:
            try:
                values = [float(v.replace(",", "")) if v not in {"", "-"} else 0
                          for v in row[i:]]
            except ValueError:
                break
            if values[0] > 0:
                totals.append(math.isclose(values[0], sum(values[1:])))
        else:
            if len(totals) >= 2 and all(totals):
                return i
    # A short repeated number + unit column is suitable for a body-only accent.
    for col in range(1, len(rows[0])):
        units = [re.fullmatch(r"[0-9]+\s*([^\d\s.,%]+)", row[col]) for row in rows[1:]]
        labels = [m[1] for m in units if m]
        if len(labels) > len(units) * .6 and len(set(labels)) == 1:
            return col
    return None


def _column_layout(g: Grid, rows, row_height, highlight):
    # Reserve enough width for every unbroken cell, then distribute slack by
    # original column width. A narrow cell never unilaterally shrinks the row.
    start = min(16, math.floor(row_height / 1.33 + 1e-7))
    for size in range(start, 9, -1):
        needs = [max(_width(s, size, i == 0 or j in (0, highlight))
                     for i, s in enumerate(col)) + 10
                 for j, col in enumerate(zip(*rows))]
        slack = g.w - sum(needs)
        if slack >= 0:
            return size, [n + slack * w / sum(g.widths) for n, w in zip(needs, g.widths)]
    raise LayoutError("Insufficient space for readable table cells")


def paint_table(c: _Canvas, palette: Palette, grid: Grid, index: int, y: float, height: float):
    # A source label may wrap across a vertically merged span. Our output
    # anchors it in one row, so measure its actual single-line projection.
    rows = tuple(tuple(re.sub(r"[\r\n\v\t]+", " ", v) for v in row) for row in grid.rows)
    row_h = height / len(rows)
    emphasis = _highlight(rows)
    px, widths = _column_layout(grid, rows, row_h, emphasis)
    _begin(c, "table", index, {"rows": rows, "headerRows": 1})
    for i, row in enumerate(rows):
        left = grid.x
        for j, (value, width) in enumerate(zip(row, widths)):
            active = i > 0 and j == emphasis and bool(re.search(r"\d", value))
            fill = palette.navy if not i else (
                palette.highlight if active else palette.tint if j == 0
                else "#FFFFFF" if i % 2 else palette.stripe
            )
            color = "#FFFFFF" if not i else palette.strong if active else palette.ink
            top = y + i * row_h
            c.rect(left, top, width, row_h, fill)
            if value:
                anchor = "middle"
                if i and width > grid.w * .24 and len(row) >= 4:
                    anchor = "start"
                elif i and re.fullmatch(r"[+-]?\d[\d,.]+%?", value) and len(value) >= 5:
                    anchor = "end"
                c.text(value, left + 4, top, width - 8, row_h, px, color,
                       not i or j == 0 or active, anchor, minimum=px)
            left += width
    c.parts.append("</g>")


def paint_ring(c, palette, item, index, bounds):
    x, y, w, h = bounds
    labels, values = item["labels"], item["values"]
    if item["chart_type"] not in {"doughnut", "donut"}:
        raise LayoutError("Unsupported composite chart type")
    if not labels or len(labels) != len(values) or any(not math.isfinite(v) or v <= 0 for v in values):
        raise LayoutError("A ring needs positive finite values and matching categories")
    colors = [palette.navy, "#2485B4", "#2865AB", "#A5CBE4", palette.strong, "#00786E"]
    if len(labels) > len(colors) or not item["title"]:
        raise LayoutError("Unsupported ring category count or missing series title")
    # Keep values outside the chart bounds: PowerPoint would otherwise
    # reposition labels inside small slices and collide with the legend.
    total = sum(values)
    data = dict(chartType="donut", categories=labels, title=item["title"],
                categoryOrder="clockwise", markers=False,
                valueLabels={"shown": False, "position": None},
                series=[dict(name=item["title"], values=values, pointColors=colors[:len(values)])])
    gap, heading = 8, 25
    diameter = min(w * .52, h - heading - 45)
    if diameter < 60:
        raise LayoutError("Ring plot too small")
    radius = diameter / 2
    cx, cy = x + radius, y + heading + radius
    _begin(c, "chart", index, data)
    c.text(item["title"], x, y, w, heading, 16, palette.ink, True, "middle", minimum=11)
    angle = -math.pi / 2
    for j, (label, value) in enumerate(zip(labels, values)):
        end = angle + math.tau * value / total
        samples = [angle + (end - angle) * k / 60 for k in range(61)]
        points = [(cx + r * math.cos(t), cy + r * math.sin(t))
                  for r, angles in ((radius, samples), (radius * .59, reversed(samples)))
                  for t in angles]
        path = "M " + " L ".join(f"{a:.4f} {b:.4f}" for a, b in points) + " Z"
        c.parts.append(f'<path d="{path}" fill="{colors[j]}"/>')
        line = diameter / len(values)
        top = y + heading + j * line
        c.rect(x + diameter + gap, top + line / 2 - 5, 10, 10, colors[j])
        c.text(label, x + diameter + gap + 16, top, w - diameter - gap - 16, line,
               14, palette.ink, False, minimum=10)
        angle = end
    c.parts.append("</g>")
    for j, (label, value) in enumerate(zip(labels, values)):
        span = w / len(values)
        left = x + span * j
        c.rect(left, y + h - 44, span - 2, 3, colors[j])
        c.text(label, left, y + h - 41, span - 2, 20, 14, palette.ink, True, "middle", minimum=14)
        c.text(f"{value / total:.1%}", left, y + h - 21, span - 2, 21,
               15, palette.ink, False, "middle", minimum=14)
