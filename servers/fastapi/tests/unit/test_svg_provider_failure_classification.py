"""Provider failures keep a typed code and one retry decision on every route.

Live 2026-11-20: OpenAI answered six decks' outlines with a 429 whose body code
was ``credit_balance_exhausted``, then the provider circuit opened. The outline
helper turned both into plain ``HTTPException``s, so the operations recorded a
retryable ``http_error_500`` and five were bought three times before dead
letter. ``utils.provider_failure`` now decides code and retryability once, for
the raw-exception route and for the ``HTTPException`` route alike.
"""

import json

import anthropic
from fastapi import HTTPException
import httpx
from llmai.shared.errors import (
    LLMAuthenticationError,
    LLMConfigurationError,
    LLMConnectionError,
    LLMError,
    LLMRateLimitError,
    normalize_llm_error,
)
import openai
import pytest

from models.api_error_model import APIErrorModel
from services.generation_failure_class import classify_generation_failure
from services.presentation_generation_attempt_timing import (
    _generation_exception_failure,
    _safe_failure,
)
from services.presentation_generation_pipeline import (
    _durable_generation_control_http_exception,
    _generic_generation_failure_payload,
)
from services.provider_runtime_primitives import (
    BackpressureError,
    BudgetExceededError,
    CircuitOpenError,
)
from services.public_generation_worker_lifecycle import durable_generation_failure
from utils.llm_client_error_handler import handle_llm_client_exceptions
from utils.provider_failure import ProviderFailure, classify_provider_failure
from utils.provider_overload import ProviderOutcomeError


_REQUEST = httpx.Request("POST", "https://provider.invalid/v1/responses")


def _openai(error_type, status, *, code=None, kind=None):
    body = {"message": "private provider message", "code": code, "type": kind}
    return error_type(
        "private provider message",
        response=httpx.Response(status, request=_REQUEST),
        body=body,
    )


def _credit_exhausted():
    """What the 2026-11-20 log showed: an OpenAI 429 whose code is credit exhaustion."""
    return _openai(openai.RateLimitError, 429, code="credit_balance_exhausted")


def _through_llmai(error):
    return normalize_llm_error(error, provider="openai")


@pytest.mark.parametrize("error, expected", [
    # The provider's account markers outrank the 429 status.
    (_credit_exhausted(), ProviderFailure("provider_quota_exhausted", False)),
    (_through_llmai(_credit_exhausted()), ProviderFailure("provider_quota_exhausted", False)),
    (_openai(openai.RateLimitError, 429, code="insufficient_quota", kind="insufficient_quota"),
     ProviderFailure("provider_quota_exhausted", False)),
    (_through_llmai(_openai(openai.RateLimitError, 429, code="usage_limit_reached")),
     ProviderFailure("provider_usage_limit_reached", False)),
    # A plain rate limit is transient.
    (_openai(openai.RateLimitError, 429), ProviderFailure("provider_rate_limited", True)),
    (LLMRateLimitError(429, "private"), ProviderFailure("provider_rate_limited", True)),
    # Configuration failures cannot succeed on another attempt.
    (LLMAuthenticationError(401, "private"), ProviderFailure("provider_authentication_failed", False)),
    (_openai(openai.AuthenticationError, 401), ProviderFailure("provider_authentication_failed", False)),
    (_through_llmai(_openai(openai.PermissionDeniedError, 403)),
     ProviderFailure("provider_permission_denied", False)),
    (_openai(openai.NotFoundError, 404), ProviderFailure("provider_model_not_found", False)),
    (_openai(openai.BadRequestError, 400, code="model_not_found"),
     ProviderFailure("provider_model_not_found", False)),
    (_through_llmai(_openai(openai.BadRequestError, 400, code="context_length_exceeded")),
     ProviderFailure("provider_request_invalid", False)),
    (LLMConfigurationError(400, "private"), ProviderFailure("provider_request_invalid", False)),
    # Overload and transport failures are transient.
    (anthropic.InternalServerError("private", response=httpx.Response(529, request=_REQUEST), body=None),
     ProviderFailure("provider_overloaded", True)),
    (LLMError(503, "private"), ProviderFailure("provider_overloaded", True)),
    (LLMConnectionError(503, "private"), ProviderFailure("provider_transport_unavailable", True)),
    (openai.APITimeoutError(request=_REQUEST), ProviderFailure("provider_transport_unavailable", True)),
    (_through_llmai(openai.APIConnectionError(request=_REQUEST)),
     ProviderFailure("provider_transport_unavailable", True)),
    (_through_llmai(_openai(openai.InternalServerError, 502)),
     ProviderFailure("provider_transport_unavailable", True)),
    (httpx.ReadTimeout("private"), ProviderFailure("provider_transport_unavailable", True)),
    # Control-plane errors declare their own decision.
    (CircuitOpenError("provider_circuit_open"), ProviderFailure("provider_circuit_open", True)),
    (BackpressureError("provider_admission_queue_full"), ProviderFailure("provider_backpressure", True)),
    (BudgetExceededError(kind="actual", limit=1, observed=2),
     ProviderFailure("provider_budget_exceeded", False)),
])
def test_one_classification_of_provider_failures(error, expected):
    assert classify_provider_failure(error) == expected


