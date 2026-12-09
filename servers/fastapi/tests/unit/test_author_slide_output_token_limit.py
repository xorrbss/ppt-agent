"""A document the provider cut at its output-token ceiling is its own failure.

The stream client here is shaped like ``llmai``'s chatgpt client: it drains the
raw Responses events through ``self._client.responses`` (which the guarded
transport wraps) and translates them into llmai stream chunks, building the
completion chunk's usage from ``response.completed`` only -- so a stream that
ends with ``response.incomplete`` arrives with ``usage=None``, exactly the
0.3.7 behaviour the reader has to see through.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from services.provider_usage_instrumentation import response_usage
from utils.provider_terminal_outcome import (
    ProviderTerminalOutcome,
    ProviderTerminalUsage,
)

_DOCUMENT = (
    "<!DOCTYPE html><html><head></head><body>"
    "<h1 data-qid='s.title'>authored</h1></body></html>"
)
_TRUNCATED = _DOCUMENT[: _DOCUMENT.index("</body>")] + "<p>cut mid-"
_USAGE = SimpleNamespace(input_tokens=120, output_tokens=16_000, total_tokens=16_120)


def _run(coro):
    return asyncio.run(coro)


# --- the llmai-shaped stream client over a guarded raw transport --------------


def _delta(text):
    return SimpleNamespace(type="response.output_text.delta", delta=text)


def _incomplete(usage=_USAGE):
    return SimpleNamespace(
        type="response.incomplete",
        response=SimpleNamespace(
            status="incomplete",
            incomplete_details=SimpleNamespace(reason="max_output_tokens"),
            usage=usage,
        ),
    )


def _completed(usage=_USAGE):
    return SimpleNamespace(
        type="response.completed",
        response=SimpleNamespace(status="completed", incomplete_details=None, usage=usage),
    )


class _Responses:
    def __init__(self, events):
        self.events = events

    def create(self, **_kwargs):
        return iter(self.events)


class _RawClient:
    def __init__(self, events):
        self.responses = _Responses(events)

    def with_options(self, **_options):
        return _RawClient(self.responses.events)


class _CompletionChunk:
    """A mutable completion chunk, like llmai's pydantic model."""

    type = "completion"

    def __init__(self, content, usage):
        self.content = content
        self.usage = usage


class _CodexStreamClient:
    def __init__(self, raw_events):
        self._client = _RawClient(raw_events)
        self.kwargs = None

    def generate(self, **kwargs):
        self.kwargs = kwargs
        return self._events()

    def _events(self):
        text = ""
        final_response = None
        for event in self._client.responses.create(stream=True):
            if event.type == "response.output_text.delta":
                text += event.delta
                yield SimpleNamespace(type="content", chunk=event.delta)
            elif event.type == "response.completed":
                final_response = event.response
        usage = getattr(final_response, "usage", None)
        yield _CompletionChunk(text, usage)


_CodexStreamClient.__module__ = "llmai.chatgpt.client"


# --- the non-streaming seam ---------------------------------------------------


def _outcome(finish_reason, usage=None):
    return ProviderTerminalOutcome(finish_reason, usage=usage)


# --- how the abort travels through the attempt loop ---------------------------


# --- the batch lane hands it to the rescue ------------------------------------


def _profile():
    return SimpleNamespace(strict_dom_gate=True, allow_summarization=True)


# --- the guarded (non-streaming) chatgpt path names the ceiling too -----------


def _guard_incomplete_error():
    from utils.provider_idempotency import ProviderOutcomeError

    return ProviderOutcomeError(
        "public_provider_response_incomplete", recovery_allowed=False
    )


# --- the author-stage rescue flags it by name ---------------------------------


