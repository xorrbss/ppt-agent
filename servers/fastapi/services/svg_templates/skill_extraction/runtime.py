"""One paid design request per opted-in template analysis operation.

The registration transaction still owns its uncommitted image references.
Provider reservations and scalar audit events use separate transactions, so
rolling back a failed draft cannot re-enable an uncertain dispatch.
"""
from __future__ import annotations

from contextlib import nullcontext
from copy import copy
from dataclasses import dataclass
from io import BytesIO
import os
import re
from time import monotonic
from uuid import UUID, uuid5

from fastapi import HTTPException
from llmai.shared import ImageContentPart, JSONSchemaResponse, TextContentPart, UserMessage
from PIL import Image
from sqlalchemy import select

from enums.llm_provider import LLMProvider
from models.sql.workspace import WorkspaceOperation
from services.artifact_store import configured_public_artifact_service
from services.database import async_session_maker
from services.generation_core.authoring.skill_usage import (
    SkillUsageRequest, SkillUsageScope, normalize_skill_call_usage,
)
from services.provider_durable_admission import DetachedDurableLease, reconcile_provider_call_detached
from services.provider_durable_runtime import (
    admit_provider_rpm_and_circuit, register_durable_budget, reserve_provider_call,
)
from services.provider_pricing_registry import PublicProviderPricingUnavailable, resolve_public_provider_pricing
from services.provider_runtime_primitives import JobKillConditions
from services.provider_usage_instrumentation import _reported_cost, _runtime_state
from services.references import admit_reference_snapshot
from services.svg_templates.catalog import analysis_scope, get_template, principal
from services.svg_templates.skill_extraction.request import (
    EXTRACTION_EFFORT as _EFFORT, EXTRACTION_MODEL as _MODEL,
    build_design_extraction_request, observed_page_fonts, parse_design_extraction_response,
)
from services.svg_templates.source_review import verify_source_review_assets
from services.workspace_service import append_workspace_operation_event
from utils.datetime_utils import as_utc, get_current_utc_datetime
from utils.env_settings.provider_credentials import provider_optional_limit, provider_required_int
from utils.generation_model import generation_model_settings
from utils.get_env import get_codex_access_token_env, get_codex_refresh_token_env
from utils.hashing import canonical_json_digest, sha256_hex
from utils.llm_config import disable_thinking, enforce_llm_egress_policy, get_client, get_llm_config
from utils.llm_content_extraction import extract_structured_content
from utils.llm_provider import generation_provider_admission, resolve_generation_provider
from utils.llm_utils import _await_provider_call
from utils.provider_idempotency import PROVIDER_CALL_TIMEOUT_SECONDS, provider_generate_call
from utils.provider_overload import ProviderOutcomeError, safe_provider_diagnostics
from utils.runtime_settings import (
    RuntimeSettings, get_published_process_runtime_settings, resolve_runtime_settings, runtime_settings_context,
)
from utils.stage_model_tiers import tiered_generate_kwargs


_SERVICE = "svg.template.analyze.design"
_SCOPE = "svg_template_design_operation_unbound"
_IMAGE = "svg_template_design_source_image_invalid"
_POLICY = "svg_template_design_extraction_model_effort_mismatch"
_CAPABILITIES = ("structuredOutput", "vision", "thinking")
_SUBSCRIPTION_PRESET = "astra63-low"
_SVG = {"generation_mode": "standard", "mode": "svg", "version": "v1-standard",
        "theme": {"mode": "svg"}, "profile_driver_id": "svg-v1", "profile_schema_version": 1}


@dataclass(frozen=True)
class _OperationFence:
    attempt_token: str
    fencing_token: int
    request_hash: str
    template_id: str
    skill_provider: str | None = None
    improvement_digest: str | None = None
    improvement_source_digest: str | None = None
    visual_review_policy: str | None = None
    generation_prompt_digest: str | None = None


async def _operation(session, operation_id, *, lock=False):
    query = select(WorkspaceOperation).where(
        WorkspaceOperation.id == operation_id, *analysis_scope(*principal()),
    )
    if lock:
        query = query.with_for_update(key_share=True)
    row = await session.scalar(query.execution_options(populate_existing=True))
    if row is None:
        raise ValueError(_SCOPE)
    return row


