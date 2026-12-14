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
    for node in root[1]:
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
        if tag == "text":
            source = owners.get(" ".join("".join(node.itertext()).split()))
            if source:
                box["source_id"] = source["id"]
                if source.get("role"):
                    box["role"] = source["role"]
        boxes.append(box)
    return dict(base=digest, region=list(region), boxes=boxes)


def apply_layer(svg, binding, palette, saved):
    from .registered_frame import compose_registered_svg

    if source_digest(compose_registered_svg(binding, svg)) != saved["base"]:
        raise ValueError("studio_premium_base_changed")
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
    except (ValueError, TypeError, KeyError, IndexError, ArithmeticError):
        result = {**plan, "premium_state": "rejected", "premium_error": "studio_premium_base_changed"}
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
