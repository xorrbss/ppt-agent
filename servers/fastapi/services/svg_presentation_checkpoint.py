"""Checkpoint payload primitives for durable SVG generation.

Digesting page inputs, persisting/reading rendered PNGs by content hash, and
recovering a page's progress from its durable checkpoint row all live here.

Extracted out of ``svg_presentation_service.py`` (kept at/under the file-size
ratchet); the facade there re-exports every name importers use.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
import json
from pathlib import Path
import re

from sqlalchemy import func, select, update

from models.sql.authored_slide_checkpoint import AuthoredSlideCheckpoint
from services.authored_checkpoint_artifacts import atomic_write, checkpoint_root
from services.authored_checkpoint_fence import owned_job
from services.slide_image_sets import _save_slide_pngs
from services.database import async_session_maker
from services.workspace_public_generation_lifecycle import (
    monotonic_svg_job_stage as _monotonic_authored_job_stage,
)
from utils.datetime_utils import as_utc, get_current_utc_datetime
from utils.hashing import canonical_json_sha256, sha256_hex


def _digest(value: object) -> str:
    return canonical_json_sha256(value, allow_nan=True)


def _preserve_provider_terminal_responses(saved: dict, payload: dict, *, job=None) -> dict:
    """Keep committed terminal evidence when a worker writes its earlier payload."""
    records = saved.get("provider_terminal_responses") or {}
    incoming = payload.get("provider_terminal_responses") or {}
    if not isinstance(records, dict) or not isinstance(incoming, dict):
        raise ValueError("svg_provider_terminal_checkpoint_conflict")
    for key, value in incoming.items():
        current = records.get(key)
        if current == value:
            continue
        if (not isinstance(value, dict) or not isinstance(current, dict)
                or value.get("terminal_event") != "response.created"
                or current.get("terminal_event") != "response.completed"
                or any(value.get(field) != current.get(field) for field in (
                    "schema", "ordinal", "job_id", "operation_id", "attempt_token", "fencing_token", "input_digest"))
                or value.get("response_id") is not None and value.get("response_id") != current.get("response_id")):
            raise ValueError("svg_provider_terminal_checkpoint_conflict")
    if not records:
        return payload
    merged = {**payload, "provider_terminal_responses": deepcopy(records)}
    terminal = records.get(str(payload.get("inflight"))) or {}
    if (job is not None and terminal.get("terminal_event") in {"response.completed", "dispatch.stopped"}
            and terminal.get("job_id") == str(job.id)
            and terminal.get("operation_id") == (
                str(job.workspace_operation_id) if job.workspace_operation_id else None)
            and terminal.get("attempt_token") == job.attempt_token
            and terminal.get("fencing_token") == getattr(job, "_workspace_fencing_token", None)
            and terminal.get("input_digest") == payload.get("input_digest")):
        merged["inflight"] = None
    return merged


async def _require_svg_provider_event_write(session, job, index, event):
    """Recheck the current operation's live authority at the terminal write."""
    if job.workspace_operation_id is None:
        return
    from models.sql.workspace import WorkspaceOperation
    from services.authored_checkpoint_errors import AuthoredStageError
    from utils.owner_context import get_current_owner_id

    now = get_current_utc_datetime()
    result = await session.execute(update(WorkspaceOperation).where(
        WorkspaceOperation.id == job.workspace_operation_id,
        WorkspaceOperation.owner_id == get_current_owner_id(),
        WorkspaceOperation.state == "running",
        WorkspaceOperation.attempt_token == job.attempt_token,
        WorkspaceOperation.fencing_token == getattr(job, "_workspace_fencing_token", None),
        WorkspaceOperation.lease_expires_at > now,
        WorkspaceOperation.deadline_at > now,
        WorkspaceOperation.cancel_requested_at.is_(None),
    ).values(heartbeat_at=WorkspaceOperation.heartbeat_at))
    if result.rowcount != 1:
        raise AuthoredStageError(slide_index=index, stage="author", retryable=False,
            code="svg_provider_completed_checkpoint_authority_expired" if event == "response.completed"
                else "svg_provider_checkpoint_authority_expired")


