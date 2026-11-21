"""A short outline's retry must be its own provider call, not a replay.

Live SVG generation asked for 10 pages and the first outline came back with 9.
The pipeline asks once more with the exact count, but both outline streams ran
in one ``outline`` usage scope under the same semantic slot, so the retry
reserved the logical call the first stream had already settled. For a provider
without idempotency support the public ledger refuses that reuse with
``public_provider_terminal_replay_unsupported`` and the deck failed; resending
the same request succeeded. The retry now carries its own slot and the retry
class, so a true replay of either call is still refused.
"""

import asyncio
import json
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from fastapi import HTTPException

from models.generate_presentation_request import GeneratePresentationRequest
from services import presentation_generation_pipeline as pipeline
from services.provider_pricing import ProviderModelPricing
from services.public_operation_admission import PublicAdmissionRejected
from utils import llm_utils
from utils.llm_calls import generate_presentation_outlines as outlines_module


class _Ledger:
    """The public logical-call ledger's reuse rule, in memory.

    ``reserve_public_provider_call_detached`` keys a row by (operation, stage,
    slide, logical call key) and refuses a reused row outright for a provider
    that cannot replay; this keeps exactly that rule.
    """

    def __init__(self):
        self.rows: dict[tuple, SimpleNamespace] = {}
        self.reservations: list[dict] = []

    async def reserve(self, **kwargs):
        self.reservations.append(kwargs)
        key = (kwargs["operation_id"], kwargs["stage"], kwargs["slide_index"],
               kwargs["logical_call_key"])
        existing = self.rows.get(key)
        if existing is not None:
            if not kwargs["provider_idempotency_capable"]:
                raise PublicAdmissionRejected(
                    "public_provider_inflight_replay_unsupported"
                    if existing.state == "reserved"
                    else "public_provider_terminal_replay_unsupported"
                )
            return existing
        row = SimpleNamespace(
            id=uuid.uuid4(), provider_idempotency_key=f"key-{len(self.rows)}",
            state="reserved", is_terminal_reuse=False,
        )
        self.rows[key] = row
        return row

    async def reconcile(self, lease, *, outcome, **_kwargs):
        lease.state = outcome


def _outline(count: int, *, over_budget: bool = False) -> str:
    """``count`` short pages; ``over_budget`` makes the last one exceed the 1000-character budget."""
    slides = [
        {"content": f"# Page {index + 1}\n\n- point {index + 1}"}
        for index in range(count)
    ]
    if over_budget:
        slides[-1]["content"] += "\n- " + "x" * 1200
    return json.dumps({"slides": slides})


@pytest.fixture
def ledger(monkeypatch):
    ledger = _Ledger()
    monkeypatch.setattr(
        "services.public_operation_admission.reserve_public_provider_call_detached",
        ledger.reserve,
    )
    monkeypatch.setattr(
        "services.public_operation_admission.reconcile_public_provider_call_detached",
        ledger.reconcile,
    )
    monkeypatch.setattr(
        "services.provider_usage_instrumentation.durable_provider_runtime_required",
        lambda: False,
    )

    async def current_fence(_fence):
        return None

    monkeypatch.setattr(
        "services.provider_usage_instrumentation._assert_current_public_operation_fence",
        current_fence,
    )
    monkeypatch.setattr(
        "services.provider_pricing_registry.resolve_public_provider_pricing",
        lambda *, provider_id, model_id: ProviderModelPricing(
            revision="test-pricing-v1", provider_id=provider_id, model_id=model_id,
            input_microunits_per_million_tokens=1,
            output_microunits_per_million_tokens=1,
        ),
    )
    monkeypatch.setattr(
        "services.provider_runtime_job_registration.persisted_request_counts",
        AsyncMock(return_value=(0, 0)),
    )
    monkeypatch.setattr(
        "services.provider_runtime_job_registration.verified_lineage_request_baseline",
        AsyncMock(return_value=(0, 0, None, None)), raising=False,
    )
    # The live provider (Anthropic) has no provider-side idempotency.
    monkeypatch.setattr(llm_utils, "supports_provider_idempotency",
                        lambda *_args, **_kwargs: False)
    monkeypatch.setattr(outlines_module, "get_client", lambda **_kwargs: object())
    monkeypatch.setattr(outlines_module, "get_llm_config", lambda: None)
    monkeypatch.setattr(outlines_module, "get_model", lambda: "test-model")
    monkeypatch.setattr(outlines_module, "get_generate_kwargs", lambda **kwargs: kwargs)
    monkeypatch.setattr(llm_utils, "_provider_receipt_identity", lambda: "anthropic")
    return ledger


