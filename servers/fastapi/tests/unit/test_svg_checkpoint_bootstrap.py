"""Fresh SVG setup is admitted only by its own complete durable accounting."""
import asyncio
from contextlib import ExitStack
from dataclasses import asdict
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import uuid

import pytest
from llmai.shared import ResponseStreamCompletionChunk, ResponseUsage
from sqlalchemy import select
from sqlmodel import SQLModel

from models.generate_presentation_request import GeneratePresentationRequest
from models.sql.authored_slide_checkpoint import AuthoredSlideCheckpoint
from models.sql.presentation_generation_job import PresentationGenerationJob
from models.sql.provider_usage_receipt import ProviderUsageReceipt
from models.sql.public_admission import PublicOperationAdmission, PublicProviderLogicalCall
from models.sql.slide import SlideModel
from models.sql.workspace import WorkspaceOperation
from services import database, svg_presentation_checkpoint as checkpoints, svg_presentation_service as facade
from services.authored_checkpoint_errors import AuthoredStageError
from services.generation_core.drivers.svg import collect
from services.provider_pricing import ProviderModelPricing
from services.provider_usage_instrumentation import provider_usage_scope, public_operation_scope
from services.public_operation_admission_models import _logical_call_ordinal
from services.svg_common_header_design_plan import seal_new_header_design_plan
from utils import llm_utils
from utils.datetime_utils import get_current_utc_datetime
from utils.hashing import sha256_hex
from utils.structured_call_budget import StructuredProviderCallBudget
from test_authored_checkpoint_service import (
    _checkpoint_database, _linked_operation, _principal, _running_authored_job,
)


class _TransientProviderError(RuntimeError):
    """An error ``utils.llm_utils`` retries in place (its status is in ``TRANSIENT_LLM_STATUS_CODES``)."""

    status_code = 503


_PRODUCER_USAGE = ResponseUsage(input_tokens=10, output_tokens=10)


async def _produced_setup_calls(job, admission_id, stage, *, attempt, slot, is_retry, replies):
    """Run the real setup producer for one call site; return its ``(ledger call, receipt)`` pairs.

    Only the provider transport (``replies``: ``ok``, ``transient``, ``failed`` or ``cancelled``, one
    per physical try) and the database writers are faked. Everything between is production code:
    ``utils.llm_utils`` names the slots and decides the in-place retries, ``provider_call_admission``
    reserves the public ledger call (stage, logical key, retry class) and ``record_provider_call``
    builds the usage receipt (key, retry class, outcome, usage, reported cost). The ledger row is
    that reservation as ``reserve_public_provider_call`` stores it (its ordinal and key hash are the
    reservation's formula), with the terminal state the reconcile gives it and an estimate of 3.

    ``slot`` is ``stream.primary[suffix]`` for the outline stream, otherwise the structured round
    slot without its ``.attempt-N`` (the transient-retry loop adds that).
    """
    reservations, receipts, pending = [], [], list(replies)

    async def reserve(**kwargs):
        reservations.append(kwargs)
        return SimpleNamespace(id=uuid.uuid4(), provider_idempotency_key=f"key-{len(reservations)}",
                               state="reserved", is_terminal_reuse=False)

    async def capture(receipt):
        receipts.append(receipt)

    def answer():
        reply = pending.pop(0)
        if reply == "transient":
            raise _TransientProviderError("the provider is overloaded")
        if reply == "failed":
            raise RuntimeError("the provider reply could not be used")
        if reply == "cancelled":
            raise asyncio.CancelledError()
        assert reply == "ok"

    async def structured(_client, **_kwargs):
        answer()
        return llm_utils._StructuredGenerationResult(
            content={"ok": True}, response=SimpleNamespace(usage=_PRODUCER_USAGE))

    async def stream(_client, **_kwargs):
        answer()
        yield ResponseStreamCompletionChunk(content="{}", usage=_PRODUCER_USAGE)

    def pricing(*, provider_id, model_id):
        return ProviderModelPricing(revision="test-v1", provider_id=provider_id, model_id=model_id,
                                    input_microunits_per_million_tokens=1,
                                    output_microunits_per_million_tokens=1)

    fakes = {
        "services.public_operation_admission.reserve_public_provider_call_detached": reserve,
        "services.public_operation_admission.reconcile_public_provider_call_detached": AsyncMock(),
        "services.public_operation_admission.enrich_public_provider_usage_detached": AsyncMock(
            return_value=SimpleNamespace(total_cost_microunits=2)),
        "services.provider_usage_receipt_service.record_provider_usage_receipt_detached": capture,
        "services.provider_usage_instrumentation.durable_provider_runtime_required": lambda: False,
        "services.provider_usage_instrumentation._assert_current_public_operation_fence": AsyncMock(),
        "services.provider_pricing_registry.resolve_public_provider_pricing": pricing,
        "services.provider_runtime_job_registration.persisted_request_counts": AsyncMock(
            return_value=(0, 0)),
        "services.provider_runtime_job_registration.verified_lineage_request_baseline": AsyncMock(
            return_value=(0, 0, None, None)),
        "utils.llm_utils._provider_receipt_identity": lambda: "openai",
        "utils.llm_utils.supports_provider_idempotency": lambda *_args, **_kwargs: False,
        "utils.llm_utils._generate_structured_content": structured,
        "utils.llm_utils._stream_generate_events_unadmitted": stream,
        "utils.llm_utils.TRANSIENT_LLM_RETRY_BASE_DELAY_SECONDS": 0.0,
    }
    with ExitStack() as stack:
        for target, fake in fakes.items():
            stack.enter_context(patch(target, fake))
        with public_operation_scope(job.workspace_operation_id, attempt_token="producer", fencing_token=9), \
                provider_usage_scope(job_id=job.id, operation="authored_generation", stage=stage,
                                     attempt_number=attempt):
            try:
                if slot.startswith("stream.primary"):
                    async for _event in llm_utils.stream_generate_events(
                            object(), model="test-model", is_retry=is_retry,
                            semantic_slot_suffix=slot.removeprefix("stream.primary")):
                        pass
                else:
                    await llm_utils._generate_structured_content_with_transient_retries(
                        object(), disconnect_checker=None, is_retry=is_retry, semantic_slot=slot,
                        call_budget=StructuredProviderCallBudget(), model="test-model")
            except (Exception, asyncio.CancelledError):
                pass  # The failure is what the ledger records; the stage's handling is not under test.
    assert not pending and len(reservations) == len(receipts)
    pairs = []
    for reservation, receipt in zip(reservations, receipts, strict=True):
        key, operation_id = reservation["logical_call_key"], reservation["operation_id"]
        ordinal = _logical_call_ordinal(operation_id=operation_id, stage=reservation["stage"],
            slide_index=-1, logical_call_ordinal=None, logical_call_key=key)
        preimage = (f"public-provider-call/v2:{operation_id}:{reservation['stage']}:-1:{ordinal}:"
                    f"{sha256_hex(key.encode())}")
        reported = receipt.usage_state == "reported" and receipt.reported_cost_microunits is not None
        pairs.append((
            PublicProviderLogicalCall(admission_id=admission_id, stage=reservation["stage"],
                slide_index=-1, logical_call_ordinal=ordinal,
                idempotency_key_hash=sha256_hex(preimage.encode()),
                retry_class=reservation["retry_class"], provider_id=reservation["provider_id"],
                model_id=reservation["model_id"], state="reported" if reported else "unavailable",
                outcome=receipt.outcome, reconciled_at=get_current_utc_datetime(),
                estimated_cost_microunits=3,
                actual_cost_microunits=receipt.reported_cost_microunits if reported else None),
            ProviderUsageReceipt(**asdict(receipt)),
        ))
    return pairs


