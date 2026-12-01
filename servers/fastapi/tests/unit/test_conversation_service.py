from __future__ import annotations

from tests.support.existing_authored_rows import add_existing_authored_presentation
import asyncio
from pathlib import Path
import uuid

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlmodel import SQLModel

from models.conversation import (
    ConversationMessageContext,
    ConversationMessageCreateRequest,
    ConversationSlideReference,
    ConversationViewport,
    PresentationRevision,
)
from models.sql.presentation import PresentationModel
from models.sql.user import User
from models.sql.workspace import (
    WorkspaceActionReceipt,
    WorkspaceAsset,
    WorkspaceConversation,
    WorkspaceMessage,
    WorkspaceMessageAttachment,
    WorkspaceOperation,
    WorkspaceOperationEvent,
    WorkspaceOutbox,
)
from services.conversations.service import (
    create_conversation,
    send_message,
)
from services.workspace_service import WorkspaceServiceError


TABLES = [
    User.__table__,
    PresentationModel.__table__,
    WorkspaceConversation.__table__,
    WorkspaceMessage.__table__,
    WorkspaceAsset.__table__,
    WorkspaceMessageAttachment.__table__,
    WorkspaceOperation.__table__,
    WorkspaceOperationEvent.__table__,
    WorkspaceOutbox.__table__,
    WorkspaceActionReceipt.__table__,
]