def _run_generation(monkeypatch, fake_async_session, ledger, page_counts, *, expect_outline_failure=False,
                    authored_outline=None, async_status=None):
    monkeypatch.setenv("AUTHORED_CONTENT_BRIEF_ENABLED", "false")
    streams = iter(page_counts)

    async def fake_stream(_client, **_kwargs):
        page_count = next(streams)
        if isinstance(page_count, Exception):
            raise page_count
        text = page_count if isinstance(page_count, str) else _outline(page_count)
        yield SimpleNamespace(type="content", chunk=text)

    monkeypatch.setattr(llm_utils, "_stream_generate_events_unadmitted", fake_stream)
    request = GeneratePresentationRequest(
        content="Quarterly business review", n_slides=10, language="English",
        export_as="pptx", strategy="svg",
    )
    operation_id = uuid.uuid4()
    fake_async_session._scalar_result = 1  # the running operation's fencing token
    generation_job = SimpleNamespace(
        id=uuid.uuid4(), attempt_number=1, workspace_operation_id=operation_id,
        attempt_token="attempt-1", request_payload={}, authored_outline=authored_outline,
        svg_style_snapshot=None, updated_at=None,
    )
    seen = {}

    async def stop_after_outline(_request, _presentation_id, presentation_outlines, *_a, **_k):
        seen["pages"] = len(presentation_outlines.slides)
        raise RuntimeError("stop after outline")

    with patch.object(
        pipeline.MEM0_PRESENTATION_MEMORY_SERVICE, "store_generation_context", new=AsyncMock(),
    ), patch.object(
        pipeline.CONCURRENT_SERVICE, "run_task", new=Mock(),
    ), patch(
        "services.svg_presentation_service.generate_svg_presentation",
        side_effect=stop_after_outline,
    ):
        if async_status is not None:
            # The durable route stores the failure on the task status instead
            # of raising it; the operation handler reads it from there.
            asyncio.run(pipeline.generate_presentation_handler(
                request=request, presentation_id=uuid.uuid4(), async_status=async_status,
                generation_job=generation_job, sql_session=fake_async_session,
            ))
            assert "pages" not in seen
            return async_status, operation_id
        # The handler wraps the stop into its error envelope; reaching the
        # authoring step with the outline is what this test needs.
        with pytest.raises(HTTPException) as stopped:
            asyncio.run(pipeline.generate_presentation_handler(
                request=request, presentation_id=uuid.uuid4(), async_status=None,
                generation_job=generation_job, sql_session=fake_async_session,
            ))
    if expect_outline_failure:
        assert "pages" not in seen  # the deck failed before authoring
        return stopped.value, operation_id
    assert stopped.value.detail["code"] == "internal_defect"
    return seen, operation_id


def test_a_short_outline_is_retried_under_its_own_call_identity(
    monkeypatch, fake_async_session, ledger,
):
    seen, operation_id = _run_generation(monkeypatch, fake_async_session, ledger, [9, 10])

    assert seen["pages"] == 10
    outline_calls = [row for row in ledger.reservations if row["stage"] == "outline"]
    assert [row["logical_call_key"] for row in outline_calls] == [
        "stream.primary", "stream.primary.outline-retry",
    ]
    assert [row["retry_class"] for row in outline_calls] == ["initial", "retry"]
    assert {row["operation_id"] for row in outline_calls} == {operation_id}
    assert all(row.state == "succeeded" for row in ledger.rows.values())


