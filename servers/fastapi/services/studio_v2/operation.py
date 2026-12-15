"""Restartable source composition on the existing generation controller."""
from __future__ import annotations

import asyncio
import time
from io import BytesIO

from pptx import Presentation
from sqlalchemy import or_, select

from models.sql.workspace import WorkspaceOperation
from services.database import async_session_maker
from services.workspace_operation_handler_registry import (
    NonRetryableWorkspaceOperationError, WorkspaceOperationLeaseLost, WorkspaceOperationResult,
)
from utils.datetime_utils import get_current_utc_datetime
from utils.owner_context import get_current_tenant_id

from .art_direction import FEATURES, finish_plan, page_role
from .assets import pack_record, read_source
from .composition import compose
from .director import direct_pages
from .documents import StudioPage, get_document, get_page
from .jobs import KIND
from .publication import measured_content
from .source_preview import _render
from .source_reader import read_deck_pages
from .source_theme import EDITORIAL_LAYOUTS, restore_frames, restore_theme

# These windows bound concurrent browser renders and AI context, not the document.
_WINDOW = 6
_PARALLEL = 2


async def _fenced_document(session, claim, scope):
    now = get_current_utc_datetime()
    lease = await session.scalar(select(WorkspaceOperation.id).where(
        WorkspaceOperation.id == claim.operation_id, WorkspaceOperation.owner_id == scope[0],
        WorkspaceOperation.presentation_id == claim.presentation_id, WorkspaceOperation.kind == KIND,
        WorkspaceOperation.attempt_token == claim.attempt_token,
        WorkspaceOperation.fencing_token == claim.fencing_token, WorkspaceOperation.state == "running",
        WorkspaceOperation.cancel_requested_at.is_(None), WorkspaceOperation.lease_expires_at > now,
        or_(WorkspaceOperation.deadline_at.is_(None), WorkspaceOperation.deadline_at > now),
    ).with_for_update())
    if not lease:
        raise WorkspaceOperationLeaseLost()
    doc = await get_document(session, scope, document_id=claim.presentation_id, lock=True)
    if not doc or doc.kind != "source" or doc.operation_id != claim.operation_id:
        raise NonRetryableWorkspaceOperationError("studio_document_unbound")
    return doc


def _usage(previous, delta, elapsed):
    result = {**previous, "elapsed_ms": elapsed}
    if delta:
        result["model"] = delta["model"] or previous.get("model")
        for k in ("calls", "input_tokens", "output_tokens"):
            a, b = previous.get(k, 0), delta[k]
            result[k] = a + b if a is not None and b is not None else None
    return result


def _read_window(presentation, rows, overlays=None, revision=None, *, text_runs=False):
    inputs, failures = {}, {}
    for pos, number, plan in rows:
        try:
            raw = read_deck_pages(presentation, [number], text_runs=text_runs)[0]
            original = raw
            if overlays:
                from .source_revisions import replay
                raw = replay(raw, overlays, revision)
            if plan and "premium_edit_base" in plan:
                from .premium_edit import bind_edits
                raw = bind_edits(original, raw, plan)
            # Reject malformed layouts before a shared planning request can fail its peers.
            raw["role"] = page_role(raw, compose(raw))
            inputs[pos] = raw
        except (ValueError, KeyError, TypeError, IndexError, ArithmeticError, AttributeError, NotImplementedError):
            failures[pos] = "원본의 구성 요소를 읽을 수 없습니다."
    return inputs, failures


