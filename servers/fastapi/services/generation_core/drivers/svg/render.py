"""Turn one author attempt's SVG into a measured, quality-scored page: the
``render_svg_with_metrics`` call, PNG write, quality-dict assembly (including
the canonical ``sourceImages`` omitted check), and validation-error handling
that decides whether the deck's attempt ``while`` loop retries or terminates.

Split out of ``services/svg_presentation_generate.py`` (P0 split, see
``docs/generation-core-architecture-20260925.md``); ``collect.py`` calls
:func:`attempt_render` once per author attempt and interprets the ``RETRY``
sentinel by continuing its own loop.
"""
from __future__ import annotations

import asyncio
import functools
import json
import math

from services.svg_templates.selection_material import template_package
from services.svg_templates.glyph_fallback import effective_template_font_manifest
from services.authored_checkpoint_errors import AuthoredStageError
from services.generation_core.drivers.svg.attempt_cause import static_cause
from services.generation_core.drivers.svg.local_page_repair import remeasure_incomplete
from services.generation_core.drivers.svg.repair_hint_v2 import repair_hint_v2_policy
from services.svg_presentation_checkpoint import _required_numeric_claims
from utils.hashing import sha256_hex

RETRY = object()
#: Returned by a trial measurement (``local_trial=True``) whose candidate did not pass every
#: check: the caller restores the page as it was and continues its own path.
LOCAL_TRIAL_FAILED = object()
_NATIVE_BOUND_TRIAL = "native_bound"


def _native_record_binds(payload, svg) -> bool:
    from services.generation_core.drivers.svg.native_declarations import bound_declarations

    return bound_declarations(payload, svg)[1]


def _native_source_content(request, index, count, content):
    source_pages = getattr(request, "slides_markdown", None)
    return source_pages[index] if source_pages and len(source_pages) == count else content


def _apply_preserved_v5_chart_quality(quality, payload, svg, content, *, revision, render_capture,
                                      pt_per_px=None, request=None, paint_deferred=False, paint_probe=None):
    """Add final declared-chart evidence without replacing preservation gates.

    ``paint_deferred``: the render pass captured without a witness manifest,
    so chart paint stays ``pending`` for post-publication verification.
    """
    from services.generation_core.drivers.svg.native_declarations import bound_declarations
    from services.generation_core.drivers.svg.native_requirements import (
        REQUIREMENTS_VERSION_V5, apply_requested_native_quality,
    )
    if revision != REQUIREMENTS_VERSION_V5:
        return
    declarations, _current = bound_declarations(payload, svg)
    if not declarations or not any(item.get("kind") == "chart" for key in ("objects", "dropped")
                                   for item in declarations.get(key, []) if isinstance(item, dict)):
        return
    if pt_per_px is None:
        from services.authored_canvas import request_canvas_metadata
        from services.generation_core.drivers.svg.native_publish import canvas_point_per_px
        pt_per_px = canvas_point_per_px(request_canvas_metadata(request))
    apply_requested_native_quality(quality, payload, svg, content, pt_per_px=pt_per_px,
        revision=revision, render_capture=render_capture, post_render=True, declared_chart_only=True,
        **({"paint_deferred": True} if paint_deferred else {}),
        **({"paint_probe": paint_probe} if paint_probe is not None else {}))


def _required_source_native_charts(ctx, payload) -> bool:
    """Whether this page preserves source charts that the export must emit natively."""
    if not (ctx.source_reflow or ctx.raster_reconstruction):
        return False
    preservation = payload.get("source_preservation") or {}
    return bool(preservation.get("whole_page_native_groups") or preservation.get("source_native_charts"))


def source_structural_visual_retry(ctx, payload, *, index):
    """One measured correction may follow one failed source-structure response."""
    contract = {"version": "svg-source-whole-page/v1"}
    if (not ctx.source_reflow or ctx.snapshot.get("source_authoring_contract") != contract
            or getattr(ctx, "header_author_attempt_identity", None)
            or (payload.get("partial_recovery") or {}).get("category") == "known"
            or any(payload.get(key) for key in (
                "provider_failures", "inflight", "cached_author_render", "cache_only_remeasurement",
                "append_only_cache", "append_only_replacement", "append_only_unstarted",
                "append_only_cached_repair", "retained_provider_attempt_fence",
                "timeout_repurchase_approval_manifest", "quality_recovery", "quality_recovery_fallback"))):
        return False
    attempts = payload.get("attempts") or []
    if len(attempts) != 2 or any(attempt.get("kind") != "provider" for attempt in attempts):
        return False
    first, measured = attempts
    receipts = [attempt.get("receipt") or {} for attempt in attempts]
    if (any(receipt.get("source_authoring_contract") != contract
            or type(receipt.get("attempt_ordinal")) is not int
            or receipt["attempt_ordinal"] != ordinal
            for ordinal, receipt in enumerate(receipts, 1))
            or not (first.get("validation_error") or receipts[0].get("validation_error"))
            or first.get("quality") is not None
            or measured.get("validation_error") or receipts[1].get("validation_error")
            or (measured.get("quality") or {}).get("passed") is not False):
        return False
    preservation = payload.get("source_preservation") or {}
    authored = receipts[1].get("source_preservation") or {}
    pages = getattr(ctx, "source_units", ())
    source = getattr(ctx, "source_document", None)
    return (source is not None and 0 <= index < len(pages)
            and preservation.get("source_page_index") == index
            and preservation.get("source_page_id") == pages[index].source_unit_id
            and preservation.get("manifest_digest") == source.manifest_digest
            and preservation.get("source_digest") == source.source_digest
            and preservation.get("style_digest") == ctx.snapshot.get("digest")
            and all(authored.get(key) == preservation.get(key) for key in (
                "manifest_digest", "source_digest", "source_page_id", "source_page_index",
                "page_digest", "style_digest")))


def _apply_common_header_quality(quality, svg, contract, binding, furniture_receipt):
    """Use the existing render's owned glyph ink and visible paint boxes."""
    if binding is None or not binding.get("applied"):
        return
    if contract.get("version") == "svg-common-header/v2":
        from services.svg_common_header_export_evidence import apply_common_header_v2_quality
        return apply_common_header_v2_quality(quality, svg, contract, binding, furniture_receipt)
    import xml.etree.ElementTree as ET
    from services.svg_common_header import TITLE_ID
    from services.svg_text_overlap import _ink_rect, comparison_fragments

    root = ET.fromstring(svg)
    nodes = {f"svg-{i}": node for i, node in enumerate(root.iter())}
    node_qids = {node: qid for qid, node in nodes.items()}
    parents = {child: parent for parent in root.iter() for child in parent}
    elements = (quality.get("browser_metrics") or {}).get("elements") or []
    by_qid = {item.get("qid"): item for item in elements}
    reserved = set((furniture_receipt or {}).get("element_ids") or ())
    title_box, body_box = contract["title_box"], contract["body_box"]
    failures, measured_titles = [], []
    canvas_backgrounds = 0
    tolerance = .5

    def inside(box, bounds, tolerance_px=tolerance):
        return (box["x"] >= bounds["x"] - tolerance_px and box["y"] >= bounds["y"] - tolerance_px
                and box["x"] + box["width"] <= bounds["x"] + bounds["width"] + tolerance_px
                and box["y"] + box["height"] <= bounds["y"] + bounds["height"] + tolerance_px)

    def inherited(node, attribute, default):
        current = node
        while current is not None:
            if attribute in current.attrib:
                return current.get(attribute)
            current = parents.get(current)
        return default

    def untransformed(node):
        current = node
        while current is not None:
            style = (by_qid.get(node_qids[current]) or {}).get("computed_style") or {}
            if ("transform" in current.attrib
                    or any(style.get(key, "none") != "none" for key in ("transform", "translate", "rotate", "scale"))
                    or str(style.get("zoom", "1")) not in {"1", "normal"}):
                return False
            current = parents.get(current)
        return True

    def overlaps(first, second):
        return (min(first["x"] + first["width"], second["x"] + second["width"]) > max(first["x"], second["x"])
                and min(first["y"] + first["height"], second["y"] + second["height"]) > max(first["y"], second["y"]))

    for qid, node in nodes.items():
        tag, node_id = node.tag.rsplit("}", 1)[-1], node.get("id", "")
        if tag in {"svg", "g"}:
            continue
        item = by_qid.get(qid)
        if item is None:
            failures.append({"kind": "svg_common_header_measurement_unavailable", "qid": qid})
            continue
        if node_id.startswith(TITLE_ID + "-line-"):
            measured_titles.append(node_id)
            boxes = [(_ink_rect(box), basis) for box, basis in comparison_fragments(item)]
            # Chromium's actual-size glyph ink can quantize a bearing to one
            # CSS pixel where Pillow's 1000px reference scales to a fraction.
            # Only title ink bounds get this allowance; other gates stay strict.
            if (not boxes or any(box is None or basis != "ink" or not inside(box, title_box, tolerance_px=1.0)
                                 for box, basis in boxes)
                    or item.get("glyph_clipped") or item.get("font_loaded") is not True
                    or str(item.get("resolved_font_family", "")).strip("'\"") != contract["font"]["family"]
                    or abs(float(item.get("font_size", 0)) - contract["font"]["size_px"]) > tolerance
                    or not item.get("css_visible", False) or item.get("effective_opacity", 0) < .9):
                failures.append({"kind": "svg_common_header_title_overflow", "qid": qid})
            continue
        if node_id in reserved or node_id == "svg-system-page-number":
            continue
        if not item.get("css_visible", False) or item.get("effective_opacity", 0) <= 0:
            continue
        stroke_margin_safe = False
        if item.get("has_owned_text"):
            boxes = [_ink_rect(box) for box, _basis in comparison_fragments(item)]
        elif tag != "tspan":
            box = _ink_rect(item.get("bbox"))
            # A single canvas background is independent of body reservations.
            if (tag == "rect" and box and inherited(node, "stroke", "none") == "none"
                    and abs(box["x"]) <= tolerance and abs(box["y"]) <= tolerance
                    and abs(box["width"] - contract["canvas"]["width"]) <= tolerance
                    and abs(box["height"] - contract["canvas"]["height"]) <= tolerance):
                canvas_backgrounds += 1
                earlier_body = any(previous.get("qid") in nodes
                    and nodes[previous["qid"]].get("id", "") not in reserved
                    and previous.get("tag") not in {"svg", "g"}
                    and previous.get("css_visible", False)
                    for previous in elements[:elements.index(item)])
                if canvas_backgrounds == 1 and not earlier_body:
                    continue
            stroke = inherited(node, "stroke", "none")
            fill = inherited(node, "fill", "black")
            if float(inherited(node, "stroke-opacity", "1")) <= 0:
                stroke = "none"
            if float(inherited(node, "fill-opacity", "1")) <= 0:
                fill = "none"
            if stroke == "none" and (fill == "none" or tag in {"line", "polyline"}):
                continue
            # getBoundingClientRect excludes the SVG stroke. Include its ink.
            if stroke != "none":
                if box is None:
                    raw = item.get("bbox") or {}
                    try:
                        box = {key: float(raw[key]) for key in ("x", "y", "width", "height")}
                        if not all(math.isfinite(value) for value in box.values()):
                            box = None
                    except (KeyError, TypeError, ValueError):
                        box = None
                half = float(inherited(node, "stroke-width", "1")) / 2
            if box and stroke != "none":
                layout_box = box
                box = {"x": box["x"] - half, "y": box["y"] - half,
                       "width": box["width"] + half * 2, "height": box["height"] + half * 2}
                # A centered stroke can extend into the side margin even when
                # its layout is inside the body. Keep vertical reservations and
                # canvas/brand paint checks strict; never extend text/image bounds.
                canvas_box = {"x": 0, "y": 0, **contract["canvas"]}
                stroke_margin_safe = (
                    tag in {"rect", "circle", "ellipse"} and math.isfinite(half) and half > 0
                    and untransformed(node) and inside(layout_box, body_box) and inside(box, canvas_box)
                    and box["y"] >= body_box["y"] - tolerance
                    and box["y"] + box["height"] <= body_box["y"] + body_box["height"] + tolerance
                    and all(not overlaps(box, reservation) for reservation in contract.get("brand_reservations", [])))
            boxes = [box]
        else:
            continue
        if not boxes or any(box is None for box in boxes):
            failures.append({"kind": "svg_common_header_measurement_unavailable", "qid": qid})
        elif any(not inside(box, body_box) for box in boxes) and not stroke_margin_safe:
            text = "".join(str(item.get("owned_text") or "").split())
            duplicate = (text and text == "".join(binding["title"].split())
                         and any(box["y"] < body_box["y"] for box in boxes))
            failures.append({"kind": "svg_common_header_duplicate" if duplicate
                             else "svg_common_header_body_intrusion", "qid": qid})
    if len(measured_titles) != len(binding["lines"]):
        failures.append({"kind": "svg_common_header_digest_mismatch"})
    quality["common_header"] = {"version": "svg-common-header-render/v1",
        "origin": "generated-common-header", "header_digest": contract["digest"],
        "title_digest": binding["title_digest"], "page_digest": binding["digest"],
        "title_element_ids": measured_titles, "body_box": body_box,
        "basis": "existing_browser_glyph_ink_and_paint", "passed": not failures}
    if failures:
        quality["passed"] = False
        quality["geometry_passed"] = False
        quality.setdefault("failures", []).extend(failures)