def _malformed_json_error():
    """What llmai raises when the reply does not parse: an LLMError raised from a JSONDecodeError."""
    from llmai.shared.errors import LLMError

    try:
        try:
            json.loads('{"slides": [1 2]}')
        except json.JSONDecodeError as cause:
            raise LLMError(500, str(cause)) from cause
    except LLMError as error:
        return error


def test_a_reply_that_is_not_json_is_asked_for_once_more_in_the_same_attempt(
    monkeypatch, fake_async_session, ledger,
):
    seen, _ = _run_generation(
        monkeypatch, fake_async_session, ledger, [_malformed_json_error(), 10],
    )

    assert seen["pages"] == 10
    outline_calls = [row for row in ledger.reservations if row["stage"] == "outline"]
    assert [row["logical_call_key"] for row in outline_calls] == [
        "stream.primary", "stream.primary.outline-retry",
    ]
    assert [row["retry_class"] for row in outline_calls] == ["initial", "retry"]


def test_a_second_reply_that_is_not_json_fails_the_deck(
    monkeypatch, fake_async_session, ledger,
):
    _run_generation(
        monkeypatch, fake_async_session, ledger,
        [_malformed_json_error(), _malformed_json_error()], expect_outline_failure=True,
    )
    assert [row["logical_call_key"] for row in ledger.reservations
            if row["stage"] == "outline"] == ["stream.primary", "stream.primary.outline-retry"]


def test_a_provider_error_that_is_not_a_parse_failure_is_not_retried_here(
    monkeypatch, fake_async_session, ledger,
):
    from llmai.shared.errors import LLMError

    _run_generation(monkeypatch, fake_async_session, ledger,
                    [LLMError(500, "upstream down"), 10], expect_outline_failure=True)
    assert [row["logical_call_key"] for row in ledger.reservations
            if row["stage"] == "outline"] == ["stream.primary"]


def _credit_exhausted_error():
    """Live 2026-11-20 17:27: OpenAI answered the outline with a 429 whose code was credit exhaustion."""
    import httpx
    import openai
    from llmai.shared.errors import normalize_llm_error

    cause = openai.RateLimitError(
        "private provider message",
        response=httpx.Response(429, request=httpx.Request("POST", "https://provider.invalid")),
        body={"message": "private provider message", "code": "credit_balance_exhausted"},
    )
    return normalize_llm_error(cause, provider="openai")


@pytest.mark.parametrize(("error", "code", "retryable"), [
    (_credit_exhausted_error(), "provider_quota_exhausted", False),
    (None, "provider_circuit_open", True),
])
def test_a_typed_outline_provider_failure_is_stored_with_its_code_and_decision(
    monkeypatch, fake_async_session, ledger, error, code, retryable,
):
    """The outline helper wraps provider errors into ``HTTPException``; the stored status error must
    still say what happened and whether another operation attempt can help, not ``http_error_500``."""
    from services.generation_failure_class import classify_generation_failure
    from services.presentation_generation_attempt_timing import _safe_failure
    from services.provider_runtime_primitives import CircuitOpenError

    if error is None:
        error = CircuitOpenError("provider_circuit_open")
    status = SimpleNamespace(status="pending", message=None, updated_at=None, error=None)
    stored, _ = _run_generation(monkeypatch, fake_async_session, ledger, [error, 10],
                                async_status=status)

    assert stored.status == "error"
    assert stored.error["code"] == code
    assert stored.error["retryable"] is retryable
    assert _safe_failure(json.loads(json.dumps(stored.error))) == (code, retryable)
    assert "private" not in json.dumps(stored.error)
    assert classify_generation_failure(code) != "service_interrupted"
    # The outline stage asked once: a provider failure is not a parse failure.
    assert [row["logical_call_key"] for row in ledger.reservations
            if row["stage"] == "outline"] == ["stream.primary"]


