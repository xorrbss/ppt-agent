"""Keep independent generation writers outside the caller's unit of work."""

from contextlib import asynccontextmanager
from copy import deepcopy

from sqlalchemy import event, inspect
from sqlalchemy.ext.asyncio import AsyncSession


def mirror_detached_checkpoint(owner, **values):
    """Mirror committed results only into a snapshot, never another session."""
    state = inspect(owner, raiseerr=False)
    if state is not None and state.session is not None:
        return
    for name, value in values.items():
        setattr(owner, name, deepcopy(value))


def _job_snapshot(job):
    state = inspect(job, raiseerr=False)
    if state is None:
        return deepcopy(job)
    # A fresh mapped instance must not copy InstanceState's owner reference.
    snapshot = type(job)(**{column.key: deepcopy(getattr(job, column.key))
                            for column in state.mapper.column_attrs})
    if hasattr(job, "_workspace_fencing_token"):
        snapshot._workspace_fencing_token = job._workspace_fencing_token
    return snapshot


@asynccontextmanager
async def independent_generation(session, job, *, session_maker=None, owned_job=None):
    """Release preparation reads and prohibit outer transactions until publish.

    Retain the caller's identity map (including its status object), but give
    header/page writers a separate job snapshot. When authority hooks are
    supplied, copy its committed, fenced inputs after releasing caller reads.
    Never commit or discard an unacknowledged pending write to start page work.
    """
    if not isinstance(session, AsyncSession):
        # Non-database callers and page-loop harnesses have no transaction.
        yield job
        return
    if session.new or session.dirty or session.deleted:
        await session.rollback()
        raise RuntimeError("svg_generation_outer_session_has_pending_writes")
    snapshot = _job_snapshot(job)
    await session.rollback()
    if snapshot is not None and session_maker is not None and owned_job is not None:
        # Preparation pins inputs in independent transactions. Re-read their
        # committed authority rather than copying the caller's stale columns.
        async with session_maker() as authority_session:
            current = await owned_job(authority_session, snapshot.id, snapshot.attempt_token,
                fencing_token=getattr(snapshot, "_workspace_fencing_token", None))
            if (current.id != snapshot.id or current.attempt_token != snapshot.attempt_token
                    or current.presentation_id != snapshot.presentation_id
                    or current.workspace_operation_id != snapshot.workspace_operation_id):
                raise RuntimeError("svg_generation_job_scope_conflict")
            refreshed = _job_snapshot(current)
            if hasattr(snapshot, "_workspace_fencing_token"):
                refreshed._workspace_fencing_token = snapshot._workspace_fencing_token
            await authority_session.commit()
            snapshot = refreshed
    previous = session.sync_session.autobegin
    session.sync_session.autobegin = False

    def reject_transaction(*_args):
        raise RuntimeError("svg_generation_outer_transaction_forbidden")

    event.listen(session.sync_session, "after_transaction_create", reject_transaction)
    try:
        yield snapshot
    finally:
        event.remove(session.sync_session, "after_transaction_create", reject_transaction)
        await session.rollback()
        session.sync_session.autobegin = previous
