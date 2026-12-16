"""On-demand, owner-scoped readback of generation telemetry. No provider calls."""
from sqlalchemy import select

from models.sql.presentation_generation_job import PresentationGenerationJob as Job
from models.sql.provider_usage_receipt import ProviderUsageReceipt as Usage
from models.sql.workspace import WorkspaceOperation as Operation


def _total(rows, key):
    if not rows or any(row[key] is None for row in rows):
        return None
    return sum(row[key] for row in rows)


def _followups(rows):
    """Subtotals of the same receipts, not extra charges on top of the total."""
    result = []
    for kind in ("recovery", "retry", "resume"):
        group = [r for r in rows if r["retry_class"] == kind]
        if not group:
            continue
        measured = all(r["usage_state"] == "reported" for r in group)
        result.append({
            "kind": kind,
            "requests": _total(group, "request_count"),
            "inputTokens": _total(group, "input_tokens") if measured else None,
            "outputTokens": _total(group, "output_tokens") if measured else None,
            "reportedUsdMicros": _total(group, "reported_cost_microunits"),
        })
    return result


async def generation_metrics(session, presentation_id, owner_scope):
    operation = await session.scalar(
        select(Operation)
        .where(
            Operation.presentation_id == presentation_id,
            Operation.kind == "presentation.generate",
            Operation.owner_scope == owner_scope,
        )
        .order_by(Operation.anchor_position.asc(), Operation.created_at.asc())
        .limit(1)
    )
    if operation is None:
        return {"available": False}

    usage = await session.execute(
        select(
            Usage.provider, Usage.model, Usage.usage_state, Usage.request_count, Usage.retry_class,
            Usage.input_tokens, Usage.output_tokens, Usage.cached_tokens,
            Usage.estimated_cost_microunits, Usage.reported_cost_microunits,
        )
        .join(Job, Job.id == Usage.job_id)
        .where(
            Job.presentation_id == presentation_id,
            Job.workspace_operation_id == operation.id,
        )
    )
    rows = usage.mappings().all()
    measured = bool(rows) and all(r["usage_state"] == "reported" for r in rows)
    start, end = operation.started_at, operation.completed_at
    seconds = (end - start).total_seconds() if start and end and end >= start else None
    return {
        "available": True,
        "elapsedSeconds": round(seconds, 1) if seconds is not None else None,
        "retries": operation.retry_count,
        "requests": _total(rows, "request_count"),
        "followups": _followups(rows),
        "models": sorted({r["provider"] + " / " + r["model"] for r in rows}),
        "inputTokens": _total(rows, "input_tokens") if measured else None,
        "outputTokens": _total(rows, "output_tokens") if measured else None,
        "cachedTokens": _total(rows, "cached_tokens") if measured else None,
        "estimatedUsdMicros": _total(rows, "estimated_cost_microunits"),
        "reportedUsdMicros": _total(rows, "reported_cost_microunits"),
    }
