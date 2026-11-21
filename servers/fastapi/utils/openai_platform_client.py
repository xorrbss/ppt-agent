"""The OpenAI platform client: llmai's, on the Responses API, with an output budget for unknown models.

Output budget. llmai resolves a call's output limit from its bundled model
metadata. A model it has no metadata for (``gpt-6.1-sol`` / ``gpt-6.2-sol`` on
the ``openai`` provider) falls back to 8192 tokens under the default balanced
profile (``llmai.shared.generation._profile_limit``), and a structured reply
longer than that -- a content brief reached 10,465 tokens on codex -- is cut
mid-JSON. :class:`RepositoryOpenAIClient` gives such a model the ceiling the
Anthropic client already uses (``UNKNOWN_MODEL_DEFAULT_MAX_TOKENS``, 32768)
instead. It applies only when the call states no limit of its own: an explicit
``max_tokens`` / ``max_output_tokens`` or ``profile``, an application default
(``GenerationDefaults.max_output_tokens`` or a non-default profile) and llmai's
own metadata for a model it knows all keep precedence, and
``GenerationDefaults.max_output_tokens_cap`` still caps the result. On the
Responses API llmai sends the resolved limit as ``max_output_tokens``.

Responses API. ``utils.llm_config`` builds the ``OPENAI`` provider's config
with ``api_type=RESPONSES``: on Chat Completions a request that carries an
image got no prompt-cache hit unless its whole text matched an earlier
request's, so no svg author or repair call (they all carry images) reused the
deck's ~10k-token system prefix; on the Responses API the same requests reuse
it (measured 2026-11-22). Four request details differ from llmai's defaults:

* The repository states reasoning effort as the flat Chat Completions field
  ``extra_body["reasoning_effort"]`` (``utils.llm_config.get_extra_body``,
  ``author_call_runtime``); it becomes ``reasoning={"effort": ...}``, which is
  what the Responses API takes.
* ``store=False``: nothing is kept on the provider's side, as on Chat
  Completions. A multi-turn history therefore cannot refer to an earlier item
  by id, so a replayed assistant message is sent without its id and a reasoning
  item is sent only when it carries its ``encrypted_content``.
* llmai drops the hosted ``web_search`` tool on Chat Completions and sends it
  on the Responses API. The OpenAI provider has never searched the web, so
  it is dropped here at the same point and in the same way, and a request
  that asked for it is logged (whether to turn real search on is a separate
  decision).
* llmai asks for a reasoning summary (``"summary": "auto"``) on every call that
  states no effort of its own. Chat Completions never produced one; it is
  dropped unless a caller asked for a summary explicitly.

Everything else -- ``prompt_cache_key`` and other ``extra_body`` fields,
structured output (``text.format``), images (``input_image``), tools and
streaming -- is llmai's own Responses mapping. A reply cut at the output limit
ends with ``status="incomplete"`` (``incomplete_details.reason ==
"max_output_tokens"``), which ``utils.provider_stream_guard`` records on the
bounded call as ``finish_reason="length"``.

Ollama and custom OpenAI-compatible endpoints reuse ``OpenAIClientConfig`` and
may serve small local models, so they keep llmai's default output limit and
Chat Completions: only the ``OPENAI`` provider builds
:class:`OpenAIPlatformClientConfig`, and only that config selects this client
(``utils.llm_config.get_client``).
"""

from __future__ import annotations

import logging
from typing import Any

from llmai.openai.client import OpenAIClient
from llmai.shared import AssistantMessage, OpenAIClientConfig, OpenAIApiType
from llmai.shared.tools import (
    LLMTool,
    ToolChoice,
    WebSearchTool,
    filter_resolved_tools_for_provider,
    resolve_tools,
)
from llmai.shared.generation import GenerationProfile, PreparedGeneration
from openai import Omit

from utils.anthropic_structured_output import UNKNOWN_MODEL_DEFAULT_MAX_TOKENS

LOGGER = logging.getLogger(__name__)


class OpenAIPlatformClientConfig(OpenAIClientConfig):
    """``OpenAIClientConfig`` for the OpenAI platform itself (``LLMProvider.OPENAI``)."""


