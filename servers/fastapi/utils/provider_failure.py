"""The one classification of a provider failure: a stable code and a retry decision.

Provider failures reach the generation boundary along two routes: raw, as the
SDK/llmai exception (svg authoring, provider admission), or wrapped into an
``HTTPException`` by ``utils/llm_client_error_handler`` (outline, content
brief and the other ``utils/llm_calls`` helpers).  Both routes ask this module,
so a deck that ran out of provider credit records the same terminal code and
the same retry decision whichever call ran out first.

Only structured signals are read: the exception's type, its HTTP-like status,
and the provider's own error ``code``/``type`` fields (closed vocabularies).
Provider messages never decide anything.  ``None`` means the failure carries no
typed signal (for example a bare HTTP 500 from a provider bridge); callers keep
their historical handling for it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import re

import anthropic
import httpx
import openai
from google.genai import errors as google_errors
from sqlalchemy.exc import SQLAlchemyError
from llmai.shared.errors import (
    BaseError as LLMAIBaseError,
    LLMAuthenticationError,
    LLMConfigurationError,
    LLMConnectionError,
    LLMRateLimitError,
)


PROVIDER_QUOTA_EXHAUSTED = "provider_quota_exhausted"
PROVIDER_USAGE_LIMIT_REACHED = "provider_usage_limit_reached"
PROVIDER_AUTHENTICATION_FAILED = "provider_authentication_failed"
PROVIDER_PERMISSION_DENIED = "provider_permission_denied"
PROVIDER_REQUEST_INVALID = "provider_request_invalid"
PROVIDER_MODEL_NOT_FOUND = "provider_model_not_found"
PROVIDER_RATE_LIMITED = "provider_rate_limited"
PROVIDER_OVERLOADED = "provider_overloaded"
PROVIDER_TRANSPORT_UNAVAILABLE = "provider_transport_unavailable"

#: Provider ``code``/``type`` values meaning the account cannot pay for another
#: call.  OpenAI reports these on a 429, so the status alone reads as a
#: transient rate limit; retrying cannot succeed until someone adds credit.
_QUOTA_MARKERS = frozenset({
    "insufficient_quota",
    "credit_balance_exhausted",
    "billing_hard_limit_reached",
    "billing_not_active",
    "billing_error",
})
#: A subscription window (Codex ``usage_limit_reached``) resets in hours, far
#: beyond any operation retry backoff.
_USAGE_LIMIT_MARKERS = frozenset({"usage_limit_reached"})
_MODEL_NOT_FOUND_MARKERS = frozenset({
    "model_not_found",
    "model_not_supported",
    "unsupported_model",
    "invalid_model",
})
_OVERLOAD_MARKERS = frozenset({"overloaded", "overloaded_error", "server_is_overloaded"})

_TRANSPORT_TYPES = (
    LLMConnectionError,
    openai.APIConnectionError,
    anthropic.APIConnectionError,
    httpx.TransportError,
)
_AUTHENTICATION_TYPES = (
    LLMAuthenticationError,
    openai.AuthenticationError,
    anthropic.AuthenticationError,
    openai.PermissionDeniedError,
    anthropic.PermissionDeniedError,
)
_RATE_LIMIT_TYPES = (LLMRateLimitError, openai.RateLimitError, anthropic.RateLimitError)
#: A typed server-error class is a provider-side transient (unchanged from the
#: earlier raw-exception classification).  A bare 5xx with no such type stays
#: unclassified: it is also what a bridge reports for a reply it failed to
#: parse locally, which the outline stage retries in its own slot.
_SERVER_ERROR_TYPES = (
    openai.InternalServerError,
    anthropic.InternalServerError,
    google_errors.ServerError,
)
#: Provider SDK / bridge exceptions: the only types whose ``code``/``type``
#: fields are provider markers and whose causes are read through.
_PROVIDER_TYPES = (
    LLMAIBaseError,
    openai.APIError,
    anthropic.APIError,
    google_errors.APIError,
    httpx.HTTPError,
)
#: Types whose status code is the provider's own HTTP status.
_STATUS_TYPES = (
    LLMAIBaseError,
    openai.APIStatusError,
    anthropic.APIStatusError,
    google_errors.APIError,
    httpx.HTTPStatusError,
)

_CONTRACT_CODE = re.compile(
    r"(?=.{1,128}\Z)[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)*"
    r"(?::[A-Za-z0-9]+(?:_[A-Za-z0-9]+)*){0,3}\Z",
    re.ASCII,
)
_MAX_CHAIN = 6


@dataclass(frozen=True, slots=True)
class ProviderFailure:
    """A provider failure's stable public code and its operation retry decision."""

    code: str
    retryable: bool


def _chain(error: BaseException) -> tuple[BaseException, ...]:
    """The error and, through provider wrappers only, the causes they carry.

    An application error raised ``from`` a provider error keeps its own
    meaning; only a provider/bridge exception is read through to its cause.
    """

    nodes: list[BaseException] = [error]
    current = error
    while isinstance(current, _PROVIDER_TYPES) and len(nodes) < _MAX_CHAIN:
        nested = getattr(current, "cause", None) or current.__cause__
        if not isinstance(nested, BaseException) or any(node is nested for node in nodes):
            break
        nodes.append(nested)
        current = nested
    return tuple(nodes)


