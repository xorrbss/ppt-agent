"""Authenticated single-stack pilot. Use the normal workspace PPTX worker."""
from __future__ import annotations

from hashlib import sha256
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.v1.ppt.endpoints.workspace import (
    download_workspace_export_artifact, post_presentation_workspace_command,
)
from models.sql.presentation import PresentationModel, PresentationVersion
from models.sql.slide import SlideModel
from models.sql.workspace import WorkspaceArtifact, WorkspaceOperation
from models.workspace import WorkspaceCommandRequest
from services.database import get_async_session
from services.presentation_profile_persistence import stamp_presentation_profile
from services.studio_v2.preview import ExportRequest, Preview, PreviewRequest, lookup, preview
from services.svg_page_publication import set_svg_page
from services.svg_renderer import render_svg_with_metrics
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


@STUDIO_V2_ROUTER.post("/render/source")
async def render_source_studio(
    response: Response, file: UploadFile = File(...), pages: str = Form(..., max_length=128),
    mode: str = Form("auto"), brand: str = Form("", max_length=48),
    template_pin: str | None = Form(None, max_length=1024),
):
    import json

    from .svg_templates import TemplatePin
    from services.studio_v2.source_preview import SourceSelection, preview_source

    response.headers.update(_NO_STORE)
    scope = _scope()
    try:
        selection = SourceSelection(pages=json.loads(pages), mode=mode, brand=brand)
        pin = TemplatePin.model_validate_json(template_pin, strict=True) if template_pin is not None else None
    except (TypeError, ValueError):
        raise HTTPException(422, "원본 페이지 번호와 생성 설정을 확인해 주세요.") from None
    try:
        return await preview_source(file, selection, scope, pin=pin.model_dump(by_alias=True) if pin else None)
    except HTTPException:
        raise
    except TimeoutError:
        raise HTTPException(504, "디자인 설계 시간이 초과됐습니다. 다시 시도해 주세요.") from None
    except ValueError as exc:
        code = str(exc)
        if code.startswith(("studio_astra", "studio_model", "studio_director")):
            raise HTTPException(502, "AI 설계를 확인할 수 없습니다. 다시 시도하거나 원본 기반 방식을 선택해 주세요.") from None
        if code == "studio_theme_insufficient":
            raise HTTPException(422, "등록본에 적용할 색상과 구성 요소 정보가 부족합니다. 다른 디자인을 선택해 주세요.") from None
        if code == "studio_size":
            raise HTTPException(413, "미리보기 용량을 초과했습니다. 선택한 페이지 수를 줄여 주세요.") from None
        raise HTTPException(422, "원본 파일의 페이지, 지원 형식 또는 배치 공간을 확인해 주세요.") from None
    except Exception:
        raise HTTPException(500, "PPTX 미리보기를 만들 수 없습니다.") from None


async def _save_for_export(item: Preview, session: AsyncSession):
    from services.generation_core.drivers.svg.publish import svg_slide_content

    from services.authored_canvas import merge_presentation_canvas
    from services.document_canvas import parse_canvas_metadata
    from services.generation_core.drivers.svg.native_publish import canvas_point_per_px

    theme = {"mode": "svg", "svg": {}}
    width, height, scale = 1280, 720, 0.75
    if item.canvas is not None:
        theme = merge_presentation_canvas(theme, item.canvas)
        canvas = parse_canvas_metadata(item.canvas)
        width, height = canvas.width_px, canvas.height_px
        scale = canvas_point_per_px(canvas)
    title = item.slides[0]["page"]["title"]
    deck = PresentationModel(
        id=item.id, owner_id=item.scope[0], title=title, content=title, language="ko",
        n_slides=len(item.slides), version=PresentationVersion.V1_STANDARD.value, mode="svg",
        theme=theme, revision=0,
    )
    # The pilot speaks the existing SVG storage profile, not a new database version.
    stamp_presentation_profile(deck)
    slides = []
    for index, saved in enumerate(item.slides):
        svg, page = saved["svg"], saved["page"]
        measured = await render_svg_with_metrics(
            svg, width=width, height=height,
            **({"physical_canvas": canvas} if item.canvas is not None else {}),
        )
        if not measured.quality.get("passed"):
            raise HTTPException(422, f"{index+1}쪽의 배치 검사를 통과하지 못했습니다. 다른 배치를 선택하세요.")
        bound = saved.get("bound", {"svg_content": svg})
        if bound["svg_content"] != svg:
            raise HTTPException(409, "미리보기와 원본 정보가 일치하지 않습니다.")
        content = svg_slide_content(
            {**bound, "quality": measured.quality, "png_sha256": sha256(measured.png).hexdigest()},
            role="content", source=page["title"], pt_per_px=scale,
        )
        if item.canvas is not None:
            receipt = content["svgReceipt"].get("nativeObjects", {})
            if receipt.get("accepted", 0) != bound["expected_objects"] or receipt.get("dropped"):
                raise HTTPException(422, "편집 가능한 표나 차트를 모두 보존하지 못했습니다.")
            content["svgReceipt"]["requiredNativeObjects"] = bound["expected_objects"]
        fields = {}
        set_svg_page(fields, svg_content=svg, content=content, quality=measured.quality, png=measured.png)
        slides.append(SlideModel(
            presentation=item.id, owner_id=item.scope[0], layout_group="svg", layout="svg:content",
            index=index, source_format="svg", **fields,
        ))
    session.add(deck)
    await session.flush()
    session.add_all(slides)
    await session.flush()


