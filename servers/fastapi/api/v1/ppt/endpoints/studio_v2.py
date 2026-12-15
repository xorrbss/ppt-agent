"""Studio documents, per-page previews and authenticated workspace export."""
from __future__ import annotations

import asyncio
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.v1.ppt.endpoints.workspace import (
    download_workspace_export_artifact, post_presentation_workspace_command,
)
from models.sql.workspace import WorkspaceArtifact, WorkspaceOperation, get_workspace_owner_scope
from models.workspace import WorkspaceCommandRequest
from services.database import get_async_session
from services.studio_v2 import jobs
from services.studio_v2.art_direction import Variant
from services.studio_v2.documents import get_document
from services.studio_v2.preview import ExportRequest, PreviewRequest, Ticket, preview
from services.studio_v2.publication import publish_for_export
from services.studio_v2.source_edits import SourceEditBatch
from services.studio_v2.source_history import prior_presentations
from utils.owner_context import get_current_owner_id, get_current_tenant_id

STUDIO_V2_ROUTER = APIRouter(prefix="/studio-v2", tags=["Studio V2"])
_NO_STORE = {"Cache-Control": "private, no-store"}


def _scope() -> tuple[UUID, str | None]:
    owner = get_current_owner_id()
    if owner is None:
        raise HTTPException(401, "로그인한 사용자의 문서만 처리할 수 있습니다.")
    return owner, get_current_tenant_id()


@STUDIO_V2_ROUTER.post("/render")
async def render_studio(payload: PreviewRequest, response: Response):
    response.headers.update(_NO_STORE)
    scope = _scope()
    try:
        return await preview(payload, scope)
    except ValueError as exc:
        code = str(exc)
        if code.startswith("studio_creative_rejected:"):
            _, page_id, reason, calls = code.split(":", 3)
            index = next(i for i, p in enumerate(payload.slides, 1) if p.id == page_id)
            raise HTTPException(422, f"Creative {index}쪽 검증 실패 ({reason}). AI {calls}회 호출 후 중단했습니다.") from None
        if code == "studio_creative_expired":
            raise HTTPException(409, "원래의 Creative 시안을 찾을 수 없습니다. 다시 생성하거나 기본 배치를 선택하세요.") from None
        if code.startswith(("studio_model", "studio_astra")):
            raise HTTPException(503, "Astra 6.3 Low 구독 연결과 모델 설정을 확인하세요.") from None
        raise HTTPException(422, "내용과 배치가 맞지 않거나 SVG 검사를 통과하지 못했습니다. 입력과 고정 상태를 확인하세요.") from None
    except HTTPException:
        raise
    except TimeoutError:
        raise HTTPException(504, "응답이 지연되어 생성 결과를 확인할 수 없습니다.") from None
    except Exception:
        raise HTTPException(502, "생성 요청을 완료하지 못했습니다. 현재 시안은 유지됩니다.") from None


@STUDIO_V2_ROUTER.post("/documents", status_code=202)
async def start_document(
    response: Response, file: UploadFile = File(...), pages: str = Form(""),
    mode: str = Form("auto"), brand: str = Form("", max_length=48),
    template_pin: str | None = Form(None, max_length=1024),
    variant: Variant = Form("editorial"),
    frame_policy: str = Form("theme", max_length=16),
    body_layout: str | None = Form(None, max_length=32),
):
    from models.svg_template_pin import TemplatePin
    from services.studio_v2.source_preview import submit_source

    response.headers.update(_NO_STORE)
    scope = _scope()
    try:
        pin = TemplatePin.model_validate_json(template_pin, strict=True) if template_pin is not None else None
        ticket = await submit_source(file, pages, mode, brand, scope, variant=variant,
                                     pin=pin.model_dump(by_alias=True) if pin else None, frame_policy=frame_policy,
                                     body_layout=body_layout)
    except ValueError as exc:
        if str(exc) == "studio_frame_selection_required":
            raise HTTPException(422, "등록된 프레임을 사용하려면 템플릿과 적용 방식을 확인해 주세요.") from None
        if str(exc) == "studio_theme_insufficient":
            raise HTTPException(422, "등록본에 적용할 색상과 구성 요소 정보가 부족합니다. 다른 디자인을 선택해 주세요.") from None
        raise HTTPException(422, "원본 파일과 페이지 범위, 생성 설정을 확인해 주세요.") from None
    response.headers["Location"] = f"/api/v1/ppt/studio-v2/documents/{ticket}"
    return await jobs.status(scope, ticket)