def _declared(node: BaseException) -> ProviderFailure | None:
    """A failure that already states its own code and retry decision keeps it.

    Control-plane exceptions (provider circuit, backpressure, budget) declare a
    ``provider_failure_code``/``provider_failure_retryable`` pair on their class;
    content-free outcome contracts (``ProviderOutcomeError`` and the like) carry
    ``code``/``retryable``.  SDK exceptions carry neither ``retryable`` nor the
    declared pair, so their own ``code`` is read as a provider marker instead.
    SQLAlchemy's ``code`` names a documentation page, never a domain contract.
    """

    if isinstance(node, SQLAlchemyError):
        return None
    for code_name, retry_name in (
        ("provider_failure_code", "provider_failure_retryable"),
        ("code", "retryable"),
    ):
        code = getattr(node, code_name, None)
        retryable = getattr(node, retry_name, None)
        if isinstance(code, str) and isinstance(retryable, bool) and _CONTRACT_CODE.match(code):
            return ProviderFailure(code, retryable)
    return None


def _markers(node: BaseException) -> set[str]:
    """The provider's structured ``code``/``type`` values on one exception."""

    if not isinstance(node, _PROVIDER_TYPES):
        return set()
    body = getattr(node, "body", None)
    details: Mapping[str, object] = body if isinstance(body, Mapping) else {}
    inner = details.get("error")
    if isinstance(inner, Mapping):
        details = inner
    values = (
        getattr(node, "code", None),
        getattr(node, "type", None),
        details.get("code"),
        details.get("type"),
    )
    return {
        value.strip().casefold()
        for value in values
        if isinstance(value, str) and 0 < len(value) <= 128
    }


def _status(node: BaseException) -> int | None:
    if not isinstance(node, _STATUS_TYPES):
        return None
    for candidate in (node, getattr(node, "response", None)):
        value = getattr(candidate, "status_code", None)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    value = getattr(node, "code", None)  # google.genai keeps the status here
    if isinstance(node, google_errors.APIError) and isinstance(value, int):
        return value
    return None


def _typed(node: BaseException) -> ProviderFailure | None:
    if isinstance(node, _TRANSPORT_TYPES):
        return ProviderFailure(PROVIDER_TRANSPORT_UNAVAILABLE, True)
    status = _status(node)
    if isinstance(node, _AUTHENTICATION_TYPES) or status in {401, 403}:
        if status == 403 or isinstance(
            node, (openai.PermissionDeniedError, anthropic.PermissionDeniedError)
        ):
            return ProviderFailure(PROVIDER_PERMISSION_DENIED, False)
        return ProviderFailure(PROVIDER_AUTHENTICATION_FAILED, False)
    if status == 402:
        return ProviderFailure(PROVIDER_QUOTA_EXHAUSTED, False)
    if isinstance(node, _RATE_LIMIT_TYPES) or status == 429:
        return ProviderFailure(PROVIDER_RATE_LIMITED, True)
    if status == 404:
        return ProviderFailure(PROVIDER_MODEL_NOT_FOUND, False)
    if isinstance(node, LLMConfigurationError) or status in {400, 422}:
        return ProviderFailure(PROVIDER_REQUEST_INVALID, False)
    if status in {408, 504}:
        return ProviderFailure(PROVIDER_TRANSPORT_UNAVAILABLE, True)
    if status in {503, 529}:
        return ProviderFailure(PROVIDER_OVERLOADED, True)
    if isinstance(node, _SERVER_ERROR_TYPES):
        return ProviderFailure(PROVIDER_TRANSPORT_UNAVAILABLE, True)
    return None


def classify_provider_failure(error: BaseException) -> ProviderFailure | None:
    """Return the stable code and retry decision of a provider failure, or ``None``.

    The exception and its causes (llmai keeps the SDK error on ``cause``) are
    read in this order: a stated contract, then the provider's own account
    markers (a credit-exhausted 429 is not a rate limit), then type/status.
    """

    chain = _chain(error)
    for node in chain:
        declared = _declared(node)
        if declared is not None:
            return declared
    markers: set[str] = set()
    for node in chain:
        markers |= _markers(node)
    if markers & _QUOTA_MARKERS:
        return ProviderFailure(PROVIDER_QUOTA_EXHAUSTED, False)
    if markers & _USAGE_LIMIT_MARKERS:
        return ProviderFailure(PROVIDER_USAGE_LIMIT_REACHED, False)
    if markers & _MODEL_NOT_FOUND_MARKERS:
        return ProviderFailure(PROVIDER_MODEL_NOT_FOUND, False)
    if markers & _OVERLOAD_MARKERS:
        return ProviderFailure(PROVIDER_OVERLOADED, True)
    for node in chain:
        typed = _typed(node)
        if typed is not None:
            return typed
    return None


__all__ = [
    "PROVIDER_AUTHENTICATION_FAILED",
    "PROVIDER_MODEL_NOT_FOUND",
    "PROVIDER_OVERLOADED",
    "PROVIDER_PERMISSION_DENIED",
    "PROVIDER_QUOTA_EXHAUSTED",
    "PROVIDER_RATE_LIMITED",
    "PROVIDER_REQUEST_INVALID",
    "PROVIDER_TRANSPORT_UNAVAILABLE",
    "PROVIDER_USAGE_LIMIT_REACHED",
    "ProviderFailure",
    "classify_provider_failure",
]