def _fence(row, provenance) -> _OperationFence:
    now = get_current_utc_datetime()
    payload = row.request_payload.get("generation_settings", {}).get("svg_template_registration") or {}
    if (row.state != "running" or row.cancel_requested_at is not None
            or not row.attempt_token or row.max_attempts != 1 or row.attempt_number != 1
            or row.retry_of_operation_id is not None or row.contract_version == "public-operation/v2"
            or row.lease_expires_at is None or as_utc(row.lease_expires_at) <= now
            or (row.deadline_at is not None and as_utc(row.deadline_at) <= now)
            or payload.get("design_instructions") is not None or not payload.get("template_id")):
        raise ValueError(_SCOPE)
    identity = (row.attempt_token, row.fencing_token, row.request_hash, payload["template_id"])
    improving = "ai_improve" in payload or "improvement_source" in payload
    if "skill_provider" in payload and (
        payload["skill_provider"] != LLMProvider.CODEX.value or improving
        or payload.get("extract_design_skill") is not True or "generation_prompt_digest" in provenance
    ):
        raise ValueError(_SCOPE)
    policy = payload.get("visual_review_policy")
    if "visual_review_policy" in payload:
        from services.svg_templates.extraction.bundle import VISUAL_REVIEW_POLICY
        if (policy != VISUAL_REVIEW_POLICY or improving or payload.get("extract_design_skill") is not True
                or payload.get("analyze_all_pages") is not True or payload.get("source_pages") is not None):
            raise ValueError(_SCOPE)
    if "generation_prompt_digest" in provenance:
        prompt = payload.get("generation_prompt")
        if (payload.get("generated_source") is not True or type(prompt) is not str or not prompt.strip()
                or canonical_json_digest(prompt) != provenance["generation_prompt_digest"]
                or improving or "extract_design_skill" in payload or payload.get("source_snapshot_id") is not None
                or payload.get("expected_head_revision", 0) != 0):
            raise ValueError(_SCOPE)
        return _OperationFence(*identity, generation_prompt_digest=provenance["generation_prompt_digest"])
    if ("generated_source" in payload or "generation_prompt" in payload
            or payload.get("registration_mode") != "framed"
            or payload.get("source_snapshot_id") != provenance["snapshot_id"]):
        raise ValueError(_SCOPE)
    if improving:
        if ("extract_design_skill" in payload or not payload.get("ai_improve")
                or not payload.get("improvement_source") or payload.get("expected_head_revision") != 0):
            raise ValueError(_SCOPE)
    elif payload.get("extract_design_skill") is not True:
        raise ValueError(_SCOPE)
    return _OperationFence(
        *identity, skill_provider=payload.get("skill_provider"),
        improvement_digest=canonical_json_digest(payload.get("ai_improve")),
        improvement_source_digest=canonical_json_digest(payload.get("improvement_source")),
        visual_review_policy=policy,
    )


async def _source_images(session, operation_id, request, review_evidence):
    owner, tenant = principal()
    service = configured_public_artifact_service()
    if review_evidence["schema_version"] == "svg-template-review/v3":
        # Also verifies the original PDF capture receipt and producer identity.
        await verify_source_review_assets(session, review_evidence)
    parts = []
    review_images = request.get("review_images")
    if review_images is None:
        review_images = [(True, item) for item in request["image_refs"]]
    elif (canonical_json_digest([item for _, item in review_images]) != request["validation"].get("all_images_digest")
          or [item for selected, item in review_images if selected] != request["image_refs"]):
        raise ValueError(_IMAGE)
    for selected, item in review_images:
        artifact_id = UUID(item["artifact_id"])
        ref = await service.resolve_ref(session, artifact_id=artifact_id, owner_id=owner, tenant_id=tenant,
                                        expected_digest=item["sha256"], check_object=False)
        if (ref.artifact_id != artifact_id or ref.owner_id != owner or ref.tenant_id != tenant
                or ref.created_by_operation_id != operation_id or ref.kind != "image-derivative"
                or ref.media_type != "image/png" or ref.sha256 != item["sha256"]):
            raise ValueError(_IMAGE)
        data, proof = await service.read_verified_ref_bytes(ref, max_bytes=32 * 1024 * 1024)
        if not proof.covers(ref) or sha256_hex(data) != item["sha256"]:
            raise ValueError(_IMAGE)
        try:
            with Image.open(BytesIO(data), formats=["PNG"]) as png:
                if png.format != "PNG" or getattr(png, "is_animated", False):
                    raise ValueError(_IMAGE)
                png.verify()
        except (OSError, SyntaxError, Image.DecompressionBombError):
            raise ValueError(_IMAGE) from None
        if selected:
            parts.append(ImageContentPart(data=data, mime_type=ref.media_type))
    if not parts:
        raise ValueError(_IMAGE)
    return parts


