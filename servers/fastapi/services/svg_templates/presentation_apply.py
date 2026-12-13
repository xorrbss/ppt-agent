"""Explicit, whole-deck template changes; old template and snapshot pins are immutable."""
from __future__ import annotations

from copy import deepcopy
import uuid
from xml.etree import ElementTree as ET

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from models.sql.presentation import PresentationModel
from models.sql.presentation_version import PresentationVersionModel
from models.sql.slide import SlideModel
from models.sql.svg_template import SvgTemplateVersion
from services.svg_templates.catalog import get_template, resolve_template_selection, scoped
from services.svg_templates.frame_selection import FRAME_SELECTION_REVISION
from services.svg_templates.generation import (
    apply_template_body_quality, bind_approved_design, compose_template_page, context_frame,
    snapshot_has_free_body_style, template_composition_guidance,
    template_page_context, template_page_role, template_selection, unmapped_frame_id,
)
from services.svg_templates.selection_material import compact_selection, ensure_snapshot_material, template_package
from utils.hashing import canonical_json_digest
from utils.owner_context import get_current_owner_id

HISTORY_KEY = "templateHeaderHistory"
SNAPSHOT_KEY = "_templateHeaderSnapshot"


class HeaderPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    expected_revision: int = Field(alias="expectedRevision", ge=0, strict=True)
    template_revision: int = Field(alias="templateRevision", ge=1, strict=True)
    template_id: uuid.UUID | None = Field(default=None, alias="templateId")
    slide_ids: list[uuid.UUID] | None = Field(default=None, alias="slideIds", min_length=1, max_length=500)


class HeaderApplyRequest(HeaderPreviewRequest):
    preview_digest: str = Field(alias="previewDigest", min_length=64, max_length=80)
    idempotency_key: str = Field(alias="idempotencyKey", min_length=1, max_length=255)


class HeaderRollbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    expected_revision: int = Field(alias="expectedRevision", ge=0, strict=True)
    idempotency_key: str = Field(alias="idempotencyKey", min_length=1, max_length=255)


def _sealed(value):
    return {**value, "digest": canonical_json_digest({k: v for k, v in value.items() if k != "digest"})}


async def load_deck(session, presentation_id, expected_revision=None):
    from services.compatibility_migration.runtime import require_svg_mutation_evidence
    from services.svg_page_remake import _local_svg_supported

    deck = await session.get(PresentationModel, presentation_id)
    if deck is None or deck.owner_id != get_current_owner_id():
        raise HTTPException(404, "presentation_not_found")
    await require_svg_mutation_evidence(session, deck, owner_id=get_current_owner_id())
    if expected_revision is not None and deck.revision != expected_revision:
        raise HTTPException(409, "revision_conflict")
    slides = list(await session.scalars(select(SlideModel).where(
        SlideModel.presentation == presentation_id).order_by(SlideModel.index, SlideModel.id)))
    if not slides or any(slide.index != index for index, slide in enumerate(slides)):
        raise ValueError("svg_template_header_slide_order_invalid")
    snapshot = deepcopy(((deck.theme or {}).get("svg") or {}).get("styleSnapshot"))
    selection = template_selection(snapshot)
    if selection is None or selection.get("mode") != "template-redesign":
        raise ValueError("svg_template_header_template_required")
    if snapshot.get("common_header") is not None:
        raise ValueError("svg_template_common_frame_conflict")
    if snapshot.get("digest") != _sealed(snapshot)["digest"]:
        raise ValueError("svg_template_header_snapshot_invalid")
    await get_template(session, selection["template_pin"]["templateId"])
    await ensure_snapshot_material(session, snapshot)
    for slide in slides:
        _local_svg_supported(deck, slide)
    return deck, slides, snapshot


