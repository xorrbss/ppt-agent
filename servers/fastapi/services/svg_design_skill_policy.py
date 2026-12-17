"""Freeze the selected design brief and generation policy on the admitted template."""
from __future__ import annotations

from services.svg_templates.design_instructions import author_design_instructions
from utils.hashing import canonical_json_digest


SKILL_MODE = "reverse-design-v1"
SNAPSHOT_KEY = "design_skill_policy"
# The unversioned skill snapshots retain their original outline and page model.
AUTHOR_MODEL = "gpt-6.2-sol"
AUTHOR_EFFORT = "medium"
PAGE_AUTHOR_MODEL = "gpt-6.3-astra"
PAGE_AUTHOR_EFFORT = "low"
POLICY_VERSION = 2


def design_model_pin(version: int) -> tuple[str, str]:
    if type(version) is not int or version not in (1, POLICY_VERSION):
        raise ValueError("svg_design_skill_snapshot_conflict")
    return ((PAGE_AUTHOR_MODEL, PAGE_AUTHOR_EFFORT) if version == POLICY_VERSION
            else (AUTHOR_MODEL, AUTHOR_EFFORT))


def _policy(snapshot: dict, mode: str, *, pin: dict | None = None, raw: dict | None = None,
            version: int = POLICY_VERSION) -> dict:
    from services.svg_templates.generation import template_selection

    if mode != SKILL_MODE:
        raise ValueError("svg_design_skill_mode_unsupported")
    model, effort = design_model_pin(version)
    selection = template_selection(snapshot)
    if selection is None and pin is None:
        raise ValueError("svg_design_skill_template_required")
    if selection is not None:
        if pin is not None and pin != selection.get("template_pin"):
            raise ValueError("svg_design_skill_selection_conflict")
        projection = selection.get("style_projection")
        raw = projection.get("design_instructions") if isinstance(projection, dict) else None
    if not raw:
        raise ValueError("svg_design_skill_instructions_required")
    brief = author_design_instructions(raw)
    if not brief["text"].strip():
        raise ValueError("svg_design_skill_instructions_required")
    if snapshot.get("template_design_instructions", brief) != brief:
        raise ValueError("svg_design_skill_instructions_conflict")
    examples = snapshot.get("skill_examples")
    if examples is not None and (selection is not None or not isinstance(examples, list) or not examples):
        raise ValueError("svg_design_skill_snapshot_conflict")
    return {
        **({"version": version} if version == POLICY_VERSION else {}),
        "mode": mode,
        **({"template_digest": selection["digest"]} if selection is not None else {"skill_pin": pin}),
        "instructions_digest": canonical_json_digest(raw),
        **({"examples_digest": canonical_json_digest(examples)} if examples else {}),
        "model": model,
        "effort": effort,
    }


def freeze_skill_policy(snapshot: dict, mode: str, *, pin: dict | None = None, raw: dict | None = None,
                        examples: list | None = None) -> None:
    from services.generation_core.authoring.design_skill.selection import SELECTION_REVISION

    existing = read_skill_policy(snapshot)
    if not existing and examples and not snapshot.get("svg_template"):
        snapshot["skill_examples"] = examples
    version = existing.get("version", 1) if existing is not None else POLICY_VERSION
    policy = _policy(snapshot, mode, pin=pin, raw=raw, version=version)
    if existing is not None and existing != policy:
        raise ValueError("svg_design_skill_snapshot_conflict")
    if "template_digest" in policy:
        raw = snapshot["svg_template"]["style_projection"]["design_instructions"]
    snapshot["template_design_instructions"] = author_design_instructions(raw)
    # Record the selector on first admission only. Previously issued briefs
    # without this key keep their historical selection and digest on replay.
    if SNAPSHOT_KEY not in snapshot:
        snapshot["design_skill_selection_revision"] = SELECTION_REVISION
    snapshot[SNAPSHOT_KEY] = policy
    snapshot["digest"] = canonical_json_digest(
        {key: value for key, value in snapshot.items() if key != "digest"}, allow_nan=True,
    )


def read_skill_policy(snapshot: dict) -> dict | None:
    if SNAPSHOT_KEY not in snapshot:
        return None
    policy = snapshot[SNAPSHOT_KEY]
    brief = snapshot.get("template_design_instructions")
    if not isinstance(policy, dict) or not isinstance(brief, dict):
        raise ValueError("svg_design_skill_snapshot_conflict")
    raw = {key: brief[key] for key in ("version", "source", "text") if key in brief}
    if policy != _policy(snapshot, policy.get("mode"), pin=policy.get("skill_pin"), raw=raw,
                         version=policy.get("version", 1)):
        raise ValueError("svg_design_skill_snapshot_conflict")
    return policy