async def record_svg_provider_event(job, index: int, record: dict) -> dict:
    """Commit a fenced provider terminal response before parsing or rendering it."""
    if job is None or type(index) is not int or index < 0 or (not isinstance(record, dict)):
        raise ValueError('svg_provider_terminal_binding_invalid')
    from utils.provider_overload import safe_provider_diagnostics
    if set(record) - {
        'schema', 'ordinal', 'terminal_event', 'job_id', 'operation_id', 'attempt_token', 'fencing_token',
        'input_digest', 'response_id', 'raw_response', 'output_digest', 'usage', 'diagnostics', 'canonical_text_source',
    }:
        raise ValueError('svg_provider_terminal_binding_invalid')
    ordinal = record.get('ordinal')
    event = record.get('terminal_event')
    if 'canonical_text_source' in record and (
        event != 'response.completed'
        or record['canonical_text_source'] not in ('completed_body', 'completed_stream_deltas', 'completed_empty')
    ):
        raise ValueError('svg_provider_terminal_binding_invalid')
    identity = dict(
        job_id=str(job.id),
        operation_id=str(job.workspace_operation_id) if job.workspace_operation_id is not None else None,
        attempt_token=job.attempt_token, fencing_token=getattr(job, '_workspace_fencing_token', None),
    )
    if (record.get('schema') != 'svg-provider-terminal/v1' or type(ordinal) is not int or ordinal < 1
            or event not in {'response.created', 'response.completed', 'dispatch.stopped'}
            or any(record.get(key) != value for key, value in identity.items())):
        raise ValueError('svg_provider_terminal_binding_invalid')
    response_id = record.get('response_id')
    if (response_id is not None
            and safe_provider_diagnostics(diagnostics={'responseId': response_id}).get('responseId') != response_id):
        raise ValueError('svg_provider_terminal_binding_invalid')
    if event != 'response.completed' and any((key in record for key in ('raw_response', 'output_digest', 'usage'))):
        raise ValueError('svg_provider_terminal_binding_invalid')
    if event == 'dispatch.stopped' and response_id is not None:
        raise ValueError('svg_provider_terminal_binding_invalid')
    if event == 'response.completed':
        raw = record.get('raw_response')
        if (not isinstance(raw, str) or record.get('output_digest') != sha256_hex(raw.encode('utf-8'))
                or not isinstance(record.get('usage'), dict)):
            raise ValueError('svg_provider_terminal_output_invalid')
        if safe_provider_diagnostics(diagnostics={'usage': record['usage']}).get('usage', {}) != record['usage']:
            raise ValueError('svg_provider_terminal_output_invalid')
    value = deepcopy(record)
    if 'diagnostics' in value:
        value['diagnostics'] = safe_provider_diagnostics(diagnostics=value['diagnostics'])
    async with async_session_maker() as session:
        active = await owned_job(
            session, job.id, job.attempt_token, fencing_token=identity['fencing_token'], light=True)
        if active.workspace_operation_id != job.workspace_operation_id:
            raise ValueError('svg_provider_terminal_binding_invalid')
        if job.workspace_operation_id is not None:
            from services.authored_checkpoint_fence import public_checkpoint_binding
            from utils.owner_context import get_current_owner_id, get_current_tenant_id
            binding = await public_checkpoint_binding(
                job.id, job.attempt_token, fencing_token=identity['fencing_token'], session=session)
            if (binding is None or binding[0] != get_current_owner_id() or binding[1] != get_current_tenant_id()
                    or binding[2] != job.workspace_operation_id):
                raise ValueError('svg_provider_terminal_binding_invalid')
            value.update(owner_id=str(binding[0]), tenant_id=binding[1])
        value['receipt_digest'] = canonical_json_sha256(value, allow_nan=False)
        row = await session.scalar(select(AuthoredSlideCheckpoint).where(
            AuthoredSlideCheckpoint.job_id == job.id, AuthoredSlideCheckpoint.slide_index == index))
        if row is None or row.attempt_token != job.attempt_token:
            raise RuntimeError('svg_checkpoint_missing')
        payload = deepcopy(row.svg_checkpoint or {})
        if not record.get('input_digest') or record.get('input_digest') != payload.get('input_digest'):
            raise ValueError('svg_provider_terminal_binding_invalid')
        records = payload.setdefault('provider_terminal_responses', {})
        if not isinstance(records, dict):
            raise ValueError('svg_provider_terminal_checkpoint_conflict')
        previous = records.get(str(ordinal))
        if previous is not None:
            if not isinstance(previous, dict):
                raise ValueError('svg_provider_terminal_checkpoint_conflict')
            if previous.get('terminal_event') in {'response.completed', 'dispatch.stopped'}:
                if previous != value:
                    raise ValueError('svg_provider_terminal_checkpoint_conflict')
                await _require_svg_provider_event_write(session, job, index, event)
                await session.commit()
                return deepcopy(previous)
            if event == 'dispatch.stopped':
                raise ValueError('svg_provider_terminal_checkpoint_conflict')
            if (any(previous.get(key) != record.get(key) for key in (*identity, 'input_digest', 'ordinal'))
                    or previous.get('response_id') is not None and previous.get('response_id') != response_id):
                raise ValueError('svg_provider_terminal_checkpoint_conflict')
        if payload.get('inflight') != ordinal:
            raise ValueError('svg_provider_terminal_binding_invalid')
        await _require_svg_provider_event_write(session, job, index, event)
        records[str(ordinal)] = value
        if event in {'response.completed', 'dispatch.stopped'}:
            payload['inflight'] = None
        row.svg_checkpoint = payload
        session.add(row)
        await session.commit()
        return deepcopy(value)


_NUMERIC_CLAIM = re.compile(
    r"(?<![\w.])(?:\d{1,3}(?:,\d{3})+|\d+\.\d+|\d{2,})(?:\s?(?:%|년|월|일|억|만|개|명|건|원|배|점|GB|MB|KB))?"
    r"|(?<![\w.])\d+(?:\s?(?:%|년|월|일|억|만|개|명|건|원|배|점|GB|MB|KB))"
)
_SOURCE_REFERENCE_PREFIX = re.compile(
    r"\A# 원본 [0-9]+페이지\r?\n(?:[ \t]*\r?\n)*"
    r"## 원문 전체 텍스트 \(읽기 순서, 모든 수치와 정책 조건 보존\)(?:\r?\n|$)"
)


def _required_numeric_claims(content: str, *, quality_policy: dict | None = None) -> list[str]:
    """Protect concrete figures without requiring verbatim prose or bullet labels."""
    if quality_policy is not None and quality_policy.get("version") == 2:
        from services.generation_core.drivers.svg.visual_intent import source_content_evidence

        # Authoring and required-text measurement must agree on literal reader
        # content. Keep the immutable source intact; preparation/evidence notes
        # are still offered to the author as non-visible context.
        evidence = source_content_evidence(content)
        content = "\n".join(block["text"] for block in evidence["blocks"])
    # The source extractor's exact wrapper identifies a reference page, not a
    # business figure to display. Keep every number in the actual source body.
    content = _SOURCE_REFERENCE_PREFIX.sub("", content, count=1)
    content = re.sub(
        r"(?m)^[ \t]*<!--[ \t]*sourcePage[ \t]*:[ \t]*[0-9]+[ \t]*;[^\r\n]*?-->[ \t]*(?:\r?\n|$)",
        "",
        content,
    )
    return list(dict.fromkeys(match.group(0).strip() for match in _NUMERIC_CLAIM.finditer(content)))


