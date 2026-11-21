"""The OpenAI platform client: llmai's, with an output budget for unknown models.

llmai resolves a call's output limit from its bundled model metadata. A model
it has no metadata for (``gpt-6.1-sol`` / ``gpt-6.2-sol`` on the ``openai``
provider) falls back to 8192 tokens under the default balanced profile
(``llmai.shared.generation._profile_limit``), and a structured reply longer
than that -- a content brief reached 10,465 tokens on codex -- is cut mid-JSON.
:class:`RepositoryOpenAIClient` gives such a model the ceiling the Anthropic
client already uses (``UNKNOWN_MODEL_DEFAULT_MAX_TOKENS``, 32768) instead.

It applies only when the call states no limit of its own: an explicit
``max_tokens`` / ``max_output_tokens`` or ``profile``, an application default
(``GenerationDefaults.max_output_tokens`` or a non-default profile) and
llmai's own metadata for a model it knows all keep precedence, and
``GenerationDefaults.max_output_tokens_cap`` still caps the result.

Ollama and custom OpenAI-compatible endpoints reuse ``OpenAIClientConfig`` and
may serve small local models, so they keep llmai's default: only the
``OPENAI`` provider builds :class:`OpenAIPlatformClientConfig`, and only that
config selects this client (``utils.llm_config.get_client``).
"""

from __future__ import annotations

from typing import Any

from llmai.openai.client import OpenAIClient
from llmai.shared import OpenAIClientConfig
from llmai.shared.generation import GenerationProfile, PreparedGeneration

from utils.anthropic_structured_output import UNKNOWN_MODEL_DEFAULT_MAX_TOKENS


class OpenAIPlatformClientConfig(OpenAIClientConfig):
    """``OpenAIClientConfig`` for the OpenAI platform itself (``LLMProvider.OPENAI``)."""


class RepositoryOpenAIClient(OpenAIClient):
    """llmai's OpenAI client with a 32768-token default for unknown models."""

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

    def _advertised_output_limit(self, model: str) -> int | None:
        advertised = self.get_model_capabilities(model).max_output_tokens.value
        return advertised if isinstance(advertised, int) and advertised > 0 else None


__all__ = ["OpenAIPlatformClientConfig", "RepositoryOpenAIClient"]
