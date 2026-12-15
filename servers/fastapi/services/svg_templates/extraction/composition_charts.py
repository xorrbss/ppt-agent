"""Full-width automatic chart candidates with a shared bottom note band."""

from xml.etree import ElementTree as ET

from . import semantic_charts as semantic
from .pattern_charts import _accent, _field, _notes, _require
from .transfer_data import _array, _lines, _plain, _ratios
from .transfer_layout import Painter


def propose(page: dict) -> str | None:
    """Use the same evidence for periods, phases and ranks as semantic transfer."""
    if not isinstance(page, dict) or page.get("type") != "chart" or "notes" not in page:
        return None
    if isinstance(page.get("series"), list) and len(page["series"]) in (1, 2):
        return None
    try:
        name = semantic._classify(page)
    except ValueError as exc:
        if str(exc) == "svg_pattern_ineligible":
            return None
        raise
    if name not in {"period_line", "paired_dumbbell", "ranked_bars", "signed_focus"}:
        return None
    notes = _array(page["notes"], 1, 5, "notes")
    if len(notes) > 2:
        return None
    for note in notes:
        if not isinstance(note, dict) or set(note) != {"title", "body"}:
            return None
        for key, text in note.items():
            _plain(text, key)
    return name


def _pairs(p, series, top, bottom, s):
    """Keep phases in fixed left/right columns even for a decreasing pair."""
    x, _, w, _ = p.box
    colors = p.colors
    values = [row["value"] for row in series]
    low, high = min(values), max(values)
    count = len(series) // 2
    pitch = (bottom - top) / count
    label_w = semantic._span([row["label"] for row in series], 21) * s
    value_w = semantic._span(values, 24) * s
    gap = 12 * s
    side = label_w + gap + value_w
    left, right = x + side + 2 * gap, x + w - side - 2 * gap
    _require(pitch >= 42 * s and right - left >= 320 * s)
    accent = _accent(colors)
    marks = []
    for i in range(0, len(series), 2):
        cy = top + (i // 2 + 0.5) * pitch
        tips = [left + (v - low) / (high - low) * (right - left) for v in values[i:i + 2]]
        _require(abs(tips[1] - tips[0]) >= 26 * s)
        semantic._segment(p, tips[0], cy, tips[1], cy, colors["section"], 4 * s)
        for phase, (tip, start) in enumerate(zip(tips, (x, x + w - side))):
            idx = i + phase
            color = accent if phase else colors["section"]
            mark = semantic._point(p, tip, cy, s, color, hollow=not phase)
            marks.append(float(mark.get("cx")))
            _field(p, f"series.{idx}.label", series[idx]["label"],
                   [start, cy - 20 * s, label_w, 40 * s], 21 * s, colors["text"], 500)
            _field(p, f"series.{idx}.value", str(values[idx]),
                   [start + label_w + gap, cy - 20 * s, value_w, 40 * s],
                   24 * s, colors["focus_ink"] if phase and "data_ink" in colors else color,
                   700, center=True)
    semantic._verified_count(marks, values, left, right, low, high, s)
    return count


def _signed(p, series, top, bottom, s):
    """Use one linear domain for both signs and put each value beyond its tip."""
    x, _, w, _ = p.box
    colors = p.colors
    ratios = _ratios([row["value"] for row in series])
    low, high = min(ratios), max(ratios)
    pitch = w / len(series)
    bar = min(96 * s, pitch * 0.56)
    label_y = bottom - 40 * s
    upper, lower = top + 48 * s, label_y - 52 * s
    _require(pitch >= 72 * s and lower - upper >= 140 * s)
    scale = (lower - upper) / (high - low)
    zero = upper + high * scale
    adaptive = "data_ink" in colors
    accent = _accent(colors)
    value_size = 25 * s
    if adaptive:
        span = semantic._span([r["value"] for r in series], 25)
        value_size = min(value_size, 25 * (pitch - 4 * s) / span)
        _require(value_size >= 16)
    marks = []
    for i, (row, ratio) in enumerate(zip(series, ratios)):
        cx = x + (i + 0.5) * pitch
        tip = zero - ratio * scale
        height = abs(tip - zero)
        _require(height >= 4 * s)
        color = accent if ratio < 0 else colors["section"]
        p.rect(cx - bar / 2, min(tip, zero), bar, height, color)
        semantic._verify(p, "rect", x=cx - bar / 2, y=min(tip, zero), width=bar, height=height)
        mark = p.layer[-1]
        marks.append(float(mark.get("y")) + (float(mark.get("height")) if ratio < 0 else 0))
        value_y = tip + 4 * s if ratio < 0 else tip - 46 * s
        left, width = cx - pitch / 2 + 2 * s, pitch - 4 * s
        _field(p, f"series.{i}.value", str(row["value"]), [left, value_y, width, 42 * s],
               value_size, colors["focus_ink"] if adaptive and ratio < 0 else colors["ink"], 700, center=True)
        _field(p, f"series.{i}.label", row["label"], [left, label_y, width, 40 * s],
               21 * s, colors["text"], 500, center=True)
    semantic._segment(p, x, zero, x + w, zero, colors["ink"], 2 * s)
    return semantic._verified_count(marks, ratios, lower, upper, low, high, s)


def _ranked_bars(p, series, top, bottom, s):
    """Keep the input order and use the same emphasis for equal ranks."""
    x, _, w, _ = p.box
    c = p.colors
    pitch = (bottom - top) / len(series)
    values = [row["value"] for row in series]
    high, second = sorted(values, reverse=True)[:2]
    label_w = semantic._span([row["label"] for row in series], 24) * s
    adaptive = "data_ink" in c
    number_size = min(27, pitch / s * .46) if adaptive else 27
    value_w = semantic._span(values, number_size) * s
    shares = getattr(p, "derived", {})
    share_width = 134 * s if shares else 0
    if shares:
        _field(p, "derived.share.heading", shares["derived.share.heading"],
               [x + w - share_width, top - 42*s, share_width, 38*s], 21*s, c["section"], 600, center=True)
    left, right = x + label_w + 36 * s, x + w - value_w - 36 * s - share_width
    _require(pitch >= 52 * s and right - left >= 320 * s)
    height = min(38 * s, (0.38 if adaptive else 0.46) * pitch)
    marks = []
    for i, row in enumerate(series):
        value = values[i]
        cy = top + (i + 0.5) * pitch
        first = value == high
        featured = value >= second
        if featured:
            surface = c["focus_surface"] if first else c["soft"]
            p.rect(x, cy - pitch / 2 + s, w, pitch - 2 * s, surface)
        if i:
            p.line(x, cy - pitch / 2, x + w, cy - pitch / 2, c["line"], sw=s)
        color = c["accent"] if first else c["section"] if featured else c["series"]
        length = value / high * (right - left)
        _require(length >= 5 * s)
        bar_y = cy - height / 2
        p.rect(left, bar_y, length, height, color)
        semantic._verify(p, "rect", x=left, y=bar_y, width=length, height=height)
        marks.append(float(p.layer[-1].get("x")) + float(p.layer[-1].get("width")))
        ink = c["focus_ink"] if first else c["section"] if featured else c["text"]
        if shares:
            key = f"derived.share.{i}"
            _field(p, key, shares[key], [x + w - share_width, cy - 22*s, share_width, 44*s],
                   24*s, ink, 700 if featured else 400, center=True)
        _field(p, f"series.{i}.label", row["label"],
               [x + 16 * s, cy - 22 * s, label_w, 44 * s], 24 * s, ink, 700 if featured else 500)
        if adaptive and not featured:
            ink = c["data_ink"]
        _field(p, f"series.{i}.value", str(value),
               [right + 20 * s, cy - 23 * s, value_w, 46 * s], number_size * s, ink, 700, center=True)
    return semantic._verified_count(marks, values, left, right, 0, high, s)


def _axis_ticks(low, high, space, *, fine=False):
    """Round guides are scale metadata, not replacements for observations."""
    if not isinstance(low, int) or not isinstance(high, int) or high <= low:
        return []
    stride = (high - low) / max(2, min(6, int(space / 46)))
    power = 10 ** max(0, len(str(int(stride))) - 1)
    intervals = (1, 2, 3, 4, 5, 6, 8, 10) if fine else (1, 2, 5, 10)
    step = next(n * power for n in intervals if n * power >= stride)
    ticks = list(range(-(-low // step)*step, high + 1, step))
    return ticks if len(ticks) >= 2 else []


def _period_line(p, page, top, bottom, s):
    x, _, w, _ = p.box
    c = p.colors
    series = page["series"]
    values = [row["value"] for row in series]
    high, low = max(values), min(values)
    featured = {i for i, v in enumerate(values) if v in (low, high)} | {len(values) - 1}
    upper, lower = top + 64 * s, bottom - 108 * s
    _require(lower - upper >= 112 * s)
    ys = [upper + (high - v) / (high - low) * (lower - upper) for v in values]
    editorial = "plot_surface" in c
    ticks = _axis_ticks(low, high, (lower - upper) / s, fine=editorial)
    gutter = (semantic._span(ticks, 21) + 10) * s if ticks else 0
    pitch = (w - gutter) / len(values)
    span = semantic._span(values, 27) * s
    if pitch < max(span + 10 * s, 96 * s):
        ticks, gutter, pitch = [], 0, w / len(values)
    fit = min(s, pitch / max(96, semantic._span(values, 27) + 10))
    _require(24 * fit >= 16 and pitch >= 76 * s)
    span = semantic._span(values, 27) * fit
    left = x + gutter
    label_size = 22 * s
    if "data_ink" in c:
        label_span = semantic._span([row["label"] for row in series], 22)
        label_size = min(label_size, 22 * (pitch - 8 * s) / label_span)
        _require(label_size >= 16)
    xs = [left + (i + 0.5) * pitch for i in range(len(values))]
    labels = {}
    for i, cy in enumerate(ys):
        # Clear both adjacent segments over the entire padded label width.
        dy = [(ys[j] - cy) * (span / 2 + 4 * s) / pitch
              for j in (i - 1, i + 1) if 0 <= j < len(ys)]
        above, below = -min(0, *dy), max(0, *dy)
        choices = [(above, cy - above - 60 * s), (below, cy + below + 18 * s)]
        if values[i] == low or (i == len(values) - 1 and cy > ys[i - 1]):
            choices.reverse()
        safe = [t for offset, t in choices if offset <= 36 * s and top <= t
                and t + 42 * s <= bottom - 46 * s]
        _require(safe)
        labels[i] = safe[0]

    if editorial and low >= 0 and ticks:
        # Keep every observation on the same scale as the line and axis.
        base = bottom - 46 * s
        points = [(xs[0], base), *zip(xs, ys), (xs[-1], base)]
        ET.SubElement(p.layer, "polygon", fill=c["plot_surface"],
                      points=" ".join(f"{a:.3f},{b:.3f}" for a, b in points))
    if not ticks:
        for j in range(5):
            gy = upper + j * (lower - upper) / 4
            p.line(left, gy, x + w, gy, c["line"], sw=s)
    for i, tick in enumerate(ticks):
        gy = upper + (high - tick) / (high - low) * (lower - upper)
        p.line(left, gy, x + w, gy, c["line"], sw=s)
        key = f"derived.axis.{i}"
        p.derived[key] = str(tick)
        _field(p, key, str(tick), [x, gy - 19 * s, gutter - 10 * s, 38 * s],
               21 * s, c["muted"], 500, center=True)
    for i in sorted(featured):
        guide = c["accent"] if editorial and values[i] == high else c["line"]
        p.line(xs[i], ys[i], xs[i], bottom - 46 * s, guide, sw=1.5 * s)
    target = ys[-1]
    if (semantic._target(page)
            and all(y == target or abs(y - target) >= 16 * s for y in ys[:-1])
            and all(target < t - 5 * s or target > t + 47 * s for t in labels.values())):
        # The authoring contract accepts solid line segments, not dash attributes.
        semantic._segment(p, left, target, x + w, target, c["accent"], 2 * s)
    for i in range(1, len(values)):
        semantic._segment(p, xs[i - 1], ys[i - 1], xs[i], ys[i], c["section"], 4 * s)
    marks = []
    for i, (cx, cy) in enumerate(zip(xs, ys)):
        peak = values[i] == high
        if peak:
            p.circle(cx, cy, 16 * s, c["focus_surface"])
        color = c["accent"] if peak else c["section"]
        node = semantic._point(p, cx, cy, s if i in featured else 0.65 * s, color, hollow=i in featured)
        marks.append(float(node.get("cy")))
        if i in labels:
            surface = c["focus_surface"] if peak else c["soft"] if i in featured else c["paper"]
            ink = c["focus_ink"] if peak else c["section"] if i in featured else c["text"]
            if "data_ink" in c and i not in featured:
                ink = c["data_ink"]
            box = [cx - span / 2, labels[i], span, 42 * s]
            if not editorial:
                p.rect(*box, surface, radius=5 * s)
            _field(p, f"series.{i}.value", str(values[i]), box,
                   (27 if i in featured else 24) * fit, ink, 700 if i in featured else 500, center=True)
        _field(p, f"series.{i}.label", series[i]["label"],
               [cx - pitch / 2 + 4 * s, bottom - 44 * s, pitch - 8 * s, 44 * s],
               label_size, c["section"] if i in featured else c["text"], 700 if i in featured else 500,
               center=True)
    return semantic._verified_count(marks, values, lower, upper, low, high, s)


def draw(p: Painter, page: dict, name: str) -> int:
    """Revalidate a proposal and return the number of rows or observations."""
    # A compact Markdown series has no annotation objects. Its surrounding
    # narrative stays with the author rather than becoming synthetic notes.
    relation = propose(page) if "notes" in page else semantic._classify(page)
    if name is None or name != relation:
        raise ValueError("v6_layout_ineligible")
    x, y, w, h = p.box
    s = min(w / 1200, h / 580)
    notes, series = page.get("notes", ()), page["series"]
    try:
        _require(21 * s >= 16 and len(p.layer) == 0 and p.cells == {})
        note_y = y + h
        if notes:
            note_w = (w - (len(notes) - 1) * 48 * s) / len(notes)
            rows = max(_lines(n["body"], note_w * 0.92, 21 * s) for n in notes)
            body_h = (32 * rows + 8) * s
            note_y = y + h - body_h - 60 * s
        top, bottom = y + 42 * s, note_y - 12 * s
        unit_w = w - 134*s if getattr(p, "derived", {}) else w
        unit_size = 21 * s
        if "data_ink" in p.colors:
            unit_size = min(22 * s, 22 * unit_w / semantic._span([page["unit"]], 22))
            _require(unit_size >= 16)
            # Leave the plot its minimum pitch even on dense, annotated charts.
            minimum = {"ranked_bars": 52 * len(series), "period_line": 284,
                       "paired_dumbbell": 21 * len(series), "signed_focus": 280}[name]
            space = min(18 * s, max(0, bottom - top - minimum * s))
            y += space if getattr(p, "derived", {}) else space / 2
            top += space
        _field(p, "unit", page["unit"], [x, y, unit_w, 38 * s], unit_size, p.colors["section"], 600)
        if "focus_surface" in p.colors and name == "period_line":
            count = _period_line(p, {**page, "notes": notes}, top, bottom, s)
        elif "focus_surface" in p.colors and name == "ranked_bars":
            count = _ranked_bars(p, series, top, bottom, s)
        elif name == "period_line":
            # Reserve room for labels above and below turns as well as the period row.
            span = semantic._span([r["value"] for r in series], 29)
            pitch = w / len(series)
            line_s = min(s, (bottom - top) / 410, (pitch if notes else pitch - 0.01) / max(96, span + 12))
            _require(23 * line_s >= 16)
            # With no footnotes a tall plot can make both neighbouring segments
            # intrude on a direct label. Keep the same label-safe aspect as full charts.
            if not notes:
                bottom = min(bottom, top + 410 * line_s)
            count = semantic._line(p, {**page, "notes": notes}, top, bottom, line_s, highlight_turns=True)
        elif name == "ranked_bars":
            count = semantic._horizontal(p, series, top, bottom, s, paired=False)
        elif name == "paired_dumbbell":
            count = _pairs(p, series, top, bottom, s)
        else:
            count = _signed(p, series, top, bottom, s)
        if notes:
            _notes(p, notes, note_y, note_w, body_h, s, adaptive=len(notes) == 2)
        return count
    except ValueError as exc:
        if str(exc) in {"svg_pattern_ineligible", "svg_transfer_outside_body"}:
            raise ValueError("v6_layout_ineligible") from exc
        raise