def test_terminal_usage_stands_in_for_a_missing_usage_everywhere_it_is_read(monkeypatch):
    usage = ProviderTerminalUsage(
        input_tokens=10,
        output_tokens=20,
        details={"input_tokens_details": {"cached_tokens": 4}},
    )

    assert response_usage(SimpleNamespace(usage=usage)) == ("reported", 10, 20, 4)

    from services.generation_core.authoring import author_slide_svg as author
    from tests.unit.test_author_slide_svg_asset_offer import _stub_provider, _style, _svg

    seen = {}
    _stub_provider(monkeypatch, "", seen)
    monkeypatch.setattr(author, "_authoring_output_profile", lambda **_: (16_000, None))
    client = SimpleNamespace(
        get_model_capabilities=lambda _model: SimpleNamespace(max_output_tokens=SimpleNamespace(value=None)),
        _generation_defaults=SimpleNamespace(max_output_tokens_cap=None))
    monkeypatch.setattr(author, "get_client", lambda **_: client)
    monkeypatch.setattr(author, "get_generate_kwargs", lambda **kwargs: kwargs)
    reply = {"text": _svg("")[:-6] + "<text", "usage": _USAGE, "terminal": None}
    dispatched = []

    def generate(_client, **kwargs):
        dispatched.append(kwargs)
        def call():
            return SimpleNamespace(content=reply["text"], usage=reply["usage"])
        call.terminal_outcome = reply["terminal"]
        return call

    monkeypatch.setattr(author, "provider_generate_call", generate)

    def run(hint=None, *, preserved=True, recovery_budget=None):
        return _run(author.author_slide_svg("Source fact", _style(), "content", 0, 1,
                    source_preserved=preserved, correction_hint=hint,
                    source_recovery_budget=recovery_budget))

    first = run()
    hint = first.receipt["validation_error"]
    assert hint.startswith("svg_source_output_token_limit:")
    assert first.raw_response == reply["text"]
    assert first.receipt["source_output_budget"] == {
        "version": "svg-source-output-budget/v1", "requested_tokens": 16_000,
        "reported_output_tokens": 16_000, "finish_reason": None, "output_truncated": True}
    assert dispatched[-1]["kwargs"]["max_tokens"] == 16_000

    reply.update(text=_svg(""), usage=usage)
    recovered = run(hint)
    assert recovered.receipt["validation_error"] is None
    assert recovered.receipt["source_output_budget"]["requested_tokens"] == 32_768
    assert dispatched[-1]["kwargs"]["max_tokens"] == 32_768
    assert dispatched[-1]["timeout_seconds"] == dispatched[-1]["wall_timeout_seconds"]
    assert dispatched[-1]["timeout_seconds"] == author.svg_author_call_timeout_seconds(32_768)

    kind = "published-source-xml-recovery/v1"
    fresh = run(recovery_budget=kind)
    assert fresh.receipt["validation_error"] is None
    assert fresh.receipt["source_output_budget"] == {
        "version": "svg-source-output-budget/v1", "requested_tokens": 32_768,
        "reported_output_tokens": 20, "finish_reason": None, "output_truncated": False,
        "recovery_kind": kind}
    assert dispatched[-1]["kwargs"]["max_tokens"] == 32_768
    assert dispatched[-1]["timeout_seconds"] == dispatched[-1]["wall_timeout_seconds"]
    calls = len(dispatched)
    for preserved, invalid_kind in ((False, kind), (True, "unknown")):
        with pytest.raises(ValueError, match="svg_source_recovery_budget_invalid"):
            run(preserved=preserved, recovery_budget=invalid_kind)
    assert len(dispatched) == calls
    from services.generation_core.authoring.author_source_svg_layout import author_source_svg_layout
    with pytest.raises(ValueError, match="svg_source_recovery_budget_invalid"):
        _run(author_source_svg_layout(None, 0, {}, source_images={}, image_slots={},
            min_font_size_px=20, source_recovery_budget=kind))

    run(hint, preserved=False)
    assert dispatched[-1]["kwargs"]["max_tokens"] == 16_000
    reply.update(text=_svg("")[:-6] + "<text", usage=usage)
    malformed = run("unclosed token: line 1, column 1")
    assert not malformed.receipt["validation_error"].startswith("svg_source_output_token_limit:")
    assert dispatched[-1]["kwargs"]["max_tokens"] == 16_000
    reply.update(usage=None, terminal=_outcome("length"))
    assert run().receipt["validation_error"].startswith("svg_source_output_token_limit:")

    client.get_model_capabilities = lambda _model: SimpleNamespace(max_output_tokens=SimpleNamespace(value=24_000))
    client._generation_defaults.max_output_tokens_cap = 20_000
    run(hint)
    assert dispatched[-1]["kwargs"]["max_tokens"] == 20_000
