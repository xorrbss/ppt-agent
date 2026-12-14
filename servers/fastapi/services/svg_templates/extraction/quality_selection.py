"""Local per-page review. Rendered source values never enter the review record."""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
from math import isfinite
from statistics import median
from xml.etree.ElementTree import ParseError, tostring

from defusedxml.ElementTree import fromstring

from .assets import build_assets
from .design_variants import (
    _color, _contrast, _headings, _is_text, _permissions, _text_styles, text_backdrops,
)
from .replay import replay_case
from .verification import ReplacementEvidence, verify_asset, verify_variants

_INVALID = (ValueError, KeyError, TypeError, ArithmeticError, IndexError, AttributeError, ParseError)
_LEVELS = ("tidy", "enhance")


def set_design_mode(payload, *, optimize=False):
    """Only for new framed operations. Existing operations replay their stored selectors."""
    from .bundle import SCHEMA

    improving = "ai_improve" in payload
    payload["design_mode"] = "ai" if improving else "compare" if optimize else "source"
    # AI strength controls the requested advice, never a forced page variant.
    if improving or optimize:
        payload["extraction_design_level"] = "auto"
    else:
        payload.pop("extraction_design_level", None)
    if improving or optimize or payload.get("extract_design_skill"):
        payload["extraction_schema"] = SCHEMA


def enforce_selection(payload, bundle):
    """Apply request limits to the measured result without changing source objects."""
    from .admission import _approved_page

    mode = payload["design_mode"]
    expected = None if mode == "source" else "auto"
    if (mode not in ("source", "compare", "ai")
            or (mode == "ai") != ("ai_improve" in payload)
            or (mode == "ai") != ("improvement_source" in payload)
            or payload.get("extraction_design_level") != expected
            or (bundle is not None and bundle.get("design_level") != expected)):
        raise ValueError("svg_template_design_selection_mismatch")
    if bundle is None:
        if mode == "ai":
            raise ValueError("svg_template_design_improvement_missing")
        return
    for page in bundle["pages"]:
        checks = page["checks"]
        decision = checks.get("quality_selection")
        if mode == "source":
            if decision is not None or "design" in page:
                raise ValueError("svg_template_design_selection_mismatch")
            continue
        if not decision or decision.get("selected") != page["design"]["level"]:
            raise ValueError("svg_template_design_selection_mismatch")
        level = decision["selected"]
        if level == "source":
            if page["design"]["changes"]:
                raise ValueError("svg_template_design_selection_mismatch")
            continue
        candidate = decision["candidates"].get(level, {})
        gains = [candidate.get(k) for k in ("readabilityGainMilli", "fontSizeGainMilli", "contrastGainMilli")]
        limited = mode == "ai" and payload["ai_improve"]["level"] == "tidy" and level != "tidy"
        if (not limited and decision.get("status") == "passed" and not decision.get("limits")
                and all(type(g) is int and g >= 0 for g in gains) and any(gains)
                and checks.get("source_replay", {}).get("status") == "passed"
                and checks.get("design_replay", {}).get("status") == "passed"):
            # Check the exact same permitted fields and proof used by generation.
            _approved_page(page)
            continue
        page["design"] = {"level": "source", "changes": {}, "reasons": []}
        checks.pop("design_replay", None)
        decision.update(selected="source", reason="no_safe_gain" if limited else "source_unverified")
        if not limited:
            decision["status"] = "partial"
        if "scope" in decision:
            decision["scope"].update(improvedText=0, preservedImages=0)


def _decision(payload, profile):
    from utils.hashing import canonical_json_digest

    result = {"mode": payload["design_mode"], "skillExtraction": payload.get("extract_design_skill") is True}
    if result["mode"] == "ai":
        instructions = profile.get("design_instructions") or {}
        if instructions.get("source") != "improved" or not instructions.get("text", "").strip():
            raise ValueError("svg_template_design_improvement_missing")
        result.update(level=payload["ai_improve"]["level"],
                      originDigest=payload["improvement_source"]["digest"],
                      instructionsDigest=canonical_json_digest(instructions))
    return result


def bind_decision(payload, evidence, bundle, profile):
    from services.svg_templates.frame_fonts import artifact_digest

    if evidence.get("digest") != artifact_digest({k: v for k, v in evidence.items() if k != "digest"}):
        raise ValueError("svg_template_review_evidence_mismatch")
    decision = _decision(payload, profile)
    if decision["mode"] == "ai":
        # The runtime has verified image references, observation coverage and
        # both requested improvement axes. Keep the binding, not provider prose.
        visual = (bundle or {}).get("visual_analysis") or {}
        if (not visual.get("evidence_id") or not visual.get("source_pages")
                or visual.get("source_digest") != evidence.get("source_digest")
                or visual.get("source_pages") != [p["source_page"] for p in bundle["pages"]]
                or not all(visual.get("rules", {}).get(k) for k in ("primary", "secondary"))):
            raise ValueError("svg_template_design_improvement_missing")
        decision["evidenceId"] = visual["evidence_id"]
    evidence["design_selection"] = decision
    evidence["digest"] = artifact_digest({k: v for k, v in evidence.items() if k != "digest"})


