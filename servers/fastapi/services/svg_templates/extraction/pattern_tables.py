"""Editable statement tables with a row-aligned comparison inside the measure column."""

from itertools import accumulate

from .design_variants import _contrast
from .table_rules import INELIGIBLE as _INELIGIBLE
from .table_rules import require_eligible as _require
from .table_rules import table_measures as _measures
from .transfer_data import _table_geometry, _width


def _layout(cells, xs, ys, pad, font, s, measures, totals, signed, *, boost_numbers=True, adaptive=False):
    """Reserve aligned numeric gutters before assigning spare width to the plot."""
    gap = min(pad, 13 * s)
    count = len(xs) - 1
    for boost in (1, 0):
        body = max(font, (24 if totals else 26) * s) if boost else font
        stub = max(body, (25 if totals else 30) * s) if boost else font
        heading = max(font + 2 * s, 24 * s) if boost else font + 2 * s
        widths = [3.2 * font + 2 * gap] * count
        gutter = 0
        sizes = {}
        for i, j, _, _, value in cells:
            size = heading if not i else stub if not j else body
            if boost_numbers and boost and i and j in measures:
                # Reserve space for larger figures before allocating bar width.
                size = max(size, (26 if totals else 28) * s)
            sizes[i, j] = size
            needed = _width(value) * size * 1.12 + 3 * s
            widths[j] = max(widths[j], needed + 2 * gap)
            if i and j in measures:
                gutter = max(gutter, needed)
        if any(ys[i + 1] - ys[i] < size * 1.55 for (i, j), size in sizes.items()):
            continue
        plot = (150 if signed else 100) * s
        for j in measures:
            widths[j] = max(widths[j], plot + gutter + 3 * gap)
        extra = xs[-1] - xs[0] - sum(widths)
        if extra < 0:
            continue
        # Keep adjacent percentage measures on exactly the same physical scale.
        spare = min(extra * 0.65, len(measures) * max(0, 250 * s - plot))
        plot += spare / len(measures)
        if adaptive:
            # Keep the incumbent plot scale. Spend only unused padding on a
            # common type increase, charging each column for its widest entry.
            demand = [max(_width(v) for _, j, _, _, v in cells if j == col) * 1.12
                      for col in range(count)]
            numeric = max(demand[j] for j in measures)
            for j in measures:
                demand[j] = numeric
            headroom = min((ys[i + 1] - ys[i] - 2 * gap / 3) / 1.55 - size
                           for (i, _), size in sizes.items())
            gain = min(3 * s, headroom, (extra - spare) / sum(demand))
            _require(gain >= 0.5)
            sizes = {key: size + gain for key, size in sizes.items()}
            gutter += gain * numeric
            extra -= gain * sum(demand)
            widths = [width + gain * need for width, need in zip(widths, demand)]
        for j in range(count):
            widths[j] += (extra - spare) / count + (spare / len(measures) if j in measures else 0)
        return list(accumulate(widths, initial=xs[0])), gap, sizes, plot, gutter
    raise ValueError(_INELIGIBLE)


def draw_table_pattern(p, page, pattern, *, boost_numbers=True, adaptive=False):
    """Draw one validated, unmerged table. The caller owns candidate selection."""
    _require(pattern in ("metric_table", "balance_table") and page.get("type") == "table")
    _require(not page.get("merges") and not p.cells)
    x, y, w, h = p.box
    s = min(w / 1160, h / 560)
    signed = pattern == "balance_table"
    try:
        cells, numeric, xs, ys, pad, font = _table_geometry(page, x, y, w, h, s)
    except ValueError as exc:
        raise ValueError(_INELIGIBLE) from exc
    _require(all("\n" not in v for *_, v in cells))
    totals, measures = _measures(page, signed)
    xs, gap, sizes, plot, gutter = _layout(
        cells, xs, ys, pad, font, s, measures, totals, signed, boost_numbers=boost_numbers, adaptive=adaptive,
    )
    c = p.colors
    extent = plot / 2 if signed else plot
    _require(all(not v or abs(v) * extent >= s for values in measures.values() for v in values.values()))
    verified = 0
    for i, j, _, _, value in cells:
        left, top = xs[j], ys[i]
        width, height = xs[j + 1] - left, ys[i + 1] - top
        head, total, key = i == 0, i in totals, j in measures
        if head or total:
            fill = c["ink"] if head and not key else c["section"]
            color = c["paper"]
        else:
            fill = c["soft"] if key else c["paper"]
            color = c["section"] if key or not j else c["text"]
        _require(_contrast(fill, color) >= 4.5)
        p.rect(left, top, width, height, fill)
        if head and key:
            p.rect(left, top + height - 4 * s, width, 4 * s, c["accent"])
        if not head and not total:
            p.rect(left, top + height - s, width, s, c["line"])
        if key and not head and not total:
            ratio = measures[j][i]
            origin = left + gap + (extent if signed else 0)
            end = origin + ratio * extent
            thickness = min(height * 0.32, 28 * s)
            if ratio:
                bar = c["section"]
                if ratio < 0 and _contrast(c["accent"], fill) >= 2:
                    bar = c["accent"]
                p.rect(
                    min(origin, end), top + (height - thickness) / 2, abs(end - origin), thickness, bar
                )
                node = p.layer[-1]
                start, y0, length, depth = (float(node.get(k)) for k in ("x", "y", "width", "height"))
                _require(abs(length - abs(ratio) * extent) < 0.01)
                _require(abs((start + length if ratio < 0 else start) - origin) < 0.01)
                _require(abs(y0 + depth / 2 - top - height / 2) < 0.01)
                _require(left <= start and start + length <= xs[j + 1] - gap - gutter)
                verified += 1
            if signed:
                p.rect(origin - s * 0.65, top, 1.3 * s, height, c["ink"])
        text_width = gutter if key and not head else width - 2 * gap
        box = [xs[j + 1] - gap - text_width, top + gap / 3, text_width, height - 2 * gap / 3]
        field = f"columns.{j}" if head else f"rows.{i - 1}.{j}"
        p.text(
            field,
            value,
            box,
            sizes[i, j],
            color=color,
            weight=700 if head or total or not j or key else 400,
            align="right" if numeric[j] else "left",
        )
        node = p.layer[-1]
        slot = node.get("id")
        _require(node.get("data-fit") == "ok" and p.bindings.get(slot) == field)
        minimum = font + (2 * s if head else 0)
        _require(all(float(t.get("font-size")) + 0.01 >= minimum for t in node.iter("tspan") if t.text))
        p.cells[slot] = [left, top, width, height]
    return verified
