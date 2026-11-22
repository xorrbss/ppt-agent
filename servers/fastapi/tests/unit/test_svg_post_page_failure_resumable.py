"""A deck whose pages are all checkpointed is not discarded by a deck-level failure.

Covers the three failure shapes of the 2026-11 audit: a final-selected review
that could not read a page's render, a crashed isolated renderer, and an untyped
defect in a deck-level step (quality review, publication).
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from services.authored_checkpoint_errors import AuthoredStageError
from services.generation_core.drivers.svg import collect, quality_recovery
from services.presentation_generation_attempt_timing import _generation_exception_failure, _safe_failure
from services.public_generation_worker_lifecycle import (
    durable_generation_failure,
    mark_exhausted_evidence_unrecorded,
)
from services.workspace_operation_handler_registry import WorkspaceOperationLeaseLost
from utils.renderer_worker_response import (
    RendererIntegrityError,
    RendererIsolationError,
    decode_worker_response,
)

PNG = b"\x89PNG\r\n\x1a\n" + b"render"


# -- (1) final-selected review: a page's render ------------------------------------------------


def test_selected_render_prefers_the_inline_render():
    hooks = SimpleNamespace(read_png=lambda _payload: pytest.fail("sealed render read for an inline one"))
    assert quality_recovery._selected_render(0, {}, PNG, hooks) == PNG


def test_selected_render_reads_a_source_reflow_page_sealed_render():
    hooks = SimpleNamespace(read_png=lambda payload: PNG if payload["png_sha256"] == "sealed" else None)
    assert quality_recovery._selected_render(3, {"png_sha256": "sealed"}, None, hooks) == PNG


@pytest.mark.parametrize("sealed", [None, b""])
def test_selected_render_missing_is_a_typed_retryable_stage_error(sealed):
    hooks = SimpleNamespace(read_png=lambda _payload: sealed)
    with pytest.raises(AuthoredStageError) as raised:
        quality_recovery._selected_render(10, {"png_sha256": "gone"}, None, hooks)
    error = raised.value
    assert (error.code, error.retryable, error.slide_index, error.stage) == (
        "svg_selected_render_unavailable", True, 10, "quality")
    # The durable decision keeps the code and allows a resume from checkpoints.
    assert _generation_exception_failure(error) == {"code": "svg_selected_render_unavailable", "retryable": True}
    assert _safe_failure(error.as_safe_dict()) == ("svg_selected_render_unavailable", True)


def test_live_final_selected_review_fails_typed_before_any_marker_or_call(monkeypatch):
    """The identity of a review over an unreadable render is never computed or persisted."""

    async def authority(_job, _hooks):
        return None

    monkeypatch.setattr(quality_recovery, "ensure_recovery_authority", authority)
    monkeypatch.setattr(quality_recovery, "read_quality_recovery_execution_plan",
                        lambda _snapshot: {"final_selected_review": {"review_call_limit": 1}})
    from services.generation_core.drivers.svg import quality as deck_quality
    monkeypatch.setattr(deck_quality, "_gate_intact",
                        lambda _advisory: {"digest": "d", "inputDigest": "i", "binding": {}})

    async def no_review(*_args, **_kwargs):
        pytest.fail("a review was dispatched over an unreadable render")

    monkeypatch.setattr(deck_quality, "deck_advisory", no_review)
    execution = {"rounds": [{"status": "completed", "advisory": {"gate": "sealed"}}]}
    persisted = []

    async def persist():
        persisted.append(True)

    pages = [({"svg_content": "<svg/>", "png_sha256": "a"}, None),
             ({"svg_content": "<svg/>", "png_sha256": "b"}, None)]
    hooks = SimpleNamespace(read_png=lambda payload: PNG if payload["png_sha256"] == "a" else None)
    ctx = SimpleNamespace(snapshot={}, quality_recovery_runtime_binding="binding")
    with pytest.raises(AuthoredStageError) as raised:
        asyncio.run(quality_recovery._review_live_final_selected(
            ctx, pages, SimpleNamespace(), hooks, None, execution, persist))
    assert (raised.value.code, raised.value.slide_index, raised.value.retryable) == (
        "svg_selected_render_unavailable", 1, True)
    assert "final_selected_review" not in execution and persisted == []


# -- (2) the isolated renderer's own classification --------------------------------------------


def test_renderer_crash_is_a_typed_retryable_failure():
    crash = RendererIsolationError("Command '['chrome-headless-shell.exe', '--headless=new']' returned 3221225477")
    assert _generation_exception_failure(crash) == {"code": "renderer_worker_failed", "retryable": True}
    assert durable_generation_failure(crash) == ("renderer_worker_failed", True)


def test_unbound_renderer_response_is_typed_and_not_retried():
    unbound = RendererIntegrityError("authored renderer response identity mismatch")
    assert isinstance(unbound, RendererIsolationError)
    assert _generation_exception_failure(unbound) == {"code": "renderer_response_unbound", "retryable": False}
    assert durable_generation_failure(unbound) == ("renderer_response_unbound", False)


def test_worker_reported_failure_decodes_to_the_retryable_type():
    payload = (b'{"schema_version":"authored-render-response/v1","ok":false,'
               b'"error":"Command chrome-headless-shell crashed","error_type":"CalledProcessError"}')
    with pytest.raises(RendererIsolationError) as raised:
        decode_worker_response(payload)
    assert type(raised.value) is RendererIsolationError and raised.value.retryable is True


def test_response_outside_the_contract_decodes_to_the_integrity_type():
    payload = b'{"schema_version":"authored-render-response/v1","ok":false,"error":"x","extra":1}'
    with pytest.raises(RendererIntegrityError, match="invalid fields"):
        decode_worker_response(payload)


def test_an_exhausted_page_still_denies_a_renderer_retry():
    crash = RendererIsolationError("worker crashed")
    collect._forbid_automatic_retry(crash)
    assert crash.retryable is False and RendererIsolationError.retryable is True
    assert durable_generation_failure(crash) == ("renderer_worker_failed", False)


# -- (3) deck-level steps after every page is checkpointed -------------------------------------


def _run_step(error, stage="quality"):
    async def step():
        with collect._resumable_deck_step(stage):
            raise error

    asyncio.run(step())


def test_untyped_deck_step_defect_becomes_resumable():
    defect = TypeError("object supporting the buffer API required")
    with pytest.raises(AuthoredStageError) as raised:
        _run_step(defect)
    error = raised.value
    assert (error.code, error.retryable, error.stage, error.slide_index) == (
        "svg_deck_step_failed", True, "quality", None)
    assert error.cause is defect and error.__cause__ is defect
    safe = error.as_safe_dict()
    assert safe["exception_type"] == "TypeError" and safe["retryable"] is True
    assert _safe_failure(safe) == ("svg_deck_step_failed", True)


def test_publication_step_defect_keeps_its_stage():
    with pytest.raises(AuthoredStageError) as raised:
        _run_step(KeyError("svg_content"), stage="publication")
    assert (raised.value.code, raised.value.stage) == ("svg_deck_step_failed", "publication")


@pytest.mark.parametrize("error", [
    ValueError("svg_final_selected_evidence_unproven"),
    # Longer than the classifier's 64-character message-code bound: still a declared verdict.
    ValueError("svg_quality_recovery_review_group_evidence_invalid_for_the_sealed_global_scope"),
    AuthoredStageError(slide_index=None, stage="quality", code="svg_quality_recovery_review_conflict",
                       retryable=False),
    RendererIntegrityError("authored renderer response identity mismatch"),
    WorkspaceOperationLeaseLost(),
])
def test_typed_and_control_errors_keep_their_own_decision(error):
    with pytest.raises(type(error)) as raised:
        _run_step(error)
    assert raised.value is error


def test_lost_exhausted_page_evidence_is_never_made_resumable():
    defect = RuntimeError("boom")
    mark_exhausted_evidence_unrecorded(defect)
    with pytest.raises(RuntimeError) as raised:
        _run_step(defect)
    assert raised.value is defect


def test_transient_database_error_keeps_its_own_classification():
    from sqlalchemy.exc import OperationalError

    transient = OperationalError("select 1", {}, Exception("connection reset"))
    with pytest.raises(OperationalError) as raised:
        _run_step(transient)
    assert raised.value is transient


def test_cancellation_passes_through():
    with pytest.raises(asyncio.CancelledError):
        _run_step(asyncio.CancelledError())


@pytest.mark.parametrize(("code", "expected"), [
    ("renderer_worker_failed", "service_interrupted"),
    ("svg_selected_render_unavailable", "service_interrupted"),
    ("renderer_response_unbound", "internal_defect"),
    ("svg_deck_step_failed", "internal_defect"),
])
def test_new_codes_have_a_user_facing_class(code, expected):
    from services.generation_failure_class import classify_generation_failure

    assert classify_generation_failure(code) == expected