def _provider_attempt_count(payload: dict) -> int:
    count = sum(attempt.get("kind") != "local" for attempt in payload.get("attempts", []))
    if payload.get("recovery_revision") not in {
        'svg-provider-timeout-repurchase/v1', 'svg-provider-timeout-repurchase/v2',
        'svg-provider-timeout-repurchase/v3',
    }:
        return count
    fence = payload.get("retained_provider_attempt_fence")
    if not isinstance(fence, dict):
        raise ValueError("svg_timeout_repurchase_attempt_fence_invalid")
    consumed = fence.get("consumed_attempt_count")
    ordinal = fence.get("previous_ordinal")
    if (type(consumed) is not int or type(ordinal) is not int
            or consumed < 0 or ordinal < 0 or ordinal != consumed):
        raise ValueError("svg_timeout_repurchase_attempt_fence_invalid")
    # A fresh overload also spends the remaining purchase. It must not silently
    # cause a third call merely because no provider response was appended.
    return consumed + count + len(payload.get("provider_failures", []))


def _provider_attempt_limit(payload: dict, *, index=None, job=None) -> int:
    """An approved target receives one additional call with its consumed count retained."""
    if payload.get("recovery_revision") not in {
        "svg-provider-timeout-repurchase/v2", "svg-provider-timeout-repurchase/v3",
    }:
        return 2
    manifest = payload.get("timeout_repurchase_approval_manifest")
    fence = payload.get("retained_provider_attempt_fence")
    if not isinstance(manifest, dict) or not isinstance(fence, dict):
        raise ValueError("svg_timeout_repurchase_attempt_fence_invalid")
    allowed_consumed_counts = {1, 2}
    if manifest.get("bounded_completion_recovery") is True:
        # The registered incident's verifier owns its slide-specific allowances.
        from services.svg_timeout_repurchase_incident import bounded_completion_attempt_limit

        limit, extra_consumed_counts = bounded_completion_attempt_limit(
            payload, manifest, fence, index=index, job=job)
        if limit is not None:
            return limit
        allowed_consumed_counts |= extra_consumed_counts
    targets = [p for p in manifest.get("unknown_checkpoints", []) if p.get("slide_index") == index]
    if (len(targets) != 1 or manifest.get("recovery_revision") != payload.get("recovery_revision")
            or _digest(manifest) != fence.get("approval_manifest_hash")
            or manifest.get("additional_purchase_budget_per_target") != 1
            or type(manifest.get("max_additional_author_calls")) is not int
            or manifest.get("max_additional_author_calls", 0) < 1
            or manifest.get("max_additional_author_calls") != len(manifest.get("unknown_checkpoints", []))
            or fence.get("slide_index") != index or fence.get("max_additional_author_calls") != 1
            or targets[0].get("input_digest") != payload.get("input_digest")
            or targets[0].get("consumed_attempt_count") != fence.get("consumed_attempt_count")
            or targets[0].get("previous_ordinal") != fence.get("previous_ordinal")
            or targets[0].get("max_additional_author_calls") != 1
            or targets[0].get("next_provider_ordinal") != fence.get("consumed_attempt_count", -1) + 1
            or fence.get("consumed_attempt_count") not in allowed_consumed_counts
            or job is None or str(job.id) != manifest.get("job_id")
            or str(job.workspace_operation_id) != payload.get("recovery_operation_id")):
        raise ValueError("svg_timeout_repurchase_attempt_fence_invalid")
    _provider_attempt_count(payload)
    return fence["consumed_attempt_count"] + 1


async def _collect_pages_or_fail(tasks):
    """Stop waiting on siblings after the first terminal page failure."""
    try:
        return await asyncio.gather(*tasks)
    except BaseException:
        for task in tasks:
            if not task.done():
                task.cancel()
        # Cancellation abandons waiting, not a proof that the provider stopped.
        # The pre-dispatch inflight checkpoint remains the recovery witness.
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


def _verify_setup_accounting(usage, calls, admission, *, allow_failed=False):
    """Reconcile every completed setup receipt with its admitted call and spend.

    With ``allow_failed`` a call may also have failed or been cancelled after the provider received it, with usage
    reported or not: an earlier attempt of the operation made it, or the stage asked again inside
    this attempt (an unparseable outline reply, a timed-out brief). An unreported failure is booked
    by the admission at the call's estimated cost and counted in ``actual_cost_unavailable_count``
    (see the reconcile update in ``public_operation_admission``); the sums below expect exactly
    that. Without it, and for every other outcome (an unknown result stays refused), each call must
    have succeeded with its cost reported.
    """
    if len(usage) != len(calls):
        raise RuntimeError("svg_checkpoint_missing")
    unavailable = 0
    for receipt, call in zip(usage, calls, strict=True):
        if (receipt.stage != call.stage or call.slide_index != -1
                or call.admission_id != admission.id
                or receipt.request_count != 1
                or receipt.retry_class != call.retry_class
                or receipt.provider != call.provider_id or receipt.model != call.model_id
                or call.reconciled_at is None):
            raise RuntimeError("svg_checkpoint_missing")
        reported = (call.state == "reported" and receipt.usage_state == "reported"
                    and call.actual_cost_microunits is not None
                    and receipt.reported_cost_microunits == call.actual_cost_microunits)
        if call.outcome == "succeeded" and receipt.outcome == "succeeded" and reported:
            continue
        # A cancelled call (the brief's own timeout cancelling it) has the same standing as a failed one.
        if not allow_failed or call.outcome not in {"failed", "cancelled"} or receipt.outcome != call.outcome:
            raise RuntimeError("svg_checkpoint_missing")
        if reported:
            continue
        if not (call.state == "unavailable" and receipt.usage_state == "unavailable"
                and call.actual_cost_microunits is None and receipt.reported_cost_microunits is None):
            raise RuntimeError("svg_checkpoint_missing")
        unavailable += 1
    actual = sum(call.estimated_cost_microunits if call.actual_cost_microunits is None
                 else call.actual_cost_microunits for call in calls)
    if (admission.initial_request_count != sum(call.retry_class != "retry" for call in calls)
            or admission.retry_request_count != sum(call.retry_class == "retry" for call in calls)
            or admission.estimated_reserved_microunits != 0
            or admission.actual_reserved_microunits != 0
            or admission.estimated_consumed_microunits != sum(call.estimated_cost_microunits for call in calls)
            or admission.actual_consumed_microunits != actual
            or admission.actual_cost_unavailable_count != unavailable):
        raise RuntimeError("svg_checkpoint_missing")


