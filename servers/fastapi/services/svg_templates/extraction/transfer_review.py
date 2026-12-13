"""Compare a content-specific layout with the validated baseline before adopting it."""

from xml.etree import ElementTree as ET

from .design_variants import _contrast, _mix
from .table_rules import summary_rows as _totals
from .transfer_data import _lines, _ratios, _require, _table_geometry, _width
from .transfer_layout import Painter

POLICY = "svg-transfer-review/v1"


def _treatment(page, detected, repeat):
    """Only propose comparisons that have a concrete advantage over the baseline."""
    kind = page["type"]
    if kind == "chart" and page.get("visual", "auto") == "auto":
        if detected == "dumbbell" and len(page["notes"]) <= 2:
            return "paired_columns"
        if detected == "line" and len(page["notes"]) <= 3:
            return "time_columns"
    if kind == "table" and not page.get("merges"):
        if _totals(page):
            return "ruled_totals"
        if len(page["rows"]) >= 2 and len({r[0] for r in page["rows"]}) == len(page["rows"]):
            return "row_keys"
    if kind == "flow" and 2 <= len(page["items"]) <= 4:
        return "linked_steps"
    if kind == "cards" and 2 <= len(page["items"]) <= 4:
        if repeat:
            return "metric_rows"
        if len(page["items"]) == 3 and page["items"][0]["metric"] in page["lead"]:
            return "lead_metric"
    return None


def _insights(p, notes, x, y, w, h, s, *, wide):
    c = p.colors
    _require(1 <= len(notes) <= (2 if wide else 3), "note_capacity")
    inset = 21 * s
    dx, dy = (w / len(notes), h) if wide else (w, h / len(notes))
    inner = dx - 2 * inset
    if wide:
        p.rect(x, y, w, h, c["soft"])
    else:
        p.line(x, y, x, y + h, c["line"], sw=1.6 * s)
    for i, note in enumerate(notes):
        title, body = note["title"], note["body"]
        th = 35 * s * _lines(title, inner, 25 * s)
        bh = 28 * s * _lines(body, inner, 20 * s)
        _require(th + bh + 22 * s <= dy, "note_capacity")
        tx, ty = x + inset, y + (dy - th - bh - 10 * s) / 2
        if i:
            if wide:
                p.line(x, y + inset, x, y + h - inset, c["line"], sw=1.5 * s)
            else:
                p.line(tx, y, tx + inner, y, c["line"], sw=1.3 * s)
        if not wide:
            p.rect(tx, ty - 13 * s, 38 * s, 4 * s, c["accent"])
        p.text(f"notes.{i}.title", title, [tx, ty, inner, th], 25 * s, color=c["section"], weight=700)
        p.text(f"notes.{i}.body", body, [tx, ty + th + 10 * s, inner, bh], 20 * s, color=c["text"])
        if wide:
            x += dx
        else:
            y += dy