async def _setup_pair(job, admission_id, stage, *, attempt=1, slot=None, retry=None, failed=None):
    """One setup call made by the real producer (see ``_produced_setup_calls``), in one physical try.

    ``failed`` makes the provider fail the call (``cancelled`` cancels it). ``failed="reported"``
    then sets reported usage by hand: the producer writes no cost for a failed call (it has no
    response), so that variant exercises only the verifier's acceptance rule.
    """
    slot = slot or ("stream.primary" if stage == "outline" else "structured.initial.attempt-1")
    is_retry = ("repair" in slot or "budget-retry" in slot) if retry is None else retry
    if not slot.startswith("stream.primary"):
        assert slot.endswith(".attempt-1"), slot
        slot = slot.removesuffix(".attempt-1")
    reply = "ok" if not failed else ("cancelled" if failed == "cancelled" else "failed")
    [pair] = await _produced_setup_calls(job, admission_id, stage, attempt=attempt, slot=slot,
                                         is_retry=is_retry, replies=[reply])
    if failed == "reported":
        call, receipt = pair
        call.state, call.actual_cost_microunits = "reported", 2
        receipt.usage_state, receipt.reported_cost_microunits = "reported", 2
    return pair


async def _world(tmp_path, monkeypatch, *, stages=("content_brief", "outline"), payload=None):
    engine, maker = await _checkpoint_database(tmp_path, monkeypatch)
    async with engine.begin() as connection:
        await connection.run_sync(SQLModel.metadata.create_all, tables=[
            ProviderUsageReceipt.__table__, PublicProviderLogicalCall.__table__, SlideModel.__table__,
        ])
    monkeypatch.setattr(facade, "async_session_maker", maker)
    monkeypatch.setattr(checkpoints, "async_session_maker", maker)
    monkeypatch.setattr(database, "async_session_maker", maker)
    _, job = await _running_authored_job(maker, total_slides=10)
    owner = uuid.uuid4()
    operation_id, admission_id = await _linked_operation(maker, job, owner_id=owner, admitted=True)
    request = GeneratePresentationRequest(content="A manufacturing customer-service plan",
        n_slides=10, strategy="svg", common_header_mode="uniform")
    design_plan = seal_new_header_design_plan(request)
    stage_plan = {"partitions": [list(range(10))], "source_lineage": {"execution_authority": {
        "owner_id": str(owner), "tenant_id": "tenant-a", "manifest_digest": "sha256:" + "a" * 64,
        "request_digest": "sha256:" + "b" * 64,
    }}}
    async with maker() as session:
        stored = await session.get(PresentationGenerationJob, job.id)
        stored.attempt_number = 1
        stored.current_stage = "outline"
        stored.request_payload = {**request.model_dump(mode="json"),
            "_internal_svg_header_design_plan": design_plan,
            collect.INTERNAL_SVG_STAGE_PLAN_KEY: stage_plan, **(payload or {})}
        stored.svg_style_snapshot = {"common_header_design_plan": design_plan}
        stored.authored_outline = {"slides": [{"content": f"# Page {i}", "title": f"Page {i}"}
                                            for i in range(10)]}
        operation = await session.get(WorkspaceOperation, operation_id)
        operation.attempt_number = 1
        operation.expected_revision = 0
        admission = await session.get(PublicOperationAdmission, admission_id)
        admission.slide_count = 10
        admission.planned_request_limit = 55
        admission.initial_request_count = len(stages)
        admission.estimated_consumed_microunits = 3 * len(stages)
        admission.actual_consumed_microunits = 2 * len(stages)
        pairs = [await _setup_pair(stored, admission_id, stage) for stage in stages]
        session.add_all([item for pair in pairs for item in pair])
        await session.commit()
        job = stored
    job._workspace_fencing_token = 9
    return SimpleNamespace(engine=engine, maker=maker, job=job, owner=owner, plan=stage_plan,
        admission_id=admission_id, operation_id=operation_id, pairs=pairs)


