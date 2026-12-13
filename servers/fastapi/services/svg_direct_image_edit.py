"""One verified image replacement, crop, or version-bound reversal.

Chat edits cannot change image authority. This direct-only path replaces one
optional slot and remeasures its canonical SVG with the new screen bytes.
"""
from __future__ import annotations

import asyncio
import uuid
import xml.etree.ElementTree as ET
from copy import deepcopy
from dataclasses import dataclass
from types import SimpleNamespace

from services import svg_chat_body_edit as body
from services import svg_page_remake as remake
from services.artifact_store import configured_public_artifact_service
from services.authored_canvas import presentation_canvas_contract, presentation_canvas_metadata
from services.document_canvas import DocumentCanvasMetadata, parse_canvas_metadata
from services.page_remake_core import _canonical_digest, authored_page_source_digest
from services.svg_asset_manifest import (
    PlacementManifest, RasterDerivative, SourceManifest, SourceSlot, canonical_digest,
    decide_preservation_policy,
)
from services.svg_contract import finalize_svg, source_digest
from services.svg_direct_edit import (
    ImageTarget, Undo, _target, element_map, require_image_target, require_visible_edit, verify_result,
)
from services.svg_direct_image_assets import (
    image_slot, original_bytes, resolve_change, store_image, verify_screen,
)
from services.svg_document_mutations import (
    materialize_rebound_svg, read_svg_slide_assets, rebind_svg_assets, rebound_placement,
)
from services.svg_export_assets import validate_export_placement
from services.svg_image_derivative import build_model_preview, build_purpose_derivative
from utils.authored_image_slots import source_slot_id_for_asset
from utils.hashing import sha256_hex
from utils.owner_context import get_current_tenant_id


@dataclass(frozen=True)
class ImageEdit:
    path: list[int]
    baseline: str
    deck_digest: str
    svg: str
    assets: tuple
    capture: object
    previous_manifest_digest: str


async def _derivative(session, op, preview, *, ephemeral=False):
    if preview.recipe_digest != canonical_digest(preview.recipe) or sha256_hex(preview.payload) != preview.sha256:
        raise ValueError("svg_direct_image_unavailable")
    ref = await configured_public_artifact_service().persist_bytes(
        session, owner_id=op.owner_id, tenant_id=get_current_tenant_id(), kind="image-derivative",
        payload=preview.payload, media_type=preview.media_type, created_by_operation_id=op.id,
        retention_class="ephemeral" if ephemeral else "published")
    if ref.sha256 != preview.sha256:
        raise ValueError("svg_direct_image_unavailable")
    return RasterDerivative(ref=ref.artifact_id, sha256=ref.sha256, width=preview.width,
        height=preview.height, media_type=preview.media_type, byte_size=len(preview.payload),
        recipe_digest=preview.recipe_digest)


async def _replace(session, op, deck, slide, assets, change, cleanup):
    old, placed, payload, mime = await resolve_change(session, deck, slide, assets, change)
    model = await asyncio.to_thread(build_model_preview, payload, expected_media_type=mime,
        max_bytes=1536 * 1024, max_edge=4096, max_source_pixels=16_777_216)
    screen = await asyncio.to_thread(build_purpose_derivative, payload, purpose="screen",
        width_css_px=placed.width, height_css_px=placed.height)
    if model.source_sha256 == old.source_sha256 or model.source_appearance_sha256 == old.source_appearance_sha256:
        raise ValueError("svg_direct_image_unchanged")
    row = await store_image(session, deck, change, payload, mime, cleanup)
    key = source_slot_id_for_asset(str(row.id))
    slot = SourceSlot(slot_id=key, source_asset_id=row.id, source_sha256=model.source_sha256,
        source_width=row.extras["width"], source_height=row.extras["height"],
        source_appearance_sha256=model.source_appearance_sha256, semantic_description="User-edited image",
        occurrence_id=uuid.uuid5(deck.id, key), extraction_kind="direct_image",
        source_locator={"sourceFormat": "image", "coordinateSpace": "intrinsic"},
        preservation_class="supporting", selection_reason=change.action,
        policy=decide_preservation_policy(selected=True, preservation_class="supporting"),
        model_derivative=await _derivative(session, op, model))
    replacement = placed.model_copy(update=dict(slot_id=key, occurrence_id=slot.occurrence_id,
        fit=slot.screen_policy, derivative=await _derivative(session, op, screen)))
    offered = next(page.slot_ids for page in assets[0].offered_pages if page.page_index == slide.index)
    source = SourceManifest.seal(dict(presentationId=deck.id, sourceRevision=deck.revision + 1,
        slots=[slot if s == old else s for s in assets[0].slots if s.slot_id in offered],
        offeredPages=[dict(pageIndex=slide.index, slotIds=[key if k == old.slot_id else k for k in offered])]))
    root = ET.fromstring(slide.svg_content)
    _target(root, change.path, "image").set("href", key)
    svg = ET.tostring(root, encoding="unicode")
    placement = PlacementManifest.seal(dict(canonicalSvgDigest=source_digest(svg),
        sourceManifestDigest=source.digest, slideRevision=deck.revision + 1, purpose="screen",
        placements=[replacement if p == placed else p for p in assets[1].placements],
        rendererVersion=assets[1].renderer_version))
    placement.validate_source(source, page_index=slide.index)
    return svg, (source, placement, None)


