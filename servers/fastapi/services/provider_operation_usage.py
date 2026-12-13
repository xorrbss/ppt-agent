"""Content-free provider usage counters aggregated across one operation attempt.

Split out of ``services/provider_usage_instrumentation.py``: that module is the
call-boundary adapter (admission, leases, receipts) and this is only the
arithmetic it feeds. Nothing here sees a prompt, a payload, a response body, a
path or an exception -- only stage names, identifiers and numeric counters --
and the shape ``snapshot()`` returns is the strict scalar block the attempt
timing receipt accepts.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING
from uuid import UUID

from services.provider_call_timing import ProviderCallTimingLedger

if TYPE_CHECKING:  # pragma: no cover - typing only
    from services.generation_core.authoring.skill_usage import SkillUsageReport
    from services.generation_core.authoring.skill_usage.integration import SkillUsageCollector
    from services.provider_pricing import ProviderPricingCatalog
    from services.provider_usage_instrumentation import ProviderUsageScope

#: Stage names are receipt keys, so the vocabulary is bounded on the way in.
_STAGE_ALPHABET = "abcdefghijklmnopqrstuvwxyz0123456789._-"
_STAGE_MAX_LENGTH = 64

#: Every counter ``_ProviderStageUsage.to_dict`` emits, in receipt order. The
#: totals block sums exactly these, so a new counter is added in one place.
STAGE_COUNTER_KEYS = (
    "logicalCalls",
    "physicalCalls",
    "retryCalls",
    "reportedUsageCalls",
    "unavailableUsageCalls",
    "pricedCalls",
    "latencyMs",
    "inputTokens",
    "outputTokens",
    "cachedTokens",
    "actualCostMicrounits",
    "estimatedCostMicrounits",
)


@dataclass(slots=True)
class _ProviderStageUsage:
    logical_keys: set[tuple[int, int]] = field(default_factory=set)
    physical_calls: int = 0
    retry_calls: int = 0
    reported_usage_calls: int = 0
    unavailable_usage_calls: int = 0
    priced_calls: int = 0
    latency_ms: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    #: Prompt tokens the provider served from its own cache. Reported only by
    #: providers that expose it; a provider that does not leaves this at zero,
    #: which is why it is never subtracted from ``input_tokens``.
    cached_tokens: int = 0
    actual_cost_microunits: int = 0
    estimated_cost_microunits: int = 0

    def to_dict(self) -> dict[str, int]:
        return {
            "logicalCalls": len(self.logical_keys),
            "physicalCalls": self.physical_calls,
            "retryCalls": self.retry_calls,
            "reportedUsageCalls": self.reported_usage_calls,
            "unavailableUsageCalls": self.unavailable_usage_calls,
            "pricedCalls": self.priced_calls,
            "latencyMs": self.latency_ms,
            "inputTokens": self.input_tokens,
            "outputTokens": self.output_tokens,
            "cachedTokens": self.cached_tokens,
            "actualCostMicrounits": self.actual_cost_microunits,
            "estimatedCostMicrounits": self.estimated_cost_microunits,
        }


@dataclass(slots=True)
class ProviderOperationUsage:
    """Content-free logical/physical provider usage for one operation attempt."""

    _stages: dict[str, _ProviderStageUsage] = field(default_factory=dict)
    _terminal_results: dict[str, int] = field(default_factory=dict)
    _bounded_physical_requests: int = 0
    _bounded_receipts: int = 0
    _cached_usage_reports: int = 0
    #: SPEED-12: per-call admission/executor/provider spans, keyed by stage.
    call_timing: ProviderCallTimingLedger = field(
        default_factory=ProviderCallTimingLedger
    )
    design_skill_usage: SkillUsageCollector | None = field(default=None, init=False, repr=False)
    design_skill_source_evidence: dict | None = field(default=None, init=False, repr=False)

    def enable_design_skill_usage(
        self,
        *,
        operation_id: UUID,
        attempt_number: int,
        pricing_catalog: ProviderPricingCatalog | None = None,
    ) -> None:
        """Attach design-skill observations to the current workspace attempt."""
        from services.generation_core.authoring.skill_usage import SkillUsageScope
        from services.generation_core.authoring.skill_usage.integration import SkillUsageCollector

        scope = SkillUsageScope(operation_id, attempt_number)
        collector = self.design_skill_usage
        if collector is None:
            self.design_skill_usage = SkillUsageCollector(scope, pricing_catalog)
        elif collector.scope != scope or collector.pricing_catalog is not pricing_catalog:
            raise ValueError("skill_usage_scope_conflict")

    def design_skill_usage_snapshot(self) -> SkillUsageReport | None:
        """Return the skill report separately from the existing receipt schema."""
        collector = self.design_skill_usage
        return collector.snapshot() if collector is not None else None

    def _stage(self, name: str) -> _ProviderStageUsage:
        normalized = str(name).strip().lower()
        if (
            not normalized
            or len(normalized) > _STAGE_MAX_LENGTH
            or any(character not in _STAGE_ALPHABET for character in normalized)
        ):
            raise ValueError("provider_usage_stage_invalid")
        return self._stages.setdefault(normalized, _ProviderStageUsage())

    def record_admission(
        self,
        scope: "ProviderUsageScope",
        *,
        semantic_slot: str,
        is_retry: bool,
        estimated_cost_microunits: int,
    ) -> None:
        stage = self._stage(scope.stage)
        slide = -1 if scope.slide_index is None else scope.slide_index
        stage.logical_keys.add(
            (slide, scope.public_logical_call_ordinal(semantic_slot))
        )
        stage.physical_calls += 1
        stage.retry_calls += int(is_retry)
        stage.estimated_cost_microunits += max(0, estimated_cost_microunits)

    def record_latency(self, stage_name: str, latency_ms: float) -> None:
        self._stage(stage_name).latency_ms += max(0, round(float(latency_ms)))

    def record_usage(
        self,
        stage_name: str,
        *,
        usage_state: str,
        input_tokens: int | None,
        output_tokens: int | None,
        actual_cost_microunits: int | None,
        cached_tokens: int | None = None,
    ) -> None:
        stage = self._stage(stage_name)
        stage.reported_usage_calls += int(usage_state == "reported")
        stage.unavailable_usage_calls += int(usage_state == "unavailable")
        stage.priced_calls += int(actual_cost_microunits is not None)
        stage.input_tokens += input_tokens or 0
        stage.output_tokens += output_tokens or 0
        stage.cached_tokens += cached_tokens or 0
        self._cached_usage_reports += int(cached_tokens is not None)
        stage.actual_cost_microunits += actual_cost_microunits or 0

    def snapshot(self) -> dict[str, object]:
        """Return the strict scalar shape accepted by attempt timing receipts."""

        stages = {
            name: usage.to_dict() for name, usage in sorted(self._stages.items())
        }
        totals = {
            key: sum(stage[key] for stage in stages.values())
            for key in STAGE_COUNTER_KEYS
        }
        return {"totals": totals, "stages": stages}

    def record_terminal_result(self, outcome: str, physical_requests: int | None = None) -> None:
        if outcome not in {"completed", "incomplete", "failed", "cancelled", "unknown", "unmeasured"}:
            return
        self._terminal_results[outcome] = self._terminal_results.get(outcome, 0) + 1
        if isinstance(physical_requests, int) and not isinstance(physical_requests, bool) and physical_requests >= 0:
            self._bounded_physical_requests += physical_requests
            self._bounded_receipts += 1

    def terminal_snapshot(self) -> dict[str, object]:
        known = any(self._terminal_results.get(key) for key in ("completed", "incomplete", "failed", "cancelled"))
        incomplete = self._terminal_results.get("unknown", 0) + self._terminal_results.get("unmeasured", 0)
        return {"status": "partial" if known and incomplete else "measured" if known else "unmeasured",
                "counts": dict(sorted(self._terminal_results.items())),
                "boundedPhysicalRequests": self._bounded_physical_requests if self._bounded_receipts else None,
                "boundedReceiptCount": self._bounded_receipts}

    def cached_input_snapshot(self) -> dict[str, object]:
        reported = sum(stage.reported_usage_calls for stage in self._stages.values())
        return {"status": "measured" if self._cached_usage_reports and self._cached_usage_reports == reported else
                          "partial" if self._cached_usage_reports else "unmeasured",
                "reportingRequests": self._cached_usage_reports,
                "tokens": sum(stage.cached_tokens for stage in self._stages.values()) if self._cached_usage_reports else None}


__all__ = [
    "STAGE_COUNTER_KEYS",
    "ProviderOperationUsage",
]
