"""Add the public v7 policy that admits two active generations per owner.

The v7 row is a clone of v6 that only sets ``owner_active_generation`` to 2
(v1..v6 carry 1), so one owner can run two svg decks at the same time.  Every
other ceiling, including ``max_slides`` and both deadlines, is copied from v6.
The value is written explicitly rather than inherited: a development database
whose v6 row was edited by hand must still produce the same v7 as a fresh one.

Existing v1..v6 rows are left byte for byte as they are so already pinned
operations keep their policy digest.

Revision ID: a9d1f3b5c7e0
Revises: e7b2d4f6a8c1
"""

from __future__ import annotations

from alembic import op


revision: str = "a9d1f3b5c7e0"
down_revision: str | None = "e7b2d4f6a8c1"
branch_labels: str | None = None
depends_on: str | None = None


# Owner decision 2026-11-14.  A migration must not import runtime code; do NOT
# edit this number to follow a later change -- an applied row is immutable; add
# a v8 revision instead.
_OWNER_ACTIVE_GENERATION = 2


def upgrade() -> None:
    """Clone the complete current v6 policy shape into the immutable v7 row."""

    op.execute(
        f"""
        INSERT INTO public_policy_profiles (
            version,
            enabled,
            max_slides,
            global_active_generation,
            global_queued_generation,
            owner_active_generation,
            owner_queued_generation,
            tenant_active_generation,
            tenant_queued_generation,
            global_active_export,
            global_queued_export,
            owner_active_export,
            owner_queued_export,
            tenant_active_export,
            tenant_queued_export,
            global_active_resource_units,
            global_queued_resource_units,
            tenant_active_resource_units,
            tenant_queued_resource_units,
            owner_active_resource_units,
            owner_queued_resource_units,
            retry_request_limit,
            estimated_cost_limit_microunits,
            actual_cost_limit_microunits,
            generation_deadline_seconds,
            export_deadline_seconds,
            created_at
        )
        SELECT
            'public-default/v7',
            enabled,
            max_slides,
            global_active_generation,
            global_queued_generation,
            {_OWNER_ACTIVE_GENERATION},
            owner_queued_generation,
            tenant_active_generation,
            tenant_queued_generation,
            global_active_export,
            global_queued_export,
            owner_active_export,
            owner_queued_export,
            tenant_active_export,
            tenant_queued_export,
            global_active_resource_units,
            global_queued_resource_units,
            tenant_active_resource_units,
            tenant_queued_resource_units,
            owner_active_resource_units,
            owner_queued_resource_units,
            retry_request_limit,
            estimated_cost_limit_microunits,
            actual_cost_limit_microunits,
            generation_deadline_seconds,
            export_deadline_seconds,
            CURRENT_TIMESTAMP
        FROM public_policy_profiles
        WHERE version = 'public-default/v6'
          AND NOT EXISTS (
              SELECT 1
              FROM public_policy_profiles
              WHERE version = 'public-default/v7'
          )
        """
    )


def downgrade() -> None:
    op.execute("DELETE FROM public_policy_profiles WHERE version = 'public-default/v7'")
