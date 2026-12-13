"""Full-width, directly labelled columns for a validated transfer chart."""

from fractions import Fraction

from .design_variants import _contrast, _mix
from .transfer_data import _lines, _ratios, _width


def _require(condition):
    if not condition:
        raise ValueError("svg_pattern_ineligible")


def _focus(values, signed):
    """Return the right endpoint of a unique transition, never break ties by position."""
    pairs = zip(values, values[1:])
    if signed:
        crossings = [i for i, (a, b) in enumerate(pairs, 1) if a < 0 < b or b < 0 < a]
        return crossings[0] if len(crossings) == 1 and 0 not in values else None

    # Compare the displayed numbers exactly, including equal decimal differences.
    changes = [abs(Fraction(str(b)) - Fraction(str(a))) for a, b in pairs]
    peak = max(changes)
    return changes.index(peak) + 1 if peak and changes.count(peak) == 1 else None


def _accent(colors):
    # Retain the source accent when possible, shading toward ink on pale palettes.
    for step in range(11):
        color = _mix(colors["accent"], colors["ink"], step / 10)
        if _contrast(color, colors["paper"]) >= 3 and _contrast(color, colors["section"]) >= 2:
            return color
    raise ValueError("svg_pattern_ineligible")


def _field(p, key, text, box, size, color, weight, *, center=False, multiline=False):
    p.text(
        key,
        text,
        box,
        size,
        color=color,
        weight=weight,
        align="center" if center else "left",
        anchor="top" if multiline else "middle",
    )
    node = p.layer[-1]
    spans = [span for span in node.iter("tspan") if span.text]
    _require(node.get("data-fit") == "ok" and "".join(node.itertext()) == text)
    _require(spans and all(float(span.get("font-size")) + 0.001 >= size for span in spans))
    _require(multiline or len({span.get("y") for span in spans}) == 1)


def _notes(p, notes, top, width, body_h, s, *, adaptive=False):
    """Align both headings and both paragraphs even when their lengths differ."""
    c = p.colors
    split = 0
    if adaptive:
        # Retain a full em of separation. Distribute the remaining gutter
        # according to demand without narrowing either original note.
        needs = [max(_width(n["title"]) * 26, _width(n["body"]) * 21) for n in notes]
        width += 12 * s
        split = 12 * s * (needs[0] - needs[1]) / sum(needs)
    for i, note in enumerate(notes):
        left = p.box[0] + i * (p.box[2] - width + split)
        span = width - split if i else width + split
        p.line(left, top, left + span, top, c["line"], sw=1.5 * s)
        p.rect(left, top - 2 * s, 48 * s, 4 * s, c["section"])
        _field(
            p,
            f"notes.{i}.title",
            note["title"],
            [left, top + 10 * s, span, 40 * s],
            26 * s,
            c["section"],
            700,
        )
        _field(
            p,
            f"notes.{i}.body",
            note["body"],
            [left, top + 60 * s, span, body_h],
            21 * s,
            c["text"],
            400,
            multiline=True,
        )


def _connector(p, left, right, a, b, zero, signed, accent, s):
    """Mark the transition without implying an interpolated time of break-even."""
    paper = p.colors["paper"]
    color = p.colors["ink"] if signed else accent
    if signed:
        boundary = (left + right) / 2
        p.line(boundary, a, boundary, b, color, sw=2 * s)
        p.line(left, a, boundary, a, color, sw=2 * s)
        p.line(boundary, b, right, b, color, sw=2 * s)
        p.circle(boundary, zero, 9 * s, color)
        p.circle(boundary, zero, 4.5 * s, paper)
    else:
        p.line(left, a, right, b, color, sw=3 * s)
        for x, y in ((left, a), (right, b)):
            p.circle(x, y, 7 * s, paper)
            p.circle(x, y, 5 * s, color)


