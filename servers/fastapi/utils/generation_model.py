"""Request-scoped Codex model presets for durable presentation generation."""

from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Iterator

from fastapi import HTTPException

from enums.llm_provider import LLMProvider
from utils.llm_provider import get_llm_provider
from utils.runtime_settings import (
    RuntimeSettings,
    resolve_runtime_settings,
    runtime_settings_context,
)


CODEX_GENERATION_PRESETS: dict[str, tuple[str, str]] = {
    "luna-medium": ("gpt-6.1-sol", "medium"),
    "luna-high": ("gpt-6.1-sol", "high"),
    "sol-low": ("gpt-6.1-sol", "low"),
    "sol-medium": ("gpt-6.1-sol", "medium"),
    "sol-high": ("gpt-6.1-sol", "high"),
    # sol6-* are a legacy alias of sol-* (same gpt-6.1-sol target): kept so
    # stored configs/requests carrying the old sol6-* id still resolve
    # identically.
    "sol6-low": ("gpt-6.1-sol", "low"),
    "sol6-medium": ("gpt-6.1-sol", "medium"),
    "sol6-high": ("gpt-6.1-sol", "high"),
    "astra-low": ("gpt-6.1-sol", "low"),
    "astra-medium": ("gpt-6.1-sol", "medium"),
}

# These require an operator-supplied rate card. Check it on explicit selection
# so installations using only the bundled presets retain their boot contract.
_CATALOG_REQUIRED_PRESETS = {
    "astra63-low": ("gpt-6.3-astra", "low"),
    "astra63-medium": ("gpt-6.3-astra", "medium"),
    "astra63-premium": ("gpt-6.3-astra", "medium"),
}


def generation_model_settings(
    preset: str | None,
    settings: RuntimeSettings | None = None,
) -> RuntimeSettings:
    snapshot = resolve_runtime_settings(settings)
    if not preset:
        return snapshot
    selection = CODEX_GENERATION_PRESETS.get(preset) or _CATALOG_REQUIRED_PRESETS.get(preset)
    if selection is None:
        raise HTTPException(status_code=422, detail="codex_generation_preset_invalid")
    # The managed test stack may explicitly assign one preset to an existing
    # subscription. Do not mutate the administrator's default provider.
    if preset == os.environ.get("PRESENTON_LOCAL_CODEX_PRESET") or (
        preset == "astra63-premium" and os.environ.get("PRESENTON_PREMIUM_PILOT") == "1"
    ):
        if not snapshot.get("CODEX_ACCESS_TOKEN") or not snapshot.get("CODEX_REFRESH_TOKEN"):
            raise HTTPException(status_code=422, detail="codex_generation_account_required")
        snapshot = snapshot.with_overrides({"LLM": LLMProvider.CODEX.value})
    if get_llm_provider(snapshot) != LLMProvider.CODEX:
        raise HTTPException(
            status_code=422,
            detail="codex_generation_preset_requires_codex_provider",
        )
    model, effort = selection
    if preset in _CATALOG_REQUIRED_PRESETS:
        from services.provider_pricing_registry import (
            PublicProviderPricingUnavailable,
            resolve_public_provider_pricing,
        )

        try:
            resolve_public_provider_pricing(
                provider_id=LLMProvider.CODEX.value, model_id=model, settings=snapshot
            )
        except PublicProviderPricingUnavailable as exc:
            raise HTTPException(status_code=422, detail=exc.code) from exc
    return snapshot.with_overrides(
        {"CODEX_MODEL": model, "CODEX_REASONING_EFFORT": effort}
    )


@contextmanager
def generation_model_context(preset: str | None) -> Iterator[RuntimeSettings]:
    settings = generation_model_settings(preset)
    with runtime_settings_context(settings):
        yield settings


__all__ = [
    "CODEX_GENERATION_PRESETS",
    "generation_model_context",
    "generation_model_settings",
]
