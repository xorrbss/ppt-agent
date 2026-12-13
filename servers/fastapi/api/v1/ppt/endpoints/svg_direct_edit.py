"""Admission and bounded status for direct SVG edits. Only the workspace worker writes slides."""
from __future__ import annotations

import uuid
import xml.etree.ElementTree as ET
from dataclasses import asdict

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from models.sql.slide import SlideModel
from models.sql.workspace import WorkspaceOperation
from models.workspace import WorkspaceCommandRequest
from services.artifact_store import ArtifactStoreError
from services.assets import AssetGatewayError
from services.database import get_async_session
from services.presentation_access_service import require_live_presentation
from services.svg_contract import source_digest
from services.svg_direct_edit import (
    CONTEXT_KEY, ImageTarget, SvgDirectEdit, check_baseline, element_map, require_image_target,
)
from services.svg_direct_image_assets import image_options, resolve_change
from services.svg_document_mutations import read_svg_slide_assets
from services.workspace_operation_handler_registry import NonRetryableWorkspaceOperationError
from services.workspace_operation_principal import (
    PRINCIPAL_TENANT_PAYLOAD_KEY, local_development_export_bridge, presentation_export_principal,
)
from services.workspace_operation_runner import wake_workspace_operation_runner
from services.workspace_service import WorkspaceServiceError, create_workspace_command
from utils.owner_context import get_current_owner_id, get_current_tenant_id

ROUTER = APIRouter()
_UNSUPPORTED = (ValueError, KeyError, TypeError, AttributeError, IndexError, OSError, ET.ParseError, StopIteration)
_IMAGE_ERRORS = (AssetGatewayError, ArtifactStoreError, WorkspaceServiceError)


async def _owned(session, slide_id):
    owner = get_current_owner_id()
    if owner is None or not get_current_tenant_id():
        raise HTTPException(401, "authentication_required")
    slide = await session.get(SlideModel, slide_id)
    if slide is None or slide.owner_id != owner or not slide.is_svg():
        raise HTTPException(404, "slide_not_found")
    deck = await require_live_presentation(session, slide.presentation)
    if deck.owner_id != owner or not deck.is_svg():
        raise HTTPException(404, "slide_not_found")
    return slide, deck


def _status(op):
    edit = op.request_payload["context"][CONTEXT_KEY]
    result = op.result or {}
    error = op.error_code if op.error_code in {
        "svg_direct_quality", "svg_direct_stale", "svg_direct_label_unsupported",
        "svg_direct_unsupported", "svg_direct_occlusion", "stale_presentation_revision",
    } else None
    return JSONResponse({
        "operation_id": str(op.id), "presentation_id": str(op.presentation_id),
        "slide_id": edit["slide_id"], "index": edit["index"], "expected_revision": op.expected_revision,
        "state": op.state, "revision": op.result_revision, "error": error,
        "svg_digest": result.get("svg_digest") if result.get("slide_id") == edit["slide_id"] else None,
    }, headers={"Cache-Control": "private, no-store"})


@ROUTER.get("/{slide_id}/svg-direct-edit")
async def svg_direct_edit_map(slide_id: uuid.UUID, revision: int,
                              session: AsyncSession = Depends(get_async_session)):
    from services.compatibility_migration.runtime import require_svg_mutation_evidence

    slide, deck = await _owned(session, slide_id)
    if deck.revision != revision:
        raise HTTPException(409, "svg_direct_stale")
    try:
        await require_svg_mutation_evidence(session, deck, owner_id=get_current_owner_id())
        capabilities, elements = element_map(slide, deck)
    except _UNSUPPORTED:
        raise HTTPException(422, "svg_direct_unsupported") from None
    undo = None
    last = (slide.content["svgReceipt"].get("bodyEdit") or {}).get("operation_id")
    if last:
        previous = await session.get(WorkspaceOperation, uuid.UUID(last))
        if (previous and previous.kind == "slide.edit" and previous.owner_id == deck.owner_id
                and previous.presentation_id == deck.id and previous.result_revision == revision
                and previous.state == "succeeded" and (previous.result or {}).get("direct_edit_version")
                and previous.result.get("slide_id") == str(slide.id)):
            undo = last
    return JSONResponse({
        "slide_id": str(slide.id), "presentation_id": str(deck.id), "index": slide.index, "revision": revision,
        "source_digest": source_digest(slide.svg_content), "display_digest": source_digest(slide.svg_content.strip()),
        "capabilities": asdict(capabilities), "elements": elements, "undo": undo,
    }, headers={"Cache-Control": "private, no-store"})


