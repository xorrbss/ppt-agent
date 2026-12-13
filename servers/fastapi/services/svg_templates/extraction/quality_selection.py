"""Local per-page review. Rendered source values never enter the review record."""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
from math import isfinite
from statistics import median
from xml.etree.ElementTree import ParseError

from defusedxml.ElementTree import fromstring

from .assets import build_assets
from .design_variants import (
    _color, _contrast, _headings, _is_text, _permissions, _text_styles, text_backdrops,
)
from .replay import replay_case
from .verification import verify_asset, verify_variants

_INVALID = (ValueError, KeyError, TypeError, ArithmeticError, IndexError, AttributeError, ParseError)
_LEVELS = ("tidy", "enhance")


def _same_source(page, case):
    # Only the paint and type changes made by tidy/enhance may differ. This also
    # protects run offsets, table cells, media, nested geometry and object order.
    derived = {"objects", "asset", "table_assets", "tokens", "checks", "design", "design_changes"}
    if ({k: v for k, v in page.items() if k not in derived}
            != {k: v for k, v in case.items() if k not in derived}):
        return False
    slots = {s["object_id"]: s for s in page["slots"]}
    permissions = _permissions(page, slots, [0, 0, page["width"], page["height"]])
    for before, after in zip(page["objects"], case["objects"], strict=True):
        if before == after:
            continue
        restored = deepcopy(after)
        text = _is_text(before)
        allowed = ("text_color", "font_weight", "font_size") if text else ("fill", "stroke", "stroke_width")
        if before["id"] not in permissions["style"] or (not text and before["kind"] != "shape"):
            return False
        for old, new in zip(_text_styles(before), _text_styles(restored), strict=True):
            for key in allowed:
                if key in new:
                    if (key in ("font_size", "font_weight") and new[key] != old.get(key)
                            and before["id"] not in permissions["size"]):
                        return False
                    if key in old:
                        new[key] = old[key]
                    else:
                        del new[key]
        if restored != before:
            return False
    # The replacement-only whitespace reservation depends on the em size. It
    # is recomputed below and checked by the probes. Both source boxes stay fixed.
    derived_binding = {"style", "typography", "reflow_box"}
    for old, new in zip(page["asset"]["bindings"], case["asset"]["bindings"], strict=True):
        if ({k: v for k, v in old.items() if k not in derived_binding}
                != {k: v for k, v in new.items() if k not in derived_binding}):
            return False
    # Projection reconstructs from object changes alone. A stale or independently
    # modified SVG/binding must never be allowed to score on their behalf.
    return case["asset"] == build_assets(case)


def _measure(case, values, svg, replay, structure, replacement):
    if (structure["status"] != "passed" or case["asset"]["unsupported"]
            or replacement["status"] != "passed"):
        raise ValueError
    counts = replay["counts"]
    bindings = case["asset"]["bindings"]
    if (replay["status"] != "passed" or any(counts.get(k) for k in ("overflow", "missing", "unverified"))
            or set(values) != {b["object_id"] for b in bindings}
            or not counts.get("text") or counts.get("ok", 0) < counts["text"]):
        raise ValueError
    nodes = {n.get("id"): n for n in fromstring(svg, forbid_dtd=True).iter() if n.get("id")}
    backdrops = dict(text_backdrops(case))
    metrics = []
    for binding in bindings:
        if binding["kind"] != "text":
            continue
        key = binding["object_id"]
        value = values[key]
        node = nodes[binding["slot_id"]]
        if (node.get("data-fit") != "ok" or not backdrops.get(key) or not len(node)
                or sha256(value.encode()).hexdigest() != binding.get("text_hash")):
            raise ValueError
        # Measure painted spans after local fitting. Never credit a requested
        # font increase that was subsequently shrunk to fit.
        for span in node:
            if not (span.text or "").strip():
                continue
            size = float(span.attrib["font-size"])
            color = _color(span.get("fill"))
            if not color or not isfinite(size) or size <= 0:
                raise ValueError
            metrics.append((key, len(span.text), _contrast(color, backdrops[key]), size))
    if not metrics:
        raise ValueError
    return metrics


