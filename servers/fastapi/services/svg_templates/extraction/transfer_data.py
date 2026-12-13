"""Editable chart and table layouts inside a transfer painter's safe body."""

import colorsys
import math
import re
import unicodedata
from fractions import Fraction
from itertools import accumulate
from xml.etree.ElementTree import SubElement


def _require(condition, field):
    if not condition:
        raise ValueError(f"Invalid or overfull transfer data: {field}")


def _number(value, field):
    try:
        valid = type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        valid = False
    _require(valid, field)
    return value


def _array(value, minimum, maximum, field):
    _require(isinstance(value, list) and minimum <= len(value) <= maximum, field)
    return value


def _plain(value, field):
    _require(isinstance(value, str) and 0 < len(value) <= 1024 and value.strip(), field)
    _require(not re.search(r"<\s*(?:[/!?]|[^\W\d])", value), field)
    _require(not re.search(r"[\x00-\x09\x0b-\x1f\x7f-\x9f\ud800-\udfff\ufffe\uffff]", value), field)
    return value


def _width(value):
    # Estimate space for layout only. The painter fits and escapes the original string.
    return sum(1 if unicodedata.east_asian_width(c) in "WF" else 0.58 for c in value)


def _lines(value, width, size):
    return sum(max(1, math.ceil(_width(part) * size / width)) for part in value.split("\n"))


def _spread(minima, available, field):
    extra = (available - sum(minima)) / len(minima)
    _require(extra >= 0, field)
    return [minimum + extra for minimum in minima]


def draw_data(painter, page) -> None:
    """Validate a complete body before emitting its vector marks and text bindings."""
    _require(isinstance(page, dict) and page.get("type") in ("chart", "table"), "type")
    box = painter.box
    _require(isinstance(box, (list, tuple)) and len(box) == 4, "box")
    x, y, w, h = (_number(v, "box") for v in box)
    _require(x >= 0 and y >= 0 and w > 0 and h > 0, "box")
    _require(x + w <= 1e7 and y + h <= 1e7 and 1 <= w / h <= 4, "box")
    scale = min(w / 1160, h / 560)
    _require(scale >= 0.6, "box")
    colors = painter.colors
    _require(isinstance(colors, dict), "colors")
    for key in ("ink", "section", "accent", "soft", "muted", "paper", "line", "text"):
        color = colors.get(key)
        _require(isinstance(color, str) and re.fullmatch(r"#[a-fA-F0-9]{6}", color), key)

    if page["type"] == "chart":
        _chart(painter, page, x, y, w, h, scale, colors)
    else:
        _table(painter, page, x, y, w, h, scale, colors)