def setup_slot_catalogue():
    """Every provider slot the deck setup stages may spend, as ``{stage: [(slot, is_retry)]}``.

    The producers own the slot names (each module exports its suffix or prefix constant); this is
    the one place that lists them for the verifier. ``tests/unit/test_svg_checkpoint_bootstrap.py``
    fails when a producer exports a slot constant this function does not use.
    """
    from utils.llm_calls.generate_content_brief import BRIEF_RETRY_SLOT_SUFFIX
    from utils.llm_calls.generate_presentation_outlines import (
        OUTLINE_BUDGET_RETRY_SLOT_SUFFIX, OUTLINE_RETRY_SLOT_SUFFIX,
    )
    from utils.llm_calls.outline_density import EXPANSION_SEMANTIC_SLOT_PREFIX
    from utils.llm_calls.outline_density_ceiling import CONDENSE_SEMANTIC_SLOT_PREFIX
    from utils.llm_utils import TRANSIENT_LLM_MAX_ATTEMPTS
    from utils.structured_semantic_slots import structured_semantic_slot, transient_attempt_slot

    def structured_slots(prefix=None, suffix="", retry=False):
        # Every round may be sent again after a transient provider error, under the next
        # ``.attempt-N``; the loop admits those tries as retries.
        return [
            (transient_attempt_slot(
                structured_semantic_slot(validation_attempt=validation, parse_attempt=parse, suffix=suffix,
                                         **({"prefix": prefix} if prefix else {})), attempt),
             retry or validation > 0 or parse > 0 or attempt > 1)
            for validation in range(2) for parse in range(2)
            for attempt in range(1, TRANSIENT_LLM_MAX_ATTEMPTS + 1)
        ]

    return {
        "outline": [("stream.primary", False),
                    # The one rewrite of an outline that went over its per-slide budget.
                    (f"stream.primary{OUTLINE_BUDGET_RETRY_SLOT_SUFFIX}", True),
                    # The outline asked for a second time (short page count, or a reply that was
                    # not valid JSON), and that second outline's own budget rewrite and condensation.
                    (f"stream.primary{OUTLINE_RETRY_SLOT_SUFFIX}", True),
                    (f"stream.primary{OUTLINE_RETRY_SLOT_SUFFIX}{OUTLINE_BUDGET_RETRY_SLOT_SUFFIX}", True),
                    # The outline stage may also spend its density expansion (thin slides with a
                    # source or brief) and condensation calls, each under its own slot prefix.
                    *structured_slots(EXPANSION_SEMANTIC_SLOT_PREFIX),
                    *structured_slots(CONDENSE_SEMANTIC_SLOT_PREFIX),
                    *structured_slots(CONDENSE_SEMANTIC_SLOT_PREFIX, OUTLINE_RETRY_SLOT_SUFFIX)],
        "content_brief": [*structured_slots(), *structured_slots(suffix=BRIEF_RETRY_SLOT_SUFFIX, retry=True)],
    }


def _verified_outline_bootstrap(job, count, usage, operation, admission, calls):
    """Bind ordinary deck setup to this operation's attempts and its durable admission.

    A retried attempt repeats the setup stages, so the ledger holds each attempt's calls under that
    attempt's own keys (``public_logical_call_key`` adds ``.resume-N``). A call must match a
    catalogued slot of some attempt up to the current one; anything else is refused. A call may have
    failed (see ``_verify_setup_accounting``); the sums and limits still bind the whole history.
    """
    from services.provider_usage_instrumentation import ProviderUsageScope
    from services.public_operation_admission_models import _logical_call_ordinal

    if (operation.retry_of_operation_id is not None
            or job.attempt_number < 1 or job.attempt_number != operation.attempt_number
            or admission.planned_request_limit < count + admission.initial_request_count
            or admission.retry_request_count > admission.retry_request_limit
            or admission.estimated_consumed_microunits > admission.estimated_cost_limit_microunits
            or admission.actual_consumed_microunits > admission.actual_cost_limit_microunits):
        raise RuntimeError("svg_checkpoint_missing")
    # These are the existing producer slots, independent of prompt/file/UI input.
    catalogue = setup_slot_catalogue()
    expected = {}
    for attempt in range(1, job.attempt_number + 1):
        for stage, stage_slots in catalogue.items():
            for slot, is_retry in stage_slots:
                scope = ProviderUsageScope(job_id=job.id, operation="authored_generation",
                    stage=stage, attempt_number=attempt)
                key = scope.public_logical_call_key(slot)
                ordinal = _logical_call_ordinal(operation_id=operation.id, stage=stage,
                    slide_index=-1, logical_call_ordinal=None, logical_call_key=key)
                preimage = (f"public-provider-call/v2:{operation.id}:{stage}:-1:{ordinal}:"
                            f"{sha256_hex(key.encode('utf-8'))}")
                request_id = scope.next_runtime_request_id(slot)
                receipt_hash = sha256_hex(f"receipt-v2:{job.id}:{request_id}:provider".encode("utf-8"))
                retry_class = "retry" if is_retry else ("resume" if attempt > 1 else "initial")
                expected[(stage, ordinal, sha256_hex(preimage.encode("utf-8")))] = (receipt_hash, retry_class)
    receipts = {receipt.receipt_key_hash: receipt for receipt in usage}
    matched = []
    for call in calls:
        receipt_hash, retry_class = expected.get(
            (call.stage, call.logical_call_ordinal, call.idempotency_key_hash), (None, None))
        receipt = receipts.pop(receipt_hash, None)
        if (receipt is None or receipt.job_id != job.id or receipt.operation != "authored_generation"
                or call.retry_class != retry_class):
            raise RuntimeError("svg_checkpoint_missing")
        matched.append(receipt)
    if receipts or len(matched) != len(usage):
        raise RuntimeError("svg_checkpoint_missing")
    _verify_setup_accounting(matched, calls, admission, allow_failed=True)


