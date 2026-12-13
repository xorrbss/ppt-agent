"""Measured SVG body edits, buffered until the chat operation publishes.

The chat completion supplies a candidate; this module never calls a provider.
The immutable baseline and proposed source have separate authorities throughout.
"""
from __future__ import annotations

from copy import deepcopy
from collections import Counter
from dataclasses import dataclass
import re
import xml.etree.ElementTree as ET

from sqlalchemy import select

from models.sql.presentation import PresentationModel
from models.sql.slide import SlideModel
from models.sql.workspace import WorkspaceOperation
from services.page_remake_core import _canonical_digest, authored_page_source_digest
from services.svg_contract import source_digest

_PENDING = "svg_chat_body_edits"
_CONFLICTS = "svg_chat_body_edit_conflicts"
_QUALITY_REASONS = frozenset({
    "font_unresolved", "measurement_incomplete", "required_text_missing", "small_body_text",
    "text_clipped", "text_hidden", "text_off_canvas", "text_overlap", "source_classification_unproven",
    "svg_template_body_measurement_missing", "svg_template_body_stroke_unmeasured",
    "svg_template_body_outside_allowed_region", "svg_template_body_intersects_reserved_region",
    "svg_source_paint_occluded", "svg_source_paint_unproven", "timeline_caption_bar_ink_overlap",
})
_QUALITY_CODES = frozenset({"svg_source_quality_failed", "svg_source_paint_occluded",
    "svg_source_paint_unproven", "svg_source_classification_missing",
    "svg_timeline_caption_ink_failed", "svg_body_edit_quality_failed"})


class SvgBodyEditValidationError(ValueError):
    """Closed measured feedback for the existing chat round; never raw diagnostics."""

    def __init__(self, code, quality, *, stage):
        self.code = code if code in _QUALITY_CODES else "svg_body_edit_quality_failed"
        reasons = Counter()
        failures = quality.get("failures") if isinstance(quality, dict) else None
        for failure in failures if isinstance(failures, list) else []:
            kind = failure.get("kind") if isinstance(failure, dict) else None
            kind = kind if isinstance(kind, str) and kind in _QUALITY_REASONS else "other_quality_failure"
            count = failure.get("count", 1) if isinstance(failure, dict) else 1
            reasons[kind] += min(count, 999) if type(count) is int and count > 0 else 1
        if not reasons:
            reasons["other_quality_failure"] = 1
        self.feedback = {
            "stage": "source_quality" if stage == "source_quality" else "measured_quality",
            "reason_counts": {key: min(value, 999) for key, value in sorted(reasons.items())},
            "repair_hint": (
                "Use the current visible body wording as the editing baseline. Preserve all facts not explicitly "
                "changed by the user. Make proposedSource describe the updated displayed wording and render every "
                "required item. Fix the reported visibility, font, overlap and body-region failures by moving or "
                "wrapping content; do not delete, hide or shrink required text to bypass validation. Keep the frozen header."
            ),
        }
        super().__init__(self.code)


@dataclass(frozen=True)
class PreparedSvgBodyEdit:
    operation_id: object
    presentation_id: object
    index: int
    revision: int
    attempt_token: str
    fencing_token: int
    baseline_digest: str
    deck_digest: str
    proposed_source: str
    svg: str
    content: dict
    quality: dict
    png: bytes
    provenance: dict
    digest: str


def _deck_digest(presentation):
    return _canonical_digest({"theme": presentation.theme, "outlines": presentation.outlines,
                              "instructions": presentation.instructions})


def _prepared_digest(values):
    from utils.hashing import sha256_hex
    return _canonical_digest({**values, "png": sha256_hex(values["png"])})


async def _operation(session, operation_id, presentation_id, expected_revision, *, lock=False):
    from services.workspace_operation_principal import PRINCIPAL_TENANT_PAYLOAD_KEY
    from utils.owner_context import get_current_owner_id, get_current_tenant_id
    owner, tenant = get_current_owner_id(), get_current_tenant_id()
    statement = select(WorkspaceOperation).where(WorkspaceOperation.id == operation_id)
    if lock:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    operation = await session.scalar(statement)
    if (owner is None or not tenant or operation is None or operation.owner_id != owner
            or operation.presentation_id != presentation_id or operation.state != "running"
            or operation.expected_revision != expected_revision or not operation.attempt_token
            or operation.fencing_token < 1
            or operation.request_payload.get(PRINCIPAL_TENANT_PAYLOAD_KEY) != tenant):
        raise ValueError("svg_body_edit_operation_fence_invalid")
    return operation