def _columns(p, page, paired):
    x, y, w, h = p.box
    c = p.colors
    s = min(w / 1160, h / 560)
    wide = paired
    side = 0.34 * w
    plot = w if wide else w - side - 30 * s
    chart_h = h - 172 * s if wide else h
    if wide:
        _insights(p, page["notes"], x, y + h - 152 * s, w, 152 * s, s, wide=wide)
    else:
        _insights(p, page["notes"], x + w - side, y, side, h, s, wide=wide)
    p.rect(x, y + 14 * s, 24 * s, 4 * s, c["accent"])
    p.text(
        "unit",
        page["unit"],
        [x + 36 * s, y, plot - 36 * s, 32 * s],
        19 * s,
        weight=600,
        color=c["section"],
    )
    labels = [r["label"] for r in page["series"]]
    values = [r["value"] for r in page["series"]]
    ratios = _ratios(values)
    _require(min(ratios) >= 0, "sign")
    n = len(labels)
    gray = _mix(c["section"], c["paper"], 0.54)
    if paired:
        _require(
            _contrast(gray, c["section"]) >= 2 and _contrast(gray, c["paper"]) >= 2, "pair_contrast"
        )
    colors = [
        (gray if i % 2 == 0 else c["section"]) if paired else c["accent"] if i == n - 1 else c["section"]
        for i in range(n)
    ]
    pitch = plot / n
    gap = pitch * 0.11 if paired else 0
    label_w = pitch - 2 * gap - 4 * s
    # Leave room for the ascender and descender at the requested size, including
    # Korean week labels. A tighter line box can force a smaller font even when
    # the bars have ample room to move up.
    lh = max(_lines(t, label_w, 20 * s) for t in labels) * 30 * s
    label_top = y + chart_h - lh
    top = y + 88 * s
    bottom = label_top - 14 * s
    _require(label_w >= 62 * s and bottom - top >= 160 * s, "chart_capacity")
    unit = bottom - top
    zero = bottom
    bar = pitch * (0.71 if paired else 0.57)
    for i in range(1, 4):
        gy = top + (bottom - top) * i / 4
        if abs(gy - zero) > 18 * s:
            p.line(x, gy, x + plot, gy, c["line"], sw=s)
    for i, v in enumerate(values):
        cx = x + (i + 0.5) * pitch + (gap if i % 2 == 0 else -gap)
        end = zero - ratios[i] * unit
        if i and paired and i % 2 == 0:
            p.line(x + i * pitch, y + 44 * s, x + i * pitch, label_top + lh, c["line"], sw=1.1 * s)
        if v:
            _require(abs(zero - end) >= 0.0001, "series range")
            p.rect(cx - bar / 2, min(end, zero), bar, abs(zero - end), colors[i])
        vy = end - 43 * s
        p.text(
            f"series.{i}.value",
            str(v),
            [cx - label_w / 2, vy, label_w, 40 * s],
            26 * s,
            weight=700,
            align="center",
            color=c["ink"],
        )
        p.text(
            f"series.{i}.label",
            labels[i],
            [cx - label_w / 2, label_top, label_w, lh],
            20 * s,
            align="center",
            color=c["text"],
        )
    p.line(x, zero, x + plot, zero, c["ink"], sw=2 * s)


def _statement(p, page, rule):
    x, y, w, h = p.box
    s = min(w / 1160, h / 560)
    cells, numeric, xs, ys, pad, font = _table_geometry(page, x, y, w, h, s)
    totals = _totals(page)
    c = p.colors
    # Raise the type scale only where the whole role can remain on one line.
    sizes = {}
    for i, j, nr, nc, value in cells:
        role = "head" if not i else "stub" if not j else "body"
        base = font + (2 * s if not i else 0)
        target = {"head": 24, "stub": 30 if not rule else 25, "body": 26 if not rule else 24}[role] * s
        capacity = (xs[j + nc] - xs[j] - 2 * pad) / max(0.1, _width(value) * 1.05)
        vertical = (ys[i + nr] - ys[i] - pad) / 1.55
        sizes[role] = max(base, min(sizes.get(role, target), capacity, vertical))

    for i, j, nr, nc, value in cells:
        x, y = xs[j], ys[i]
        w, h = xs[j + nc] - x, ys[i + nr] - y
        head, stub, total = not i, not j, i in totals
        role = "head" if head else "stub" if stub else "body"
        size = sizes[role]
        weight = 700 if head or stub or total else 400
        color = c["section"] if head or stub or total else c["text"]
        align = "right" if numeric[j] and nc == 1 else "left"
        inset = pad / 3
        bottom = inset
        if rule:
            p.rect(x, y, w, h, c["soft"] if total else c["paper"])
            if head:
                p.rect(x, y, w, 4 * s, c["accent"] if stub else c["ink"])
            else:
                strong = i == 1 or total
                p.rect(x, y, w, (2 if strong else 1) * s, c["section" if strong else "line"])
            if i + nr == len(ys) - 1:
                p.rect(x, y + h - 2 * s, w, 2 * s, c["ink"])
        else:
            if stub:
                p.rect(x, y, w, h, c["ink"] if head or total else c["section"])
                color = c["paper"]
                if head:
                    p.rect(x, y, w, 5 * s, c["accent"])
                elif not total:
                    p.rect(x + pad, y, w - 2 * pad, s, c["muted"])
            else:
                p.rect(x, y, w, h, c["soft"] if head or total else c["paper"])
                if i:
                    p.rect(x, y, w, (2 if total else 1) * s, c["ink" if total else "line"])
                if i + nr == len(ys) - 1:
                    p.rect(x, y + h - 2 * s, w, 2 * s, c["section"])
        key = f"columns.{j}" if head else f"rows.{i - 1}.{j}"
        p.text(
            key,
            value,
            [x + pad, y + inset, w - 2 * pad, h - inset - bottom],
            size,
            color=color,
            weight=weight,
            align=align,
        )
        slot = next(slot for slot, field in p.bindings.items() if field == key)
        p.cells[slot] = [x, y, w, h]