@STUDIO_V2_ROUTER.get("/documents")
async def recent_studio_documents(response: Response):
    response.headers.update(_NO_STORE)
    return {"documents": await jobs.history(_scope())}


@STUDIO_V2_ROUTER.get("/documents/{ticket}")
async def studio_document(ticket: Ticket, response: Response):
    response.headers.update(_NO_STORE)
    return await jobs.status(_scope(), ticket)


@STUDIO_V2_ROUTER.get("/documents/{ticket}/prior-presentations")
async def prior_source_presentations(ticket: Ticket, response: Response,
                                     session: AsyncSession = Depends(get_async_session)):
    response.headers.update(_NO_STORE)
    return {"documents": await prior_presentations(session, _scope(), ticket)}


@STUDIO_V2_ROUTER.get("/documents/{ticket}/pages/{number}")
async def studio_page(ticket: Ticket, number: int, response: Response, preview: bool = False):
    response.headers.update(_NO_STORE)
    return await jobs.slide_view(_scope(), ticket, number, preview=preview)


@STUDIO_V2_ROUTER.get("/documents/{ticket}/pages/{number}/review")
async def local_page_review(ticket: Ticket, number: int, response: Response):
    from services.studio_v2.page_review import inspect_page

    response.headers.update(_NO_STORE)
    return await inspect_page(_scope(), ticket, number)


@STUDIO_V2_ROUTER.post("/documents/{ticket}/pages/{number}/review")
async def request_page_review(ticket: Ticket, number: int, response: Response):
    from services.studio_v2.page_review import inspect_page

    response.headers.update(_NO_STORE)
    return await inspect_page(_scope(), ticket, number, request_ai=True)


@STUDIO_V2_ROUTER.post("/documents/{ticket}/pages/{number}/premium", status_code=202)
async def premium_design(ticket: Ticket, number: int, response: Response,
                         strategy: Literal["vectors", "reflow"] = "vectors"):
    from services.studio_v2.source_revisions import source_boxes

    scope = _scope()
    child = await source_boxes(scope, ticket, number, premium=True, free_layout=strategy == "reflow")
    response.headers.update(_NO_STORE)
    response.headers["Location"] = f"/api/v1/ppt/studio-v2/documents/{child}"
    return await jobs.status(scope, child)


@STUDIO_V2_ROUTER.post("/documents/{ticket}/pages/{number}/balance", status_code=202)
async def balance_design(ticket: Ticket, number: int, response: Response):
    from services.studio_v2.source_revisions import source_boxes

    scope = _scope()
    child = await source_boxes(scope, ticket, number, rebalance=True)
    response.headers.update(_NO_STORE)
    response.headers["Location"] = f"/api/v1/ppt/studio-v2/documents/{child}"
    return await jobs.status(scope, child)


@STUDIO_V2_ROUTER.get("/documents/{ticket}/pages/{number}/text")
async def source_text(ticket: Ticket, number: int, response: Response):
    from services.studio_v2.source_revisions import source_boxes

    response.headers.update(_NO_STORE)
    return await source_boxes(_scope(), ticket, number)


@STUDIO_V2_ROUTER.post("/documents/{ticket}/edit", status_code=202)
async def edit_document(ticket: Ticket, change: SourceEditBatch, response: Response):
    from services.studio_v2.source_revisions import source_boxes

    scope = _scope()
    child = await source_boxes(scope, ticket, change.page, change)
    response.headers.update(_NO_STORE)
    response.headers["Location"] = f"/api/v1/ppt/studio-v2/documents/{child}"
    return await jobs.status(scope, child)


@STUDIO_V2_ROUTER.post("/documents/{ticket}/retry", status_code=202)
async def retry_studio_document(ticket: Ticket, response: Response):
    response.headers.update(_NO_STORE)
    scope = _scope()
    await jobs.retry_document(scope, ticket)
    return await jobs.status(scope, ticket)


