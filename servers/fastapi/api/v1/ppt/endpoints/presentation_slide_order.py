"""Slide-order persistence for the editor's drag reorder.

The editor's autosave was calling ``PATCH /presentation/update``
(servers/nextjs .../presentation-generation.ts), which has no FastAPI
handler, so reorder never persisted for any deck. Every persistence write in
this codebase goes through the workspace command/operation runner (see
services/workspace_legacy_write_gate.py); this endpoint submits the same
``presentation.slides.reorder`` command
(services/workspace_slide_order_operation_handler.py) and waits briefly for
the local, DB-only mutation to publish before responding, so the caller sees
the new revision synchronously instead of having to poll.
"""

# FastAPI dependency declarations intentionally call Depends in defaults.
# ruff: noqa: B008

from __future__ import annotations

import asyncio
import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from models.sql.workspace import WorkspaceOperation
from models.workspace import WorkspaceCommandRequest
from services.database import get_async_session
from services.workspace_error_registry import WorkspaceAPIException
from services.workspace_operation_runner import wake_workspace_operation_runner
from services.workspace_operation_principal import local_development_export_bridge
from services.workspace_service import WorkspaceServiceError, create_workspace_command
from services.workspace_slide_order_operation_handler import (
    OPERATION_KIND as SLIDE_ORDER_OPERATION_KIND,
)
from utils.owner_context import get_current_owner_id, get_current_tenant_id
from utils.hashing import sha256_hex

PRESENTATION_SLIDE_ORDER_ROUTER = APIRouter(prefix="/presentation", tags=["Presentation Slide Order"])

_TERMINAL_STATES = {"succeeded", "failed", "cancelled", "deadline_exceeded", "dead_letter"}
# A retry of the *same* submit (same order, same revision) must still land on
# this set for the endpoint's own duplicate-terminal-failure handling below to
# ever fire.
_TERMINAL_FAILURE_STATES = _TERMINAL_STATES - {"succeeded"}
_POLL_INTERVAL_SECONDS = 0.15
_POLL_BUDGET_SECONDS = 6.0
# The idempotency key is recomputed from scratch (payload only, no memory of
# a prior request) on every submit, so a request arriving after N consecutive
# terminal failures of the identical payload must walk the whole chain --
# base key, then retry:op1, retry:op2, ... -- within itself before it can
# mint a fresh operation. Each step either creates a new operation
# (duplicate=False, loop stops) or finds an existing one, and existing
# operations are finite, so this walk is bounded by construction; it never
# loops forever. This cap is therefore only a safety bound against something
# pathological (e.g. every attempt failing terminally for the same
# persistent reason), not a limit on how many real retries are supported --
# hitting it raises an explicit error below instead of silently returning
# whichever stale failure the walk stopped on.
_MAX_RETRY_KEY_ESCALATIONS = 64


class SlideOrderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    slide_ids: list[uuid.UUID] = Field(min_length=1, max_length=500)
    expected_revision: int = Field(ge=0)


class SlideOrderResponse(BaseModel):
    presentation_id: uuid.UUID
    revision: int
    order: list[uuid.UUID]
    operation_id: uuid.UUID


class SlideLifecycleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["add", "delete", "duplicate"]
    expected_revision: int = Field(ge=0)
    slide_id: uuid.UUID | None = None
    after_slide_id: uuid.UUID | None = None
    title: str | None = Field(default=None, min_length=1, max_length=160)

    @model_validator(mode="after")
    def validate_action_fields(self):
        if self.action in {"delete", "duplicate"} and self.slide_id is None:
            raise ValueError("slide_id_required")
        if self.action == "delete" and (self.after_slide_id is not None or self.title is not None):
            raise ValueError("delete_fields_invalid")
        if self.action != "add" and self.title is not None:
            raise ValueError("title_only_for_add")
        if self.action == "add" and self.slide_id is not None:
            raise ValueError("add_slide_id_invalid")
        if self.title is not None and (not self.title.strip() or any(char in self.title for char in "\r\n#")):
            raise ValueError("title_invalid")
        return self


def _raise_service_error(error: WorkspaceServiceError) -> None:
    raise WorkspaceAPIException(
        error.code, status_code=error.status_code, retryable=error.retryable,
    ) from error