class _Region:
    def __init__(self, painter, box):
        self.p = painter
        self.x, self.y, self.w, self.h = box
        self.c = painter.colors
        _, _, w, h = painter.box
        self.u = min(w / 1180, h / 570)

    def box(self, x, y, w, h):
        return [self.x + x * self.w, self.y + y * self.h, w * self.w, h * self.h]

    def part(self, *coords):
        return _Region(self.p, self.box(*coords))

    def fill(self, color, *coords):
        self.p.rect(*self.box(*coords), self.c[color])

    def rule(self, x, y, end_x, end_y, color="line", width=1):
        self.p.line(
            *self.box(x, y, 0, 0)[:2],
            *self.box(end_x, end_y, 0, 0)[:2],
            self.c[color],
            sw=width * self.u,
        )

    def field(
        self, i, item, name, coords, size, color="text", weight=400, anchor="middle", align="left"
    ):
        if name == "ordinal":
            key, value = f"ordinal.{i}", f"{i + 1:02d}"
        else:
            key, value = f"items.{i}.{name}", item[name]
        self.p.text(
            key,
            value,
            self.box(*coords),
            size * self.u,
            color=self.c[color],
            weight=weight,
            anchor=anchor,
            align=align,
        )


def _steps(area, items):
    count = len(items)
    area.rule(0.04 / count, 0.225, 1 - 0.04 / count, 0.225, "section", 1.5)
    for j, (i, item) in enumerate(items):
        col = area.part(j / count, 0, 1 / count, 1)
        col.p.circle(
            col.x + col.w * 0.10, col.y + col.h * 0.225, min(6 * col.u, col.h * 0.025), col.c["accent"]
        )
        col.field(i, item, "ordinal", (0.045, 0.078, 0.135, 0.12), 19, "section", 700)
        col.field(i, item, "title", (0.19, 0.078, 0.765, 0.12), 25, "ink", 800)
        col.field(i, item, "metric", (0.045, 0.26, 0.91, 0.145), 37, "section", 800)
        col.field(i, item, "body", (0.045, 0.46, 0.89, 0.315), 21, anchor="top")
        col.rule(0.045, 0.816, 0.955, 0.816)
        col.field(i, item, "detail", (0.045, 0.84, 0.91, 0.115), 18, "section", 700)


def _feature(area, items):
    i, item = items[0]
    hero = area.part(0, 0.03, 0.415 if len(items) > 1 else 1, 0.94)
    hero.fill("section", 0, 0, 1, 1)
    hero.field(i, item, "ordinal", (0.075, 0.06, 0.12, 0.09), 22, "highlight", 800)
    hero.field(i, item, "title", (0.206, 0.06, 0.72, 0.09), 26, "paper", 700)
    hero.field(i, item, "metric", (0.075, 0.228, 0.855, 0.193), 61, "paper", 800)
    hero.field(i, item, "body", (0.075, 0.485, 0.85, 0.262), 23, "paper", anchor="top")
    hero.rule(0.075, 0.81, 0.925, 0.81, "highlight")
    hero.field(i, item, "detail", (0.075, 0.833, 0.85, 0.105), 19, "highlight", 700)
    side = area.part(0.46, 0.03, 0.54, 0.94)
    n = len(items) - 1
    for j, (i, item) in enumerate(items[1:]):
        row = side.part(0, j / n, 1, 1 / n)
        if j:
            row.rule(0, 0, 1, 0)
        row.field(i, item, "ordinal", (0, 0.075, 0.075, 0.25), 19, "section", 700)
        row.field(i, item, "title", (0.085, 0.075, 0.49, 0.25), 23, "ink", 800)
        row.field(i, item, "metric", (0.59, 0.06, 0.41, 0.28), 30, "section", 800, align="right")
        row.field(i, item, "body", (0.085, 0.36, 0.915, 0.375), 19)
        row.field(i, item, "detail", (0.085, 0.75, 0.915, 0.2), 19, "section", 700)