def _rollback_snapshot(deck, slides, snapshot, historical_slides):
    from services.svg_template_page_lifecycle import saved_template_page_chapter

    try:
        historical = {str(item["id"]): item for item in historical_slides}
        if (not slides or len(historical) != len(historical_slides)
                or len({slide.id for slide in slides}) != len(slides)):
            raise ValueError
        result = deepcopy(snapshot)
        selection = template_selection(result)
        package = template_package(selection)
        frames = {frame["frame_id"]: frame for frame in package["frames"]}
        mapped = {}
        for index, slide in enumerate(slides):
            saved = historical.get(str(slide.id))
            content = saved["content"] if saved is not None else slide.content
            context = content["svgReceipt"]["svg_template_page"]
            if (context.get("digest") != _sealed(context)["digest"]
                    or context.get("content_digest") != canonical_json_digest({"content": content["source"]})
                    or context.get("page_index") != (saved["index"] if saved is not None else index)
                    or context.get("page_count") != (len(historical_slides) if saved is not None else len(slides))):
                raise ValueError
            if saved is not None:
                frame = context_frame(snapshot, context)
                if (frame.frame_id not in frames or frame.frame_id != context.get("frame_id")
                        or frame.digest != context.get("frame_digest")):
                    raise ValueError
                chosen = frame.frame_id
            else:
                if not context.get("role"):
                    raise ValueError
                role = template_page_role(context["role"], index, len(slides), content["source"])
                if not any(frame["role"] == role for frame in frames.values()):
                    raise ValueError
                chosen = unmapped_frame_id(selection, index, role,
                    saved_template_page_chapter(deck, slide, context), content["source"])
            if chosen not in frames:
                raise ValueError
            mapped[str(index + 1)] = chosen
        selection["frame_map"] = mapped
        result["svg_template"] = _sealed(selection)
        return _sealed(result)
    except (KeyError, TypeError, ValueError):
        raise ValueError("svg_template_header_rollback_unavailable") from None


async def previous_snapshot(session, deck, slides):
    history = ((deck.theme or {}).get("svg") or {}).get(HISTORY_KEY) or {}
    try:
        version_id = uuid.UUID(history["versionId"])
    except (KeyError, ValueError, TypeError):
        raise ValueError("svg_template_header_rollback_unavailable") from None
    version = await session.scalar(select(PresentationVersionModel).where(
        PresentationVersionModel.id == version_id, PresentationVersionModel.presentation_id == deck.id))
    snapshot = (version.slides[0].get(SNAPSHOT_KEY) if version and version.slides else None)
    if not isinstance(snapshot, dict) or canonical_json_digest(snapshot) != history.get("snapshotDigest"):
        raise ValueError("svg_template_header_rollback_unavailable")
    if snapshot.get("digest") != _sealed(snapshot)["digest"]:
        raise ValueError("svg_template_header_snapshot_invalid")
    await get_template(session, template_selection(snapshot)["template_pin"]["templateId"])
    await ensure_snapshot_material(session, snapshot)
    return _rollback_snapshot(deck, slides, snapshot, version.slides)


async def header_state(session, presentation_id, template_id=None):
    deck, slides, snapshot = await load_deck(session, presentation_id)
    pin = template_selection(snapshot)["template_pin"]
    template = await get_template(session, template_id or pin["templateId"])
    versions = list(await session.scalars(select(SvgTemplateVersion).where(
        SvgTemplateVersion.template_id == template.id, *scoped(SvgTemplateVersion))
        .order_by(SvgTemplateVersion.revision.desc())))
    try:
        previous = await previous_snapshot(session, deck, slides)
        rollback_pin = template_selection(previous)["template_pin"]
    except ValueError:
        rollback_pin = None
    return {"currentRevision": deck.revision, "templateId": pin["templateId"],
            "templateRevision": pin["revision"], "selectedTemplateId": str(template.id), "applyScope": "all",
            "versions": [{"revision": v.revision, "name": template.name} for v in versions],
            "slides": [{"id": str(s.id), "slideNumber": i + 1,
                        "title": (((s.content or {}).get("svgReceipt") or {}).get("svg_template_page") or {})
                        .get("dynamic_values", {}).get("title", "")} for i, s in enumerate(slides)],
            "canRollback": rollback_pin is not None,
            "rollbackTemplateId": rollback_pin["templateId"] if rollback_pin else None,
            "rollbackTemplateRevision": rollback_pin["revision"] if rollback_pin else None}