@PRESENTATION_SLIDE_ORDER_ROUTER.post("/{presentation_id}/slides/lifecycle", response_model=None)
async def mutate_presentation_slides(
    presentation_id: uuid.UUID,
    request: SlideLifecycleRequest,
    http_request: Request,
    session: AsyncSession = Depends(get_async_session),
):
    """Admit a measured, deterministic structural edit through the existing runner.

    Delete uses the existing durable approval action; this adapter never approves
    an operation on behalf of the caller.
    """
    from services.presentation_access_service import require_live_presentation
    from services.svg_templates.generation import template_selection
    from utils.hashing import canonical_json_digest

    owner_id = get_current_owner_id()
    if owner_id is None:
        raise HTTPException(401, detail={"code": "slide_order_authenticated_scope_required"})
    presentation = await require_live_presentation(session, presentation_id)
    snapshot = ((presentation.theme or {}).get("svg") or {}).get("styleSnapshot") or {}
    selection = template_selection(snapshot)
    if presentation.owner_id != owner_id or not presentation.is_svg() or not selection or selection.get("mode") != "template-redesign":
        raise HTTPException(422, detail={"code": "slide_order_request_invalid"})
    identity = request.model_dump(mode="json", exclude_none=True)
    digest = canonical_json_digest({"presentation_id": str(presentation_id), **identity})
    context = {key: value for key, value in identity.items() if key != "expected_revision"}
    tenant_id = get_current_tenant_id()
    if tenant_id:
        context["tenant_id"] = tenant_id
    command = WorkspaceCommandRequest(command=f"{request.action.title()} slide",
        command_type=SLIDE_ORDER_OPERATION_KIND, idempotency_key=f"slide-lifecycle:{digest}",
        expected_revision=request.expected_revision, context=context)
    try:
        operation, _duplicate = await create_workspace_command(session,
            presentation_id=presentation_id, request=command,
            allow_local_development=local_development_export_bridge(http_request))
    except WorkspaceServiceError as error:
        _raise_service_error(error)
    if operation.state == "awaiting_approval":
        return JSONResponse(status_code=202, content={"presentation_id": str(presentation_id),
            "operation_id": str(operation.id), "state": "awaiting_approval"})
    wake_workspace_operation_runner()
    deadline = asyncio.get_running_loop().time() + _POLL_BUDGET_SECONDS
    while operation.state not in _TERMINAL_STATES and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(_POLL_INTERVAL_SECONDS)
        operation = await session.get(WorkspaceOperation, operation.id, populate_existing=True)
        if operation is None:
            raise WorkspaceAPIException("presentation_not_found", status_code=404)
    if operation.state == "succeeded":
        return SlideOrderResponse(presentation_id=presentation_id,
            revision=operation.result_revision, order=(operation.result or {})["order"], operation_id=operation.id)
    if operation.state in _TERMINAL_STATES:
        raise WorkspaceAPIException(operation.error_code or "slide_order_publish_failed",
            status_code=409 if (operation.error_code or "").startswith("stale_") else 422)
    raise WorkspaceAPIException("slide_order_still_running", status_code=503,
        headers={"X-Workspace-Operation-ID": str(operation.id)})