async def _verified_header_title_bootstrap(session, job, roles, usage, operation, admission):
    """Permit one sealed title call before page checkpoints, with no other spend."""
    from models.presentation_outline_model import PresentationOutlineModel
    from models.sql.public_admission import PublicOperationAdmission, PublicProviderLogicalCall
    from models.sql.workspace import WorkspaceOperation
    from services.generation_core.drivers.svg.collect import _stage_error, _unknown_provider_checkpoint
    from services.presentation_generation_staging import _request_from_durable_payload
    from services.public_operation_admission_models import _logical_call_ordinal
    from services.svg_common_header import validate_common_header_outline
    from services.svg_common_header_title_budget import (
        INTERNAL_HEADER_TITLE_PLAN_KEY, validate_header_title_plan,
    )
    from services.svg_presentation_prepare import (
        _verify_frozen_title_result, _verify_header_title_plan_outline,
    )

    plan = validate_header_title_plan((job.request_payload or {}).get(INTERNAL_HEADER_TITLE_PLAN_KEY))
    from services.svg_common_header_design_plan import validate_header_design_plan
    design_plan = validate_header_design_plan(
        (job.request_payload or {}).get("_internal_svg_header_design_plan"))
    pending_header_design = (design_plan is not None
        and isinstance(job.svg_style_snapshot, dict)
        and job.svg_style_snapshot.get("common_header_design_plan") == design_plan
        and "common_header" not in job.svg_style_snapshot)
    if (plan is None or plan["page_count"] != len(roles)
            or (job.request_payload or {}).get("common_header_mode") != "uniform"
            or not isinstance(job.svg_style_snapshot, dict)
            or ("common_header" not in job.svg_style_snapshot and not pending_header_design)
            or not isinstance(job.authored_outline, dict)
            or len(usage) != 1):
        raise RuntimeError("svg_checkpoint_missing")
    receipt = usage[0]
    if (receipt.operation != "generate" or receipt.stage != "outline"
            or receipt.outcome != "succeeded" or receipt.request_count != 1
            or receipt.usage_state != "reported"):
        raise RuntimeError("svg_checkpoint_missing")
    try:
        outline = PresentationOutlineModel.model_validate(job.authored_outline)
        _verify_header_title_plan_outline(_request_from_durable_payload(job.request_payload), outline)
        validate_common_header_outline(job.svg_style_snapshot, outline)
        source_id = await _verify_frozen_title_result(session, job, outline, plan)
    except (TypeError, ValueError, KeyError) as error:
        raise RuntimeError("svg_checkpoint_missing") from error
    if source_id is None:
        raise RuntimeError("svg_checkpoint_missing")
    source_operation = await session.get(WorkspaceOperation, source_id)
    source_admission = await session.scalar(select(PublicOperationAdmission).where(
        PublicOperationAdmission.operation_id == source_id))
    if (source_operation is None or source_admission is None
            or source_operation.presentation_id != job.presentation_id
            or source_operation.owner_id != operation.owner_id
            or source_operation.owner_scope != operation.owner_scope
            or source_operation.conversation_id != operation.conversation_id
            or source_operation.fencing_token < 1
            or source_admission.fence != source_operation.fencing_token
            or source_admission.owner_id != admission.owner_id
            or source_admission.tenant_id != admission.tenant_id
            or source_admission.operation_kind != "generation"
            or (source_id == operation.id and source_admission.state != "active")
            or (source_id != operation.id and source_admission.state not in {
                "failed", "cancelled", "budget_exhausted", "deadline_exceeded"})
            or source_admission.slide_count != len(roles)
            or source_admission.planned_request_limit < len(roles) + 1
            or source_operation.result_revision is not None):
        raise RuntimeError("svg_checkpoint_missing")
    if _unknown_provider_checkpoint(source_operation.error_detail or {}):
        raise _stage_error("public_provider_result_unknown")
    source_calls = list(await session.scalars(select(PublicProviderLogicalCall).where(
        PublicProviderLogicalCall.admission_id == source_admission.id)))
    title_key = "header-titles-" + plan["plan_digest"].removeprefix("sha256:") + ".attempt-1"
    ordinal = _logical_call_ordinal(operation_id=source_id, stage="outline", slide_index=-1,
        logical_call_ordinal=None, logical_call_key=title_key)
    preimage = (f"public-provider-call/v2:{source_id}:outline:-1:{ordinal}:"
                f"{sha256_hex(title_key.encode('utf-8'))}")
    expected_key_hash = sha256_hex(preimage.encode("utf-8"))
    if len(source_calls) != 1:
        raise RuntimeError("svg_checkpoint_missing")
    call = source_calls[0]
    if (call.stage != "outline" or call.slide_index != -1
            or call.logical_call_ordinal != ordinal
            or call.idempotency_key_hash != expected_key_hash
            or call.retry_class not in {"initial", "resume"}
            or source_admission.initial_request_count != 1
            or source_admission.retry_request_count != 0):
        raise RuntimeError("svg_checkpoint_missing")
    _verify_setup_accounting(usage, source_calls, source_admission)
    current = operation
    seen = set()
    while current.id != source_id:
        if current.id in seen or current.retry_of_operation_id is None:
            raise RuntimeError("svg_checkpoint_missing")
        seen.add(current.id)
        current_admission = (admission if current.id == operation.id else
            await session.scalar(select(PublicOperationAdmission).where(
                PublicOperationAdmission.operation_id == current.id)))
        if current_admission is None:
            raise RuntimeError("svg_checkpoint_missing")
        current_calls = list(await session.scalars(select(PublicProviderLogicalCall).where(
            PublicProviderLogicalCall.admission_id == current_admission.id)))
        if (current_calls or current_admission.owner_id != admission.owner_id
                or current_admission.tenant_id != admission.tenant_id
                or current_admission.operation_kind != "generation"
                or current_admission.fence != current.fencing_token
                or current.presentation_id != job.presentation_id
                or current.owner_id != operation.owner_id
                or current.owner_scope != operation.owner_scope
                or current.conversation_id != operation.conversation_id
                or current_admission.slide_count != len(roles)
                or current_admission.planned_request_limit < len(roles)
                or any(getattr(current_admission, field) for field in (
                    "initial_request_count", "retry_request_count", "estimated_reserved_microunits",
                    "estimated_consumed_microunits", "actual_reserved_microunits",
                    "actual_consumed_microunits", "actual_cost_unavailable_count"))):
            raise RuntimeError("svg_checkpoint_missing")
        if _unknown_provider_checkpoint(current.error_detail or {}):
            raise _stage_error("public_provider_result_unknown")
        current = await session.get(WorkspaceOperation, current.retry_of_operation_id)
        if current is None:
            raise RuntimeError("svg_checkpoint_missing")
    return source_id


