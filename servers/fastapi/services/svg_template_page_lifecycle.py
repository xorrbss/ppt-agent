"""Prepare measured template pages without changing ORM state or committing."""
from copy import deepcopy
import xml.etree.ElementTree as ET

from services.authored_canvas import presentation_canvas_contract, presentation_canvas_metadata
from services.document_canvas import DocumentCanvasMetadata, parse_canvas_metadata
from services.slide_image_sets import _save_slide_pngs
from services.svg_master_furniture import master_furniture_receipt
from services.svg_page_publication import classify_svg_page_quality, reposition_flags, set_svg_page
from services.svg_renderer import render_svg_with_metrics
from services.svg_lifecycle_timing import (
    lifecycle_page_timing, mark_lifecycle_page_reused, observe_lifecycle_stage,
)
from services.svg_templates.chapters import chapter_from_context
from services.svg_templates.generation import (
    apply_template_body_quality, compose_template_page, template_page_context,
    validate_template_publication_page,
)
from services.svg_templates.selection_material import ensure_snapshot_material, template_package
from services.svg_templates.glyph_fallback import effective_template_font_manifest
from utils.hashing import canonical_json_digest


def saved_template_page_chapter(presentation, slide, context):
    chapter = chapter_from_context(context)
    if chapter is not None:
        return chapter
    # A breadcrumb-only frame has no chapter_number/chapter_title slots. Its
    # immutable old context is reproduced from the exact saved outline page,
    # never by splitting a displayed breadcrumb or using a nearby page.
    stored = getattr(presentation, "outlines", None)
    pages = stored.get("slides") if isinstance(stored, dict) else None
    index = (context or {}).get("page_index")
    if (isinstance(pages, list) and type(index) is int and 0 <= index < len(pages)
            and len(pages) == context.get("page_count") and isinstance(pages[index], dict)
            and pages[index].get("content") == (slide.content or {}).get("source")):
        chapter = pages[index].get("chapter")
        if chapter is not None and not isinstance(chapter, dict):
            raise ValueError("svg_template_page_outline_mismatch")
        return deepcopy(chapter)
    return None


def _body_structure(svg):
    root = ET.fromstring(svg)
    bodies = [node for node in root if node.get("id") == "svg-system-template-body"]
    if len(bodies) != 1:
        raise ValueError("svg_template_composed_body_invalid")
    def structure(node):
        return (node.tag, sorted(node.attrib.items()), node.text or "",
                node.tail or "", tuple(structure(child) for child in node))
    return tuple(structure(child) for child in bodies[0])


def rebind_preserved_native_body(content, before_svg, after_svg, *, width, height):
    """Transfer only native authority whose complete body is unchanged.

    This uses stored native wire contracts, existing retained-axis validation
    and the existing bound chart witness record. No declarations/data are
    guessed from text or from a template's source body.
    """
    if _body_structure(before_svg) != _body_structure(after_svg):
        raise ValueError("svg_template_page_body_changed")
    from services.generation_core.native_objects import NativeObjects, SLIDE_CONTENT_KEY
    from services.generation_core.drivers.svg.native_declarations import native_binding_digest
    from services.generation_core.drivers.svg.export_scene import _retained_value_axis_title_proven
    from services.generation_core.drivers.svg.chart_paint_verification import WITNESS_SOURCE_KEY
    from services.generation_core.drivers.svg.export_projection import converter_payload

    updated = deepcopy(content)
    raw = updated.get(SLIDE_CONTENT_KEY)
    before, after = ET.fromstring(before_svg), ET.fromstring(after_svg)
    previous_digest, current_digest = native_binding_digest(before_svg), native_binding_digest(after_svg)
    if raw is not None:
        sidecar = NativeObjects.from_wire(raw)
        entry_ids = frozenset(item.id for item in sidecar.objects)
        elements = {node.get("id"): node for node in after.iter() if node.get("id")}
        for item in sidecar.objects:
            group = elements.get(item.id)
            if (group is None or group.tag != "{http://www.w3.org/2000/svg}g"
                    or not item.anchor.within(width, height)
                    or not _retained_value_axis_title_proven(before, item, entry_ids, previous_digest)):
                raise ValueError("svg_template_page_native_binding_invalid")
            converter_payload(item)
        rebound = deepcopy(raw)
        for item in rebound["objects"]:
            retained = item["payload"].get("retainedAxisTitle")
            if retained is not None:
                retained["svgDigest"] = current_digest
        rebound_sidecar = NativeObjects.from_wire(rebound)
        if any(not _retained_value_axis_title_proven(after, item, entry_ids, current_digest)
               for item in rebound_sidecar.objects):
            raise ValueError("svg_template_page_native_binding_invalid")
        updated[SLIDE_CONTENT_KEY] = rebound
    witness = updated.get(WITNESS_SOURCE_KEY)
    if witness is not None:
        declarations = witness.get("declarations") if isinstance(witness, dict) else None
        if not isinstance(declarations, dict) or declarations.get("svgDigest") != previous_digest:
            raise ValueError("svg_template_page_native_binding_invalid")
        witness["declarations"]["svgDigest"] = current_digest
    return updated


