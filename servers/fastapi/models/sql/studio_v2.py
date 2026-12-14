"""Persistent Studio documents and their ordered page payloads."""

from datetime import datetime
from secrets import token_urlsafe
from uuid import UUID

from sqlalchemy import (
    JSON,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlmodel import Field, SQLModel

from utils.datetime_utils import get_current_utc_datetime


class StudioDocument(SQLModel, table=True):
    __tablename__ = "studio_v2_documents"
    __table_args__ = (
        UniqueConstraint("ticket", name="uq_studio_v2_documents_ticket"),
        CheckConstraint("length(ticket) = 43", name="ck_studio_v2_documents_ticket"),
        CheckConstraint("kind IN ('source', 'editor')", name="ck_studio_v2_documents_kind"),
        CheckConstraint(
            "state IN ('queued', 'running', 'ready', 'partial', 'failed')",
            name="ck_studio_v2_documents_state",
        ),
        Index(
            "ix_studio_v2_documents_recent",
            "owner_id", "tenant_id", "kind", "updated_at", "id",
        ),
    )

    id: UUID = Field(
        sa_column=Column(
            Uuid, ForeignKey("presentations.id", ondelete="CASCADE"), primary_key=True
        )
    )
    ticket: str = Field(default_factory=lambda: token_urlsafe(32), max_length=43)
    owner_id: UUID
    tenant_id: str | None = Field(default=None, max_length=128)
    kind: str = Field(max_length=16)
    title: str
    state: str = Field(
        default="queued",
        sa_column=Column(String(16), nullable=False, server_default="queued"),
    )
    canvas: dict | None = Field(default=None, sa_column=Column(JSON(none_as_null=True)))
    settings: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    source_ref: dict | None = Field(default=None, sa_column=Column(JSON(none_as_null=True)))
    usage: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    operation_id: UUID | None = None
    export_id: UUID | None = None
    created_at: datetime = Field(
        default_factory=get_current_utc_datetime,
        sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()),
    )
    updated_at: datetime = Field(
        default_factory=get_current_utc_datetime,
        sa_column=Column(
            DateTime(timezone=True),
            nullable=False,
            server_default=func.now(),
            onupdate=get_current_utc_datetime,
        ),
    )


class StudioPage(SQLModel, table=True):
    __tablename__ = "studio_v2_pages"
    __table_args__ = (
        CheckConstraint("position >= 0", name="ck_studio_v2_pages_position"),
        CheckConstraint(
            "state IN ('pending', 'ready', 'failed')", name="ck_studio_v2_pages_state"
        ),
    )

    document_id: UUID = Field(
        sa_column=Column(
            Uuid, ForeignKey("studio_v2_documents.id", ondelete="CASCADE"), primary_key=True
        )
    )
    position: int = Field(primary_key=True)
    number: int
    state: str = Field(
        default="pending",
        sa_column=Column(String(16), nullable=False, server_default="pending"),
    )
    plan: dict | None = Field(default=None, sa_column=Column(JSON(none_as_null=True)))
    record: dict | None = Field(default=None, sa_column=Column(JSON(none_as_null=True)))
    error: str | None = None