_TEMPLATE_REGION_FAILURES = ("svg_template_body_outside_allowed_region", "svg_template_body_intersects_reserved_region")


def template_region_hint(quality: dict, *, limit: int | None = 3000) -> str | None:
    """A template page whose body paint left its region is moved, not rewritten:
    a generic retry dropped required text on the real deck."""
    failures = [failure for failure in quality.get("failures", []) if failure.get("kind") in _TEMPLATE_REGION_FAILURES]
    if not failures:
        return None
    text = json.dumps({"kind": "svg_template_body_region_repair", "failures": failures[:4],
        "instruction": "Keep this page's content and composition. Move or inset only the listed elements, and the"
                       " elements aligned with them, until their full painted extent, including half of each"
                       " stroke-width, lies at least 2px inside body_region and clear of forbidden_regions."
                       " past_edge_px is how far each painted box runs past that edge: move a text by at least"
                       " that much plus 4px, or wrap it or widen its column, working its width out with"
                       " template_text_metrics."
                       " Preserve every word, number and item; never delete, hide, clip or shrink text."},
        ensure_ascii=False, separators=(",", ":"))
    return text if limit is None else text[:limit]


def text_overlap_witnesses(quality: dict, *, limit: int = 4) -> list[dict]:
    """What each ``text_overlap`` pair is, for the repair prompt: the two texts, their sizes,
    the colliding measured boxes and how far they run into each other.

    The failure names only measurement ids (``svg-17``), which the author never wrote. Measured
    2026-11-04 on 24 template decks: of 15 overlapping pairs, 6 were one label drawn twice, 4 a
    text wider than the author had allowed, 3 a note panel over a chart's labels, 1 two chart
    value labels, 1 two stacked lines 1.7 px too close. Reads the
    stored measurement only; never changes the page or the gate."""
    from services.svg_text_overlap import OVERLAP_THRESHOLD_PX, comparison_fragments

    elements = {item.get("qid"): item for item in (quality.get("browser_metrics") or {}).get("elements") or []
                if isinstance(item, dict)}
    pairs = [pair for failure in quality.get("failures", []) if isinstance(failure, dict)
             and failure.get("kind") == "text_overlap" for pair in failure.get("pairs", [])
             if isinstance(pair, list) and len(pair) == 2]
    witnesses = []
    for first_qid, second_qid in pairs:
        first, second = elements.get(first_qid), elements.get(second_qid)
        if not first or not second:
            continue
        for a, _basis in comparison_fragments(first):
            hit = None
            for b, _other in comparison_fragments(second):
                try:
                    dx = min(a["x"] + a["width"], b["x"] + b["width"]) - max(a["x"], b["x"])
                    dy = min(a["y"] + a["height"], b["y"] + b["height"]) - max(a["y"], b["y"])
                except (KeyError, TypeError):
                    continue
                if dx > OVERLAP_THRESHOLD_PX and dy > OVERLAP_THRESHOLD_PX:
                    hit = (b, dx, dy)
                    break
            if hit is None:
                continue
            b, dx, dy = hit
            texts = [" ".join(str(item.get("owned_text") or "").split())[:40] for item in (first, second)]
            witnesses.append({"texts": texts, "font_sizes": [first.get("font_size"), second.get("font_size")],
                "ink_boxes": [{key: round(float(box[key]), 1) for key in ("x", "y", "width", "height")} for box in (a, b)],
                "overlap_px": {"x": round(dx, 1), "y": round(dy, 1)}, "same_text": texts[0] == texts[1]})
            break
        if len(witnesses) == limit:
            break
    return witnesses


TEXT_OVERLAP_INSTRUCTION = (
    "Each text_overlap witness is two texts whose measured glyph ink meets: overlap_px is how far"
    " the boxes run into each other. Separate them by at least that much plus 4px (move one, wrap"
    " it, or move the row or column it belongs to), working text widths out with"
    " template_text_metrics when given; when same_text is true the label is drawn twice, so keep"
    " only one copy (inside its native table or chart group when it has one)."
)


def with_text_overlap_witnesses(hint: str, witnesses: list[dict], *, limit: int = 3000) -> str:
    """Whatever branch wrote the repair hint, name the overlapping texts in it (the failure
    itself names only measurement ids). A JSON object hint stays one JSON object (readers
    parse it), with as many witnesses as fit in ``limit``; any other hint gets them on a
    first line."""
    if not witnesses:
        return hint
    try:
        parsed = json.loads(hint)
    except ValueError:
        parsed = None
    if isinstance(parsed, dict):
        for count in range(len(witnesses), 0, -1):
            merged = json.dumps({**parsed, "text_overlap_witnesses": witnesses[:count],
                "text_overlap_instruction": TEXT_OVERLAP_INSTRUCTION}, ensure_ascii=False, separators=(",", ":"))
            if len(merged) <= limit:
                return merged
        return hint
    return (json.dumps({"kind": "text_overlap_witnesses", "witnesses": witnesses,
        "instruction": TEXT_OVERLAP_INSTRUCTION}, ensure_ascii=False, separators=(",", ":"))
        + "\n" + hint)[:limit]


def _common_header_body_repair_hint(quality, contract, *, limit=3000):
    """Give the bounded author correction the measured reservation witnesses."""
    failures = quality.get("failures", [])
    qids = list(dict.fromkeys(failure.get("qid") for failure in failures
        if failure.get("kind") == "svg_common_header_body_intrusion" and failure.get("qid")))
    if not qids or not contract:
        return None
    from services.svg_text_overlap import comparison_fragments

    metrics = {item.get("qid"): item for item in (quality.get("browser_metrics") or {}).get("elements", [])}
    witnesses = []
    for qid in qids[:4]:
        item = metrics.get(qid) or {}
        boxes = [box for box, _basis in comparison_fragments(item)] if item.get("has_owned_text") else [item.get("bbox")]
        witnesses.append({"qid": qid, "tag": item.get("tag"), "measured_boxes": boxes[:4]})
    text = json.dumps({"kind": "svg_common_header_body_repair", "body_box": contract["body_box"],
        "failures": failures, "witnesses": witnesses,
        "minimum_body_font_px": quality.get("body_font_floor_px"),
        "instruction": "Repair the failing body elements inside body_box using the original full-canvas coordinates. The witnesses are measured glyph ink or layout boxes, not text anchors; leave clearance for glyph bearings and visible strokes at each edge. Move or reflow the affected elements and related content only. Preserve every word, number, unit, relation, native binding, required image and page count. Keep the frozen header unchanged. Never shrink fonts, clip, hide or delete content, or move or scale the whole body group."},
        ensure_ascii=False, separators=(",", ":"))
    return text if limit is None else text[:limit]


def _source_classification_hint(quality: dict, content) -> str:
    from services.generation_core.drivers.svg.source_classification_association import source_classifications

    classification = quality.get("source_classification_association", {})
    geometry_failures = [failure for failure in quality.get("failures", [])
                         if failure.get("kind") != "source_classification_unproven"]
    floor = quality.get("body_font_floor_px", 0)
    floor = floor if isinstance(floor, (int, float)) and math.isfinite(floor) and floor > 0 else 0
    return json.dumps({"kind": "svg_source_classification_missing",
        "instruction": "Preserve every original entity, relation and sentence. Preserve each required class label literally, including every word, and every member; do not shorten or alias labels. Make membership visible with complete lists, dedicated enclosures, or a solid-color legend matching each member. Keep all required text visible without clipping or shrinking.",
        "classes": classification.get("unproven_labels", []),
        "required_classes": source_classifications(content),
        "geometry": {"failure_counts": {kind: sum(failure.get("kind") == kind for failure in geometry_failures)
            for kind in sorted({str(failure.get("kind")) for failure in geometry_failures})},
            "minimum_body_px": floor, "safe_body_px": math.ceil(floor),
            "sample_qids": list(dict.fromkeys(failure["qid"] for failure in geometry_failures
                if failure.get("qid")))[:4]},
        "geometry_instruction": "Resolve all geometry failures; keep body text at least safe_body_px."}, ensure_ascii=False, separators=(",", ":"))