def _check_edit_target(operation, target, index):
    if target.index != index or target.presentation != operation.presentation_id:
        raise ValueError("svg_body_edit_target_mismatch")
    context = operation.request_payload.get("context") or {}
    if not isinstance(context, dict):
        raise ValueError("svg_body_edit_outside_operation_scope")
    indices = context.get("slide_indices")
    if indices is not None and (not isinstance(indices, list) or
            any(type(value) is not int for value in indices) or index not in indices):
        raise ValueError("svg_body_edit_outside_operation_scope")
    if operation.kind != "slide.edit":
        if operation.kind == "presentation.edit" and indices is None and context.get("scope") != "all":
            raise ValueError("svg_body_edit_outside_operation_scope")
        return
    if indices != [index]:
        raise ValueError("svg_body_edit_outside_operation_scope")
    if "svg_direct_edit" in context:
        # The direct editor supplies its own baseline and checkpoint.
        direct = context["svg_direct_edit"]
        if (not isinstance(direct, dict) or direct.get("slide_id") != str(target.id)
                or type(direct.get("index")) is not int or direct["index"] != index):
            raise ValueError("svg_body_edit_target_mismatch")
        return
    if context.get("scope") != "current" or context.get("slide_id") != str(target.id):
        raise ValueError("svg_body_edit_target_mismatch")
    for key in ("current_slide", "slide_index"):
        if key in context and (type(context[key]) is not int or context[key] != index):
            raise ValueError("svg_body_edit_target_mismatch")
    if context.get("current_slide_id", str(target.id)) != str(target.id):
        raise ValueError("svg_body_edit_target_mismatch")
    if "currentSlide" in context:
        current = context["currentSlide"]
        if (not isinstance(current, dict) or current.get("slideId") != str(target.id)
                or type(current.get("index")) is not int or current["index"] != index):
            raise ValueError("svg_body_edit_target_mismatch")


async def validate_edit_retry_target(session, operation, presentation):
    """Recheck the stored selection under the workspace admission lock."""
    payload = operation.request_payload
    context = payload.get("context", {})
    if not isinstance(context, dict):
        raise ValueError("svg_body_edit_target_mismatch")
    # Older chat turns without a selection cannot write a page via _check_edit_target.
    selectors = {"slide_indices", "slide_id", "slide_index", "current_slide",
                 "current_slide_id", "currentSlide", "svg_direct_edit"}
    if selectors.isdisjoint(context):
        if operation.kind == "presentation.edit" and context.get("scope") in (None, "all"):
            return
        if "command" not in payload and "scope" not in context:
            return
        raise ValueError("svg_body_edit_target_mismatch")

    indices = context.get("slide_indices")
    if (not isinstance(indices, list) or not indices
            or any(type(i) is not int or i < 0 for i in indices)
            or len(set(indices)) != len(indices)):
        raise ValueError("svg_body_edit_target_mismatch")
    if operation.kind == "presentation.edit" and (
            context.get("scope") not in (None, "subset")
            or not (selectors - {"slide_indices"}).isdisjoint(context)):
        raise ValueError("svg_body_edit_target_mismatch")

    slides = list(await session.scalars(select(SlideModel).where(
        SlideModel.presentation == presentation.id, SlideModel.index.in_(indices),
    ).execution_options(populate_existing=True)))
    if len(slides) != len(indices) or {slide.index for slide in slides} != set(indices):
        raise ValueError("svg_body_edit_target_mismatch")
    for slide in slides:
        if slide.owner_id != presentation.owner_id:
            raise ValueError("svg_body_edit_target_mismatch")
        _check_edit_target(operation, slide, slide.index)
    if "svg_direct_edit" in context:
        from services.svg_direct_edit import SvgDirectEdit, check_baseline
        edit = SvgDirectEdit.model_validate(context["svg_direct_edit"])
        if (set(context) != {"slide_indices", "svg_direct_edit"} or payload.get("asset_ids")
                or payload.get("expected_revision") != edit.expected_revision):
            raise ValueError("svg_body_edit_target_mismatch")
        check_baseline(edit, slides[0], presentation)