def _pricing(provider, settings):
    # A missing catalog is distinct from a missing model in a configured
    # catalog. Never infer a free call when a monetary limit is enforced.
    if not (settings.get_env("PUBLIC_PROVIDER_PRICING_REVISION")
            or settings.get_env("PUBLIC_PROVIDER_PRICING_CATALOG")
            or provider_optional_limit("PROVIDER_JOB_ACTUAL_BUDGET_MICROUNITS") is not None):
        return None
    try:
        return resolve_public_provider_pricing(provider_id=provider, model_id=_MODEL, settings=settings)
    except PublicProviderPricingUnavailable:
        raise ValueError("svg_template_design_extraction_model_unpriced") from None


def require_codex_extraction_settings(settings: RuntimeSettings | None = None) -> RuntimeSettings:
    """Validate an explicit subscription request without building a client or refreshing tokens."""
    snapshot = settings if settings is not None else resolve_runtime_settings()
    local = os.environ.get("PRESENTON_LOCAL_CODEX_PRESET") == _SUBSCRIPTION_PRESET
    try:
        if local:
            # The preset authorizes the local account, never the extraction effort.
            snapshot = generation_model_settings(_SUBSCRIPTION_PRESET, settings=snapshot)
        admission = resolve_generation_provider(_SVG, required_capabilities=_CAPABILITIES, settings=snapshot)
        if admission.provider_id != LLMProvider.CODEX.value or disable_thinking(snapshot):
            raise ValueError(_POLICY)
        if not (get_codex_access_token_env(snapshot) or "").strip() or (
            local and not (get_codex_refresh_token_env(snapshot) or "").strip()
        ):
            raise HTTPException(422, "codex_generation_account_required")
        if not local:
            # Native Codex keeps the normal extraction pricing policy. The
            # managed preset already checked its mandatory exact catalog rate.
            _pricing(admission.provider_id, snapshot)
    except (ValueError, RuntimeError):
        raise HTTPException(422, "svg_template_design_extraction_codex_unavailable") from None
    return snapshot.with_overrides({"CODEX_MODEL": _MODEL, "CODEX_REASONING_EFFORT": _EFFORT})


def _prepare_call(settings, provider, request, images, key):
    if request["model"] != _MODEL or request["effort"] != _EFFORT or disable_thinking(settings):
        raise ValueError(_POLICY)
    kwargs = tiered_generate_kwargs(provider, {
        "model": request["model"], "stream": False,
        "messages": [UserMessage(content=[TextContentPart(text=request["prompt"]), *images])],
        "response_format": JSONSchemaResponse(name="design_skill", json_schema=request["response_schema"], strict=True),
        "extra_body": {"reasoning": {"effort": request["effort"]}},
    })
    if kwargs["model"] != _MODEL or kwargs["extra_body"]["reasoning"]["effort"] != _EFFORT:
        raise ValueError(_POLICY)
    client = copy(get_client(config=get_llm_config(settings)))
    # A transport retry would be a second physical request under one reservation.
    if not callable(getattr(getattr(client, "_client", None), "with_options", None)):
        raise ValueError("svg_template_design_single_call_transport_required")
    client._client = client._client.with_options(max_retries=0, timeout=PROVIDER_CALL_TIMEOUT_SECONDS)
    return provider_generate_call(client, provider_id=provider, kwargs=kwargs, idempotency_key=key,
                                  timeout_seconds=PROVIDER_CALL_TIMEOUT_SECONDS,
                                  wall_timeout_seconds=PROVIDER_CALL_TIMEOUT_SECONDS)