@STUDIO_V2_ROUTER.post("/render/source")
async def render_source_studio(
    response: Response, file: UploadFile = File(...), pages: str = Form(""),
    mode: str = Form("auto"), brand: str = Form("", max_length=48),
    template_pin: str | None = Form(None, max_length=1024),
    variant: Variant = Form("editorial"),
    frame_policy: str = Form("theme", max_length=16),
):
    """Legacy callers still get a synchronous preview for short requests."""
    result = await start_document(response, file, pages, mode, brand, template_pin, variant, frame_policy, None)
    scope, ticket = _scope(), result["ticket"]
    for _ in range(40):
        if result["state"] == "ready":
            result["slides"] = [await jobs.slide_view(scope, ticket, p["number"]) for p in result["slides"]]
            return result
        if result["state"] not in {"queued", "running"}:
            raise HTTPException(422, "일부 페이지를 완성하지 못했습니다. 최근 문서에서 확인해 주세요.")
        await asyncio.sleep(.5)
        result = await jobs.status(scope, ticket)
    response.status_code = 202
    return result


async def _admit(item, scope, session: AsyncSession, request: Request, export_format: str) -> UUID:
    await publish_for_export(session, item, scope)
    # Recover the same operation if the admission acknowledgement was lost.
    command = WorkspaceCommandRequest(
        command_type=f"export.{export_format}", command=f"{export_format.upper()} 내보내기",
        idempotency_key=(f"studio-v2-{item.id}" if export_format == "pptx"
                         else f"studio-v2-{item.id}-pdf-v1"),
        expected_revision=0,
        context={"quality_policy": "interactive-v1"},
    )
    receipt = await post_presentation_workspace_command(
        presentation_id=item.id, request=command, http_request=request, session=session,
    )
    # The persisted ID belongs exclusively to legacy PPTX requests.
    if export_format == "pptx":
        item.export_id = receipt.operation_id
    await session.commit()
    return receipt.operation_id


@STUDIO_V2_ROUTER.post("/export")
async def export_studio(payload: ExportRequest, request: Request, session: AsyncSession = Depends(get_async_session)):
    scope = _scope()
    item = await get_document(session, scope, ticket=payload.ticket, lock=True)
    if item is None:
        raise HTTPException(404, "저장된 문서를 찾을 수 없습니다.")
    if item.state != "ready":
        raise HTTPException(409, "모든 페이지가 완료된 후 내보낼 수 있습니다.")
    kind = f"export.{payload.format}"
    if payload.format == "pptx" and item.export_id:
        operation_id = item.export_id
        await session.commit()
    else:
        operation_id = await _admit(item, scope, session, request, payload.format)
    op = await session.scalar(select(WorkspaceOperation).where(
        WorkspaceOperation.id == operation_id, WorkspaceOperation.owner_id == scope[0],
        WorkspaceOperation.presentation_id == item.id, WorkspaceOperation.kind == kind,
        WorkspaceOperation.owner_scope == get_workspace_owner_scope(), WorkspaceOperation.expected_revision == 0,
    ))
    if op is None:
        raise HTTPException(404, "내보내기 작업을 확인할 수 없습니다.")
    if op.state in jobs.TERMINAL_FAILURES:
        raise HTTPException(409, f"{payload.format.upper()} 내보내기가 완료되지 않았습니다. 저장된 문서의 작업 내역을 확인하세요.")
    if op.state != "succeeded":
        return JSONResponse({"operation_id": str(op.id), "state": op.state}, status_code=202,
                            headers={**_NO_STORE, "Retry-After": "2"})
    artifact_ids = (await session.scalars(select(WorkspaceArtifact.id).where(
        WorkspaceArtifact.operation_id == op.id, WorkspaceArtifact.presentation_id == item.id,
        WorkspaceArtifact.owner_id == scope[0], WorkspaceArtifact.kind == kind,
        WorkspaceArtifact.source_revision == op.expected_revision, WorkspaceArtifact.status == "ready",
    ).limit(2))).all()
    if len(artifact_ids) != 1:
        raise HTTPException(409, "해당 버전의 파일을 찾지 못했습니다.")
    response = await download_workspace_export_artifact(artifact_ids[0], session=session, request=request)
    response.headers.update(_NO_STORE)
    response.headers["X-Studio-Operation"] = str(op.id)
    response.headers["X-Studio-Artifact"] = str(artifact_ids[0])
    return response