def test_a_stated_outcome_inside_a_bridge_error_keeps_its_decision():
    outcome = ProviderOutcomeError("public_provider_result_unknown", recovery_allowed=False)
    wrapped = LLMError(500, "private", cause=outcome)
    assert classify_provider_failure(wrapped) == ProviderFailure("public_provider_result_unknown", False)


@pytest.mark.parametrize("error", [
    # A bare 500 is also how a bridge reports a reply it could not parse.
    LLMError(500, "private"),
    _openai(openai.ConflictError, 409),
    TimeoutError("private"),
    ValueError("insufficient_quota"),
])
def test_untyped_failures_are_left_to_their_historical_handling(error):
    assert classify_provider_failure(error) is None


def test_a_database_documentation_code_is_never_a_stated_contract():
    from sqlalchemy.exc import OperationalError

    error = OperationalError("private SQL", {}, ConnectionError("private connection"))
    error.retryable = False
    assert classify_provider_failure(error) is None


def test_an_application_error_raised_from_a_provider_error_keeps_its_meaning():
    try:
        try:
            raise _credit_exhausted()
        except openai.RateLimitError as cause:
            raise RuntimeError("svg_checkpoint_missing") from cause
    except RuntimeError as error:
        assert classify_provider_failure(error) is None
        assert _generation_exception_failure(error)["code"] == "svg_checkpoint_missing"


def test_the_outline_route_keeps_status_and_detail_but_carries_the_decision():
    handled = handle_llm_client_exceptions(_through_llmai(_credit_exhausted()))
    assert isinstance(handled, HTTPException)
    assert handled.status_code == 429
    assert (handled.code, handled.retryable) == ("provider_quota_exhausted", False)
    assert "rate limited" not in handled.detail
    assert "private" not in handled.detail

    circuit = handle_llm_client_exceptions(CircuitOpenError("provider_circuit_open"))
    assert (circuit.status_code, circuit.detail) == (500, "LLM API error: provider_circuit_open")
    assert (circuit.code, circuit.retryable) == ("provider_circuit_open", True)

    rate = handle_llm_client_exceptions(LLMRateLimitError(429, "slow down"))
    assert rate.detail == "AI provider is temporarily rate limited. Please wait and try again."
    assert (rate.code, rate.retryable) == ("provider_rate_limited", True)


def test_a_bare_bridge_500_keeps_the_historical_http_contract():
    handled = handle_llm_client_exceptions(LLMError(500, "upstream down"))
    assert (handled.status_code, handled.detail) == (500, "upstream down")
    assert getattr(handled, "code", None) is None
    assert durable_generation_failure(handled) == ("upstream_down", True)


def test_durable_control_errors_still_pass_through_unchanged():
    error = ProviderOutcomeError("public_provider_result_unknown", recovery_allowed=False)
    assert handle_llm_client_exceptions(error) is error


@pytest.mark.parametrize("error, code, retryable, failure_class", [
    (_through_llmai(_credit_exhausted()), "provider_quota_exhausted", False, "limit_reached"),
    (CircuitOpenError("provider_circuit_open"), "provider_circuit_open", True, "provider_unstable"),
    (LLMRateLimitError(429, "private"), "provider_rate_limited", True, "provider_unstable"),
    (LLMAuthenticationError(401, "private"), "provider_authentication_failed", False, "unknown"),
])
def test_both_routes_store_the_same_terminal_code_and_decision(error, code, retryable, failure_class):
    # Raw route: svg authoring lets the provider exception reach the boundary.
    payload = _generic_generation_failure_payload(
        error, HTTPException(500, "Presentation generation failed"), request_id=None,
    )
    assert _safe_failure(json.loads(json.dumps(payload))) == (code, retryable)
    assert durable_generation_failure(error) == (code, retryable)
    # HTTPException route: outline/content-brief helpers wrap it first; the
    # pipeline maps it through the durable control branch into status.error.
    handled = handle_llm_client_exceptions(error)
    mapped = _durable_generation_control_http_exception(handled)
    assert mapped is not None
    stored = APIErrorModel.from_exception(mapped).model_dump(mode="json")
    assert _safe_failure(json.loads(json.dumps(stored))) == (code, retryable)
    assert durable_generation_failure(handled) == (code, retryable)
    assert classify_generation_failure(code) == failure_class
    assert "private" not in json.dumps(payload) + json.dumps(stored)
