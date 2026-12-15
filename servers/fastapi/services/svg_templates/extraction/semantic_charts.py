"""Source-backed chart candidates for the opt-in semantic layout policy."""
from __future__ import annotations

import re
from decimal import Decimal
from itertools import pairwise

from .design_patterns import _period_key
from .pattern_charts import _accent, _field, _notes, _require, draw_chart_pattern
from .transfer_data import _array, _lines, _number, _plain, _width

_PHASES = {("기준", "실증"), ("이전", "이후"), ("전", "후"), ("개선 전", "개선 후"),
           ("도입 전", "도입 후"), ("before", "after"), ("baseline", "pilot")}
_BASELINES = {"기준선", "기준", "baseline"}
_TERMS = {s for pair in _PHASES for s in pair}
_PHASE = re.compile(r"(.+?) (" + "|".join(sorted(_TERMS, key=len, reverse=True)) + r")")


def _period(label):
    if re.fullmatch(r"[1-9][0-9]{3}", label):
        return "년", 0, int(label)
    if match := re.fullmatch(r"([1-9][0-9]{0,2})(주차|개월)", label):
        return match[2], 0, int(match[1])
    return _period_key(label)


def _ordered(periods, baseline):
    if len(periods) < (2 if baseline else 3) or not all(periods):
        return False
    kind, year, first = periods[0]
    cycle = {"분기": 4, "월": 12}.get(kind, 1)
    indices = [y * cycle + n for k, y, n in periods if k == kind and bool(y) == bool(year)]
    if len(indices) != len(periods) or first < 1:
        return False
    steps = {b - a for a, b in pairwise(indices)}
    return len(steps) == 1 and min(steps) > 0 and (not baseline or first == 1 and steps == {1})


def _classify(page):
    """Validate the observations without requiring any particular note layout."""
    _require(isinstance(page, dict) and page.get("type") == "chart")
    _require(page.get("visual", "auto") == "auto" and "merges" not in page)
    _plain(page.get("unit"), "unit")
    labels, values = [], []
    for row in _array(page.get("series"), 3, 16, "series"):
        _require(isinstance(row, dict) and set(row) == {"label", "value"})
        label = _plain(row["label"], "label")
        _require(label == label.strip() and len(label.splitlines()) == 1)
        labels.append(" ".join(label.casefold().split()))
        values.append(_number(row["value"], "value"))
    _require(len(set(labels)) == len(labels) and min(values) < max(values))

    baseline = labels[0] in _BASELINES
    # Treat explicit clock hours as a single-day series only. Do not infer
    # midnight crossings, missing observations or the order of mixed labels.
    hours = [re.fullmatch(r"([01]?[0-9]|2[0-3])시", label) for label in labels]
    if all(hours):
        indices = [int(hour[1]) for hour in hours]
        _require(min(values) >= 0 and all(b == a + 1 for a, b in pairwise(indices)))
        return "period_line"
    periods = [_period(label) for label in (labels[1:] if baseline else labels)]
    if baseline or any(periods):
        _require(_ordered(periods, baseline))
        if min(values) < 0:
            # The previous signed renderer needs its own time proof.
            from .transfer import _chart_visual

            _require(not baseline and max(values) > 0 and 0 not in values)
            _require(_chart_visual({"series": [dict(r, value=abs(r["value"])) for r in page["series"]]}) == "line")
            return "signed_focus"
        return "period_line"

    pairs = [_PHASE.fullmatch(label) for label in labels]
    if any(pairs):
        _require(all(pairs) and len(pairs) % 2 == 0 and min(values) >= 0)
        phases = pairs[0][2], pairs[1][2]
        _require(phases in _PHASES)
        for i in range(0, len(pairs), 2):
            a, b = pairs[i:i + 2]
            _require(a[1] == b[1] and (a[2], b[2]) == phases and values[i] != values[i + 1])
        return "paired_dumbbell"

    # Numeric scenarios are discrete alternatives, never an implied time axis.
    quantities = [re.fullmatch(r"(\d{1,9})\s*(건|명|개|대|회|kg|km|units?|orders?)", v)
                  for v in labels]
    if all(quantities):
        _require(min(values) > 0 and len({m[2] for m in quantities}) == 1)
        steps = {int(b[1]) - int(a[1]) for a, b in pairwise(quantities)}
        _require(len(steps) == 1 and min(steps) > 0)
        return "scenario_columns"
    # Never sort the source or promote numeric scenarios, partial periods or
    # unidentified two-series groups to a categorical ranking.
    _require(min(values) > 0 and values in (sorted(values), sorted(values, reverse=True)))
    _require(not any(re.search(r"\d", label) or label in _BASELINES | _TERMS for label in labels))
    from .transfer import _chart_visual

    _require(_chart_visual(page) == "bar")
    return "ranked_bars"