async def _load(session, *, presentation_id, index, operation_id, expected_revision):
    from services.svg_document_constraints import require_local_svg_edit
    from services.svg_page_remake import _template_context
    from services.svg_templates.selection_material import ensure_snapshot_material
    from utils.owner_context import get_current_owner_id
    if type(index) is not int or index < 0:
        raise ValueError("svg_body_edit_index_invalid")
    operation = await _operation(session, operation_id, presentation_id, expected_revision)
    presentation = await session.get(PresentationModel, presentation_id)
    slides = list(await session.scalars(select(SlideModel).where(
        SlideModel.presentation == presentation_id).order_by(SlideModel.index)))
    if (presentation is None or presentation.owner_id != get_current_owner_id()
            or presentation.revision != expected_revision or not presentation.is_svg()
            or index >= len(slides)):
        raise ValueError("svg_body_edit_source_changed")
    from services.compatibility_migration.runtime import require_svg_mutation_evidence
    await require_svg_mutation_evidence(session, presentation, owner_id=get_current_owner_id())
    target = slides[index]
    _check_edit_target(operation, target, index)
    if (target.index != index or target.owner_id != presentation.owner_id
            or not target.is_svg() or not target.svg_content):
        raise ValueError("svg_body_edit_source_changed")
    require_local_svg_edit(presentation, target)
    content = target.content or {}
    from services.svg_document_mutations import read_svg_slide_assets
    assets = await read_svg_slide_assets(session, presentation, target)
    snapshot = (presentation.theme.get("svg") or {}).get("styleSnapshot")
    if not isinstance(snapshot, dict):
        raise ValueError("svg_style_snapshot_required")
    if snapshot.get("common_header") is not None:
        # These separately versioned title bindings need their own source rebind.
        raise ValueError("svg_body_edit_common_header_strategy_unsupported")
    await ensure_snapshot_material(session, snapshot)
    _snapshot, context = _template_context(presentation, slides, index)
    pages = (presentation.outlines or {}).get("slides")
    if (not isinstance(pages, list) or len(pages) != len(slides)
            or not isinstance(pages[index], dict)
            or pages[index].get("content") != content.get("source")):
        raise ValueError("svg_body_edit_outline_source_mismatch")
    if not isinstance(content.get("source"), str):
        raise ValueError("svg_body_edit_source_invalid")
    if context is not None:
        _verified_template_body(snapshot, context, target, index=index, count=len(slides),
                                source_manifest=_asset_contract(assets, target))
    return operation, presentation, slides, target, snapshot, context, assets


def _asset_contract(assets, target):
    """Project only this page's verified slot policies, never artifact references."""
    from services.svg_asset_resolver import _contract_manifest
    if assets is None or not assets[0].slots:
        return None
    source_index = target.content["svgAssetManifest"].get("sourcePageIndex", target.index)
    offered = next((page.slot_ids for page in assets[0].offered_pages
                    if page.page_index == source_index), None)
    if offered is None:
        raise ValueError("svg_body_edit_asset_page_invalid")
    return {slot: policy for slot, policy in _contract_manifest(assets[0]).items() if slot in offered}


def _verified_template_body(snapshot, context, target, *, index, count, source_manifest=None):
    """Verify the saved authority before exposing only its editable body."""
    from services.svg_templates.chapters import chapter_from_context
    from services.svg_templates.generation import compose_template_page, validate_template_publication_page
    from services.svg_templates.frame_composition import strip_template_furniture
    content = target.content or {}
    payload = {**deepcopy(content.get("svgReceipt") or {}), "svg_content": target.svg_content}
    if content.get("svgAssetManifest") is not None:
        payload["svgAssetManifest"] = content["svgAssetManifest"]
    validate_template_publication_page(snapshot, payload, index=index, count=count,
        content=content["source"], chapter=chapter_from_context(context))
    root = ET.fromstring(target.svg_content)
    if sum(node.get("id") == "svg-system-template-body" for node in root) != 1:
        raise ValueError("svg_template_composed_body_invalid")
    compose_template_page(snapshot, target.svg_content, context, allow_existing=True,
                          source_manifest=source_manifest)
    return strip_template_furniture(target.svg_content)