async def _pages(world):
    async with world.maker() as session:
        return list(await session.scalars(select(AuthoredSlideCheckpoint).where(
            AuthoredSlideCheckpoint.job_id == world.job.id).order_by(AuthoredSlideCheckpoint.slide_index)))


async def _enter(world, gate):
    with _principal(world.owner):
        if gate == "preflight":
            return await collect._stage_preflight(world.plan, world.job, checkpoints._checkpoint, 10)
        return await checkpoints.initialize_svg_checkpoints(job_id=world.job.id,
            attempt_token=world.job.attempt_token, roles=["cover"] + ["content"] * 9, fencing_token=9)


@pytest.mark.parametrize("mode,stages,payload", [
    ("prompt_only", ("content_brief", "outline"), {}),
    ("document_upload", ("content_brief", "outline"), {"files": ["document.pdf"]}),
    ("brief_disabled", ("outline",), {}),
    ("ui_outline", (), {"slides_markdown": ["# Page"] * 10}),
    ("source_restyle", (), {"source_mode": "source_content_restyle"}),
    ("raster_source", (), {"source_mode": "raster_reconstruction"}),
])
def test_fresh_setup_bootstraps_all_input_modes(tmp_path, monkeypatch, mode, stages, payload):
    async def scenario():
        world = await _world(tmp_path, monkeypatch, stages=stages, payload=payload)
        try:
            assert "_internal_svg_header_title_plan" not in world.job.request_payload
            assert world.job.request_payload["_internal_svg_header_design_plan"]
            assert await _enter(world, "preflight") == {}
            assert await _pages(world) == []  # Preflight is read-only.
            await _enter(world, "initialize")
            pages = await _pages(world)
            assert len(pages) == 10
            assert [page.role for page in pages] == ["cover"] + ["content"] * 9
            assert all(page.author_status == "pending" and page.author_started_at is None for page in pages)
            ids = [page.id for page in pages]
            await _enter(world, "initialize")
            assert [page.id for page in await _pages(world)] == ids
            assert await _enter(world, "preflight") == {}
        finally:
            await world.engine.dispose()
    asyncio.run(scenario())