async def _restore(session, deck, slide, assets, path, previous):
    # The old manifest must be the exact one from this operation's snapshot.
    _, elements = element_map(slide, deck)
    require_image_target(elements, path)
    old_slide = SimpleNamespace(owner_id=slide.owner_id, presentation=deck.id, index=slide.index,
                                svg_content=previous["svg_content"], content=previous["content"])
    restored = await read_svg_slide_assets(session, deck, old_slide)
    old, _ = image_slot(deck, old_slide, restored, path)
    current, _ = image_slot(deck, slide, assets, path)
    root = ET.fromstring(slide.svg_content)
    _target(root, path, "image").set("href", old.slot_id)
    verify_result(slide.svg_content, ET.tostring(root, encoding="unicode"), old_slide.svg_content, False)
    if (old_slide.content["source"] != slide.content["source"] or current.slot_id == old.slot_id
            or old_slide.content["svgAssetManifest"].get("sourcePageIndex", slide.index) != slide.index):
        raise ValueError("svg_direct_stale")
    return old_slide.svg_content, restored


async def _render(deck, slide, svg, materialized, canvas):
    snapshot = deck.theme["svg"]["styleSnapshot"]
    source = slide.content["source"]
    metadata = presentation_canvas_metadata(deck.theme)
    physical = parse_canvas_metadata(metadata)
    objects, summary = remake._local_native_projection(svg, None, deck, slide)
    if objects is not None or summary and (summary.get("declared") or summary.get("accepted") or summary.get("dropped")):
        raise ValueError("svg_direct_protected")
    capture = await remake.render_svg_with_metrics(svg, width=canvas.width_px, height=canvas.height_px,
        materialized_svg=materialized, instructions=deck.instructions,
        readability_policy=slide.content["svgReceipt"].get("readability_policy"),
        required_text=body._source_literals(source),
        **({"physical_canvas": physical} if isinstance(physical, DocumentCanvasMetadata) else {}),
        **({"timeline_ink_probe": True} if remake._v7_source_profile(snapshot) else {}))
    quality = capture.quality
    remake._apply_v5_rendered_native_quality(quality, svg, None, metadata, source,
        remake._deck_requirements_revision(deck), render_capture=capture, paint_deferred=True)
    failure = remake._source_candidate_quality(quality, svg, source) if remake._v7_source_profile(snapshot) else None
    if (failure or quality.get("passed") is not True or quality.get("measurement_complete") is not True
            or quality.get("source_digest") != source_digest(svg)):
        raise body.SvgBodyEditValidationError(failure or "svg_body_edit_quality_failed", quality, stage="measured_quality")
    return capture


async def prepare_image(session, op, deck, slides, slide, assets, change, restore, cleanup):
    baseline = authored_page_source_digest(slide)
    deck_digest = body._deck_digest(deck)
    if isinstance(change, Undo):
        path, previous = restore
        candidate, inputs = await _restore(session, deck, slide, assets, path, previous)
    else:
        path = change.path
        candidate, inputs = await _replace(session, op, deck, slide, assets, change, cleanup)
    canvas = presentation_canvas_contract(deck.theme)
    svg = finalize_svg(candidate, index=slide.index, n=len(slides), width=canvas.width_px, height=canvas.height_px,
        style_snapshot=deck.theme["svg"]["styleSnapshot"], source_manifest=body._asset_contract(inputs, slide))
    verify_result(slide.svg_content, candidate, svg, False)
    if isinstance(change, Undo) and svg != candidate:
        raise ValueError("svg_direct_stale")
    rebound = rebound_placement(svg, inputs[0], inputs[1], revision=deck.revision + 1,
                                page_index=slide.index)
    materialized = await materialize_rebound_svg(session, deck, svg, inputs[0], rebound, slide.index)
    capture = await _render(deck, slide, svg, materialized, canvas)
    require_visible_edit(svg, capture.quality, change, False)
    return ImageEdit(path, baseline, deck_digest, svg, (inputs[0], rebound, materialized), capture,
                     _canonical_digest(slide.content["svgAssetManifest"]))