def native_table_line_pitch_hint(quality, svg, preservation):
    """Explain witnessed same-cell collisions; never alter SVG or the gate."""
    import xml.etree.ElementTree as ET
    from services.svg_text_overlap import comparison_fragments, OVERLAP_THRESHOLD_PX, _ink_rect
    from utils.slide_capture_text_ink import TEXT_INK_PROBE_VERSION

    overlap = quality.get("overlap_basis") or {}
    if (quality.get("passed") is not False or quality.get("measurement_complete") is not True
            or overlap.get("version") != TEXT_INK_PROBE_VERSION
            or not isinstance(svg, str) or not isinstance(preservation, dict)
            or str(quality.get("source_digest", "")).removeprefix("sha256:") != sha256_hex(svg.encode())):
        return None
    elements = (quality.get("browser_metrics") or {}).get("elements") or []
    if any(not isinstance(item, dict) for item in elements):
        return None
    metrics = {item.get("qid"): item for item in elements}
    if len(metrics) != len(elements):
        return None
    try:
        root = ET.fromstring(svg)
    except (ValueError, ET.ParseError):
        return None
    nodes = list(root.iter())
    parents = {child: parent for parent in nodes for child in parent}
    bindings = {item.get("element_id"): item for item in preservation.get("bindings", [])
                if isinstance(item, dict) and item.get("kind") == "table_cell"}

    def complete_ink(item):
        measured = quality.get("browser_metrics") or {}
        fragments = item.get("text_ink_fragments")
        if (measured.get("fonts_ready") is not True or not quality.get("wrapper_digest")
                or measured.get("source_digest") != quality["wrapper_digest"]
                or item.get("font_loaded") is not True
                or item.get("font_resolution_source") != "loaded-font-face"
                or not isinstance(fragments, list) or not fragments
                or len(fragments) != len(item.get("text_fragments") or [])):
            return False
        for fragment in fragments:
            if not isinstance(fragment, dict) or _ink_rect(fragment) is None:
                return False
            paint, ink = fragment.get("glyphPaintCoverage") or {}, fragment.get("glyphInkCoverage") or {}
            if not isinstance(paint, dict) or not isinstance(ink, dict):
                return False
            expected = ink.get("expected")
            clusters = fragment.get("glyphInkClusters")
            if (paint.get("complete") is not True or ink.get("complete") is not True
                    or type(expected) is not int or expected < 1
                    or type(ink.get("measured")) is not int or ink["measured"] != expected
                    or type(paint.get("expected")) is not int or paint["expected"] != expected
                    or any(type(paint.get(key)) is not int for key in ("isolated", "pair", "cell"))
                    or paint["cell"] != 0 or paint["isolated"] < 0 or paint["pair"] < 0
                    or paint["isolated"] + paint["pair"] != expected
                    or type(fragment.get("cellClusters")) is not int or fragment["cellClusters"] != 0
                    or not isinstance(clusters, list) or len(clusters) != expected
                    or any(not isinstance(cluster, dict) or _ink_rect(cluster) is None
                        or cluster.get("basis") != "isolated-matching-advance" for cluster in clusters)):
                return False
        return True

    def cell(qid, metric):
        import re
        if not isinstance(qid, str) or not re.fullmatch(r"svg-\d+", qid):
            return None
        ordinal = int(qid[4:])
        if ordinal >= len(nodes):
            return None
        node = nodes[ordinal]
        if node.tag.rsplit("}", 1)[-1] != "tspan" or metric.get("tag") != "tspan":
            return None
        while node is not None:
            if node.get("id") in bindings:
                return bindings[node.get("id")]
            node = parents.get(node)
        return None

    failed_pairs = [pair for failure in quality.get("failures", [])
                    if isinstance(failure, dict) and failure.get("kind") == "text_overlap"
                    for pair in failure.get("pairs", [])]
    witnessed = []
    for record in overlap.get("pairs", []):
        if not isinstance(record, dict):
            continue
        pair = record.get("pair") if isinstance(record, dict) else None
        basis = record.get("basis")
        if basis not in {"ink_cell", "ink"} or pair not in failed_pairs or not isinstance(pair, list) or len(pair) != 2:
            continue
        first, second = (metrics.get(qid) for qid in pair)
        if (not first or not second or not first.get("has_owned_text") or not second.get("has_owned_text")
                or not first.get("parent_qid") or first.get("parent_qid") != second.get("parent_qid")):
            continue
        first_cell, second_cell = cell(pair[0], first), cell(pair[1], second)
        if (not first_cell or first_cell != second_cell
                or any(type(first_cell.get(key)) is not int for key in ("row", "column"))):
            continue
        if basis == "ink" and not (complete_ink(first) and complete_ink(second)):
            continue
        boxes = next(((a, b) for a, ab in comparison_fragments(first)
                      for b, bb in comparison_fragments(second) if ab == bb == basis
                      and min(a["x"] + a["width"], b["x"] + b["width"]) - max(a["x"], b["x"]) > OVERLAP_THRESHOLD_PX
                      and min(a["y"] + a["height"], b["y"] + b["height"]) - max(a["y"], b["y"]) > OVERLAP_THRESHOLD_PX), None)
        if boxes is None:
            continue
        height = max(box["height"] for box in boxes)
        breathing_room = max(2.0, height * 0.1)
        witnessed.append({"pair": pair, "basis": basis, "source_id": first_cell.get("source_id"),
            "row": first_cell["row"], "column": first_cell["column"],
            "measured_boxes": list(boxes), "measured_fragment_top_gap_px": abs(boxes[1]["y"] - boxes[0]["y"]),
            "maximum_fragment_height_px": height, "breathing_room_px": breathing_room,
            "suggested_minimum_line_pitch_px": math.ceil(height + OVERLAP_THRESHOLD_PX + breathing_room)})
        if len(witnessed) == 3:
            break
    if not witnessed:
        return None
    result = {"kind": "native_table_cell_line_pitch", "measurement_version": TEXT_INK_PROBE_VERSION,
        "overlap_threshold_px": OVERLAP_THRESHOLD_PX, "total_overlap_pairs": len(failed_pairs), "witnesses": witnessed,
        "instruction": "Examples are sampled, not the complete repair scope. Inspect every multiline cell in every native table on this page for the same measured condition and resolve all other measured failures too. Each pair shares one original cell: ink has complete glyph evidence; ink_cell is a conservative full-height fallback, not proof of painted-glyph contact. Preserve the quality gate. Use fragment height plus the current threshold plus breathing room as a starting pitch bound. measured_fragment_top_gap_px is box-top separation, not measured baseline pitch; suggested_minimum_line_pitch_px is derived guidance, not guaranteed acceptance. Recompose row/cell heights and neighboring placement together, keeping all lines clear of cell edges, shared grid/borders and later paint. Preserve original characters, fonts, table data, row/column identities, spans, merges, required grid proportions and exact canvas/page count. Never shrink fonts, clip, hide or delete content. Remeasure the whole page."}
    while result["witnesses"] and len(json.dumps(result, ensure_ascii=False, separators=(",", ":"))) > 2600:
        result["witnesses"].pop()
    return result if result["witnesses"] else None


async def _local_text_clip_repair(*, ctx, request, presentation_id, index, content, payload, svg, ordinal,
                                  job, checkpoint, async_session_maker, write_png, observations, quality,
                                  recovery_readability_policy, template_page, template_source_manifest,
                                  cache_remeasurement, local_trial=False):
    """One provider-free repair of clipped text per author attempt, measured again.

    Returns the re-measured attempt's result, or ``None`` when the page has no
    clipped text, already had its repair, or no candidate exists (the reason is
    recorded on the attempt). Text that still clips afterwards is a content
    failure (``quality/page_failure_kind.py``), so it is never kept flag-only.
    """
    from services.generation_core.drivers.svg.local_page_repair import still_clipped, text_clip_repair
    from services.generation_core.drivers.svg.native_declarations import PAYLOAD_KEY
    from services.svg_presentation_checkpoint import quality_browser_metrics

    attempt = payload["attempts"][-1]
    if not still_clipped(quality) or "local_clip_repair" in attempt:
        return None
    refused = {"status": "not_repairable", "provider_calls": 0}
    if (ctx.source_reflow or ctx.raster_reconstruction or cache_remeasurement
            or payload.get("cached_author_render")):
        # Verbatim or witnessed bytes: their receipts forbid a moved glyph.
        attempt["local_clip_repair"] = {**refused, "reason": "verbatim_page_protected"}
        return None
    if (payload.get(PAYLOAD_KEY) or {}).get("objects"):
        attempt["local_clip_repair"] = {**refused, "reason": "native_data_requires_recomposition"}
        return None
    local = text_clip_repair(svg, quality, width=ctx.canvas.width_px, height=ctx.canvas.height_px,
                             metrics=quality_browser_metrics(quality))
    candidate = local.pop("svg", None)
    if candidate is not None and template_page is not None:
        import xml.etree.ElementTree as ET
        from services.svg_templates.generation import compose_template_page
        try:
            compose_template_page(ctx.snapshot, candidate, template_page, allow_existing=True,
                                  source_manifest=template_source_manifest)
        except (ValueError, ET.ParseError):
            candidate = None
            local = {**refused, "reason": "template_fixed_frame_protected"}
    attempt["local_clip_repair"] = local
    if candidate is None:
        return None
    initial_quality = payload.get("initial_quality")
    payload["svg_content"] = candidate
    await checkpoint(job, index, payload=payload)
    try:
        result = await _attempt_render(ctx=ctx, request=request, presentation_id=presentation_id,
            index=index, content=content, payload=payload, svg=candidate, ordinal=ordinal,
            job=job, checkpoint=checkpoint, async_session_maker=async_session_maker, write_png=write_png,
            recovery_readability_policy=recovery_readability_policy, allow_existing_common_header=True,
            observations=observations, allow_existing_template=template_page is not None,
            **({"local_trial": local_trial} if local_trial else {}))
    finally:
        local.update(remeasured=True, still_clipped=still_clipped(attempt.get("quality")))
    if initial_quality is not None:
        payload["initial_quality"] = initial_quality  # the author's first response, not the repair
    await checkpoint(job, index, payload=payload)
    return result


