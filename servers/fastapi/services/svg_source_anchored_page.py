"""Bound source geometry inside a registered template's body, before frame composition."""
from __future__ import annotations

from io import BytesIO
import json
import math
import time
import xml.etree.ElementTree as ET

from PIL import ImageFont

from services.svg_contract import SVG_NS, source_digest
from services.svg_source_layout import _cells, _ranges, bind_whole_page_source_svg, source_pages
from services.svg_source_template_layout import (
    _LOCAL_CANCEL, _LOCAL_LIMIT, _check_local_budget, _project_blocks, _source_frames,
    measured_text_height, page_roles, text_metrics, wrap_source_text,
)
from services.svg_templates.frame_fonts import font_validation_scope, verify_font_asset, verify_font_text
from services.generation_core.drivers.svg.source_fallback import _node, _shape


def _text(parent, element_id, text, rect, *, faces, fonts, ink, floor, emphasis=False):
    x, y, w, h = rect
    for face in sorted(faces, key=lambda a: abs(a.weight - (700 if emphasis else 400))):
        _check_local_budget()
        try:
            verify_font_text(face, text)
        except ValueError as exc:
            if str(exc) != "svg_template_font_glyph_missing":
                raise
            continue
        key = (face.digest, face.collection_index)
        if key not in fonts:
            fonts[key] = ImageFont.truetype(BytesIO(verify_font_asset(face)), 20,
                                            index=face.collection_index)
        font = fonts[key]
        ascent, advance = text_metrics(font)
        for size in (max(floor, 24 if emphasis else 18), floor):
            try:
                ends = wrap_source_text(text, w, size, font, policy="latin-token/v1")
            except ValueError as exc:
                if str(exc) != "svg_source_text_box_unfit":
                    raise
                continue
            if measured_text_height(len(ends), size, font) > h:
                continue
            node = _node(parent, "text", id=element_id, x=x, y=y+size*ascent,
                         font_family=face.family, font_weight=face.weight, font_size=size, fill=ink)
            for i, (start, end) in enumerate(_ranges(text, ends)):
                line = _node(node, "tspan", x=x, y=y+size*(ascent+i*advance)) if i else node
                line.text = text[start:end]
            return
    raise ValueError("svg_source_text_box_unfit")


def _table(root, block, fact, rect, background, style):
    x, y, w, h = rect
    rows, cells = _cells(block)
    # The SVG writer rounds to hundredths. Quantize shared edges once, then
    # subtract them so adjacent and spanning cells have identical boundaries.
    xs = [round(x + w*i/len(rows[0]), 2) for i in range(len(rows[0])+1)]
    ys = [round(y + h*i/len(rows), 2) for i in range(len(rows)+1)]
    group = _node(root, "g", id=fact["element_id"])
    for r, c, rs, cs, _ in cells:
        _node(group, "rect", x=xs[c], y=ys[r], width=xs[c+cs]-xs[c], height=ys[r+rs]-ys[r],
              fill=background, stroke=style["ink"], stroke_width=1)
    for (r, c, rs, cs, cell), source in zip(cells, fact["cells"], strict=True):
        _text(group, source["element_id"], cell["text"],
              (xs[c]+3, ys[r]+3, xs[c+cs]-xs[c]-6, ys[r+rs]-ys[r]-6), emphasis=r == 0, **style)


def _intersects(a, b):
    x, y, w, h = a
    u, v, s, t = b
    return min(x+w, u+s) > max(x, u)+.001 and min(y+h, v+t) > max(y, v)+.001


def _backdrop(block):
    # Only transparent inherited artwork below slide objects can underlay text.
    data = block.payload
    return (block.kind == "image" and data.get("inherited") is True
            and data.get("sourceLayer") in {"master", "layout"}
            and (data.get("rasterAlpha") or {}).get("state") == "partially_transparent")