def apply_prepared_template_page(slide, prepared):
    for key in ("svg_content", "content", "properties", "index"):
        setattr(slide, key, deepcopy(prepared[key]))


async def _measure(session, presentation, slide, snapshot, context, body, *, index,
                   assets=None, operation_id=None, attempt_token=None, expected_revision=None, chapter=None):
    from services.svg_document_mutations import rebind_svg_assets
    from services.svg_asset_resolver import _contract_manifest

    canvas = presentation_canvas_contract(presentation.theme)
    physical = parse_canvas_metadata(presentation_canvas_metadata(presentation.theme))
    manifest = None
    if assets is not None:
        source_index = slide.content["svgAssetManifest"].get("sourcePageIndex", slide.index)
        offered = next(page.slot_ids for page in assets[0].offered_pages if page.page_index == source_index)
        manifest = {slot: policy for slot, policy in _contract_manifest(assets[0]).items() if slot in offered}
    final = compose_template_page(snapshot, body, context, source_manifest=manifest)
    furniture = master_furniture_receipt(final, snapshot, index=index, n=context["page_count"],
        width=canvas.width_px, height=canvas.height_px, template_page_context=context, source_manifest=manifest)
    content = deepcopy(slide.content or {})
    if slide.svg_content:
        content = rebind_preserved_native_body(content, slide.svg_content, final,
            width=canvas.width_px, height=canvas.height_px)
    receipt = deepcopy(reposition_flags(content.get("svgReceipt") or {}, index))
    from services.svg_templates.generation import context_frame
    frame = context_frame(snapshot, context)
    glyph_authority = None
    if frame.schema_version == "svg-template-frame/v3":
        from services.svg_templates.frame_glyphs import validate_frame_glyph_authority
        glyph_authority = validate_frame_glyph_authority(frame).model_dump(mode="json")
        if assets is None:
            # New empty pages still need a real, fenced empty placement proof;
            # an image-free SVG is never a reason to invent a placement digest.
            from services.svg_asset_manifest import SourceManifest, PlacementManifest
            from services.svg_contract import source_digest
            from types import SimpleNamespace
            if expected_revision is None:
                raise ValueError("svg_asset_mutation_fence_required")
            source = SourceManifest.seal(dict(presentationId=presentation.id,
                sourceRevision=expected_revision + 1, slots=[], offeredPages=[dict(pageIndex=index, slotIds=[])]))
            placement = PlacementManifest.seal(dict(canonicalSvgDigest=source_digest(final),
                sourceManifestDigest=source.digest, slideRevision=expected_revision + 1,
                purpose="screen", placements=[], rendererVersion="svg-browser/v1"))
            assets = source, placement, None
            slide = SimpleNamespace(svg_content=slide.svg_content, properties=slide.properties,
                index=index, content={**deepcopy(slide.content or {}),
                    "svgAssetManifest": {"sourcePageIndex": index}})
    materialized = None
    if assets is not None:
        content["svgAssetManifest"], materialized = await rebind_svg_assets(
            session, presentation, slide, final, assets, page_index=index,
            operation_id=operation_id, attempt_token=attempt_token, expected_revision=expected_revision,
            system_furniture=furniture)
    from services.generation_core.drivers.svg.chart_paint_verification import (
        EVIDENCE_KEY, gated_chart_ids, seal_paint_evidence, verification_manifest,
    )
    from services.generation_core.native_objects import slide_native_objects
    from services.generation_core.drivers.svg.native_requirements import requirements_revision
    chart_manifest = verification_manifest(content, final)
    if gated_chart_ids(content, slide_native_objects(content), revision=requirements_revision(snapshot), svg=final) and chart_manifest is None:
        raise ValueError("svg_template_page_native_witness_required")
    with observe_lifecycle_stage("renderValidationWallMillis"):
        capture = await render_svg_with_metrics(final, width=canvas.width_px, height=canvas.height_px,
            font_manifest=effective_template_font_manifest(snapshot),
            materialized_svg=materialized, system_furniture=furniture,
            readability_policy=receipt.get("readability_policy"), instructions=presentation.instructions,
            **({"physical_canvas": physical} if isinstance(physical, DocumentCanvasMetadata) else {}),
            **({"chart_witness_manifest": chart_manifest} if chart_manifest is not None else {}),
            **({"fixed_glyph_preview": glyph_authority} if glyph_authority is not None else {}))
    apply_template_body_quality(capture.quality, final, snapshot, context)
    if capture.quality.get("passed") is not True or capture.quality.get("measurement_complete") is not True:
        raise ValueError("svg_template_preservation_unverified")
    image = _save_slide_pngs(presentation.id, [capture.png], "svg-template-numbering")[0]
    receipt.update(svg_template_page=context, system_furniture=furniture)
    receipt.pop("fixedGlyphPreview", None)
    glyph_quality = capture.quality.get("fixed_glyph_preview")
    if glyph_authority is not None:
        envelope = content.get("svgAssetManifest") or {}
        placement = envelope.get("screenPlacement") or {}
        if (not isinstance(glyph_quality, dict) or not isinstance(placement.get("sha256"), str)
                or envelope.get("slideRevision") is None
                or glyph_quality.get("pngDigest") != capture.quality.get("png_digest")
                or glyph_quality.get("canonicalSvgDigest") != capture.quality.get("source_digest")):
            raise ValueError("svg_template_glyph_receipt_invalid")
        receipt["fixedGlyphPreview"] = {**glyph_quality,
            "fontManifestDigest": (capture.quality.get("trusted_font_materialization") or {}).get("manifest_digest"),
            "screenPlacementDigest": placement["sha256"], "slideRevision": envelope["slideRevision"],
            "templatePin": snapshot["svg_template"].get("template_pin"),
            "frameId": context["frame_id"], "frameDigest": context["frame_digest"],
            "adaptationDigest": context["adaptation_digest"]}
    elif glyph_quality is not None:
        raise ValueError("svg_template_glyph_version_mismatch")
    content["svgReceipt"] = receipt
    quality = classify_svg_page_quality(svg_content=final, quality=capture.quality,
        index=index, png_path=image, receipt=receipt)
    prepared = {"index": index, "properties": {**(slide.properties or {}), "image": image}}
    prepared["properties"].pop(EVIDENCE_KEY, None)
    if chart_manifest is not None:
        from services.generation_core.drivers.svg.chart_content_paint import validate_chart_content_paint
        paint = validate_chart_content_paint(chart_manifest, capture.quality, capture=capture)
        if paint.get("passed") is not True:
            raise ValueError("svg_template_page_native_paint_unverified")
        prepared["properties"][EVIDENCE_KEY] = seal_paint_evidence(final, chart_manifest, content, paint)
    if content.get("nativeObjects") is not None:
        capture.quality["native_body_preservation"] = {
            "schema_version": "svg-template-native-body-preservation/v1",
            "body_digest": canonical_json_digest(_body_structure(final)),
            "native_objects_digest": canonical_json_digest(content["nativeObjects"]),
            "source_svg_digest": canonical_json_digest({"svg": slide.svg_content}),
            "svg_digest": canonical_json_digest({"svg": final}), "body_exact": True,
        }
        quality = classify_svg_page_quality(svg_content=final, quality=capture.quality,
            index=index, png_path=image, receipt=receipt)
    set_svg_page(prepared, svg_content=final, content=content, quality=quality, png=capture.png)
    # Publication of native fixed text consumes the saved PNG receipt as well.
    from services.svg_presentation_checkpoint import _write_png
    prepared["content"]["svgReceipt"].update(_write_png(capture.png))
    validate_template_publication_page(snapshot,
        {**prepared["content"]["svgReceipt"], "svg_content": final,
         **({"svgAssetManifest": prepared["content"]["svgAssetManifest"]} if assets is not None else {})},
        index=index, count=context["page_count"], content=content["source"],
        chapter=chapter if chapter is not None else chapter_from_context(context))
    return prepared


