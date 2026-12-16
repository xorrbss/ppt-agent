"""Authorize a single-page design pass against verified paint from an immutable parent."""
from __future__ import annotations

import asyncio
from collections import Counter

from lxml import etree

from services.database import async_session_maker
from services.source_content.security import secure_xml
from services.svg_contract import source_digest
from .assets import unpack_record
from .composition import compose
from .documents import get_page
from .premium_author import PremiumAuthorError, author_layer
from .premium_layers import render_layer
from .premium_panel_vectors import panel_accents
from .premium_text import BodyTextTrace, bind_lines, collect_paragraphs, envelope
from .registered_body import _region
from .source_preview import _render


def _text_owners(items):
    """Only attribute an exact, unambiguous source label to a measured box."""
    owners = {}
    for item in items:
        if item.get("kind") != "text" or not item.get("id"):
            continue
        key = " ".join(item.get("text", "").split())
        if key:
            owners[key] = None if key in owners else item
    return owners


def _independent_text(node, source):
    """Only move plain, unambiguous text. Grouped, rotated and locked runs stay put."""
    if (not source or source.get("role") not in (None, "body", "content", "text")
            or source.get("group_id") is not None or source.get("connector")
            or source.get("geometry") or source.get("primitive") not in (None, "rect")
            or source.get("locked") or source.get("rotation") or source.get("fill")
            or len(node) or any(k in node.attrib for k in (
                "transform", "rotate", "style", "dx", "dy", "textLength", "clip-path", "filter"))):
        return False
    return all(node.get(k) for k in ("x", "y", "font-size", "font-family"))


def _reflow_sources(raw, page, binding, root, owners):
    """Restrict movement to complete single occurrences in the actual registered body."""
    from .composite_layout import infer_heading
    from .feature_pages import _rows
    from .registered_bands import _backplate
    from .registered_body import _footer_ids
    from .registered_fields import fields
    from .registered_roles import _pairs

    # Reuse the renderer's occurrence partition. Drawn grid cells are no
    # longer in elements, and reserved header, lead and footer bands stay put.
    body = infer_heading(binding.body_page(page))
    reserved = _footer_ids(body, binding)
    reserved.update(s["id"] for group in fields(body).values() for s in group)
    texts = [s for s in body.elements if s["kind"] == "text"
             and s["id"] not in reserved and s.get("role") != "footer"]
    role = binding.source_role or binding.frame.role
    if role == "contents":
        reserved.update(_pairs(_rows(texts)))
    elif role == "cover":
        from .registered_opening import _inline_picture

        rows = _rows(texts)
        if _inline_picture(rows, body.elements) is not None:
            reserved.update(s["id"] for row in rows if len(row) == 2 for s in row)
    plates = [s for s in body.elements if s["kind"] == "shape" and s.get("fill")]
    free = {s["id"] for s in texts if s["id"] not in reserved
            and not any(_backplate(plate, s) for plate in plates)}

    # A standalone node can also be a wrapped fragment, an inherited run,
    # or a duplicate of a label inside a native group. Never guess by proximity.
    counts = Counter(" ".join("".join(node.itertext()).split())
                     for node in root.iter() if etree.QName(node).localname == "text")
    # Check possible fragments of split or ambiguous labels without
    # disqualifying a short word merely repeated in another intact line.
    fragments = [key for key, source in owners.items() if not source or not counts[key]]
    fragments.extend(" ".join(s["text"].split()) for s in raw.get("inherited_text", ()) if s.get("text"))
    unique = {key: source for key, source in owners.items()
              if source and counts[key] == 1 and not any(key in text for text in fragments)}
    # A shared source group proves a relationship, but never a new source ID.
    groups = {}
    for item in raw["items"]:
        if item.get("group_id") and item["kind"] in ("chart", "table", "image"):
            groups.setdefault(item["group_id"], set()).add(item["kind"])
    hints = {key: f"{next(iter(kinds))}_group_text" for key, kinds in groups.items()
             if len(kinds) == 1}
    return unique, free, hints


