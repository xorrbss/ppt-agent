"""Route SVG author observations into the existing operation usage scope."""

from dataclasses import dataclass, field, replace
from uuid import uuid4

from services.generation_core.authoring.skill_usage import (
    SkillCallUsage,
    SkillUsageReport,
    SkillUsageRequest,
    SkillUsageScope,
    normalize_skill_call_usage,
    summarize_skill_usage,
)
from services.provider_pricing import ProviderModelPricing, ProviderPricingCatalog
from services.provider_usage_instrumentation import active_provider_operation_usage
from utils.provider_overload import BoundedProviderCall


@dataclass(slots=True)
class SkillUsageCollector:
    scope: SkillUsageScope
    pricing_catalog: ProviderPricingCatalog | None = None
    _calls: list[SkillCallUsage] = field(default_factory=list, init=False)

    def record_author_call(
        self,
        *,
        page_index: int,
        request: SkillUsageRequest,
        call: BoundedProviderCall,
        response: object,
        elapsed_ms: int | float | None,
        retry_class: str | None,
        settled: bool,
        pricing: ProviderModelPricing | None = None,
    ) -> None:
        terminal = call.terminal_outcome if settled else None
        evidence = terminal if terminal is not None and terminal.usage is not None else response
        self._calls.append(
            normalize_skill_call_usage(
                scope=replace(self.scope, page_index=page_index),
                request=request,
                call_id=uuid4(),
                provider_call_response=evidence if settled else None,
                elapsed_ms=elapsed_ms if settled else None,
                retry_class=retry_class,
                bounded_receipt=call.receipt if settled else None,
                pricing_catalog=ProviderPricingCatalog((pricing,)) if pricing is not None else self.pricing_catalog,
            )
        )

    def snapshot(self) -> SkillUsageReport:
        return summarize_skill_usage(self.scope.operation_id, self._calls)


def record_design_skill_author_usage(
    *,
    page_index: int,
    request: SkillUsageRequest,
    call: BoundedProviderCall,
    response: object,
    elapsed_ms: int | float | None,
    retry_class: str | None,
    settled: bool,
    pricing: ProviderModelPricing | None = None,
) -> None:
    """Observe one dispatched skill author call without writing provider receipts.

    Call once in the skill author path after the executor returns or raises.
    If the coroutine is cancelled while the executor may still be running,
    pass ``settled=False`` and leave the terminal counters and duration unknown.
    """
    operation = active_provider_operation_usage()
    if operation is None or operation.design_skill_usage is None:
        return
    operation.design_skill_usage.record_author_call(
        page_index=page_index,
        request=request,
        call=call,
        response=response,
        elapsed_ms=elapsed_ms,
        retry_class=retry_class,
        settled=settled,
        pricing=pricing,
    )