def verify_decision(payload, evidence, profile):
    from services.svg_templates.frame_fonts import artifact_digest

    expected = _decision(payload, profile)
    actual = evidence.get("design_selection") or {}
    if expected["mode"] == "ai":
        if not actual.get("evidenceId"):
            raise ValueError("svg_template_design_improvement_missing")
        expected["evidenceId"] = actual["evidenceId"]
    if (expected != actual
            or evidence.get("digest") != artifact_digest({k: v for k, v in evidence.items() if k != "digest"})):
        raise ValueError("svg_template_design_selection_mismatch")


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


def _evidence(case, structure, replacement, risks):
    """A stress failure may restrict an edit. It never passes as a successful probe."""
    if case["asset"]["unsupported"] or structure["failed"] or replacement["failed"]:
        raise ValueError
    remaining = set(structure["unverified"]) - {"office_rendering", "glyph_fit", "visual_fidelity"}
    if remaining - {"raster_content_and_crop"} or structure["status"] != ("partial" if remaining else "passed"):
        raise ValueError
    bindings = case["asset"]["bindings"]
    images = sum(b["kind"] == "image" for b in bindings)
    if bool(remaining) != bool(images):
        raise ValueError
    text = {b["object_id"] for b in bindings if b["kind"] == "text"}
    counts = replacement["counts"]
    if (not text or counts["text_slots"] != len(text) or counts["fit_unknown"]
            or counts["unsupported"] or counts["unmapped"]
            or set(replacement["unverified"]) - {"glyph_fit", "visual_fidelity", "office_rendering"}
            or set(risks) != set(replacement["cases"]) or not risks):
        raise ValueError
    for name, affected in risks.items():
        probe = replacement["cases"][name]
        if (not affected <= text or len(affected) != probe["overflow_risk"]
                or not probe["structure_preserved"] or probe["replaced"] != len(text)):
            raise ValueError
    stressed = set().union(*risks.values())
    if (counts["overflow_risk"] != sum(map(len, risks.values()))
            or replacement["status"] != ("partial" if stressed else "passed")):
        raise ValueError
    return text, stressed, images


def _editable(page, text, stressed):
    slots = {s["object_id"]: s for s in page["slots"]}
    allowed = _permissions(page, slots, [0, 0, page["width"], page["height"]])["style"]
    backdrops = dict(text_backdrops(page))
    return {k for k in (text & allowed) - stressed
            if slots[k].get("constraints", {}).get("content") == "replaceable" and backdrops.get(k)}


def _fixed_text(case, svg, editable):
    # Compare final layout as well as slot objects. A neighbour's reflow reservation
    # can change while the source object itself remains byte-for-byte identical.
    nodes = {n.get("id"): n for n in fromstring(svg, forbid_dtd=True).iter() if n.get("id")}
    return {b["object_id"]: tostring(nodes[b["slot_id"]])
            for b in case["asset"]["bindings"] if b["kind"] == "text" and b["object_id"] not in editable}


def _measure(case, values, svg, replay, editable):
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
        if (node.get("data-fit") != "ok" or not len(node)
                or sha256(value.encode()).hexdigest() != binding.get("text_hash")):
            raise ValueError
        # Measure painted spans after local fitting. Never credit a requested
        # font increase that was subsequently shrunk to fit.
        for span in node:
            if not (span.text or "").strip():
                continue
            size = float(span.attrib["font-size"])
            color = _color(span.get("fill"))
            if not isfinite(size) or size <= 0 or (key in editable and (not color or not backdrops.get(key))):
                raise ValueError
            # Frozen runs with unresolved backdrops contribute no contrast gain.
            contrast = _contrast(color, backdrops[key]) if color and backdrops.get(key) else 0
            metrics.append((key, len(span.text), contrast, size))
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
    missing = replay.get("counts", {})
    remaining = set(structure.get("unverified", [])) - {"office_rendering", "glyph_fit", "visual_fidelity"}
    for field, code, kind in (("chart_data", "chart_data", "chart"),
                              ("table_cells_and_merges", "table_cells", "table")):
        if field in remaining or missing.get(f"missing_{kind}"):
            limits.append(code)
            remaining.discard(field)
    if "raster_content_and_crop" in remaining:
        limits.append("image_crop")
        remaining.discard("raster_content_and_crop")
    if unsupported or remaining or structure.get("failed") or (structure.get("status") != "passed" and not limits):
        limits.append("structure")
    if replacement.get("status") != "passed":
        if counts.get("overflow_risk"):
            limits.append("replacement_overflow")
        if replacement.get("failed") or counts.get("fit_unknown") or not counts.get("overflow_risk"):
            limits.append("replacement")
    # A chart placeholder has no text layout. Keep incomplete replay visible
    # without presenting a chart-only failure as a source text overflow.
    missing_data = missing.get("missing_chart", 0) + missing.get("missing_table", 0)
    if replay.get("status") != "passed" and (
        not missing_data or missing.get("missing") != missing_data
        or missing.get("overflow") or missing.get("unverified")
    ):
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