@pytest.mark.parametrize("gate", ["initialize", "preflight"])
@pytest.mark.parametrize("violation", [
    "other_attempt", "other_admission", "other_receipt_attempt", "other_receipt_job",
    "unknown", "inflight", "unreported", "failed", "extra_author", "page_call",
    "request_count", "counter", "reserved", "cost", "budget", "slide_count", "expired",
    "published", "result_revision", "job_unknown", "operation_unknown", "stale_attempt",
    "missing_subset", "unexplained_receipt", "wrong_provider", "wrong_operation", "missing_receipt",
])
def test_bootstrap_rejects_unproven_history(tmp_path, monkeypatch, gate, violation):
    async def scenario():
        world = await _world(tmp_path, monkeypatch)
        try:
            async with world.maker() as session:
                job = await session.get(PresentationGenerationJob, world.job.id)
                operation = await session.get(WorkspaceOperation, world.operation_id)
                admission = await session.get(PublicOperationAdmission, world.admission_id)
                call = await session.get(PublicProviderLogicalCall, world.pairs[0][0].id)
                receipt = await session.get(ProviderUsageReceipt, world.pairs[0][1].id)
                if violation == "other_attempt":
                    changed, _ = await _setup_pair(job, admission.id, call.stage, attempt=2)
                    call.logical_call_ordinal = changed.logical_call_ordinal
                    call.idempotency_key_hash = changed.idempotency_key_hash
                elif violation == "other_admission":
                    foreign = PublicOperationAdmission(**{
                        **admission.model_dump(), "id": uuid.uuid4(), "operation_id": uuid.uuid4()})
                    session.add(foreign)
                    call.admission_id = foreign.id
                elif violation == "other_receipt_attempt":
                    _, changed = await _setup_pair(job, admission.id, call.stage, attempt=2)
                    receipt.receipt_key_hash = changed.receipt_key_hash
                elif violation == "other_receipt_job":
                    receipt.receipt_key_hash = sha256_hex(str(uuid.uuid4()).encode())
                elif violation == "unknown":
                    call.state, call.outcome = "unavailable", "public_provider_result_unknown"
                elif violation == "inflight":
                    call.state, call.outcome, call.reconciled_at = "reserved", None, None
                elif violation == "unreported":
                    receipt.usage_state, receipt.reported_cost_microunits = "unavailable", None
                    receipt.input_tokens = receipt.output_tokens = None
                elif violation == "failed":
                    call.state, call.outcome = "failed", "failed"
                    receipt.outcome = "failed"
                elif violation == "extra_author":
                    session.add_all(await _setup_pair(job, admission.id, "author"))
                    admission.initial_request_count += 1
                    admission.estimated_consumed_microunits += 3
                    admission.actual_consumed_microunits += 2
                elif violation == "page_call":
                    call.slide_index = 0
                elif violation == "request_count":
                    receipt.request_count = 2
                elif violation == "counter":
                    admission.initial_request_count += 1
                elif violation == "reserved":
                    admission.estimated_reserved_microunits = 1
                elif violation == "cost":
                    admission.actual_consumed_microunits += 1
                elif violation == "budget":
                    admission.planned_request_limit = 10
                elif violation == "slide_count":
                    admission.slide_count = 9
                elif violation == "expired":
                    admission.deadline_at = get_current_utc_datetime() - timedelta(seconds=1)
                elif violation == "published":
                    session.add(SlideModel(presentation=job.presentation_id, owner_id=world.owner,
                        layout_group="svg", layout="svg", index=0, content={}, properties={},
                        svg_content="<svg/>", source_format="svg"))
                elif violation == "result_revision":
                    operation.result_revision = 1
                elif violation == "job_unknown":
                    job.last_error = {"code": "public_provider_result_unknown"}
                elif violation == "operation_unknown":
                    operation.error_detail = {"inflight": {"stage": "author"}}
                elif violation == "stale_attempt":
                    operation.attempt_token = "new-attempt"
                elif violation == "missing_subset":
                    session.add(AuthoredSlideCheckpoint(job_id=job.id, slide_index=0, role="cover"))
                elif violation == "unexplained_receipt":
                    extra = ProviderUsageReceipt(**{
                        **receipt.model_dump(), "id": uuid.uuid4(), "receipt_key_hash": "f" * 64})
                    session.add(extra)
                elif violation == "wrong_provider":
                    receipt.provider = "anthropic"
                elif violation == "wrong_operation":
                    receipt.operation = "generate"
                elif violation == "missing_receipt":
                    await session.delete(receipt)
                await session.commit()
            with pytest.raises((RuntimeError, AuthoredStageError, ValueError)):
                await _enter(world, gate)
            assert len(await _pages(world)) == (1 if violation == "missing_subset" else 0)
        finally:
            await world.engine.dispose()
    asyncio.run(scenario())


def test_completed_schema_repair_setup_is_accounted(tmp_path, monkeypatch):
    async def scenario():
        world = await _world(tmp_path, monkeypatch)
        try:
            async with world.maker() as session:
                admission = await session.get(PublicOperationAdmission, world.admission_id)
                session.add_all(await _setup_pair(world.job, admission.id, "content_brief",
                                           slot="structured.schema-repair.attempt-1"))
                admission.retry_request_count += 1
                admission.estimated_consumed_microunits += 3
                admission.actual_consumed_microunits += 2
                await session.commit()
            await _enter(world, "preflight")
            await _enter(world, "initialize")
            assert len(await _pages(world)) == 10
        finally:
            await world.engine.dispose()
    asyncio.run(scenario())


def test_outline_density_expansion_setup_is_accounted(tmp_path, monkeypatch):
    """A thin outline spends one more outline-stage call under its own slot prefix."""
    from utils.llm_calls.outline_density import EXPANSION_SEMANTIC_SLOT_PREFIX
    from utils.structured_semantic_slots import structured_semantic_slot

    slot = structured_semantic_slot(
        validation_attempt=0, parse_attempt=0, prefix=EXPANSION_SEMANTIC_SLOT_PREFIX) + ".attempt-1"

    async def scenario():
        world = await _world(tmp_path, monkeypatch)
        try:
            async with world.maker() as session:
                admission = await session.get(PublicOperationAdmission, world.admission_id)
                session.add_all(await _setup_pair(world.job, admission.id, "outline", slot=slot))
                admission.initial_request_count += 1
                admission.planned_request_limit += 1
                admission.estimated_consumed_microunits += 3
                admission.actual_consumed_microunits += 2
                await session.commit()
            await _enter(world, "preflight")
            await _enter(world, "initialize")
            assert len(await _pages(world)) == 10
        finally:
            await world.engine.dispose()
    asyncio.run(scenario())


