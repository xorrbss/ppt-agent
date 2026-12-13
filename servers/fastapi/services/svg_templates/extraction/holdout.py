"""Offline, content-only prediction of recurring page anchors and style fields."""

from collections import Counter, defaultdict
from hashlib import sha256
import json
from math import isfinite


_AXES = (("left", "center", "right"), ("top", "middle", "bottom"))
_STYLE = (
    "fill", "stroke", "stroke_width", "font_family", "font_size",
    "font_weight", "text_color", "opacity", "rotation",
)
_TOLERANCE = 0.01
_FIELDS = _AXES + tuple((field,) for field in _STYLE)


def _slots(objects: list[dict]) -> list[tuple]:
    # Indistinguishable items share a prediction. Never break ties by z order.
    keys = [
        (
            obj["kind"], (obj.get("chars") or 0).bit_length(),
            obj.get("rows") or 0, obj.get("cols") or 0, bool(obj.get("merged")),
        )
        for obj in objects
    ]
    counts = Counter(keys)
    return [(*key, counts[key]) for key in keys]


def _positions(objects: list[dict], reverse=False) -> list[tuple]:
    """Within-kind occurrence counts are known without the target style or coordinates."""
    seen = Counter()
    result = []
    for obj in reversed(objects) if reverse else objects:
        kind = obj["kind"]
        seen[kind] += 1
        result.append((kind, seen[kind]))
    return list(reversed(result)) if reverse else result


def _measure(page: dict, obj: dict) -> dict:
    values = {}
    x, y, w, h = obj["box"]
    for names, start, size, extent in (
        (_AXES[0], x, w, page["width"]),
        (_AXES[1], y, h, page["height"]),
    ):
        if extent > 0 and all(isfinite(v) for v in (start, size, extent)):
            for i, name in enumerate(names):
                values[name] = (start + size * i / 2) / extent
    style = obj.get("style") or {}
    for field in _STYLE:
        value = style.get(field)
        if isinstance(value, str) and value.strip():
            values[field] = value.strip().casefold()
        elif isinstance(value, (int, float)) and isfinite(value):
            values[field] = round(float(value), 2)
    return values


def _fit(train: list[dict], keys=_slots, *, positional=False) -> dict:
    support = Counter()
    votes = defaultdict(Counter)
    for page in train:
        objects = page["objects"]
        grouped = {}
        for slot, obj in zip(keys(objects), objects):
            observed = {
                (field, value if field in _STYLE else round(value, 2))
                for field, value in _measure(page, obj).items()
            }
            grouped.setdefault(slot, observed).intersection_update(observed)
        for slot, common in grouped.items():
            support[slot] += 1
            # At most one vote per page. Conflicting or absent values abstain.
            for field, value in common:
                votes[slot, field][value] += 1

    rules = {}
    for slot, total in support.items():
        if total < (4 if positional else 2):
            continue
        rule = {}
        for fields in _FIELDS:
            best = total * 2 // 3 if positional else total // 2
            winner = None
            for field in fields:
                for value, n in votes[slot, field].items():
                    if n > best:
                        best = n
                        winner = (field, value)
            if winner is not None:
                rule[winner[0]] = winner[1]
        if rule:
            rules[slot] = rule
    return rules


def _metrics(counts: Counter) -> dict:
    measured, predicted, matched = (counts[k] for k in ("measured", "predicted", "matched"))
    return {
        "measured": measured, "predicted": predicted, "matched": matched,
        "coverage": round(predicted / measured, 4) if measured else None,
        "accuracy": round(matched / predicted, 4) if predicted else None,
        "match_rate": round(matched / measured, 4) if measured else None,
    }


def _combine(primary, first, last):
    prediction = dict(primary)
    for fields in _FIELDS:
        if any(field in prediction for field in fields):
            continue
        alternatives = {(field, rule[field]) for rule in (first, last) for field in fields if field in rule}
        if len(alternatives) == 1:
            prediction.update(alternatives)
    return prediction


def _score(test, rules, positions=None):
    alignment, style = Counter(), Counter()
    for page in test:
        objects = page["objects"]
        predictions = [rules.get(slot, {}) for slot in _slots(objects)]
        if positions:
            start, end = positions
            predictions = [
                _combine(base, start.get(front, {}), end.get(back, {}))
                for base, front, back in zip(predictions, _positions(objects), _positions(objects, True), strict=True)
            ]
        for obj, rule in zip(objects, predictions):
            actual = _measure(page, obj)
            for axis in _AXES:
                if axis[0] not in actual:
                    continue
                alignment["measured"] += 1
                for field in axis:
                    if field in rule:
                        alignment["predicted"] += 1
                        alignment["matched"] += abs(actual[field] - rule[field]) <= _TOLERANCE
                        break
            for field in _STYLE:
                if field in actual:
                    style["measured"] += 1
                    if field in rule:
                        style["predicted"] += 1
                        style["matched"] += actual[field] == rule[field]

    return _metrics(alignment), _metrics(style)


def validate_holdout(pages: list[dict], *, count: int | None = None) -> dict:
    """Hold out evenly spaced index midpoints. No page content influences the split."""
    size = len(pages)
    if count is None:
        count = max(1, round(size / 5)) if size >= 2 else 0
    if type(count) is not int or not 0 <= count <= max(0, size - 1):
        raise ValueError("invalid_holdout_count")
    indices = {(2 * i + 1) * size // (2 * count) for i in range(count)}
    train = [page for i, page in enumerate(pages) if i not in indices]
    test = [pages[i] for i in sorted(indices)]
    if len({page["source_page"] for page in pages}) != size:
        raise ValueError("duplicate_source_page")
    rules = _fit(train)
    digest = sha256(json.dumps(sorted(rules.items()), sort_keys=True).encode()).hexdigest()
    alignment, style = _score(test, rules)
    positions = (_fit(train, _positions, positional=True),
                 _fit(train, lambda objects: _positions(objects, True), positional=True))
    order_alignment, order_style = _score(test, rules, positions)
    return {
        "train_source_pages": [page["source_page"] for page in train],
        "test_source_pages": [page["source_page"] for page in test],
        "status": (
            "insufficient_pages" if len(train) < 2 else
            "no_holdout" if not test else
            "no_predictions" if not (alignment["predicted"] or style["predicted"]) else
            "measured"
        ),
        "provenance": {
            "split": "index_midpoints", "fit": "train_only", "rules_sha256": digest,
            "rule_count": len(rules),
            "inputs": ["kind", "chars_bit_length", "rows", "cols", "merged", "multiplicity"],
            "support": "strict majority of matching training pages, minimum two",
        },
        "alignment": {**alignment, "axis_tolerance_fraction": _TOLERANCE},
        "style": style,
        "with_source_order": {
            "alignment": order_alignment, "style": order_style,
            "requires": "within-kind order from the source, not a content-only prediction",
            "support": "more than two thirds of four or more training pages, abstain on conflict",
            "order_rules_sha256": sha256(json.dumps(
                [sorted(r.items()) for r in positions], sort_keys=True
            ).encode()).hexdigest(),
        },
        "limits": [
            "One normalized anchor per object axis. No visual or rendering assessment.",
            "Only observed style fields scored. Numbers rounded to two decimals.",
            "Unseen and singleton slots abstain and remain in measured denominators.",
        ],
    }