async def verify_svg_checkpoint_bootstrap(session, job, count, *, fencing_token, before_preparation=False):
    """The read-only authority shared by preparation and staged collection."""
    from services.generation_core.drivers.svg.collect import _stage_error, _unknown_provider_checkpoint
    from models.sql.provider_usage_receipt import ProviderUsageReceipt
    from models.sql.public_admission import PublicOperationAdmission, PublicProviderLogicalCall
    from models.sql.slide import SlideModel
    from models.sql.workspace import WorkspaceOperation

    existing = await session.scalar(select(func.count()).select_from(AuthoredSlideCheckpoint).where(
        AuthoredSlideCheckpoint.job_id == job.id))
    if existing:
        raise RuntimeError("svg_checkpoint_missing")
    if _unknown_provider_checkpoint(job.last_error or {}):
        raise _stage_error("public_provider_result_unknown")
    if (job.completed_slides or job.current_stage not in {None, "queued", "outline"}
            or job.total_slides not in {0, count}):
        raise RuntimeError("svg_checkpoint_missing")
    usage = list(await session.scalars(select(ProviderUsageReceipt).where(
        ProviderUsageReceipt.job_id == job.id)))
    published = await session.scalar(select(func.count()).select_from(SlideModel).where(
        SlideModel.presentation == job.presentation_id))
    if published or (usage and job.workspace_operation_id is None):
        raise RuntimeError("svg_checkpoint_missing")
    if job.workspace_operation_id is not None:
        from services.svg_generation_assets import publication_context

        context_job = job.model_copy()
        context_job._workspace_fencing_token = fencing_token
        await publication_context(session, context_job)
        operation = await session.get(WorkspaceOperation, job.workspace_operation_id)
        admission = await session.scalar(select(PublicOperationAdmission).where(
            PublicOperationAdmission.operation_id == job.workspace_operation_id))
        if operation is None or admission is None:
            raise RuntimeError("svg_checkpoint_missing")
        calls = list(await session.scalars(select(PublicProviderLogicalCall).where(
            PublicProviderLogicalCall.admission_id == admission.id)))
        if _unknown_provider_checkpoint(operation.error_detail or {}):
            raise _stage_error("public_provider_result_unknown")
        counters = ("initial_request_count", "retry_request_count", "estimated_reserved_microunits",
                    "estimated_consumed_microunits", "actual_reserved_microunits",
                    "actual_consumed_microunits", "actual_cost_unavailable_count")
        if (admission.planned_request_limit < count
                or admission.slide_count != count
                or as_utc(admission.deadline_at) <= get_current_utc_datetime()
                or operation.presentation_id != job.presentation_id
                or operation.result_revision is not None):
            raise RuntimeError("svg_checkpoint_missing")
        from services.svg_common_header_title_budget import INTERNAL_HEADER_TITLE_PLAN_KEY

        has_spend = usage or calls or any(getattr(admission, key) for key in counters)
        # Staged preflight runs before the sealed title call; the initializer
        # runs after preparation and must require its completed evidence.
        if ((job.request_payload or {}).get(INTERNAL_HEADER_TITLE_PLAN_KEY) is not None
                and (has_spend or not before_preparation)):
            await _verified_header_title_bootstrap(session, job, range(count), usage, operation, admission)
        elif has_spend:
            _verified_outline_bootstrap(job, count, usage, operation, admission, calls)


async def initialize_svg_checkpoints(*, job_id, attempt_token, roles, fencing_token=None):
    """Seed only a wholly unstarted job, under the canonical checkpoint CAS.

    A replay keeps every existing row; a missing subset is evidence loss, not
    a request to recreate progress. Attempt ordinals alone do not prove that
    provider work started: an outline-only failure may be safely re-claimed.
    """
    from services import generation_checkpoint_rows, svg_presentation_service as facade
    from services.generation_core.drivers.svg.collect import _stage_error, _unknown_provider_checkpoint

    async with facade.async_session_maker() as session:
        job = await facade.owned_job(session, job_id, attempt_token, fencing_token=fencing_token)
        rows = list(await session.scalars(select(AuthoredSlideCheckpoint).where(
            AuthoredSlideCheckpoint.job_id == job_id)))
        if rows:
            if {row.slide_index for row in rows} != set(range(len(roles))):
                raise RuntimeError("svg_checkpoint_missing")
            if any(row.role != roles[row.slide_index] for row in rows):
                raise RuntimeError("svg_initial_checkpoint_input_conflict")
            if any(_unknown_provider_checkpoint(row.svg_checkpoint or {}) for row in rows):
                raise _stage_error("public_provider_result_unknown")
            return
        await verify_svg_checkpoint_bootstrap(session, job, len(roles), fencing_token=fencing_token)
        # Reuse the canonical initializer in this same fenced transaction. It
        # inserts only absent rows and does not clear old checkpoint outcomes.
        await generation_checkpoint_rows.initialize_checkpoints(
            job_id=job_id, attempt_token=attempt_token, roles=roles,
            fencing_token=fencing_token, session=session,
        )
        await session.commit()