def validate_skill_selection(snapshot: dict, request: object) -> None:
    policy = read_skill_policy(snapshot)
    selected = getattr(request, "svg_design_skill_pin", None)
    if selected is None and policy is None:
        return
    if selected is None or policy is None:
        raise ValueError("svg_design_skill_selection_conflict")
    pin = selected.model_dump(mode="json", by_alias=True)
    if pin != policy.get("skill_pin", (snapshot.get("svg_template") or {}).get("template_pin")):
        raise ValueError("svg_design_skill_selection_conflict")
    admitted = getattr(request, "_svg_design_skill_instructions", None)
    if admitted is not None and canonical_json_digest(admitted) != policy["instructions_digest"]:
        raise ValueError("svg_design_skill_instructions_conflict")
    if admitted is not None and "examples_digest" in policy and (
        getattr(request, "_svg_skill_examples", None) != snapshot.get("skill_examples")
    ):
        raise ValueError("svg_design_skill_snapshot_conflict")


async def load_skill_instructions(session, selected, *, allow_archived=False, request=None):
    from fastapi import HTTPException
    from services.svg_templates.catalog import admitted_template_version
    from services.svg_templates.storage import load_material

    if not allow_archived:
        from services.svg_templates.availability import require_new_template_admission
        require_new_template_admission()
    pin = selected.model_dump(mode="json", by_alias=True)
    version = await admitted_template_version(session, pin, allow_archived=allow_archived)
    material = await load_material(session, version)
    if request is not None:
        from services.generation_core.authoring.design_skill.adaptive import skill_examples
        request._svg_skill_examples = skill_examples(material.get("package") or {})
    raw = material["style_projection"].get("design_instructions")
    if not raw:
        raise HTTPException(422, "svg_design_skill_instructions_required")
    return raw


async def prepare_skill_request(request, session) -> None:
    from fastapi import HTTPException
    frozen = getattr(request, "_svg_style_snapshot", None)
    request._svg_design_skill_instructions = await load_skill_instructions(
        session, request.svg_design_skill_pin, allow_archived=frozen is not None, request=request
    )
    if frozen is not None:
        try:
            validate_skill_selection(frozen, request)
        except ValueError as error:
            raise HTTPException(409, str(error)) from error


def approved_design_author_pin(snapshot: dict) -> tuple[str, str] | None:
    """The sealed v1 design selection fixes the author even without a skill brief."""
    if "approved_design" not in (snapshot.get("svg_template") or {}):
        return None
    from services.svg_templates.generation import template_selection

    selection = template_selection(snapshot)
    if selection is None:
        raise ValueError("svg_template_design_invalid")
    design = selection["approved_design"]
    if (selection.get("mode") != "template-redesign" or not isinstance(design, dict)
            or design.get("schema_version") != "svg-template-design/v1"):
        raise ValueError("svg_template_design_invalid")
    return PAGE_AUTHOR_MODEL, PAGE_AUTHOR_EFFORT


def outline_design_options(request: object) -> dict:
    """Select the same policy for the outline without passing template data to the writer."""
    snapshot = getattr(request, "_svg_style_snapshot", None) or {}
    policy = read_skill_policy(snapshot)
    if policy is not None:
        return {"design_skill": True, "design_policy_version": policy.get("version", 1)}
    if getattr(request, "svg_design_skill_pin", None) is not None:
        return {"design_skill": True}
    selection = snapshot.get("svg_template") or getattr(request, "_svg_template_selection", None)
    if selection and approved_design_author_pin({"svg_template": selection}) is not None:
        return {"design_skill": True}
    return {}


def require_skill_provider(provider: str, *, model: str = AUTHOR_MODEL):
    """Keep the chosen model inside the configured provider and pricing policy."""
    from enums.llm_provider import LLMProvider
    from services.provider_pricing_admission import _catalog_is_configured
    from services.provider_pricing_registry import (
        PublicProviderPricingUnavailable, resolve_public_provider_pricing,
    )
    from utils.llm_config import disable_thinking
    from utils.runtime_settings import resolve_runtime_settings

    if provider not in (LLMProvider.CODEX.value, LLMProvider.OPENAI.value):
        raise ValueError("svg_design_skill_provider_unsupported")
    if model not in (AUTHOR_MODEL, PAGE_AUTHOR_MODEL):
        raise ValueError("svg_design_skill_model_pin_conflict")
    settings = resolve_runtime_settings()
    if disable_thinking(settings):
        raise ValueError("svg_design_skill_dispatch_conflict")
    if _catalog_is_configured(settings):
        try:
            return resolve_public_provider_pricing(
                provider_id=provider, model_id=model, settings=settings,
            )
        except PublicProviderPricingUnavailable as error:
            raise ValueError("svg_design_skill_model_unpriced") from error
