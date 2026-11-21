"""The OpenAI platform provider on the Responses API (``utils/openai_platform_client.py``).

On Chat Completions an image-bearing request reused no cached prompt prefix
unless its whole text matched an earlier request's, so no svg author or repair
call shared the deck's system prefix. These tests pin the Responses request the
``OPENAI`` provider now sends -- through the real OpenAI SDK, captured at the
HTTP transport -- and that truncation, usage and idempotency keep working.
"""

from __future__ import annotations

import asyncio
import json

import httpx
import openai
import pytest
from llmai.shared import (
    AssistantMessage,
    AssistantReasoningItem,
    ImageContentPart,
    JSONSchemaResponse,
    OpenAIApiType,
    OpenAIClientConfig,
    SystemMessage,
    TextContentPart,
    UserMessage,
)

import utils.llm_config as llm_config
from services.provider_usage_instrumentation import response_usage
from utils.llm_utils import (
    StructuredOutputTruncatedError,
    extract_text,
    generate_structured_with_schema_retries,
)
from utils.openai_platform_client import (
    OpenAIPlatformClientConfig,
    RepositoryOpenAIClient,
    responses_extra_body,
)
from utils.provider_idempotency import provider_generate_call, supports_provider_idempotency
from utils.runtime_settings import RuntimeSettings

MODEL = "gpt-6.2-sol"
PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000")
SCHEMA = {
    "type": "object",
    "properties": {"items": {"type": "array", "items": {"type": "string"}}},
    "required": ["items"],
    "additionalProperties": False,
}


def _response(text: str, *, status: str = "completed", cached: int = 0) -> dict:
    return {
        "id": "resp_test",
        "object": "response",
        "created_at": 0,
        "model": MODEL,
        "status": status,
        "incomplete_details": {"reason": "max_output_tokens"} if status == "incomplete" else None,
        "output": [{
            "type": "message", "id": "msg_test", "role": "assistant", "status": status,
            "content": [{"type": "output_text", "text": text, "annotations": []}],
        }],
        "parallel_tool_calls": True,
        "tool_choice": "auto",
        "tools": [],
        "usage": {
            "input_tokens": 12_000, "input_tokens_details": {"cached_tokens": cached},
            "output_tokens": 40, "output_tokens_details": {"reasoning_tokens": 30},
            "total_tokens": 12_040,
        },
    }


def _sse(*events: dict) -> bytes:
    return b"".join(
        f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode() for event in events
    )