def test_outline_budget_retry_setup_is_accounted(tmp_path, monkeypatch):
    """An over-budget outline is rewritten once; that call is a retry in the outline stage."""
    from utils.llm_calls.generate_presentation_outlines import OUTLINE_BUDGET_RETRY_SLOT_SUFFIX

    slot = f"stream.primary{OUTLINE_BUDGET_RETRY_SLOT_SUFFIX}"

    async def scenario():
        world = await _world(tmp_path, monkeypatch)
        try:
            async with world.maker() as session:
                admission = await session.get(PublicOperationAdmission, world.admission_id)
                session.add_all(await _setup_pair(world.job, admission.id, "outline", slot=slot))
                admission.retry_request_count += 1
                admission.estimated_consumed_microunits += 3
                admission.actual_consumed_microunits += 2
                await session.commit()
            await _enter(world, "preflight")
            await _enter(world, "initialize")
            assert len(await _pages(world)) == 10
        finally:
            await world.engine.dispose()
    asyncio.run(scenario())


@pytest.mark.parametrize("suffix", [
    ".outline-retry",
    ".outline-retry.outline-budget-retry",
])
def test_outline_count_or_json_retry_setup_is_accounted(tmp_path, monkeypatch, suffix):
    """A short or unparseable outline is asked for once more under ``.outline-retry``.

    That slot is the page-count retry's, and the malformed-JSON retry shares it; the
    bootstrap must list it, or a deck that used either retry fails with
    ``svg_checkpoint_missing`` after its outline succeeded.
    """
    slot = f"stream.primary{suffix}"

    async def scenario():
        world = await _world(tmp_path, monkeypatch)
        try:
            async with world.maker() as session:
                admission = await session.get(PublicOperationAdmission, world.admission_id)
                session.add_all(await _setup_pair(world.job, admission.id, "outline", slot=slot, retry=True))
                admission.retry_request_count += 1
                admission.estimated_consumed_microunits += 3
                admission.actual_consumed_microunits += 2
                await session.commit()
            await _enter(world, "preflight")
            await _enter(world, "initialize")
            assert len(await _pages(world)) == 10
        finally:
            await world.engine.dispose()
    asyncio.run(scenario())


def test_prompt_only_initializer_accepts_reported_setup_without_title_plan(tmp_path, monkeypatch):
    """R10: two completed deck setup calls, pending header design, zero pages."""
    async def scenario():
        world = await _world(tmp_path, monkeypatch)
        try:
            assert "_internal_svg_header_title_plan" not in world.job.request_payload
            assert world.job.svg_style_snapshot["common_header_design_plan"]
            await _enter(world, "initialize")
            assert len(await _pages(world)) == 10
        finally:
            await world.engine.dispose()
    asyncio.run(scenario())


def test_staged_preparation_does_not_fabricate_sealed_title_usage(tmp_path, monkeypatch):
    from services.svg_common_header_title_budget import seal_new_external_header_title_plan

    async def scenario():
        request = GeneratePresentationRequest(content="External outline", strategy="svg", common_header_mode="uniform",
            slides_markdown=["Business content without a headline"] * 10)
        plan = seal_new_external_header_title_plan(request)
        world = await _world(tmp_path, monkeypatch, stages=(),
                             payload={"_internal_svg_header_title_plan": plan})
        try:
            assert plan is not None
            assert await _enter(world, "preflight") == {}
            with pytest.raises(RuntimeError, match="svg_checkpoint_missing"):
                await _enter(world, "initialize")
            assert await _pages(world) == []
        finally:
            await world.engine.dispose()
    asyncio.run(scenario())


# --- a retried attempt: the earlier attempts' setup calls are part of the history -----------------

async def _retried_attempt_ledger(job, admission_id, *, failed="unavailable", attempt=2):
    """The ledger of operation 230d6e9d (2026-11-19), attempt 2 reaching the bootstrap.

    Attempt 1 made a content brief, its timeout retry, and an outline whose reply was not valid
    JSON (a failed call the provider never reported usage for); attempt 2 repeated the brief and
    its retry and made the outline that succeeded.
    """
    from utils.llm_calls.generate_content_brief import BRIEF_RETRY_SLOT_SUFFIX

    brief = "structured.initial.attempt-1"
    brief_retry = f"structured.initial{BRIEF_RETRY_SLOT_SUFFIX}.attempt-1"
    return [
        await _setup_pair(job, admission_id, "content_brief", attempt=1, slot=brief),
        await _setup_pair(job, admission_id, "content_brief", attempt=1, slot=brief_retry, retry=True),
        await _setup_pair(job, admission_id, "outline", attempt=1, slot="stream.primary", failed=failed),
        await _setup_pair(job, admission_id, "content_brief", attempt=attempt, slot=brief),
        await _setup_pair(job, admission_id, "content_brief", attempt=attempt, slot=brief_retry, retry=True),
        await _setup_pair(job, admission_id, "outline", attempt=attempt, slot="stream.primary"),
    ]


