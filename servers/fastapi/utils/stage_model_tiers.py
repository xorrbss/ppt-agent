"""Per-stage Codex model tiers for svg generation (``SVG_STAGE_MODEL_TIERS``).

A deck normally sends every provider call to its one configured model. With the
internal knob set, a fresh svg admission freezes a map from auxiliary stages to
a cheaper Codex model (and optionally a reasoning effort) into the deck's style
snapshot (``services/svg_generation_admission.pin_svg_style``). The generation
operation binds that frozen map for the whole deck; a running or resumed deck
therefore never reads the process setting again.

One choke point applies it: ``tiered_generate_kwargs`` rewrites the model and
effort of a request in ``utils.provider_idempotency.provider_generate_call``,
which every generation provider call goes through, keyed by the stage of the
active ``provider_usage_scope``. The usage instrumentation reads the same
mapping (``tiered_model``) so admission, pricing and the usage receipt name the
model that was actually sent.

The slide author and its repair always keep the deck's model: those stages
cannot be tiered. Only the Codex provider is affected; admission refuses the
knob for any other provider.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Iterator, Mapping

SNAPSHOT_KEY = "stage_model_tiers"
REVISION = "svg-stage-model-tiers/v1"
PROVIDER_ID = "codex"

#: Stages whose provider calls may move to a tier model (``provider_usage_scope`` stage labels).
TIERABLE_STAGES = ("outline", "content_brief", "illustrate", "header", "vqa")
#: Stages that always keep the deck's model.
FIXED_STAGES = ("author", "repair")

#: Codex model ids a ChatGPT-account Codex login accepted on the 2026-11-21 probe
#: (one tiny request each, effort low and medium). gpt-6.2-luna, gpt-6.2-terra,
#: gpt-6.1-luna and gpt-6-terra were refused ("not supported when using Codex with
#: a ChatGPT account").
CODEX_TIER_MODELS = frozenset({
    "gpt-6.1-sol",
    "gpt-6.1-terra",
    "gpt-6-luna",
    "gpt-5.6-terra",
    "gpt-5.6-luna",
})
#: Efforts the probe confirmed for every accepted model.
TIER_EFFORTS = ("low", "medium")

#: Named profiles. A stage a profile leaves out keeps the deck's model, so the
#: profiles keep vqa on the deck model (sol) and only move the four cheapest stages.
PROFILES: dict[str, dict[str, dict[str, str]]] = {
    "luna": {stage: {"model": "gpt-6-luna"}
             for stage in ("outline", "content_brief", "illustrate", "header")},
    "terra": {stage: {"model": "gpt-6.1-terra"}
              for stage in ("outline", "content_brief", "illustrate", "header")},
}

_OFF_VALUES = frozenset({"", "off", "false", "0", "none"})

_BOUND_TIERS: ContextVar[Mapping[str, Mapping[str, str]] | None] = ContextVar(
    "svg_stage_model_tiers", default=None)
_ACTIVE_STAGE: ContextVar[str | None] = ContextVar("provider_usage_stage", default=None)


def _entry(stage: str, model: object, effort: object = None) -> dict[str, str]:
    if stage in FIXED_STAGES:
        raise ValueError("svg_stage_model_tiers_stage_fixed")
    if stage not in TIERABLE_STAGES:
        raise ValueError("svg_stage_model_tiers_stage_unknown")
    if not isinstance(model, str) or model not in CODEX_TIER_MODELS:
        raise ValueError("svg_stage_model_tiers_model_unsupported")
    entry = {"model": model}
    if effort is not None:
        if effort not in TIER_EFFORTS:
            raise ValueError("svg_stage_model_tiers_effort_unsupported")
        entry["effort"] = effort
    return entry


def parse_stage_model_tiers(value: str | None) -> dict[str, dict[str, str]] | None:
    """The stage map a knob value selects, or ``None`` when the knob is off.

    Accepted values: ``off`` (default), a profile name (``luna``, ``terra``), or a
    comma list ``stage=model[@effort]`` over the tierable stages, for example
    ``outline=gpt-6-luna,content_brief=gpt-6-luna,vqa=gpt-6.1-sol@low``.
    Raises ``ValueError`` with a ``svg_stage_model_tiers_*`` code otherwise.
    """
    text = (value or "").strip()
    if text.lower() in _OFF_VALUES:
        return None
    if text.lower() in PROFILES:
        return {stage: dict(entry) for stage, entry in PROFILES[text.lower()].items()}
    stages: dict[str, dict[str, str]] = {}
    for item in text.split(","):
        stage, separator, target = (part.strip() for part in item.partition("="))
        if not separator or not stage or not target:
            raise ValueError("svg_stage_model_tiers_invalid")
        model, _, effort = (part.strip() for part in target.partition("@"))
        if stage in stages:
            raise ValueError("svg_stage_model_tiers_invalid")
        stages[stage] = _entry(stage, model, effort or None)
    return stages


def admitted_stage_model_tiers(value: str | None, *, provider_id: str) -> dict | None:
    """The snapshot value a fresh admission freezes, or ``None`` with the knob off."""
    stages = parse_stage_model_tiers(value)
    if stages is None:
        return None
    if provider_id != PROVIDER_ID:
        raise ValueError("svg_stage_model_tiers_requires_codex_provider")
    if not stages:
        raise ValueError("svg_stage_model_tiers_invalid")
    return {"revision": REVISION, "provider": PROVIDER_ID, "stages": stages}


def validate_frozen_stage_model_tiers(frozen: object) -> dict | None:
    """Check a stored snapshot value; ``None`` (no pin) stays untiered."""
    if frozen is None:
        return None
    if (not isinstance(frozen, Mapping) or set(frozen) != {"revision", "provider", "stages"}
            or frozen.get("revision") != REVISION or frozen.get("provider") != PROVIDER_ID
            or not isinstance(frozen.get("stages"), Mapping) or not frozen["stages"]):
        raise ValueError("svg_stage_model_tiers_snapshot_invalid")
    for stage, entry in frozen["stages"].items():
        if not isinstance(entry, Mapping) or not set(entry) <= {"model", "effort"}:
            raise ValueError("svg_stage_model_tiers_snapshot_invalid")
        _entry(stage, entry.get("model"), entry.get("effort"))
    return {"revision": REVISION, "provider": PROVIDER_ID,
            "stages": {stage: dict(entry) for stage, entry in frozen["stages"].items()}}


@contextmanager
def bind_stage_model_tiers(frozen: object) -> Iterator[None]:
    """Bind one deck's frozen stage map for everything the generation runs."""
    checked = validate_frozen_stage_model_tiers(frozen)
    if checked is None:
        yield
        return
    token = _BOUND_TIERS.set(checked["stages"])
    try:
        yield
    finally:
        _BOUND_TIERS.reset(token)