async def read_svg_body_edit(session, *, presentation_id, index, operation_id, expected_revision):
    _op, _deck, _slides, target, _snapshot, context, assets = await _load(
        session, presentation_id=presentation_id, index=index, operation_id=operation_id,
        expected_revision=expected_revision)
    from services.svg_templates.frame_composition import strip_template_furniture
    placed_slots = {item.slot_id for item in assets[1].placements} if assets else set()
    return {"index": index, "slide_id": str(target.id),
            "source_digest": authored_page_source_digest(target),
            "source": target.content["source"],
            "svg_content": strip_template_furniture(target.svg_content) if context else target.svg_content,
            "svg_scope": "template_body" if context else "page",
            "image_assets": {slot: policy for slot, policy in (_asset_contract(assets, target) or {}).items()
                             if slot in placed_slots},
            **_visible_body_wording(target),
            "template_context": ({key: deepcopy(context[key]) for key in (
                "schema_version", "frame_id", "frame_digest", "adaptation_id", "adaptation_digest",
                "dynamic_values", "dynamic_fields", "body_region", "forbidden_regions",
                "font_families", "font_faces", "digest") if key in context} if context else None)}


def _visible_body_wording(target):
    """Read current, measured owned text; SVG/outline text alone proves no visibility."""
    from services.svg_presentation_checkpoint import quality_browser_metrics
    unavailable = {"visible_body_text": None, "visible_body_status": "measurement_unavailable"}
    quality = ((target.content or {}).get("svgReceipt") or {}).get("quality") or {}
    if (quality.get("passed") is not True or quality.get("measurement_complete") is not True
            or quality.get("source_digest") != source_digest(target.svg_content)):
        return unavailable
    try:
        metrics = quality_browser_metrics(quality)
    except (ValueError, OSError):
        return unavailable
    if (not isinstance(metrics, dict) or metrics.get("probe_error") or metrics.get("fonts_ready") is not True
            or not isinstance(quality.get("wrapper_digest"), str)
            or metrics.get("source_digest") != quality["wrapper_digest"]):
        return unavailable
    root = ET.fromstring(target.svg_content)
    body = next((node for node in root if node.get("id") == "svg-system-template-body"), root)
    body_nodes = set(body.iter())
    allowed = {f"svg-{index}" for index, node in enumerate(root.iter()) if node in body_nodes
               and not node.get("id", "").startswith("svg-system-")}
    elements = metrics.get("elements") or []
    measured = {item.get("qid"): item for item in elements if isinstance(item, dict)
        and item.get("qid") in allowed and item.get("has_owned_text") is True
        and item.get("css_visible") is True and item.get("effective_opacity", 0) >= .9
        and item.get("font_loaded") is True and not item.get("glyph_clipped")}
    ordered = metrics.get("ordered_owned_text")
    if isinstance(ordered, list):
        wording = [item["text"] for item in ordered if isinstance(item, dict)
                   and item.get("qid") in measured and isinstance(item.get("text"), str)]
    else:
        wording = [item["owned_text"] for item in measured.values() if isinstance(item.get("owned_text"), str)]
    text = "\n".join(value for value in wording if value.strip())
    if not text or len(text) > 32768:
        return unavailable
    return {"visible_body_text": text, "visible_body_status": "measured_current_svg"}


def _proposed_context(snapshot, old, proposed_source, index, count):
    from services.svg_templates.chapters import chapter_from_context
    from services.svg_templates.generation import template_page_context
    if old is None:
        return None
    new = template_page_context(snapshot, index, count, proposed_source,
        chapter=chapter_from_context(old), saved_context=old)
    def frozen(value):
        value = deepcopy(value)
        for key in ("digest", "content_digest"):
            value.pop(key, None)
        # Only the central, versioned requirement binder may update this value.
        value["dynamic_values"].pop("requirement_id", None)
        return value
    if frozen(old) != frozen(new):
        raise ValueError("svg_body_edit_frozen_header_changed")
    return new


