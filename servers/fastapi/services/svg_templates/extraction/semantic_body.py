"""Body candidates for contiguous schedules and three-way comparisons."""

import re

from .transfer_data import _width


_FIELDS = {"title", "metric", "body", "detail"}
_SCHEDULE = "duration_schedule"
_FIGURES = "figure_comparison"
_TOPICS = "topic_comparison"
_INVALID = "svg_transfer_ineligible_semantic_body"
_PERIOD = re.compile(
    r"([1-9][0-9]{0,2})\s*(?:(주차?|개월|월)\s*)?"
    r"(?:[~～–—-]\s*([1-9][0-9]{0,2})\s*(주차?|개월|월))?"
)


def _durations(items):
    """Inclusive intervals in source order. Never infer a missing unit or gap."""
    unit = previous = None
    spans = []
    for item in items:
        match = _PERIOD.fullmatch(item["metric"].strip())
        if not match:
            return None
        start, first_unit, end, last_unit = match.groups()
        current = last_unit or first_unit
        if not current or (first_unit and first_unit != current):
            return None
        lo, hi = int(start), int(end or start)
        if hi < lo or (current == "월" and hi > 12):
            return None
        if previous is not None and (current != unit or lo != previous + 1):
            return None
        spans.append(hi - lo + 1)
        unit, previous = current, hi
    return spans


def propose(page, *, repeated=False):
    if not isinstance(page, dict) or page.get("type") not in ("flow", "cards"):
        return None
    items = page.get("items")
    if not isinstance(items, list) or not 2 <= len(items) <= 6:
        return None
    for item in items:
        if not isinstance(item, dict) or item.keys() != _FIELDS or not all(
            isinstance(v, str) and v.strip() and len(v) <= 4096 for v in item.values()
        ):
            return None
    if _durations(items):
        return _SCHEDULE
    if page["type"] != "cards" or len(items) != 3:
        return None
    metrics = [item["metric"].strip() for item in items]
    # One standalone duration can be a KPI alongside unrelated quantities.
    periods = [match for m in metrics if (match := _PERIOD.fullmatch(m))]
    if sum(bool(m[2] or m[4]) for m in periods) >= 2 or any(m[3] for m in periods):
        return None
    if not repeated and all(re.search(r"\d", m) and _width(m) <= 8 for m in metrics):
        return _FIGURES
    return _TOPICS


def _schedule(p, items, u):
    x, y, w, h = p.box
    c = p.colors
    spans = _durations(items)
    pitch = h / len(items)
    left = x + .66 * w
    step = .33 * w / sum(spans)
    if min(spans) * step < 8 * u:
        raise ValueError(_INVALID)
    top, bottom = y + .025 * h, y + .975 * h
    if sum(spans) <= 24:
        for tick in range(1, sum(spans)):
            position = left + step * tick
            p.line(position, top, position, bottom, c["line"], sw=.7*u)
    p.line(left, top, left, bottom, c["line"], sw=u)
    offset = 0
    for i, (item, span) in enumerate(zip(items, spans)):
        key = f"items.{i}."
        row = y + i * pitch
        if i:
            p.line(x, row, x + .63 * w, row, c["line"], sw=u)
        p.text(f"ordinal.{i}", f"{i+1:02d}", [x, row, .045*w, pitch],
               20*u, weight=700, color=c["section"])
        p.text(key + "title", item["title"], [x+.05*w, row+.06*pitch, .17*w, .45*pitch],
               25*u, weight=700, color=c["ink"], anchor="bottom")
        p.text(key + "metric", item["metric"], [x+.05*w, row+.53*pitch, .17*w, .4*pitch],
               22*u, weight=700, color=c["section"], anchor="top")
        p.text(key + "body", item["body"], [x+.235*w, row+.04*pitch, .40*w, .56*pitch],
               20*u, anchor="bottom")
        p.text(key + "detail", item["detail"], [x+.235*w, row+.64*pitch, .40*w, .33*pitch],
               20*u, color=c["muted"], anchor="top")
        start = left + offset * step
        offset += span
        end = left + offset * step
        p.line(end, top, end, bottom, c["line"], sw=u)
        mid = row + pitch / 2
        p.line(left, mid, x+.99*w, mid, c["line"], sw=u)
        color = c["section"]
        if i == len(items) - 1:
            from .design_variants import _contrast

            if _contrast(c["paper"], c["accent"]) >= 2:
                color = c["accent"]
        p.rect(start, mid-12*u, end-start, 24*u, color)
        bar = p.layer[-1]
        if (abs(float(bar.get("x")) - start) > .001
                or abs(float(bar.get("width")) / step - span) > .001):
            raise ValueError(_INVALID)
    return len(spans)


def _comparison(p, items, u, figures):
    x, y, w, h = p.box
    c = p.colors
    pitch = w / 3
    width = .88 * pitch
    # Parallel columns share baselines. The source order carries no causal arrows.
    for i, item in enumerate(items):
        key = f"items.{i}."
        left = x + (i + .06) * pitch
        if i:
            edge = x + i * pitch
            p.line(edge, y+.06*h, edge, y+.94*h, c["line"], sw=u)
        p.text(f"ordinal.{i}", f"{i+1:02d}", [left, y+.04*h, .16*width, .09*h],
               21*u, weight=700, color=c["section"])
        p.line(left+.17*width, y+.085*h, left+width, y+.085*h, c["line"], sw=1.5*u)
        if figures:
            p.text(key+"metric", item["metric"], [left, y+.16*h, width, .16*h],
                   54*u, weight=800, color=c["section"])
            p.text(key+"title", item["title"], [left, y+.33*h, width, .11*h],
                   27*u, weight=700, color=c["ink"])
        else:
            p.text(key+"title", item["title"], [left, y+.16*h, width, .14*h],
                   34*u, weight=800, color=c["ink"])
            p.text(key+"metric", item["metric"], [left, y+.31*h, width, .13*h],
                   29*u, weight=700, color=c["section"])
        p.text(key+"body", item["body"], [left, y+.47*h, width, .29*h],
               22*u, anchor="top")
        p.line(left, y+.79*h, left+width, y+.79*h, c["line"], sw=u)
        p.text(key+"detail", item["detail"], [left, y+.82*h, width, .14*h],
               21*u, color=c["muted"], anchor="top")
    return 0


def draw(p, page, name):
    if not name or name not in (propose(page), propose(page, repeated=True)):
        raise ValueError(_INVALID)
    if not p.box or p.cells:
        raise ValueError(_INVALID)
    _, _, w, h = p.box
    u = min(w / 1180, h / 570)
    if u <= 0:
        raise ValueError(_INVALID)
    if name == _SCHEDULE:
        return _schedule(p, page["items"], u)
    return _comparison(p, page["items"], u, name == _FIGURES)