def _comparison(area, items):
    n = len(items)
    band = area.part(0, 0.045, 1, 0.91)
    band.fill("soft", 0.243, 0, 0.192, 1)
    band.rule(0, 0, 1, 0, "section", 2)
    for j, (i, item) in enumerate(items):
        row = band.part(0, j / n, 1, 1 / n)
        row.rule(0, 1, 1, 1)
        row.field(i, item, "ordinal", (0.005, 0.33, 0.042, 0.34), 19, "section", 700, align="center")
        row.field(i, item, "title", (0.06, 0.12, 0.17, 0.76), 22, "ink", 800)
        row.field(i, item, "metric", (0.254, 0.12, 0.17, 0.76), 30, "section", 800, align="center")
        row.field(i, item, "body", (0.46, 0.1, 0.335, 0.8), 19)
        row.field(i, item, "detail", (0.823, 0.12, 0.17, 0.76), 19, "section", 700)


def _text_stats(p, *, count_lines=False):
    result = {}
    for node in p.layer.iter("text"):
        key = p.bindings[node.get("id")]
        spans = [span for span in node.iter("tspan") if span.text]
        if not spans or node.get("data-fit") != "ok" or key in result:
            return None
        # One baseline can contain several font runs. Preserve v1 span accounting.
        lines = len(spans)
        if count_lines:
            baselines = {span.get("y") for span in spans}
            if None in baselines:
                return None
            lines = len(baselines)
        size = min(float(span.get("font-size")) for span in spans)
        result[key] = (size, lines, "".join(node.itertext()))
    return result


def _decision(base, candidate, treatment, *, count_lines=False):
    """Require source equivalence and a readable treatment. Never reward extra graphics."""
    before = _text_stats(base, count_lines=count_lines)
    after = _text_stats(candidate, count_lines=count_lines)
    if not before or not after:
        return "fit_unverified"
    if before.keys() != after.keys() or any(v[2] != after[k][2] for k, v in before.items()):
        raise ValueError("svg_transfer_design_fields")
    if min(v[0] for v in after.values()) + 0.01 < min(v[0] for v in before.values()):
        return "font_floor"
    # A chart must not trade smaller marks or more wrapping for a new shape.
    for key, (size, lines, _) in before.items():
        if key.startswith(("series.", "columns.", "rows.")):
            if after[key][0] + 0.01 < size or after[key][1] > lines:
                return "label_regression"
    if treatment == "time_columns" and not any(
        after[k][0] > v[0] + 0.5
        for k, v in before.items()
        if k.startswith("series.") and k.endswith(".value")
    ):
        return "no_label_gain"
    return "selected"


def review_body(base, frame, style, page, detected, *, repeated_cards=False, count_lines=False):
    treatment = _treatment(page, detected, repeated_cards)
    if not treatment:
        return base, {"selected": "original", "reason": "no_candidate"}
    # Keep the original painter untouched until the candidate passes.
    scratch = ET.Element("svg", {"viewBox": base.root.get("viewBox")})
    candidate = Painter(frame, scratch, style)
    candidate.cells = {}
    try:
        if treatment in ("time_columns", "paired_columns"):
            _columns(candidate, page, treatment == "paired_columns")
        elif treatment in ("ruled_totals", "row_keys"):
            _statement(candidate, page, treatment == "ruled_totals")
        else:
            layout = {"linked_steps": _steps, "metric_rows": _comparison, "lead_metric": _feature}[
                treatment
            ]
            layout(_Region(candidate, candidate.box), list(enumerate(page["items"])))
    except ValueError as exc:
        if str(exc) != "svg_transfer_outside_body" and not str(exc).startswith(
            "Invalid or overfull transfer data:"
        ):
            raise
        return base, {
            "selected": "original",
            "candidate": treatment,
            "reason": "insufficient_space_or_contrast",
        }
    reason = _decision(base, candidate, treatment, count_lines=count_lines)
    if reason != "selected":
        return base, {"selected": "original", "candidate": treatment, "reason": reason}
    base.root.remove(base.layer)
    base.root.append(candidate.layer)
    candidate.root = base.root
    return candidate, {"selected": treatment, "reason": reason}