async def _admit(item: Preview, session: AsyncSession, request: Request):
    # A lost HTTP acknowledgement can leave a committed operation. Resolve the
    # original immutable presentation before attempting another admission.
    existing = await session.get(PresentationModel, item.id)
    if existing is None:
        await session.rollback()
        await _save_for_export(item, session)
    elif existing.owner_id != item.scope[0] or existing.revision != 0:
        raise HTTPException(409, "저장된 버전이 변경됐습니다. 최신 시안을 다시 확인하세요.")
    command = WorkspaceCommandRequest(
        command_type="export.pptx", command="PPTX 내보내기",
        idempotency_key=f"studio-v2-{item.id}", expected_revision=0,
        context={"quality_policy": "interactive-v1"},
    )
    receipt = await post_presentation_workspace_command(
        presentation_id=item.id, request=command, http_request=request, session=session,
    )
    item.operation_id = receipt.operation_id


@STUDIO_V2_ROUTER.post("/export")
async def export_studio(payload: ExportRequest, request: Request, session: AsyncSession = Depends(get_async_session)):
    scope = _scope()
    item = lookup(payload.ticket, scope)
    if item is None:
        raise HTTPException(410, "시안이 만료되었습니다. 미리보기를 다시 만드세요.")
    async with item.lock:
        if not item.operation_id:
            await _admit(item, session, request)
    op = await session.scalar(select(WorkspaceOperation).where(
        WorkspaceOperation.id == item.operation_id, WorkspaceOperation.owner_id == scope[0],
        WorkspaceOperation.presentation_id == item.id, WorkspaceOperation.kind == "export.pptx",
    ))
    if op is None:
        raise HTTPException(404, "내보내기 작업을 확인할 수 없습니다.")
    if op.state in {"failed", "cancelled", "expired"}:
        raise HTTPException(409, "PPTX 내보내기가 완료되지 않았습니다. 저장된 문서의 작업 내역을 확인하세요.")
    if op.state != "succeeded":
        return JSONResponse({"operation_id": str(op.id), "state": op.state}, status_code=202,
                            headers={**_NO_STORE, "Retry-After": "2"})
    artifact = await session.scalar(select(WorkspaceArtifact).where(
        WorkspaceArtifact.operation_id == op.id, WorkspaceArtifact.presentation_id == item.id,
        WorkspaceArtifact.owner_id == scope[0], WorkspaceArtifact.kind == "export.pptx",
        WorkspaceArtifact.source_revision == op.expected_revision,
    ))
    if artifact is None:
        raise HTTPException(409, "해당 버전의 파일을 찾지 못했습니다.")
    response = await download_workspace_export_artifact(artifact.id, session=session, request=request)
    response.headers.update(_NO_STORE)
    response.headers["X-Studio-Operation"] = str(op.id)
    response.headers["X-Studio-Artifact"] = str(artifact.id)
    return response