def _design_event(receipt, stage):
    kind = "improvement" if "improvement_level" in receipt else "extraction"
    if "generation_prompt_digest" in receipt:
        kind = "generation"
    return f"design.{kind}.{stage}"


async def _reserve(operation_id, provenance, fence, key, receipt, limits, estimate):
    """A unique workspace reservation is independent of regenerated image IDs."""
    owner, tenant = principal()
    async with async_session_maker() as db:
        row = await _operation(db, operation_id, lock=True)
        template = await get_template(db, fence.template_id)
        if template.draft_operation_id != operation_id or _fence(row, provenance) != fence:
            raise ValueError(_SCOPE)
        budget = await register_durable_budget(
            db, tenant_id=tenant, owner_id=owner, job_id=None, workspace_operation_id=operation_id,
            estimated_limit=limits[0], actual_limit=limits[1],
        )
        await admit_provider_rpm_and_circuit(
            db, service_key=_SERVICE, requests_per_minute=provider_required_int("PROVIDER_RPM", 60),
            failure_threshold=provider_required_int("PROVIDER_CIRCUIT_FAILURE_THRESHOLD", 5),
            reset_seconds=provider_required_int("PROVIDER_CIRCUIT_RESET_SECONDS", 30),
        )
        reservation = await reserve_provider_call(
            db, budget_id=budget.id, reservation_key_hash=key, estimated_cost=estimate,
            lease_seconds=provider_required_int("PROVIDER_RESERVATION_LEASE_SECONDS", 120),
        )
        event = _design_event(receipt, "reserved")
        await append_workspace_operation_event(db, operation=row, event_type=event,
                                               payload=receipt)
        if _fence(row, provenance) != fence:
            raise ValueError(_SCOPE)
        await db.commit()
    return DetachedDurableLease(reservation, _SERVICE)


async def _record(operation_id, payload):
    # ProviderUsageReceipt has a generation-job FK. A registration's billable
    # authority is its WorkspaceOperation, even when its draft never commits.
    async with async_session_maker() as db:
        row = await _operation(db, operation_id, lock=True)
        event = _design_event(payload, "usage")
        await append_workspace_operation_event(db, operation=row, event_type=event,
                                               payload=payload)
        await db.commit()


async def _local_lease(operation_id, key, limits, estimate):
    # Use the shared queue and circuit, without inventing a presentation job.
    runtime = _runtime_state()
    identity = str(operation_id)
    async with runtime.registration_lock:
        if identity not in runtime.registered_jobs:
            total = provider_optional_limit("PROVIDER_JOB_MAX_TOTAL_REQUESTS")
            await runtime.control.register_job(
                identity, estimated_budget_microunits=limits[0], actual_budget_microunits=limits[1],
                kill_conditions=JobKillConditions(
                    deadline_seconds=provider_optional_limit("PROVIDER_JOB_DEADLINE_SECONDS"),
                    max_total_requests=min(total, 1) if total is not None else 1, max_retry_requests=0,
                    max_consecutive_failures=provider_optional_limit("PROVIDER_JOB_MAX_CONSECUTIVE_FAILURES"),
                ),
            )
            runtime.registered_jobs.add(identity)
            runtime.latest_job_keys[identity] = identity
    return await runtime.control.admit(identity, key, estimated_cost_microunits=estimate)


def _usage(operation_id, provider, pricing, call, response, started):
    terminal = call.terminal_outcome
    if terminal is not None and terminal.usage is not None:
        response = terminal
    usage = normalize_skill_call_usage(
        scope=SkillUsageScope(operation_id, 1),
        request=SkillUsageRequest(provider, _MODEL, _EFFORT, pricing.revision if pricing else None),
        call_id=uuid5(operation_id, _SERVICE), provider_call_response=response,
        elapsed_ms=(monotonic() - started) * 1000, retry_class="initial", bounded_receipt=call.receipt,
    )
    cost = None
    if usage.input_tokens is not None and usage.output_tokens is not None:
        cost = _reported_cost(pricing, usage.input_tokens, usage.output_tokens,
                              usage.cached_input_tokens, usage.cache_write_input_tokens)
    return {"input_tokens": usage.input_tokens, "output_tokens": usage.output_tokens,
            "cached_input_tokens": usage.cached_input_tokens, "cache_write_input_tokens": usage.cache_write_input_tokens,
            "actual_cost_microunits": cost, "elapsed_ms": usage.elapsed_ms,
            "physical_call_count": usage.physical_call_count, "overload_retry_count": usage.overload_retry_count}