def _chart(p, page, x, y, w, h, s, c):
    visual = page.get("visual", "bar")
    _require("merges" not in page and visual in (
        "bar", "line", "area", "waterfall", "diverging", "dumbbell", "bullet", "donut"
    ), "visual")
    unit = _plain(page.get("unit"), "unit")
    series = _array(page.get("series"), 1, 16, "series")
    notes = _array(page.get("notes"), 1, 5, "notes")
    side = min(w * 0.35, 416 * s)
    plot = w - side - 32 * s
    _require(_lines(unit, plot - 40 * s, 18 * s) == 1, "unit")

    labels, values = [], []
    for i, item in enumerate(series):
        key = f"series.{i}"
        _require(isinstance(item, dict) and set(item) == {"label", "value"}, key)
        labels.append(_plain(item["label"], f"{key}.label"))
        values.append(_number(item["value"], f"{key}.value"))

    pad = 26 * s
    inner = side - 2 * pad
    note_data, minima = [], []
    for i, item in enumerate(notes):
        key = f"notes.{i}"
        _require(isinstance(item, dict), key)
        title = _plain(item.get("title"), f"{key}.title")
        body = _plain(item.get("body"), f"{key}.body")
        title_h = _lines(title, inner, 22 * s) * 32 * s
        body_h = _lines(body, inner, 19 * s) * 28 * s
        note_data.append((title, body, title_h, body_h))
        minima.append(title_h + body_h + 64 * s)
    heights = _spread(minima, h, "notes")

    if visual in ("dumbbell", "bullet"):
        _paired(p, visual, labels, values, x, y, plot, h, s, c)
    elif visual == "donut":
        _donut(p, labels, values, x, y, plot, h, s, c)
    else:
        _cartesian(p, visual, labels, values, x, y, plot, h, s, c)

    p.rect(x, y + 15 * s, 26 * s, 4 * s, c["accent"])
    p.text("unit", unit, [x + 38 * s, y, plot - 38 * s, 34 * s], 19 * s,
           color=c["section"], weight=600)
    nx = x + w - side
    p.rect(nx, y, side, h, c["soft"], radius=14 * s)
    for i, ((title, body, title_h, body_h), height) in enumerate(zip(note_data, heights)):
        if i:
            p.line(nx + pad, y, nx + side - pad, y, c["line"], sw=1.5 * s)
        start = y + (height - title_h - body_h - 30 * s) / 2
        p.rect(nx + pad, start, 34 * s, 4 * s, c["accent"])
        p.text(f"notes.{i}.title", title, [nx + pad, start + 18 * s, inner, title_h],
               24 * s, color=c["ink"], weight=700)
        p.text(f"notes.{i}.body", body, [nx + pad, start + title_h + 30 * s, inner, body_h],
               20 * s, color=c["text"])
        y += height


def _ratios(values):
    # Normalize before subtracting extrema so opposite signs cannot overflow.
    peak = max(map(abs, values))
    return [v / peak if peak else 0 for v in values]


def _cartesian(p, visual, labels, values, x, y, plot, h, s, c):
    trend = visual in ("line", "area")
    waterfall = visual == "waterfall"
    slot = plot / len(values)
    _require(slot >= 66 * s and (not trend or len(values) >= 2), "series")
    label_lines = max(_lines(label, slot - 8 * s, 18 * s) for label in labels)
    _require(label_lines <= 3, "series.label")
    _require(all(_width(str(v)) * 17 * s <= slot - 6 * s for v in values), "series.value")

    # Every waterfall entry is a signed delta, including the last. Sum decimals
    # exactly before converting to screen coordinates to retain cancellation.
    if waterfall:
        totals = list(accumulate(Fraction(str(v)) for v in values))
        ratios = [float(r) for r in _ratios(totals)]
    else:
        ratios = _ratios(values)
    low, high = min(0, min(ratios)), max(0, max(ratios))
    label_h = label_lines * 28 * s
    label_y = y + h - label_h
    top = y + (108 if trend or waterfall else 96) * s
    bottom = label_y - (62 if low < 0 and not trend and not waterfall else 18) * s
    _require(bottom > top, "plot")
    factor = (bottom - top) / (high - low or 1)
    zero = top + high * factor if high or low else bottom
    tips = [zero - ratio * factor for ratio in ratios]
    bases = [zero, *tips[:-1]] if waterfall else [zero] * len(values)
    _require(all(v == 0 or abs(t - b) >= 0.0001
                 for v, t, b in zip(values, tips, bases)), "series range")
    centers = [x + (i + 0.5) * slot for i in range(len(values))]
    for step in range(5):
        gy = top + (bottom - top) * step / 4
        if abs(gy - zero) > 12 * s:
            p.line(x + s, gy, x + plot - s, gy, c["line"], sw=s)

    if trend:
        if visual == "area":
            # Close at zero using the even-odd rule across sign changes.
            points = [(centers[0], zero), *zip(centers, tips), (centers[-1], zero)]
            SubElement(p.layer, "polygon", points=" ".join(f"{a:.4f},{b:.4f}" for a, b in points),
                       fill=c["soft"], **{"fill-rule": "evenodd"})
        for i in range(1, len(values)):
            p.line(centers[i-1], tips[i-1], centers[i], tips[i], c["section"], sw=4 * s)
        for cx, tip in zip(centers, tips):
            p.circle(cx, tip, 7 * s, c["accent"])
    else:
        bar_w = min(82 * s, slot * 0.55)
        peak = max(map(abs, values))
        for i, (value, cx, tip, base) in enumerate(zip(values, centers, tips, bases)):
            highlight = value < 0 if waterfall or visual == "diverging" else abs(value) == peak
            if waterfall and i:
                p.line(centers[i-1] + bar_w / 2, base, cx - bar_w / 2, base, c["muted"], sw=2 * s)
            if value:
                p.rect(cx - bar_w / 2, min(tip, base), bar_w, abs(tip - base),
                       c["accent"] if highlight else c["section"])
    p.line(x + s, zero, x + plot - s, zero, c["muted"], sw=1.6 * s)
    for i, (value, label, tip) in enumerate(zip(values, labels, tips)):
        left = x + i * slot
        value_y = y + 46 * s if trend or waterfall else tip + (4 if value < 0 else -40) * s
        p.text(f"series.{i}.value", str(value), [left + 3 * s, value_y, slot - 6 * s, 36 * s],
               24 * s, color=c["ink"], weight=700, align="center")
        p.text(f"series.{i}.label", label, [left + 4 * s, label_y, slot - 8 * s, label_h],
               19 * s, color=c["text"], weight=500, align="center")


