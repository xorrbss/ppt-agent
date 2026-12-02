"""Refresh generated inline vectors without replacing canonical source-image assets."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

from models.presentation_outline_model import PresentationOutlineModel, SlideOutlineModel
from services.generation_core.assets.offer import build_asset_offer
from services.generation_core.drivers.svg.asset_slots import project_offer
from services.generation_core.drivers.svg.icon_use_policy import required_icon_use
from services.generation_core.drivers.svg.icon_flatten import (
    ASSET_PROJECTION_KEY, ASSET_PROJECTION_CURRENT, asset_projection_revision)
from services.generation_core.runtime.profile import resolve_svg_runtime_profile
from services.generation_core.style.brand import Brand
from services.svg_contract import source_digest
from utils.authored_styles import resolve_authored_style


def remake_vector_requirement(target):
    previous = ((getattr(target, "content", None) or {}).get("svgReceipt") or {}).get("assetOffer")
    vector = previous.get("vectorIcons") if isinstance(previous, dict) else None
    requirement = vector.get("requiredOneOf") if isinstance(vector, dict) else None
    return requirement if isinstance(requirement, dict) and (requirement.get("slots") or requirement.get("pictures")) else None


def remake_picture_policy(snapshot):
    from services.svg_templates.picture_policy import template_picture_policy
    return template_picture_policy(SimpleNamespace(strategy="svg",
        svg_template_pin=snapshot.get("svg_template"), svg_template_mode="template-redesign"), snapshot)


async def refresh_remake_vectors(session, presentation, target, snapshot, source, *, provider_plan=None):
    if remake_vector_requirement(target) is None:
        return None

    from services.svg_templates.picture_policy import template_picture_style

    policy = remake_picture_policy(snapshot)
    style = resolve_authored_style((presentation.theme or {}).get("style"))
    if policy is not None:
        style = template_picture_style(snapshot, style)
    if provider_plan is None:
        profile = resolve_svg_runtime_profile(source_reflow=False)
        budget, timeout = profile.illustration_budget, profile.illustration_timeout_seconds
    else:
        budget = provider_plan["vectorBuild"]["drawingCallLimit"]
        timeout = provider_plan["vectorBuild"]["timeoutSeconds"]
    role = (target.content or {}).get("role", "content")
    outline = PresentationOutlineModel(slides=[SlideOutlineModel(content=source)])
    revision = asset_projection_revision(snapshot)
    offer = await build_asset_offer(
        outline=outline, brand=Brand(topic=getattr(presentation, "title", None) or "",
            language=getattr(presentation, "language", None) or "Korean"),
        style=style, roles=[role], instructions=presentation.instructions,
        budget=budget, timeout_seconds=timeout,
        icons_only=True, illustration_mode="vector" if policy is not None else "off",
        **({"template_picture_policy": policy} if policy is not None else {}),
        record_figure_archetypes=True, projection_revision=revision)
    if offer.receipt.get("status") not in {"resolved", "library_icons_only"} or any(
            not slot.is_vector or slot.kind not in {"icon", "illustration", "spot"} for slot in offer.slots):
        raise ValueError("svg_remake_generated_offer_unavailable")
    if revision == ASSET_PROJECTION_CURRENT:
        offer = replace(offer, receipt={**offer.receipt, ASSET_PROJECTION_KEY: revision})
    projected = await project_offer(session, offer, presentation_id=presentation.id, count=1,
        style_snapshot=snapshot)
    vectors = projected.vector[0]
    if not vectors:
        raise ValueError("svg_remake_generated_offer_unavailable")
    requirement = required_icon_use(snapshot, projected, 0, icons_optional=True)
    return dict(vectors=vectors, slots=projected.slots[0], requirement=requirement,
        source_digest=source_digest(source))


def remake_offer_receipt(offer, author_receipt):
    if offer is None:
        return None
    vectors = offer["vectors"]
    return {"slots": deepcopy(offer["slots"]), "vectorIcons": {
        "offered": sorted(vectors), "used": sorted(author_receipt.get("vector_icons_used") or []),
        "optional": sorted(vectors),
        **({"requiredOneOf": deepcopy(offer["requirement"])} if offer["requirement"] else {})},
        "refresh": {"version": "svg-remake-vector-offer/v1", "sourceDigest": offer["source_digest"]}}


def apply_remake_offer_quality(quality, offer):
    if offer is None:
        return
    from services.generation_core.drivers.svg.embed_assets import apply_vector_icon_quality
    from services.generation_core.drivers.svg.icon_use_policy import apply_icon_use_quality

    apply_vector_icon_quality(quality, {"assetOffer": offer})
    apply_icon_use_quality(quality, {"assetOffer": offer})
