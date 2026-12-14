"""Add Studio V2 document and page persistence."""

from alembic import op
import sqlalchemy as sa


revision = "b84fc3691d27"
down_revision = "a9d1f3b5c7e0"
branch_labels = None
depends_on = None


def _enable_principal_access(table: str, predicate: str) -> None:
    op.execute(f'ALTER TABLE "{table}" ENABLE ROW LEVEL SECURITY')
    op.execute(f'ALTER TABLE "{table}" FORCE ROW LEVEL SECURITY')
    op.execute(
        f'CREATE POLICY studio_principal ON "{table}" FOR ALL '
        f"USING ({predicate}) WITH CHECK ({predicate})"
    )
    op.execute(
        f'CREATE POLICY studio_controller ON "{table}" FOR ALL '
        "TO presenton_public_controller USING (true) WITH CHECK (true)"
    )
    op.execute(
        f'GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE "{table}" '
        "TO presenton_public_api, presenton_public_controller"
    )


def upgrade() -> None:
    op.create_table(
        "studio_v2_documents",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("ticket", sa.String(43), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.String(128), nullable=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False, server_default="queued"),
        sa.Column("canvas", sa.JSON(), nullable=True),
        sa.Column("settings", sa.JSON(), nullable=False),
        sa.Column("source_ref", sa.JSON(), nullable=True),
        sa.Column("usage", sa.JSON(), nullable=False),
        sa.Column("operation_id", sa.Uuid(), nullable=True),
        sa.Column("export_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["id"], ["presentations.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("ticket", name="uq_studio_v2_documents_ticket"),
        sa.CheckConstraint("length(ticket) = 43", name="ck_studio_v2_documents_ticket"),
        sa.CheckConstraint("kind IN ('source', 'editor')", name="ck_studio_v2_documents_kind"),
        sa.CheckConstraint(
            "state IN ('queued', 'running', 'ready', 'partial', 'failed')",
            name="ck_studio_v2_documents_state",
        ),
    )
    op.create_index(
        "ix_studio_v2_documents_recent",
        "studio_v2_documents",
        ["owner_id", "tenant_id", "kind", "updated_at", "id"],
    )
    op.create_table(
        "studio_v2_pages",
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("plan", sa.JSON(), nullable=True),
        sa.Column("record", sa.JSON(), nullable=True),
        sa.Column("error", sa.String(), nullable=True),
        sa.PrimaryKeyConstraint("document_id", "position"),
        sa.ForeignKeyConstraint(["document_id"], ["studio_v2_documents.id"], ondelete="CASCADE"),
        sa.CheckConstraint("position >= 0", name="ck_studio_v2_pages_position"),
        sa.CheckConstraint(
            "state IN ('pending', 'ready', 'failed')", name="ck_studio_v2_pages_state"
        ),
    )
    if op.get_bind().dialect.name == "postgresql":
        # The transaction principal stores an absent tenant as the empty string.
        _enable_principal_access(
            "studio_v2_documents",
            "owner_id::text = current_setting('presenton.owner_id', true) "
            "AND tenant_id IS NOT DISTINCT FROM "
            "NULLIF(current_setting('presenton.tenant_id', true), '')",
        )
        # The document policy also governs access to its page payloads.
        _enable_principal_access(
            "studio_v2_pages",
            "EXISTS (SELECT 1 FROM studio_v2_documents AS d "
            "WHERE d.id = studio_v2_pages.document_id)",
        )


def downgrade() -> None:
    op.drop_table("studio_v2_pages")
    op.drop_table("studio_v2_documents")
