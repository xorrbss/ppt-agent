"""Deterministic slide.edit handler, using the body validator and workspace publication fence."""
from __future__ import annotations

import uuid
import xml.etree.ElementTree as ET
from contextlib import ExitStack

from fastapi import HTTPException

from models.sql.presentation_version import PresentationVersionModel
from models.sql.workspace import WorkspaceOperation
from services import svg_chat_body_edit as body
from services.artifact_store import ArtifactStoreError
from services.assets import AssetGatewayError
from services.page_remake_core import _canonical_digest, authored_page_source_digest
from services.presentation_publication_service import PresentationPublicationConflict, publish_presentation_revision
from services.presentation_version_service import snapshot_slides
from services.svg_contract import source_digest
from services.svg_direct_edit import (
    CONTEXT_KEY, ImageTarget, SvgDirectEdit, Undo, check_baseline, derive_candidate, editable_body,
    require_visible_edit, verify_result,
)
from services.svg_exact_text_edit import ExactSvgTextEditError
from services.workspace_service import WorkspaceServiceError
from services.workspace_operation_handler_registry import (
    NonRetryableWorkspaceOperationError, WorkspaceOperationResult,
)


async def _previous_body(session, edit, slide, template):
    """Undo only the current page's immediately preceding, verified direct edit."""
    receipt = slide.content["svgReceipt"].get("bodyEdit") or {}
    op = await session.get(WorkspaceOperation, edit.change.operation_id)
    if (not op or op.kind != "slide.edit" or op.owner_id != slide.owner_id
            or op.presentation_id != slide.presentation or op.state != "succeeded"
            or op.result_revision != edit.expected_revision or receipt.get("operation_id") != str(op.id)
            or receipt.get("canonical_svg_digest") != edit.source_digest
            or receipt.get("new_source_digest") != source_digest(slide.content["source"])):
        raise ValueError("svg_direct_stale")
    result = op.result or {}
    if result.get("slide_id") != str(slide.id) or not result.get("direct_edit_version"):
        raise ValueError("svg_direct_stale")
    version = await session.get(PresentationVersionModel, uuid.UUID(result["direct_edit_version"]))
    if not version or version.presentation_id != slide.presentation or len(version.slides) <= edit.index:
        raise ValueError("svg_direct_stale")
    previous = version.slides[edit.index]
    source, svg = previous["content"]["source"], previous["svg_content"]
    if (previous["id"] != str(slide.id) or previous["index"] != edit.index
            or source_digest(source) != receipt.get("old_source_digest")
            or source_digest(svg) != result.get("previous_svg_digest")):
        raise ValueError("svg_direct_stale")
    restore = None
    if "direct_image_path" in result:
        if (template or _canonical_digest(previous["content"]["svgAssetManifest"]) != result.get("previous_manifest_digest")
                or _canonical_digest(slide.content["svgAssetManifest"]) != result.get("manifest_digest")):
            raise ValueError("svg_direct_stale")
        restore = result["direct_image_path"], previous
    return source, editable_body(svg, template), restore