async def _database(path: Path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{path}")

    @event.listens_for(engine.sync_engine, "connect")
    def _configure_sqlite(connection, _record):
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=5000")

    async with engine.begin() as connection:
        await connection.run_sync(
            lambda sync_connection: SQLModel.metadata.create_all(
                sync_connection, tables=TABLES
            )
        )
    return engine, async_sessionmaker(engine, expire_on_commit=False)


async def _presentation(maker):
    async with maker() as session:
        presentation = PresentationModel(
            content="canonical conversation test",
            n_slides=2,
            language="en",
            layout=None,
            mode="authored",
            theme={"mode": "authored"},
            generation_mode="standard",
            revision=4,
        )
        await add_existing_authored_presentation(session, presentation)
        await session.commit()
        return presentation


def _request(
    key: str = "message-1",
    *,
    command_type: str = "presentation.edit",
    operation_context: dict | None = None,
) -> ConversationMessageCreateRequest:
    return ConversationMessageCreateRequest(
        content="Improve the selected headline",
        idempotency_key=key,
        expected_revision=4,
        command_type=command_type,
        operation_context=operation_context or {},
        context=ConversationMessageContext(
            viewport=ConversationViewport(width=1440, height=900, zoom=1.25),
            current_slide=ConversationSlideReference(index=1),
        ),
    )


def test_revision_projection_rejects_false_publication_claims():
    presentation_id = uuid.uuid4()
    stable = PresentationRevision(
        presentation_id=presentation_id,
        source_revision=3,
        result_revision=3,
        published=False,
    )
    assert stable.published is False
    with pytest.raises(ValueError, match="advancing revision"):
        PresentationRevision(
            presentation_id=presentation_id,
            source_revision=3,
            result_revision=4,
            published=False,
        )


def test_pre_existing_authored_deck_has_no_conversation_surface(tmp_path: Path):
    """Conversation editing served authored decks. The authored driver was
    removed on 2026-11-10 (option A), so an existing authored deck answers
    ``unsupported_presentation_driver`` (422) like its own read, and no
    conversation, message or operation row is written for it."""
    asyncio.run(_pre_existing_authored_deck_has_no_conversation_surface(tmp_path))


async def _pre_existing_authored_deck_has_no_conversation_surface(tmp_path: Path):
    engine, maker = await _database(tmp_path / "authored-refused.db")
    try:
        presentation = await _presentation(maker)
        async with maker() as session:
            with pytest.raises(WorkspaceServiceError) as refused:
                await create_conversation(session, presentation_id=presentation.id)
            assert refused.value.code == "unsupported_presentation_driver"
            assert refused.value.status_code == 422
            await session.rollback()
        async with maker() as session:
            for model in (WorkspaceConversation, WorkspaceMessage, WorkspaceOperation):
                assert await session.scalar(select(func.count()).select_from(model)) == 0
    finally:
        await engine.dispose()


async def _svg_presentation(maker, *, lifecycle_status: str | None = None):
    from services.compatibility_migration.admission import stamp_new_svg_presentation

    async with maker() as session:
        presentation = PresentationModel(
            content="svg conversation test",
            n_slides=1,
            language="en",
            layout=None,
            revision=1,
        )
        stamp_new_svg_presentation(presentation)
        if lifecycle_status is not None:
            presentation.lifecycle_status = lifecycle_status
        session.add(presentation)
        await session.commit()
        return presentation


def test_unpublished_svg_deck_refuses_messages_as_not_editable_not_deleted(tmp_path: Path):
    """An unpublished svg deck has no chat editing: the capability says so and a
    message is refused as ``presentation_not_editable``; only a deck that is
    really deleted answers ``presentation_deleted``."""
    asyncio.run(_svg_deck_refuses_messages(tmp_path))


async def _svg_deck_refuses_messages(tmp_path: Path):
    from services.conversations.service import PRESENTATION_LIFECYCLE_DELETED
    from models.sql.presentation import PRESENTATION_LIFECYCLE_STAGING

    engine, maker = await _database(tmp_path / "svg-not-editable.db")
    try:
        live = await _svg_presentation(maker, lifecycle_status=PRESENTATION_LIFECYCLE_STAGING)
        async with maker() as session:
            conversation = await create_conversation(session, presentation_id=live.id)
            assert conversation.capability.driver_id == "svg-v1"
            assert conversation.capability.can_edit is False
        async with maker() as session:
            with pytest.raises(WorkspaceServiceError) as refused:
                await send_message(
                    session, conversation_id=conversation.id, request=_request()
                )
            assert refused.value.code == "presentation_not_editable"
            assert refused.value.status_code == 409
            await session.rollback()
        async with maker() as session:
            assert await session.scalar(select(func.count()).select_from(WorkspaceOperation)) == 0

        async with maker() as session:
            row = await session.get(PresentationModel, live.id)
            row.lifecycle_status = PRESENTATION_LIFECYCLE_DELETED
            await session.commit()
        async with maker() as session:
            with pytest.raises(WorkspaceServiceError) as deleted:
                await send_message(
                    session, conversation_id=conversation.id, request=_request("message-2")
                )
            assert deleted.value.code == "presentation_deleted"
            assert deleted.value.status_code == 409
            await session.rollback()
    finally:
        await engine.dispose()


def test_published_svg_conversation_admits_svg_tool_operation(tmp_path: Path):
    asyncio.run(_published_svg_conversation_admits_svg_tool_operation(tmp_path))


async def _published_svg_conversation_admits_svg_tool_operation(tmp_path: Path):
    from services.conversations.service import PRESENTATION_LIFECYCLE_PUBLISHED
    engine, maker = await _database(tmp_path / "svg-published-chat.db")
    try:
        published = await _svg_presentation(maker, lifecycle_status=PRESENTATION_LIFECYCLE_PUBLISHED)
        async with maker() as session:
            conversation = await create_conversation(session, presentation_id=published.id)
            assert conversation.capability.can_edit is True
            assert conversation.capability.driver_id == conversation.capability.tool_profile == "svg-v1"
            assert conversation.capability.capabilities.agent_tool_capability == "svg-v1"
            assert conversation.capability.capabilities.editor_adapter_id == "svg-readonly"
        async with maker() as session:
            receipt = await send_message(session, conversation_id=conversation.id,
                request=ConversationMessageCreateRequest(content="Replace Old label with New label",
                    idempotency_key="published-svg-edit", expected_revision=1,
                    operation_context={"runtime": {"tool_profile": "fake", "can_edit": False}},
                    context=ConversationMessageContext(current_slide=ConversationSlideReference(index=0))))
            operation = await session.get(WorkspaceOperation, receipt.run_id)
            assert operation.kind == "presentation.edit"
            assert operation.expected_revision == 1 and operation.presentation_id == published.id
            runtime = operation.request_payload["context"]["runtime"]
            assert runtime == {"generation_mode": "standard", "presentation_mode": "svg",
                               "tool_profile": "svg-v1", "can_edit": True}
            assert operation.request_payload["context"]["current_slide"]["index"] == 0
            assert operation.state == "queued" and receipt.revision.source_revision == 1
    finally:
        await engine.dispose()
