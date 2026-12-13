"""Compare safe body layouts using semantic field IDs. All field data stays local."""

from xml.etree import ElementTree as ET

from .design_patterns import PATTERNS, structured_pattern
from .transfer_layout import Painter
from .transfer_review import _text_stats, review_body


LEGACY_POLICY = "svg-transfer-review/v2"
STRUCTURED_POLICY = "svg-transfer-review/v3"
POLICY = "svg-transfer-review/v4"
_CRITICAL = ("series.", "columns.", "rows.")


def _data_geometry(p):
    """Check the reserved text boxes of column charts and unmerged tables."""
    boxes = {}
    for node in p.layer.iter("text"):
        slot = node.get("id")
        x, y, w, h = p.bounds[slot]
        if min(w, h) <= 0:
            return "fit_unverified"
        if slot in p.cells:
            left, top, width, height = p.cells[slot]
            if (x < left - 0.01 or y < top - 0.01
                    or x + w > left + width + 0.01 or y + h > top + height + 0.01):
                return "cell_overflow"
        for left, top, right, bottom in boxes.values():
            if (min(x + w, right) - max(x, left) > 0.01
                    and min(y + h, bottom) - max(y, top) > 0.01):
                return "label_collision"
        boxes[p.bindings[slot]] = x, y, x + w, y + h

    previous = None
    count = sum(key.startswith("series.") and key.endswith(".label") for key in boxes)
    for i in range(count):
        label = boxes[f"series.{i}.label"]
        value = boxes[f"series.{i}.value"]
        center = (label[0] + label[2]) / 2
        if abs(center - (value[0] + value[2]) / 2) > 0.01 or value[3] > label[1] + 0.01:
            return "label_alignment"
        if previous is not None and center <= previous:
            return "label_order"
        previous = center
    return None


def _compare(original, target, *, legacy=False, strict=False):
    """Require readable fields, measuring the smallest painted span of each binding."""
    data = not legacy and (bool(original.cells) or any(
        k.startswith("series.") for k in original.bindings.values()
    ))
    before = _text_stats(original, count_lines=data or strict)
    after = _text_stats(target, count_lines=data or strict)
    if not before or not after:
        return "fit_unverified", {}
    if before.keys() != after.keys() or any(a[2] != after[k][2] for k, a in before.items()):
        raise ValueError("svg_transfer_design_fields")
    if [i.get("href") for i in original.layer.iter("image")] != [
        i.get("href") for i in target.layer.iter("image")
    ]:
        raise ValueError("svg_transfer_image_retention")
    if {original.bindings[k] for k in original.cells} != {target.bindings[k] for k in target.cells}:
        raise ValueError("svg_transfer_table_cell_coverage")

    larger = shorter = smaller = 0
    risk = _data_geometry(target) if data or strict else None
    data_gain = False
    floor = min(v[0] for v in before.values())
    for k, (size, spans, _) in before.items():
        new, lines, _ = after[k]
        larger += new >= size + 0.5
        shorter += lines < spans
        smaller += new + 0.01 < size
        critical = k.startswith(_CRITICAL) or k == "unit" or k.endswith(".metric")
        if k.startswith(_CRITICAL) and (new >= size + 0.5 or lines < spans):
            data_gain = True
        if (critical or strict) and (new + 0.01 < size or lines > spans):
            risk = "label_regression"
        elif new + 0.01 < max(floor, 0.95 * size):
            risk = risk or "font_regression"
    measures = {"compared": len(before), "larger": larger, "smaller": smaller, "fewer_lines": shorter}
    if not (larger or shorter) or (data and not data_gain):
        risk = risk or "no_measured_gain"
    return risk, measures


def _paint(frame, style, base, page, name, image, *, legacy, adaptive=False):
    candidate = Painter(frame, ET.Element("svg", {"viewBox": base.root.get("viewBox")}), style)
    candidate.cells = {}
    marks = None
    if page["type"] == "table":
        from .pattern_tables import draw_table_pattern

        marks = draw_table_pattern(candidate, page, name, boost_numbers=not legacy, adaptive=adaptive)
    elif page["type"] == "chart":
        from .pattern_charts import draw_chart_pattern

        marks = draw_chart_pattern(candidate, page, name, adaptive=adaptive)
    else:
        from .pattern_body import draw_body_pattern

        draw_body_pattern(candidate, page, name, image, adaptive=adaptive)
    return candidate, marks


def select_body(base, frame, style, page, detected, *, repeated_cards, image, policy=POLICY):
    """Keep the original and the previous reviewed body as independent alternatives."""
    if policy not in (LEGACY_POLICY, STRUCTURED_POLICY, POLICY):
        raise ValueError("svg_transfer_design_review")
    legacy = policy == LEGACY_POLICY
    incumbent, previous = review_body(
        base, frame, style, page, detected, repeated_cards=repeated_cards,
        count_lines=not legacy and page["type"] in ("chart", "table"),
    )
    attempts = []
    choice, selected = base, "original"
    if incumbent is not base:
        reason, measures = _compare(base, incumbent, legacy=legacy)
        attempts.append({"pattern": previous["selected"], "reason": reason or "eligible", **measures})
        if not reason:
            choice, selected = incumbent, previous["selected"]
    elif previous.get("candidate"):
        attempts.append({"pattern": previous["candidate"], "reason": previous["reason"]})

    name = structured_pattern(page, detected, repeated_cards=repeated_cards)
    if name:
        try:
            trial, marks = _paint(frame, style, base, page, name, image, legacy=legacy)
        except ValueError as exc:
            if str(exc) not in {"svg_pattern_ineligible", "svg_transfer_outside_body"}:
                raise
            attempts.append({"pattern": name, "reason": "layout_ineligible"})
        else:
            reason, measures = _compare(base, trial, legacy=legacy)
            if not reason and choice is not base:
                reason, delta = _compare(choice, trial, legacy=legacy)
                # A frozen v2 table could add bars without enlarging its labels.
                if legacy and reason == "no_measured_gain" and page["type"] == "table" and not delta["smaller"]:
                    reason = None
            if marks is not None:
                measures["verified_bars"] = marks
            attempts.append({"pattern": name, "reason": reason or "eligible", **measures})
            if not reason:
                choice, selected = trial, name

    # Challenge only the winning structured composition. Do not trade any
    # existing field's readability or verified marks for a gain elsewhere.
    adaptive = None
    if policy == POLICY and selected == name and attempts[-1]["reason"] == "eligible" and name in {
        "metric_table", "balance_table", "trend_focus", "signed_focus", "metric_rows",
    }:
        try:
            trial, count = _paint(frame, style, base, page, name, image, legacy=False, adaptive=True)
        except ValueError as exc:
            if str(exc) not in {"svg_pattern_ineligible", "svg_transfer_outside_body"}:
                raise
            adaptive = {"reason": "layout_ineligible"}
        else:
            reason, delta = _compare(choice, trial, strict=True)
            if count != attempts[-1].get("verified_bars"):
                reason = "mark_regression"
            adaptive = {"reason": reason or "selected", **delta}
            if not reason:
                choice = trial

    if choice is not incumbent:
        base.root.remove(incumbent.layer)
        base.root.append(choice.layer)
        choice.root = base.root
    decision = {
        "selected": selected,
        "attempts": attempts,
        "reason": "selected"
        if selected != "original"
        else (attempts[-1]["reason"] if attempts else "no_candidate"),
    }
    if adaptive is not None:
        decision["adaptive"] = adaptive
    if selected in PATTERNS:
        decision["purpose"] = PATTERNS[selected].purpose
    return choice, decision
