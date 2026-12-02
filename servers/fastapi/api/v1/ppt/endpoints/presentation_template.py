"""Read-only header previews and adapters to canonical template.apply operations."""
from __future__ import annotations

import uuid
from fastapi import APIRouter, Depends, HTTPException, Request

from models.workspace import WorkspaceCommandRequest
from services.database import get_async_session
from services.svg_templates.presentation_apply import (
    HeaderApplyRequest, HeaderPreviewRequest, HeaderRollbackRequest, header_state, preview_header_change,
)
from services.workspace_operation_principal import local_development_export_bridge, presentation_export_principal
from services.workspace_service import WorkspaceServiceError, create_workspace_command
from services.workspace_operation_handler_registry import NonRetryableWorkspaceOperationError

PRESENTATION_TEMPLATE_ROUTER = APIRouter(prefix="/presentation", tags=["Presentation Template Header"])


def _reject(error):
    if isinstance(error, NonRetryableWorkspaceOperationError):
        raise HTTPException(403, error.code) from error
    code = str(error)
    if not code.startswith(("svg_template_", "svg_local_", "compatibility_", "legacy_")) or not code.replace("_", "").isalnum():
        code = "svg_template_header_request_rejected"
    raise HTTPException(409, code) from error


@PRESENTATION_TEMPLATE_ROUTER.get("/{presentation_id}/template-header", name="presentation_template_header_state")
async def state(presentation_id: uuid.UUID, http_request: Request, templateId: uuid.UUID | None = None,
                session=Depends(get_async_session)):
    try:
        async with presentation_export_principal(session, presentation_id=presentation_id,
                allow_local_development=local_development_export_bridge(http_request)):
            return await header_state(session, presentation_id, templateId)
    except (ValueError, NonRetryableWorkspaceOperationError) as error:
        _reject(error)


@PRESENTATION_TEMPLATE_ROUTER.post("/{presentation_id}/template-header/preview", name="presentation_template_header_preview")
async def preview(presentation_id: uuid.UUID, request: HeaderPreviewRequest, http_request: Request,
                  session=Depends(get_async_session)):
    try:
        async with presentation_export_principal(session, presentation_id=presentation_id,
                allow_local_development=local_development_export_bridge(http_request)):
            return await preview_header_change(session, presentation_id, request)
    except (ValueError, NonRetryableWorkspaceOperationError) as error:
        _reject(error)


async def _submit(presentation_id, request, action, http_request, session):
    from api.v1.ppt.endpoints.workspace import _require_workspace_writes
    from services.workspace_operation_runner import wake_workspace_operation_runner
    _require_workspace_writes(presentation_id)
    command = WorkspaceCommandRequest(command="Apply template header version" if action == "apply" else "Restore previous template header version",
        command_type="template.apply", expected_revision=request.expected_revision,
        idempotency_key=request.idempotency_key,
        context={"target": "template_header", "action": action, "request": request.model_dump(mode="json", by_alias=True)})
    try:
        operation, duplicate = await create_workspace_command(session, presentation_id=presentation_id,
            request=command, allow_local_development=local_development_export_bridge(http_request))
    except WorkspaceServiceError as error:
        raise HTTPException(error.status_code, error.code) from error
    wake_workspace_operation_runner()
    return {"operationId": str(operation.id), "status": operation.state, "duplicate": duplicate}


@PRESENTATION_TEMPLATE_ROUTER.post("/{presentation_id}/template-header/apply", name="presentation_template_header_apply")
async def apply(presentation_id: uuid.UUID, request: HeaderApplyRequest, http_request: Request,
                session=Depends(get_async_session)):
    return await _submit(presentation_id, request, "apply", http_request, session)


@PRESENTATION_TEMPLATE_ROUTER.post("/{presentation_id}/template-header/rollback", name="presentation_template_header_rollback")
async def rollback(presentation_id: uuid.UUID, request: HeaderRollbackRequest, http_request: Request,
                   session=Depends(get_async_session)):
    return await _submit(presentation_id, request, "rollback", http_request, session)