def test_a_full_outline_makes_exactly_one_provider_call(
    monkeypatch, fake_async_session, ledger,
):
    seen, _ = _run_generation(monkeypatch, fake_async_session, ledger, [10])

    assert seen["pages"] == 10
    assert [row["logical_call_key"] for row in ledger.reservations
            if row["stage"] == "outline"] == ["stream.primary"]


def test_an_over_budget_outline_is_retried_under_its_own_call_identity(
    monkeypatch, fake_async_session, ledger,
):
    """The content-budget retry is a third logical call, distinct from the count retry's."""
    seen, operation_id = _run_generation(
        monkeypatch, fake_async_session, ledger, [_outline(10, over_budget=True), 10],
    )

    assert seen["pages"] == 10
    outline_calls = [row for row in ledger.reservations if row["stage"] == "outline"]
    assert [row["logical_call_key"] for row in outline_calls] == [
        "stream.primary", "stream.primary.outline-budget-retry",
    ]
    assert [row["retry_class"] for row in outline_calls] == ["initial", "retry"]
    assert {row["operation_id"] for row in outline_calls} == {operation_id}
    assert all(row.state == "succeeded" for row in ledger.rows.values())


@pytest.mark.parametrize(
    ("streams", "keys"),
    [
        # The budget retry comes back short: the page-count retry follows it.
        ([_outline(10, over_budget=True), 9, 10],
         ["stream.primary", "stream.primary.outline-budget-retry", "stream.primary.outline-retry"]),
        # The page-count retry goes over budget: its own budget retry follows it.
        ([9, _outline(10, over_budget=True), 10],
         ["stream.primary", "stream.primary.outline-retry",
          "stream.primary.outline-retry.outline-budget-retry"]),
    ],
)
def test_the_budget_and_count_retries_never_share_a_slot(
    monkeypatch, fake_async_session, ledger, streams, keys,
):
    seen, _ = _run_generation(monkeypatch, fake_async_session, ledger, streams)

    assert seen["pages"] == 10
    assert [row["logical_call_key"] for row in ledger.reservations
            if row["stage"] == "outline"] == keys
    assert all(row.state == "succeeded" for row in ledger.rows.values())


def test_replaying_the_retry_slot_is_still_refused(monkeypatch, ledger):
    """The new slot is deterministic: the same retry twice is still a replay."""

    from services.provider_usage_instrumentation import (
        provider_usage_scope,
        public_operation_scope,
    )

    async def fake_stream(_client, **_kwargs):
        yield SimpleNamespace(type="content", chunk=_outline(10))

    monkeypatch.setattr(llm_utils, "_stream_generate_events_unadmitted", fake_stream)
    operation_id = uuid.uuid4()

    async def stream(**kwargs):
        async for _event in llm_utils.stream_generate_events(
            object(), model="test-model", **kwargs,
        ):
            pass

    def retry_once():
        return stream(is_retry=True, semantic_slot_suffix=".outline-retry")

    async def scenario():
        with public_operation_scope(operation_id, attempt_token="attempt-1",
                                    fencing_token=1), provider_usage_scope(
            job_id=uuid.uuid4(), operation="authored_generation", stage="outline",
            attempt_number=1,
        ):
            await stream()
            await retry_once()
            with pytest.raises(PublicAdmissionRejected) as refused:
                await retry_once()
        return refused.value.code

    assert asyncio.run(scenario()) == "public_provider_terminal_replay_unsupported"