def propose(page, *, repeated=False) -> str | None:
    """Repetition alone cannot prove a relationship."""
    try:
        name = _classify(page)
        if "notes" not in page:
            return name
        for note in _array(page.get("notes"), 1, 2, "notes"):
            _require(isinstance(note, dict) and set(note) == {"title", "body"})
            for key, text in note.items():
                _plain(text, key)
        if name in {"signed_focus", "scenario_columns"} and len(page["notes"]) != 2:
            return None
        return name
    except ValueError:
        return None


def _target(page):
    """Only an explicit, unit-matched statement at the last bound value."""
    token = re.compile(r"(?<!\w)target(?!\w)|목표", re.I)
    fields = [page.get(k, "") for k in ("kicker", "title", "lead", "takeaway")]
    fields.extend(f"{n['title']} {n['body']}" for n in page["notes"])
    statements = [s.strip() for s in fields if isinstance(s, str) and token.search(s)]
    if len(statements) != 1:
        return False
    match = re.fullmatch(r"(?:목표(?:값|치)?|(?i:target))(?:\s*[:：=]\s*|\s+)"
                         r"(\d+(?:\.\d+)?)\s*" + re.escape(page["unit"]) + r"\.?", statements[0])
    return bool(match and Decimal(match[1]) == Decimal(str(page["series"][-1]["value"])))


def _verify(p, tag, **coords):
    node = p.layer[-1]
    _require(node.tag == tag and all(abs(float(node.get(k, "nan")) - v) < 0.01
                                     for k, v in coords.items()))


def _point(p, x, y, s, color, hollow=False):
    p.circle(x, y, 10 * s, color)
    _verify(p, "circle", cx=x, cy=y, r=10 * s)
    mark = p.layer[-1]
    if hollow:
        p.circle(x, y, 5 * s, p.colors["paper"])
        _verify(p, "circle", cx=x, cy=y, r=5 * s)
    return mark


def _verified_count(marks, values, origin, end, low, high, s):
    """Compare the serialized bar endpoints / point centers to the source scale."""
    _require(len(marks) == len(values) and abs(end - origin) >= 1)
    previous = None
    for value, coord in sorted(zip(values, marks)):
        _require(abs((coord - origin) - (value - low) / (high - low) * (end - origin)) < 0.02)
        if previous is not None and previous[0] != value:
            _require(abs(coord - previous[1]) >= 2 * s)
        previous = value, coord
    return len(marks)


def _segment(p, x1, y1, x2, y2, color, width):
    p.line(x1, y1, x2, y2, color, sw=width)
    _verify(p, "line", x1=x1, y1=y1, x2=x2, y2=y2)


def _span(items, font):
    return max(_width(str(v)) for v in items) * font * 1.15 + 16