def select_design(page, values, *, proof=None):
    """Rank strictly safe improvements and retain the original when evidence is incomplete."""
    from .bundle import design_case

    replay = {}
    candidates = {level: {"status": "skipped"} for level in _LEVELS}
    review = {"selected": "source", "reason": "missing_replay", "candidates": candidates}
    original = ("source", page, review, replay)
    if values is None:
        return original
    try:
        source_svg, result = replay_case(page, values, structure=page["checks"]["structure"])
        replay["source_replay"] = result
        if proof is None:
            proof = ReplacementEvidence()
            if verify_variants(page, page["asset"], proof=proof) != page["checks"]["replacement"]:
                raise ValueError
        text, stressed, images = _evidence(
            page, page["checks"]["structure"], page["checks"]["replacement"], proof.risks,
        )
        editable = _editable(page, text, stressed)
        baseline = _measure(page, values, source_svg, result, editable)
        fixed = _fixed_text(page, source_svg, editable)
        initial_ratio = _hierarchy(page, baseline)
        review["scope"] = {
            "totalText": len(text), "protectedText": len(text - editable),
            "stressRisk": len(stressed), "improvedText": 0, "preservedImages": 0,
        }
        if stressed or images:
            review["limits"] = _review_limits(page, result)
        if not editable:
            review["reason"] = "no_safe_gain"
            return original
    except _INVALID:
        replay.setdefault("source_replay", {"status": "failed", "reason": "svg_template_source_replay_failed"})
        review["reason"] = "source_unverified"
        review["limits"] = _review_limits(page, replay["source_replay"])
        return original

    winners = []
    for level in _LEVELS:
        try:
            # design_case already isolates editable objects and excludes the original SVG.
            case = design_case(page, level, editable_ids=editable)
            altered = {o["id"] for o, new in zip(page["objects"], case["objects"], strict=True) if o != new}
            if altered - editable:
                raise ValueError
            if any(a.get("reflow_box") != b.get("reflow_box") and a["object_id"] not in altered
                   for a, b in zip(page["asset"]["bindings"], case["asset"]["bindings"], strict=True)):
                raise ValueError
            if not _same_source(page, case):
                raise ValueError
            if case["objects"] == page["objects"]:
                candidates[level] = {"status": "unchanged"}
                continue
            case["table_assets"] = page["table_assets"]
            structure = verify_asset(case, case["asset"])
            svg, result = replay_case(case, values, structure=structure)
            if result["counts"] != replay["source_replay"]["counts"]:
                raise ValueError
            candidate_proof = ReplacementEvidence()
            replacement = verify_variants(case, case["asset"], proof=candidate_proof)
            if (_evidence(case, structure, replacement, candidate_proof.risks) != (text, stressed, images)
                    or not proof.preserves(candidate_proof, altered)
                    or _fixed_text(case, svg, editable) != fixed):
                raise ValueError
            if images:
                from .raster_evidence import raster_preserved
                if not raster_preserved(page, case, source_svg, svg, source_values=values):
                    raise ValueError
            metrics = _measure(case, values, svg, result, editable)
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
    # Two levels can produce exactly the same improvement. Keep the simpler
    # level for identical paints, while distinct equal-scoring edits stay manual.
    if (len(winners) == 2 and winners[0][0] == winners[1][0]
            and winners[0][2]["objects"] == winners[1][2]["objects"]):
        winners.pop()
    if not winners or (len(winners) == 2 and winners[0][0] == winners[1][0]):
        review["reason"] = "tie" if winners else "no_safe_gain"
        return original
    _, level, case, result = max(winners, key=lambda entry: entry[0])
    review["scope"]["preservedImages"] = images
    review["scope"]["improvedText"] = sum(
        a != b for a, b in zip(page["objects"], case["objects"], strict=True)
    )
    review.update(selected=level, reason="strict_gain")
    replay["design_replay"] = result
    return level, case, review, replay