def validate_saved_template_page(snapshot, slide, *, index, count, chapter, role=None):
    """Prove the saved page against its source position, before any target rebind."""
    content = slide.content or {}
    receipt = content.get("svgReceipt") or {}
    old = receipt.get("svg_template_page")
    source = content.get("source")
    if (not isinstance(old, dict) or not isinstance(source, str) or not slide.is_svg()
            or not slide.svg_content or type(old.get("page_index")) is not int
            or type(old.get("page_count")) is not int
            or old["page_index"] != index or old["page_count"] != count):
        raise ValueError("svg_template_page_change_requires_new_generation")
    payload = {**receipt, "svg_content": slide.svg_content,
        **({"svgAssetManifest": content["svgAssetManifest"]} if "svgAssetManifest" in content else {})}
    validate_template_publication_page(snapshot, payload, index=index, count=count,
                                       content=source, chapter=chapter, role=role)
    compose_template_page(snapshot, slide.svg_content, old, allow_existing=True,
        source_manifest={node.get("href"): {"required": True} for node in ET.fromstring(slide.svg_content).iter()
            if node.tag.rsplit("}", 1)[-1] == "image" and node.get("href", "").startswith("source-slot-")} or None)
    return payload


@lifecycle_page_timing
async def prepare_template_page_rebind(session, presentation, slide, snapshot, *, index, count,
                                       context=None, old_snapshot=None, operation_id=None,
                                       attempt_token=None, expected_revision=None):
    """Validate the saved authority, preserve body geometry, measure target header.

    No ORM fields are changed. Asset derivatives require the existing operation
    fence; callers publish every prepared field in their own CAS transaction.
    """
    source_snapshot = old_snapshot if old_snapshot is not None else snapshot
    await ensure_snapshot_material(session, source_snapshot)
    content = deepcopy(slide.content or {})
    receipt = content.get("svgReceipt") or {}
    old = receipt.get("svg_template_page")
    source = content.get("source")
    if not isinstance(old, dict):
        raise ValueError("svg_template_page_change_requires_new_generation")
    chapter = saved_template_page_chapter(presentation, slide, old)
    # Only a structural edit supplies separate source and destination snapshots.
    # A publication refresh must already have a page bound to this position.
    source_index = old.get("page_index") if old_snapshot is not None else index
    source_count = old.get("page_count") if old_snapshot is not None else count
    payload = validate_saved_template_page(source_snapshot, slide, index=source_index,
                                           count=source_count, chapter=chapter)
    await ensure_snapshot_material(session, snapshot)
    new = context if context is not None else template_page_context(snapshot, index, count, source,
        role=old.get("role"), chapter=chapter, saved_context=old)
    if new == old:
        try:
            validate_template_publication_page(snapshot, payload,
                index=index, count=count, content=source, chapter=chapter)
        except ValueError:
            # A target version may have the same frame/context and a distinct
            # pin; its new furniture still needs composition and measurement.
            pass
        else:
            content["svgReceipt"] = deepcopy(reposition_flags(receipt, index))
            mark_lifecycle_page_reused()
            return dict(index=index, svg_content=slide.svg_content, content=content,
                        properties=deepcopy(slide.properties or {}))
    from services.svg_document_mutations import read_svg_slide_assets
    assets = await read_svg_slide_assets(session, presentation, slide)
    root = ET.fromstring(slide.svg_content)
    bodies = [node for node in root if node.get("id") == "svg-system-template-body"]
    if len(bodies) != 1:
        raise ValueError("svg_template_composed_body_invalid")
    stripped = ET.Element(root.tag, dict(root.attrib))
    stripped.extend(deepcopy(list(bodies[0])))
    return await _measure(session, presentation, slide, snapshot, new,
        ET.tostring(stripped, encoding="unicode"), index=index, assets=assets,
        operation_id=operation_id, attempt_token=attempt_token, expected_revision=expected_revision,
        chapter=chapter)


