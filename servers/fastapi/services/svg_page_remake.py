"""SVG candidates on the existing preview-task and revision-CAS workflow."""
from __future__ import annotations

from copy import deepcopy
from collections import Counter
import re
import xml.etree.ElementTree as ET

from sqlalchemy import select, update
from constants.user_messages import UserMessageKey, user_message
from models.sql.slide import SlideModel
from services.svg_templates.chapters import chapter_from_context
from services.svg_templates.selection_material import template_package
from services.svg_templates.glyph_fallback import effective_template_font_manifest
from services.authored_canvas import presentation_canvas_contract, presentation_canvas_metadata
from services.slide_image_sets import _save_slide_pngs
from services.svg_contract import finalize_svg, source_digest
from services.svg_document_constraints import require_local_svg_edit
from services.svg_renderer import render_svg_with_metrics
from services.svg_remake_vector_offer import (
    refresh_remake_vectors, remake_offer_receipt, apply_remake_offer_quality)
from services.generation_core.authoring.author_slide_svg import author_slide_svg
from utils.hashing import sha256_hex


def _v7_source_profile(snapshot):
    from services.svg_authoring_profile import behaviour_profile, read_authoring_profile

    profile = behaviour_profile(read_authoring_profile(snapshot))
    return bool(profile and profile["version"] in {7, 8})


def _common_header_page(presentation, slides, index):
    snapshot = presentation.theme.get("svg", {}).get("styleSnapshot") or {}
    if snapshot.get("common_header") is None:
        return None
    from services.svg_common_header import validate_common_header_outline
    outline = getattr(presentation, "outlines", None)
    pages = outline.get("slides") if isinstance(outline, dict) else None
    if not isinstance(pages, list) or len(pages) != len(slides):
        raise ValueError("svg_common_header_binding_incomplete")
    validate_common_header_outline(snapshot, outline)
    page, target = pages[index], slides[index]
    binding = page["common_header"]
    if (target.index != index or (target.content or {}).get("source") != page["content"]
            or page.get("title_source_digest") != binding.get("title_source_digest")):
        raise ValueError("svg_common_header_source_mismatch")
    return deepcopy(binding)


def _template_context(presentation, slides, index):
    snapshot = (presentation.theme.get("svg", {}) or {}).get("styleSnapshot") or {}
    if (snapshot.get("svg_template") or {}).get("mode") != "template-redesign":
        return snapshot, None
    from services.svg_templates.generation import template_page_context
    target = slides[index]
    source = (target.content or {}).get("source")
    if not isinstance(source, str):
        raise ValueError("svg_template_page_context_missing")
    receipt = (target.content or {}).get("svgReceipt") or {}
    from services.svg_template_page_lifecycle import saved_template_page_chapter
    context = template_page_context(snapshot, index, len(slides), source,
                                    chapter=saved_template_page_chapter(presentation, target, receipt.get("svg_template_page")),
                                    saved_context=receipt.get("svg_template_page"))
    if context != receipt.get("svg_template_page"):
        raise ValueError("svg_template_page_context_changed")
    return snapshot, context


def _remake_intent(presentation, slides, index, source, quality_policy):
    """Rebuild advice only for documents that opted in at generation time."""
    from services.generation_core.drivers.svg.visual_intent import (
        VISUAL_INTENT_VERSION, build_deck_visual_intents,
    )
    from services.page_remake_core import _canonical_digest
    from services.svg_visual_intent_checkpoint import svg_page_roles, uses_explicit_page_roles

    svg = presentation.theme["svg"]
    if svg.get("sourcePreservation") is not None:
        return None, None
    # An inserted slide may have no marker. Never trust a saved recommendation
    # after a source edit or reorder, and never upgrade a historical contract.
    snapshot = svg["styleSnapshot"]
    explicit_roles = uses_explicit_page_roles(snapshot)
    uses_intent = False
    contents, page_roles = [], []
    for position, slide in enumerate(slides):
        content = slide.content or {}
        if not isinstance(content, dict):
            return None, None
        receipt = content.get("svgReceipt") or {}
        if (not isinstance(receipt, dict) or receipt.get("source_preservation") is not None
                or receipt.get("rasterApprovalPin") is not None):
            return None, None
        saved = receipt.get("visual_intent")
        if saved is not None:
            if not isinstance(saved, dict) or saved.get("contract_version") != VISUAL_INTENT_VERSION:
                return None, None
            uses_intent = True
        text = source if position == index else content.get("source")
        role = "content"
        if explicit_roles:
            page = receipt.get("svg_template_page")
            if page is not None and not isinstance(page, dict):
                return None, None
            role = (page or {}).get("role") or content.get("role", "content")
        if not isinstance(text, str) or not isinstance(role, str):
            return None, None
        contents.append(text)
        page_roles.append(role)
    if not uses_intent:
        return None, None
    if any(slide.owner_id != presentation.owner_id or slide.presentation != presentation.id for slide in slides):
        raise ValueError("svg_page_remake_source_changed")

    roles = svg_page_roles(snapshot, page_roles, include_title_slide=presentation.include_title_slide)
    intent = build_deck_visual_intents(contents, roles, quality_policy=quality_policy)[index]
    # Bind the whole ordered input without storing a second copy of the source.
    binding = _canonical_digest({
        "style": snapshot.get("digest"),
        "template": (snapshot.get("svg_template") or {}).get("digest"),
        "pages": [(str(slide.id), role, source_digest(text))
                  for slide, role, text in zip(slides, roles, contents, strict=True)],
        "intent": intent,
    })
    return intent, binding


def _local_svg_content(svg, baseline):
    """A local layout correction retains the current page's text and images."""
    from services.svg_contract import PAGE_NUMBER_ID

    if len(svg.encode("utf-8")) > 2 * 1024 * 1024 or re.search(r"<!|<\?", svg):
        raise ValueError("svg_local_edit_input_invalid")
    root, previous = ET.fromstring(svg), ET.fromstring(baseline)

    def text_nodes(tree):
        return Counter(" ".join("".join(node.itertext()).split()) for node in tree.iter()
            if node.tag == "{http://www.w3.org/2000/svg}text"
            and node.get("id") != PAGE_NUMBER_ID
            and not node.get("id", "").startswith("svg-system-master-"))

    def images(tree):
        return Counter(node.get("href") for node in tree.iter()
                       if node.tag == "{http://www.w3.org/2000/svg}image")

    if text_nodes(root) != text_nodes(previous) or images(root) != images(previous):
        raise ValueError("svg_local_edit_content_changed")
    return root


def _deck_requirements_revision(presentation):
    from services.generation_core.drivers.svg.native_requirements import requirements_revision
    return requirements_revision((presentation.theme.get("svg", {}) or {}).get("styleSnapshot"))


def _local_native_projection(svg, native, presentation, target):
    objects, summary = _native_projection(svg, native, presentation_canvas_metadata(presentation.theme),
        (target.content or {}).get("source", ""), revision=_deck_requirements_revision(presentation))
    from services.generation_core.native_objects import SLIDE_CONTENT_KEY
    previous = (target.content or {}).get(SLIDE_CONTENT_KEY) or {}
    previous_ids = {(item.get("id"), item.get("kind")) for item in previous.get("objects", [])}
    current_ids = {(item.get("id"), item.get("kind")) for item in (objects or {}).get("objects", [])}
    if (summary and summary.get("dropped")
            or not previous_ids.issubset(current_ids)):
        raise ValueError("svg_local_edit_native_evidence_required")
    return objects, summary