def _source_literals(source, *, bound_title=None):
    """Literal reader wording from the existing source-evidence boundary."""
    from services.generation_core.drivers.svg.visual_intent import source_content_evidence
    evidence = source_content_evidence(source)
    if evidence["basis"] == "unclassified_json":
        raise ValueError("svg_body_edit_source_format_unsupported")
    result = []
    for block in evidence["blocks"]:
        line = block["text"].strip()
        if bound_title is not None and re.sub(r"^#{1,6}\s+", "", line) == bound_title:
            # The canonical header proof, including its fit policy, owns this title.
            continue
        from services.svg_templates.header_fields import explicit_requirement_ids
        identifiers = explicit_requirement_ids(line)
        if identifiers:
            result.extend(identifiers)
            continue
        if re.fullmatch(r"<!--\s*sourcePage:.*?-->", line):
            continue
        if re.fullmatch(r"[|\s:\-]+", line):
            continue
        # A numbered heading may paint its ordinal separately without the Markdown delimiter.
        numbered_heading = re.fullmatch(r"#{1,6}\s+(\d+)[.)]\s+(.+)", line)
        if numbered_heading:
            result.append(numbered_heading[1])
            line = numbered_heading[2]
        else:
            line = re.sub(r"^\s*(?:#{1,6}\s+|[-*+]\s+|\d+[.)]\s+|>\s*)", "", line)
        line = re.sub(r"!?\[([^\]]+)\]\([^)]*\)", r"\1", line)
        line = re.sub(r"[*`_~]", "", line)
        result.extend(cell.strip() for cell in line.split("|") if cell.strip())
    if not result:
        raise ValueError("svg_body_edit_source_empty")
    return list(dict.fromkeys(result))


