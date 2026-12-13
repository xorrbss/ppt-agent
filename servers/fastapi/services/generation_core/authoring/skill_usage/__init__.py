"""Content-free usage for design-skill provider calls and their rollups."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
import re
from uuid import UUID

from services.provider_pricing import (
    ProviderPricingCatalog,
    ProviderUsageCost,
    calculate_actual_usage_cost,
)
from services.provider_usage_instrumentation import (
    response_cache_write_tokens,
    response_usage,
)
from utils.llm_calls.author_slide_effort import REASONING_EFFORTS


__all__ = [
    "SkillCallUsage",
    "SkillUsageReport",
    "SkillUsageRequest",
    "SkillUsageScope",
    "SkillUsageTotals",
    "normalize_skill_call_usage",
    "summarize_skill_usage",
]


_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}")
_SECRET_PREFIX = re.compile(r"(?:^|[:/])(?:sk-|bearer[._-]|api[-_]?key[-_:])", re.I)
_EFFORTS = frozenset((*REASONING_EFFORTS, "max", "ultra"))
_RETRY_CLASSES = ("initial", "retry", "resume", "recovery")
_MAX_OBSERVED_COUNT = 2_000_000_000


def _validate_identifier(value: str, field: str, max_length: int) -> None:
    if (
        not isinstance(value, str)
        or len(value) > max_length
        or not _IDENTIFIER.fullmatch(value)
        or _SECRET_PREFIX.search(value)
    ):
        raise ValueError(f"skill_usage_{field}_invalid")


def _validate_ordinal(value: int, field: str, minimum: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"skill_usage_{field}_invalid")


@dataclass(frozen=True, slots=True)
class SkillUsageScope:
    operation_id: UUID
    attempt_number: int
    page_index: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.operation_id, UUID):
            raise ValueError("skill_usage_operation_id_invalid")
        _validate_ordinal(self.attempt_number, "attempt_number", 1)
        if self.page_index is not None:
            _validate_ordinal(self.page_index, "page_index", 0)


@dataclass(frozen=True, slots=True)
class SkillUsageRequest:
    """Resolved, non-sensitive setting IDs from the outbound request."""

    provider: str
    model: str
    reasoning_effort: str | None = None
    pricing_revision: str | None = None

    def __post_init__(self) -> None:
        _validate_identifier(self.provider, "provider", 64)
        _validate_identifier(self.model, "model", 128)
        if self.pricing_revision is not None:
            _validate_identifier(self.pricing_revision, "pricing_revision", 64)
        if self.reasoning_effort is not None and (
            not isinstance(self.reasoning_effort, str) or self.reasoning_effort not in _EFFORTS
        ):
            raise ValueError("skill_usage_reasoning_effort_invalid")


@dataclass(frozen=True, slots=True)
class SkillCallUsage:
    scope: SkillUsageScope
    request: SkillUsageRequest
    call_id: UUID
    input_tokens: int | None
    cached_input_tokens: int | None
    cache_write_input_tokens: int | None
    output_tokens: int | None
    elapsed_ms: int | None
    is_retry: bool | None
    physical_call_count: int | None
    overload_retry_count: int | None
    cost: ProviderUsageCost | None


def _observed_count(value: object) -> int | None:
    if type(value) is int and 0 <= value <= _MAX_OBSERVED_COUNT:
        return value
    return None


def _cache_counters(
    response: object, input_tokens: int | None, cached_input_tokens: int | None
) -> tuple[int | None, int | None]:
    written = response_cache_write_tokens(response)
    # The Codex terminal observer emits a flat cached_tokens field. llmai
    # responses expose cache counts through the shared extraction helpers.
    if cached_input_tokens is None and isinstance(response, Mapping):
        usage = response.get("usage")
        if isinstance(usage, Mapping):
            cached_input_tokens = _observed_count(usage.get("cached_tokens"))
    if input_tokens is not None and (cached_input_tokens or 0) + (written or 0) > input_tokens:
        return None, None
    return cached_input_tokens, written


def _price_call(
    request: SkillUsageRequest,
    catalog: ProviderPricingCatalog | None,
    input_tokens: int | None,
    cached_input_tokens: int | None,
    cache_write_input_tokens: int | None,
    output_tokens: int | None,
) -> ProviderUsageCost | None:
    if (
        catalog is None
        or request.pricing_revision is None
        or input_tokens is None
        or cached_input_tokens is None
        or cache_write_input_tokens is None
        or output_tokens is None
    ):
        return None
    try:
        pricing = catalog.resolve(
            revision=request.pricing_revision, provider_id=request.provider, model_id=request.model
        )
    except LookupError:
        return None
    if cached_input_tokens and pricing.cached_input_microunits_per_million_tokens is None:
        return None
    if cache_write_input_tokens and pricing.cache_write_input_microunits_per_million_tokens is None:
        return None
    return calculate_actual_usage_cost(
        pricing,
        input_tokens=input_tokens,
        cached_input_tokens=cached_input_tokens,
        cache_write_input_tokens=cache_write_input_tokens,
        output_tokens=output_tokens,
    )


def normalize_skill_call_usage(
    *,
    scope: SkillUsageScope,
    request: SkillUsageRequest,
    call_id: UUID,
    provider_call_response: object = None,
    elapsed_ms: int | float | None = None,
    retry_class: str | None = None,
    bounded_receipt: Mapping[str, object] | None = None,
    pricing_catalog: ProviderPricingCatalog | None = None,
) -> SkillCallUsage:
    """Project one dispatch observation using its response-level provider usage.

    Use a stable local call ID and the resolved request settings. The response
    can be the dispatcher response, its terminal outcome, or the terminal
    observer's usage envelope. Omit it for session totals, estimates, or an
    absent report. Pass the bounded dispatcher receipt after it settles.
    """
    if not isinstance(call_id, UUID):
        raise ValueError("skill_usage_call_id_invalid")
    if retry_class is not None and retry_class not in _RETRY_CLASSES:
        raise ValueError("skill_usage_retry_class_invalid")
    if elapsed_ms is not None and (
        type(elapsed_ms) not in (int, float)
        or not 0 <= elapsed_ms <= _MAX_OBSERVED_COUNT
    ):
        raise ValueError("skill_usage_elapsed_ms_invalid")
    _, input_tokens, output_tokens, cached_input_tokens = response_usage(provider_call_response)
    cached_input_tokens, cache_write_input_tokens = _cache_counters(
        provider_call_response, input_tokens, cached_input_tokens
    )
    physical_calls = overload_retries = None
    if bounded_receipt is not None:
        physical_calls = _observed_count(bounded_receipt.get("physicalCallCount"))
        overload_retries = _observed_count(bounded_receipt.get("overloadRetryCount"))
    if physical_calls == 0:
        input_tokens = cached_input_tokens = cache_write_input_tokens = output_tokens = None
    return SkillCallUsage(
        scope=scope,
        request=request,
        call_id=call_id,
        input_tokens=input_tokens,
        cached_input_tokens=cached_input_tokens,
        cache_write_input_tokens=cache_write_input_tokens,
        output_tokens=output_tokens,
        elapsed_ms=round(elapsed_ms) if elapsed_ms is not None else None,
        is_retry=retry_class != "initial" if retry_class is not None else None,
        physical_call_count=physical_calls,
        overload_retry_count=overload_retries,
        cost=(
            _price_call(
                request, pricing_catalog, input_tokens, cached_input_tokens,
                cache_write_input_tokens, output_tokens,
            )
            if physical_calls in (None, 1)
            else None
        ),
    )


@dataclass(frozen=True, slots=True)
class SkillUsageTotals:
    call_count: int
    input_tokens: int | None
    cached_input_tokens: int | None
    cache_write_input_tokens: int | None
    output_tokens: int | None
    call_elapsed_ms: int | None
    retry_count: int | None
    physical_call_count: int | None
    overload_retry_count: int | None
    cost_microunits: int | None
    cost_currency: str | None


@dataclass(frozen=True, slots=True)
class SkillUsageReport:
    operation_id: UUID
    total: SkillUsageTotals
    by_attempt: dict[int, SkillUsageTotals]
    by_page: dict[int, SkillUsageTotals]
    by_page_attempt: dict[int, dict[int, SkillUsageTotals]]


def _complete_sum(values: Iterable[int | None]) -> int | None:
    known = None
    for value in values:
        if value is None:
            return None
        known = (known or 0) + value
    return known


def _totals(calls: Iterable[SkillCallUsage]) -> SkillUsageTotals:
    rows = tuple(calls)
    started = tuple(row for row in rows if row.physical_call_count != 0)
    costs = tuple(row.cost for row in started if row.cost is not None)
    currencies = {cost.currency for cost in costs}
    # A bounded wrapper reports usage for its final response. Earlier physical
    # starts still count, but their token and cost coverage is unknown.
    covers_tokens = all(row.physical_call_count in (None, 1) for row in started)
    cost_currency = None
    if covers_tokens and len(costs) == len(started) and len(currencies) == 1:
        cost_currency = costs[0].currency
    return SkillUsageTotals(
        call_count=len(rows),
        input_tokens=_complete_sum(row.input_tokens for row in started) if covers_tokens else None,
        cached_input_tokens=(
            _complete_sum(row.cached_input_tokens for row in started) if covers_tokens else None
        ),
        cache_write_input_tokens=(
            _complete_sum(row.cache_write_input_tokens for row in started) if covers_tokens else None
        ),
        output_tokens=_complete_sum(row.output_tokens for row in started) if covers_tokens else None,
        call_elapsed_ms=_complete_sum(row.elapsed_ms for row in rows),
        retry_count=_complete_sum(row.is_retry for row in rows),
        physical_call_count=_complete_sum(row.physical_call_count for row in rows),
        overload_retry_count=_complete_sum(row.overload_retry_count for row in rows),
        cost_microunits=sum(cost.total_cost_microunits for cost in costs) if cost_currency else None,
        cost_currency=cost_currency,
    )


def summarize_skill_usage(
    operation_id: UUID, calls: Iterable[SkillCallUsage]
) -> SkillUsageReport:
    """Roll up observed calls. A missing member leaves that metric null.

    Elapsed time is the sum of observed call durations. Deck-wide calls have
    no page index and count toward operation and attempt totals only. A retry
    with its own dispatch ID contributes independently of the prior call.
    """
    if not isinstance(operation_id, UUID):
        raise ValueError("skill_usage_operation_id_invalid")
    unique: dict[UUID, SkillCallUsage] = {}
    attempts: dict[int, list[SkillCallUsage]] = {}
    pages: dict[int, list[SkillCallUsage]] = {}
    page_attempts: dict[int, dict[int, list[SkillCallUsage]]] = {}
    for call in calls:
        if call.scope.operation_id != operation_id:
            raise ValueError("skill_usage_operation_mismatch")
        previous = unique.get(call.call_id)
        if previous is not None:
            if previous != call:
                raise ValueError("skill_usage_call_conflict")
            continue
        unique[call.call_id] = call
        attempt = call.scope.attempt_number
        attempts.setdefault(attempt, []).append(call)
        page = call.scope.page_index
        if page is not None:
            pages.setdefault(page, []).append(call)
            page_attempts.setdefault(page, {}).setdefault(attempt, []).append(call)
    return SkillUsageReport(
        operation_id=operation_id,
        total=_totals(unique.values()),
        by_attempt={attempt: _totals(rows) for attempt, rows in sorted(attempts.items())},
        by_page={page: _totals(rows) for page, rows in sorted(pages.items())},
        by_page_attempt={
            page: {attempt: _totals(rows) for attempt, rows in sorted(group.items())}
            for page, group in sorted(page_attempts.items())
        },
    )