def _source_candidate_quality(quality, svg, source):
    """Apply the same measured source guards used before generation publication."""
    from services.generation_core.drivers.svg.timeline_ink_guard import (
        apply_timeline_ink_quality, source_timeline_rows,
    )
    from services.generation_core.drivers.svg.source_classification_association import apply_source_classification_association
    from services.generation_core.drivers.svg.source_paint_occlusion import apply_source_paint_occlusion

    if source_timeline_rows(source):
        apply_timeline_ink_quality(quality, svg, source, allow_unlabeled=True)
    apply_source_classification_association(quality, svg, source)
    apply_source_paint_occlusion(quality, svg)
    paint = quality.get("source_paint_occlusion", {}).get("status")
    if paint in {"occluded", "unproven"}:
        return "svg_source_paint_occluded" if paint == "occluded" else "svg_source_paint_unproven"
    if quality.get("source_classification_association", {}).get("status") == "unproven":
        return "svg_source_classification_missing"
    if quality.get("timeline_caption_ink", {}).get("collisions"):
        return "svg_timeline_caption_ink_failed"
    if quality.get("passed") is not True:
        return "svg_source_quality_failed"
    return None


def _native_candidate(svg, authored_svg, declarations):
    from services.generation_core.drivers.svg.native_declarations import bind_native_declarations, native_binding_digest
    payload = {"svgDigest": source_digest(svg), "nativeBindingDigest": native_binding_digest(svg)}
    bind_native_declarations(payload, authored_svg, declarations)
    return payload


def _candidate_digest(svg, image, native=None, *, mode='author', source_binding=None, generated_offer=None,
                      source_preservation=None, source_failure_recovery=None, intent_binding=None):
    from services.page_remake_core import _canonical_digest
    payload = {'svg': svg, 'image': image, **({'native': native} if native is not None else {})}
    if mode in {'remeasure_source', 'local_svg'}:
        payload.update(mode=mode, source_binding=source_binding)
    if generated_offer is not None:
        payload['generated_asset_offer'] = generated_offer
    if source_preservation is not None:
        payload['source_preservation'] = source_preservation
    if source_failure_recovery is not None:
        payload["source_failure_recovery"] = source_failure_recovery
    if intent_binding is not None:
        payload["intent_binding"] = intent_binding
    return _canonical_digest(payload)


def _verify_remake_source(svg, receipt, source, snapshot, context, index):
    """Replay source facts and the current frozen frame, not a self-attested frame."""
    from services.source_content.template_composition import compose_source_template
    from services.source_content.retention import retention_policy
    from services.svg_templates.generation import context_frame

    envelope = (receipt or {}).get('template_composition') or {}
    if (not isinstance(receipt, dict) or context is None
            or receipt.get('source_authoring_contract') != snapshot.get('source_authoring_contract')
            or receipt.get('style_digest') != snapshot.get('digest')
            or receipt.get('source_chart_contract') != snapshot.get('source_chart_contract')
            or (receipt.get('source_content_retention') or {}).get('policy') != retention_policy(snapshot)
            or envelope.get('page_context_digest') != context['digest']
            or envelope.get('frame') != context_frame(snapshot, context).model_dump(mode='json')
            or envelope.get('dynamic_values') != context['dynamic_values']
            or envelope.get('body_font_manifest') != (effective_template_font_manifest(snapshot)
                if snapshot.get('template_glyph_fallback') else None)):
        raise ValueError('svg_source_remake_binding_invalid')
    source['verifier'].verify_receipt(svg, receipt, index)
    slots = {b['slot_id']: {'required': True} for b in receipt['bindings'] if b['kind'] == 'image'}
    compose_source_template(svg, receipt, source['manifest'], index, snapshot=snapshot,
        context=context, allow_existing=True, source_manifest=slots)


async def _remake_source_context(session, presentation, slides, index, snapshot, context):
    """Load the same immutable, owner-scoped evidence used for source export."""
    marker = (presentation.theme.get('svg') or {}).get('sourcePreservation')
    target = slides[index]
    receipt = ((target.content or {}).get('svgReceipt') or {}).get('source_preservation')
    if marker and not receipt:
        from services.svg_source_failed_page_remake import failed_source_recovery_context
        return await failed_source_recovery_context(session, presentation, slides, index, snapshot, context)
    if marker is None and receipt is None and snapshot.get('source_authoring_contract') is None:
        return None
    if (not isinstance(marker, dict) or not isinstance(receipt, dict)
            or marker.get('schemaVersion') != 'svg-source-preservation/v1'
            or marker.get('pageCount') != len(slides) or target.index != index
            or receipt.get('manifest_digest') != marker.get('manifestDigest')
            or receipt.get('page_count') != len(slides)
            or snapshot.get('source_authoring_contract') != {'version': 'svg-source-whole-page/v1'}
            or context is None):
        raise ValueError('svg_source_remake_contract_unsupported')
    from models.sql.source_content import SourceContentManifestRecord
    from services.source_content.manifest_store import _manifest_from_record, _scope
    from services.svg_source_layout import ValidatedSourcePages

    owner = presentation.owner_id
    rows = (await session.scalars(select(SourceContentManifestRecord).where(
        SourceContentManifestRecord.owner_scope == _scope(owner),
        SourceContentManifestRecord.owner_id == owner,
        SourceContentManifestRecord.manifest_digest == receipt.get('manifest_digest'),
        SourceContentManifestRecord.source_digest == receipt.get('source_digest')))).all()
    if len(rows) != 1:
        raise ValueError('svg_source_remake_manifest_invalid')
    manifest = _manifest_from_record(rows[0], owner_id=owner)
    source = {'manifest': manifest, 'verifier': ValidatedSourcePages(manifest)}
    _verify_remake_source(target.svg_content, receipt, source, snapshot, context, index)
    source['receipt'] = deepcopy(receipt)
    return source


def _remake_source_image_slots(source, assets, index):
    """Match every offered occurrence, including previously omitted backgrounds."""
    import uuid

    blocks = [b for b in source['manifest'].units[index].blocks if b.kind == 'image']
    if not blocks and assets is None:
        return {}
    if assets is None:
        raise ValueError('svg_source_remake_images_unbound')
    offered = next((set(p.slot_ids) for p in assets[0].offered_pages if p.page_index == index), None)
    if offered is None:
        raise ValueError('svg_source_remake_images_unbound')
    slots = [s for s in assets[0].slots if s.slot_id in offered]
    result = {}
    for block in blocks:
        try:
            occurrence = uuid.UUID(block.source_block_id)
        except ValueError:
            occurrence = uuid.uuid5(assets[0].presentation_id, 'source-occurrence:' + block.source_block_id)
        matches = [s for s in slots if s.occurrence_id == occurrence
                   and 'sha256:' + s.source_sha256 == block.payload.get('contentDigest')]
        if len(matches) != 1:
            raise ValueError('svg_source_remake_images_unbound')
        result[block.source_block_id] = matches[0].slot_id
    if set(result.values()) != offered or len(set(result.values())) != len(result):
        raise ValueError('svg_source_remake_images_unbound')
    return result


def _verify_remake_image_bindings(receipt, source, assets, index):
    slots = _remake_source_image_slots(source, assets, index)
    if any(b.get('slot_id') != slots.get(b.get('source_id'))
           for b in receipt['bindings'] if b.get('kind') == 'image'):
        raise ValueError('svg_source_remake_images_unbound')


def _remake_source_render_kwargs(receipt, snapshot, context, native, svg, minimum):
    from services.svg_templates.generation import context_frame
    from services.generation_core.drivers.svg.native_chart_evidence import chart_witness_render_kwargs, paint_probe
    result = {'required_text': [b['text'] for b in receipt['bindings']
        if b['kind'] in {'text', 'table_cell'} and b.get('text', '').strip()], 'minimum_font_px': minimum}
    frame = context_frame(snapshot, context)
    if frame.schema_version == 'svg-template-frame/v3':
        from services.svg_templates.frame_glyphs import validate_frame_glyph_authority
        result['fixed_glyph_preview'] = validate_frame_glyph_authority(frame).model_dump(mode='json')
    if receipt.get('whole_page_native_groups') or receipt.get('source_native_charts'):
        from services.generation_core.drivers.svg.native_requirements import requirements_revision
        probe = paint_probe(snapshot)
        result.update(chart_witness_render_kwargs({**(native or {}), 'source_preservation': receipt}, svg,
            revision=requirements_revision(snapshot), **({'paint_probe': probe} if probe is not None else {})))
    return result


