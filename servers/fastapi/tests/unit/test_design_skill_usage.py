from dataclasses import replace
from uuid import uuid4

import pytest

from services.generation_core.authoring.skill_usage import (
    SkillUsageRequest,
    SkillUsageScope,
    normalize_skill_call_usage,
    summarize_skill_usage,
)
from services.provider_pricing import ProviderModelPricing, ProviderPricingCatalog
from utils.provider_terminal_outcome import ProviderTerminalOutcome, ProviderTerminalUsage


def test_terminal_usage_rolls_up_by_operation_page_and_attempt():
    operation_id = uuid4()
    request = SkillUsageRequest("provider", "vendor-model", "medium")
    receipt = {"physicalCallCount": 1, "overloadRetryCount": 0}
    terminal = ProviderTerminalOutcome(
        "length",
        usage=ProviderTerminalUsage(
            input_tokens=20,
            output_tokens=3,
            details={"input_tokens_details": {"cached_tokens": 7}},
        ),
    )
    first = normalize_skill_call_usage(
        scope=SkillUsageScope(operation_id, 1, 0),
        request=request,
        call_id=uuid4(),
        provider_call_response=terminal,
        retry_class="initial",
        elapsed_ms=12.4,
        bounded_receipt=receipt,
    )
    second = normalize_skill_call_usage(
        scope=SkillUsageScope(operation_id, 2, 0),
        request=request,
        call_id=uuid4(),
        provider_call_response={"usage": {"input_tokens": 8, "output_tokens": 2, "cached_tokens": 0}},
        retry_class="resume",
        elapsed_ms=20,
        bounded_receipt=receipt,
    )
    deck = replace(first, scope=SkillUsageScope(operation_id, 1), call_id=uuid4())
    report = summarize_skill_usage(operation_id, [second, first, deck, first])

    assert report.total.call_count == 3
    assert report.total.input_tokens == 48
    assert report.total.cached_input_tokens == 14
    assert report.total.output_tokens == 8
    assert report.total.call_elapsed_ms == 44
    assert report.total.retry_count == 1
    assert report.total.physical_call_count == 3
    assert report.total.overload_retry_count == 0
    assert report.by_attempt[1].input_tokens == 40
    assert report.by_page[0].input_tokens == 28
    assert report.by_page_attempt[0][2].cached_input_tokens == 0
    assert report.total.cost_microunits is None


def test_partial_or_unavailable_observations_remain_null():
    operation_id = uuid4()
    request = SkillUsageRequest("provider", "vendor-model")
    unknown = normalize_skill_call_usage(
        scope=SkillUsageScope(operation_id, 1, 1), request=request, call_id=uuid4()
    )
    partial = normalize_skill_call_usage(
        scope=SkillUsageScope(operation_id, 1, 0),
        request=request,
        call_id=uuid4(),
        provider_call_response={
            "usage": {"prompt_tokens": 0, "completion_tokens": True},
            "session_total_tokens": 900_000,
            "estimated_tokens": 80,
            "content": "private value",
        },
        retry_class="initial",
        elapsed_ms=0,
    )
    report = summarize_skill_usage(operation_id, [unknown, partial])

    assert "private value" not in repr(partial)
    assert partial.input_tokens == 0
    assert partial.output_tokens is None
    assert partial.cached_input_tokens is None
    assert report.total.input_tokens is None
    assert report.total.call_elapsed_ms is None
    assert report.total.retry_count is None
    assert report.by_page[0].input_tokens == 0
    assert report.by_page[0].call_elapsed_ms == 0
    assert report.by_page[0].retry_count == 0
    assert report.by_page[1].input_tokens is None
    assert summarize_skill_usage(operation_id, []).total.input_tokens is None


def test_bounded_replay_preserves_terminal_usage_without_claiming_full_coverage():
    scope = SkillUsageScope(uuid4(), 1, 0)
    call = normalize_skill_call_usage(
        scope=scope,
        request=SkillUsageRequest("provider", "vendor-model"),
        call_id=uuid4(),
        provider_call_response={"usage": {"input_tokens": 10, "output_tokens": 2}},
        bounded_receipt={"physicalCallCount": 2, "overloadRetryCount": 1},
        retry_class="initial",
    )
    total = summarize_skill_usage(scope.operation_id, [call]).total

    assert call.input_tokens == 10
    assert total.input_tokens is None
    assert total.output_tokens is None
    assert total.physical_call_count == 2
    assert total.overload_retry_count == 1
    assert total.retry_count == 0


def test_pricing_uses_exact_verified_rates_and_complete_token_classes():
    scope = SkillUsageScope(uuid4(), 1, 0)
    request = SkillUsageRequest("provider", "vendor-model", "max", "pricing-v1")
    rate = ProviderModelPricing(
        revision="pricing-v1",
        provider_id="provider",
        model_id="vendor-model",
        input_microunits_per_million_tokens=2_000_000,
        output_microunits_per_million_tokens=5_000_000,
        cached_input_microunits_per_million_tokens=1_000_000,
        cache_write_input_microunits_per_million_tokens=3_000_000,
    )
    response = {
        "usage": {
            "input_tokens": 10,
            "output_tokens": 2,
            "details": {"cache_read_input_tokens": 2, "cache_creation_input_tokens": 3},
        }
    }

    def observe(request_settings, price=rate, provider_response=response):
        return normalize_skill_call_usage(
            scope=scope,
            request=request_settings,
            call_id=uuid4(),
            provider_call_response=provider_response,
            pricing_catalog=ProviderPricingCatalog((price,)),
        )

    measured = observe(request)
    total = summarize_skill_usage(scope.operation_id, [measured]).total
    assert total.cost_currency == "USD"
    assert total.cost_microunits == 31
    assert observe(replace(request, model="model-alias")).cost is None
    assert observe(request, replace(rate, cache_write_input_microunits_per_million_tokens=None)).cost is None
    assert observe(request, provider_response={"usage": {"input_tokens": 10, "output_tokens": 2}}).cost is None


def test_rollup_rejects_conflicting_call_ids_and_mixed_operations():
    scope = SkillUsageScope(uuid4(), 1)
    call = normalize_skill_call_usage(
        scope=scope, request=SkillUsageRequest("provider", "model"), call_id=uuid4()
    )
    with pytest.raises(ValueError, match="skill_usage_call_conflict"):
        summarize_skill_usage(scope.operation_id, [call, replace(call, is_retry=True)])
    with pytest.raises(ValueError, match="skill_usage_operation_mismatch"):
        summarize_skill_usage(uuid4(), [call])


def test_request_identity_rejects_free_text_and_secret_like_values():
    with pytest.raises(ValueError, match="skill_usage_model_invalid"):
        SkillUsageRequest("provider", "free-form prompt")
    with pytest.raises(ValueError, match="skill_usage_model_invalid"):
        SkillUsageRequest("provider", "sk-placeholder")