def test_a_failed_call_after_the_sdk_boundary_has_a_receipt_key_of_its_own(monkeypatch, ledger):
    """Live run 3d339737 (2026-11-19): the receipts of failed outline calls were keyed by a per-scope
    sequence, so the failed first call and its failed retry (two scopes, the same attempt) collided on
    one key and the setup bootstrap could not match them to their ledger rows. A failed call's receipt
    is now keyed by its own request id, exactly like a successful call's."""

    from services.provider_usage_instrumentation import (
        ProviderUsageScope,
        provider_usage_scope,
        public_operation_scope,
    )
    from utils.hashing import sha256_hex

    receipts = []

    async def capture(receipt):
        receipts.append(receipt)

    monkeypatch.setattr("services.provider_usage_receipt_service.record_provider_usage_receipt_detached", capture)

    async def failing_stream(_client, **_kwargs):
        raise RuntimeError("the provider reply could not be used")
        yield  # pragma: no cover - makes this an async generator

    monkeypatch.setattr(llm_utils, "_stream_generate_events_unadmitted", failing_stream)
    job_id, operation_id = uuid.uuid4(), uuid.uuid4()
    calls = [("", False, "stream.primary"), (".outline-retry", True, "stream.primary.outline-retry")]

    async def scenario():
        with public_operation_scope(operation_id, attempt_token="attempt-1", fencing_token=1):
            for suffix, is_retry, _slot in calls:
                # The pipeline opens a new usage scope for each outline attempt of one job attempt.
                with provider_usage_scope(job_id=job_id, operation="authored_generation",
                                          stage="outline", attempt_number=1):
                    with pytest.raises(RuntimeError):
                        async for _event in llm_utils.stream_generate_events(
                            object(), model="test-model", is_retry=is_retry, semantic_slot_suffix=suffix,
                        ):
                            pass

    asyncio.run(scenario())

    assert [receipt.outcome for receipt in receipts] == ["failed", "failed"]
    expected = []
    for _suffix, _is_retry, slot in calls:
        scope = ProviderUsageScope(job_id=job_id, operation="authored_generation", stage="outline",
                                   attempt_number=1)
        request_id = scope.next_runtime_request_id(slot)
        expected.append(sha256_hex(f"receipt-v2:{job_id}:{request_id}:provider".encode("utf-8")))
    assert [receipt.receipt_key_hash for receipt in receipts] == expected
    assert len(set(expected)) == 2


def test_a_call_that_never_reached_the_sdk_leaves_no_failure_request_id(monkeypatch, ledger):
    """A refusal before the SDK boundary writes no receipt, so it must not queue a request id that
    a later failed call's receipt would take."""

    from services.provider_usage_instrumentation import (
        _ACTIVE_SCOPE,
        provider_usage_scope,
        public_operation_scope,
    )

    async def never_called(_client, **_kwargs):
        raise AssertionError("the SDK must not be reached")
        yield  # pragma: no cover

    monkeypatch.setattr(llm_utils, "_stream_generate_events_unadmitted", never_called)

    async def refuse(_fence):
        raise PublicAdmissionRejected("public_provider_budget_exhausted")

    monkeypatch.setattr(
        "services.provider_usage_instrumentation._assert_current_public_operation_fence", refuse)
    holder = {}

    async def scenario():
        with public_operation_scope(uuid.uuid4(), attempt_token="attempt-1", fencing_token=1):
            with provider_usage_scope(job_id=uuid.uuid4(), operation="authored_generation",
                                      stage="outline", attempt_number=1):
                holder["scope"] = _ACTIVE_SCOPE.get()
                with pytest.raises(PublicAdmissionRejected):
                    async for _event in llm_utils.stream_generate_events(object(), model="test-model"):
                        pass

    asyncio.run(scenario())

    assert holder["scope"]._failed_receipt_request_ids == []


# --- a collapsed outline: pages that are only heading marks -------------------------------------

def _collapsed_outline(count: int = 10) -> str:
    """What the model returned in live run 660e3407 (2026-11-19): an explanation instead of the first
    page, then pages that are nothing but ``##``."""
    slides = [{"content": "## Slide count check\n\nThe source holds 10 sections, so 9 slides cannot cover them."}]
    slides += [{"content": "##"} for _ in range(count - 1)]
    return json.dumps({"slides": slides})


