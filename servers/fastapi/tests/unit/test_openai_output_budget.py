"""The OpenAI platform output budget and the structured loop's length handling.

llmai has no metadata for ``gpt-6.1-sol`` / ``gpt-6.2-sol`` on the ``openai``
provider, so its balanced profile capped every call that set no limit at 8192
output tokens. Content briefs were cut there mid-JSON, and the parse retry
resent the identical request, which was cut again. These tests pin the two
fixes: the OpenAI platform client gives an unknown model the 32768 ceiling the
Anthropic client uses, and a reply the provider reports cut for length is not
resent as is.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from llmai.openai.client import OpenAIClient
from llmai.shared import JSONSchemaResponse, OpenAIClientConfig, SystemMessage, UserMessage
from llmai.shared.generation import GenerationDefaults
from openai.types.chat import ChatCompletion, ChatCompletionChunk

import utils.llm_config as llm_config
from utils.anthropic_structured_output import UNKNOWN_MODEL_DEFAULT_MAX_TOKENS
from utils.llm_utils import (
    StructuredOutputTruncatedError,
    generate_structured_with_schema_retries,
)
from utils.openai_platform_client import OpenAIPlatformClientConfig, RepositoryOpenAIClient
from utils.provider_idempotency import provider_generate_call, supports_provider_idempotency
from utils.provider_terminal_outcome import (
    FINISH_CONTENT_FILTER,
    FINISH_LENGTH,
    FINISH_STOP,
    ProviderTerminalOutcomeRecorder,
    terminal_outcome_from_chat_completion,
)
from utils.runtime_settings import RuntimeSettings

UNKNOWN_MODEL = "gpt-6.1-sol"
KNOWN_MODEL = "gpt-4o"  # llmai metadata: 16384 output tokens


def _platform_client(**config) -> RepositoryOpenAIClient:
    client = llm_config.get_client(config=OpenAIPlatformClientConfig(api_key="k", **config))
    assert type(client) is RepositoryOpenAIClient
    return client


# -- output ceiling ---------------------------------------------------------


def test_unknown_openai_model_gets_the_anthropic_ceiling():
    prepared = _platform_client().prepare_generation(model=UNKNOWN_MODEL)
    assert UNKNOWN_MODEL_DEFAULT_MAX_TOKENS == 32_768
    assert prepared.max_output_tokens == 32_768
    assert _platform_client().prepare_generation(model="gpt-6.2-sol").max_output_tokens == 32_768


def test_known_openai_model_keeps_llmai_metadata():
    prepared = _platform_client().prepare_generation(model=KNOWN_MODEL)
    assert prepared.max_output_tokens == 16_384
    assert prepared.max_output_tokens_explicit is False


@pytest.mark.parametrize("field", ["max_tokens", "max_output_tokens"])
def test_explicit_lower_limit_is_kept(field):
    prepared = _platform_client().prepare_generation(model=UNKNOWN_MODEL, **{field: 4_096})
    assert prepared.max_output_tokens == 4_096


def test_explicit_higher_limit_is_kept():
    prepared = _platform_client().prepare_generation(model=UNKNOWN_MODEL, max_tokens=50_000)
    assert prepared.max_output_tokens == 50_000


def test_explicit_profile_and_application_defaults_keep_precedence():
    client = _platform_client()
    assert client.prepare_generation(model=UNKNOWN_MODEL, profile="fast").max_output_tokens == 4_096
    configured = _platform_client(generation=GenerationDefaults(max_output_tokens=2_000))
    assert configured.prepare_generation(model=UNKNOWN_MODEL).max_output_tokens == 2_000
    capped = _platform_client(generation=GenerationDefaults(max_output_tokens_cap=12_000))
    assert capped.prepare_generation(model=UNKNOWN_MODEL).max_output_tokens == 12_000


def test_ollama_and_custom_openai_configs_keep_llmai_default():
    """Plain ``OpenAIClientConfig`` (Ollama, custom endpoints) is unchanged."""

    client = llm_config.get_client(
        config=OpenAIClientConfig(api_key="ollama", base_url="http://localhost:11434/v1")
    )
    assert type(client) is OpenAIClient
    assert client.prepare_generation(model=UNKNOWN_MODEL).max_output_tokens == 8_192


def test_openai_provider_builds_the_platform_config_and_others_do_not():
    openai_settings = RuntimeSettings.from_sources(
        environ={}, user_config={"LLM": "openai", "OPENAI_API_KEY": "key"}
    )
    assert type(llm_config.get_llm_config(openai_settings)) is OpenAIPlatformClientConfig
    ollama_settings = RuntimeSettings.from_sources(environ={}, user_config={"LLM": "ollama"})
    assert type(llm_config.get_llm_config(ollama_settings)) is OpenAIClientConfig


def test_platform_client_keeps_openai_idempotency_support():
    assert supports_provider_idempotency(_platform_client(), provider_id="openai")
    assert not supports_provider_idempotency(_platform_client(), provider_id="ollama")


# -- chat completions finish_reason ---------------------------------------


def _completion(text: str, finish_reason: str) -> ChatCompletion:
    return ChatCompletion.model_validate({
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "created": 0,
        "model": UNKNOWN_MODEL,
        "choices": [{
            "index": 0,
            "finish_reason": finish_reason,
            "message": {"role": "assistant", "content": text},
        }],
        "usage": {"prompt_tokens": 10, "completion_tokens": 32_768, "total_tokens": 32_778},
    })


def _chunk(text: str | None, finish_reason: str | None) -> ChatCompletionChunk:
    return ChatCompletionChunk.model_validate({
        "id": "chatcmpl-test",
        "object": "chat.completion.chunk",
        "created": 0,
        "model": UNKNOWN_MODEL,
        "choices": [{
            "index": 0,
            "finish_reason": finish_reason,
            "delta": {"content": text} if text is not None else {},
        }],
    })


@pytest.mark.parametrize(
    ("reason", "expected", "truncated"),
    [
        ("length", FINISH_LENGTH, True),
        ("stop", FINISH_STOP, False),
        ("tool_calls", FINISH_STOP, False),
        ("content_filter", FINISH_CONTENT_FILTER, False),
    ],
)
def test_chat_finish_reason_normalises(reason, expected, truncated):
    outcome = terminal_outcome_from_chat_completion(_completion("{}", reason))
    assert outcome.finish_reason == expected
    assert outcome.output_truncated is truncated


def test_stream_chunks_without_a_reason_leave_the_outcome_unset():
    recorder = ProviderTerminalOutcomeRecorder()
    recorder.observe_chat_completion(_chunk("{", None))
    assert recorder.outcome is None
    recorder.observe_chat_completion(_chunk(None, "length"))
    assert recorder.outcome.output_truncated is True
    recorder.observe_chat_completion(SimpleNamespace(choices=[], usage=None))
    assert recorder.outcome.output_truncated is True


class _Completions:
    def __init__(self, owner):
        self.owner = owner

    def create(self, **kwargs):
        self.owner.requests.append(kwargs)
        if kwargs.get("stream"):
            return iter(self.owner.stream_reply)
        return self.owner.replies.pop(0)


class _RawChatClient:
    """Stands in for ``openai.OpenAI``: chat completions only, no Responses."""

    def __init__(self, owner):
        self.owner = owner
        self.chat = SimpleNamespace(completions=_Completions(owner))

    def with_options(self, **_options):
        return _RawChatClient(self.owner)


class _Transport:
    def __init__(self, replies=(), stream_reply=()):
        self.requests: list[dict] = []
        self.replies = list(replies)
        self.stream_reply = list(stream_reply)


def _client_with(transport: _Transport) -> RepositoryOpenAIClient:
    client = _platform_client()
    client._client = _RawChatClient(transport)
    return client


def _kwargs(**extra):
    return {
        "model": UNKNOWN_MODEL,
        "messages": [SystemMessage(content="s"), UserMessage(content="u")],
        **extra,
    }


def test_unbounded_call_sends_the_ceiling_and_records_a_length_cut():
    transport = _Transport(replies=[_completion('{"items": ["a", "b', "length")])
    call = provider_generate_call(
        _client_with(transport), provider_id="openai", kwargs=_kwargs(), idempotency_key=None
    )
    call()
    assert transport.requests[0]["max_completion_tokens"] == 32_768
    assert call.terminal_outcome.output_truncated is True


def test_explicit_author_budget_is_sent_unchanged():
    transport = _Transport(replies=[_completion("<svg/>", "stop")])
    call = provider_generate_call(
        _client_with(transport),
        provider_id="openai",
        kwargs=_kwargs(max_tokens=6_000),
        idempotency_key=None,
    )
    call()
    assert transport.requests[0]["max_completion_tokens"] == 6_000
    assert call.terminal_outcome.finish_reason == FINISH_STOP


def test_streamed_chat_completion_records_its_finish_reason():
    transport = _Transport(stream_reply=[_chunk('{"a": ', None), _chunk(None, "length")])
    call = provider_generate_call(
        _client_with(transport), provider_id="openai", kwargs=_kwargs(stream=True),
        idempotency_key=None,
    )
    list(call())
    assert transport.requests[0]["stream"] is True
    assert call.terminal_outcome.output_truncated is True


# -- structured loop --------------------------------------------------------

_SCHEMA = {
    "type": "object",
    "properties": {"items": {"type": "array", "items": {"type": "string"}}},
    "required": ["items"],
}


@pytest.fixture(autouse=True)
def _openai_settings(monkeypatch):
    import utils.llm_utils as llm_utils

    monkeypatch.setattr(llm_utils, "get_extra_body", lambda: None)
    monkeypatch.setattr(llm_utils, "_provider_receipt_identity", lambda: "openai")


def _structured(client):
    return generate_structured_with_schema_retries(
        client,
        UNKNOWN_MODEL,
        messages=[SystemMessage(content="s"), UserMessage(content="u")],
        response_format=JSONSchemaResponse(name="response", json_schema=_SCHEMA, strict=False),
        json_schema=_SCHEMA,
    )


@pytest.mark.parametrize(
    "cut_text",
    [
        # llmai cannot JSON-decode the cut text and raises a synthetic 500,
        # which the transient retry used to resend.
        '{"items": ["a", "b',
        # Reasoning spent the whole budget: no visible text, so the parse
        # retry used to resend (the 2026-11 content-brief failures).
        "",
    ],
    ids=["partial_json", "empty_reply"],
)
def test_length_cut_reply_is_not_resent(cut_text):
    transport = _Transport(replies=[
        _completion(cut_text, "length"),
        _completion('{"items": ["a"]}', "stop"),
    ])
    with pytest.raises(StructuredOutputTruncatedError) as raised:
        asyncio.run(_structured(_client_with(transport)))
    assert isinstance(raised.value, HTTPException)
    assert raised.value.status_code == 400
    assert len(transport.requests) == 1


@pytest.mark.parametrize("bad_text", ['{"items": ["a", "b', ""], ids=["partial_json", "empty_reply"])
def test_unusable_reply_without_a_length_cut_is_still_retried(bad_text):
    transport = _Transport(replies=[
        _completion(bad_text, "stop"),
        _completion('{"items": ["a"]}', "stop"),
    ])
    assert asyncio.run(_structured(_client_with(transport))) == {"items": ["a"]}
    assert len(transport.requests) == 2
    assert transport.requests[0]["messages"] == transport.requests[1]["messages"]


def test_length_cut_reply_that_still_parses_is_kept():
    transport = _Transport(replies=[_completion('{"items": ["a"]}', "length")])
    assert asyncio.run(_structured(_client_with(transport))) == {"items": ["a"]}
    assert len(transport.requests) == 1
