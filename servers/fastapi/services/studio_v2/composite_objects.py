"""Editable object painters for the Studio composite SVG pipeline."""
from __future__ import annotations

import base64
import json
import math
import re
from dataclasses import dataclass
from xml.etree import ElementTree as ET
from xml.sax.saxutils import quoteattr

from .composition import Grid, LayoutError
from .design import _Canvas, _width, _wrap
from .table_layout import table_layout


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


_NUMBER = r"[+−-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?"
_QUANTITY = re.compile(rf"(?:[$€£₩¥]\s*)?{_NUMBER}(?:\s*[~–]\s*{_NUMBER})?(?:\s*\([^()]+\))?")
_CODE = re.compile(r"[A-Za-z][A-Za-z0-9]*[-_]\d+(?=\s|$)")
_INDEX = re.compile(r"(?:no\.?|#|index|pages?|p\.|쪽(?:수)?|페이지|순번|번호|연번)", re.I)


def _identifier_columns(rows):
    """Require a declared identifier or repeated structured codes in the same track."""
    identifiers = set()
    for col, header in enumerate(rows[0]):
        if re.search(r"(?<![a-z])(?:id|code)(?![a-z])|식별자|코드", header, re.I):
            identifiers.add(col)
            continue
        values = [row[col].strip() for row in rows[1:] if row[col].strip()]
        if len(values) >= 2 and all(_CODE.match(v) for v in values):
            identifiers.add(col)
    return identifiers


def _editorial_cell(cell, header, identifiers, palette, fill, width, table_width):
    """Use the source column's role, never the magnitude or digit count, as emphasis."""
    from utils.color_contrast import blend, readable_ink

    value = cell.text.strip()
    numeric = _QUANTITY.fullmatch(value)
    index = (cell.colspan == 1 and _INDEX.fullmatch(header.strip())
             and re.fullmatch(r"\d+(?:\s*[-–,]\s*\d+)*", value))
    link = re.match(r"(?:https?://|www\.|mailto:)", value, re.I)
    identifier = cell.col in identifiers and cell.colspan == 1
    emphasize = False
    if index or link:
        ink, anchor, emphasize = palette.blue, "middle" if index else "start", bool(index)
    elif identifier:
        fill = blend(palette.tint, fill, .45)
        ink, anchor = palette.blue, "start"
    elif cell.active:
        ink, anchor = palette.strong, "end"
    elif cell.col == 0 and not numeric:
        fill = blend(palette.navy, fill, .05)
        ink = palette.navy
        anchor = "middle" if cell.rowspan > 1 or width <= table_width * .24 else "start"
    else:
        ink = palette.ink
        anchor = "end" if numeric else "middle" if value in {"-", "–", "—"} else "start"
    return fill, readable_ink(fill, ink, dark=palette.navy), anchor, emphasize


def _cell_text(c, cell, x, y, w, h, px, color, anchor, *, emphasize=False):
    start = len(c.parts)
    limit = int(h / (1.32 * px))
    # A near-full first line and a short tail can wrap again when Office
    # substitutes glyph metrics. Balance soft wraps without adding lines,
    # changing the source, or moving the alignment anchor.
    advance = getattr(c, "advance", _width)
    wrap = getattr(c, "wrap", _wrap)
    bold = cell.bold
    if emphasize and "\n" not in cell.text and advance(cell.text, px, True) <= w:
        bold = True
    if limit >= 2 and "\n" not in cell.text and advance(cell.text, px, bold) > w:
        drawn = wrap(cell.text, px, bold, w, limit)
        if drawn:
            for factor in (.70, .80, .90):
                if wrap(cell.text, px, bold, w * factor, len(drawn)):
                    x += w * (1 - factor) * {"middle": .5, "start": 0, "end": 1}[anchor]
                    w *= factor
                    break
    c.text(cell.text, x, y, w, h, px, color, bold, anchor,
           lines=limit, minimum=px)
    if len(c.parts) <= start + 1:
        # SVG normally collapses adjacent spaces even when the source,
        # measurement and native declaration all retain them.
        if (getattr(c, "editorial", False) and cell.row and len(c.parts) == start + 1
                and re.search(r"\S {2,}\S", cell.text)):
            c.parts[start] = c.parts[start].replace("<text ", '<text xml:space="preserve" ', 1)
        return
    # Keep one editable text per cell. Explicit paragraphs stay in the
    # declaration, while measured wraps exist only in the SVG line positions.
    first = ET.fromstring(c.parts[start])
    for part in c.parts[start + 1:]:
        line = ET.fromstring(part)
        ET.SubElement(first, "tspan", x=line.get("x"), y=line.get("y")).text = line.text
    c.parts[start:] = [ET.tostring(first, encoding="unicode")]