async def _await_design_call(call):
    # Structured SDK calls can retain their HTTP exception instead of a normalized outcome.
    try:
        return await _await_provider_call(call)
    except Exception as error:
        code = error.code if isinstance(error, ProviderOutcomeError) else None
        diagnostics = safe_provider_diagnostics(error)
        if code == "public_provider_call_timeout" or isinstance(error, TimeoutError):
            raise ValueError("svg_template_design_extraction_provider_timeout") from None
        if code == "public_provider_overload" or diagnostics.get("httpStatus") in (429, 503):
            raise ValueError("svg_template_design_extraction_provider_overload") from None
        raise


async def _dispatch(operation_id, request, images, provenance, fence, settings, provider, *,
                    visual_analysis=None, codex_base=None):
    if fence.skill_provider is not None and (
        provider != fence.skill_provider or codex_base is None or provider != LLMProvider.CODEX.value
        or "generation_prompt_digest" in provenance or "ai_improve" in request.get("validation", {})
    ):
        raise ValueError(_SCOPE)
    if provider not in (LLMProvider.CODEX.value, LLMProvider.OPENAI.value):
        raise ValueError("svg_template_design_extraction_provider_unsupported")
    pricing = _pricing(provider, settings)
    limits = (provider_optional_limit("PROVIDER_JOB_ESTIMATED_BUDGET_MICROUNITS"),
              provider_optional_limit("PROVIDER_JOB_ACTUAL_BUDGET_MICROUNITS"))
    estimate = provider_optional_limit("PROVIDER_CALL_ESTIMATED_COST_MICROUNITS")
    if estimate is None:
        estimate = 1  # Same conservative nonzero unit as provider_call_admission.
    key = sha256_hex(f"{_SERVICE}:{operation_id}".encode())
    generated = "generation_prompt_digest" in provenance
    if generated and images:
        raise ValueError(_SCOPE)
    digest_key = "generation_prompt_digest" if generated else "source_digest"
    receipt = {"request_digest": canonical_json_digest(request), digest_key: provenance[digest_key],
               "image_count": len(images), "model": _MODEL, "effort": _EFFORT, "provider": provider,
               "pricing_revision": pricing.revision if pricing else None, "estimated_cost_microunits": estimate}
    if improvement := request.get("validation", {}).get("ai_improve"):
        receipt["improvement_level"] = improvement["level"]
    enforce_llm_egress_policy(settings)
    call = _prepare_call(settings, provider, request, images, key)
    local = await _local_lease(operation_id, key, limits, estimate)
    durable = response = cost = None
    outcome = "failure"
    try:
        durable = await _reserve(operation_id, provenance, fence, key, receipt, limits, estimate)
        started = monotonic()
        try:
            if fence.skill_provider is not None:
                # Recheck after queueing against the unmodified policy. The scoped
                # LLM override itself must never authorize a revoked local preset.
                live = require_codex_extraction_settings(get_published_process_runtime_settings() or codex_base)
                if (live.get("CODEX_ACCOUNT_ID") != settings.get("CODEX_ACCOUNT_ID")
                        or _pricing(provider, live) != pricing):
                    raise ValueError(_POLICY)
            enforce_llm_egress_policy(settings)
            response = await _await_design_call(call)
            if getattr(response, "model", None) not in (None, _MODEL):
                raise ValueError(_POLICY)
            if call.terminal_outcome is not None and call.terminal_outcome.output_truncated:
                raise ValueError("svg_template_design_extraction_incomplete")
            outcome = "success"
        finally:
            try:
                usage = _usage(operation_id, provider, pricing, call, response, started)
                cost = usage["actual_cost_microunits"]
                await _record(operation_id, {**receipt, **usage, "outcome": outcome})
            finally:
                await reconcile_provider_call_detached(durable, actual_cost=cost, outcome=outcome)
    finally:
        await local.finish(actual_cost_microunits=cost, outcome=outcome, dispatch_stopped=durable is None)

    if limits[1] is not None and cost is None:
        raise ValueError("svg_template_design_extraction_cost_unknown")
    if generated:
        # Prefer the original assistant JSON. SDK-decoded dicts lose duplicate keys.
        if getattr(response, "tool_calls", None):
            raise ValueError("svg_template_design_generation_response_invalid")
        messages = getattr(response, "messages", None)
        if messages and getattr(messages[-1], "role", None) == "assistant":
            return messages[-1].content
        return response.content
    return parse_design_extraction_response(
        extract_structured_content(response.content), request=request,
        **({"visual_analysis": visual_analysis} if visual_analysis is not None else {}),
    )