@ROUTER.get("/{slide_id}/svg-direct-edit/images/options")
async def svg_direct_image_options(slide_id: uuid.UUID, revision: int,
                                   path: list[int] = Query(min_length=1, max_length=32),
                                   session: AsyncSession = Depends(get_async_session)):
    from services.compatibility_migration.runtime import require_svg_mutation_evidence

    slide, deck = await _owned(session, slide_id)
    if deck.revision != revision:
        raise HTTPException(409, "svg_direct_stale")
    try:
        await require_svg_mutation_evidence(session, deck, owner_id=deck.owner_id)
        _, elements = element_map(slide, deck)
        require_image_target(elements, path)
        assets = await read_svg_slide_assets(session, deck, slide)
        options = await image_options(session, deck, slide, assets, path)
    except _UNSUPPORTED + _IMAGE_ERRORS:
        raise HTTPException(422, "svg_direct_image_unavailable") from None
    return JSONResponse({
        "slide_id": str(slide.id), "presentation_id": str(deck.id), "index": slide.index,
        "revision": revision, "source_digest": source_digest(slide.svg_content), "path": path, **options,
    }, headers={"Cache-Control": "private, no-store"})


@ROUTER.post("/{slide_id}/svg-direct-edit")
async def submit_svg_direct_edit(slide_id: uuid.UUID, edit: SvgDirectEdit, request_id: uuid.UUID,
                                 request: Request, session: AsyncSession = Depends(get_async_session)):
    slide, deck = await _owned(session, slide_id)
    try:
        check_baseline(edit, slide, deck)
        if isinstance(edit.change, ImageTarget):
            from services.compatibility_migration.runtime import require_svg_mutation_evidence
            await require_svg_mutation_evidence(session, deck, owner_id=deck.owner_id)
            assets = await read_svg_slide_assets(session, deck, slide)
            await resolve_change(session, deck, slide, assets, edit.change)
    except _UNSUPPORTED + _IMAGE_ERRORS as error:
        if str(error) == "svg_direct_stale":
            raise HTTPException(409, "svg_direct_stale") from None
        raise HTTPException(422, "svg_direct_unsupported") from None
    command = WorkspaceCommandRequest(
        command=f"{edit.index + 1}쪽 SVG 직접 편집", command_type="slide.edit",
        expected_revision=edit.expected_revision, idempotency_key=f"svg-direct:{request_id}",
        context={"slide_indices": [edit.index], CONTEXT_KEY: edit.model_dump(mode="json", exclude_none=True)},
    )
    try:
        op, _ = await create_workspace_command(session, presentation_id=deck.id, request=command,
            allow_local_development=local_development_export_bridge(request))
    except WorkspaceServiceError as error:
        raise HTTPException(error.status_code, "svg_direct_admission_failed") from None
    wake_workspace_operation_runner()
    return _status(op)


@ROUTER.get("/{slide_id}/svg-direct-edit/{operation_id}")
async def get_svg_direct_edit(slide_id: uuid.UUID, operation_id: uuid.UUID, request: Request,
                              session: AsyncSession = Depends(get_async_session)):
    _, deck = await _owned(session, slide_id)
    try:
        async with presentation_export_principal(session, presentation_id=deck.id,
                allow_local_development=local_development_export_bridge(request)):
            op = await session.get(WorkspaceOperation, operation_id)
            if (op is None or op.kind != "slide.edit" or op.presentation_id != deck.id
                    or op.owner_id != deck.owner_id
                    or op.request_payload.get(PRINCIPAL_TENANT_PAYLOAD_KEY) != get_current_tenant_id()):
                raise HTTPException(404, "svg_direct_operation_not_found")
            edit = (op.request_payload.get("context") or {}).get(CONTEXT_KEY)
            if not isinstance(edit, dict) or edit.get("slide_id") != str(slide_id):
                raise HTTPException(404, "svg_direct_operation_not_found")
            return _status(op)
    except NonRetryableWorkspaceOperationError:
        raise HTTPException(404, "svg_direct_operation_not_found") from None