async def _require_read_authority(session, job) -> None:
    """The ``owned_job`` predicates as a plain read: no row locks, no writes.

    A checkpoint read changes no authority; every write, provider dispatch and
    publication still takes the full fenced CAS. A revoked attempt therefore
    still fails at its next read, without serializing live pages on the job
    and operation rows or rewriting their heartbeats.
    """
    from models.sql.presentation_generation_job import PresentationGenerationJob
    from models.sql.public_admission import PublicOperationAdmission
    from models.sql.workspace import WorkspaceOperation
    from services.authored_checkpoint_errors import AuthoredStageError

    fencing_token = getattr(job, "_workspace_fencing_token", None)
    current = (await session.execute(select(
        PresentationGenerationJob.state, PresentationGenerationJob.attempt_token,
        PresentationGenerationJob.workspace_operation_id,
    ).where(PresentationGenerationJob.id == job.id))).one_or_none()
    lost = "authored_attempt_lost"
    if current is not None and current.workspace_operation_id is not None:
        if isinstance(fencing_token, bool) or not isinstance(fencing_token, int):
            raise AuthoredStageError(slide_index=0, stage="persist", retryable=True,
                                     code="authored_workspace_operation_fencing_token_required")
        operation = (await session.execute(select(
            WorkspaceOperation.state, WorkspaceOperation.attempt_token,
            WorkspaceOperation.fencing_token, WorkspaceOperation.contract_version,
        ).where(WorkspaceOperation.id == current.workspace_operation_id))).one_or_none()
        admission = (await session.execute(select(
            PublicOperationAdmission.operation_kind, PublicOperationAdmission.state,
            PublicOperationAdmission.fence,
        ).where(PublicOperationAdmission.operation_id == current.workspace_operation_id))).one_or_none()
        if (operation is None or operation.state != "running"
                or operation.attempt_token != job.attempt_token
                or operation.fencing_token != fencing_token
                or operation.contract_version == "public-operation/v2" and (
                    admission is None or admission.operation_kind != "generation"
                    or admission.state != "active" or admission.fence != fencing_token)):
            raise AuthoredStageError(slide_index=0, stage="persist", retryable=True,
                                     code="authored_workspace_operation_fence_lost")
        if current.state not in ("running", "staging"):
            raise AuthoredStageError(slide_index=0, stage="persist", code=lost, retryable=True)
    elif (current is None or current.state not in ("running", "staging")
            or current.attempt_token != job.attempt_token):
        raise AuthoredStageError(slide_index=0, stage="persist", code=lost, retryable=True)


async def _fence_checkpoint_authority(job, index: int) -> None:
    """The fenced CAS of ``_checkpoint(job, index)`` without transferring its payload."""
    async with async_session_maker() as session:
        await owned_job(session, job.id, job.attempt_token,
                        fencing_token=getattr(job, "_workspace_fencing_token", None), light=True)
        if await session.scalar(select(AuthoredSlideCheckpoint.id).where(
                AuthoredSlideCheckpoint.job_id == job.id,
                AuthoredSlideCheckpoint.slide_index == index)) is None:
            raise RuntimeError("svg_checkpoint_missing")
        await session.commit()


async def _checkpoint(job, index, *, payload=None, render_started_at=None):
    if job is None:
        return None
    async with async_session_maker() as session:
        if payload is None and render_started_at is None:
            # Read first, then assert the fence, so a takeover cannot slip in
            # between a passed check and the returned page. A lost fence still
            # takes precedence over a missing row.
            found = (await session.execute(select(AuthoredSlideCheckpoint.svg_checkpoint).where(
                AuthoredSlideCheckpoint.job_id == job.id,
                AuthoredSlideCheckpoint.slide_index == index,
            ))).one_or_none()
            await _require_read_authority(session, job)
            if found is None:
                raise RuntimeError("svg_checkpoint_missing")
            return dict(found.svg_checkpoint or {})
        active = await owned_job(session, job.id, job.attempt_token,
                                 fencing_token=getattr(job, "_workspace_fencing_token", None), light=True)
        row = await session.scalar(select(AuthoredSlideCheckpoint).where(
            AuthoredSlideCheckpoint.job_id == job.id,
            AuthoredSlideCheckpoint.slide_index == index,
        ))
        if row is None:
            raise RuntimeError("svg_checkpoint_missing")
        if render_started_at is not None:
            # Recorder dispatch follows permit acquisition; retries replace the
            # previous dispatch without changing the checkpoint payload identity.
            row.render_started_at = render_started_at
            session.add(row)
        if payload is not None:
            payload = _preserve_provider_terminal_responses(row.svg_checkpoint or {}, payload, job=job)
            # Completion times record the first transition into completed; a
            # later write of the same completed stage (repair, receipt, review)
            # by the same attempt keeps it. Leaving the stage or a new attempt
            # clears it, so a re-entry stamps anew.
            now = get_current_utc_datetime()
            same_attempt = row.attempt_token == job.attempt_token
            author_started = row.author_started_at if same_attempt else None
            render_started = row.render_started_at if same_attempt else None
            authored_at = row.author_completed_at if same_attempt and row.author_status == "completed" else None
            rendered_at = row.render_completed_at if same_attempt and row.render_status == "completed" else None
            row.svg_checkpoint = payload
            row.attempt_token = job.attempt_token
            row.author_status = "completed" if payload.get("svg_content") else "running"
            row.illustrate_status = "skipped"
            row.render_status = "completed" if payload.get("png_sha256") else "pending"
            author_attempted = bool(payload.get("attempts") or payload.get("svg_content"))
            row.author_started_at = author_started or (now if author_attempted else None)
            # Author completion only makes a page ready for the render queue.
            # A start timestamp must come from the actual render dispatch hook.
            row.render_started_at = render_started
            row.author_completed_at = (authored_at or now) if payload.get("svg_content") else None
            row.render_completed_at = (rendered_at or now) if payload.get("png_sha256") else None
            row.failed_stage = None
            row.error = None
            session.add(row)
            await session.flush()
            states = await session.scalars(select(AuthoredSlideCheckpoint.render_status).where(
                AuthoredSlideCheckpoint.job_id == job.id))
            active.completed_slides = sum(state == "completed" for state in states)
            # owned_job serializes fenced checkpoint writes on the job row.
            # Refresh after acquiring that lock so interleaved page writers
            # project the latest deck stage rather than a stale ORM snapshot.
            await session.refresh(active, attribute_names=["current_stage"])
            candidate_stage = "render" if payload.get("svg_content") else "author"
            active.current_stage = _monotonic_authored_job_stage(
                active.current_stage, candidate_stage
            )
            session.add(active)
        result = dict(row.svg_checkpoint or {})
        await session.commit()
        return result