@PRESENTATION_SLIDE_ORDER_ROUTER.patch(
    "/{presentation_id}/slides/order", response_model=SlideOrderResponse,
)
async def reorder_presentation_slides(
    presentation_id: uuid.UUID,
    request: SlideOrderRequest,
    http_request: Request,
    session: AsyncSession = Depends(get_async_session),
) -> SlideOrderResponse:
    owner_id = get_current_owner_id()
    if owner_id is None:
        raise HTTPException(401, detail={"code": "slide_order_authenticated_scope_required"})
    allow_local_development = local_development_export_bridge(http_request)
    # Deterministic per (presentation, revision, requested order): a retried
    # submit of the same order at the same revision collapses onto the same
    # operation instead of racing a second one. Hashed so the key stays within
    # the 255-character limit and two different orders never collide.
    order_digest = sha256_hex("-".join(
            (str(presentation_id), str(request.expected_revision), *(str(x) for x in request.slide_ids)),
        ).encode("utf-8"))
    idempotency_key = f"slide-order:{order_digest}"
    # The runner restores the submitting principal for the handler
    # (services/workspace_operation_principal.py). Only the request's own
    # tenant is recorded; without one (DISABLE_AUTH) none is invented.
    tenant_id = get_current_tenant_id()
    command = WorkspaceCommandRequest(
        command="Reorder slides",
        command_type=SLIDE_ORDER_OPERATION_KIND,
        idempotency_key=idempotency_key,
        expected_revision=request.expected_revision,
        context={
            "slide_ids": [str(slide_id) for slide_id in request.slide_ids],
            **({"tenant_id": tenant_id} if tenant_id else {}),
        },
    )
    try:
        # create_workspace_command commits (or rolls back) on its own session.
        operation, duplicate = await create_workspace_command(
            session, presentation_id=presentation_id, request=command,
            allow_local_development=allow_local_development,
        )
        # An idempotency key stays permanently bound to whichever operation
        # first claimed it -- create_workspace_command never lets a fresh
        # submit reclaim a key from an existing operation as long as the
        # payload still hashes the same, and that rule is generic to the
        # workspace command layer (presentation.generate's bootstrap admission
        # has the identical "existing + matching request_hash -> return the
        # existing row" behavior in services/workspace_service.py). The
        # layer's own answer to "retry a terminal failure" is the separate,
        # explicit retry action (apply_workspace_action, POST .../operations/
        # {id}/actions) keyed off the operation id rather than resubmission --
        # not available here since a first-ever submit has no operation id to
        # retry against, and the editor only ever calls this narrow PATCH.
        # So a real retry of a terminal failure escalates the key itself,
        # deterministically, from the failed operation's own id: two truly
        # concurrent submits of the same order still race onto the same base
        # key (existing dedupe, unchanged), while a submit that lands after
        # the previous attempt is already a terminal failure gets a new
        # operation and an actual re-execution instead of replaying the old
        # error forever.
        escalations = 0
        while (
            duplicate
            and operation.state in _TERMINAL_FAILURE_STATES
            and escalations < _MAX_RETRY_KEY_ESCALATIONS
        ):
            escalations += 1
            command = command.model_copy(
                update={"idempotency_key": f"{idempotency_key}:retry:{operation.id}"},
            )
            operation, duplicate = await create_workspace_command(
                session, presentation_id=presentation_id, request=command,
                allow_local_development=allow_local_development,
            )
    except WorkspaceServiceError as error:
        _raise_service_error(error)
    if duplicate and operation.state in _TERMINAL_FAILURE_STATES:
        # The walk above hit its safety bound without ever minting a fresh
        # operation: the identical payload has now failed terminally
        # _MAX_RETRY_KEY_ESCALATIONS + 1 times in a row. That is not a normal
        # transient-failure retry any more, so this is a distinct, explicit
        # error rather than a 422/409 that looks like a plain replay of
        # whichever operation the walk stopped on.
        raise HTTPException(
            409,
            detail={"code": "slide_order_retry_chain_exhausted", "retryable": False},
        )
    wake_workspace_operation_runner()

    deadline = asyncio.get_running_loop().time() + _POLL_BUDGET_SECONDS
    state, result, result_revision, error_code = (
        operation.state, operation.result, operation.result_revision, operation.error_code,
    )
    while state not in _TERMINAL_STATES and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(_POLL_INTERVAL_SECONDS)
        row = await session.get(
            WorkspaceOperation, operation.id, populate_existing=True,
        )
        if row is None:
            raise WorkspaceAPIException("presentation_not_found", status_code=404)
        state, result, result_revision, error_code = (
            row.state, row.result, row.result_revision, row.error_code,
        )

    if state == "succeeded":
        order = (result or {}).get("order") or [str(slide_id) for slide_id in request.slide_ids]
        return SlideOrderResponse(
            presentation_id=presentation_id,
            revision=result_revision if result_revision is not None else request.expected_revision,
            order=[uuid.UUID(item) for item in order],
            operation_id=operation.id,
        )
    if state in _TERMINAL_STATES:
        raise WorkspaceAPIException(
            error_code or "slide_order_publish_failed",
            status_code=409 if (error_code or "").startswith("stale_") else 422,
        )
    # Still running past the poll budget: the caller can follow the
    # operation id through the existing workspace timeline; this is not a
    # failure, just slower than the synchronous-feeling common case. A 2xx
    # status would make simple ok-based frontend clients treat this as the
    # success response shape, so this stays a (retryable) error status.
    raise WorkspaceAPIException(
        "slide_order_still_running", status_code=503,
        # The public error handler normalizes detail to the registered code,
        # but preserves these headers. This is the already-admitted operation,
        # not an invitation to submit another PATCH.
        headers={"X-Workspace-Operation-ID": str(operation.id)},
    )
