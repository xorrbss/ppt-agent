from threading import Event
from uuid import uuid4

import pytest

from services.generation_core.authoring.skill_usage import SkillUsageRequest
from services.generation_core.authoring.skill_usage.integration import record_design_skill_author_usage
from services.provider_usage_instrumentation import provider_operation_usage_scope
from utils.provider_overload import BoundedProviderCall
from utils.provider_terminal_outcome import ProviderTerminalOutcomeRecorder


def test_skill_author_usage_uses_current_operation_scope_and_preserves_existing_ledger():
    operation_id = uuid4()
    request = SkillUsageRequest("provider", "model", "medium")
    response = {"usage": {"input_tokens": 8, "output_tokens": 3, "cached_tokens": 0}}
    call = BoundedProviderCall(lambda _: response, Event())
    response = call()

    with provider_operation_usage_scope() as operation:
        operation.record_usage(
            "author",
            usage_state="reported",
            input_tokens=8,
            output_tokens=3,
            cached_tokens=0,
            actual_cost_microunits=None,
        )
        existing = operation.snapshot()
        record_design_skill_author_usage(
            page_index=2, request=request, call=call, response=response,
            elapsed_ms=15, retry_class="initial", settled=True,
        )
        assert operation.design_skill_usage_snapshot() is None

        operation.enable_design_skill_usage(operation_id=operation_id, attempt_number=2)
        with provider_operation_usage_scope() as nested:
            assert nested is operation
            record_design_skill_author_usage(
                page_index=2, request=request, call=call, response=response,
                elapsed_ms=15, retry_class="resume", settled=True,
            )
        assert operation.snapshot() == existing

    report = operation.design_skill_usage_snapshot()
    assert report.operation_id == operation_id
    total = report.by_page_attempt[2][2]
    assert total.call_count == 1
    assert total.physical_call_count == 1
    assert total.retry_count == 1
    assert total.input_tokens == 8
    assert total.cached_input_tokens == 0
    assert total.output_tokens == 3
    assert total.call_elapsed_ms == 15
    assert total.cost_microunits is None

    with provider_operation_usage_scope() as independent:
        assert independent.design_skill_usage_snapshot() is None


def test_failed_dispatch_uses_terminal_evidence_and_pending_dispatch_stays_unknown():
    terminal = ProviderTerminalOutcomeRecorder()

    def fail(_):
        terminal.observe_response({
            "status": "incomplete",
            "incomplete_details": {"reason": "max_output_tokens"},
            "usage": {"input_tokens": 4, "output_tokens": 1},
        })
        raise RuntimeError("local test failure")

    failed = BoundedProviderCall(fail, Event(), terminal=terminal)
    with pytest.raises(RuntimeError, match="local test failure"):
        failed()
    pending = BoundedProviderCall(lambda _: None, Event())
    request = SkillUsageRequest("provider", "model")

    with provider_operation_usage_scope() as operation:
        operation.enable_design_skill_usage(operation_id=uuid4(), attempt_number=1)
        record_design_skill_author_usage(
            page_index=0, request=request, call=failed, response=None,
            elapsed_ms=7, retry_class="initial", settled=True,
        )
        record_design_skill_author_usage(
            page_index=1, request=request, call=pending, response=None,
            elapsed_ms=5, retry_class="recovery", settled=False,
        )

    report = operation.design_skill_usage_snapshot()
    assert report.by_page[0].input_tokens == 4
    assert report.by_page[0].physical_call_count == 1
    assert report.by_page[1].call_count == 1
    assert report.by_page[1].input_tokens is None
    assert report.by_page[1].physical_call_count is None
    assert report.by_page[1].call_elapsed_ms is None
    assert report.total.input_tokens is None