def _paired(p, visual, labels, values, x, y, plot, h, s, c):
    """Adjacent pairs are baseline/pilot or actual/target, read left to right."""
    _require(len(values) % 2 == 0, "series pairs")
    top = y + 54 * s
    row = (y + h - top) / (len(values) // 2)
    gutter = plot * 0.24
    left, right = x + gutter + 18 * s, x + plot - gutter - 18 * s
    _require(all(_lines(v, gutter, 17 * s) * 22 * s + 30 * s <= row for v in labels),
             "series.label")
    _require(all(_width(str(v)) * 18 * s <= gutter for v in values), "series.value")
    ratios = _ratios(values)
    low, high = min(0, min(ratios)), max(0, max(ratios))
    factor = (right - left) / (high - low or 1)
    zero = left - low * factor
    tips = [zero + r * factor for r in ratios]
    _require(all(v == 0 or abs(t - zero) >= 0.0001 for v, t in zip(values, tips)), "series range")
    _require(all(values[i] == values[i+1] or abs(tips[i] - tips[i+1]) >= 0.0001
                 for i in range(0, len(values), 2)), "pair range")

    for i in range(0, len(values), 2):
        cy = top + (i // 2 + 0.5) * row
        a, b = tips[i:i+2]
        if visual == "bullet":
            p.rect(left, cy - 12 * s, right - left, 24 * s, c["soft"])
            if a != zero:
                p.rect(min(a, zero), cy - 8 * s, abs(a - zero), 16 * s, c["section"])
            p.line(b, cy - 18 * s, b, cy + 18 * s, c["accent"], sw=5 * s)
        else:
            p.line(left, cy, right, cy, c["line"], sw=s)
            if a != b:
                p.line(a, cy, b, cy, c["muted"], sw=4 * s)
            p.circle(a, cy, 10 * s, c["section"])
            p.circle(b, cy, 6 * s, c["accent"])
        for j, tx, align in ((i, x, "left"), (i + 1, x + plot - gutter, "right")):
            color = c["section"] if j == i else c["accent"]
            label_h = _lines(labels[j], gutter, 17 * s) * 22 * s
            ty = cy - (label_h + 28 * s) / 2
            p.text(f"series.{j}.label", labels[j], [tx, ty, gutter, label_h],
                   17 * s, color=c["text"], align=align)
            p.text(f"series.{j}.value", str(values[j]), [tx, ty + label_h, gutter, 28 * s],
                   21 * s, color=color, weight=700, align=align)
    p.line(zero, top, zero, y + h - s, c["muted"], sw=1.6 * s)


def _donut(p, labels, values, x, y, plot, h, s, c):
    _require(2 <= len(values) <= 8 and min(values) >= 0 and sum(v > 0 for v in values) >= 2,
             "donut parts")
    top = y + 54 * s
    row = (y + h - top) / len(values)
    radius = min(plot * 0.235, (y + h - top) * 0.48)
    cx, cy = x + radius, (top + y + h) / 2
    tx = x + 2 * radius + 52 * s
    width = x + plot - tx
    _require(all(_lines(v, width, 17 * s) * 22 * s + 30 * s <= row for v in labels), "series.label")
    _require(all(_width(str(v)) * 18 * s <= width for v in values), "series.value")

    ratios = _ratios(values)
    total = math.fsum(ratios)
    angles = [math.tau * v / total for v in ratios]
    _require(all(v == 0 or angle * radius >= s for v, angle in zip(values, angles)), "donut range")
    # Rotate from the source accent to keep the legend and sectors one-to-one.
    color = c["accent"]
    hue, _, _ = colorsys.rgb_to_hsv(*(int(color[i:i+2], 16) / 255 for i in (1, 3, 5)))
    start = -math.pi / 2
    inner = radius * 0.6

    def point(r, angle):
        return f"{cx + r * math.cos(angle):.4f},{cy + r * math.sin(angle):.4f}"

    for i, angle in enumerate(angles):
        rgb = colorsys.hsv_to_rgb((hue + i / len(values)) % 1, 0.72, 0.75)
        fill = "#" + "".join(f"{round(channel * 255):02x}" for channel in rgb)
        if angle:
            end = start + angle
            large = int(angle > math.pi)
            path = (f"M{point(radius, start)} A{radius:.4f},{radius:.4f} 0 {large} 1 {point(radius, end)} "
                    f"L{point(inner, end)} A{inner:.4f},{inner:.4f} 0 {large} 0 {point(inner, start)} Z")
            SubElement(p.layer, "path", d=path, fill=fill)
            start = end
        center = top + (i + 0.5) * row
        p.circle(tx - 18 * s, center, 7 * s, fill)
        label_h = _lines(labels[i], width, 17 * s) * 22 * s
        ty = center - (label_h + 28 * s) / 2
        p.text(f"series.{i}.label", labels[i], [tx, ty, width, label_h], 17 * s, color=c["text"])
        p.text(f"series.{i}.value", str(values[i]), [tx, ty + label_h, width, 28 * s],
               21 * s, color=c["ink"], weight=700)


def _table_spans(merges, rows, count):
    spans = {}
    for index, merge in enumerate(_array(merges, 0, len(rows) * count // 2, "merges")):
        key = f"merges.{index}"
        _array(merge, 4, 4, key)
        _require(all(type(n) is int for n in merge), key)
        r, col, nr, nc = merge
        _require(0 <= r < r + nr <= len(rows) and 0 <= col < col + nc <= count
                 and nr * nc > 1, key)
        for i in range(r, r + nr):
            for j in range(col, col + nc):
                # Internal row zero belongs to the unmerged header.
                pos = (i + 1, j)
                _require(pos not in spans, key)
                if (i, j) == (r, col):
                    spans[pos] = (nr, nc)
                else:
                    _require(rows[i][j] == "", f"rows.{i}.{j}")
                    spans[pos] = None
    return spans


def _expand(sizes, start, length, needed):
    extra = max(0, needed - sum(sizes[start:start + length])) / length
    for i in range(start, start + length):
        sizes[i] += extra


def _table_sizes(cells, count, row_count, w, h, s, *, emphasis=False):
    # Fit single tracks first, then charge merged content only for the space
    # still missing across its whole span. Reduce padding and type for dense grids.
    profiles = ((20, 18), (18, 13), (16, 10), (14, 8))
    if emphasis:
        profiles = ((26, 16), (24, 15), (22, 14), *profiles)
    for size, padding in profiles:
        font, pad = size * s, padding * s
        floor = 3.2 * font + 2 * pad
        if count * floor > w:
            continue
        widths = [floor] * count
        for i, j, nr, nc, value in sorted(cells, key=lambda item: item[3]):
            desired = max(_width(line) for line in value.split("\n")) * (font + s)
            _expand(widths, j, nc, desired + 2 * pad)
        if sum(widths) > w:
            ratio = (w - floor * count) / (sum(widths) - floor * count)
            widths = [floor + (width - floor) * ratio for width in widths]
        else:
            widths = _spread(widths, w, "columns")
        heights = [font * 1.4 + pad / 2] * row_count
        for i, j, nr, nc, value in sorted(cells, key=lambda item: item[2]):
            width = sum(widths[j:j + nc]) - 2 * pad
            lines = _lines(value, width, font)
            _expand(heights, i, nr, lines * font * 1.4 + pad * (1.5 if i == 0 else 1))
        if sum(heights) <= h:
            return widths, _spread(heights, h, "rows"), pad, font
    raise ValueError("Invalid or overfull transfer data: rows")


def _table_geometry(page, x, y, w, h, s, *, emphasis=False):
    _require("visual" not in page, "visual")
    columns = _array(page.get("columns"), 2, 10, "columns")
    rows = _array(page.get("rows"), 1, 14, "rows")
    count = len(columns)
    for i, row in enumerate(rows):
        _array(row, count, count, f"rows.{i}")
    spans = _table_spans(page.get("merges", []), rows, count)
    cells = []
    numeric = [False] + [True] * (count - 1)
    for i, row in enumerate([columns, *rows]):
        for j, value in enumerate(row):
            span = spans.get((i, j), (1, 1))
            if span is None:
                continue
            key = f"columns.{j}" if i == 0 else f"rows.{i - 1}.{j}"
            _plain(value, key)
            cells.append((i, j, *span, value))
            if i and span[1] == 1 and not re.search(r"\d", value):
                numeric[j] = False

    widths, heights, pad, font = _table_sizes(cells, count, len(rows) + 1, w, h, s, emphasis=emphasis)
    xs = list(accumulate(widths, initial=x))
    ys = list(accumulate(heights, initial=y))
    return cells, numeric, xs, ys, pad, font


def _table(p, page, x, y, w, h, s, c, *, emphasis=False):
    cells, numeric, xs, ys, pad, font = _table_geometry(page, x, y, w, h, s, emphasis=emphasis)
    spans = page.get("merges")
    if not hasattr(p, "cells"):
        p.cells = {}
    for i, j, nr, nc, value in cells:
        left, top = xs[j], ys[i]
        width, height = xs[j + nc] - left, ys[i + nr] - top
        summary = emphasis and i == len(page["rows"])
        fill = c["ink"] if i == 0 else c["paper"] if i % 2 else c["soft"]
        if summary:
            fill = c["section"]
        p.rect(left, top, width, height, fill)
        if i == 1:
            p.rect(left, top, width, 3 * s, c["accent"])
        elif i:
            p.line(left, top + s / 2, left + width, top + s / 2, c["line"], sw=s)
        if spans and i and j:
            p.line(left + s / 2, top, left + s / 2, top + height, c["line"], sw=s)

        key = f"columns.{j}" if i == 0 else f"rows.{i - 1}.{j}"
        color = c["paper"] if i == 0 or summary else c["section"] if j == 0 else c["text"]
        inset = pad / 3
        p.text(key, value, [left + pad, top + inset, width - 2 * pad, height - 2 * inset],
               font + (2 * s if i == 0 else 0), color=color,
               weight=700 if i == 0 or j == 0 or summary else 400,
               align="right" if nc == 1 and numeric[j] else "left")
        slot = next(slot for slot, field in p.bindings.items() if field == key)
        p.cells[slot] = [left, top, width, height]
