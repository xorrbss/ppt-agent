"""Authorize a single-page design pass against verified paint from an immutable parent."""
from __future__ import annotations

import asyncio

from lxml import etree

from services.database import async_session_maker
from services.source_content.security import secure_xml
from services.svg_contract import source_digest
from .assets import unpack_record
from .composition import compose
from .documents import get_page
from .premium_author import PremiumAuthorError, author_layer
from .premium_layers import render_layer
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
    if (not source or source.get("role") in {"footer", "page_number", "running_label"}
            or source.get("locked") or source.get("rotation") or source.get("fill")
            or len(node) or any(k in node.attrib for k in (
                "transform", "rotate", "style", "dx", "dy", "textLength", "clip-path", "filter"))):
        return False
    return all(node.get(k) for k in ("x", "y", "font-size", "font-family"))


def _apply_composition(svg, palette, saved):
    from .premium_layout import replay_composition

    boxes, layout = saved["boxes"], saved["layer"]
    _, vector = replay_composition(layout, region=saved["region"], palette=palette, boxes=boxes)
    root = secure_xml(svg.encode(), part_name="body.svg")
    used = set()
    for index, x, y, px, ink in layout["moves"]:
        box = boxes[index]
        pos = box["node_index"]
        if (not box.get("movable") or pos in used or not 0 <= pos < len(root)
                or etree.QName(root[pos]).localname != "text"):
            raise ValueError("studio_premium_base_changed")
        used.add(pos)
        node = root[pos]
        if float(node.get("font-size")) != box["px"]:
            raise ValueError("studio_premium_base_changed")
        # Preserve the registered face and original text anchor. The model
        # places the ink box, whereas SVG needs an anchor and baseline.
        factor = px / box["px"]
        for key, start in (("x", x), ("y", y)):
            value = start + (float(node.get(key)) - box[key]) * factor
            node.set(key, f"{value:.3f}")
        node.set("font-size", f"{px:.3f}")
        node.set("fill", palette[ink] if isinstance(palette, dict) else getattr(palette, ink))
    return etree.tostring(root, encoding="unicode"), vector


def verify_composition(record, saved):
    """Re-check actual browser ink before publishing the reflowed page."""
    quality = record["content"]["svgReceipt"]["quality"]
    root = secure_xml(record["svg"].encode(), part_name="studio.svg")
    measured = {m["qid"]: m for m in quality["browser_metrics"]["elements"]}
    qids = {node: f"svg-{i}" for i, node in enumerate(root.iter())}
    actual = []
    for box in saved["boxes"]:
        node = root[1][box["node_index"]]
        m = measured[qids[node]]
        if not m["css_visible"] or m["effective_opacity"] <= 0:
            raise ValueError("studio_premium_hidden_content")
        actual.append(m["bbox"])
    for i, x, y, px, ink in saved["layer"]["moves"]:
        rect = actual[i]
        if abs(rect["x"] - x) > 3 or abs(rect["y"] - y) > 3:
            raise ValueError("studio_premium_paint_changed")
        for j, other in enumerate(actual):
            if i != j and all(rect[key] < other[key] + other[size] + 1 and
                              other[key] < rect[key] + rect[size] + 1
                              for key, size in (("x", "width"), ("y", "height"))):
                raise ValueError("studio_premium_collision")


def _scene_data(raw, plan, record, settings, theme, frames, position):
    receipt = record["content"]["svgReceipt"]
    quality = receipt["quality"]
    digest = source_digest(record["svg"])
    if (not quality["passed"] or quality["source_digest"] != digest
            or receipt["studio_frame"]["svg_digest"] != digest):
        raise ValueError("studio_premium_measurement_missing")
    clean = {k: v for k, v in plan.items() if k not in ("premium_state", "premium_layer")}
    base, _, _ = _render([raw], [clean], settings["brand"], theme, frames=frames,
                         start_index=position, total=len(frames.numbers))
    if source_digest(base[0]["svg"]) != digest:
        raise ValueError("studio_premium_base_changed")
    binding = base[0]["registered_binding"]
    region = _region(compose(raw), binding)
    root = secure_xml(record["svg"].encode(), part_name="studio.svg")
    measured = {m["qid"]: m for m in quality["browser_metrics"]["elements"]}
    qids = {node: f"svg-{i}" for i, node in enumerate(root.iter())}
    boxes = []
    owners = _text_owners(raw["items"])
    left, top, right, bottom = region
    reflow = plan.get("free_layout") is True
    for position_in_body, node in enumerate(root[1]):
        tag = etree.QName(node).localname
        metric = measured[qids[node]]
        if not metric["css_visible"] or metric["effective_opacity"] <= 0:
            continue
        rect = metric["bbox"]
        x, y, w, h = (rect[k] for k in ("x", "y", "width", "height"))
        # Do not use the whole-page decorative wash as a content anchor.
        if tag in ("image", "rect") and w >= .85 * (right-left) and h >= .8 * (bottom-top):
            continue
        if x >= right or y >= bottom or x+w <= left or y+h <= top:
            continue
        box = dict(kind=tag, x=x, y=y, w=max(w, 1), h=max(h, 1))
        if reflow:
            box["node_index"] = position_in_body
        if tag == "text":
            source = owners.get(" ".join("".join(node.itertext()).split()))
            if source:
                box["source_id"] = source["id"]
                if source.get("role"):
                    box["role"] = source["role"]
                if reflow and _independent_text(node, source):
                    box.update(movable=True, px=float(node.get("font-size")))
        boxes.append(box)
    scene = dict(base=digest, region=list(region), boxes=boxes)
    if reflow:
        # The same label can appear in multiple painted fragments. Do not
        # detach an occurrence if the visual binding is ambiguous.
        seen = set()
        for b in boxes:
            if b.get("movable"):
                if b["source_id"] in seen:
                    raise ValueError("studio_premium_layout_ambiguous")
                seen.add(b["source_id"])
        if len(seen) < 2:
            raise ValueError("studio_premium_layout_unavailable")
        scene["free_layout"] = True
    return scene


def apply_layer(svg, binding, palette, saved):
    from .registered_frame import compose_registered_svg

    if source_digest(compose_registered_svg(binding, svg)) != saved["base"]:
        raise ValueError("studio_premium_base_changed")
    if saved.get("free_layout") is True:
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
        layer, usage = await author_layer(raw, {**plan, "premium": True, "body_boxes": scene["boxes"]},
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