async def _local_text_inset_repair(*, ctx, request, presentation_id, index, content, payload, svg, ordinal,
                                   job, checkpoint, async_session_maker, write_png, observations, quality,
                                   recovery_readability_policy, template_page, template_source_manifest,
                                   cache_remeasurement):
    """One provider-free correction of tight text insets per author attempt (``SVG_INSET_LOCAL_FIX``).

    Runs only for a deck admitted with the pin, on a page whose remaining
    failures are ``text_container_inset_tight`` and kinds the local path answers
    (``inset_local_fix.LOCALLY_REPAIRABLE_KINDS``). The candidate is measured as a
    trial: it is kept only when every check passes. Otherwise the page is restored
    exactly as measured and ``None`` is returned, so the caller continues on its
    own path (the provider repair) with the original measurement. Pages with native
    objects take part: their declarations follow the edit when no declared group
    changed, and an edit touching a declared group is refused.
    """
    import copy

    from services.generation_core.drivers.svg import inset_local_fix as inset
    from services.generation_core.drivers.svg.text_layout_integrity import native_membership
    from services.svg_presentation_checkpoint import quality_browser_metrics

    attempt = payload["attempts"][-1]
    if (not inset.inset_fix_policy(ctx.snapshot) or quality.get("passed") is not False
            or inset.ATTEMPT_KEY in attempt):
        return None
    refused = {"status": "not_repairable", "provider_calls": 0}
    if not any(isinstance(item, dict) and item.get("kind") == inset.CONTAINER_INSET_KIND
               for item in quality.get("failures") or []):
        return None
    if (ctx.source_reflow or ctx.raster_reconstruction or cache_remeasurement
            or payload.get("cached_author_render")):
        attempt[inset.ATTEMPT_KEY] = {**refused, "reason": "verbatim_page_protected"}
        return None
    local = inset.text_inset_repair(svg, quality, width=ctx.canvas.width_px, height=ctx.canvas.height_px,
                                    metrics=quality_browser_metrics(quality),
                                    native_ids=inset.native_group_ids(payload),
                                    membership=native_membership(ctx.snapshot, payload, svg))
    candidate = local.pop("svg", None)
    if candidate is not None and template_page is not None:
        import xml.etree.ElementTree as ET
        from services.svg_templates.generation import compose_template_page
        try:
            compose_template_page(ctx.snapshot, candidate, template_page, allow_existing=True,
                                  source_manifest=template_source_manifest)
        except (ValueError, ET.ParseError):
            candidate = None
            local = {**refused, "reason": "template_fixed_frame_protected"}
    if candidate is None:
        attempt[inset.ATTEMPT_KEY] = local
        return None
    saved = copy.deepcopy(payload)
    carried = inset.follow_geometry_edit(payload, svg, candidate)
    if carried is False:
        attempt[inset.ATTEMPT_KEY] = {**refused, "reason": "native_object_member"}
        return None
    attempt[inset.ATTEMPT_KEY] = local
    initial_quality = payload.get("initial_quality")
    live_quality = attempt.get("quality")  # the caller's own quality dict, kept by identity
    payload["svg_content"] = candidate
    await checkpoint(job, index, payload=payload)
    try:
        result = await _attempt_render(ctx=ctx, request=request, presentation_id=presentation_id,
            index=index, content=content, payload=payload, svg=candidate, ordinal=ordinal,
            job=job, checkpoint=checkpoint, async_session_maker=async_session_maker, write_png=write_png,
            recovery_readability_policy=recovery_readability_policy, allow_existing_common_header=True,
            observations=observations, allow_existing_template=template_page is not None,
            # A carried native record must still bind the page the trial measured.
            local_trial=_NATIVE_BOUND_TRIAL if carried else True)
    except AuthoredStageError as error:
        # The candidate, not the author's page, met a terminal render condition.
        result, local["trial_error"] = LOCAL_TRIAL_FAILED, error.code
    if result is LOCAL_TRIAL_FAILED:
        remeasured = payload["attempts"][-1].get("quality")
        local.update(remeasured=True, remeasurement_passed=False)
        if isinstance(remeasured, dict) and remeasured is not live_quality:
            local["remaining_failure_kinds"] = sorted({str(item.get("kind")) for item in remeasured.get("failures") or []
                                                       if isinstance(item, dict)})
        # The page continues exactly as it was measured: the provider repair sees the
        # author's page and its own measurement, never the refused candidate's.
        payload.clear()
        payload.update(saved)
        if live_quality is not None:
            payload["attempts"][-1]["quality"] = live_quality
        payload["attempts"][-1][inset.ATTEMPT_KEY] = local
        await checkpoint(job, index, payload=payload)
        return None
    local.update(remeasured=True, remeasurement_passed=True)
    if initial_quality is not None:
        payload["initial_quality"] = initial_quality  # the author's first response, not the repair
    await checkpoint(job, index, payload=payload)
    return result


async def attempt_render(*, ctx, request, presentation_id, index, content, payload, svg, ordinal,
                         job, checkpoint, async_session_maker, write_png,
                         recovery_readability_policy=None, allow_existing_common_header=False,
                         dispatch_hook=None):
    from services.generation_core.drivers.svg.timing import RenderAttemptObservations

    observations = RenderAttemptObservations(request, page_index=index, attempt_ordinal=ordinal + 1)

    async def observed_checkpoint(*args, **kwargs):
        return await observations.checkpoint(checkpoint, *args, **kwargs)

    try:
        observations.sample_loop_lag()
        return await _attempt_render(ctx=ctx, request=request, presentation_id=presentation_id,
            index=index, content=content, payload=payload, svg=svg, ordinal=ordinal,
            job=job, checkpoint=observed_checkpoint, async_session_maker=async_session_maker,
            write_png=write_png, recovery_readability_policy=recovery_readability_policy,
            allow_existing_common_header=allow_existing_common_header, observations=observations,
            dispatch_hook=dispatch_hook)
    finally:
        observations.move(None)


