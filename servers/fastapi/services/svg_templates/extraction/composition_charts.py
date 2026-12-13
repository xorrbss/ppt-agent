"""Full-width automatic chart candidates with a shared bottom note band."""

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
                   24 * s, color, 700, center=True)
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
    accent = _accent(colors)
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
               25 * s, colors["ink"], 700, center=True)
        _field(p, f"series.{i}.label", row["label"], [left, label_y, width, 40 * s],
               21 * s, colors["text"], 500, center=True)
    semantic._segment(p, x, zero, x + w, zero, colors["ink"], 2 * s)
    return semantic._verified_count(marks, ratios, lower, upper, low, high, s)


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
        _field(p, "unit", page["unit"], [x, y, w, 38 * s], 21 * s, p.colors["section"], 600)
        if name == "period_line":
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