async def _apply(session, context, cleanup):
    claim = context.claim
    payload = claim.request_payload
    scope = payload["context"]
    edit = SvgDirectEdit.model_validate(scope[CONTEXT_KEY])
    if (claim.kind != "slide.edit" or claim.expected_revision != edit.expected_revision
            or payload.get("expected_revision") != edit.expected_revision or payload.get("asset_ids")
            or scope.get("slide_indices") != [edit.index] or set(scope) != {CONTEXT_KEY, "slide_indices"}):
        raise ValueError("svg_direct_stale")
    await context.raise_if_cancelled()
    await context.progress(stage="reading_presentation", percent=5)
    binding = dict(presentation_id=claim.presentation_id, index=edit.index,
                   operation_id=claim.operation_id, expected_revision=edit.expected_revision)
    op, deck, slides, slide, _, page, assets = await body._load(session, **binding)
    if op.attempt_token != claim.attempt_token or op.fencing_token != claim.fencing_token:
        raise ValueError("svg_direct_stale")
    check_baseline(edit, slide, deck)
    original = slide.svg_content
    template = page is not None
    current = editable_body(original, template)
    restore = None
    image = None
    await context.progress(stage="applying_command", percent=25)
    if isinstance(edit.change, Undo):
        source, candidate, restore = await _previous_body(session, edit, slide, template)
    if isinstance(edit.change, ImageTarget) or restore:
        from services.svg_direct_image_edit import prepare_image
        image = await prepare_image(session, op, deck, slides, slide, assets, edit.change, restore, cleanup)
        source, candidate = slide.content["source"], image.svg
    else:
        if not isinstance(edit.change, Undo):
            source, candidate = derive_candidate(current, slide.content["source"], edit.change)
        await body.prepare_svg_body_edit(session, **binding, expected_source_digest=authored_page_source_digest(slide),
                                         proposed_source=source, candidate_svg=candidate)
        prepared = session.info[body._PENDING][(op.id, edit.index)]
        require_visible_edit(prepared.svg, prepared.quality, edit.change, template)
    await context.raise_if_cancelled()
    await context.progress(stage="publishing_revision", percent=90)
    version = await snapshot_slides(session, deck.id, [s.model_dump(mode="json") for s in slides],
                                    label=f"SVG 직접 편집 전 · {edit.index + 1}쪽", force=True)
    if version is None:
        raise ValueError("svg_direct_version_missing")
    image_result = {}
    if image:
        from services.svg_direct_image_edit import finalize_image
        image_result = await finalize_image(session, claim, deck, slide, assets, edit.change, image)
    else:
        saved = await body.finalize_svg_body_edits(session, operation_id=op.id, attempt_token=claim.attempt_token,
                                                  expected_revision=edit.expected_revision)
        if len(saved) != 1 or saved[0]["slide_id"] != str(edit.slide_id):
            raise ValueError("svg_direct_stale")
    verify_result(original, candidate, slide.svg_content, template)
    result = {"slide_id": str(edit.slide_id), "slide_index": edit.index,
              "direct_edit_version": str(version.id), "previous_svg_digest": edit.source_digest,
              "svg_digest": source_digest(slide.svg_content), **image_result}
    revision = await publish_presentation_revision(session, presentation_id=claim.presentation_id,
        expected_revision=edit.expected_revision, operation_id=claim.operation_id,
        attempt_token=claim.attempt_token, result=result, operation_kind=claim.kind)
    if (source_digest(slide.svg_content) != result["svg_digest"] or slide.content["source"] != source
            or image and _canonical_digest(slide.content["svgAssetManifest"]) != result["manifest_digest"]
            or deck.outlines["slides"][edit.index]["content"] != source):
        raise ValueError("svg_direct_structure")
    return WorkspaceOperationResult(payload=result, result_revision=revision)


async def execute_svg_direct_edit(context, session_factory):
    async with session_factory() as session:
        try:
            with ExitStack() as cleanup:
                result = await _apply(session, context, cleanup)
                # Commit failures may be ambiguous. Never delete potentially committed files.
                cleanup.pop_all()
            await session.commit()
            return result
        except BaseException as error:
            await session.rollback()
            if isinstance(error, PresentationPublicationConflict):
                code = "svg_direct_stale"
            elif isinstance(error, ExactSvgTextEditError):
                code = "svg_direct_label_unsupported"
            elif isinstance(error, body.SvgBodyEditValidationError):
                code = "svg_direct_quality"
            elif isinstance(error, ValueError) and str(error) == "svg_direct_occlusion":
                code = "svg_direct_occlusion"
            elif isinstance(error, (AssetGatewayError, ArtifactStoreError, WorkspaceServiceError, OSError)):
                code = "svg_direct_unsupported"
            elif isinstance(error, (ValueError, KeyError, TypeError, IndexError, ET.ParseError, HTTPException)):
                code = ("svg_direct_stale" if str(error) in {"svg_direct_stale", "svg_body_edit_source_changed"}
                        else "svg_direct_unsupported")
            else:
                raise
            raise NonRetryableWorkspaceOperationError(code) from None