async def _attempt_render(*, ctx, request, presentation_id, index, content, payload, svg, ordinal,
                         job, checkpoint, async_session_maker, write_png,
                         recovery_readability_policy, allow_existing_common_header, observations,
                         dispatch_hook=None, allow_existing_template=False, local_trial=False):
    from services.svg_contract import finalize_svg
    from services.svg_renderer import render_svg_with_metrics
    from services.svg_source_layout import verify_source_receipt
    from services.svg_authoring_profile import behaviour_profile, read_authoring_profile, read_quality_recovery_policy
    from services.generation_core.drivers.svg.timeline_ink_guard import (
        apply_timeline_ink_quality, source_timeline_rows,
    )

    profile = behaviour_profile(read_authoring_profile(ctx.snapshot))
    header_pages = getattr(ctx, "header_pages", None)
    header_page = header_pages[index] if header_pages else None
    readability_policy = recovery_readability_policy or ctx.snapshot.get("readability_policy")
    if payload.get("cached_author_render"):
        from services.document_canvas_generation import validate_svg_readability_policy
        if (recovery_readability_policy is None
                or validate_svg_readability_policy(recovery_readability_policy).get("version")
                != "svg-physical-readability/v2"
                or recovery_readability_policy.get("quality_target_font_pt", 0) < 9.5):
            raise AuthoredStageError(slide_index=index, stage="render",
                                     code="svg_cached_author_render_quality_policy_invalid",
                                     retryable=False)
    if readability_policy is not None:
        payload["readability_policy"] = readability_policy
    cache_remeasurement = payload.get("cache_only_remeasurement")
    timeline_source = content if profile and profile["version"] in (5, 6, 7, 8) and source_timeline_rows(content) else None
    template_page = None
    if ctx.snapshot.get("svg_template") is not None:
        from services.svg_templates.generation import template_page_context
        try:
            from services.svg_templates.chapters import page_chapter
            template_page = template_page_context(ctx.snapshot, index, ctx.count, content,
                                                  role=ctx.roles[index],
                                                  chapter=page_chapter(ctx, index),
                                                  saved_context=payload.get("svg_template_page"))
            saved_template_page = payload.get("svg_template_page")
            if saved_template_page is not None and saved_template_page != template_page:
                raise ValueError("svg_template_page_context_changed")
        except (ValueError, TypeError, KeyError, IndexError) as error:
            code = ("svg_template_page_context_changed" if str(error) == "svg_template_page_context_changed"
                    else "svg_template_page_context_invalid")
            payload["next_attempt_cause"] = static_cause(validation_error=code)
            attempts = payload.get("attempts")
            if isinstance(attempts, list) and attempts and isinstance(attempts[-1], dict):
                attempts[-1]["validation_error"] = code
            await checkpoint(job, index, payload=payload)
            raise AuthoredStageError(slide_index=index, stage="render", code=code, retryable=False) from error
        if template_page is not None:
            payload["svg_template_page"] = template_page

    try:
        if payload["attempts"][-1]["receipt"].get("validation_error"):
            raise ValueError(payload["attempts"][-1]["receipt"]["validation_error"])
        if template_page is not None:
            from services.svg_templates.generation import compose_template_page
            template_source_manifest = ({slot: {"required": item["policy"]["required"],
                "allowOmit": item["policy"]["allowOmit"]} for slot, item in ctx.manifests[index].items()}
                if ctx.canonical_assets else None)
            allow_existing = bool(cache_remeasurement or payload.get("cached_author_render")
                                  or allow_existing_common_header or allow_existing_template)
            if ctx.source_reflow:
                from services.source_content.template_composition import compose_source_template
                final, source_receipt = compose_source_template(
                    svg, payload.get("source_preservation"), ctx.source_document, index,
                    snapshot=ctx.snapshot, context=template_page, source_manifest=template_source_manifest,
                    allow_existing=allow_existing, _validated_pages=ctx.source_units)
                payload["source_preservation"] = source_receipt
            else:
                final = compose_template_page(ctx.snapshot, svg, template_page,
                    source_manifest=template_source_manifest, allow_existing=allow_existing)
            # The page publishes this composition of the drawing; its declarations follow it.
            from services.generation_core.drivers.svg.native_declarations import rebind_native_declarations
            rebind_native_declarations(payload, svg, final)
        elif ctx.source_reflow and (ctx.snapshot.get("common_header") or {}).get("version") == "svg-common-header/v2":
            from services.svg_source_layout import compose_source_common_header
            final, source_receipt = compose_source_common_header(
                svg, payload.get("source_preservation"), ctx.source_document, index,
                snapshot=ctx.snapshot, binding=header_page)
            payload["source_preservation"] = source_receipt
        elif ctx.raster_reconstruction and (ctx.snapshot.get("common_header") or {}).get("version") == "svg-common-header/v2":
            import xml.etree.ElementTree as ET
            from services.svg_common_header import GROUP_ID, render_common_header
            from services.svg_master_furniture import _structure
            root = ET.fromstring(svg)
            expected = render_common_header(ctx.snapshot["common_header"], header_page, index=index, count=ctx.count)
            existing = [node for node in root.iter() if node.get("id") == GROUP_ID]
            if existing:
                if (len(existing) != 1 or existing[0] not in list(root) or expected is None
                        or _structure(existing[0]) != _structure(expected)):
                    raise ValueError("svg_common_header_digest_mismatch")
            elif expected is not None:
                root.append(expected)
            final = ET.tostring(root, encoding="unicode")
        elif ctx.source_reflow or ctx.raster_reconstruction:
            final = svg
        else:
            finalize_source_manifest = ({slot: {"required": item["policy"]["required"],
                    "allowOmit": item["policy"]["allowOmit"]}
                    for slot, item in ctx.manifests[index].items()}
                if ctx.canonical_assets else None)
            allow_image_only = bool(
                ctx.raster_reconstruction and ctx.raster_analysis is not None and ctx.raster_pin is not None
                and ctx.raster_analysis.pages[index].render_mode == 'full_page_preserve'
                and ctx.raster_analysis.pages[index].page_number in ctx.raster_pin.full_page_preserve_pages)
            final = finalize_svg(svg, index=index, n=ctx.count, width=ctx.canvas.width_px,
                                 height=ctx.canvas.height_px, style_snapshot=ctx.snapshot,
                                 source_manifest=finalize_source_manifest,
                                 allow_image_only=allow_image_only, header_page=header_page,
                                 allow_existing_common_header=bool(cache_remeasurement
                                     or payload.get("cached_author_render") or allow_existing_common_header))
        required_text = (
            [binding["text"] for binding in payload["source_preservation"]["bindings"]
             if binding.get("kind") in {"text", "table_cell"} and binding.get("text", "").strip()]
            if ctx.source_reflow else _required_numeric_claims(
                content, quality_policy=read_quality_recovery_policy(ctx.snapshot))
        )
        if not (ctx.source_reflow or ctx.raster_reconstruction):
            from services.generation_core.drivers.svg.native_requirements import (
                REQUIREMENTS_VERSION_V5, SNAPSHOT_REVISION_KEY, required_numeric_claims_with_native_charts)
            if ctx.snapshot.get(SNAPSHOT_REVISION_KEY) == REQUIREMENTS_VERSION_V5:
                from services.authored_canvas import request_canvas_metadata
                from services.generation_core.drivers.svg.native_publish import canvas_point_per_px
                required_text = required_numeric_claims_with_native_charts(
                    content, payload, final,
                    native_source=_native_source_content(request, index, ctx.count, content),
                    pt_per_px=canvas_point_per_px(request_canvas_metadata(request)),
                    revision=REQUIREMENTS_VERSION_V5, quality_policy=read_quality_recovery_policy(ctx.snapshot))
        source_values = ()
        if getattr(request, "writing_policy", None) is not None:
            from services.ppt_writing_visible import literal_source_values, substitute_svg_visible_symbols
            from services.svg_common_header import GROUP_ID

            source_values = literal_source_values(
                getattr(request, "content", None), payload.get("nativeRequirements"),
                (payload.get("source_preservation") or {}).get("bindings") or (),
                payload.get("rasterContentLedger"), header_contract=ctx.snapshot.get("common_header"),
                header_binding=header_page, middle_dot_names=True,
            ) + tuple(required_text)
            # Verbatim and immutable replay paths retain their exact candidate.
            if (not ctx.source_reflow and not ctx.raster_reconstruction
                    and not any(payload.get(key) for key in (
                        "cache_only_remeasurement", "cached_author_render", "append_only_cache"))
                    and (payload.get("partial_recovery") or {}).get("category") != "known"):
                before = final
                # Server-drawn charts draw their declaration: rewriting their text would break
                # its grounding against the source and its replay (server_chart.py).
                from services.generation_core.drivers.svg.server_chart import (
                    server_chart_group_ids, server_chart_policy)
                chart_groups = server_chart_group_ids(payload, final) if server_chart_policy(ctx.snapshot) else ()
                final, substitutions = substitute_svg_visible_symbols(
                    final, source_values=source_values, required_text=required_text,
                    protected_element_ids=(GROUP_ID, "svg-system-template-background", "svg-system-template-foreground",
                                           *chart_groups))
                if substitutions:
                    # The declarations (bound to ``before``) follow the text edit.
                    from services.generation_core.drivers.svg.native_declarations import follow_visible_text_edits
                    follow_visible_text_edits(payload, before, final)
                    payload["attempts"][-1]["writing_policy_substitution"] = {
                        "version": "svg-visible-symbol-substitution/v1",
                        "input_digest": sha256_hex(before.encode()),
                        "output_digest": sha256_hex(final.encode()),
                        "substitutions": substitutions,
                    }
        if cache_remeasurement and sha256_hex(final.encode()) != cache_remeasurement.get("source_sha256"):
            raise AuthoredStageError(slide_index=index, stage="render", code="svg_cache_remeasurement_changed", retryable=False)
        if ctx.source_reflow:
            verify_source_receipt(final, payload.get("source_preservation"), ctx.source_document, index)
        from services.svg_master_furniture import master_furniture_receipt
        furniture_contract = ({slot: {"required": item["policy"]["required"], "allowOmit": item["policy"]["allowOmit"]}
                               for slot, item in ctx.manifests[index].items()} if ctx.canonical_assets else None)
        preserved_raster = bool(ctx.raster_reconstruction and index + 1 in ctx.raster_pin.full_page_preserve_pages)
        if ctx.raster_reconstruction and not preserved_raster:
            import xml.etree.ElementTree as ET
            furniture_contract = {node.get("href"): {"required": True, "allowOmit": False}
                                  for node in ET.fromstring(final).iter()
                                  if node.tag.rsplit("}", 1)[-1] == "image" and node.get("href", "").startswith("source-slot-")}
        if ctx.source_reflow:
            furniture_contract = {binding["slot_id"]: {"required": True} for binding in payload["source_preservation"]["bindings"]
                                  if binding.get("kind") == "image"}
        furniture_receipt = (None if preserved_raster else master_furniture_receipt(final, ctx.snapshot,
            index=index, n=ctx.count, width=ctx.canvas.width_px, height=ctx.canvas.height_px,
            source_manifest=furniture_contract, header_page=header_page,
            **({"template_page_context": template_page} if template_page is not None else {})))
        if furniture_receipt is not None:
            payload["system_furniture"] = furniture_receipt
        materialized = None
        if ctx.raster_reconstruction:
            from services.artifact_store import configured_public_artifact_service
            from services.raster_source_assets import prepare_raster_page_assets
            from services.svg_generation_assets import publication_context

            async with async_session_maker() as asset_session:
                if getattr(ctx, "header_operation_public_only", False):
                    raster_asset_context, raster_asset_revision = ctx.asset_context, ctx.asset_revision
                else:
                    raster_asset_context, raster_asset_revision = await publication_context(asset_session, job)
                raster_assets = await prepare_raster_page_assets(
                    asset_session, configured_public_artifact_service(),
                    approval_pin=ctx.raster_pin,
                    owner_id=raster_asset_context.owner_id,
                    tenant_id=raster_asset_context.tenant_id,
                    publication_context=raster_asset_context,
                    presentation_id=presentation_id,
                    source_revision=raster_asset_revision,
                    slide_revision=raster_asset_revision,
                    page_number=index + 1,
                    output_page_index=index,
                    canonical_svg=final,
                    width=ctx.canvas.width_px,
                    height=ctx.canvas.height_px,
                    **({"system_furniture": furniture_receipt} if furniture_receipt is not None else {}),
                )
                await asset_session.commit()
            payload["svgAssetManifest"] = raster_assets.screen_envelope
            payload["rasterCropLineage"] = list(raster_assets.crop_lineage)
            payload["rasterAnalysisDigest"] = ctx.raster_pin.analysis_digest
            payload["rasterApprovalPin"] = ctx.raster_pin.model_dump(mode="json", by_alias=True)
            payload["rasterSourcePageNumber"] = index + 1
            materialized = raster_assets.materialized_svg
        if ctx.canonical_assets:
            from services.svg_generation_assets import screen_placement
            # Candidate SVG is durable before image rendering. A
            # derivative failure resumes here without rebuying it.
            payload["svg_content"] = final
            await checkpoint(job, index, payload=payload)
            try:
                async with async_session_maker() as asset_session:
                    envelope, materialized = await screen_placement(asset_session, ctx.service,
                        context=ctx.asset_context, revision=ctx.asset_revision, manifest=ctx.source_manifest,
                        source_pointer=ctx.source_pointer, svg=final, page_index=index,
                        candidates=ctx.planned[index], width=ctx.canvas.width_px, height=ctx.canvas.height_px,
                        saved_envelope=payload.get("svgAssetManifest"),
                        **({"system_furniture": furniture_receipt} if furniture_receipt is not None else {}))
                    await asset_session.commit()
                payload["svgAssetManifest"] = envelope
                await checkpoint(job, index, payload=payload)
            except (ValueError, OSError) as error:
                raise AuthoredStageError(slide_index=index, stage="render",
                    code="svg_asset_screen_derivative_failed", retryable=False) from error
        try:
            font_profile = ctx.source_font_profile if ctx.source_reflow and template_page is None else None
            fixed_glyph_preview = None
            if template_page is not None:
                from services.svg_templates.generation import context_frame
                template_frame = context_frame(ctx.snapshot, template_page)
                if template_frame.schema_version == "svg-template-frame/v3":
                    if template_frame.fixed_glyph_preview is None:
                        raise ValueError("svg_template_glyph_authority_missing")
                    fixed_glyph_preview = template_frame.fixed_glyph_preview.model_dump(mode="json")
                elif template_frame.fixed_glyph_preview is not None:
                    raise ValueError("svg_template_glyph_version_mismatch")
            if cache_remeasurement and fixed_glyph_preview is not None:
                raise ValueError("svg_template_glyph_cache_witness_unsupported")
            raster_authorized_measurement = False
            if ctx.raster_reconstruction:
                from services.raster_redesign_generation import raster_measurement_inputs
                required_text, raster_authorized_measurement, font_profile = raster_measurement_inputs(
                    ctx.raster_analysis, ctx.raster_pin, index + 1, final)
            observations.move("wait")
            async with ctx.render_semaphore:
                await observations.dispatched(dispatch_hook, job, index)
                source_font_kwargs = {}
                if ctx.source_reflow:
                    from services.document_canvas_generation import source_restyle_font_floor

                    source_font_kwargs["minimum_font_px"] = source_restyle_font_floor(
                        request.instructions, getattr(request, "_document_canvas", None)
                    )
                    if readability_policy is not None:
                        from services.document_canvas_generation import svg_quality_font_floor

                        source_font_kwargs["minimum_font_px"] = max(source_font_kwargs["minimum_font_px"],
                            svg_quality_font_floor(readability_policy))
                # The v5 chart paint proof needs far more than the render budget,
                # so a freely composed chart's proof runs after publication
                # (chart_paint_verification). A preserved source chart that the
                # export must emit natively has no drawn fallback, so its proof
                # stays in this render instead of being deferred.
                from services.generation_core.drivers.svg.native_chart_evidence import (
                    chart_witness_render_kwargs, paint_probe)
                from services.generation_core.drivers.svg.native_requirements import requirements_revision
                probe = paint_probe(ctx.snapshot)
                chart_render_kwargs = (chart_witness_render_kwargs(payload, final, revision=requirements_revision(ctx.snapshot),
                                                                   **({"paint_probe": probe} if probe is not None else {}))
                                       if _required_source_native_charts(ctx, payload) else {})
                render_request = functools.partial(render_svg_with_metrics, final, width=ctx.canvas.width_px,
                                                     height=ctx.canvas.height_px,
                                                     # Source instructions are resolved into the hard
                                                     # minimum above, including the 7px lower bound.
                                                     instructions=None if ctx.source_reflow else request.instructions,
                                                     **source_font_kwargs,
                                                     **chart_render_kwargs,
                                                     **({"readability_policy": readability_policy} if readability_policy is not None else {}),
                                                     required_text=required_text,
                                                     **({"allow_image_only": True}
                                                        if raster_authorized_measurement else {}),
                                                     **({"source_font_profile": font_profile}
                                                        if font_profile else {}),
                                                     **({"font_manifest": effective_template_font_manifest(ctx.snapshot)}
                                                        if template_page is not None else {}),
                                                     **({"fixed_glyph_preview": fixed_glyph_preview}
                                                        if fixed_glyph_preview is not None else {}),
                                                     **({"system_furniture": furniture_receipt} if furniture_receipt is not None else {}),
                                                      **({"timeline_ink_probe": True} if timeline_source or profile and profile["version"] in (7, 8) else {}),
                                                     materialized_svg=materialized, **ctx.physical_kwargs)
                render_timeout = getattr(ctx, "header_render_timeout_seconds", None)

                async def render_once():
                    return (await asyncio.wait_for(render_request(), timeout=render_timeout)
                            if render_timeout is not None else await render_request())
                # An incomplete probe is read once more before it can cost a
                # provider repair or send the page to the text fallback.
                rendered = await remeasure_incomplete(render_once)
                observations.move("post")
        except ValueError as error:
            if ctx.canonical_assets:
                raise AuthoredStageError(slide_index=index, stage="render",
                    code="svg_asset_capture_failed", retryable=False) from error
            if str(error).startswith("chart_"):
                # The chart witness capture (utils/slide_capture_chart_*) failed to bind
                # its own evidence. The author's SVG is not at fault, so this must not
                # become a repair hint that costs another provider call.
                raise AuthoredStageError(slide_index=index, stage="render",
                    code="svg_chart_capture_unproven", retryable=False) from error
            raise
    except ValueError as error:
        if local_trial:
            # A local candidate that fails validation is refused; its caller restores the page.
            return LOCAL_TRIAL_FAILED
        hint = str(error)[:600]
        payload["next_attempt_cause"] = static_cause(validation_error=hint)
        payload["repair_hint"] = hint
        payload["attempts"][-1]["validation_error"] = hint
        if ordinal == 0:
            payload["initial_quality"] = {
                "stage": "first_response", "passed": False, "verified": False,
                "failures": [{"kind": "validation_failed", "detail": hint}],
            }
        payload["svg_content"] = None
        await checkpoint(job, index, payload=payload)
        if ordinal == 1 or (ctx.raster_reconstruction and payload.get("rasterCompositionMode") != "free-svg"):
            code = str(error).split(":", 1)[0]
            source_plan_failure = (code == "svg_source_classification_missing"
                                   or ctx.source_reflow and code.startswith("svg_source_"))
            raise AuthoredStageError(slide_index=index,
                stage="author" if source_plan_failure else "render",
                code=code if source_plan_failure or code.startswith("svg_common_header_") else "svg_validation_failed",
                retryable=False) from error
        return RETRY
    font_fallback = (rendered.quality.get("trusted_font_materialization") or {}).get("fallback")
    if ctx.source_reflow and isinstance(payload.get("source_preservation"), dict) and font_fallback is not None:
        if (not isinstance(font_fallback, dict)
                or font_fallback.get("schema") != "svg-template-glyph-fallback/v1"
                or str(font_fallback.get("canonical_svg_digest", "")).removeprefix("sha256:") != sha256_hex(final.encode())):
            raise AuthoredStageError(slide_index=index, stage="render",
                code="svg_template_fallback_binding_invalid", retryable=False)
        payload["source_preservation"] = {**payload["source_preservation"],
            "render_font_fallback": json.loads(json.dumps(font_fallback, ensure_ascii=False))}
    if cache_remeasurement and (
            sha256_hex(rendered.png) != cache_remeasurement.get("png_sha256")
            or str(rendered.quality.get("source_digest", "")).removeprefix("sha256:") != cache_remeasurement.get("source_sha256")
            or str(rendered.quality.get("png_digest", "")).removeprefix("sha256:") != cache_remeasurement.get("png_sha256")
            or rendered.quality.get("measurement_complete") is not True):
        raise AuthoredStageError(slide_index=index, stage="render", code="svg_cache_remeasurement_changed", retryable=False)
    _apply_common_header_quality(rendered.quality, final, ctx.snapshot.get("common_header"),
                                 header_page, furniture_receipt)
    if template_page is not None:
        from services.svg_templates.generation import apply_template_body_quality
        apply_template_body_quality(rendered.quality, final, ctx.snapshot, template_page)
    if not (ctx.source_reflow or ctx.raster_reconstruction):
        from services.generation_core.authoring.author_slide_svg import deck_structure_policy
        structure_policy, _redesign = deck_structure_policy(ctx.snapshot)
        if structure_policy is not None and structure_policy.connectors:
            # Only where the connector rule invites arrows (they are rare without it).
            from services.generation_core.drivers.svg.connector_direction import apply_connector_direction_quality
            apply_connector_direction_quality(rendered.quality, final, content)
    if not (ctx.source_reflow or ctx.raster_reconstruction):
        from services.authored_canvas import request_canvas_metadata
        from services.generation_core.drivers.svg.native_publish import canvas_point_per_px
        from services.generation_core.drivers.svg.native_requirements import (
            REQUIREMENTS_VERSION_V5, apply_requested_native_quality, requirements_revision, table_paint_policy)
        native_source = _native_source_content(request, index, ctx.count, content)
        apply_requested_native_quality(rendered.quality, payload, final, native_source,
            pt_per_px=canvas_point_per_px(request_canvas_metadata(request)),
            revision=requirements_revision(ctx.snapshot), table_paint=table_paint_policy(ctx.snapshot),
            **({"render_capture": rendered, "post_render": True, "paint_deferred": True}
               if requirements_revision(ctx.snapshot) == REQUIREMENTS_VERSION_V5 else {}))
        from services.generation_core.drivers.svg.server_chart import (
            apply_server_chart_grounding, server_chart_policy)
        if server_chart_policy(ctx.snapshot):
            apply_server_chart_grounding(rendered.quality, payload, final,
                                         [native_source, getattr(request, "content", None)])
            from services.generation_core.drivers.svg.undeclared_chart import apply_undeclared_chart_quality
            apply_undeclared_chart_quality(rendered.quality, final)
            from services.generation_core.drivers.svg.server_chart import apply_server_chart_admission
            apply_server_chart_admission(rendered.quality, payload, final, ctx.snapshot)
    elif ctx.source_reflow and payload.get("source_preservation", {}).get("whole_page_native_groups"):
        from services.authored_canvas import request_canvas_metadata
        from services.generation_core.drivers.svg.native_publish import canvas_point_per_px, page_native_objects
        from services.generation_core.drivers.svg.native_requirements import (
            REQUIREMENTS_VERSION_V4, REQUIREMENTS_VERSION_V5, requirements_revision,
        )

        from services.svg_cached_author_render_lineage import approved_sidecars
        objects, summary = page_native_objects(
            payload, pt_per_px=canvas_point_per_px(request_canvas_metadata(request)),
            verified_fixed_axis_migrations=approved_sidecars(payload),
            **({"revision": requirements_revision(ctx.snapshot)}
               if requirements_revision(ctx.snapshot) in (REQUIREMENTS_VERSION_V4, REQUIREMENTS_VERSION_V5) else {}))
        required = {item["element_id"] for item in payload["source_preservation"]["whole_page_native_groups"]}
        actual = {item["id"] for item in (objects or {}).get("objects", [])}
        if not required.issubset(actual):
            rendered.quality["passed"] = False
            rendered.quality.setdefault("failures", []).append({"kind": "source_native_chart_unprojectable",
                "missing_count": len(required - actual), "native_summary": summary})
    if ctx.source_reflow or ctx.raster_reconstruction:
        from services.generation_core.drivers.svg.native_chart_evidence import paint_probe
        from services.generation_core.drivers.svg.native_requirements import requirements_revision
        _apply_preserved_v5_chart_quality(rendered.quality, payload, final, content,
            revision=requirements_revision(ctx.snapshot),
            request=request, render_capture=rendered,
            paint_deferred=not _required_source_native_charts(ctx, payload),
            **({"paint_probe": paint_probe(ctx.snapshot)} if paint_probe(ctx.snapshot) is not None else {}))
    if timeline_source:
        apply_timeline_ink_quality(rendered.quality, final, timeline_source,
                                  **({"allow_unlabeled": True} if profile["version"] in (6, 7, 8) else {}))
    if profile and profile["version"] in (7, 8):
        from services.generation_core.drivers.svg.source_classification_association import (
            apply_source_classification_association,
        )
        apply_source_classification_association(rendered.quality, final, content)
        from services.generation_core.drivers.svg.source_paint_occlusion import apply_source_paint_occlusion
        apply_source_paint_occlusion(rendered.quality, final)
    from services.generation_core.drivers.svg.text_layout_integrity import (
        apply_text_layout_quality, native_membership, text_layout_policy)
    if not (ctx.source_reflow or ctx.raster_reconstruction) and text_layout_policy(ctx.snapshot):
        # Composed pages only: verbatim and reconstructed pages keep their source geometry.
        # Native objects are recognised by the rule of the pinned revision (v2: the
        # page's bound declarations, whatever the group's id).
        apply_text_layout_quality(rendered.quality, final, width=ctx.canvas.width_px,
                                  height=ctx.canvas.height_px, readability_policy=readability_policy,
                                  membership=native_membership(ctx.snapshot, payload, final))
    writing_hint = None
    if getattr(request, "writing_policy", None) is not None:
        from services.ppt_writing_visible import (
            assess_visible_nodes, svg_text_nodes,
        )

        from services.generation_core.drivers.svg.server_chart import server_chart_group_ids, server_chart_policy
        chart_groups = server_chart_group_ids(payload, final) if server_chart_policy(ctx.snapshot) else ()
        writing = assess_visible_nodes(svg_text_nodes(final, excluded_ids=chart_groups), source_values=source_values)
        substitution = payload["attempts"][-1].get("writing_policy_substitution")
        if substitution:
            writing["local_substitution"] = substitution
        # Expression preferences are diagnostics, not source-fidelity defects.
        # Preserve the measured text and never request a provider repair for them.
        writing["enforcement"] = "advisory"
        rendered.quality["writing_policy"] = writing
    from services.generation_core.drivers.svg.embed_assets import apply_vector_icon_quality
    apply_vector_icon_quality(rendered.quality, payload)
    from services.generation_core.drivers.svg.icon_use_policy import apply_icon_use_quality
    # Reads the page's requirement, which only a deck admitted with the icon-use policy records.
    apply_icon_use_quality(rendered.quality, payload)
    from services.generation_core.drivers.svg.bar_proportion import apply_bar_proportion_advisory
    # Advisory only until its precision is labelled: it never fails the page.
    apply_bar_proportion_advisory(rendered.quality, final, width=ctx.canvas.width_px, height=ctx.canvas.height_px)
    if template_page is not None and ctx.snapshot.get("source_frame_policy") == "source-frame/v2":
        from services.svg_templates.visual_audit import audit_page
        nav = None
        if ctx.snapshot.get("source_navigation_policy") == "source-path/v1":
            from services.source_content.template_titles import source_navigation_block
            nav = source_navigation_block(ctx.source_document, index)
        codes = audit_page(final, payload, navigation_id=nav.source_block_id if nav else None)
        rendered.quality["source_design_audit"] = {
            "revision": "source-design-audit/v1", "issues": codes, "enforcement": "advisory",
        }
        if codes:
            rendered.quality.setdefault("advisories", []).extend(
                {"kind": "svg_design_" + code} for code in codes)
    from services.svg_presentation_checkpoint import compact_browser_metrics, with_browser_metrics
    # Persist the measured metrics once; checkpoint and publication carry the
    # bound reference, and the readers below see the exact inline view.
    # Its encode/compare/fsync is blocking; the quality dict is this render's
    # own until the thread returns.
    measured_metrics = await asyncio.to_thread(compact_browser_metrics, rendered.quality)

    def measured():
        return with_browser_metrics(rendered.quality, measured_metrics)
    payload["attempts"][-1]["quality"] = rendered.quality
    if payload.get("fontAdvisories"):
        rendered.quality.setdefault("advisories", []).extend(payload["fontAdvisories"])
    if ordinal == 0 and (readability_policy is None or "initial_quality" not in payload):
        payload["initial_quality"] = {
            **rendered.quality, "stage": "first_response",
        }
    payload["last_valid_svg"] = final
    from services.generation_core.drivers.svg.terminal import record_last_valid_render
    # A no-op without the terminal-ladder pin: the attempt state this render was measured with.
    record_last_valid_render(ctx.snapshot, payload, final)
    clip_repair = await _local_text_clip_repair(ctx=ctx, request=request, presentation_id=presentation_id,
        index=index, content=content, payload=payload, svg=final, ordinal=ordinal, job=job,
        checkpoint=checkpoint, async_session_maker=async_session_maker, write_png=write_png,
        observations=observations, quality=measured(), template_page=template_page,
        recovery_readability_policy=recovery_readability_policy,
        template_source_manifest=template_source_manifest if template_page is not None else None,
        cache_remeasurement=cache_remeasurement, **({"local_trial": local_trial} if local_trial else {}))
    if clip_repair is not None:
        return clip_repair
    if not local_trial:
        # SVG_INSET_LOCAL_FIX (pinned at admission): a no-op for a deck admitted without it.
        inset_repair = await _local_text_inset_repair(ctx=ctx, request=request,
            presentation_id=presentation_id, index=index, content=content, payload=payload, svg=final,
            ordinal=ordinal, job=job, checkpoint=checkpoint, async_session_maker=async_session_maker,
            write_png=write_png, observations=observations, quality=measured(), template_page=template_page,
            recovery_readability_policy=recovery_readability_policy,
            template_source_manifest=template_source_manifest if template_page is not None else None,
            cache_remeasurement=cache_remeasurement)
        if inset_repair is not None:
            return inset_repair
    if (readability_policy is not None and rendered.quality.get("passed") is False
            and not payload.get("local_readability_repair") and not (header_page and header_page.get("applied"))
            and not (payload.get("source_preservation") or {}).get("template_composition")):
        from services.document_canvas_generation import minimal_svg_readability_repair
        from services.generation_core.drivers.svg.native_declarations import PAYLOAD_KEY

        native = payload.get(PAYLOAD_KEY) or {}
        if native.get("objects"):
            local = {"status": "page_recomposition_required", "reason": "native_data_requires_recomposition",
                     "provider_call_authorized": False}
        else:
            local = minimal_svg_readability_repair(final, measured())
        candidate = local.pop("svg", None)
        if candidate is not None and template_page is not None:
            import xml.etree.ElementTree as ET
            from services.svg_templates.generation import compose_template_page
            try:
                compose_template_page(ctx.snapshot, candidate, template_page, allow_existing=True,
                                      source_manifest=template_source_manifest)
            except (ValueError, ET.ParseError):
                candidate = None
                local = {**local, "status": "page_recomposition_required",
                         "reason": "template_fixed_frame_protected", "provider_call_authorized": False}
        payload["local_readability_repair"] = local
        if candidate is not None:
            if ctx.source_reflow:
                from services.svg_contract import source_digest

                # Existing exact text/image/native-table verification remains
                # authoritative after a local typography-only candidate.
                payload["source_preservation"] = {**payload["source_preservation"],
                    "svg_digest": source_digest(candidate)}
            payload["svg_content"] = candidate
            await checkpoint(job, index, payload=payload)
            result = await _attempt_render(ctx=ctx, request=request, presentation_id=presentation_id,
                index=index, content=content, payload=payload, svg=candidate, ordinal=ordinal,
                job=job, checkpoint=checkpoint, async_session_maker=async_session_maker, write_png=write_png,
                recovery_readability_policy=None, allow_existing_common_header=False, observations=observations,
                allow_existing_template=template_page is not None, **({"local_trial": local_trial} if local_trial else {}))
            local["remeasured"] = True
            local["remeasurement_passed"] = bool(payload.get("quality", {}).get("passed")) if result is not RETRY else False
            await checkpoint(job, index, payload=payload)
            return result
    if local_trial and (rendered.quality.get("passed") is not True or local_trial == _NATIVE_BOUND_TRIAL
                        and not _native_record_binds(payload, final)):
        # A local candidate is kept only when every check passes and its native objects
        # still bind the measured page; its caller restores the page.
        return LOCAL_TRIAL_FAILED
    if (rendered.quality.get("passed") is False and not payload.get("repair_unavailable")
            and (ordinal == 0 or ordinal == 1 and source_structural_visual_retry(ctx, payload, index=index))):
        repair_cause = static_cause(rendered.quality.get("failures", []))
        header_body_hint = _common_header_body_repair_hint(measured(), ctx.snapshot.get("common_header"))
        table_pitch = native_table_line_pitch_hint(measured(), final, payload.get("source_preservation"))
        timeline_collisions = rendered.quality.get("timeline_caption_ink", {}).get("collisions")
        classification = rendered.quality.get("source_classification_association", {})
        paint_occlusion = rendered.quality.get("source_paint_occlusion", {})
        from services.generation_core.drivers.svg.native_requirements import (
            native_chart_repair_hint, requirements_revision,
        )
        chart_hint = native_chart_repair_hint(measured(), revision=requirements_revision(ctx.snapshot))
        from services.generation_core.drivers.svg.undeclared_chart import undeclared_chart_repair_hint
        undeclared_hint = undeclared_chart_repair_hint(rendered.quality)
        from services.generation_core.drivers.svg.text_layout_integrity import text_layout_repair_hint
        text_layout_hint = text_layout_repair_hint(rendered.quality)
        from services.generation_core.drivers.svg.icon_use_policy import icon_use_repair_hint
        icon_use_hint = icon_use_repair_hint(rendered.quality)
        v2_hint = None
        if repair_hint_v2_policy(ctx.snapshot):
            # SVG_REPAIR_HINT_V2, pinned at admission: every failing class in one hint.
            from services.generation_core.drivers.svg import repair_hint_v2 as v2

            defects = []
            if paint_occlusion.get("status") in {"occluded", "unproven"}:
                from services.generation_core.drivers.svg.source_paint_occlusion import source_paint_repair_hint

                defects.append(v2.Defect(v2.PRIORITY_SOURCE_PAINT, "source_paint_occlusion",
                                         source_paint_repair_hint(measured(), content)))
            if classification.get("status") == "unproven":
                defects.append(v2.Defect(v2.PRIORITY_SOURCE_CLASSIFICATION, "source_classification",
                                         _source_classification_hint(rendered.quality, content)))
            if timeline_collisions:
                defects.append(v2.Defect(v2.PRIORITY_TIMELINE, "timeline_caption",
                                         v2.timeline_hint(timeline_collisions)))
            defects.append(v2.Defect(v2.PRIORITY_TEMPLATE_REGION, "template_region",
                                     template_region_hint(rendered.quality, limit=None)))
            header_v2 = _common_header_body_repair_hint(measured(), ctx.snapshot.get("common_header"), limit=None)
            defects.append(v2.Defect(v2.PRIORITY_COMMON_HEADER, "common_header", header_v2))
            defects.append(v2.Defect(v2.PRIORITY_NATIVE_CHART, "native_chart", chart_hint))
            defects.append(v2.Defect(v2.PRIORITY_UNDECLARED_CHART, "undeclared_chart",
                                     undeclared_chart_repair_hint(rendered.quality, limit=None)))
            if table_pitch:
                defects.append(v2.Defect(v2.PRIORITY_TABLE_PITCH, "native_table_line_pitch", json.dumps(
                    {"kind": "svg_readability_repair", "native_table_line_pitch": table_pitch},
                    ensure_ascii=False, separators=(",", ":"))))
            defects.append(v2.Defect(v2.PRIORITY_TEXT_LAYOUT, "text_layout", text_layout_hint))
            defects.append(v2.Defect(v2.PRIORITY_ICON_USE, "icon_use", icon_use_hint))
            if readability_policy is not None:
                defects.append(v2.Defect(v2.PRIORITY_READABILITY, "readability", v2.readability_hint(
                    rendered.quality, readability_policy, payload.get("local_readability_repair"))))
            witnesses_v2 = text_overlap_witnesses(measured())
            if witnesses_v2:
                defects.append(v2.Defect(v2.PRIORITY_TEXT_OVERLAP, "text_overlap", json.dumps(
                    {"kind": "text_overlap_witnesses", "witnesses": witnesses_v2,
                     "instruction": TEXT_OVERLAP_INSTRUCTION}, ensure_ascii=False, separators=(",", ":"))))
            from services.generation_core.drivers.svg.native_requirements import (
                native_table_repair_hint as native_table_repair_hint_v2, table_paint_policy as table_paint_policy_v2)
            if table_paint_policy_v2(ctx.snapshot):
                defects.append(v2.Defect(v2.PRIORITY_TABLE_DROP, "native_table_drop",
                                         native_table_repair_hint_v2(rendered.quality)))
            defects.append(v2.Defect(v2.PRIORITY_WRITING, "writing_policy", writing_hint))
            if not any(item.hint for item in defects):
                defects.append(v2.Defect(v2.PRIORITY_FALLBACK, "quality_failures", v2.fallback_hint(rendered.quality)))
            v2_hint = v2.compose_repair_hint(defects)
            top = min((item for item in defects if item.hint), key=lambda item: item.priority)
            if top.name == "common_header":
                repair_cause = static_cause(validation_error="svg_common_header_body_intrusion")
        if v2_hint is not None:
            hint = v2_hint
        elif paint_occlusion.get("status") in {"occluded", "unproven"}:
            from services.generation_core.drivers.svg.source_paint_occlusion import source_paint_repair_hint

            hint = source_paint_repair_hint(measured(), content)
        elif classification.get("status") == "unproven":
            hint = _source_classification_hint(rendered.quality, content)
        elif timeline_collisions:
            hint = json.dumps({"kind": "timeline_caption_bar_ink_overlap",
                "instruction": "Preserve every source date, duration and dependency. Wrap the task caption in its explanation area and adjust the explanation and bars together until all caption glyphs are clear of the bars. Do not hide, clip or shrink required text.",
                "witnesses": timeline_collisions[:3]}, ensure_ascii=False)[:3000]
        elif template_region_hint(rendered.quality):
            hint = template_region_hint(rendered.quality)
        elif header_body_hint:
            hint = header_body_hint
            repair_cause = static_cause(validation_error="svg_common_header_body_intrusion")
        elif chart_hint:
            hint = chart_hint
        elif undeclared_hint:
            hint = undeclared_hint
        elif table_pitch:
            hint = json.dumps({"kind": "svg_readability_repair", "native_table_line_pitch": table_pitch},
                ensure_ascii=False, separators=(",", ":"))[:3000]
        elif text_layout_hint:
            hint = text_layout_hint
        elif icon_use_hint:
            hint = icon_use_hint
        elif readability_policy is not None:
            hint = json.dumps({"kind": "svg_readability_repair", "failures": rendered.quality.get("failures", []),
                "physical_page": {key: readability_policy[key] for key in ("purpose", "width_emu", "height_emu", "minimum_font_pt")},
                **({"quality_target_font_pt": readability_policy["quality_target_font_pt"]}
                   if "quality_target_font_pt" in readability_policy else {}),
                "local_repair": payload.get("local_readability_repair"),
                "instruction": "Repair only the smallest failing region, preserving every word, number, unit, relation and page count. Enlarge space or reflow related objects together. Never shrink fonts, hide or delete content. If local repair cannot fit, freely recompose this same page on the exact canvas; if still impossible, fail with physical_space_insufficient."}, ensure_ascii=False)[:3000]
        else:
            hint = json.dumps(measured(), ensure_ascii=False)[:3000]
        icon_use_selected = icon_use_hint is not None and hint == icon_use_hint
        if v2_hint is None:
            hint = with_text_overlap_witnesses(hint, text_overlap_witnesses(measured()))
            if writing_hint:
                hint = (writing_hint + "\n" + hint)[:3000]
            if icon_use_hint and not icon_use_selected:
                # Another defect chose the hint; the required icon stays named in the same repair.
                hint = (icon_use_hint + "\n" + hint)[:3000]
            from services.generation_core.drivers.svg.native_requirements import (
                native_table_repair_hint, table_paint_policy)
            table_hint = native_table_repair_hint(rendered.quality) if table_paint_policy(ctx.snapshot) else None
            if table_hint:
                # Whatever defect chose the hint, a dropped table's reason is named in the same repair.
                hint = (table_hint + "\n" + hint)[:3000]
        payload["repair_hint"] = hint
        payload["svg_content"] = None
        payload["next_attempt_cause"] = repair_cause
        await checkpoint(job, index, payload=payload)
        return RETRY
    # Check the final measured candidate after the provider retry decision.
    # A contrast defect alone must not initiate another paid model call.
    if ctx.source_reflow and rendered.quality.get("passed") is True:
        from services.generation_core.drivers.svg.text_layout_integrity import measured_body_contrast
        contrast = await asyncio.to_thread(
            measured_body_contrast, final, measured().get("browser_metrics"), rendered.png)
        rendered.quality["body_contrast"] = contrast
        if contrast["collapsed"]:
            if local_trial:
                return LOCAL_TRIAL_FAILED
            rendered.quality.update(passed=False, verified=False)
            rendered.quality.setdefault("failures", []).append({"kind": "svg_source_text_contrast_collapsed"})
    if payload.get("repair_unavailable") and not ctx.raster_reconstruction:
        rendered.quality["passed"] = False
        rendered.quality.setdefault("failures", []).append({"kind": "provider_repair_unavailable"})
    if ctx.canonical_assets:
        import xml.etree.ElementTree as ET
        used = {node.get("href") for node in ET.fromstring(final).iter()
                if node.tag.rsplit("}", 1)[-1] == "image" and node.get("href") in ctx.manifests[index]}
        omitted = sorted(set(ctx.manifests[index]) - used)
        rendered.quality["sourceImages"] = {
            "offered": sorted(ctx.manifests[index]), "used": sorted(used), "omitted": omitted,
        }
        required_omitted = []
        for slot in omitted:
            item = ctx.manifests[index][slot]
            policy = item.get("policy") if isinstance(item, dict) else None
            # Only an explicit optional policy permits omission. Missing or
            # malformed flags retain the source-preservation failure boundary.
            if (not isinstance(policy, dict) or policy.get("required") is not False
                    or policy.get("allowOmit") is not True):
                required_omitted.append(slot)
        if required_omitted:
            rendered.quality["passed"] = False
            rendered.quality.setdefault("failures", []).append({
                "kind": "source_image_omitted", "slotIds": required_omitted,
            })
    # The PNG write is an atomic fsync; keep the blocking I/O off the loop.
    png_fields = await asyncio.to_thread(write_png, rendered.png)
    payload.update(svg_content=final, source_digest=sha256_hex(final.encode()),
                   quality=rendered.quality, **png_fields)
    glyph_quality = rendered.quality.get("fixed_glyph_preview")
    if glyph_quality is not None:
        envelope = payload.get("svgAssetManifest") or {}
        placement = envelope.get("screenPlacement") or {}
        selection = ctx.snapshot.get("svg_template") or {}
        if (template_page is None or not isinstance(placement.get("sha256"), str)
                or envelope.get("slideRevision") is None
                or glyph_quality.get("pngDigest") != rendered.quality.get("png_digest")
                or glyph_quality.get("canonicalSvgDigest") != rendered.quality.get("source_digest")):
            raise AuthoredStageError(slide_index=index, stage="render",
                code="svg_template_glyph_receipt_invalid", retryable=False)
        payload["fixedGlyphPreview"] = {
            **glyph_quality,
            "fontManifestDigest": (rendered.quality.get("trusted_font_materialization") or {}).get("manifest_digest"),
            "screenPlacementDigest": placement["sha256"],
            "slideRevision": envelope["slideRevision"],
            "templatePin": selection.get("template_pin"),
            "frameId": template_page["frame_id"],
            "frameDigest": template_page["frame_digest"],
            "adaptationDigest": template_page["adaptation_digest"],
        }
    elif payload.get("fixedGlyphPreview") is not None:
        raise AuthoredStageError(slide_index=index, stage="render",
            code="svg_template_glyph_receipt_stale", retryable=False)
    header_failures = [failure for failure in rendered.quality.get("failures", [])
                       if str(failure.get("kind", "")).startswith("svg_common_header_")]
    if header_failures:
        await checkpoint(job, index, payload=payload)
        raise AuthoredStageError(slide_index=index, stage="render",
                                code=header_failures[0]["kind"], retryable=False)
    if cache_remeasurement:
        from services.svg_classification_remeasurement import remeasurement_digest
        cache_remeasurement.update(status="completed" if rendered.quality.get("passed") is True else "failed",
            remeasured_metrics_digest=remeasurement_digest(measured().get("browser_metrics")))
    if rendered.quality.get("source_paint_occlusion", {}).get("status") in {"occluded", "unproven"}:
        status = rendered.quality["source_paint_occlusion"]["status"]
        await checkpoint(job, index, payload=payload)
        raise AuthoredStageError(slide_index=index, stage="render",
            code="svg_source_paint_occluded" if status == "occluded" else "svg_source_paint_unproven", retryable=False)
    if rendered.quality.get("source_classification_association", {}).get("status") == "unproven":
        await checkpoint(job, index, payload=payload)
        raise AuthoredStageError(slide_index=index, stage="author",
            code="svg_source_classification_missing", retryable=False)
    if timeline_source and rendered.quality.get("timeline_caption_ink", {}).get("collisions"):
        # The first failure already took the bounded repair path above. Persist
        # the second measured witness, then reject this candidate page.
        await checkpoint(job, index, payload=payload)
        raise AuthoredStageError(slide_index=index, stage="render",
            code="svg_timeline_caption_ink_failed", retryable=False)
    if ctx.source_reflow and rendered.quality.get("body_contrast", {}).get("collapsed"):
        await checkpoint(job, index, payload=payload)
        raise AuthoredStageError(slide_index=index, stage="render",
            code="svg_source_text_contrast_collapsed", retryable=False)
    if profile and profile["version"] in (7, 8) and rendered.quality.get("passed") is not True:
        await checkpoint(job, index, payload=payload)
        raise AuthoredStageError(slide_index=index, stage="render",
            code="svg_source_quality_failed", retryable=False)
    if ctx.source_reflow:
        if rendered.quality.get("passed") is not True:
            raise AuthoredStageError(slide_index=index, stage="render",
                code="svg_source_quality_failed", retryable=False)
        rendered.quality.update(verified=True, semantic_review="source_preservation_verified")
        payload["source_preservation"]["rendering_verified"] = True
    await checkpoint(job, index, payload=payload)
    return payload, None if ctx.source_reflow else rendered.png