async def prepare_svg_body_edit(session, *, presentation_id, index, operation_id,
                                expected_revision, expected_source_digest,
                                proposed_source, candidate_svg):
    from services import svg_page_remake as remake
    from services.authored_canvas import presentation_canvas_contract, presentation_canvas_metadata
    from services.document_canvas import DocumentCanvasMetadata, parse_canvas_metadata
    from services.svg_templates.generation import compose_template_page, apply_template_body_quality
    from services.svg_templates.selection_material import template_package
    from services.svg_templates.glyph_fallback import effective_template_font_manifest
    from services.svg_master_furniture import master_furniture_receipt
    from services.svg_contract import finalize_svg
    from services.generation_core.drivers.svg.native_declarations import extract_native_declarations
    from services.generation_core.drivers.svg.server_chart_data_ref import chart_literals
    from services.generation_core.native_objects import SLIDE_CONTENT_KEY
    from utils.outline_utils import explicit_outline_title

    op, deck, slides, target, snapshot, old_context, assets = await _load(session,
        presentation_id=presentation_id, index=index, operation_id=operation_id,
        expected_revision=expected_revision)
    baseline = authored_page_source_digest(target)
    if baseline != expected_source_digest:
        raise ValueError("svg_body_edit_source_changed")
    if (not isinstance(proposed_source, str) or not proposed_source.strip()
            or len(proposed_source.encode("utf-8")) > 256 * 1024
            or not isinstance(candidate_svg, str) or len(candidate_svg.encode("utf-8")) > 2 * 1024 * 1024
            or re.search(r"<!|<\?", candidate_svg)):
        raise ValueError("svg_body_edit_input_invalid")
    if explicit_outline_title(proposed_source) != explicit_outline_title(target.content["source"]):
        raise ValueError("svg_body_edit_frozen_header_changed")
    context = _proposed_context(snapshot, old_context, proposed_source, index, len(slides))
    source_manifest = _asset_contract(assets, target)
    root = ET.fromstring(candidate_svg)
    declarations = extract_native_declarations(root, chart_literals=chart_literals(snapshot, proposed_source))
    clean = ET.tostring(root, encoding="unicode")
    canvas = presentation_canvas_contract(deck.theme)
    if context is not None:
        # Only saved, verified pages are stripped. An untrusted candidate is a
        # body, so the composer refuses system nodes and owns the entire frame.
        final = compose_template_page(snapshot, clean, context, source_manifest=source_manifest)
    else:
        final = finalize_svg(clean, index=index, n=len(slides), width=canvas.width_px,
                             height=canvas.height_px, style_snapshot=snapshot,
                             source_manifest=source_manifest)
    if final == target.svg_content:
        raise ValueError("svg_body_edit_unchanged")
    def images(svg):
        return Counter(node.get("href") for node in ET.fromstring(svg).iter()
                       if node.tag.rsplit("}", 1)[-1] == "image")
    if images(final) != images(target.svg_content):
        raise ValueError("svg_body_edit_image_authority_changed")
    native = remake._native_candidate(final, clean, declarations)
    revision = remake._deck_requirements_revision(deck)
    objects, summary = remake._native_projection(final, native,
        presentation_canvas_metadata(deck.theme), proposed_source, revision=revision)
    furniture = (master_furniture_receipt(final, snapshot, index=index, n=len(slides),
        width=canvas.width_px, height=canvas.height_px, template_page_context=context,
        source_manifest=source_manifest)
        if context is not None else None)
    physical = parse_canvas_metadata(presentation_canvas_metadata(deck.theme))
    kwargs = {"physical_canvas": physical} if isinstance(physical, DocumentCanvasMetadata) else {}
    if context is not None:
        kwargs.update(font_manifest=effective_template_font_manifest(snapshot),
                      system_furniture=furniture)
    if assets is not None:
        from services.svg_document_mutations import rebound_placement, materialize_rebound_svg
        source_index = target.content["svgAssetManifest"].get("sourcePageIndex", index)
        placement = rebound_placement(final, assets[0], assets[1], revision=expected_revision + 1,
            system_furniture=furniture, width=canvas.width_px, height=canvas.height_px,
            page_index=source_index)
        materialized = await materialize_rebound_svg(session, deck, final, assets[0], placement,
            source_index, system_furniture=furniture)
        kwargs["materialized_svg"] = materialized
    capture = await remake.render_svg_with_metrics(final, width=canvas.width_px, height=canvas.height_px,
        readability_policy=(target.content.get("svgReceipt") or {}).get("readability_policy"),
        instructions=deck.instructions, required_text=_source_literals(proposed_source,
            bound_title=context["dynamic_values"].get("title") if context else None),
        **({"timeline_ink_probe": True} if remake._v7_source_profile(snapshot) else {}), **kwargs)
    quality = capture.quality
    remake._apply_v5_rendered_native_quality(quality, final, native,
        presentation_canvas_metadata(deck.theme), proposed_source, revision,
        render_capture=capture, paint_deferred=True)
    if context is not None:
        apply_template_body_quality(quality, final, snapshot, context)
    if remake._v7_source_profile(snapshot):
        failure = remake._source_candidate_quality(quality, final, proposed_source)
        if failure:
            raise SvgBodyEditValidationError(failure, quality, stage="source_quality")
    if (quality.get("passed") is not True or quality.get("measurement_complete") is not True
            or quality.get("source_digest") != source_digest(final)):
        raise SvgBodyEditValidationError("svg_body_edit_quality_failed", quality, stage="measured_quality")
    content = deepcopy(target.content)
    content["source"] = proposed_source
    receipt = content["svgReceipt"] = deepcopy(content.get("svgReceipt") or {})
    for key in ("raw_response", "raw_response_sha256", "attempts", "model_attempt_count", "provider_failures",
                "inflight", "initial_quality", "last_valid_svg", "last_valid_quality", "terminal",
                "repair_hint", "repair_unavailable", "nativeObjects", "fixedGlyphPreview"):
        receipt.pop(key, None)
    content.pop(SLIDE_CONTENT_KEY, None)
    if objects is not None:
        content[SLIDE_CONTENT_KEY] = objects
    if summary is not None:
        receipt["nativeObjects"] = summary
    if context is not None:
        receipt.update(svg_template_page=context, system_furniture=furniture)
    from services.generation_core.drivers.svg.chart_paint_verification import WITNESS_SOURCE_KEY, witness_source
    from services.generation_core.drivers.svg.native_chart_evidence import paint_probe
    probe = paint_probe(snapshot)
    witness = witness_source(native, final, revision=revision, **({"paint_probe": probe} if probe else {}))
    if witness is None:
        content.pop(WITNESS_SOURCE_KEY, None)
    else:
        content[WITNESS_SOURCE_KEY] = witness
    provenance = {"version": "svg-body-edit/v1", "operation_id": str(operation_id),
        "source_revision": expected_revision, "baseline_digest": baseline,
        "old_source_digest": source_digest(target.content["source"]),
        "new_source_digest": source_digest(proposed_source), "canonical_svg_digest": source_digest(final),
        "page_context_digest": context["digest"] if context else None}
    receipt["bodyEdit"] = {**provenance, "digest": _canonical_digest(provenance)}
    values = dict(operation_id=operation_id, presentation_id=presentation_id, index=index,
        revision=expected_revision, attempt_token=op.attempt_token, fencing_token=op.fencing_token,
        baseline_digest=baseline, deck_digest=_deck_digest(deck), proposed_source=proposed_source,
        svg=final, content=content, quality=deepcopy(quality), png=capture.png, provenance=provenance)
    prepared = PreparedSvgBodyEdit(**values, digest=_prepared_digest(values))
    pending = session.info.setdefault(_PENDING, {})
    # Both tools read the persisted page. A different candidate built from that
    # same baseline cannot prove it includes the first edit.
    previous = pending.setdefault((operation_id, index), prepared)
    if previous.digest != prepared.digest:
        session.info.setdefault(_CONFLICTS, set()).add(operation_id)
        raise ValueError("svg_body_edit_candidate_conflict")
    return {"saved": True, "pending": True, "index": index, "slide_id": str(target.id),
            "source_digest": baseline, "candidate_digest": prepared.digest}