async def _retried_world(tmp_path, monkeypatch, *, failed="unavailable", mutate=None):
    world = await _world(tmp_path, monkeypatch, stages=())
    async with world.maker() as session:
        stored = await session.get(PresentationGenerationJob, world.job.id)
        stored.attempt_number = 2
        operation = await session.get(WorkspaceOperation, world.operation_id)
        operation.attempt_number = 2
        admission = await session.get(PublicOperationAdmission, world.admission_id)
        pairs = await _retried_attempt_ledger(stored, admission.id, failed=failed)
        session.add_all([item for pair in pairs for item in pair])
        # Four calls are initial/resume and two are retries; every call estimates 3. The failed
        # call without usage is booked at its estimate, the others at their reported 2.
        admission.initial_request_count = 4
        admission.retry_request_count = 2
        admission.planned_request_limit = 55
        admission.estimated_consumed_microunits = 18
        admission.actual_consumed_microunits = 5 * 2 + (2 if failed == "reported" else 3)
        admission.actual_cost_unavailable_count = 0 if failed == "reported" else 1
        if mutate is not None:
            await session.flush()
            await mutate(session, stored, operation, admission, pairs)
        await session.commit()
    world.job.attempt_number = 2
    return world


@pytest.mark.parametrize("failed", ["unavailable", "reported", "cancelled"])
def test_a_retried_attempt_accounts_for_the_earlier_attempts_setup_calls(tmp_path, monkeypatch, failed):
    async def scenario():
        world = await _retried_world(tmp_path, monkeypatch, failed=failed)
        try:
            # The staged preflight delegates a later attempt to the same verification.
            assert await _enter(world, "preflight") == {}
            await _enter(world, "initialize")
            assert len(await _pages(world)) == 10
        finally:
            await world.engine.dispose()
    asyncio.run(scenario())


def test_the_staged_preflight_still_refuses_a_resumed_job_without_checkpoints(tmp_path, monkeypatch):
    """Only the attempt shortcut was removed: an explicit resume (``resume_count``) stays refused."""
    async def scenario():
        world = await _retried_world(tmp_path, monkeypatch)
        try:
            world.job.resume_count = 1
            with pytest.raises(RuntimeError, match="svg_checkpoint_missing"):
                await _enter(world, "preflight")
        finally:
            await world.engine.dispose()
    asyncio.run(scenario())


@pytest.mark.parametrize("violation", [
    "unavailable_count_low", "unavailable_count_high",
    "earlier_failure_is_a_success_without_usage", "future_attempt", "earlier_receipt_missing",
    "unknown_slot", "cost_not_booked_at_estimate", "failed_call_in_page_stage",
])
@pytest.mark.parametrize("gate", ["initialize", "preflight"])
def test_a_retried_attempt_still_rejects_an_unproven_history(tmp_path, monkeypatch, violation, gate):
    async def mutate(session, job, operation, admission, pairs):
        failed_call, failed_receipt = pairs[2]
        if violation == "unavailable_count_low":
            admission.actual_cost_unavailable_count = 0
        elif violation == "unavailable_count_high":
            admission.actual_cost_unavailable_count = 2
        elif violation == "earlier_failure_is_a_success_without_usage":
            failed_call.outcome = failed_receipt.outcome = "succeeded"
        elif violation == "future_attempt":
            session.add_all(await _setup_pair(job, admission.id, "outline", attempt=3, slot="stream.primary"))
            admission.initial_request_count += 1
            admission.estimated_consumed_microunits += 3
            admission.actual_consumed_microunits += 2
        elif violation == "earlier_receipt_missing":
            await session.delete(failed_receipt)
        elif violation == "unknown_slot":
            session.add_all(await _setup_pair(job, admission.id, "outline", attempt=1, slot="stream.primary.unlisted"))
            admission.initial_request_count += 1
            admission.estimated_consumed_microunits += 3
            admission.actual_consumed_microunits += 2
        elif violation == "cost_not_booked_at_estimate":
            admission.actual_consumed_microunits -= 3
        elif violation == "failed_call_in_page_stage":
            failed_call.slide_index = 0

    async def scenario():
        world = await _retried_world(tmp_path, monkeypatch, mutate=mutate)
        try:
            with pytest.raises((RuntimeError, AuthoredStageError, ValueError)):
                await _enter(world, gate)
            assert len(await _pages(world)) == 0
        finally:
            await world.engine.dispose()
    asyncio.run(scenario())