async def _compose_page(raw, plan, settings, theme, canvas, *, frames=None, index=0, total=1):
    try:
        records, _, actual = await asyncio.to_thread(
            _render, [raw], [plan], settings["brand"], theme, frames=frames,
            start_index=index, total=total,
        )
        if actual != canvas:
            raise ValueError("studio_canvas_changed")
        record = records[0]
        record["content"] = await measured_content(record, canvas)
        layer = plan.get("premium_layer") or {}
        if layer.get("free_layout") is True:
            from .premium_request import verify_composition
            await asyncio.to_thread(verify_composition, record, layer, edited=raw.get("premium_text_edits", {}))
        if "registered_binding" in record:
            raise ValueError("studio_frame_not_measured")
        # Content now contains verified native declarations. Do not persist
        # a second full SVG or a mutable copy of the converter input.
        bound = record.pop("bound")
        for key in ("image_derivatives", "backdrop_placements"):
            if bound.get(key):
                record[key] = bound[key]
        return record, None
    except (ValueError, TypeError, IndexError, KeyError, ArithmeticError) as error:
        message = {
            "studio_frame_role_unavailable": "등록한 템플릿에 이 페이지 유형의 승인된 프레임이 없습니다.",
            "studio_frame_brand_conflict": "프레임의 고정 문구에 입력한 브랜드가 없습니다. 등록본을 그대로 쓰려면 브랜드를 비워 주세요.",
            "studio_frame_shared_missing": "등록본에 구분 페이지에 쓸 공용 본문 프레임이 지정되지 않았습니다.",
            "studio_frame_shared_invalid": "공용 본문 프레임의 지정과 승인된 프레임이 일치하지 않습니다.",
            "studio_frame_role_unsupported": "선택한 배치 버전에서 지원하지 않는 페이지 유형입니다.",
            "studio_frame_title_ambiguous": "대표 제목을 구분할 수 없어 이 페이지를 보류했습니다.",
            "studio_layout_rejected": "배치 검사에서 글자 크기 또는 겹침 문제가 발견됐습니다.",
            "studio_native_rejected": "편집 가능한 표·차트 변환을 확인해 주세요.",
            "studio_premium_collision": "재구성한 문구가 다른 개체와 겹쳐 이 페이지를 보류했습니다.",
            "studio_premium_paint_changed": "실제 글꼴로 표시한 위치가 설계 범위를 벗어났습니다.",
            "studio_premium_edit_fit": "수정 문구가 기존 문단 영역을 벗어납니다. 이전 버전에서 길이나 줄 수를 조정하세요.",
        }.get(str(error), "이 페이지의 도형과 텍스트 배치를 확인해 주세요.")
        if frames is not None:
            code = str(error)
            reason = code if code.isascii() and code.isidentifier() and len(code) <= 72 else "studio_frame_layout"
            message = f"{message} ({reason})"
        return None, message