def _measured_remake_source(receipt, quality, svg):
    if (quality.get('passed') is not True or quality.get('measurement_complete') is not True
            or quality.get('source_digest') != source_digest(svg)):
        raise ValueError('svg_source_quality_failed')
    return {**deepcopy(receipt), 'rendering_verified': True}


def _native_projection(svg, native, metadata, source, *, revision=None, source_preservation=None):
    from services.generation_core.drivers.svg.native_declarations import bound_declarations, native_binding_digest
    from services.generation_core.drivers.svg.native_publish import canvas_point_per_px, page_native_objects
    from services.generation_core.drivers.svg.native_requirements import apply_requested_native_quality
    if native is not None and (not isinstance(native, dict) or native.get("svgDigest") != source_digest(svg)
            or native.get("nativeBindingDigest") != native_binding_digest(svg)):
        raise ValueError("svg_page_remake_native_binding_invalid")
    payload = {**(native or {}), "svg_content": svg}
    if source_preservation is not None:
        payload['source_preservation'] = source_preservation
    record, current = bound_declarations(payload, svg)
    if record is not None and not current:
        raise ValueError("svg_page_remake_native_binding_invalid")
    scale = canvas_point_per_px(metadata)
    quality = {"passed": True, "failures": []}
    from services.generation_core.drivers.svg.native_requirements import REQUIREMENTS_VERSION_V4, REQUIREMENTS_VERSION_V5
    if source_preservation is None and (native is not None or revision == REQUIREMENTS_VERSION_V5):
        apply_requested_native_quality(quality, payload, svg, source, pt_per_px=scale, revision=revision)
        if quality.get("passed") is False:
            raise ValueError("svg_page_remake_requested_native_missing")
    objects, summary = page_native_objects(payload, pt_per_px=scale,
        **({"revision": revision} if revision in (REQUIREMENTS_VERSION_V4, REQUIREMENTS_VERSION_V5) else {}))
    if source_preservation is not None:
        required = {item['element_id'] for key in ('whole_page_native_groups', 'source_native_charts')
                    for item in source_preservation.get(key, [])}
        if not required.issubset({item['id'] for item in (objects or {}).get('objects', [])}):
            raise ValueError('svg_source_native_chart_unprojectable')
    return objects, summary


def _apply_v5_rendered_native_quality(quality, svg, native, metadata, source, revision, *, render_capture=None,
                                      paint_deferred=False, source_preservation=None, source_snapshot=None):
    """Finish v5 chart content using this render's measurement.

    With ``paint_deferred`` the render carried no chart witness manifest and
    chart paint stays ``pending`` for post-publication verification.
    """
    from services.generation_core.drivers.svg.native_requirements import (
        REQUIREMENTS_VERSION_V5, apply_requested_native_quality,
    )
    if revision != REQUIREMENTS_VERSION_V5:
        return
    from services.generation_core.drivers.svg.native_publish import canvas_point_per_px
    if source_preservation is not None:
        from services.generation_core.drivers.svg.render import _apply_preserved_v5_chart_quality
        from services.generation_core.drivers.svg.native_chart_evidence import paint_probe
        probe = paint_probe(source_snapshot or {})
        _apply_preserved_v5_chart_quality(quality,
            {**(native or {}), 'source_preservation': source_preservation}, svg, source, revision=revision,
            pt_per_px=canvas_point_per_px(metadata), render_capture=render_capture, paint_deferred=False,
            **({'paint_probe': probe} if probe is not None else {}))
        if quality.get('passed') is not True:
            raise ValueError('svg_source_quality_failed')
        return
    apply_requested_native_quality(quality, {**(native or {}), "svg_content": svg}, svg, source,
        pt_per_px=canvas_point_per_px(metadata), revision=revision, render_capture=render_capture, post_render=True,
        **({"paint_deferred": True} if paint_deferred else {}))
    from services.generation_core.quality.page_failure_kind import quality_keeps_content
    if (quality.get("requestedNativeObjects") or {}).get("passed") is False and not quality_keeps_content(quality):
        raise ValueError("svg_page_remake_requested_native_missing")