def _reflow_objects(base, raw, body):
    """Bind fixed group roles to the verified base, never to an ID prefix."""
    from services.generation_core.drivers.svg.native_declarations import bound_declarations

    payload = base["bound"]
    declarations, current = bound_declarations(payload, base["svg"])
    roles = {}
    if current:
        roles = {obj["id"]: obj["kind"] for obj in declarations["objects"]
                 if obj["kind"] in ("table", "chart")}
    group_ids = {n.get("id") for n in body if etree.QName(n).localname == "g"}
    if len(roles) != payload["expected_objects"] or not roles.keys() <= group_ids:
        raise ValueError("studio_premium_layout_ambiguous")
    # Only the renderer's own non-content backdrop placements can explain
    # a page-sized image. A large foreground picture remains an obstacle.
    backgrounds = {s["id"] for s in raw.get("backdrops", ())
                   if not s.get("required") and s.get("role") != "content"}
    indices = {p["image_index"] for p in payload.get("backdrop_placements", ())
               if p["id"] in backgrounds}
    pictures = [n for n in body if etree.QName(n).localname == "image"]
    if any(type(i) is not int or not 0 <= i < len(pictures) for i in indices):
        raise ValueError("studio_premium_layout_ambiguous")
    return roles, {pictures[i] for i in indices}


def _apply_composition(svg, palette, saved, *, edits=None, canvas=None):
    from .premium_layout import replay_composition

    boxes, layout = saved["boxes"], saved["layer"]
    final, vector = replay_composition(layout, region=saved["region"], palette=palette, boxes=boxes)
    root = secure_xml(svg.encode(), part_name="body.svg")
    if "panel_accents_v1" in saved:
        accents = panel_accents(root, final, saved["region"], saved.get("fixed_text_groups", ()), palette)
        if not accents or source_digest(accents) != saved["panel_accents_v1"]:
            raise ValueError("studio_premium_base_changed")
        vector += accents
    used = set()
    pending = dict(edits or {})
    for index, x, y, px, ink in layout["moves"]:
        box = boxes[index]
        first = box["node_index"]
        replacement = pending.pop(box.get("source_id"), None)
        if replacement is not None:
            from .premium_edit import replacement_lines
            parts = replacement_lines(replacement, box, root[first], canvas)
        for pos in range(first, first + box.get("line_count", 1)):
            if (not box.get("movable") or pos in used or not 0 <= pos < len(root)
                    or etree.QName(root[pos]).localname != "text"):
                raise ValueError("studio_premium_base_changed")
            used.add(pos)
            node = root[pos]
            if float(node.get("font-size")) != box["px"]:
                raise ValueError("studio_premium_base_changed")
            if replacement is not None:
                if len(node):
                    raise ValueError("studio_premium_edit_locked")
                node.text = parts[pos-first]
            # Preserve the registered face and original text anchor. The model
            # places the ink box, whereas SVG needs an anchor and baseline.
            factor = px / box["px"]
            for key, start in (("x", x), ("y", y)):
                value = start + (float(node.get(key)) - box[key]) * factor
                node.set(key, f"{value:.3f}")
            node.set("font-size", f"{px:.3f}")
            node.set("fill", palette[ink] if isinstance(palette, dict) else getattr(palette, ink))
    if pending:
        raise ValueError("studio_premium_edit_locked")
    return etree.tostring(root, encoding="unicode"), vector


def verify_composition(record, saved, *, edited=None):
    """Re-check actual browser ink before publishing the reflowed page."""
    quality = record["content"]["svgReceipt"]["quality"]
    root = secure_xml(record["svg"].encode(), part_name="studio.svg")
    measured = {m["qid"]: m for m in quality["browser_metrics"]["elements"]}
    qids = {node: f"svg-{i}" for i, node in enumerate(root.iter())}
    actual = []
    edits = edited or {}
    for box in saved["boxes"]:
        first = box["node_index"]
        lines = []
        for pos in range(first, first + box.get("line_count", 1)):
            node = root[1][pos]
            m = measured[qids[node]]
            if not m["css_visible"] or m["effective_opacity"] <= 0:
                raise ValueError("studio_premium_hidden_content")
            b = m["bbox"]
            if lines and lines[-1]["y"] + lines[-1]["h"] >= b["y"]:
                raise ValueError("studio_premium_collision")
            lines.append(dict(x=b["x"], y=b["y"], w=b["width"], h=b["height"]))
        if box.get("source_id") in edits:
            value = "".join(root[1][first + i].text or "" for i in range(len(lines)))
            if value != edits[box["source_id"]].replace("\n", ""):
                raise ValueError("studio_premium_edit_fit")
        union = envelope(lines) if len(lines) > 1 else lines[0]
        actual.append(union)
    for i, x, y, px, ink in saved["layer"]["moves"]:
        rect = actual[i]
        box = saved["boxes"][i]
        if box.get("source_id") in edits:
            # With middle/end anchors a shorter line changes the ink origin.
            # Permit only ink inside the already approved reservation.
            if any(rect[axis] < start - 1 or rect[axis] + rect[size] > start + box[size] * px / box["px"] + 1
                   for axis, size, start in (("x", "w", x), ("y", "h", y))):
                raise ValueError("studio_premium_edit_fit")
        elif abs(rect["x"] - x) > 3 or abs(rect["y"] - y) > 3:
            raise ValueError("studio_premium_paint_changed")
        elif "line_count" in box:
            if any(abs(rect[k] - box[k] * px / box["px"]) > 3 for k in ("w", "h")):
                raise ValueError("studio_premium_paint_changed")
            l, t, r, b = saved["region"]
            if rect["x"] < l or rect["y"] < t or rect["x"] + rect["w"] > r or rect["y"] + rect["h"] > b:
                raise ValueError("studio_premium_paint_changed")
        for j, other in enumerate(actual):
            if i != j and all(rect[key] < other[key] + other[size] + 1 and
                              other[key] < rect[key] + rect[size] + 1
                              for key, size in (("x", "w"), ("y", "h"))):
                raise ValueError("studio_premium_collision")