def _horizontal(p, series, top, bottom, s, paired):
    x, _, w, _ = p.box
    c = p.colors
    stride = 2 if paired else 1
    pitch = (bottom - top) * stride / len(series)
    values = [item["value"] for item in series]
    label_w = _span([item["label"] for item in series], 24) * s
    value_w = _span(values, 28) * s
    pad = 18 * s
    left = x + label_w + pad
    right = x + w - value_w - pad
    if paired:
        left += value_w + pad
        right -= label_w + pad
    _require(pitch >= 58 * s and right - left >= 320 * s)
    low = min(values) if paired else 0
    high = max(values)
    accent = _accent(c)
    marks = []
    if not paired:
        p.line(left, top, left, bottom, c["ink"], sw=2 * s)
    for i in range(0, len(series), stride):
        cy = top + (i // stride + 0.5) * pitch
        tips = [left + (v - low) / (high - low) * (right - left) for v in values[i:i + stride]]
        if paired:
            _require(abs(tips[1] - tips[0]) >= 32 * s)
            _segment(p, tips[0], cy, tips[1], cy, c["section"], 4 * s)
        else:
            length = tips[0] - left
            _require(length >= 5 * s)
            height = min(38 * s, 0.46 * pitch)
            p.rect(left, cy - height / 2, length, height, accent if values[i] == high else c["section"])
            _verify(p, "rect", x=left, y=cy - height / 2, width=length, height=height)
            marks.append(float(p.layer[-1].get("x")) + float(p.layer[-1].get("width")))
        for j, tip in enumerate(tips):
            idx = i + j
            smaller = paired and tip == min(tips)
            if paired:
                node = _point(p, tip, cy, s, c["section"] if j == 0 else accent, hollow=j == 0)
                marks.append(float(node.get("cx")))
            label_x = x if not paired or smaller else x + w - label_w
            value_x = tip - pad - value_w if smaller else tip + pad
            _field(p, f"series.{idx}.label", series[idx]["label"],
                   [label_x, cy - 22 * s, label_w, 44 * s], 24 * s, c["text"], 500)
            _field(p, f"series.{idx}.value", str(values[idx]),
                   [value_x, cy - 23 * s, value_w, 46 * s], 28 * s, c["ink"], 700, center=True)
    return _verified_count(marks, values, left, right, low, high, s)


def _line(p, page, top, bottom, s, *, highlight_turns=False):
    x, _, w, _ = p.box
    c = p.colors
    series = page["series"]
    values = [row["value"] for row in series]
    pitch = w / len(series)
    span = _span(values, 29) * s
    _require(pitch >= max(span + 12 * s, 96 * s))
    upper, lower = top + 82 * s, bottom - 130 * s
    _require(lower - upper >= 112 * s)
    high, low = max(values), min(values)
    extent = max(high - low, high / 5)
    xs = [x + (i + 0.5) * pitch for i in range(len(values))]
    ys = [upper + (high - v) / extent * (lower - upper) for v in values]
    marks = []
    accent = _accent(c)
    focus = {len(values) - 1}
    if highlight_turns:
        # Highlight the most pronounced reversal and the maximum. Guide lines
        # use the observed chart scale, without inventing axis label values.
        turns = [i for i in range(1, len(ys)-1)
                 if (ys[i] - ys[i-1]) * (ys[i+1] - ys[i]) < 0]
        if turns:
            focus.add(max(turns, key=lambda i: min(abs(ys[i] - ys[i-1]), abs(ys[i] - ys[i+1]))))
        if high != low:
            focus.add(values.index(high))
        for j in range(5):
            y = upper + j * (lower - upper) / 4
            p.line(x, y, x + w, y, c["line"], sw=s)
    target_y = ys[-1]
    show_target = _target(page) and all(
        y == target_y or abs(y - target_y) >= 16 * s for y in ys[:-1]
    )
    labels = []
    for i, cy in enumerate(ys):
        # A straight segment attains its highest/lowest point inside the
        # padded label width at the vertex or one of the two box edges.
        dy = [(ys[j] - cy) * (span / 2 + 6 * s) / pitch
              for j in (i - 1, i + 1) if 0 <= j < len(ys)]
        above, below = -min(0, *dy), max(0, *dy)
        choices = [(above, cy - above - 64 * s), (below, cy + below + 18 * s)]
        # Prefer a common label baseline above the curve where the ink clears.
        safe = [t for offset, t in choices if offset <= 16 * s]
        _require(safe)
        if show_target:
            clear = [t for t in safe if target_y < t - 5 * s or target_y > t + 51 * s]
            show_target = bool(clear)
            safe = clear or safe
        labels.append(safe[0])

    if show_target:
        _segment(p, x, target_y, x + w, target_y, accent, 2 * s)
        p.layer[-1].set("stroke-dasharray", f"{8*s:.3f} {6*s:.3f}")
    for i in range(1, len(values)):
        plateau = values[i] == values[i - 1] == values[-1]
        _segment(p, xs[i - 1], ys[i - 1], xs[i], ys[i], accent if plateau else c["section"], 4 * s)
    for i, (cx, cy) in enumerate(zip(xs, ys)):
        node = _point(p, cx, cy, s, accent if i in focus else c["section"], hollow=True)
        marks.append(float(node.get("cy")))
        _field(p, f"series.{i}.value", str(values[i]), [cx - span / 2, labels[i], span, 46 * s],
               29 * s, c["ink"], 700, center=True)
        _field(p, f"series.{i}.label", series[i]["label"],
               [cx - pitch / 2 + 4 * s, bottom - 44 * s, pitch - 8 * s, 44 * s],
               23 * s, c["text"], 500, center=True)
    return _verified_count(marks, values, lower, upper, high - extent, high, s)


def draw(p, page, name) -> int:
    """Paint only a revalidated proposal on a fresh body layer."""
    _require(name is not None and name == propose(page) and "notes" in page)
    _require(len(p.layer) == 0 and p.cells == {})
    if name in {"signed_focus", "scenario_columns"}:
        return draw_chart_pattern(p, page, name, adaptive=True)
    x, y, w, h = p.box
    s = min(w / 1160, h / 560)
    _require(21 * s >= 16)
    notes = page["notes"]
    note_w = (w - (len(notes) - 1) * 48 * s) / len(notes)
    rows = max(_lines(n["body"], note_w * 0.94, 21 * s) for n in notes)
    body_h = (32 * rows + 8) * s
    note_y = y + h - body_h - 60 * s
    top, bottom = y + 48 * s, note_y - 18 * s
    _field(p, "unit", page["unit"], [x, y, w, 38 * s], 21 * s, p.colors["section"], 600)
    if name == "period_line":
        count = _line(p, page, top, bottom, s)
    else:
        count = _horizontal(p, page["series"], top, bottom, s, name == "paired_dumbbell")
    _notes(p, notes, note_y, note_w, body_h, s, adaptive=len(notes) == 2)
    return count