async def preview_svg(presentation, slides, index, request, task, session):
    contextual_image = None
    if getattr(request, "contextual_image", None) is not None:
        from services.svg_preview_context_image import resolve_context_image
        contextual_image = await resolve_context_image(
            session, request.contextual_image, getattr(request, "_contextual_image_binding", None),
        )
    from services.page_remake_core import (
        AuthoredPageRemakeError, PREVIEW_KIND, _set_task, authored_page_source_digest,
    )
    target = slides[index]
    mode = getattr(request, "mode", "author")
    local_measurement = mode == "remeasure_source"
    local_edit = mode == "local_svg"
    local = local_measurement or local_edit
    if mode not in {"author", "remeasure_source", "local_svg"}:
        raise ValueError("svg_page_remake_mode_invalid")
    if (task.owner_id != presentation.owner_id or target.owner_id != presentation.owner_id
            or target.presentation != presentation.id):
        raise ValueError("svg_page_remake_source_changed")
    if local and getattr(request, "source_digest", None) != source_digest(target.svg_content):
        raise ValueError("svg_page_remake_source_changed")
    if local_edit:
        require_local_svg_edit(presentation, target)
    if hasattr(request, "_svg_preview_provider_plan"):
        from services.svg_preview_provider_plan import validate_svg_preview_requests
        try:
            validate_svg_preview_requests(request._svg_preview_provider_plan, presentation, target, mode)
        except ValueError as error:
            raise AuthoredPageRemakeError(str(error), stage="preview_preflight") from error
    review_operation_id = getattr(request, "review_operation_id", None)
    if review_operation_id:
        from services.svg_review_remake_context import resolve_review_remake_context
        try:
            await resolve_review_remake_context(session, presentation, slides, review_operation_id, [index])
        except ValueError as error:
            raise AuthoredPageRemakeError(str(error), stage="review_validation") from error
    from services.svg_templates.selection_material import ensure_snapshot_material
    await ensure_snapshot_material(session, (presentation.theme.get("svg", {}) or {}).get("styleSnapshot"))
    snapshot, template_page = _template_context(presentation, slides, index)
    source_context = await _remake_source_context(session, presentation, slides, index, snapshot, template_page)
    preservation = deepcopy(source_context['receipt']) if source_context is not None else None
    source_recovery = source_context.get("recovery") if source_context else None
    recovery_asset_envelope = None
    if source_recovery and mode != "author":
        raise ValueError("svg_source_remake_failed_target_requires_author")
    if local_measurement and preservation is not None and (
            preservation.get('whole_page_native_groups') or preservation.get('source_native_charts')):
        raise ValueError('svg_source_remake_chart_remeasurement_unsupported')
    from services.svg_document_mutations import read_svg_slide_assets, rebound_placement, materialize_rebound_svg
    assets = ((source_context["assets_source"], None, None) if source_recovery
              else await read_svg_slide_assets(session, presentation, target))
    if source_context is not None:
        if source_recovery:
            _remake_source_image_slots(source_context, assets, index)
        else:
            _verify_remake_image_bindings(preservation, source_context, assets, index)
    canvas = presentation_canvas_contract(presentation.theme)
    from services.document_canvas import DocumentCanvasMetadata, parse_canvas_metadata
    metadata = parse_canvas_metadata(presentation_canvas_metadata(presentation.theme))
    physical_kwargs = {"physical_canvas": metadata} if isinstance(metadata, DocumentCanvasMetadata) else {}
    readability_policy = ((target.content or {}).get("svgReceipt") or {}).get("readability_policy")
    snapshot = presentation.theme["svg"]["styleSnapshot"]
    header_page = _common_header_page(presentation, slides, index)
    header_kwargs = {"header_page": header_page} if header_page is not None else {}
    from services.svg_authoring_profile import read_quality_recovery_policy
    recovery_policy = read_quality_recovery_policy(snapshot)
    v7_source = _v7_source_profile(snapshot)
    manifest = {}
    for number, node in enumerate(ET.fromstring(target.svg_content).iter()):
        if node.tag.endswith("}image"):
            manifest[f"source-slot-{number}"] = {"data_url": node.get("href"), "required": True,
                                                "description": "Preserve this existing source image"}
    contract = None
    if assets is not None:
        source_index = (index if source_recovery else target.content["svgAssetManifest"].get("sourcePageIndex", index))
    if assets is not None and local:
        from services.svg_asset_resolver import _contract_manifest
        offered = next(page.slot_ids for page in assets[0].offered_pages if page.page_index == source_index)
        contract = {slot: policy for slot, policy in _contract_manifest(assets[0]).items() if slot in offered}
    if assets is not None and not local:
        from types import SimpleNamespace
        from services.artifact_store import configured_public_artifact_service
        from services.svg_generation_assets import author_images
        from services.svg_asset_resolver import _contract_manifest
        from utils.owner_context import get_current_owner_id, get_current_tenant_id
        manifest = await author_images(session, configured_public_artifact_service(),
            context=SimpleNamespace(owner_id=get_current_owner_id(), tenant_id=get_current_tenant_id()),
            manifest=assets[0], page_index=source_index)
        contract = {key: value for key, value in _contract_manifest(assets[0]).items() if key in manifest}
    source = target.content.get("source") or "\n".join(ET.fromstring(target.svg_content).itertext())
    if source_recovery:
        source = source_context["template_content"]
    baseline_digest = authored_page_source_digest(target)
    await _set_task(session, task, status="running",
                    message=user_message(UserMessageKey.REMAKE_SVG_RUNNING, page=index + 1))
    from utils.generation_model import generation_model_context
    instruction = "\n".join(value for value in [presentation.instructions,
        None if local else request.instruction] if value)
    source_minimum = None
    if source_context is not None:
        from services.document_canvas_generation import source_restyle_font_floor, svg_quality_font_floor
        source_minimum = max((preservation or {}).get("font_policy", {}).get("minimum_px", 0),
            source_restyle_font_floor(instruction, metadata),
            svg_quality_font_floor(readability_policy) if readability_policy is not None else 0)
    generated_asset_offer = None
    result = None
    intent_binding = None

    def reject(error, stage, *, candidate_svg=None, candidate_native=None, candidate_quality=None):
        code = getattr(error, "code", None)
        if not isinstance(code, str):
            match = re.match(r"(svg_[a-z0-9_]+)(?::|$)", str(error))
            code = match[1] if match else "svg_page_remake_candidate_invalid"
        evidence = {
            "kind": PREVIEW_KIND, "phase": "preview_rejected", "source_format": "svg",
            "presentation_id": str(presentation.id), "slide_id": str(target.id), "slide_index": index,
            "source_digest": baseline_digest, "source_revision": presentation.revision, "mode": mode,
            "original_source_digest": source_digest(target.svg_content),
            "source_content_digest": "sha256:" + sha256_hex(source.encode("utf-8")),
            "provider_result_returned": result is not None,
            "failure_class": type(error).__name__, "failure_detail": str(error)[:600],
            "instruction": instruction,
            "validation": {"candidate_render": "failed" if candidate_quality is not None else "not_measured",
                           "reason_code": code, "stage": stage},
            "publish": {"status": "blocked", "rollback_available": False},
        }
        if result is not None:
            evidence.update(raw_response=result.raw_response, provider_receipt=result.receipt,
                            candidate_svg=result.svg_content)
        if candidate_svg is not None:
            evidence.update(candidate_svg=candidate_svg, canonical_source_digest=source_digest(candidate_svg))
        if candidate_native is not None:
            evidence["candidate_native"] = candidate_native
        if candidate_quality is not None:
            evidence["svg_quality"] = candidate_quality
        raise AuthoredPageRemakeError(code, stage=stage, retryable=False,
                                     preview_evidence=evidence) from error

    if local_measurement:
        final, native = target.svg_content, None
        if template_page is not None:
            from services.svg_templates.generation import compose_template_page
            try:
                compose_template_page(snapshot, final, template_page, allow_existing=True, source_manifest=contract)
            except ValueError:
                reject(ValueError("svg_template_frame_change_requires_new_revision"), "template_frame_validation")
    elif local_edit:
        try:
            from services.generation_core.drivers.svg.native_declarations import extract_native_declarations
            from services.generation_core.drivers.svg.server_chart_data_ref import chart_literals
            root = _local_svg_content(request.svg_content, target.svg_content)
            # References resolve from the content a remake author is given (``source``).
            declarations = extract_native_declarations(root, chart_literals=chart_literals(snapshot, source))
            clean = ET.tostring(root, encoding="unicode")
            if template_page is not None:
                from services.svg_templates.generation import compose_template_page
                try:
                    final = compose_template_page(snapshot, clean, template_page, allow_existing=True, source_manifest=contract)
                except ValueError as error:
                    if str(error) == "svg_template_frame_changed":
                        raise ValueError("svg_template_frame_change_requires_new_revision") from error
                    raise
            else:
                final = finalize_svg(clean, index=index, n=len(slides), width=canvas.width_px,
                    height=canvas.height_px, style_snapshot=snapshot, source_manifest=contract,
                    **({**header_kwargs, "allow_existing_common_header": True} if header_kwargs else {}))
            native = _native_candidate(final, clean, declarations)
            _local_native_projection(final, native, presentation, target)
        except Exception as error:
            reject(error, "local_candidate_validation")
    else:
        author_instruction = instruction
        if review_operation_id:
            # Re-read after preview preparation; the candidate must bind the
            # same source that the saved page review describes.
            from sqlalchemy import select
            from models.sql.slide import SlideModel
            await session.refresh(presentation)
            fresh_slides = list((await session.scalars(select(SlideModel).where(
                SlideModel.presentation == presentation.id).order_by(SlideModel.index)
                .execution_options(populate_existing=True))).all())
            try:
                advice = await resolve_review_remake_context(
                    session, presentation, fresh_slides, review_operation_id, [index])
                if authored_page_source_digest(fresh_slides[index]) != baseline_digest:
                    raise ValueError("svg_review_remake_stale")
            except ValueError as error:
                raise AuthoredPageRemakeError(str(error), stage="review_validation") from error
            author_instruction = "\n\n".join(value for value in (instruction, advice[index]) if value)
        try:
            intent, intent_binding = _remake_intent(presentation, slides, index, source, recovery_policy)
            role = intent["page_role"] if intent is not None else target.content.get("role", "content")
            with generation_model_context(presentation.theme["svg"].get("codexGenerationPreset")):
                if source_context is not None:
                    from services.generation_core.authoring.author_source_svg_layout import author_source_svg_layout
                    from services.svg_template_page_lifecycle import saved_template_page_chapter
                    result = await author_source_svg_layout(source_context['manifest'], index, snapshot,
                        source_images=manifest, image_slots=_remake_source_image_slots(source_context, assets, index),
                        min_font_size_px=source_minimum, width=canvas.width_px, height=canvas.height_px,
                        instructions=author_instruction, previous_svg=None if source_recovery else preservation['template_composition']['body_svg'],
                        _validated_pages=source_context['verifier'].pages_for(snapshot.get('source_chart_contract')),
                        template_content=source, template_role=template_page['role'],
                        template_chapter=saved_template_page_chapter(presentation, target, template_page),
                        physical_canvas=metadata, source_recovery_budget=("published-source-xml-recovery/v1" if source_recovery else None), contextual_image=contextual_image, preview_amendment=request.instruction)
                else:
                    fresh_offer = await refresh_remake_vectors(session, presentation, target, snapshot, source,
                        provider_plan=getattr(request, "_svg_preview_provider_plan", None))
                    author_manifest = dict(manifest)
                    if fresh_offer is not None:
                        if set(author_manifest) & set(fresh_offer["vectors"]):
                            raise ValueError("svg_remake_generated_offer_slot_collision")
                        author_manifest.update(fresh_offer["vectors"])
                    result = await author_slide_svg(source, snapshot, role, index, len(slides),
                        instructions=author_instruction, source_images=author_manifest,
                        **({"visual_intent": intent} if intent is not None else {}),
                        **{'previous_svg': target.svg_content} if recovery_policy or template_page is not None else {}, canonical_source_images=assets is not None, **physical_kwargs, **header_kwargs, **{'template_chapter': chapter_from_context(template_page)} if template_page is not None else {}, required_icon_use=fresh_offer['requirement'] if fresh_offer else None, contextual_image=contextual_image)
                    generated_asset_offer = remake_offer_receipt(fresh_offer, result.receipt)
        except Exception as error:
            reject(error, "generation")
        if result.receipt.get("validation_error"):
            reject(ValueError(result.receipt["validation_error"]), "author_validation")
        try:
            if source_context is not None:
                from services.source_content.template_composition import compose_source_template
                final, preservation = compose_source_template(result.svg_content,
                    result.receipt.get('source_preservation'), source_context['manifest'], index,
                    snapshot=snapshot, context=template_page, source_manifest=contract)
                _verify_remake_image_bindings(preservation, source_context, assets, index)
                _verify_remake_source(final, preservation, source_context, snapshot, template_page, index)
            elif template_page is not None:
                from services.svg_templates.generation import compose_template_page
                final = compose_template_page(snapshot, result.svg_content, template_page, source_manifest=contract)
            else:
                final = finalize_svg(result.svg_content, index=index, n=len(slides), width=canvas.width_px,
                                     height=canvas.height_px, style_snapshot=snapshot, source_manifest=contract, **header_kwargs)
        except Exception as error:
            reject(error, "canonical_validation")
        try:
            native = _native_candidate(final, result.svg_content, result.native_declarations)
            _native_projection(final, native, presentation_canvas_metadata(presentation.theme), source,
                               revision=_deck_requirements_revision(presentation), source_preservation=preservation)
        except Exception as error:
            reject(error, "native_validation", candidate_svg=final)
    render_source = final
    try:
        from services.svg_presentation_checkpoint import _required_numeric_claims
        from services.svg_master_furniture import master_furniture_receipt
        furniture = (master_furniture_receipt(final, snapshot, index=index, n=len(slides),
            width=canvas.width_px, height=canvas.height_px, source_manifest=contract, header_page=header_page)
            if header_page is not None else None)
        if template_page is not None:
            furniture = master_furniture_receipt(final, snapshot, index=index, n=len(slides),
                width=canvas.width_px, height=canvas.height_px, source_manifest=contract,
                template_page_context=template_page)
        if assets is not None:
            if source_recovery:
                from services.svg_generation_assets import preview_screen_placement
                from services.artifact_store import configured_public_artifact_service
                recovery_asset_envelope, render_source, placement = await preview_screen_placement(
                    session, configured_public_artifact_service(), presentation=presentation,
                    task=task, manifest=assets[0], source_pointer=source_context["source_pointer"],
                    svg=final, page_index=index, candidates=None,
                    width=canvas.width_px, height=canvas.height_px, system_furniture=furniture)
                assets = (assets[0], placement, render_source)
            else:
                placement = rebound_placement(final, assets[0], assets[1], revision=presentation.revision + 1,
                    system_furniture=furniture, width=canvas.width_px, height=canvas.height_px,
                    **({'page_index': source_index} if source_context is not None else {}))
                render_source = await materialize_rebound_svg(session, presentation, final, assets[0], placement, source_index,
                    system_furniture=furniture)
        # No chart witness manifest: v5 chart paint is verified after publication.
        render = await render_svg_with_metrics(final, width=canvas.width_px, height=canvas.height_px,
            readability_policy=readability_policy,
            materialized_svg=render_source if render_source != final else None,
            instructions=None if source_context is not None else instruction,
            **({"font_manifest": effective_template_font_manifest(snapshot)} if template_page is not None else {}),
            **({"timeline_ink_probe": True} if v7_source else {}),
            **({"required_text": _required_numeric_claims(source)} if local_edit else {}),
            **(_remake_source_render_kwargs(preservation, snapshot, template_page, native, final, source_minimum)
               if source_context is not None else {}),
            **({"system_furniture": furniture} if furniture is not None else {}),
            **physical_kwargs)
        apply_remake_offer_quality(render.quality, generated_asset_offer)
        _apply_v5_rendered_native_quality(render.quality, final, native,
            presentation_canvas_metadata(presentation.theme), source, _deck_requirements_revision(presentation), render_capture=render,
            paint_deferred=True, source_preservation=preservation, source_snapshot=snapshot)
        if template_page is not None:
            from services.svg_templates.generation import apply_template_body_quality
            apply_template_body_quality(render.quality, final, snapshot, template_page)
        if header_page is not None:
            from services.generation_core.drivers.svg.render import _apply_common_header_quality
            _apply_common_header_quality(render.quality, final, snapshot["common_header"], header_page, furniture)
    except Exception as error:
        reject(error, "candidate_render", candidate_svg=final, candidate_native=native)
    try:
        failure = ("svg_common_header_quality_failed" if header_page and header_page.get("applied")
            and (render.quality.get("common_header") or {}).get("passed") is not True else
            _source_candidate_quality(render.quality, final, source) if v7_source else None)
        if generated_asset_offer is not None and render.quality.get("passed") is not True:
            failure = "svg_source_quality_failed"
    except Exception as error:
        reject(error, "source_quality", candidate_svg=final, candidate_native=native,
               candidate_quality=render.quality)
    if not failure and template_page is not None and (render.quality.get("passed") is not True
            or render.quality.get("measurement_complete") is not True):
        failure = "svg_template_preservation_unverified"
    if not failure and local and (render.quality.get("passed") is not True
            or render.quality.get("measurement_complete") is not True
            or render.quality.get("source_digest") != source_digest(final)):
        failure = "svg_source_quality_failed"
    if source_context is not None:
        try:
            preservation = _measured_remake_source(preservation, render.quality, final)
        except ValueError as error:
            failure = str(error)
    try:
        image = _save_slide_pngs(presentation.id, [render.png], str(task.id))[0]
    except Exception as error:
        reject(error, "candidate_capture", candidate_svg=final, candidate_native=native,
               candidate_quality=render.quality)
    source_binding = source_digest(target.svg_content) if local else None
    digest = _candidate_digest(final, image, native, mode=mode, source_binding=source_binding,
        intent_binding=intent_binding, generated_offer=generated_asset_offer, source_preservation=preservation, source_failure_recovery=source_recovery)
    if failure:
        evidence = {**({"generated_asset_offer": generated_asset_offer} if generated_asset_offer is not None else {}), 
            "kind": PREVIEW_KIND, "phase": "preview_rejected", "source_format": "svg",
            "presentation_id": str(presentation.id), "slide_id": str(target.id), "slide_index": index,
            "source_digest": baseline_digest, "source_revision": presentation.revision,
            "mode": mode, "canonical_source_digest": source_digest(final),
            "original_source_digest": source_digest(target.svg_content),
            "source_content_digest": "sha256:" + sha256_hex(source.encode("utf-8")),
            **({"remeasure_source_digest": source_binding} if local_measurement else {}),
            **({"local_source_digest": source_binding} if local_edit else {}),
            "candidate_svg": final, "candidate_image": image, "candidate_digest": digest,
            "svg_quality": render.quality, "candidate_native": native, "instruction": instruction,
            **({"raw_response": result.raw_response, "provider_receipt": result.receipt} if result is not None else {}),
            "validation": {"candidate_render": "failed", "reason_code": failure},
            "publish": {"status": "blocked", "rollback_available": False},
        }
        raise AuthoredPageRemakeError(failure, stage="source_quality", retryable=False,
                                     preview_evidence=evidence)
    ready_message = user_message(UserMessageKey.REMAKE_SVG_READY, page=index + 1)
    await _set_task(session, task, status="completed", message=ready_message, data={**({"generated_asset_offer": generated_asset_offer} if generated_asset_offer is not None else {}), 
        "kind": PREVIEW_KIND, "phase": "preview_ready", "source_format": "svg",
        "presentation_id": str(presentation.id), "slide_id": str(target.id), "slide_index": index,
        "source_digest": baseline_digest, "candidate_digest": digest,
        "source_revision": presentation.revision,
        **({"intent_binding": intent_binding} if intent_binding is not None else {}),
        **({"review_operation_id": review_operation_id} if review_operation_id else {}),
        "mode": mode,
        **({"remeasure_source_digest": source_binding} if local_measurement else {}),
        **({"local_source_digest": source_binding} if local_edit else {}),
        "candidate_svg": final, "candidate_image": image, "svg_quality": render.quality,
        "candidate_native": native,
        **({'candidate_source_preservation': preservation, "source_failure_recovery": source_recovery, "source_recovery_assets": recovery_asset_envelope} if preservation is not None else {}),
        **({"raw_response": result.raw_response, "provider_receipt": result.receipt} if result is not None else {}),
        "instruction": instruction,
        "validation": {"candidate_render": "passed", "candidate_dom": "warning", "candidate_change": "unchanged_source" if local_measurement else "changed",
                       "semantic_review": "required"},
        "publish": {"status": "not_started", "rollback_available": False},
    })