def _scene_data(raw, plan, record, settings, theme, frames, position):
    receipt = record["content"]["svgReceipt"]
    quality = receipt["quality"]
    digest = source_digest(record["svg"])
    if (not quality["passed"] or quality["source_digest"] != digest
            or receipt["studio_frame"]["svg_digest"] != digest):
        raise ValueError("studio_premium_measurement_missing")
    clean = {k: v for k, v in plan.items() if k not in ("premium_state", "premium_layer")}
    trace = BodyTextTrace()
    base, _, _ = _render([raw], [clean], settings["brand"], theme, frames=frames,
                         start_index=position, total=len(frames.numbers), on_body_text=trace.capture)
    if source_digest(base[0]["svg"]) != digest:
        raise ValueError("studio_premium_base_changed")
    binding = base[0]["registered_binding"]
    page = compose(raw)
    region = _region(page, binding)
    root = secure_xml(record["svg"].encode(), part_name="studio.svg")
    measured = {m["qid"]: m for m in quality["browser_metrics"]["elements"]}
    qids = {node: f"svg-{i}" for i, node in enumerate(root.iter())}
    boxes = []
    groups, wrapped = trace.match(raw["items"], root[1])
    visible = {}
    owners = _text_owners(raw["items"])
    left, top, right, bottom = region
    reflow = plan.get("free_layout") is True
    chart_tail = False
    native = {}
    if reflow:
        if raw.get("locked"):
            raise ValueError("studio_premium_layout_unavailable")
        owners, free, hints = _reflow_sources(raw, page, binding, root, owners)
    if reflow or (base[0].get("bound") or {}).get("expected_objects"):
        native, backdrops = _reflow_objects(base[0], raw, root[1])
    for position_in_body, node in enumerate(root[1]):
        tag = etree.QName(node).localname
        if tag == "g" and native.get(node.get("id")) == "chart":
            # Composite paints charts last. Ring value labels follow their
            # group as ordinary sibling text, never as source text items.
            chart_tail = True
        metric = measured[qids[node]]
        if not metric["css_visible"] or metric["effective_opacity"] <= 0:
            continue
        rect = metric["bbox"]
        x, y, w, h = (rect[k] for k in ("x", "y", "width", "height"))
        # Do not use the whole-page decorative wash as a content anchor.
        if tag in ("image", "rect") and w >= .85 * (right-left) and h >= .8 * (bottom-top):
            if not reflow or tag == "rect" or node in backdrops:
                continue
        if x >= right or y >= bottom or x+w <= left or y+h <= top:
            continue
        box = dict(kind=tag, x=x, y=y, w=max(w, 1), h=max(h, 1))
        if reflow:
            box["node_index"] = position_in_body
            if tag == "image":
                box["role"] = "locked_image"
        if tag == "g" and node.get("id") in native:
            box["role"] = "locked_" + native[node.get("id")]
        if position_in_body in wrapped and not chart_tail:
            visible[position_in_body] = len(boxes)
        elif tag == "text" and not chart_tail:
            value = "".join(node.itertext())
            source = owners.get(" ".join(value.split()))
            if source and source["id"] not in trace.lines and (not reflow or value == source["text"]):
                box["source_id"] = source["id"]
                if source.get("role"):
                    box["role"] = source["role"]
                elif reflow and source.get("group_id") in hints:
                    box["role"] = hints[source["group_id"]]
                if reflow and source["id"] in free and _independent_text(node, source):
                    box.update(movable=True, px=float(node.get("font-size")))
        boxes.append(box)
    scene = dict(base=digest, region=list(region), boxes=boxes)
    lines = bind_lines(groups, visible, boxes)
    if reflow and lines:
        sources = {s["id"]: s for s in raw["items"] if s["id"] in free}
        lines = collect_paragraphs(boxes, lines, root[1], sources, _independent_text)
    if lines:
        scene["fixed_text_groups"] = lines
    if reflow:
        # Explicitly enclosed ink is not free-standing, even if the source
        # had no group. Never infer ownership from nearby or aligned objects.
        surfaces = [b for b in boxes if b["kind"] == "image"
                    or (b["kind"] == "rect" and root[1][b["node_index"]].get("fill") != "none")]
        seen = set()
        for b in boxes:
            if b.get("movable"):
                if any(s["x"] <= b["x"] and s["y"] <= b["y"]
                       and b["x"] + b["w"] <= s["x"] + s["w"]
                       and b["y"] + b["h"] <= s["y"] + s["h"] for s in surfaces):
                    del b["movable"], b["px"]
                    continue
                if b["source_id"] in seen:
                    raise ValueError("studio_premium_layout_ambiguous")
                seen.add(b["source_id"])
        if len(seen) < 2:
            raise ValueError("studio_premium_layout_unavailable")
        scene["free_layout"] = True
        # Movable objects cannot enter a fixed plate. Replay still checks the
        # final reservations and requires exactly the approved accent geometry.
        accents = panel_accents(root[1], boxes, region, lines, theme.palette)
        if accents:
            scene["panel_accents_v1"] = source_digest(accents)
    return scene


