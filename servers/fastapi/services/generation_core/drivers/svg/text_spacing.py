"""Bounded, advisory spacing evidence from measured glyph ink.

No aesthetic gap threshold is a failure. SVG text ownership establishes a
multiline text block; aligned separate text owners only establish neighbouring
blocks, not semantic paragraphs or labels. Ink-top pitch is not baseline pitch.
Changing a gap needs a separate candidate and full geometry/content evidence;
this observer never edits source, changes floors or schedules a repair.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from xml.etree import ElementTree as ET

from services.generation_core.drivers.svg.local_page_repair import translate_scale_affine
from services.generation_core.drivers.svg.text_layout_integrity import (
    PARAGRAPH_ALIGNMENT_PX, PARAGRAPH_FONT_TOLERANCE_PX, SAME_LINE_CENTRE_EM,
    SAME_LINE_GAP_EM, _container, _measured_items, _number, _style,
)

DIAGNOSTIC_KEY = "text_spacing_diagnostics"
_WITNESS_LIMIT = 8


def _aligned(first, second):
    a, b = first["box"], second["box"]
    return min(a[2], b[2]) > max(a[0], b[0]) and any(
        abs(x - y) <= PARAGRAPH_ALIGNMENT_PX
        for x, y in ((a[0], b[0]), (a[2], b[2]), ((a[0] + a[2]) / 2, (b[0] + b[2]) / 2))
    )


def _rows(pieces):
    rows = []
    for piece in sorted(pieces, key=lambda p: (p["box"][1], p["box"][0])):
        box, font = piece["box"], piece["font"]
        for row in rows:
            other = row["box"]
            if (abs(font - row["font"]) <= PARAGRAPH_FONT_TOLERANCE_PX
                    and abs((box[1] + box[3] - other[1] - other[3]) / 2) <= SAME_LINE_CENTRE_EM * font
                    and max(box[0] - other[2], other[0] - box[2]) <= SAME_LINE_GAP_EM * font):
                row["box"] = (min(box[0], other[0]), min(box[1], other[1]),
                              max(box[2], other[2]), max(box[3], other[3]))
                row["qids"].update(piece["qids"])
                break
        else:
            rows.append({**piece, "qids": set(piece["qids"])})
    return rows


def text_spacing_diagnostics(svg, metrics, *, width, height, membership):
    """Observe local line/block gaps without adding publication or repair gates."""
    texts, containers = _measured_items(svg, metrics, membership)
    root = ET.fromstring(svg)
    nodes = list(root.iter())
    parents = {child: parent for parent in nodes for child in parent}
    qids = {node: f"svg-{index}" for index, node in enumerate(nodes)}
    measured = {item.get("qid"): item for item in metrics.get("elements") or () if isinstance(item, Mapping)}
    owners, scopes, incomplete_owners = {}, {}, set()
    skipped = Counter()
    for text in texts:
        if text["native_table"]:
            continue
        node = nodes[text["order"]]
        chain, ancestor = [], node
        while ancestor is not None:
            chain.append(ancestor)
            ancestor = parents.get(ancestor)
        owner = next((item for item in chain if item.tag.rsplit("}", 1)[-1] == "text"), None)
        if owner is None:
            skipped["text_owner_unavailable"] += 1
            continue
        owner_qid = qids[owner]
        if not text["vertical_ink"]:
            skipped["glyph_ink_unavailable"] += 1
            incomplete_owners.add(owner_qid)
            continue
        font = text["font_px"]
        if not _number(font) or font <= 0:
            skipped["font_size_unavailable"] += 1
            incomplete_owners.add(owner_qid)
            continue
        # Font-relative gaps need the same coordinate system as computed font
        # size. Translation is safe; rotation, scaling and vertical text are not.
        unsupported = measured[text["qid"]].get("rotation_degrees") not in (None, 0)
        for element in chain:
            style = _style(element)
            affine = translate_scale_affine(element.get("transform"))
            if (affine is None or affine[:2] != (1.0, 1.0)
                    or style.get("transform", "none") != "none"
                    or style.get("writing-mode", element.get("writing-mode", "horizontal-tb"))
                    not in ("horizontal-tb", "lr", "lr-tb")
                    or element.tag.rsplit("}", 1)[-1] == "textPath"):
                unsupported = True
                break
        if unsupported:
            skipped["text_axes_unsupported"] += 1
            incomplete_owners.add(owner_qid)
            continue
        owners.setdefault(owner_qid, []).extend(
            {"box": box, "font": font, "qids": {text["qid"]}} for box in text["fragments"]
        )
        container = _container(text, containers, width * height)
        parent = parents.get(owner)
        scope = container["qid"] if container else (
            qids[parent] if parent is not None and parent.tag.rsplit("}", 1)[-1] == "g"
            and parent.get("id") != "svg-system-template-body" else None
        )
        scopes.setdefault(owner_qid, set()).add(scope)

    observations, count = [], 0

    def observe(first, second, relation, scope):
        nonlocal count
        a, b = first["box"], second["box"]
        font = max(first["font"], second["font"])
        gap, pitch = b[1] - a[3], b[1] - a[1]
        count += 1
        if len(observations) < _WITNESS_LIMIT:
            observations.append({
                "relation": relation, "scope_qid": scope,
                "before_qids": sorted(first["qids"])[:4], "after_qids": sorted(second["qids"])[:4],
                "ink_gap_px": round(gap, 2), "ink_gap_em": round(gap / font, 3),
                "ink_top_pitch_px": round(pitch, 2), "ink_top_pitch_em": round(pitch / font, 3),
                "reference_font_px": round(font, 2),
                "reason": "measured_ink_gap", "basis": "glyph_ink",
            })

    blocks = {}
    for owner, pieces in owners.items():
        if owner in incomplete_owners:
            continue
        rows = sorted(_rows(pieces), key=lambda row: (row["box"][1], row["box"][0]))
        for first, second in zip(rows, rows[1:]):
            if _aligned(first, second) and abs(first["font"] - second["font"]) <= PARAGRAPH_FONT_TOLERANCE_PX:
                observe(first, second, "multiline_text", owner)
        # An owner spanning different containers or different type sizes does
        # not establish a comparable neighbouring paragraph/label block.
        if len(scopes[owner]) != 1 or None in scopes[owner]:
            continue
        if max(row["font"] for row in rows) - min(row["font"] for row in rows) > PARAGRAPH_FONT_TOLERANCE_PX:
            continue
        box = (min(row["box"][0] for row in rows), min(row["box"][1] for row in rows),
               max(row["box"][2] for row in rows), max(row["box"][3] for row in rows))
        blocks.setdefault(next(iter(scopes[owner])), []).append(
            {"box": box, "font": rows[0]["font"], "qids": {owner}}
        )
    for scope, items in blocks.items():
        for first in items:
            following = [other for other in items if other["box"][1] > first["box"][1]
                         and _aligned(first, other)
                         and abs(first["font"] - other["font"]) <= PARAGRAPH_FONT_TOLERANCE_PX]
            if following:
                observe(first, min(following, key=lambda item: item["box"][1]), "aligned_text_blocks", scope)
    return {
        "version": "svg-text-spacing-observation/v1", "mode": "advisory",
        "observation_count": count, "observations": observations,
        "omitted_count": max(0, count - len(observations)), "skipped_counts": dict(skipped),
        "limitations": ["ink_top_is_not_baseline", "paragraph_and_label_semantics_unproven",
                        "no_aesthetic_threshold_or_automatic_correction"],
    }
