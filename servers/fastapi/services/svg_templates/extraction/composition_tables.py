"""Source-bound comparison bars in unmerged numeric tables."""

import re

from . import semantic_tables
from .table_rules import INELIGIBLE, _NUMBER, table_measures
from .transfer_data import _plain, _width


def _plan(page):
    if not isinstance(page, dict) or page.get("type") != "table" or "visual" in page:
        return None
    columns, rows = page.get("columns"), page.get("rows")
    if (page.get("merges", []) != [] or not isinstance(columns, list)
            or not 2 <= len(columns) <= 10 or not isinstance(rows, list)
            or not 3 <= len(rows) <= 14):
        return None
    for i, row in enumerate([columns, *rows]):
        if not isinstance(row, list) or len(row) != len(columns):
            return None
        for j, value in enumerate(row):
            _plain(value, f"rows.{i - 1}.{j}" if i else f"columns.{j}")
            if "\n" in value:
                return None

    # The semantic table contract proves common units and an exact final sum.
    try:
        pattern, column, values = semantic_tables._plan(page)
    except ValueError as exc:
        if str(exc) != INELIGIBLE:
            raise
        pattern = None
    if pattern == "composition_bar":
        parts = values[:-1]
        peak = max(parts)
        return "composition_table", column, {i: float(v / peak) for i, v in enumerate(parts, 1)}, {len(rows)}

    try:
        totals, measures = table_measures(page, signed=False)
    except ValueError as exc:
        if str(exc) != INELIGIBLE:
            raise
        return None
    messages = [semantic_tables._compact(page.get(k) or "") for k in ("title", "lead", "takeaway")]
    candidates = [j for j in measures if any(semantic_tables._compact(columns[j]) in m for m in messages)]
    if len(candidates) != 1:
        return None
    column = candidates[0]
    ratios = measures[column]
    peak = max(ratios.values())
    return "density_table", column, {i: v / peak for i, v in ratios.items()}, totals


def propose(page: dict) -> str | None:
    plan = _plan(page)
    return plan[0] if plan else None


def _numeric(values):
    # A common suffix permits right alignment, never a unit conversion.
    suffixes = set()
    for value in values:
        raw = value.strip()
        number = _NUMBER.match(raw)
        if not number:
            return False
        suffix = raw[number.end():].strip()
        if suffix and not re.fullmatch(r"[%％]|[^\W\d_]+(?: +[^\W\d_]+)*", suffix):
            return False
        suffixes.add(suffix)
    return len(suffixes) == 1


def draw(p, page: dict, name: str) -> int:
    plan = _plan(page)
    if not plan or plan[0] != name:
        raise ValueError("v6_layout_ineligible")
    _, focus, ratios, totals = plan
    rows, columns = page["rows"], page["columns"]
    x, y, w, h = p.box
    scale = min(w / 1193, h / 577)
    if scale <= 0:
        raise ValueError("v6_layout_ineligible")
    grid = [columns, *rows]
    numeric = [_numeric(values) for values in zip(*rows)]
    numeric[focus] = True
    pad = 8 * scale
    pitch = h / (len(grid) + .4)
    lengths = [max(map(_width, values)) for values in zip(*grid)]
    # Reserve a common lane to the left of all values, including the total.
    gap = 10 * scale
    minimum = 76 * scale
    available = w - 2 * pad * len(columns) - gap - minimum
    font = min(24 * scale, pitch * .56, available / (1.12 * sum(lengths)))
    if font < 20 * scale:
        raise ValueError("v6_layout_ineligible")
    widths = [2 * pad + length * font * 1.12 for length in lengths]
    spare = available - sum(lengths) * font * 1.12
    lane = minimum + spare * .45
    widths = [width + spare * .55 / len(columns) for width in widths]
    widths[focus] += lane + gap

    colors = p.colors
    top = y
    for i, row in enumerate(grid):
        header, total = i == 0, i in totals
        height = pitch * (1.25 if header else 1.15 if i == len(rows) else 1)
        left = x
        for j, (value, width) in enumerate(zip(row, widths)):
            key = f"columns.{j}" if header else f"rows.{i - 1}.{j}"
            strong = header or total or j == focus or j == 0
            fill = colors["ink" if header else "soft" if total or j == focus else "paper"]
            p.rect(left, top, width, height, fill)
            if not header:
                rule = (2 if total else 1) * scale
                p.rect(left, top, width, rule, colors["section" if total else "line"])
            offset = lane + gap if j == focus and not header else 0
            if j == focus and ratios.get(i):
                thickness = min(height * .28, 14 * scale)
                bar = (left + pad, top + (height - thickness) / 2, lane * ratios[i], thickness)
                if bar[2] < .001:
                    raise ValueError("v6_layout_ineligible")
                p.rect(*bar, colors["accent"])
                p.layer[-1].set("data-source-field", key)
            box = [left + pad + offset, top + 2 * scale, width - 2 * pad - offset, height - 4 * scale]
            p.text(key, value, box, font, weight=700 if strong else 400,
                   align="right" if numeric[j] else "left",
                   color=colors["paper" if header else "section" if strong else "text"])
            p.cells[p.layer[-1].get("id")] = [left, top, width, height]
            left += width
        top += height
    return len(rows)