def _write_png(png: bytes) -> dict:
    digest = sha256_hex(png)
    relative = Path("svg") / digest[:2] / f"{digest}.png"
    atomic_write(checkpoint_root() / relative, png)
    return {"png_sha256": digest, "png_path": relative.as_posix()}


def _read_png(payload: dict) -> bytes | None:
    digest = payload.get("png_sha256", "")
    if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        return None
    path = checkpoint_root() / "svg" / digest[:2] / f"{digest}.png"
    if not path.is_file():
        return None
    png = path.read_bytes()
    return png if sha256_hex(png) == digest else None


BROWSER_METRICS_REF_SCHEMA = "svg-browser-metrics-ref/v1"


def _browser_metrics_path(digest: str) -> Path:
    return checkpoint_root() / "svg-metrics" / digest[:2] / f"{digest}.json"


def compact_browser_metrics(quality: dict) -> dict | None:
    """Move a quality dict's measured metrics to the content-addressed store.

    The dict keeps its identity and key order; ``browser_metrics`` is replaced
    in place by an integrity-bound reference, so every holder of the same
    quality object (attempt, current, initial) persists one blob. The blob is
    fsynced before any checkpoint can carry the reference. Returns the exact
    metrics, or ``None`` when the dict stays inline (nothing to move, or the
    value has no lossless UTF-8 encoding).
    """
    metrics = quality.get("browser_metrics")
    if not isinstance(metrics, dict) or "browser_metrics_ref" in quality:
        return None
    try:
        blob = json.dumps(metrics, ensure_ascii=False, separators=(",", ":"),
                          allow_nan=True).encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError):
        return None
    if json.loads(blob) != metrics:
        return None
    digest = sha256_hex(blob)
    path = _browser_metrics_path(digest)
    if not (path.is_file() and sha256_hex(path.read_bytes()) == digest):
        atomic_write(path, blob)
    reference = {"schema": BROWSER_METRICS_REF_SCHEMA, "sha256": digest, "bytes": len(blob)}
    items = [("browser_metrics_ref", reference) if key == "browser_metrics" else (key, value)
             for key, value in quality.items()]
    quality.clear()
    quality.update(items)
    return metrics


def quality_browser_metrics(quality) -> dict | None:
    """The exact measured metrics of a quality dict, inline or referenced.

    Legacy inline dicts are returned as stored. A reference must resolve to
    its exact sealed blob; a missing, tampered or ambiguous reference raises
    ``ValueError`` instead of reading as "no metrics".
    """
    if not isinstance(quality, dict):
        return None
    reference = quality.get("browser_metrics_ref")
    if reference is None:
        return quality.get("browser_metrics")
    if "browser_metrics" in quality or not isinstance(reference, dict):
        raise ValueError("svg_browser_metrics_ref_invalid")
    digest, size = reference.get("sha256"), reference.get("bytes")
    if (reference.get("schema") != BROWSER_METRICS_REF_SCHEMA or set(reference) != {"schema", "sha256", "bytes"}
            or not isinstance(digest, str) or len(digest) != 64
            or any(c not in "0123456789abcdef" for c in digest)
            or type(size) is not int or size < 2):
        raise ValueError("svg_browser_metrics_ref_invalid")
    try:
        blob = _browser_metrics_path(digest).read_bytes()
    except OSError as error:
        raise ValueError("svg_browser_metrics_ref_invalid") from error
    if len(blob) != size or sha256_hex(blob) != digest:
        raise ValueError("svg_browser_metrics_ref_invalid")
    metrics = json.loads(blob)
    if not isinstance(metrics, dict):
        raise ValueError("svg_browser_metrics_ref_invalid")
    return metrics


def with_browser_metrics(quality, metrics=None):
    """A shallow copy carrying exact inline metrics at the reference's position.

    The input is never modified, so stored-form digests stay unchanged.
    """
    if not isinstance(quality, dict) or "browser_metrics_ref" not in quality:
        return quality
    if metrics is None:
        metrics = quality_browser_metrics(quality)
    return {("browser_metrics" if key == "browser_metrics_ref" else key):
            (metrics if key == "browser_metrics_ref" else value) for key, value in quality.items()}


def _save_source_page_pngs(presentation_id, pages, publication_token):
    """Publish one verified checkpoint image at a time, not a deck of PNG bytes."""
    references = []
    for payload, _ in pages:
        png = _read_png(payload)
        if png is None:
            raise ValueError("svg_source_checkpoint_image_missing")
        references.extend(_save_slide_pngs(presentation_id, [png], publication_token))
    return references