class _Wire:
    """The HTTP transport under the real OpenAI SDK: records each request."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        reply = self.replies.pop(0)
        if isinstance(reply, bytes):
            return httpx.Response(200, content=reply, headers={"content-type": "text/event-stream"})
        return httpx.Response(200, json=reply)

    def body(self, index: int = 0) -> dict:
        return json.loads(self.requests[index].content)


def _client(wire: _Wire, api_type: OpenAIApiType = OpenAIApiType.RESPONSES) -> RepositoryOpenAIClient:
    client = llm_config.get_client(config=OpenAIPlatformClientConfig(api_key="sk-test", api_type=api_type))
    assert type(client) is RepositoryOpenAIClient
    client._client = openai.OpenAI(
        api_key="sk-test", http_client=httpx.Client(transport=httpx.MockTransport(wire))
    )
    return client


def _messages(*, image: bool = False) -> list:
    user = UserMessage(content=["page", ImageContentPart(data=PNG, mime_type="image/png")] if image else "page")
    return [SystemMessage(content="deck rules"), user]


def _call(client, *, idempotency_key=None, **kwargs):
    return provider_generate_call(
        client, provider_id="openai", kwargs={"model": MODEL, "messages": _messages(), **kwargs},
        idempotency_key=idempotency_key,
    )


# -- configuration -----------------------------------------------------------


def test_openai_provider_uses_the_responses_api_and_others_keep_chat_completions():
    openai_settings = RuntimeSettings.from_sources(
        environ={}, user_config={"LLM": "openai", "OPENAI_API_KEY": "key"}
    )
    config = llm_config.get_llm_config(openai_settings)
    assert type(config) is OpenAIPlatformClientConfig
    assert config.api_type == OpenAIApiType.RESPONSES
    ollama = llm_config.get_llm_config(RuntimeSettings.from_sources(environ={}, user_config={"LLM": "ollama"}))
    assert type(ollama) is OpenAIClientConfig
    assert ollama.api_type == OpenAIApiType.COMPLETIONS


def test_extra_body_translation():
    assert responses_extra_body(None) == {"store": False}
    assert responses_extra_body({"reasoning_effort": "medium", "prompt_cache_key": "lane"}) == {
        "reasoning": {"effort": "medium"}, "prompt_cache_key": "lane", "store": False,
    }
    # An effort already stated in the nested form wins; an explicit store is kept.
    assert responses_extra_body(
        {"reasoning_effort": "low", "reasoning": {"effort": "high"}, "store": True}
    ) == {"reasoning": {"effort": "high"}, "store": True}


# -- request shapes on the wire ---------------------------------------------


def test_author_shaped_request_on_the_wire():
    wire = _Wire(_response("<svg/>"))
    call = provider_generate_call(
        _client(wire), provider_id="openai",
        kwargs={"model": MODEL, "messages": _messages(image=True), "max_tokens": 16_000,
                "extra_body": {"reasoning_effort": "medium", "prompt_cache_key": "svg-lane"}},
        idempotency_key="idem-1", outcome_scope="authored",
    )
    assert extract_text(call().content) == "<svg/>"
    request = wire.requests[0]
    body = wire.body()
    assert request.url.path == "/v1/responses"
    assert request.headers["Idempotency-Key"] == "idem-1"
    assert body["reasoning"] == {"effort": "medium"}
    assert body["prompt_cache_key"] == "svg-lane"
    assert body["store"] is False
    assert body["max_output_tokens"] == 16_000
    assert "temperature" not in body and "reasoning_effort" not in body
    system, user = body["input"]
    assert system["role"] == "system" and system["content"] == [{"type": "input_text", "text": "deck rules"}]
    assert [part["type"] for part in user["content"]] == ["input_text", "input_image"]
    assert user["content"][1]["image_url"].startswith("data:image/png;base64,")
    assert call.terminal_outcome.finish_reason == "stop"


def test_unbounded_call_sends_the_unknown_model_ceiling_as_max_output_tokens():
    wire = _Wire(_response("ok"))
    _call(_client(wire))()
    assert wire.body()["max_output_tokens"] == 32_768
    # No effort stated: llmai's implicit reasoning summary is not requested.
    assert "reasoning" not in wire.body()


def test_an_explicit_reasoning_summary_is_kept():
    wire = _Wire(_response("ok"))
    _call(_client(wire), extra_body={"reasoning": {"effort": "low", "summary": "auto"}})()
    assert wire.body()["reasoning"] == {"effort": "low", "summary": "auto"}


@pytest.mark.parametrize("strict", [True, False])
def test_structured_request_uses_text_format(strict):
    wire = _Wire(_response('{"items": ["a"]}'))
    response = _call(
        _client(wire),
        response_format=JSONSchemaResponse(name="response", json_schema=SCHEMA, strict=strict),
    )()
    fmt = wire.body()["text"]["format"]
    assert fmt["type"] == "json_schema" and fmt["name"] == "response" and fmt["strict"] is strict
    assert response.content == {"items": ["a"]}


def test_function_tools_use_the_responses_tool_shape():
    from llmai.shared import Tool
    from pydantic import BaseModel

    class Args(BaseModel):
        query: str

    wire = _Wire(_response("ok"))
    _call(_client(wire), tools=[Tool(name="lookup", description="d", input_schema=Args, strict=True)])()
    tool = wire.body()["tools"][0]
    assert tool["type"] == "function" and tool["name"] == "lookup" and tool["strict"] is True


def test_history_sends_no_unresolvable_item_ids():
    """With store=False a replayed item cannot be looked up by its id."""

    wire = _Wire(_response("ok"))
    history = AssistantMessage(
        id="msg_prev", content=[TextContentPart(text="earlier")],
        thinking=[AssistantReasoningItem(id="rs_plain", summary=["s"]),
                  AssistantReasoningItem(id="rs_sealed", summary=[], encrypted_content="opaque")],
    )
    provider_generate_call(
        _client(wire), provider_id="openai",
        kwargs={"model": MODEL, "messages": [*_messages(), history, UserMessage(content="next")],
                "reasoning": None},
        idempotency_key=None,
    )()
    items = wire.body()["input"]
    reasoning = [item for item in items if item.get("type") == "reasoning"]
    assert [item["id"] for item in reasoning] == ["rs_sealed"]
    assistant = next(item for item in items if item.get("role") == "assistant")
    assert "id" not in assistant


# -- truncation, streaming, usage ---------------------------------------------


def test_incomplete_response_is_recorded_as_a_length_cut():
    wire = _Wire(_response('{"items": ["a", "b', status="incomplete"))
    call = _call(_client(wire))
    call()
    assert call.terminal_outcome.output_truncated is True
    assert call.terminal_outcome.raw_reason == "max_output_tokens"


def test_structured_length_cut_is_not_resent(monkeypatch):
    import utils.llm_utils as llm_utils

    monkeypatch.setattr(llm_utils, "get_extra_body", lambda: None)
    monkeypatch.setattr(llm_utils, "_provider_receipt_identity", lambda: "openai")
    wire = _Wire(_response("", status="incomplete"), _response('{"items": ["a"]}'))
    with pytest.raises(StructuredOutputTruncatedError):
        asyncio.run(generate_structured_with_schema_retries(
            _client(wire), MODEL, messages=_messages(),
            response_format=JSONSchemaResponse(name="response", json_schema=SCHEMA, strict=True),
            json_schema=SCHEMA,
        ))
    assert len(wire.requests) == 1


def _stream(text: str, *, terminal: str) -> bytes:
    final = _response(text, status="completed" if terminal == "response.completed" else "incomplete", cached=9_984)
    return _sse(
        {"type": "response.created", "sequence_number": 0, "response": {**final, "status": "in_progress", "output": [], "usage": None}},
        {"type": "response.output_text.delta", "sequence_number": 1, "item_id": "msg_test", "output_index": 0,
         "content_index": 0, "delta": text, "logprobs": []},
        {"type": terminal, "sequence_number": 2, "response": final},
    )


def test_streamed_completion_carries_content_and_cached_usage():
    wire = _Wire(_stream('{"items": ["a"]}', terminal="response.completed"))
    call = _call(_client(wire), stream=True)
    events = list(call())
    assert wire.body()["stream"] is True and wire.body()["store"] is False
    completion = events[-1]
    assert extract_text(completion.content) == '{"items": ["a"]}'
    assert response_usage(completion) == ("reported", 12_000, 40, 9_984)
    assert call.terminal_outcome.finish_reason == "stop"


def test_streamed_length_cut_is_recorded():
    wire = _Wire(_stream('{"items": ["a', terminal="response.incomplete"))
    call = _call(_client(wire), stream=True)
    list(call())
    assert call.terminal_outcome.output_truncated is True


def test_cached_tokens_reach_the_receipt_reader():
    wire = _Wire(_response("ok", cached=10_496))
    assert response_usage(_call(_client(wire))()) == ("reported", 12_000, 40, 10_496)


# -- idempotency and the chat completions path -------------------------------


def test_platform_client_keeps_provider_idempotency_support():
    client = _client(_Wire())
    assert supports_provider_idempotency(client, provider_id="openai")


def test_a_chat_completions_config_sends_the_flat_effort_unchanged():
    chat = {
        "id": "c", "object": "chat.completion", "created": 0, "model": MODEL,
        "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "ok"}}],
        "usage": {"prompt_tokens": 5, "completion_tokens": 1, "total_tokens": 6},
    }
    wire = _Wire(chat)
    _call(_client(wire, OpenAIApiType.COMPLETIONS), extra_body={"reasoning_effort": "low"})()
    assert wire.requests[0].url.path == "/v1/chat/completions"
    assert wire.body()["reasoning_effort"] == "low" and "store" not in wire.body()

@pytest.mark.parametrize("tool_choice", [None, {"mode": "required"}])
def test_web_search_is_not_sent_and_is_logged(caplog, tool_choice):
    """As on Chat Completions, the OpenAI provider does not search the web."""

    from llmai.shared import Tool, WebSearchTool
    from pydantic import BaseModel

    class Args(BaseModel):
        query: str

    lookup = Tool(name="lookup", description="d", input_schema=Args, strict=True)
    wire = _Wire(_stream('{"items": []}', terminal="response.completed"), _response("ok"))
    with caplog.at_level("INFO", logger="utils.openai_platform_client"):
        list(_call(_client(wire), stream=True, tools=[WebSearchTool()], tool_choice=tool_choice)())
        _call(_client(wire), tools=[WebSearchTool(), lookup], tool_choice=tool_choice)()
    assert "tools" not in wire.body(0) and "tool_choice" not in wire.body(0)
    assert [tool["name"] for tool in wire.body(1)["tools"]] == ["lookup"]
    expected_choice = {"type": "function", "name": "lookup"} if tool_choice else None
    assert wire.body(1).get("tool_choice") == expected_choice
    assert [r.getMessage() for r in caplog.records].count(
        "OpenAI request asked for web search; the web_search tool is not sent"
    ) == 2