async def target_snapshot(session, current, revision, template_id=None):
    selection = template_selection(current)
    template = await get_template(session, template_id or selection["template_pin"]["templateId"])
    version = await session.scalar(select(SvgTemplateVersion).where(
        SvgTemplateVersion.template_id == template.id, SvgTemplateVersion.revision == revision,
        *scoped(SvgTemplateVersion)))
    if version is None:
        raise HTTPException(404, "svg_template_version_not_found")
    # Frame IDs belong to their template. A replacement selects its own frames by page role.
    same_template = str(template.id) == selection["template_pin"]["templateId"]
    frame_map = (selection.get("frame_map") or {}) if same_template else {}
    full = await resolve_template_selection(session,
        pin={"templateId": str(template.id), "revision": version.revision, "digest": version.digest},
        mode="template-redesign", canvas=selection["canvas"], frame_map=frame_map)
    full.update(canvas=deepcopy(selection["canvas"]), frame_map=deepcopy(frame_map))
    # An explicit application is a new context contract; the prior snapshot remains frozen.
    full["page_context_revision"] = 3
    full["frame_selection_revision"] = FRAME_SELECTION_REVISION
    body_families = {current["tokens"][role] for role in ("heading_font", "body_font", "mono_font")
                     if current.get("tokens", {}).get(role)}
    old_fonts = template_package(selection)["font_manifest"]["assets"]
    new_fonts = full["package"]["font_manifest"]["assets"]
    def body_fonts(assets):
        return {(asset["family"], asset["weight"], asset["face"], asset["digest"], asset.get("collection_index", 0))
                for asset in assets if asset["family"] in body_families}
    if (not body_families.issubset({asset["family"] for asset in new_fonts})
            or body_fonts(old_fonts) != body_fonts(new_fonts)):
        raise ValueError("svg_template_header_body_font_incompatible")
    result = deepcopy(current)
    await bind_approved_design(session, full)
    if snapshot_has_free_body_style(current) and (
            "approved_design" in selection or "approved_design" in full):
        result["composition_guidance"] = template_composition_guidance(
            free_body=True, approved_design="approved_design" in full)
    result["svg_template"] = compact_selection(full)
    result["provenance"] = {**result.get("provenance", {}), "template_pin": deepcopy(full["template_pin"])}
    return _sealed(result)


def require_whole_deck(slides, slide_ids):
    if slide_ids is not None and (len(slide_ids) != len(slides)
            or set(slide_ids) != {slide.id for slide in slides}):
        raise ValueError("svg_template_header_whole_deck_required")


def body_structure(svg):
    root = ET.fromstring(svg)
    groups = [node for node in root if node.get("id") == "svg-system-template-body"]
    if len(groups) != 1:
        raise ValueError("svg_template_composed_body_invalid")
    def structure(node):
        return node.tag, sorted(node.attrib.items()), node.text or "", node.tail or "", tuple(structure(c) for c in node)
    return tuple(structure(node) for node in groups[0])