def test_a_collapsed_outline_is_asked_for_once_more_naming_its_empty_pages(
    monkeypatch, fake_async_session, ledger,
):
    seen, _ = _run_generation(monkeypatch, fake_async_session, ledger, [_collapsed_outline(), 10])

    assert seen["pages"] == 10
    assert [row["logical_call_key"] for row in ledger.reservations
            if row["stage"] == "outline"] == ["stream.primary", "stream.primary.outline-retry"]


def test_a_second_collapsed_outline_fails_the_deck_at_the_outline_not_at_the_template_check(
    monkeypatch, fake_async_session, ledger,
):
    failure, _ = _run_generation(
        monkeypatch, fake_async_session, ledger,
        [_collapsed_outline(), _collapsed_outline()], expect_outline_failure=True,
    )

    from utils.outline_utils import OUTLINE_PAGES_EMPTY

    assert failure.status_code == 400
    assert failure.detail == OUTLINE_PAGES_EMPTY
    assert [row["logical_call_key"] for row in ledger.reservations
            if row["stage"] == "outline"] == ["stream.primary", "stream.primary.outline-retry"]


def test_the_retry_after_a_collapsed_outline_names_the_empty_pages(monkeypatch, fake_async_session, ledger):
    prompts = []
    original = outlines_module.get_messages

    def spying(*args, **kwargs):
        messages = original(*args, **kwargs)
        prompts.append(" ".join(str(getattr(message, "content", "")) for message in messages))
        return messages

    monkeypatch.setattr(outlines_module, "get_messages", spying)
    _run_generation(monkeypatch, fake_async_session, ledger, [_collapsed_outline(), 10])

    assert len(prompts) == 2
    assert "left slide(s) 2, 3, 4, 5, 6, 7, 8, 9, 10 empty" in prompts[1]
    assert "Return exactly 10 slides" in prompts[1]
    assert "left slide(s)" not in prompts[0]


@pytest.mark.parametrize(("content", "empty"), [
    ("##", True),
    ("", True),
    ("# \n\n- \n- ", True),
    ("## | * - _", True),
    ("# \ud55c\uae00 \uc81c\ubaa9", False),
    ("## 1", False),
    ("## a\n\n## b", False),
])
def test_only_a_page_with_no_text_counts_as_empty(content, empty):
    from models.presentation_outline_model import PresentationOutlineModel
    from utils.outline_utils import empty_outline_pages

    outline = PresentationOutlineModel(slides=[{"content": "# Title\n\ntext"}, {"content": content}])
    assert (empty_outline_pages(outline) == [1]) is empty


# --- a clarification question copied onto the pages (2026-11-21) --------------------------------
#
# The instructions said "one chapter per slide, never merge or split chapters", the source had 10
# chapters and n_slides was 9. Of 26 stored outlines of that request, 13 held the model's question
# about the slide count on every page and 3 held it on the first page followed by eight copies of
# one filler page. The texts below are verbatim from those stored outlines.

_QUESTION_KO = (
    "## 슬라이드 수 확인 필요\n"
    "원문은 총 10개 장입니다. 각 장을 합치거나 나누지 않고 한 슬라이드에 담으면 표지 포함 총 11장이"
    " 필요하여, 요청하신 9장과 충돌합니다.\n\n"
    "- 표지 포함 11장으로 작성할까요?\n"
    "- 9장을 유지해야 한다면, 본문에서 제외할 2개 장을 지정해 주시겠어요?"
)
_QUESTION_ZH = (
    "## 请确认页数\n\n原文包含10个章节。按“每章单独一页，不合并、不拆分”的要求，再加1页封面，共需11页，"
    "与指定的9页冲突。\n\n是否可以改为11页，以保留全部章节及其事实、数字和日期？"
)
_QUESTION_EN = (
    "## Slide count check needed\n"
    "The source has 10 chapters. Keeping each chapter on one slide without merging or splitting needs"
    " 11 slides including the cover, which conflicts with the 9 slides requested.\n\n"
    "- Shall I write 11 slides including the cover?\n"
    "- If 9 slides must stay, which 2 chapters should be left out?"
)