def _review_limits(page, replay):
    """Describe unresolved evidence without returning content, slot IDs or pixels."""
    structure = page["checks"].get("structure", {})
    replacement = page["checks"].get("replacement", {})
    counts = replacement.get("counts", {})
    limits = []
    unsupported = page.get("asset", {}).get("unsupported", [])
    if structure.get("status") != "passed" or unsupported:
        remaining = set(structure.get("unverified", [])) - {"office_rendering", "glyph_fit", "visual_fidelity"}
        crop_only = remaining == {"raster_content_and_crop"} and not structure.get("failed") and not unsupported
        limits.append("image_crop" if crop_only else "structure")
    if replacement.get("status") != "passed":
        if counts.get("overflow_risk"):
            limits.append("replacement_overflow")
        if replacement.get("failed") or counts.get("fit_unknown") or not counts.get("overflow_risk"):
            limits.append("replacement")
    if replay.get("status") != "passed":
        limits.append("source_fit")
    return limits or ["text_measurement"]


def _hierarchy(page, measured):
    """Compare the rendered title/body ratio, giving each object one vote."""
    slots = {slot["object_id"]: slot for slot in page["slots"]}
    by_id = {}
    for key, _, _, size in measured:
        by_id.setdefault(key, []).append(size)
    # Use the same source roles (including inferred headings) for both samples.
    texts = [obj for obj in page["objects"] if obj["id"] in by_id and _is_text(obj)]
    title_ids, heads = _headings(texts, slots, page)
    titles = [median(by_id[key]) for key in title_ids]
    body = [median(by_id[obj["id"]]) for obj in texts if obj["id"] not in title_ids | heads]
    return min(titles) / median(body) if titles and body else None


def _gain(baseline, measured):
    contrast = size = legibility = 0
    for old, new in zip(baseline, measured, strict=True):
        if old[:2] != new[:2] or new[2] < old[2] or new[3] < old[3]:
            raise ValueError
        # Resolving poor contrast comes before cosmetic gains on already legible text.
        legibility += round(1000 * (min(new[2], 4.5) - min(old[2], 4.5)))
        contrast += round(1000 * (new[2] - old[2]))
        size += round(1000 * (new[3] - old[3]))
    return legibility, size, contrast


def select_design(page, values):
    """Rank strictly safe improvements and retain the original when evidence is incomplete."""
    from .bundle import design_case

    replay = {}
    candidates = {level: {"status": "skipped"} for level in _LEVELS}
    review = {"selected": "source", "reason": "missing_replay", "candidates": candidates}
    original = ("source", page, review, replay)
    if values is None:
        return original
    try:
        svg, result = replay_case(page, values)
        replay["source_replay"] = result
        baseline = _measure(page, values, svg, result, page["checks"]["structure"],
                            page["checks"]["replacement"])
        initial_ratio = _hierarchy(page, baseline)
    except _INVALID:
        replay.setdefault("source_replay", {"status": "failed", "reason": "svg_template_source_replay_failed"})
        review["reason"] = "source_unverified"
        review["limits"] = _review_limits(page, replay["source_replay"])
        return original

    winners = []
    for level in _LEVELS:
        try:
            # design_case already isolates editable objects and excludes the original SVG.
            case = design_case(page, level)
            if not _same_source(page, case):
                raise ValueError
            if case["objects"] == page["objects"]:
                candidates[level] = {"status": "unchanged"}
                continue
            case["table_assets"] = page["table_assets"]
            svg, result = replay_case(case, values)
            if result["counts"] != replay["source_replay"]["counts"]:
                raise ValueError
            metrics = _measure(case, values, svg, result, verify_asset(case, case["asset"]),
                               verify_variants(case, case["asset"]))
            gain = _gain(baseline, metrics)
            if initial_ratio is not None:
                ratio = _hierarchy(page, metrics)
                if ratio is None or ratio < initial_ratio:
                    candidates[level] = {"status": "rejected", "reason": "hierarchy_regression"}
                    continue
        except _INVALID:
            candidates[level] = {"status": "rejected"}
            continue
        candidates[level] = {
            "status": "improved" if any(gain) else "unchanged",
            "readabilityGainMilli": gain[0], "fontSizeGainMilli": gain[1],
            "contrastGainMilli": gain[2],
        }
        if any(gain):
            winners.append((gain, level, case, result))
    if not winners or (len(winners) == 2 and winners[0][0] == winners[1][0]):
        review["reason"] = "tie" if winners else "no_safe_gain"
        return original
    _, level, case, result = max(winners, key=lambda entry: entry[0])
    review.update(selected=level, reason="strict_gain")
    replay["design_replay"] = result
    return level, case, review, replay
