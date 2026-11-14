"""The usage receipt of a streamed provider call carries the class its ledger call was admitted under."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

import pytest

import utils.llm_utils as llm_utils


def _run(is_retry: bool, monkeypatch) -> tuple[list[dict], list[bool]]:
    receipts: list[dict] = []
    admissions: list[bool] = []

    @asynccontextmanager
    async def fake_admission(*, is_retry, semantic_slot, **_):
        admissions.append(is_retry)
        yield

    async def fake_unadmitted(*_args, **_kwargs):
        if False:
            yield None

    async def fake_record(**kwargs):
        receipts.append(kwargs)

    monkeypatch.setattr(llm_utils, "provider_call_admission", fake_admission)
    monkeypatch.setattr(llm_utils, "_stream_generate_events_unadmitted", fake_unadmitted)
    monkeypatch.setattr(llm_utils, "record_provider_call", fake_record)
    monkeypatch.setattr(llm_utils, "supports_provider_idempotency", lambda *a, **k: False)

    async def drain():
        async for _ in llm_utils.stream_generate_events(object(), is_retry=is_retry, model="m"):
            pass

    asyncio.run(drain())
    return receipts, admissions


@pytest.mark.parametrize("is_retry,expected", [(False, "initial"), (True, "retry")])
def test_streamed_call_receipt_matches_the_admitted_retry_class(monkeypatch, is_retry, expected):
    receipts, admissions = _run(is_retry, monkeypatch)
    assert admissions == [is_retry]
    assert [receipt["retry_class"] for receipt in receipts] == [expected]
