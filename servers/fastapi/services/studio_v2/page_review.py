"""Serialize a single explicit advisory request per immutable page and measurement."""
from __future__ import annotations

import asyncio

from fastapi import HTTPException
from sqlalchemy import select

from services.database import async_session_maker
from .assets import unpack_record
from .documents import StudioPage
from .jobs import _source
from .quality_review import local_review, review_page


async def inspect_page(scope, ticket, number, *, request_ai=False):
    async with async_session_maker() as session:
        doc = await _source(session, scope, ticket)
        page = await session.scalar(select(StudioPage).where(
            StudioPage.document_id == doc.id, StudioPage.number == number))
        if not page:
            raise HTTPException(404, "페이지를 찾을 수 없습니다.")
        if page.state != "ready" or doc.state != "ready":
            raise HTTPException(409, "문서가 완성되면 검수할 수 있습니다.")
        record = await unpack_record(session, scope, page.record)
    local = await asyncio.to_thread(local_review, record)
    key = f"{number}/{local['schema']}/{local['digest']}"
    async with async_session_maker.begin() as session:
        doc = await _source(session, scope, ticket, lock=request_ai)
        reviews = doc.settings.get("reviews", {})
        saved = reviews.get(key)
        if saved:
            if saved["status"] == "reserved":
                return {**local, "status": "reserved"}
            return {**saved, "reused": True}
        if not request_ai or local["status"] == "unverified":
            return local
        # Never repeat a provider request if the acknowledgement becomes uncertain.
        doc.settings = {**doc.settings, "reviews": {**reviews, key: {"status": "reserved"}}}
    result = await review_page(record, user_id=str(scope[0]))
    async with async_session_maker.begin() as session:
        doc = await _source(session, scope, ticket, lock=True)
        reviews = doc.settings["reviews"]
        if reviews.get(key) != {"status": "reserved"} or result["digest"] != local["digest"]:
            raise HTTPException(409, "검수 대상이 변경됐습니다.")
        doc.settings = {**doc.settings, "reviews": {**reviews, key: result}}
    return result