REPEATED_SHAPES = {
    # The question on every page (13 of 26 stored outlines).
    "question_on_every_page": [_QUESTION_KO] * 9,
    "question_on_every_page_translated": [_QUESTION_EN] * 9,
    # The question, then a "deleted" marker on every other page (ctl2 run 3).
    "question_then_deleted_markers": [_QUESTION_KO] + ["## 삭제"] * 8,
    # The question, then the deck title alone on every other page (armB run 1).
    "question_then_title_pages": [_QUESTION_KO] + ["## 한누리시 통합정보시스템 운영·유지관리 사업 제안서"] * 8,
    # The question in another language, then the Korean question on every other page (armB run 3).
    "question_in_two_languages": [_QUESTION_ZH] + [_QUESTION_KO] * 8,
    # Copies differ only in Markdown marks, spacing and case.
    "copies_with_other_markup": ["## Slide count\n- Shall I write 11 slides?",
                                 "# slide count\n\n* Shall I write 11 slides?",
                                 "**Slide Count**  Shall I write 11 slides?"],
}

_CHAPTERS = ["사업 개요", "수행 조직", "운영 현황 진단", "운영 체계", "장애 대응", "보안 관리",
             "정기 점검과 유지관리 일정", "성능 관리", "투입 인력과 사업 비용"]
LEGITIMATE_SHAPES = {
    "one_chapter_per_page": [f"## {name}\n- {name}의 핵심 사실 {index}건을 정리한다."
                             for index, name in enumerate(_CHAPTERS, 1)],
    # A deck of short pages: headings only, all different.
    "short_heading_pages": ["## Introduction", "## Market", "## Product", "## Team", "## Ask"],
    # An agenda page repeated between sections stays below half of the deck.
    "repeated_agenda_page": ["## Q3 review", "## Agenda\n- Sales\n- Costs\n- Outlook", "## Sales\n- +12%",
                             "## Agenda\n- Sales\n- Costs\n- Outlook", "## Costs\n- -3%",
                             "## Agenda\n- Sales\n- Costs\n- Outlook", "## Outlook\n- Hiring", "## Risks\n- FX",
                             "## Close"],
    # Pages that share a heading but say different things are not copies.
    "shared_heading_different_bodies": ["## Notice\n- Figures are unchanged.", "## Notice\n- Dates are unchanged.",
                                        "## Notice\n- One chapter per slide."],
    # Pages that differ by a single number are not copies either.
    "pages_differing_by_one_number": [f"## Quarter {quarter}\n- Revenue 120" for quarter in range(1, 5)],
    "single_page": [_QUESTION_KO],
}


def _outline_model(pages):
    from models.presentation_outline_model import PresentationOutlineModel

    return PresentationOutlineModel(slides=[{"content": page} for page in pages])


@pytest.mark.parametrize("shape", sorted(REPEATED_SHAPES))
def test_an_outline_of_copied_pages_is_recognised(shape):
    from utils.outline_utils import OUTLINE_PAGES_REPEATED, outline_collapse, repeated_outline_pages

    pages = REPEATED_SHAPES[shape]
    copies = repeated_outline_pages(_outline_model(pages))
    assert copies and len(copies) * 2 >= len(pages)
    assert all(index > 0 for index in copies)  # the first occurrence is never a copy
    collapse = outline_collapse(_outline_model(pages), "Keep every date.", 9)
    assert collapse.detail == OUTLINE_PAGES_REPEATED
    assert collapse.correction.startswith("Keep every date.\n\n")


@pytest.mark.parametrize("shape", sorted(LEGITIMATE_SHAPES))
def test_a_legitimate_outline_is_not_judged_a_copy(shape):
    from utils.outline_utils import outline_collapse, repeated_outline_pages

    pages = LEGITIMATE_SHAPES[shape]
    assert repeated_outline_pages(_outline_model(pages)) == []
    assert outline_collapse(_outline_model(pages), None, len(pages)) is None


