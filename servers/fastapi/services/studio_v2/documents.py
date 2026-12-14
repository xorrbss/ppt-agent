"""Scoped Studio lookups. Callers own the transaction and all writes."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from models.sql.presentation import PresentationModel
from models.sql.studio_v2 import StudioDocument, StudioPage

__all__ = [
    "StudioDocument",
    "StudioPage",
    "get_document",
    "get_page",
    "list_pages",
    "recent_documents",
]

_Scope = tuple[UUID, str | None]


def _documents(scope: _Scope):
    owner_id, tenant_id = scope
    return select(StudioDocument).where(
        StudioDocument.owner_id == owner_id,
        StudioDocument.tenant_id == tenant_id,
        StudioDocument.id.in_(select(PresentationModel.id).where(
            PresentationModel.owner_id == owner_id,
            PresentationModel.lifecycle_status.in_(("staging", "published")),
        )),
    )


async def get_document(
    session: AsyncSession,
    scope: _Scope,
    *,
    ticket: str | None = None,
    document_id: UUID | None = None,
    lock: bool = False,
) -> StudioDocument | None:
    if ticket is None and document_id is None:
        return None
    query = _documents(scope)
    if ticket is not None:
        query = query.where(StudioDocument.ticket == ticket)
    if document_id is not None:
        query = query.where(StudioDocument.id == document_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return (await session.scalars(query)).one_or_none()


async def list_pages(
    session: AsyncSession, doc: StudioDocument, *, records: bool = False
) -> list[StudioPage]:
    query = (
        select(StudioPage)
        .where(StudioPage.document_id == doc.id)
        .order_by(StudioPage.position)
    )
    if not records:
        query = query.options(defer(StudioPage.record), defer(StudioPage.plan))
    return list(await session.scalars(query))


async def get_page(
    session: AsyncSession, doc: StudioDocument, position: int
) -> StudioPage | None:
    query = select(StudioPage).where(
        StudioPage.document_id == doc.id, StudioPage.position == position
    )
    return (await session.scalars(query)).one_or_none()


async def recent_documents(
    session: AsyncSession, scope: _Scope, limit: int = 20
) -> list[StudioDocument]:
    query = (
        _documents(scope)
        .where(StudioDocument.kind == "source")
        .order_by(StudioDocument.updated_at.desc(), StudioDocument.id.desc())
        .limit(max(0, limit))
    )
    return list(await session.scalars(query))