@lifecycle_page_timing
async def prepare_blank_template_page(session, presentation, slide, snapshot, *, index, count, context,
                                      operation_id=None, attempt_token=None, expected_revision=None, chapter=None):
    """A blank page is measured as an empty canvas, with a real body background."""
    await ensure_snapshot_material(session, snapshot)
    canvas = presentation_canvas_contract(presentation.theme)
    root = ET.Element("{http://www.w3.org/2000/svg}svg", width=str(canvas.width_px),
        height=str(canvas.height_px), viewBox=f"0 0 {canvas.width_px} {canvas.height_px}")
    region = context["body_region"]
    ET.SubElement(root, "{http://www.w3.org/2000/svg}rect", {
        **{key: str(region[key]) for key in ("x", "y", "width", "height")},
        "fill": context.get("body_background", {}).get("mean_color", "#FFFFFF")})
    # The static SVG contract requires visible body text. This is a real,
    # editable placeholder also recorded in the new source, never a hidden
    # sentinel or fabricated successful generation measurement.
    face = next((face for face in context["font_faces"] if face["weight"] == 400), context["font_faces"][0])
    from utils.color_contrast import readable_ink
    ET.SubElement(root, "{http://www.w3.org/2000/svg}text", {
        "x": str(region["x"] + 24), "y": str(region["y"] + 48),
        "font-family": face["family"], "font-weight": str(face["weight"]), "font-size": "24",
        "fill": readable_ink(context.get("body_background", {}).get("mean_color", "#FFFFFF"), "#475569"),
    }).text = "내용을 입력하세요."
    return await _measure(session, presentation, slide, snapshot, context,
        ET.tostring(root, encoding="unicode"), index=index, operation_id=operation_id,
        attempt_token=attempt_token, expected_revision=expected_revision, chapter=chapter)