@pytest.mark.parametrize("failed", ["unavailable", "reported", "cancelled"])
def test_a_failed_call_the_stage_asked_again_after_in_the_same_attempt_is_accounted(
    tmp_path, monkeypatch, failed,
):
    """Live run, 2026-11-19: the outline reply was not valid JSON (a failed call, no usage reported)
    and the same attempt asked once more under the outline-retry slot, which succeeded."""
    from utils.llm_calls.generate_presentation_outlines import OUTLINE_RETRY_SLOT_SUFFIX

    async def scenario():
        world = await _world(tmp_path, monkeypatch, stages=())
        try:
            async with world.maker() as session:
                admission = await session.get(PublicOperationAdmission, world.admission_id)
                pairs = [
                    await _setup_pair(world.job, admission.id, "content_brief"),
                    await _setup_pair(world.job, admission.id, "outline", slot="stream.primary", failed=failed),
                    await _setup_pair(world.job, admission.id, "outline",
                                slot=f"stream.primary{OUTLINE_RETRY_SLOT_SUFFIX}", retry=True),
                ]
                session.add_all([item for pair in pairs for item in pair])
                admission.initial_request_count = 2
                admission.retry_request_count = 1
                admission.estimated_consumed_microunits = 9
                admission.actual_consumed_microunits = 2 + (2 if failed == "reported" else 3) + 2
                admission.actual_cost_unavailable_count = 0 if failed == "reported" else 1
                await session.commit()
            await _enter(world, "preflight")
            await _enter(world, "initialize")
            assert len(await _pages(world)) == 10
        finally:
            await world.engine.dispose()
    asyncio.run(scenario())


# --- ledgers written by the producer itself (shapes found in real stored rows, 2026-11-20) --------

_BRIEF_ROUND = "structured.initial"


async def _produced_world(tmp_path, monkeypatch, *, attempt, calls):
    """A world whose whole setup ledger is written by the real producer (``_produced_setup_calls``).

    ``calls`` lists ``(operation attempt, stage, slot, is_retry, replies)`` per call site, in the
    order the pipeline makes them. The admission books the calls as its reconcile does: a call
    without a reported cost at its estimate, counted in ``actual_cost_unavailable_count``.
    """
    world = await _world(tmp_path, monkeypatch, stages=())
    async with world.maker() as session:
        stored = await session.get(PresentationGenerationJob, world.job.id)
        stored.attempt_number = attempt
        operation = await session.get(WorkspaceOperation, world.operation_id)
        operation.attempt_number = attempt
        admission = await session.get(PublicOperationAdmission, world.admission_id)
        pairs = []
        for call_attempt, stage, slot, is_retry, replies in calls:
            pairs += await _produced_setup_calls(stored, admission.id, stage, attempt=call_attempt,
                                                 slot=slot, is_retry=is_retry, replies=replies)
        session.add_all([item for pair in pairs for item in pair])
        ledger = [call for call, _ in pairs]
        admission.initial_request_count = sum(call.retry_class != "retry" for call in ledger)
        admission.retry_request_count = sum(call.retry_class == "retry" for call in ledger)
        admission.estimated_consumed_microunits = sum(call.estimated_cost_microunits for call in ledger)
        admission.actual_consumed_microunits = sum(
            call.estimated_cost_microunits if call.actual_cost_microunits is None
            else call.actual_cost_microunits for call in ledger)
        admission.actual_cost_unavailable_count = sum(call.actual_cost_microunits is None for call in ledger)
        await session.commit()
    world.job.attempt_number = attempt
    world.pairs = pairs
    return world


@pytest.mark.parametrize("brief_replies", [["transient", "ok"], ["transient", "transient"]])
@pytest.mark.parametrize("gate", ["initialize", "preflight"])
def test_a_brief_call_sent_again_after_a_transient_error_is_accounted(
    tmp_path, monkeypatch, brief_replies, gate,
):
    """Operation 9e5e12ef (2026-11-20): the content brief hit a transient provider error and
    ``utils.llm_utils`` sent it again under ``.attempt-2``, a slot the bootstrap did not list, so a
    first attempt was refused although its retry had been admitted and accounted."""
    async def scenario():
        world = await _produced_world(tmp_path, monkeypatch, attempt=1, calls=[
            (1, "content_brief", _BRIEF_ROUND, False, brief_replies),
            (1, "outline", "stream.primary", False, ["ok"]),
        ])
        try:
            (first, first_receipt), (again, again_receipt) = world.pairs[:2]
            assert (first.outcome, first.retry_class, first_receipt.retry_class) == ("failed", "initial", "initial")
            assert (again.retry_class, again_receipt.retry_class) == ("retry", "retry")
            if gate == "preflight":
                assert await _enter(world, "preflight") == {}
            else:
                await _enter(world, "initialize")
                assert len(await _pages(world)) == 10
        finally:
            await world.engine.dispose()
    asyncio.run(scenario())


def _attempt_calls(attempt, *, brief, outline):
    return [(attempt, "content_brief", _BRIEF_ROUND, False, brief),
            (attempt, "outline", "stream.primary", False, outline)]