def _separate_text_margins(projected):
    """Split a narrow overlap of adjacent text frames, then remeasure both labels."""
    labels = [(i, list(rect)) for i, (b, rect) in enumerate(projected) if b.kind == "text"]
    for j, (_, a) in enumerate(labels):
        _check_local_budget()
        for _, b in labels[:j]:
            if not _intersects(a, b):
                continue
            for axis in (1, 0):
                size = axis + 2
                left, right = sorted((a, b), key=lambda r: r[axis])
                overlap = left[axis] + left[size] - right[axis]
                if not 0 < overlap <= min(left[size], right[size]) * .25:
                    continue
                left[size] -= overlap / 2
                right[axis] += overlap / 2
                right[size] -= overlap / 2
                break
    for i, rect in labels:
        projected[i] = (projected[i][0], tuple(rect))


def _draw(root, blocks, facts, context, frame, snapshot, roles, minimum):
    from services.svg_source_charts import source_chart_payload
    from services.generation_core.drivers.svg.server_chart import SOURCE_LABEL_RENDERERS

    if not blocks:
        return
    region = context["body_region"]
    box = dict(x=region["x"]+3, y=region["y"]+3, width=region["width"]-6, height=region["height"]-6)
    if min(box["width"], box["height"]) <= 0:
        raise ValueError("svg_source_layout_candidate_unavailable")
    frames = _source_frames(blocks, allow_lines=True)
    if not frames:
        raise ValueError("svg_source_layout_candidate_unavailable")
    bg = context["body_background"]
    style = dict(faces=frame.font_manifest.assets, fonts={}, ink=bg["text_color"],
                 floor=math.ceil(minimum*100)/100)
    occupied = [tuple(r[k] for k in ("x", "y", "width", "height")) for r in context["forbidden_regions"]]
    ordered = sorted(blocks, key=lambda b: (not _backdrop(b), b.kind != "shape", b.order))
    projected = list(_project_blocks(ordered, frames, box))
    _separate_text_margins(projected)
    for block, rect in projected:
        fact = facts[block.source_block_id]
        x, y, w, h = rect
        if any(_intersects(rect, other) for other in occupied):
            raise ValueError("svg_source_content_boxes_overlap")
        if block.kind != "shape" and not _backdrop(block):
            occupied.append(rect)
        if block.kind == "text":
            _text(root, fact["element_id"], block.payload["text"], rect,
                  emphasis=roles[block.source_block_id] == "heading", **style)
        elif block.kind == "table":
            _table(root, block, fact, rect, bg["mean_color"], style)
        elif block.kind == "image":
            _node(root, "image", id=fact["element_id"], x=x, y=y, width=w, height=h,
                  href=fact["slot_id"], preserveAspectRatio="xMidYMid meet")
        elif block.kind == "shape":
            geometry = block.payload["geometry"]
            if (block.payload.get("preset") not in {"rect", "ellipse", "roundRect", "line", "straightConnector1"}
                    and not block.payload.get("customGeometry")) or any(
                    key in block.payload for key in ("headEnd", "tailEnd", "stCxn", "endCxn")) or geometry.get("rotationDegrees"):
                raise ValueError("svg_source_layout_candidate_unavailable")
            projected = dict(geometry, x=x, y=y, cx=w, cy=h)
            shape = block.model_copy(update={"payload": dict(block.payload, geometry=projected)})
            _shape(root, fact, shape, scale_x=1, scale_y=1, fallback_box=None)
            root[-1].set("stroke", style["ink"])
        elif block.kind == "chart" and snapshot.get("server_chart_render") in SOURCE_LABEL_RENDERERS:
            raw = source_chart_payload(block, snapshot["source_chart_contract"])
            _node(root, "g", id=fact["element_id"], data_native_chart=json.dumps(raw, ensure_ascii=False),
                  data_chart_render=snapshot["server_chart_render"], data_chart_box=" ".join(map(str, rect)))
        else:
            raise ValueError("svg_source_layout_candidate_unavailable")