def draw_chart_pattern(p, page, pattern, *, adaptive=False):
    """Paint one ordered series and two notes on a fresh candidate painter."""
    # Share the transfer classifier without importing the review pipeline at module load.
    from .transfer import _chart_visual

    scenario = pattern == "scenario_columns"
    _require((scenario or pattern in ("trend_focus", "signed_focus")) and page.get("type") == "chart")
    signed = pattern == "signed_focus"
    _require(page.get("visual", "auto") in ("auto", "diverging" if signed else "bar"))
    series, notes = page["series"], page["notes"]
    _require(len(series) >= 3 and len(notes) == 2)
    _require(all(set(note) == {"title", "body"} for note in notes))
    values = [row["value"] for row in series]
    _require(min(values) < 0 < max(values) if signed else min(values) > 0)
    # Sign takes precedence in automatic detection. Check the period labels separately.
    periods = [dict(row, value=abs(row["value"])) for row in series] if signed else series
    if scenario:
        from .semantic_charts import propose

        _require(propose(page) == pattern)
    else:
        _require(_chart_visual({"series": periods}) == "line")

    x, y, w, h = p.box
    c = p.colors
    s = min(w / 1160, h / 560)
    _require(21 * s >= 16)
    focus = None if scenario else _focus(values, signed)
    accent = _accent(c) if signed or focus else None
    quiet = _mix(c["section"], c["paper"], 0.28)
    if _contrast(quiet, c["paper"]) < 3:
        quiet = c["section"]

    # Put the unit at the origin so the whole height is available to the data.
    unit_w = max(56, _width(page["unit"]) * 21 + 12) * s
    plot_x = x + unit_w + 12 * s
    pitch = (x + w - plot_x) / len(series)
    _require(unit_w <= w * 0.18 and pitch >= 100 * s)
    bar = min(118 * s, pitch * 0.62)
    note_w = (w - 48 * s) / 2
    rows = max(_lines(note["body"], note_w, 21 * s) for note in notes)
    body_h = (32 * rows + 6) * s
    note_y = y + h - body_h - 60 * s
    _require(note_y >= y + 340 * s)
    label_y = note_y - 57 * s
    top = y + 56 * s
    bottom = label_y - (62 if signed else 12) * s
    ratios = _ratios(values)
    high, low = max(ratios), min(0, min(ratios))
    factor = (bottom - top) / (high - low)
    zero = top + high * factor
    tips = [zero - ratio * factor for ratio in ratios]
    centers = [plot_x + pitch * (i + 0.5) for i in range(len(series))]
    _require(all(not v or abs(tip - zero) >= 4 * s for v, tip in zip(values, tips)))

    marks = {}
    for i, (v, cx, tip) in enumerate(zip(values, centers, tips)):
        fill = c["section"]
        if signed and v < 0:
            fill = accent
        elif not signed and focus and i not in (focus - 1, focus):
            fill = quiet
        if v:
            p.rect(cx - bar / 2, min(zero, tip), bar, abs(zero - tip), fill)
            marks[i] = p.layer[-1]
    p.line(plot_x, zero, x + w, zero, c["ink"], sw=2 * s)
    if focus:
        _connector(
            p,
            centers[focus - 1] + bar / 2,
            centers[focus] - bar / 2,
            tips[focus - 1],
            tips[focus],
            zero,
            signed,
            accent,
            s,
        )

    label_size = 22 * s
    if adaptive:
        longest = max(_width(row["label"]) for row in series)
        label_size = max(label_size, min(25 * s, (pitch - 12 * s) / (1.12 * longest)))
    for i, (row, cx, tip) in enumerate(zip(series, centers, tips)):
        value_y = tip + (9 if values[i] < 0 else -55) * s
        _field(
            p,
            f"series.{i}.value",
            str(values[i]),
            [cx - bar / 2, value_y, bar, 46 * s],
            31 * s,
            c["ink"],
            700,
            center=True,
        )
        _field(
            p,
            f"series.{i}.label",
            row["label"],
            [cx - pitch / 2 + 4 * s, label_y, pitch - 8 * s, (40 if adaptive else 36) * s],
            label_size,
            c["text"],
            500,
            center=True,
        )
    _field(
        p,
        "unit",
        page["unit"],
        [x, zero - 18 * s, unit_w, 36 * s],
        21 * s,
        c["section"],
        600,
        center=True,
    )
    _notes(p, notes, note_y, note_w, body_h, s, adaptive=adaptive)
    # Read the emitted coordinates, including serialization rounding, against
    # the source ratios and the value slots, independent of label ordering.
    slots = {field: p.bounds[key] for key, field in p.bindings.items()}
    peak = max(float(node.get("height")) for node in marks.values())
    for i, node in marks.items():
        left, upper, width, height = (float(node.get(k)) for k in ("x", "y", "width", "height"))
        tx, ty, tw, th = slots[f"series.{i}.value"]
        _require(abs(left + width / 2 - tx - tw / 2) < 0.01)
        _require(abs(height - peak * abs(ratios[i])) < 0.01)
        if values[i] < 0:
            _require(abs(upper - zero) < 0.01 and ty >= upper + height - 0.01)
        else:
            _require(abs(upper + height - zero) < 0.01 and ty + th <= upper + 0.01)
    return len(marks)