async def extract_design_instructions(*, session, operation_id: UUID, package: dict, review_evidence: dict,
                                      style_projection: dict, ai_improve: dict | None = None,
                                      extraction: dict | None = None, visual_review_policy: str | None = None) -> dict:
    """Dispatch a single, bound registration request. Never commit the caller's session."""
    try:
        provenance = style_projection["provenance"]
        row = await _operation(session, operation_id)
        fence = _fence(row, provenance)
        if (fence.improvement_digest != canonical_json_digest(ai_improve)
                or fence.visual_review_policy != visual_review_policy):
            raise ValueError(_SCOPE)
        extra = {}
        page_fonts = None
        if extraction is not None:
            from services.svg_templates.extraction.bundle import page_signals
            extra["page_signals"] = page_signals(extraction)
        if visual_review_policy is not None:
            from services.svg_templates.extraction.bundle import visual_review_pages
            if extraction is None:
                raise ValueError(_SCOPE)
            page_fonts = observed_page_fonts(package, style_projection)
            extra["review_pages"] = visual_review_pages(extraction, page_fonts=page_fonts)
        request = build_design_extraction_request(
            package=package, review_evidence=review_evidence, style_projection=style_projection, ai_improve=ai_improve,
            **extra,
        )
        snapshot = await admit_reference_snapshot(session, snapshot_id=UUID(provenance["snapshot_id"]))
        if (snapshot.provider_id != "uploaded_document" or len(snapshot.asset_bindings) != 1
                or snapshot.content_sha256 != provenance["snapshot_content_sha256"]
                or snapshot.asset_bindings[0].sha256.removeprefix("sha256:")
                != provenance["source_digest"].removeprefix("sha256:")):
            raise ValueError(_SCOPE)
        images = await _source_images(session, operation_id, request, review_evidence)
        settings = resolve_runtime_settings()
        codex_base = settings if fence.skill_provider is not None else None
        if codex_base is not None:
            settings = require_codex_extraction_settings(codex_base)
        scope = runtime_settings_context(settings) if codex_base is not None else nullcontext()
        with scope, generation_provider_admission(
            _SVG, required_capabilities=_CAPABILITIES, settings=settings,
        ) as admission:
            args = operation_id, request, images, provenance, fence, settings, admission.provider_id
            if extraction is None:
                return await _dispatch(*args, codex_base=codex_base)
            from services.svg_templates.extraction.bundle import bind_visual_analysis
            visual = {}
            result = await _dispatch(*args, visual_analysis=visual, codex_base=codex_base)
            bind_visual_analysis(extraction, visual, representative=visual_review_policy is not None,
                                 page_fonts=page_fonts)
            return result
    except Exception as error:
        # Registration exposes the reason code. Never expose SDK text, paths, or inputs.
        if isinstance(error, ValueError) and re.fullmatch("svg_template_design_[a-z0-9_]{1,80}", str(error)):
            raise ValueError(str(error)) from None
        if isinstance(error, ValueError) and str(error) == "provider_reservation_duplicate":
            raise ValueError("svg_template_design_extraction_already_reserved") from None
        if ai_improve is not None:
            raise ValueError("svg_template_design_improvement_failed") from None
        raise ValueError("svg_template_design_extraction_failed") from None