@font_validation_scope()
def anchored_page(manifest, index, snapshot, context, *, source_images, image_slots,
                  min_font_size_px, width, height, max_layout_candidates=3, local_layout_budget_ms=1500,
                  deadline=None, check_cancelled=None, _validated_pages=None):
    from services.generation_core.authoring.author_slide_svg import SvgAuthorResult
    from services.generation_core.authoring.author_source_svg_layout import _whole_page_facts
    from services.generation_core.drivers.svg.native_declarations import extract_native_declarations
    from services.source_content.retention import retention_from_author_root, retention_policy
    from services.source_content.template_composition import source_frame_content, verify_source_frame_content
    from services.svg_source_charts import source_chart_render_labels
    from services.svg_templates.generation import context_frame

    if _validated_pages is not None and _validated_pages is not manifest.units:
        raise ValueError("svg_source_validated_pages_identity_mismatch")
    pages = (source_pages(manifest, chart_contract=snapshot.get("source_chart_contract"))
             if _validated_pages is None else _validated_pages)
    if max_layout_candidates < 1 or local_layout_budget_ms <= 0 or not math.isfinite(min_font_size_px) or min_font_size_px <= 0:
        raise ValueError("svg_source_layout_budget_invalid")
    started = time.monotonic()
    _LOCAL_LIMIT.set(min(started + local_layout_budget_ms/1000, deadline or float("inf")))
    _LOCAL_CANCEL.set(check_cancelled)
    page = pages[index]
    images = {b.source_block_id for b in page.blocks if b.kind == "image"}
    if set(image_slots) != images or len(set(image_slots.values())) != len(images) or set(source_images) != set(image_slots.values()):
        raise ValueError("svg_source_image_occurrence_mismatch")
    try:
        _check_local_budget()
        if context["page_index"] != index or context["page_count"] != len(pages):
            raise ValueError("svg_template_page_context_invalid")
        frame = context_frame(snapshot, context)
        if frame.digest != context["frame_digest"]:
            raise ValueError("svg_template_page_context_invalid")
        root = ET.Element(f"{{{SVG_NS}}}svg", dict(width=str(width), height=str(height), viewBox=f"0 0 {width} {height}"))
        retention = retention_from_author_root(root, manifest, index, retention_policy(snapshot))
        proof = source_frame_content(manifest, index, snapshot, context)
        accounted = verify_source_frame_content(proof, manifest, index, style_digest=snapshot["digest"])
        facts = _whole_page_facts(page, image_slots)
        by_id = {fact["source_id"]: fact for fact in facts}
        required = set(retention["required_block_ids"] if retention else by_id) - accounted
        blocks = [b for b in page.blocks if b.source_block_id in required]
        _draw(root, blocks, by_id, context, frame, snapshot, page_roles(manifest, index), min_font_size_px)
        labels = (source_chart_render_labels(manifest, index, snapshot)
                  if any(b.kind == "chart" for b in blocks) else None)
        declarations = extract_native_declarations(root, source_chart_labels=labels)
        if declarations and declarations["dropped"]:
            raise ValueError("svg_source_chart_declaration_missing")
        _check_local_budget()
        svg, preservation = bind_whole_page_source_svg(ET.tostring(root, encoding="unicode"), manifest, index,
            facts=facts, width=width, height=height, style_snapshot=snapshot, minimum_font_px=min_font_size_px,
            _validated_pages=pages, native_declarations=declarations, source_content_retention=retention,
            source_frame_content=proof)
        _check_local_budget()
    except (ValueError, KeyError) as exc:
        reason = {"svg_source_layout_search_budget_exhausted": "layout_search_budget_exhausted",
                  "svg_source_content_boxes_overlap": "layout_collision_unresolved",
                  "svg_source_text_box_unfit": "layout_overflow_unresolved"}.get(str(exc), "layout_candidate_unavailable")
        return dict(escalation_reason=reason, model_layout_allowed=True, model_calls=0,
                    composition_mode="free-svg", attempted_layout_ids=["source_geometry"])
    receipt = dict(contract_version="svg-static/v1", style_digest=snapshot["digest"], source_digest=source_digest(svg),
                   validation_error=None, authoring_path="server_template_layout", model_calls=0,
                   source_authoring_contract=snapshot["source_authoring_contract"], source_preservation=preservation,
                   layout_strategy="source_geometry", elapsed_ms=(time.monotonic()-started)*1000)
    if retention is not None:
        receipt["source_content_retention"] = retention
    if proof is not None:
        receipt["source_frame_content"] = proof
    return SvgAuthorResult(svg, "", receipt, declarations)