async def _check_export(session, op, deck, slide, svg, assets):
    """Preflight the real export density, source appearance and ordered placements."""
    source, screen, _ = assets
    slots = {slot.slot_id: slot for slot in source.slots}
    placements = []
    for placed in screen.placements:
        slot = slots[placed.slot_id]
        payload, mime = await original_bytes(session, deck, slot, lock=True)
        await asyncio.to_thread(verify_screen, slot, placed, payload, mime)
        preview = await asyncio.to_thread(build_purpose_derivative, payload, purpose="export",
            width_css_px=placed.width, height_css_px=placed.height, fit=slot.export_policy.fit)
        if (preview.source_sha256 != slot.source_sha256 or preview.source_appearance_sha256 != slot.source_appearance_sha256
                or placed.fit != slot.export_policy):
            raise ValueError("svg_direct_image_unavailable")
        derivative = await _derivative(session, op, preview, ephemeral=True)
        placements.append(placed.model_copy(update={"derivative": derivative}))
    export = PlacementManifest.seal(dict(canonicalSvgDigest=source_digest(svg), sourceManifestDigest=source.digest,
        slideRevision=deck.revision + 1, purpose="export", placements=placements, rendererVersion=screen.renderer_version))
    canvas = presentation_canvas_contract(deck.theme)
    validate_export_placement(svg, source, export, page_index=slide.index, slide_revision=deck.revision + 1,
        presentation_id=deck.id, export_format="pptx", width=canvas.width_px, height=canvas.height_px)


async def finalize_image(session, claim, deck, slide, assets, change, plan):
    """No intermediate commits. The caller publishes the snapshot and revision together."""
    from services.slide_image_sets import _save_slide_pngs
    from services.svg_page_publication import classify_svg_page_quality, set_svg_page
    from services.svg_presentation_checkpoint import _write_png

    op = await body._operation(session, claim.operation_id, deck.id, claim.expected_revision, lock=True)
    await session.refresh(deck)
    await session.refresh(slide)
    if (op.attempt_token != claim.attempt_token or op.fencing_token != claim.fencing_token
            or deck.revision != claim.expected_revision or body._deck_digest(deck) != plan.deck_digest
            or authored_page_source_digest(slide) != plan.baseline):
        raise ValueError("svg_direct_stale")
    if isinstance(change, ImageTarget):
        old, _ = image_slot(deck, slide, assets, plan.path)
        await original_bytes(session, deck, old, lock=True)
    await _check_export(session, op, deck, slide, plan.svg, plan.assets)
    envelope, paint = await rebind_svg_assets(session, deck, slide, plan.svg, plan.assets,
        page_index=slide.index, operation_id=op.id, attempt_token=claim.attempt_token,
        expected_revision=claim.expected_revision)
    if paint != plan.assets[2]:
        raise ValueError("svg_direct_image_unavailable")
    content = deepcopy(slide.content)
    content["svgAssetManifest"] = envelope
    receipt = content["svgReceipt"]
    for key in ("raw_response", "raw_response_sha256", "attempts", "model_attempt_count", "provider_failures",
                "inflight", "initial_quality", "last_valid_svg", "last_valid_quality", "terminal",
                "repair_hint", "repair_unavailable", "nativeObjects", "fixedGlyphPreview"):
        receipt.pop(key, None)
    digest = source_digest(content["source"])
    proof = dict(version="svg-body-edit/v1", operation_id=str(op.id), source_revision=claim.expected_revision,
        baseline_digest=plan.baseline, old_source_digest=digest, new_source_digest=digest,
        canonical_svg_digest=source_digest(plan.svg), page_context_digest=None)
    receipt["bodyEdit"] = {**proof, "digest": _canonical_digest(proof)}
    image = _save_slide_pngs(deck.id, [plan.capture.png], str(op.id))[0]
    quality = classify_svg_page_quality(svg_content=plan.svg, quality=plan.capture.quality, index=slide.index,
                                        png_path=image, receipt=receipt)
    set_svg_page(slide, svg_content=plan.svg, content=content, quality=quality, png=plan.capture.png)
    slide.content["svgReceipt"].update(_write_png(plan.capture.png))
    slide.properties = {**(slide.properties or {}), "image": image}
    session.add(slide)
    return {"direct_image_path": plan.path, "previous_manifest_digest": plan.previous_manifest_digest,
            "manifest_digest": _canonical_digest(envelope)}