def apply_layer(svg, binding, palette, saved, *, page=None, edits=None):
    from .registered_frame import compose_registered_svg

    if source_digest(compose_registered_svg(binding, svg)) != saved["base"]:
        raise ValueError("studio_premium_base_changed")
    if edits:
        from services.svg_templates.frame_fonts import font_validation_scope
        from .registered_body import BodyCanvas

        if saved.get("free_layout") is not True or page is None:
            raise ValueError("studio_premium_edit_locked")
        with font_validation_scope():
            canvas = BodyCanvas(page, binding, saved["region"])
            svg, fragment = _apply_composition(svg, palette, saved, edits=edits, canvas=canvas)
    elif saved.get("free_layout") is True:
        svg, fragment = _apply_composition(svg, palette, saved)
    else:
        fragment = render_layer(saved["layer"], region=saved["region"], palette=palette, boxes=saved["boxes"])
    if not svg.endswith("</svg>"):
        raise ValueError("studio_premium_base_changed")
    return svg[:-6] + fragment + "</svg>"


async def design_page(context, scope, position, raw, plan, settings, theme, frames, duration):
    from .operation import _fenced_document, _usage

    if plan["premium_state"] == "completed" and "premium_layer" in plan:
        return plan
    if plan["premium_state"] != "requested":
        raise ValueError("studio_premium_unresolved")
    async with async_session_maker.begin() as session:
        doc = await _fenced_document(session, context.claim, scope)
        page = await get_page(session, doc, position)
        if page.plan != plan or page.state != "pending" or not page.record:
            raise ValueError("studio_premium_unresolved")
        record = await unpack_record(session, scope, page.record)
        page.plan = {**plan, "premium_state": "reserved"}
    usage = None
    try:
        scene = await asyncio.to_thread(_scene_data, raw, plan, record, settings, theme, frames, position)
        await context.raise_if_cancelled()
        request = {**plan, "premium": True, "body_boxes": scene["boxes"],
                   "fixed_text_groups": scene.get("fixed_text_groups", [])}
        layer, usage = await author_layer(raw, request,
                                          region=scene["region"], palette=theme.palette, user_id=str(scope[0]))
        result = {**plan, "premium_state": "completed", "route": "creative",
                  "premium_layer": {**scene, "layer": layer}}
    except PremiumAuthorError as exc:
        usage = exc.usage
        result = {**plan, "premium_state": "rejected", "premium_error": str(exc)}
    except (ValueError, TypeError, KeyError, IndexError, ArithmeticError) as exc:
        reason = str(exc)
        if reason not in {"studio_premium_layout_unavailable", "studio_premium_layout_ambiguous"}:
            reason = "studio_premium_base_changed"
        result = {**plan, "premium_state": "rejected", "premium_error": reason}
    async with async_session_maker.begin() as session:
        doc = await _fenced_document(session, context.claim, scope)
        page = await get_page(session, doc, position)
        if page.plan.get("premium_state") != "reserved":
            raise ValueError("studio_premium_unresolved")
        page.plan = result
        doc.usage = _usage(doc.usage, usage, duration())
    if result["premium_state"] != "completed":
        raise ValueError(result["premium_error"])
    return result