def test_empty_pages_are_named_before_repeated_ones():
    """Pages that are only ``##`` are copies of each other too; the empty-page note is the precise one."""
    from utils.outline_utils import OUTLINE_PAGES_EMPTY, outline_collapse

    pages = [slide["content"] for slide in json.loads(_collapsed_outline())["slides"]]
    collapse = outline_collapse(_outline_model(pages), None, 10)
    assert collapse.detail == OUTLINE_PAGES_EMPTY
    assert "left slide(s) 2, 3" in collapse.correction


def test_the_repeated_pages_note_names_the_copies_and_the_fixed_count():
    from utils.outline_utils import outline_repeated_pages_correction

    note = outline_repeated_pages_correction(None, list(range(1, 15)), 15)
    assert note.startswith("The previous outline repeated the text of an earlier slide on slide(s)"
                           " 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13 and 2 more")
    assert "The slide count is fixed: return exactly 15 slides." in note
    assert "never write a question, a request for confirmation or a note about the slide count" in note
    assert "slide count is fixed" not in outline_repeated_pages_correction(None, [1], None)


def _repeated_outline(count: int = 10) -> str:
    return json.dumps({"slides": [{"content": _QUESTION_EN} for _ in range(count)]})


def test_an_outline_of_copied_pages_is_asked_for_once_more_in_the_shared_retry_slot(
    monkeypatch, fake_async_session, ledger,
):
    seen, _ = _run_generation(monkeypatch, fake_async_session, ledger, [_repeated_outline(), 10])

    assert seen["pages"] == 10
    assert [row["logical_call_key"] for row in ledger.reservations
            if row["stage"] == "outline"] == ["stream.primary", "stream.primary.outline-retry"]


def test_a_second_outline_of_copied_pages_fails_the_deck_at_the_outline(
    monkeypatch, fake_async_session, ledger,
):
    failure, _ = _run_generation(
        monkeypatch, fake_async_session, ledger,
        [_repeated_outline(), _repeated_outline()], expect_outline_failure=True,
    )

    from utils.outline_utils import OUTLINE_PAGES_REPEATED

    assert failure.status_code == 400
    assert failure.detail == OUTLINE_PAGES_REPEATED
    assert [row["logical_call_key"] for row in ledger.reservations
            if row["stage"] == "outline"] == ["stream.primary", "stream.primary.outline-retry"]


def test_the_retry_after_copied_pages_names_them_and_every_call_states_the_fixed_count(
    monkeypatch, fake_async_session, ledger,
):
    prompts = []
    original = outlines_module.get_messages

    def spying(*args, **kwargs):
        messages = original(*args, **kwargs)
        prompts.append(" ".join(str(getattr(message, "content", "")) for message in messages))
        return messages

    monkeypatch.setattr(outlines_module, "get_messages", spying)
    _run_generation(monkeypatch, fake_async_session, ledger, [_repeated_outline(), 10])

    assert len(prompts) == 2
    assert "an earlier slide on slide(s) 2, 3, 4, 5, 6, 7, 8, 9, 10 instead" in prompts[1]
    assert "repeated the text" not in prompts[0]
    # The prevention: the first request already says the requested count outranks the instructions.
    assert all("The number of slides is fixed at 10." in prompt for prompt in prompts)


def test_a_resumed_outline_is_never_judged_again(monkeypatch, fake_async_session, ledger):
    """A stored outline is the pinned plan of an admitted deck: it is reused as it is, with no outline call."""
    stored = {"slides": [{"content": _QUESTION_EN} for _ in range(10)]}

    seen, _ = _run_generation(monkeypatch, fake_async_session, ledger, [], authored_outline=stored)

    assert seen["pages"] == 10
    assert [row for row in ledger.reservations if row["stage"] == "outline"] == []