async def preview_pages(session, deck, slides, current, target, *, materialize=False):
    """Read-only candidates. Renderer evidence is refreshed by the operation before publication."""
    from services.svg_template_page_lifecycle import saved_template_page_chapter
    from services.svg_contract import source_digest
    from services.svg_templates.generation import validate_template_publication_page
    from services.svg_templates.frame_composition import strip_template_furniture
    from services.svg_document_mutations import read_svg_slide_assets, rebound_placement, materialize_rebound_svg
    from services.svg_asset_resolver import _contract_manifest
    from services.authored_canvas import presentation_canvas_contract
    from services.svg_master_furniture import master_furniture_receipt
    from services.svg_presentation_checkpoint import quality_browser_metrics

    pages = []
    canvas = presentation_canvas_contract(deck.theme)
    for index, slide in enumerate(slides):
        content = slide.content or {}
        receipt = content.get("svgReceipt") or {}
        old = receipt.get("svg_template_page")
        quality = receipt.get("quality") or {}
        if (not isinstance(old, dict) or quality.get("source_digest") != source_digest(slide.svg_content)
                or quality.get("measurement_complete") is not True):
            raise ValueError("svg_template_preservation_unverified")
        chapter = saved_template_page_chapter(deck, slide, old)
        assets = await read_svg_slide_assets(session, deck, slide)
        manifest = None
        if assets is not None:
            source_index = content["svgAssetManifest"].get("sourcePageIndex", slide.index)
            offered = next(page.slot_ids for page in assets[0].offered_pages if page.page_index == source_index)
            manifest = {slot: policy for slot, policy in _contract_manifest(assets[0]).items() if slot in offered}
        payload = {**receipt, "svg_content": slide.svg_content,
            **({"svgAssetManifest": content["svgAssetManifest"]} if assets is not None else {})}
        validate_template_publication_page(current, payload, index=index, count=len(slides),
            content=content["source"], chapter=chapter)
        compose_template_page(current, slide.svg_content, old, allow_existing=True, source_manifest=manifest)
        body = strip_template_furniture(slide.svg_content)
        new = template_page_context(target, index, len(slides), content["source"],
            role=old.get("role"), chapter=chapter)
        geometry = deepcopy(quality)
        geometry["browser_metrics"] = quality_browser_metrics(quality)
        geometry["failures"] = []
        apply_template_body_quality(geometry, slide.svg_content, target, new)
        if geometry.get("failures"):
            raise ValueError("svg_template_header_body_frame_incompatible")
        final = compose_template_page(target, body, new, source_manifest=manifest)
        if body_structure(final) != body_structure(slide.svg_content):
            raise ValueError("svg_template_header_body_changed")
        page = {"id": str(slide.id), "slideNumber": index + 1, "svg": final, "context": new}
        if assets is not None and materialize:
            furniture = master_furniture_receipt(final, target, index=index, n=len(slides),
                width=canvas.width_px, height=canvas.height_px, template_page_context=new, source_manifest=manifest)
            placement = rebound_placement(final, assets[0], assets[1], revision=assets[1].slide_revision,
                system_furniture=furniture, width=canvas.width_px, height=canvas.height_px,
                page_index=source_index)
            page["displaySvg"] = await materialize_rebound_svg(session, deck, final,
                assets[0], placement, source_index, system_furniture=furniture)
        if materialize:
            from services.svg_templates.generation import context_frame
            frame = context_frame(target, new)
            if frame.schema_version == "svg-template-frame/v3":
                from services.svg_templates.frame_glyphs import validate_frame_glyph_authority
                from services.svg_renderer import template_manifest_font_css
                from utils.svg_template_glyph_materialization import materialize_fixed_glyph_svg
                authority = validate_frame_glyph_authority(frame)
                display = page.get("displaySvg", final)
                from services.svg_templates.glyph_fallback import effective_template_font_manifest
                font_manifest = effective_template_font_manifest(target)
                page["displaySvg"] = materialize_fixed_glyph_svg(final, display, authority,
                    trusted_font_css=template_manifest_font_css(font_manifest, display)).display_svg
        pages.append(page)
    identity = {"presentationId": str(deck.id), "sourceRevision": deck.revision,
        "sourceSnapshot": current, "targetSnapshot": target,
        "sourceSlides": [{"id": str(s.id), "index": s.index, "svg": s.svg_content,
                          "content": s.content, "properties": s.properties} for s in slides],
        "candidates": [{k: v for k, v in page.items() if k != "displaySvg"} for page in pages]}
    return {"previewDigest": canonical_json_digest(identity), "slides": pages,
            "changedSlides": sum(p["svg"] != s.svg_content for p, s in zip(pages, slides, strict=True)),
            "templateId": template_selection(target)["template_pin"]["templateId"],
            "templateRevision": template_selection(target)["template_pin"]["revision"]}


async def preview_header_change(session, presentation_id, request):
    deck, slides, current = await load_deck(session, presentation_id, request.expected_revision)
    require_whole_deck(slides, request.slide_ids)
    target = await target_snapshot(session, current, request.template_revision, request.template_id)
    result = await preview_pages(session, deck, slides, current, target, materialize=True)
    from services.svg_renderer import template_manifest_font_css
    from services.svg_templates.selection_material import template_package
    combined = ET.Element("svg")
    for page in result["slides"]:
        combined.append(ET.fromstring(page["svg"]))
    from services.svg_templates.glyph_fallback import effective_template_font_manifest
    font_css = template_manifest_font_css(effective_template_font_manifest(target),
        ET.tostring(combined, encoding="unicode"))
    return {**result, "fontCss": font_css,
            "slides": [{"id": p["id"], "slideNumber": p["slideNumber"],
                        "svg": p.get("displaySvg", p["svg"])} for p in result["slides"]]}


async def checkpoint_header(session, deck, slides, snapshot):
    from services.presentation_version_service import snapshot_slides
    version = await snapshot_slides(session, deck.id, [s.model_dump(mode="json") for s in slides],
        label="Before template header change", force=True)
    dumps = deepcopy(version.slides)
    dumps[0][SNAPSHOT_KEY] = deepcopy(snapshot)
    version.slides = dumps
    session.add(version)
    return {"versionId": str(version.id), "snapshotDigest": canonical_json_digest(snapshot)}