@pytest.mark.parametrize("gate", ["initialize", "preflight"])
def test_a_later_attempt_after_attempts_whose_setup_calls_all_failed_is_accounted(
    tmp_path, monkeypatch, gate,
):
    """Operations 8d55a9fc and 34d303d5 (2026-11-20): in attempts 1 and 2 the brief failed twice
    with transient errors and the outline failed. Attempt 2's calls were reserved as ``resume``
    (the retried try as ``retry``) while their receipts said ``initial``; the receipts now carry
    the reserved class, so attempt 3 verifies once its own setup succeeds."""
    async def scenario():
        failing = dict(brief=["transient", "transient"], outline=["failed"])
        world = await _produced_world(tmp_path, monkeypatch, attempt=3, calls=[
            *_attempt_calls(1, **failing), *_attempt_calls(2, **failing),
            *_attempt_calls(3, brief=["ok"], outline=["ok"]),
        ])
        try:
            classes = [(call.retry_class, receipt.retry_class, call.outcome) for call, receipt in world.pairs]
            assert classes == [
                ("initial", "initial", "failed"), ("retry", "retry", "failed"), ("initial", "initial", "failed"),
                ("resume", "resume", "failed"), ("retry", "retry", "failed"), ("resume", "resume", "failed"),
                ("resume", "resume", "succeeded"), ("resume", "resume", "succeeded"),
            ]
            if gate == "preflight":
                assert await _enter(world, "preflight") == {}
            else:
                await _enter(world, "initialize")
                assert len(await _pages(world)) == 10
        finally:
            await world.engine.dispose()
    asyncio.run(scenario())


@pytest.mark.parametrize("gate", ["initialize", "preflight"])
def test_a_later_attempt_whose_setup_calls_succeeded_is_accounted(tmp_path, monkeypatch, gate):
    """Attempt 1 made the brief and failed at the outline; attempt 2 made both again and they
    succeeded. Before the producer fix the successful ``resume`` calls had ``initial`` receipts."""
    async def scenario():
        world = await _produced_world(tmp_path, monkeypatch, attempt=2, calls=[
            *_attempt_calls(1, brief=["ok"], outline=["failed"]),
            *_attempt_calls(2, brief=["ok"], outline=["ok"]),
        ])
        try:
            assert [receipt.retry_class for _, receipt in world.pairs] == ["initial", "initial", "resume", "resume"]
            if gate == "preflight":
                assert await _enter(world, "preflight") == {}
            else:
                await _enter(world, "initialize")
                assert len(await _pages(world)) == 10
        finally:
            await world.engine.dispose()
    asyncio.run(scenario())


@pytest.mark.parametrize("index", [2, 3])
def test_a_receipt_with_the_class_the_previous_producer_wrote_is_still_refused(tmp_path, monkeypatch, index):
    """Ledgers stored before the fix keep their ``initial`` receipts for ``resume`` calls; the
    verifier stays strict and refuses them."""
    async def scenario():
        world = await _produced_world(tmp_path, monkeypatch, attempt=2, calls=[
            *_attempt_calls(1, brief=["ok"], outline=["failed"]),
            *_attempt_calls(2, brief=["ok"], outline=["ok"]),
        ])
        try:
            async with world.maker() as session:
                receipt = await session.get(ProviderUsageReceipt, world.pairs[index][1].id)
                assert receipt.retry_class == "resume"
                receipt.retry_class = "initial"
                await session.commit()
            with pytest.raises(RuntimeError, match="svg_checkpoint_missing"):
                await _enter(world, "initialize")
            assert await _pages(world) == []
        finally:
            await world.engine.dispose()
    asyncio.run(scenario())


def test_the_catalogue_lists_every_transient_try_the_retry_loop_can_make(monkeypatch):
    """The ``.attempt-N`` slots follow ``TRANSIENT_LLM_MAX_ATTEMPTS``, and every try after the
    first is a retry, as ``_generate_structured_content_with_transient_retries`` admits it."""
    monkeypatch.setattr(llm_utils, "TRANSIENT_LLM_MAX_ATTEMPTS", 3)
    for stage, slots in checkpoints.setup_slot_catalogue().items():
        flags = dict(slots)
        firsts = [slot for slot in flags if slot.endswith(".attempt-1")]
        assert firsts, stage
        for slot in firsts:
            base = slot.removesuffix(".attempt-1")
            assert [flags.get(f"{base}.attempt-{n}") for n in (2, 3)] == [True, True], slot
            assert f"{base}.attempt-4" not in flags


def test_every_slot_constant_a_setup_producer_exports_is_in_the_verifiers_catalogue():
    """A producer that adds a slot suffix or prefix must list it for the bootstrap.

    ``stream.primary.outline-retry`` and ``.brief-retry`` were spent by producers and missing from
    the verifier's list, so decks that used them failed with ``svg_checkpoint_missing``.
    """
    import importlib
    import inspect
    import re

    producers = [
        "utils.llm_calls.generate_content_brief",
        "utils.llm_calls.generate_presentation_outlines",
        "utils.llm_calls.outline_density",
        "utils.llm_calls.outline_density_ceiling",
    ]
    exported = {
        f"{module}.{name}"
        for module in producers
        for name in vars(importlib.import_module(module))
        if re.search(r"(_SLOT_SUFFIX|SEMANTIC_SLOT_PREFIX)$", name)
    }
    assert exported, "the producers export no slot constants; the pattern is out of date"
    catalogue_source = inspect.getsource(checkpoints.setup_slot_catalogue)
    missing = sorted(name for name in exported if name.rsplit(".", 1)[1] not in catalogue_source)
    assert not missing, f"slot constants missing from setup_slot_catalogue: {missing}"