class StudioCompositionHandler:
    async def execute(self, context):
        claim = context.claim
        scope = (claim.owner_id, get_current_tenant_id())
        start = time.monotonic()
        async with async_session_maker.begin() as session:
            doc = await _fenced_document(session, claim, scope)
            if doc.state in {"ready", "partial", "failed"}:
                return WorkspaceOperationResult(payload={"state": doc.state})
            doc.state = "running"
            canvas, settings, ref = doc.canvas, doc.settings, doc.source_ref
            elapsed = doc.usage.get("elapsed_ms", 0)
            rows = (await session.execute(select(StudioPage.position, StudioPage.number,
                StudioPage.plan, StudioPage.state).where(StudioPage.document_id == doc.id)
                .order_by(StudioPage.position))).all()
        total = len(rows)
        if not rows or not ref:
            raise NonRetryableWorkspaceOperationError("studio_document_unbound")
        todo = [(p, n, plan) for p, n, plan, state in rows if state == "pending"]
        done = total - len(todo)
        from fastapi import HTTPException
        try:
            theme = restore_theme(settings)
            async with async_session_maker() as session:
                frames = await restore_frames(session, settings, theme,
                                              numbers=[r[1] for r in rows], canvas=canvas, scope=scope)
        except (ValueError, HTTPException) as error:
            if isinstance(error, HTTPException) and error.status_code >= 500:
                raise
            raise NonRetryableWorkspaceOperationError("studio_theme_unbound") from None
        async with async_session_maker() as session:
            source = await read_source(session, scope, ref)
        overlays = settings.get("source_edits")
        revision = None
        if overlays:
            from hashlib import sha256
            from .source_edits import source_revision
            revision = source_revision(claim.presentation_id, sha256(source).hexdigest(), [r[1] for r in rows])
        presentation = await asyncio.to_thread(Presentation, BytesIO(source))
        del source

        def duration():
            return elapsed + round(1000 * (time.monotonic() - start))

        for offset in range(0, len(todo), _WINDOW):
            await context.raise_if_cancelled()
            window = todo[offset:offset + _WINDOW]
            inputs, errors = await asyncio.to_thread(
                _read_window, presentation, window, overlays, revision,
                text_runs=getattr(theme, "body_layout", None) in EDITORIAL_LAYOUTS,
            )
            plans = {p: plan for p, _, plan in window if plan and p in inputs}
            pending = [p for p in inputs if p not in plans]
            if pending:
                try:
                    variant = settings.get("variant", "template")
                    active = [p for p in pending if inputs[p]["role"] not in FEATURES]
                    generated, delta = [], None
                    if active:
                        generated, delta = await direct_pages(
                            [inputs[p] for p in active], settings["mode"], user_id=str(scope[0]))
                    choices = dict(zip(active, generated, strict=True))
                except ValueError as error:
                    # Never silently replace a requested AI plan with engine output.
                    # Stop additional provider calls after an unavailable response.
                    if str(error) == "studio_astra_low_unavailable":
                        raise NonRetryableWorkspaceOperationError("studio_astra_low_unavailable") from error
                    errors.update({p: "자동 디자인 설계를 확인하지 못했습니다." for p in pending})
                else:
                    for p in pending:
                        plan = choices.get(p, dict(headline=None, focus=None, flow=False, route="engine"))
                        plans[p] = finish_plan(plan, inputs[p]["role"], variant)
                    async with async_session_maker.begin() as session:
                        doc = await _fenced_document(session, claim, scope)
                        for pos in pending:
                            page = await get_page(session, doc, pos)
                            page.plan = plans[pos]
                        doc.usage = _usage(doc.usage, delta, duration())

            for pos, plan in list(plans.items()):
                if "premium_state" not in plan:
                    continue
                from .premium_request import design_page

                try:
                    plans[pos] = await design_page(context, scope, pos, inputs[pos], plan,
                                                   settings, theme, frames, duration)
                except ValueError as error:
                    errors[pos] = {
                        "studio_premium_no_free_space": "본문에 새 벡터를 그릴 여백이 없습니다.",
                        "studio_premium_layout_ambiguous": "여러 번 표시된 문구의 위치를 구분할 수 없습니다.",
                        "studio_premium_layout_unavailable": "재구성할 독립 문구가 두 개 미만입니다. 모델을 호출하지 않았습니다.",
                        "studio_premium_design_rejected": "두 안에서 안전한 구성을 고르지 못해 이전 버전을 유지합니다.",
                        "studio_premium_base_changed": "검증된 원본과 현재 배치가 일치하지 않습니다.",
                        "studio_astra_low_unavailable": "모델 응답을 확인하지 못했습니다. 중복 요청은 보내지 않습니다.",
                    }.get(str(error), "프리미엄 디자인을 검증하지 못해 이전 버전을 유지합니다.")

            for first in range(0, len(window), _PARALLEL):
                await context.raise_if_cancelled()
                group = window[first:first + _PARALLEL]
                valid = [p for p, _, _ in group if p not in errors]
                results = dict(zip(valid, await asyncio.gather(*(
                    _compose_page(inputs[p], plans[p], settings, theme, canvas,
                                  frames=frames, index=p, total=total) for p in valid
                )), strict=True))
                for pos, _, _ in group:
                    record, error = results.get(pos, (None, errors.get(pos)))
                    async with async_session_maker.begin() as session:
                        packed = await pack_record(session, scope, claim.operation_id, record) if record else None
                        doc = await _fenced_document(session, claim, scope)
                        page = await get_page(session, doc, pos)
                        if page.state != "pending":
                            raise WorkspaceOperationLeaseLost()
                        page.record, page.error = packed, error
                        page.state = "ready" if record else "failed"
                        doc.usage = _usage(doc.usage, None, duration())
                    done += 1
                await context.progress(stage="studio-compose", current=done, total=total,
                                       percent=min(99, int(100 * done / total)))
        async with async_session_maker.begin() as session:
            doc = await _fenced_document(session, claim, scope)
            states = list(await session.scalars(select(StudioPage.state).where(StudioPage.document_id == doc.id)))
            ready = states.count("ready")
            doc.state = "ready" if ready == total else "partial" if ready else "failed"
            doc.usage = _usage(doc.usage, None, duration())
            return WorkspaceOperationResult(payload={"state": doc.state, "ready": ready, "total": total})