def responses_extra_body(extra_body: dict | None) -> dict:
    """One call's ``extra_body`` as the Responses API takes it.

    The flat ``reasoning_effort`` moves into ``reasoning.effort`` (an effort
    already stated there wins), ``store`` defaults to ``False``, and every
    other field -- ``prompt_cache_key`` among them -- is kept as it is.
    """

    body = dict(extra_body or {})
    effort = body.pop("reasoning_effort", None)
    if effort is not None:
        reasoning = body.get("reasoning")
        reasoning = dict(reasoning) if isinstance(reasoning, dict) else {}
        reasoning.setdefault("effort", effort)
        body["reasoning"] = reasoning
    body.setdefault("store", False)
    return body


class RepositoryOpenAIClient(OpenAIClient):
    """llmai's OpenAI client with a 32768-token default for unknown models and
    the Responses request details above."""

    def prepare_generation(
        self,
        *,
        model: str,
        profile: GenerationProfile | str | None = None,
        max_tokens: int | None = None,
        max_output_tokens: int | None = None,
        **kwargs: Any,
    ) -> PreparedGeneration:
        if (
            max_tokens is None
            and max_output_tokens is None
            and profile is None
            and self._generation_defaults.max_output_tokens is None
            and GenerationProfile(self._generation_defaults.profile)
            == GenerationProfile.BALANCED
            and self._advertised_output_limit(model) is None
        ):
            max_tokens = UNKNOWN_MODEL_DEFAULT_MAX_TOKENS
        return super().prepare_generation(
            model=model,
            profile=profile,
            max_tokens=max_tokens,
            max_output_tokens=max_output_tokens,
            **kwargs,
        )

    def generate(self, *, extra_body: dict | None = None, **kwargs: Any) -> Any:
        if self._api_type == OpenAIApiType.RESPONSES:
            extra_body = responses_extra_body(extra_body)
        return super().generate(extra_body=extra_body, **kwargs)

    def _openai_responses_reasoning_and_extra_body(
        self,
        reasoning_effort: Any,
        extra_body: dict | None,
    ) -> tuple[dict[str, object] | Omit, dict | None]:
        stated = (extra_body or {}).get("reasoning")
        summary_requested = (isinstance(stated, dict) and "summary" in stated) or (
            reasoning_effort is not None and getattr(reasoning_effort, "summary", None) is not None
        )
        reasoning, request_extra_body = super()._openai_responses_reasoning_and_extra_body(
            reasoning_effort, extra_body
        )
        if not summary_requested and isinstance(reasoning, dict):
            reasoning = {key: value for key, value in reasoning.items() if key != "summary"} or Omit()
        return reasoning, request_extra_body

    def _assistant_message_to_openai_responses_input_items(
        self,
        message: AssistantMessage,
    ) -> list[dict[str, object]]:
        items = []
        for item in super()._assistant_message_to_openai_responses_input_items(message):
            if item.get("type") == "reasoning" and item.get("encrypted_content") is None:
                continue
            if item.get("type") == "message":
                item = {key: value for key, value in item.items() if key != "id"}
            items.append(item)
        return items

    def _get_openai_responses_tools_and_tool_choice_or_omit(
        self,
        tools: list[LLMTool] | None,
        tool_choice: ToolChoice | None,
    ) -> tuple[list[dict[str, object]] | Omit, object | Omit]:
        # llmai's Chat Completions mapping filtered with
        # supports_web_search=False; keep that filter, in Responses tool shape.
        if any(isinstance(tool, WebSearchTool) for tool in tools or ()):
            LOGGER.info("OpenAI request asked for web search; the web_search tool is not sent")
        resolved = filter_resolved_tools_for_provider(
            resolve_tools(tools, tool_choice),
            supports_web_search=False,
        )
        openai_tools = self._llm_tools_to_openai_responses_tools(resolved.function_tools)
        if not openai_tools:
            return Omit(), Omit()
        if not resolved.requires_tool:
            return openai_tools, Omit()
        if len(resolved.function_tools) == 1:
            return openai_tools, {"type": "function", "name": resolved.function_tools[0].name}
        return openai_tools, "required"

    def _advertised_output_limit(self, model: str) -> int | None:
        advertised = self.get_model_capabilities(model).max_output_tokens.value
        return advertised if isinstance(advertised, int) and advertised > 0 else None


__all__ = ["OpenAIPlatformClientConfig", "RepositoryOpenAIClient", "responses_extra_body"]