async def publish_svg_candidate(session, presentation, slides, index, task, *, snapshot=True,
                                operation_id=None, attempt_token=None, expected_revision=None):
    from services import presentation_version_service as version_service
    from services.page_remake_core import (
        AuthoredPageRemakeError, PREVIEW_KIND, authored_page_source_digest,
    )
    from services.json_cas_predicate import _json_cas_predicate
    target = slides[index]
    from services.svg_templates.selection_material import ensure_snapshot_material
    await ensure_snapshot_material(session, (presentation.theme.get("svg", {}) or {}).get("styleSnapshot"))
    frozen_snapshot, template_page = _template_context(presentation, slides, index)
    header_page = _common_header_page(presentation, slides, index)
    data = task.data or {}
    from services.svg_document_mutations import read_svg_slide_assets, rebind_svg_assets
    assets = await read_svg_slide_assets(session, presentation, target)
    if (task.status != "completed" or task.owner_id != presentation.owner_id
            or target.owner_id != presentation.owner_id or data.get("kind") != PREVIEW_KIND
            or data.get("presentation_id") != str(presentation.id) or data.get("slide_id") != str(target.id)
            or data.get("slide_index") != index or data.get("source_format") != "svg"):
        raise AuthoredPageRemakeError("svg_page_remake_source_changed", stage="publish_validation")
    current_candidate = (data.get("phase") == "published" and data.get("publish", {}).get("status") == "published"
        and operation_id is not None and attempt_token is not None and expected_revision is not None
        and expected_revision == presentation.revision and target.svg_content == data.get("candidate_svg")
        and (target.properties or {}).get("image") == data.get("candidate_image"))
    if not current_candidate and (data.get("phase") != "preview_ready"
            or data.get("source_revision") != presentation.revision
            or data.get("source_digest") != authored_page_source_digest(target)):
        raise AuthoredPageRemakeError("svg_page_remake_source_changed", stage="publish_validation")
    source_context = await _remake_source_context(session, presentation, slides, index, frozen_snapshot, template_page)
    source_recovery = source_context.get("recovery") if source_context else None
    if not current_candidate and data.get("source_failure_recovery") != source_recovery:
        raise ValueError("svg_source_remake_failed_target_changed")
    if source_recovery:
        from services.svg_source_failed_page_remake import recovery_candidate_assets, recovery_asset_target
        assets = await recovery_candidate_assets(session, source_context, data)
    preservation = data.get('candidate_source_preservation')
    if source_context is not None:
        try:
            if source_recovery:
                _remake_source_image_slots(source_context, assets, index)
            else:
                _verify_remake_image_bindings(source_context['receipt'], source_context, assets, index)
            _verify_remake_source(data.get('candidate_svg'), preservation, source_context,
                frozen_snapshot, template_page, index)
            _verify_remake_image_bindings(preservation, source_context, assets, index)
            if current_candidate and preservation != source_context['receipt']:
                raise ValueError('svg_source_remake_binding_invalid')
        except (ValueError, TypeError, KeyError) as error:
            raise AuthoredPageRemakeError('svg_source_remake_binding_invalid', stage='publish_validation') from error
    elif preservation is not None:
        raise AuthoredPageRemakeError('svg_source_remake_binding_invalid', stage='publish_validation')
    svg, image = data.get("candidate_svg"), data.get("candidate_image")
    native = data.get("candidate_native")
    mode = data.get("mode", "author")
    local_measurement = mode == "remeasure_source"
    local_edit = mode == "local_svg"
    local = local_measurement or local_edit
    if local_measurement and preservation is not None and (
            preservation.get('whole_page_native_groups') or preservation.get('source_native_charts')):
        raise AuthoredPageRemakeError('svg_source_remake_chart_remeasurement_unsupported', stage='publish_validation')
    source_binding = data.get("remeasure_source_digest") if local_measurement else data.get("local_source_digest")
    if mode not in {"author", "remeasure_source", "local_svg"} or local_measurement and (
            svg != target.svg_content or source_binding != source_digest(target.svg_content)
            or native is not None):
        raise AuthoredPageRemakeError("svg_page_remake_source_changed", stage="publish_validation")
    if local_edit:
        try:
            require_local_svg_edit(presentation, target)
            _local_svg_content(svg, target.svg_content)
            if not current_candidate and source_binding != source_digest(target.svg_content):
                raise ValueError("svg_page_remake_source_changed")
        except (ValueError, TypeError, ET.ParseError) as error:
            raise AuthoredPageRemakeError(str(error), stage="publish_validation") from error
    intent_binding = data.get("intent_binding") if not local else None
    if not isinstance(svg, str) or not isinstance(image, str) or (
            data.get("candidate_digest") != _candidate_digest(svg, image, native, mode=mode, source_binding=source_binding,
                intent_binding=intent_binding, generated_offer=data.get('generated_asset_offer'), source_preservation=preservation, source_failure_recovery=data.get("source_failure_recovery"))):
        raise AuthoredPageRemakeError("svg_page_remake_candidate_invalid", stage="publish_validation")
    from services.svg_authoring_profile import read_quality_recovery_policy
    recovery_policy = read_quality_recovery_policy(frozen_snapshot)
    intent = None
    if intent_binding is not None and not current_candidate:
        source = (target.content or {}).get("source") or "\n".join(ET.fromstring(target.svg_content).itertext())
        intent, binding = _remake_intent(presentation, slides, index, source, recovery_policy)
        if binding != intent_binding:
            raise AuthoredPageRemakeError("svg_page_remake_source_changed", stage="publish_validation")
    from services.generation_core.native_objects import SLIDE_CONTENT_KEY as NATIVE_OBJECTS_KEY
    if local_measurement:
        native_objects = deepcopy((target.content or {}).get(NATIVE_OBJECTS_KEY))
        native_summary = deepcopy((target.content or {}).get("svgReceipt", {}).get("nativeObjects"))
    else:
        native_objects, native_summary = (_local_native_projection(svg, native, presentation, target) if local_edit
            else _native_projection(svg, native,
                presentation_canvas_metadata(presentation.theme), (target.content or {}).get("source", ""),
                revision=_deck_requirements_revision(presentation), source_preservation=preservation))
    if current_candidate and not local_measurement:
        if not isinstance(native, dict) or (target.content or {}).get(NATIVE_OBJECTS_KEY) != native_objects:
            raise AuthoredPageRemakeError("svg_page_remake_candidate_invalid", stage="publish_validation")
    canvas = presentation_canvas_contract(presentation.theme)
    if template_page is not None:
        from services.svg_templates.generation import compose_template_page
        try:
            source_contract = None
            if assets is not None:
                from services.svg_asset_resolver import _contract_manifest
                source_index = (index if source_recovery else target.content["svgAssetManifest"].get("sourcePageIndex", index))
                offered = next(page.slot_ids for page in assets[0].offered_pages if page.page_index == source_index)
                source_contract = {slot: policy for slot, policy in _contract_manifest(assets[0]).items() if slot in offered}
            compose_template_page(frozen_snapshot, svg, template_page, allow_existing=True, source_manifest=source_contract)
        except (ValueError, TypeError, ET.ParseError) as error:
            raise AuthoredPageRemakeError("svg_template_frame_change_requires_new_revision", stage="publish_validation") from error
    from services.document_canvas import DocumentCanvasMetadata, parse_canvas_metadata
    metadata = parse_canvas_metadata(presentation_canvas_metadata(presentation.theme))
    physical_kwargs = {"physical_canvas": metadata} if isinstance(metadata, DocumentCanvasMetadata) else {}
    readability_policy = ((target.content or {}).get("svgReceipt") or {}).get("readability_policy")
    source_minimum = None
    if source_context is not None:
        from services.document_canvas_generation import source_restyle_font_floor, svg_quality_font_floor
        source_minimum = max((source_context.get("receipt") or {}).get("font_policy", {}).get("minimum_px", 0),
            source_restyle_font_floor(data.get('instruction'), metadata),
            svg_quality_font_floor(readability_policy) if readability_policy is not None else 0)
    from services.svg_master_furniture import master_furniture_receipt
    furniture_manifest = None
    if header_page is not None and assets is not None:
        from services.svg_asset_resolver import _contract_manifest
        source_index = (index if source_recovery else target.content["svgAssetManifest"].get("sourcePageIndex", index))
        offered = next(page.slot_ids for page in assets[0].offered_pages if page.page_index == source_index)
        furniture_manifest = {slot: policy for slot, policy in _contract_manifest(assets[0]).items() if slot in offered}
    furniture = (master_furniture_receipt(svg, presentation.theme["svg"]["styleSnapshot"],
        index=index, n=len(slides), width=canvas.width_px, height=canvas.height_px,
        source_manifest=furniture_manifest, header_page=header_page)
        if header_page is not None else None)
    if template_page is not None:
        furniture = master_furniture_receipt(svg, frozen_snapshot, index=index, n=len(slides),
            width=canvas.width_px, height=canvas.height_px, source_manifest=source_contract,
            template_page_context=template_page)
    envelope = None
    render_source = svg
    if assets is not None:
        if current_candidate:
            from services.svg_document_mutations import materialize_rebound_svg
            source_index = (index if source_recovery else target.content["svgAssetManifest"].get("sourcePageIndex", index))
            render_source = await materialize_rebound_svg(session, presentation, svg, assets[0], assets[1], source_index,
                system_furniture=furniture)
        else:
            envelope, render_source = await rebind_svg_assets(session, presentation, recovery_asset_target(target, data) if source_recovery else target, svg, assets,
                page_index=index, operation_id=operation_id, attempt_token=attempt_token,
                expected_revision=expected_revision, system_furniture=furniture)
    from services.svg_presentation_checkpoint import _required_numeric_claims
    # No chart witness manifest: v5 chart paint is verified after publication.
    rendered = await render_svg_with_metrics(svg, width=canvas.width_px, height=canvas.height_px,
        readability_policy=readability_policy,
        materialized_svg=render_source if render_source != svg else None,
        instructions=None if source_context is not None else data.get("instruction"),
        **({"font_manifest": effective_template_font_manifest(frozen_snapshot)} if template_page is not None else {}),
        **({"required_text": _required_numeric_claims((target.content or {}).get("source", ""))} if local_edit else {}),
        **(_remake_source_render_kwargs(preservation, frozen_snapshot, template_page, native, svg, source_minimum)
           if source_context is not None else {}),
        **({"timeline_ink_probe": True} if _v7_source_profile(presentation.theme.get("svg", {}).get("styleSnapshot", {})) else {}),
        **({"system_furniture": furniture} if furniture is not None else {}),
        **physical_kwargs)
    apply_remake_offer_quality(rendered.quality, data.get("generated_asset_offer"))
    if data.get("generated_asset_offer") is not None and rendered.quality.get("passed") is not True:
        raise AuthoredPageRemakeError("svg_source_quality_failed", stage="publish_validation")
    # The page's own source (``source`` is bound only later, on the v7 path).
    _apply_v5_rendered_native_quality(rendered.quality, svg, native,
        presentation_canvas_metadata(presentation.theme), (target.content or {}).get("source", ""),
        _deck_requirements_revision(presentation), render_capture=rendered, paint_deferred=True,
        source_preservation=preservation, source_snapshot=frozen_snapshot)
    if template_page is not None:
        from services.svg_templates.generation import apply_template_body_quality
        apply_template_body_quality(rendered.quality, svg, frozen_snapshot, template_page)
        if rendered.quality.get("passed") is not True or rendered.quality.get("measurement_complete") is not True:
            raise AuthoredPageRemakeError("svg_template_preservation_unverified", stage="publish_validation")
    if header_page is not None:
        from services.generation_core.drivers.svg.render import _apply_common_header_quality
        _apply_common_header_quality(rendered.quality, svg, presentation.theme["svg"]["styleSnapshot"].get("common_header"),
                                     header_page, furniture)
        if header_page.get("applied") and (rendered.quality.get("common_header") or {}).get("passed") is not True:
            raise AuthoredPageRemakeError("svg_common_header_quality_failed", stage="publish_validation")
    if _v7_source_profile(presentation.theme.get("svg", {}).get("styleSnapshot", {})):
        source = (target.content or {}).get("source") or "\n".join(ET.fromstring(target.svg_content).itertext())
        failure = _source_candidate_quality(rendered.quality, svg, source)
        if failure:
            raise AuthoredPageRemakeError(failure, stage="publish_validation")
    if local and (rendered.quality.get("passed") is not True
            or rendered.quality.get("measurement_complete") is not True
            or rendered.quality.get("source_digest") != source_digest(svg)):
        raise AuthoredPageRemakeError("svg_source_quality_failed", stage="publish_validation")
    if not image.endswith(f"-{sha256_hex(rendered.png)}.png"):
        raise AuthoredPageRemakeError("svg_page_remake_capture_changed", stage="publish_validation")
    if source_context is not None:
        preservation = _measured_remake_source(preservation, rendered.quality, svg)
    if snapshot and not current_candidate:
        await version_service.snapshot_slides(session, presentation.id,
            [item.model_dump(mode="json") for item in slides],
            label=user_message(UserMessageKey.VERSION_LABEL_PAGE_REMAKE, page=index + 1), force=True)
    content = deepcopy(target.content or {})
    from services.generation_core.native_objects import SLIDE_CONTENT_KEY as NATIVE_OBJECTS_KEY
    receipt = dict(content.get("svgReceipt") or {})
    if preservation is not None:
        receipt['source_preservation'] = preservation
        # The old PNG/font proof cannot attest newly authored bytes.
        receipt.pop('fixedGlyphPreview', None)
        glyph_quality = rendered.quality.get('fixed_glyph_preview')
        from services.svg_templates.generation import context_frame
        if context_frame(frozen_snapshot, template_page).schema_version == 'svg-template-frame/v3':
            asset_envelope = envelope if envelope is not None else content.get('svgAssetManifest') or {}
            placement = asset_envelope.get('screenPlacement') or {}
            if (not isinstance(glyph_quality, dict) or not isinstance(placement.get('sha256'), str)
                    or asset_envelope.get('slideRevision') is None
                    or glyph_quality.get('pngDigest') != rendered.quality.get('png_digest')
                    or glyph_quality.get('canonicalSvgDigest') != rendered.quality.get('source_digest')):
                raise AuthoredPageRemakeError('svg_template_glyph_receipt_invalid', stage='publish_validation')
            receipt['fixedGlyphPreview'] = {**glyph_quality,
                'fontManifestDigest': (rendered.quality.get('trusted_font_materialization') or {}).get('manifest_digest'),
                'screenPlacementDigest': placement['sha256'], 'slideRevision': asset_envelope['slideRevision'],
                'templatePin': frozen_snapshot['svg_template'].get('template_pin'),
                'frameId': template_page['frame_id'], 'frameDigest': template_page['frame_digest'],
                'adaptationDigest': template_page['adaptation_digest']}
    if data.get("generated_asset_offer") is not None:
        receipt["assetOffer"] = deepcopy(data["generated_asset_offer"])
    if furniture is not None:
        receipt["system_furniture"] = furniture
    if not local_measurement:
        content.pop(NATIVE_OBJECTS_KEY, None)
        receipt.pop("nativeObjects", None)
        for key in ("raw_response", "raw_response_sha256", "attempts", "model_attempt_count", "provider_failures",
                    "inflight", "initial_quality", "last_valid_svg", "last_valid_quality", "terminal",
                    "repair_hint", "repair_unavailable"):
            if key != "terminal" or not local_edit:
                receipt.pop(key, None)
    from services.svg_presentation_checkpoint import _write_png
    if not local_measurement and isinstance(data.get("raw_response"), str):
        receipt["raw_response_sha256"] = sha256_hex(data["raw_response"].encode("utf-8"))
    if intent is not None:
        receipt["visual_intent"] = intent
        content["role"] = intent["page_role"]
    receipt["remake"] = {"preview_task_id": str(task.id), "source_revision": data["source_revision"],
        **({"intent_binding": intent_binding} if intent_binding is not None else {}),
        **({"mode": mode, "source_digest": source_binding, "provider_calls": 0} if local else
           {"provider_receipt": deepcopy(data.get("provider_receipt") or {})})}
    if native_objects is not None:
        content[NATIVE_OBJECTS_KEY] = native_objects
    if native_summary is not None:
        receipt["nativeObjects"] = native_summary
    if not local_measurement:
        from services.generation_core.drivers.svg.chart_paint_verification import WITNESS_SOURCE_KEY, witness_source
        from services.generation_core.drivers.svg.native_chart_evidence import paint_probe
        probe = paint_probe((presentation.theme.get("svg", {}) or {}).get("styleSnapshot"))
        witness = witness_source(native or {}, svg, revision=_deck_requirements_revision(presentation),
                                 **({"paint_probe": probe} if probe is not None else {}))
        if witness is not None:
            content[WITNESS_SOURCE_KEY] = witness
        else:
            content.pop(WITNESS_SOURCE_KEY, None)
    content["svgReceipt"] = receipt
    if envelope is not None:
        content["svgAssetManifest"] = envelope
    from services.svg_page_publication import classify_svg_page_quality, current_review_flag, set_svg_page
    # The design verdict on the old bytes is gone with them. Under a review
    # policy the deck review cannot certify the new page: it is unreviewed
    # (publication's vocabulary) until a saved review judges it.
    review_flag = current_review_flag(receipt, svg)
    if recovery_policy:
        from services.generation_core.drivers.svg.quality import _design_flag
        from services.svg_page_publication import replace_design_verdict
        review_flag = replace_design_verdict(review_flag, _design_flag(index, receipt, None, blocking=False))
    measured_quality = classify_svg_page_quality(svg_content=svg, quality=rendered.quality,
        index=index, png_path=image, receipt=receipt, review_flag=review_flag)
    fields = {}
    set_svg_page(fields, svg_content=svg, content=content, quality=measured_quality, png=rendered.png,
                 review_flag=review_flag)
    fields["content"]["svgReceipt"].update(_write_png(rendered.png))
    if recovery_policy:
        fields["content"]["svgReceipt"]["qualityRecoveryReview"] = {"status": "unreviewed",
            "source_revision": presentation.revision, "prior_source_digest": source_digest(target.svg_content),
            "candidate_source_digest": source_digest(svg), "global_review_required": True}
    properties = {**(target.properties or {}), "image": image}
    statement = update(SlideModel).where(
        SlideModel.id == target.id, SlideModel.presentation == presentation.id,
        SlideModel.owner_id == presentation.owner_id, SlideModel.svg_content == target.svg_content,
        _json_cas_predicate(session, SlideModel.content, target.content),
        _json_cas_predicate(session, SlideModel.properties, target.properties),
    )
    if current_candidate:
        from models.sql.presentation import PresentationModel
        statement = statement.where(SlideModel.presentation.in_(select(PresentationModel.id).where(
            PresentationModel.id == presentation.id, PresentationModel.owner_id == presentation.owner_id,
            PresentationModel.revision == expected_revision)))
    changed = await session.execute(statement.values(**fields, properties=properties)
                                    .execution_options(synchronize_session=False))
    if changed.rowcount != 1:
        raise AuthoredPageRemakeError("svg_page_remake_source_changed", stage="publish")
    await session.refresh(target)
    theme = dict(presentation.theme)
    svg_meta = dict(theme["svg"])
    from types import SimpleNamespace
    from services.svg_page_publication import svg_deck_quality_fields
    published = SimpleNamespace(id=getattr(target, "id", None), svg_content=svg, content=fields["content"])
    svg_meta.update(svg_deck_quality_fields([published if position == index else slide
                                             for position, slide in enumerate(slides)], svg_meta))
    quality_status = svg_meta["qualityStatus"]
    theme["svg"] = svg_meta
    presentation.theme = theme
    if source_context is not None and not current_candidate:
        from services.source_content.manifest_store import mark_coverage_receipts_stale_sync
        await session.run_sync(lambda sync: mark_coverage_receipts_stale_sync(sync,
            owner_id=presentation.owner_id, presentation_id=presentation.id,
            prior_revision=presentation.revision, new_revision=presentation.revision + 1))
    task.data = {**data, "phase": "published", "publish": {"status": "published", "rollback_available": True}}
    session.add_all([presentation, task])
    return {"status": "published", "slide_index": index, "preview_task_id": str(task.id),
            "source_format": "svg", "quality_status": quality_status}