@contextmanager
def provider_stage(stage: str) -> Iterator[None]:
    """Name the stage of the provider calls made inside (set by ``provider_usage_scope``)."""
    token = _ACTIVE_STAGE.set(stage)
    try:
        yield
    finally:
        _ACTIVE_STAGE.reset(token)


def active_provider_stage() -> str | None:
    """The stage named by the innermost ``provider_stage``, or ``None`` outside one."""
    return _ACTIVE_STAGE.get()


def _active_tier(provider_id: object) -> Mapping[str, str] | None:
    tiers = _BOUND_TIERS.get()
    if tiers is None or str(provider_id) != PROVIDER_ID:
        return None
    return tiers.get(_ACTIVE_STAGE.get() or "")


def tiered_model(provider_id: object, model: str) -> str:
    """The model a call of the active stage is actually sent to."""
    tier = _active_tier(provider_id)
    return model if tier is None else tier["model"]


def tiered_generate_kwargs(provider_id: object, kwargs: dict[str, Any]) -> dict[str, Any]:
    """Rewrite one request's model and effort for the active stage's tier.

    Without a bound tier for this provider and stage the same dict is returned
    untouched, so an untiered request is byte-identical to before.
    """
    tier = _active_tier(provider_id)
    if tier is None:
        return kwargs
    kwargs["model"] = tier["model"]
    effort = tier.get("effort")
    if effort is not None:
        extra_body = dict(kwargs.get("extra_body") or {})
        reasoning = extra_body.get("reasoning")
        extra_body["reasoning"] = {**(reasoning if isinstance(reasoning, Mapping) else {}),
                                   "effort": effort}
        kwargs["extra_body"] = extra_body
    return kwargs


__all__ = [
    "CODEX_TIER_MODELS", "FIXED_STAGES", "PROFILES", "REVISION", "SNAPSHOT_KEY",
    "TIERABLE_STAGES", "TIER_EFFORTS", "admitted_stage_model_tiers", "bind_stage_model_tiers",
    "parse_stage_model_tiers", "provider_stage", "tiered_generate_kwargs", "tiered_model",
    "validate_frozen_stage_model_tiers",
]
