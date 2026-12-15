"""Admission and reads for durable Studio documents. Page records stay server-side."""
from __future__ import annotations

import base64
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import func, select, update

from models.sql.presentation import PresentationModel, PresentationVersion
from models.sql.workspace import WorkspaceOperation
from models.workspace import WorkspaceBootstrapRequest
from services.authored_canvas import merge_presentation_canvas
from services.database import async_session_maker
from services.document_canvas import parse_canvas_metadata
from services.presentation_profile_persistence import stamp_presentation_profile
from services.workspace_service import bootstrap_workspace
from utils.datetime_utils import get_current_utc_datetime

from .assets import pack_record, preview_png, save_source, unpack_record
from .documents import StudioDocument, StudioPage, get_document, recent_documents

KIND = "studio.compose"
TERMINAL_FAILURES = {"failed", "cancelled", "deadline_exceeded", "dead_letter"}
_PREMIUM_HELD = ("reserved", "rejected")
_PREMIUM_HELD_MESSAGE = "이미 예약되거나 거절된 프리미엄 요청은 중복 호출을 막기 위해 다시 보내지 않습니다."


def empty_usage():
    return {"model": None, "calls": 0, "input_tokens": 0, "output_tokens": 0, "elapsed_ms": 0}


async def new_document(session, scope, title, count, kind, *, canvas=None, settings=None):
    theme = {"mode": "svg", "svg": {}}
    if canvas:
        theme = merge_presentation_canvas(theme, canvas)
    deck = PresentationModel(
        owner_id=scope[0], title=title, content=title, language="ko", n_slides=count,
        version=PresentationVersion.V1_STANDARD.value, mode="svg", theme=theme,
        lifecycle_status="staging", revision=0)
    stamp_presentation_profile(deck)
    session.add(deck)
    await session.flush()
    doc = StudioDocument(id=deck.id, owner_id=scope[0], tenant_id=scope[1], kind=kind,
                         title=title, canvas=canvas, settings=settings or {}, usage=empty_usage())
    session.add(doc)
    await session.flush()
    return doc


async def _enqueue(session, doc):
    # Only an operation linked under this document's lock can read or publish pages.
    _, _, op, _ = await bootstrap_workspace(
        session, presentation_id=doc.id, commit=False,
        request=WorkspaceBootstrapRequest(idempotency_key=str(uuid4()), prompt="Studio 문서 만들기",
            operation_type=KIND, expected_revision=0))
    op.max_attempts = 3
    doc.state, doc.operation_id = "queued", op.id
    doc.updated_at = get_current_utc_datetime()


async def create_source(scope, path, title, canvas, settings, numbers, *, font_binding=None):
    async with async_session_maker.begin() as session:
        doc = await new_document(session, scope, title, len(numbers), "source",
                                 canvas=canvas, settings=settings)
        await _enqueue(session, doc)
        if font_binding is not None:
            from .source_fonts import store_binding
            ref = await store_binding(session, scope, doc.operation_id, font_binding)
            doc.settings = {**doc.settings, "body_fonts_ref": ref}
        doc.source_ref = await save_source(session, scope, doc.operation_id, path)
        session.add_all(StudioPage(document_id=doc.id, position=i, number=n)
                        for i, n in enumerate(numbers))
    return doc.ticket


async def save_editor(scope, results, usage):
    async with async_session_maker.begin() as session:
        doc = await new_document(session, scope, results[0]["page"]["title"], len(results), "editor")
        for index, slide in enumerate(results):
            record = {key: slide[key] for key in ("svg", "page", "selected")}
            session.add(StudioPage(document_id=doc.id, position=index, number=index + 1,
                state="ready", record=await pack_record(session, scope, None, record)))
        doc.state, doc.usage = "ready", usage
    return doc.ticket


async def editor_artwork(scope, ticket, ids):
    if not ticket or not ids:
        return {}
    async with async_session_maker() as session:
        doc = await get_document(session, scope, ticket=ticket)
        if not doc or doc.kind != "editor":
            return {}
        records = await session.scalars(select(StudioPage.record).where(
            StudioPage.document_id == doc.id,
            StudioPage.record["page"]["id"].as_string().in_(ids)))
        return {r["page"]["id"]: await unpack_record(session, scope, r) for r in records}


async def _source(session, scope, ticket, *, lock=False):
    doc = await get_document(session, scope, ticket=ticket, lock=lock)
    if not doc or doc.kind != "source":
        raise HTTPException(404, "문서를 찾을 수 없습니다.")
    return doc


async def _operation_state(session, doc):
    return await session.scalar(select(WorkspaceOperation.state).where(
        WorkspaceOperation.id == doc.operation_id, WorkspaceOperation.kind == KIND,
        WorkspaceOperation.presentation_id == doc.id, WorkspaceOperation.owner_id == doc.owner_id))


async def _state(session, doc, operation_state):
    if doc.state in {"failed", "partial"} and operation_state in {"running", "cancelling"}:
        return "running"
    if doc.state in {"running", "queued"} and (not operation_state or
            operation_state in TERMINAL_FAILURES or operation_state == "succeeded"):
        # The worker can settle the document between the document and operation reads.
        previous = doc.operation_id
        await session.refresh(doc, attribute_names=["state", "operation_id", "usage", "updated_at"])
        if doc.operation_id == previous and doc.state in {"queued", "running"}:
            return "failed"
    return doc.state