def paint_table(c: _Canvas, palette: Palette, grid: Grid, index: int, y: float, height: float, *, style=None):
    rows = tuple(tuple(re.sub(r"\r\n?|\v", "\n", v).replace("\t", "    ") for v in row)
                 for row in grid.rows)
    style = style or {}
    cells, sizes, xs, ys, pad = table_layout(
        grid, rows, _highlight(rows), y, height,
        advance=getattr(c, "advance", _width), wrap=getattr(c, "wrap", _wrap))
    editorial = getattr(c, "editorial", False)
    identifiers = _identifier_columns(rows) if editorial else set()
    _begin(c, "table", index, {"rows": rows, "headerRows": 1})
    for cell in cells:
        i, j = cell.row, cell.col
        width = xs[j + cell.colspan] - xs[j]
        row_h = ys[i + cell.rowspan] - ys[i]
        fill = style.get("header", palette.navy) if not i else (
            palette.highlight if cell.active else style.get("stub", palette.tint) if j == 0
            else style.get("body", "#FFFFFF") if i % 2 else style.get("band", palette.stripe)
        )
        color = "#FFFFFF" if not i else palette.strong if cell.active else palette.ink
        anchor, emphasize = "middle", False
        if editorial and i:
            fill, color, anchor, emphasize = _editorial_cell(
                cell, rows[0][j], identifiers, palette, fill, width, grid.w)
            # Compact status columns mix counts, short labels and dash markers.
            # Give every row a single visual axis, clear of adjacent amounts.
            if (width <= grid.w * .085 and j not in identifiers and len(cell.text) <= 4
                    and not _QUANTITY.fullmatch(cell.text.strip())):
                anchor = "middle"
        elif cell.text:
            if i and re.fullmatch(r"[+-]?\d[\d,.]+%?", cell.text) and len(cell.text) >= 5:
                anchor = "end"
            elif i and width > grid.w * .24 and cell.rowspan == 1:
                anchor = "start"
        c.rect(xs[j], ys[i], width, row_h, fill)
        if cell.text:
            _cell_text(c, cell, xs[j] + pad, ys[i], width - 2 * pad, row_h,
                       sizes[i], color, anchor, emphasize=emphasize)
    c.parts.append("</g>")


def _paired_columns(c, title, labels, values, total, w, h):
    """Measure the entire right column before committing to a paired legend."""
    if not getattr(c, "paired_ratios", False) or len(labels) < 2:
        return None
    names = [" ".join(name.split()) for name in (title, *labels)]
    if any(not name for name in names) or len(set(names)) != len(names):
        return None
    ratios = [f"{value / total:.1%}" for value in values]
    # Never imply exact zero for a positive slice in a rounded callout.
    if "0.0%" in ratios or "100.0%" in ratios:
        return None
    label_width = 16 + math.ceil(max(c.advance(label, 14, False) for label in labels)) + 3
    ratio_width = math.ceil(max(c.advance(s, 15, True) for s in ratios)) + 5
    column = label_width + 9 + ratio_width
    # Inset both sides so neighbouring panels do not touch the ring or the numbers.
    diameter = min(w - column - 18 - 2 * 12, h - 42)
    if (diameter < max(96, len(labels) * 23)
            or c.advance(title, 16, True) + 4 > diameter):
        return None
    return ratios, label_width, ratio_width, diameter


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
    if not math.isfinite(total):
        raise LayoutError("Invalid ring total")
    data = dict(chartType="donut", categories=labels, title=item["title"],
                categoryOrder="clockwise", markers=False,
                valueLabels={"shown": False, "position": None},
                series=[dict(name=item["title"], values=values, pointColors=colors[:len(values)])])
    # Office reserves a title and a right legend. Measure the actual legend
    # instead of reserving half of every plot, even for short categories.
    paired = _paired_columns(c, item["title"], labels, values, total, w, h)
    if paired:
        ratios, legend, ratio_width, diameter = paired
        gap, heading, strip = 18, 36, min(28, max(0, h - diameter - 42))
        group_w = diameter + gap + legend + 9 + ratio_width
    else:
        gap, heading, strip = 24, 39, 36
        legend = 17 + max(_width(label, 14, False) for label in labels)
        diameter = min(w - legend - gap, h - heading - strip)
        if diameter < max(60, len(labels) * 1.32 * 14):
            raise LayoutError("Ring plot too small")
        group_w = diameter + gap + legend
    left = x + (w - group_w) / 2
    top = y + (h - strip - diameter - heading) / 2
    radius = diameter / 2
    cx, cy = left + radius, top + heading + radius
    pitch = min(26, diameter / len(labels))
    legend_left = left + diameter + gap
    if paired:
        pitch = min(32, diameter / len(labels))
        _begin(c, "chart", f"{index}-paired-ratios-v1", data)
        c.text(item["title"], left, top, diameter, heading - 8, 16, palette.ink, True, "middle", minimum=16)
    else:
        _begin(c, "chart", index, data)
        c.text(item["title"], x, top, w, heading - 12, 16, palette.ink, True, "middle", minimum=14)
    angle = -math.pi / 2
    for j, (label, value) in enumerate(zip(labels, values)):
        end = angle + math.tau * value / total
        samples = [angle + (end - angle) * k / 60 for k in range(61)]
        # Match the native default when the exporter has no proved hole ratio.
        points = [(cx + r * math.cos(t), cy + r * math.sin(t))
                  for r, angles in ((radius, samples), (radius * .75, reversed(samples)))
                  for t in angles]
        path = "M " + " L ".join(f"{a:.4f} {b:.4f}" for a, b in points) + " Z"
        c.parts.append(f'<path d="{path}" fill="{colors[j]}"/>')
        row_y = cy + (j - len(labels) / 2) * pitch
        c.rect(legend_left, row_y + pitch / 2 - 5, 10, 10, colors[j])
        c.text(label, legend_left + 16, row_y, legend - 16, pitch,
               14, palette.ink, False, minimum=14)
        angle = end
    c.parts.append("</g>")
    if paired:
        for j, ratio in enumerate(ratios):
            row_y = cy + (j - len(labels) / 2) * pitch
            c.text(ratio, legend_left + legend + 9, row_y, ratio_width, pitch,
                   15, palette.ink, True, "end", minimum=15)
        return
    for j, value in enumerate(values):
        span = w / len(values)
        left = x + span * j
        c.rect(left, y + h - strip + 3, span - 2, 3, colors[j])
        c.text(f"{value / total:.1%}", left, y + h - strip + 6, span - 2, strip - 6,
               15, palette.ink, True, "middle", minimum=14)
