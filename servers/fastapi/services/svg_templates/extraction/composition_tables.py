"""Source-bound comparison bars in unmerged numeric tables."""

import re
from fractions import Fraction

from .design_variants import _mix

from . import semantic_tables
from .table_rules import INELIGIBLE, _NUMBER, table_measures
from .transfer_data import _plain, _width


def _named_sum(page, totals):
    """Use a named subtotal only if a unique additive column proves it."""
    rows = page["rows"]
    if totals != {len(rows)}:
        return None
    message = " ".join(page.get(k, "") for k in ("title", "lead", "takeaway"))
    compact = semantic_tables._compact(message)
    named = {i for i, row in enumerate(rows[:-1], 1)
             if len(row[0].strip()) >= 2 and semantic_tables._compact(row[0]) in compact}
    if not 2 <= len(named) < len(rows)-1:
        return None
    amounts = {Fraction(value.replace(",", "")) for value in re.findall(
        r"(?<![\d.,+−-])\d{1,16}(?:,\d{3})*(?:\.\d{1,8})?(?![\d.,]|\s*[%％])", message)}
    candidates = []
    for j in range(1, len(page["columns"])):
        values = [row[j].strip() for row in rows]
        if not all(len(v) <= 32 and _NUMBER.fullmatch(v) for v in values):
            continue
        numbers = [Fraction(v.replace(",", "").replace("−", "-")) for v in values]
        if min(numbers) < 0 or numbers[-1] <= 0 or sum(numbers[:-1]) != numbers[-1]:
            continue
        subtotal = sum(numbers[i-1] for i in named)
        if 0 < subtotal < numbers[-1] and subtotal in amounts:
            peak = max(numbers[:-1])
            candidates.append((j, {i: float(v / peak) for i, v in enumerate(numbers[:-1], 1)}, named))
    return candidates[0] if len(candidates) == 1 else None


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
        return "composition_table", column, {i: float(v / peak) for i, v in enumerate(parts, 1)}, {len(rows)}, {i for i, v in enumerate(parts, 1) if v == peak}

    try:
        totals, measures = table_measures(page, signed=False)
    except ValueError as exc:
        if str(exc) != INELIGIBLE:
            raise
        return None
    subtotal = _named_sum(page, totals)
    if subtotal:
        column, ratios, named = subtotal
        return "density_table", column, ratios, totals, named
    messages = [semantic_tables._compact(page.get(k) or "") for k in ("title", "lead", "takeaway")]
    candidates = [j for j in measures if any(semantic_tables._compact(columns[j]) in m for m in messages)]
    if len(candidates) != 1:
        return None
    column = candidates[0]
    ratios = measures[column]
    peak = max(ratios.values())
    return "density_table", column, {i: v / peak for i, v in ratios.items()}, totals, set()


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
    _, focus, ratios, totals, named = plan
    rows, columns = page["rows"], page["columns"]
    x, y, w, h = p.box
    scale = min(w / 1193, h / 577)
    if scale <= 0:
        raise ValueError("v6_layout_ineligible")
    grid = [columns, *rows]
    numeric = [_numeric(values) for values in zip(*rows)]
    numeric[focus] = True
    adaptive = "data_ink" in p.colors
    pad = 8 * scale
    pitch = h / (len(grid) + .4)
    lengths = [max(map(_width, values)) for values in zip(*grid)]
    # Reserve a common lane to the left of all values, including the total.
    gap = 10 * scale
    minimum = 76 * scale
    shares = getattr(p, "derived", {})
    share_width = 128 * scale if shares else 0
    available = w - share_width - 2 * pad * len(columns) - gap - minimum
    cap = 26 if adaptive else 24
    font = min(cap * scale, pitch * .56, available / (1.12 * sum(lengths)))
    if font < 20 * scale:
        raise ValueError("v6_layout_ineligible")
    widths = [2 * pad + length * font * 1.12 for length in lengths]
    spare = available - sum(lengths) * font * 1.12
    lane = minimum + spare * .45
    widths = [width + spare * .55 / len(columns) for width in widths]
    widths[focus] += lane + gap

    colors = p.colors
    v7 = "focus_surface" in colors
    if shares and len(ratios) > 1:
        threshold = sorted(ratios.values(), reverse=True)[1]
        if threshold > 0:
            named = {i for i, value in ratios.items() if value >= threshold}
    top = y
    if adaptive and not named and ratios:
        peak = max(ratios.values())
        named = {i for i, value in ratios.items() if value == peak and peak > 0}
    for i, row in enumerate(grid):
        header, total = i == 0, i in totals
        height = pitch * (1.25 if header else 1.15 if i == len(rows) else 1)
        highlighted = not header and not total and i in named
        if v7:
            # A continuous band avoids seams between adjacent header cells.
            surface = "section" if header else "soft" if total else "focus_surface" if highlighted else "paper"
            p.rect(x, top, w, height, colors[surface])
        left = x
        for j, (value, width) in enumerate(zip(row, widths)):
            key = f"columns.{j}" if header else f"rows.{i - 1}.{j}"
            strong = header or total or j == focus or j == 0
            if not v7:
                fill = colors["ink" if header else "soft" if total else "paper"]
                if i in named:
                    fill = _mix(colors["paper"], colors["accent"], .10)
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
                mark = "accent" if not named or i in named else "muted"
                if v7:
                    mark = "accent" if highlighted else "series"
                if adaptive:
                    # A shared track makes the relative lengths comparable across rows.
                    p.rect(bar[0], bar[1], lane, thickness, colors["track"])
                p.rect(*bar, colors[mark])
                p.layer[-1].set("data-source-field", key)
            box = [left + pad + offset, top + 2 * scale, width - 2 * pad - offset, height - 4 * scale]
            foreground = "paper" if header else "section" if strong else "text"
            if v7 and highlighted and j in (0, focus):
                foreground = "focus_ink"
            if adaptive and j == focus and not (header or highlighted or total):
                foreground = "data_ink"
            alignment = "right" if numeric[j] else "left"
            p.text(key, value, box, font, weight=700 if strong else 400,
                   align="center" if adaptive and header else alignment,
                   color=colors[foreground])
            p.cells[p.layer[-1].get("id")] = [left, top, width, height]
            left += width
        if shares:
            key = "derived.share.heading" if header else f"derived.share.{i - 1}"
            foreground = "paper" if header else "focus_ink" if highlighted else "section"
            p.text(key, shares[key], [left + pad, top + 2*scale, share_width - 2*pad, height - 4*scale],
                   font, weight=700, align="center" if adaptive and header else "right",
                   color=colors[foreground])
        top += height
    return len(rows)