async def retry_document(scope, ticket):
    async with async_session_maker.begin() as session:
        doc = await _source(session, scope, ticket, lock=True)
        op_state = await _operation_state(session, doc)
        if (op_state not in TERMINAL_FAILURES | {"succeeded"}
                or await _state(session, doc, op_state) not in {"partial", "failed"}):
            raise HTTPException(409, "진행 중이거나 완료된 문서입니다.")
        # A reservation may have reached the provider even if the worker lost
        # its lease. Keep the original plan, usage and failure evidence intact.
        unfinished = (StudioPage.document_id == doc.id, StudioPage.state != "ready")
        rows = (await session.execute(select(
            StudioPage.position, StudioPage.plan["premium_state"].as_string()
        ).where(*unfinished))).all()
        held = [position for position, state in rows if state in _PREMIUM_HELD]
        if held:
            if len(held) == len(rows):
                raise HTTPException(409, _PREMIUM_HELD_MESSAGE)
            # Interrupted reservations may still be pending. Keep them out of
            # the new worker's pending queue while retrying independent pages.
            await session.execute(update(StudioPage).where(
                StudioPage.document_id == doc.id, StudioPage.position.in_(held),
                StudioPage.state == "pending",
            ).values(state="failed", error=func.coalesce(StudioPage.error, _PREMIUM_HELD_MESSAGE)))
            unfinished += (StudioPage.position.not_in(held),)
        await session.execute(update(StudioPage).where(*unfinished).values(state="pending", error=None))
        await _enqueue(session, doc)


async def history(scope):
    async with async_session_maker() as session:
        docs = await recent_documents(session, scope)
        if not docs:
            return []
        counts = {key: (total, ready) for key, total, ready in (await session.execute(
            select(StudioPage.document_id, func.count(), func.count().filter(StudioPage.state == "ready"))
            .where(StudioPage.document_id.in_([d.id for d in docs])).group_by(StudioPage.document_id)))}
        states = dict((await session.execute(select(WorkspaceOperation.id, WorkspaceOperation.state)
            .where(WorkspaceOperation.id.in_([d.operation_id for d in docs]),
                   WorkspaceOperation.owner_id == scope[0], WorkspaceOperation.kind == KIND))).all())
        return [{"ticket": d.ticket, "title": d.title, "state": await _state(session, d, states.get(d.operation_id)),
                 "edited_page": d.settings.get("edited_page"),
                 "premium_page": d.settings.get("premium_page"),
                 "count": counts[d.id][0], "ready": counts[d.id][1], "updated_at": d.updated_at}
                for d in docs if d.id in counts]


def _summary(number, state, plan, error, canvas, *, interrupted=False):
    from .premium_balance import has_open_space
    from .premium_edit import editable_targets
    if interrupted and state == "pending":
        state = "failed"
        if (plan or {}).get("premium_state") in _PREMIUM_HELD:
            error = error or _PREMIUM_HELD_MESSAGE
        else:
            error = "생성이 중단됐습니다. 완료된 페이지를 유지한 채 다시 시도할 수 있습니다."
    return dict(number=number, state=state, role=(plan or {}).get("role"), route=(plan or {}).get("route"),
                premium_editable=state == "ready" and bool(editable_targets(plan)),
                premium_balance_available=state == "ready" and has_open_space(plan),
                headline=(plan or {}).get("headline"), error=error,
                width=canvas.width_px, height=canvas.height_px)


async def status(scope, ticket):
    async with async_session_maker() as session:
        doc = await _source(session, scope, ticket)
        cv = parse_canvas_metadata(doc.canvas)
        op_state = await _operation_state(session, doc)
        state = await _state(session, doc, op_state)
        pages = await session.execute(select(StudioPage.number, StudioPage.state, StudioPage.plan,
            StudioPage.error).where(StudioPage.document_id == doc.id).order_by(StudioPage.position))
        return dict(ticket=ticket, title=doc.title, state=state,
                    template_pin=doc.settings.get("template_pin"), variant=doc.settings.get("variant", "legacy"),
                    edited_page=doc.settings.get("edited_page"),
                    premium_page=doc.settings.get("premium_page"),
                    premium_pages=doc.settings.get("premium_pages", []),
                    premium_strategy=doc.settings.get("premium_strategy"),
                    parent_ticket=doc.settings.get("parent_ticket"),
                    frame_policy=(doc.settings.get("theme") or {}).get("frame_policy", "theme"),
                    body_layout=(doc.settings.get("theme") or {}).get("body_layout"),
                    frame_colors=((doc.settings.get("theme") or {}).get("schema_version") == "studio-source-design/v5"
                                  or (doc.settings.get("theme") or {}).get("frame_colors") is True),
                    supplemental_fonts=bool(doc.settings.get("body_fonts_ref")),
                    usage=doc.usage,
                    slides=[_summary(*row, cv, interrupted=state == "failed") for row in pages])


async def slide_view(scope, ticket, number, *, preview=False):
    async with async_session_maker() as session:
        doc = await _source(session, scope, ticket)
        page = await session.scalar(select(StudioPage).where(
            StudioPage.document_id == doc.id, StudioPage.number == number))
        if page is None:
            raise HTTPException(404, "해당 쪽을 찾을 수 없습니다.")
        if page.state != "ready":
            raise HTTPException(409, "미리보기 준비가 완료되지 않았습니다.")
        image = await preview_png(session, scope, page.record) if preview else None
        view = _summary(page.number, page.state, page.plan, page.error, parse_canvas_metadata(doc.canvas))
        if image is not None:
            return {**view, "preview_png": base64.b64encode(image).decode("ascii")}
        record = await unpack_record(session, scope, page.record)
        return {**view, "svg": record["svg"]}