async def finalize_svg_body_edits(session, *, operation_id, attempt_token, expected_revision):
    """Stage validated ORM fields only after provider rounds, inside the caller's transaction."""
    from services.svg_page_publication import set_svg_page, classify_svg_page_quality
    from services.slide_image_sets import _save_slide_pngs
    from services.svg_presentation_checkpoint import _write_png
    info = getattr(session, "info", {})
    # The chat loop translates tool exceptions into results and may continue.
    # Reject the entire turn before snapshotting or publishing even one page.
    if operation_id in info.get(_CONFLICTS, ()):
        from services.workspace_operation_handler_registry import NonRetryableWorkspaceOperationError
        raise NonRetryableWorkspaceOperationError("svg_body_edit_candidate_conflict")
    pending = info.get(_PENDING, {})
    candidates = [value for key, value in pending.items() if key[0] == operation_id]
    if not candidates:
        return []
    loaded = []
    for candidate in candidates:
        values = {key: value for key, value in vars(candidate).items() if key != "digest"}
        if _prepared_digest(values) != candidate.digest or candidate.revision != expected_revision:
            raise ValueError("svg_body_edit_candidate_changed")
        op = await _operation(session, operation_id, candidate.presentation_id, expected_revision, lock=True)
        if op.attempt_token != attempt_token or op.attempt_token != candidate.attempt_token or op.fencing_token != candidate.fencing_token:
            raise ValueError("svg_body_edit_operation_fence_invalid")
        _op, deck, slides, target, _snapshot, _context, assets = await _load(session,
            presentation_id=candidate.presentation_id, index=candidate.index,
            operation_id=operation_id, expected_revision=expected_revision)
        # Refresh the persisted row before any mutation, never overwrite pending edits.
        await session.refresh(target)
        await session.refresh(deck)
        _check_edit_target(op, target, candidate.index)
        if (deck.revision != expected_revision or authored_page_source_digest(target) != candidate.baseline_digest
                or _deck_digest(deck) != candidate.deck_digest):
            raise ValueError("svg_body_edit_source_changed")
        loaded.append((candidate, deck, target, assets))
    # All candidates are fenced to the same operation and presentation. Record
    # the whole pre-edit deck once, after validation and before the first write.
    if not (op.kind == "slide.edit" and "svg_direct_edit" in (op.request_payload.get("context") or {})):
        from services.presentation_version_service import snapshot_slides
        version = await snapshot_slides(session, deck.id,
            [slide.model_dump(mode="json") for slide in slides],
            label="대화형 편집 전", force=True)
        if version is None:
            raise ValueError("svg_body_edit_version_missing")
    results = []
    for candidate, deck, target, assets in loaded:
        image = _save_slide_pngs(deck.id, [candidate.png], str(operation_id))[0]
        content = deepcopy(candidate.content)
        receipt = content["svgReceipt"]
        if assets is not None:
            from services.svg_document_mutations import rebind_svg_assets
            envelope, _materialized = await rebind_svg_assets(session, deck, target, candidate.svg, assets,
                page_index=candidate.index, operation_id=operation_id, attempt_token=attempt_token,
                expected_revision=expected_revision, system_furniture=receipt.get("system_furniture"))
            content["svgAssetManifest"] = envelope
        quality = classify_svg_page_quality(svg_content=candidate.svg, quality=candidate.quality,
            index=candidate.index, png_path=image, receipt=receipt)
        set_svg_page(target, svg_content=candidate.svg, content=content, quality=quality, png=candidate.png)
        target.content["svgReceipt"].update(_write_png(candidate.png))
        target.properties = {**(target.properties or {}), "image": image}
        outline = deepcopy(deck.outlines)
        outline["slides"][candidate.index]["content"] = candidate.proposed_source
        deck.outlines = outline
        session.add_all([target, deck])
        results.append({"index": candidate.index, "slide_id": str(target.id), "saved": True,
                        "source_digest": authored_page_source_digest(target)})
    for candidate in candidates:
        pending.pop((operation_id, candidate.index), None)
    return results
