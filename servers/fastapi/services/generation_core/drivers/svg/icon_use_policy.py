"""Offered icons a diagram or step page must use (owner decision 2026-11-15, policy b).

The deck's infographic plan (``assets/infographic_plan.py``) gives every page an
archetype, and the asset offer (``assets/offer.py``) gives the nodes of each
figure page an icon the deck's one selection call picked from the style's
family (``utils/llm_calls/select_deck_icons.py``). A new-copy page was told an
offered icon is optional support to omit when unsupported, and in 24 live decks
(2026-11-15) the receipts showed ``vectorIcons.used == []`` on every page: the
selection call was spent and nothing was drawn.

Under this policy a page whose planned figure is a step or diagram archetype
and that was offered at least one flattened vector icon must place at least one
of those icons. Every other page keeps the optional policy, and icons the offer
did not provide stay forbidden (the author rules already forbid inventing an
image). The page's author prompt names the required slots
(``icon_use_prompt``); a page that still draws none fails with
``asset_icon_required_unused``, a layout failure (every word stays on the page,
``quality/page_failure_kind.py``), and the existing static repair in
``render._attempt_render`` asks the author once for a page that places one
(``icon_use_repair_hint``).

A deck freezes this policy at admission (``SNAPSHOT_KEY``); the offer records the
planned archetype of each figure page (``RECEIPT_KEY``) only for such a deck, so
a stored or resumed deck admitted before it keeps its prompts and verdicts.
"""
from __future__ import annotations

import json
from collections.abc import Mapping

SNAPSHOT_KEY = "icon_use_policy"
REVISION = "svg-icon-use/v1"

#: Offer receipt key: ``{page index as a string: planned archetype}`` of each figure page.
RECEIPT_KEY = "figureArchetypes"

#: Archetypes whose nodes are ordered steps (``utils/llm_calls/author_infographic_plan``):
#: steps one after another, a loop, dated events, phases, parallel tracks of steps.
STEP_ARCHETYPES = frozenset({"process", "cycle", "timeline", "roadmap", "swimlane"})
#: Archetypes whose nodes are the parts of a structural diagram: a tree, tiers, a hub,
#: overlapping sets, a decision split, a narrowing set, a supported stack, two axes.
DIAGRAM_ARCHETYPES = frozenset({"hierarchy", "layers", "hub_spoke", "venn", "branch", "funnel",
                                "pyramid", "matrix"})
#: The rest of the plan's vocabulary keeps optional icons: ``kpi``, ``gauge``,
#: ``comparison``, ``before_after``, ``icon_list``, ``checklist``, ``scene``, ``none``.
REQUIRED_ARCHETYPES = STEP_ARCHETYPES | DIAGRAM_ARCHETYPES

FAILURE_KIND = "asset_icon_required_unused"
#: ``payload["assetOffer"]["vectorIcons"]`` key of a page's requirement.
PAYLOAD_KEY = "requiredOneOf"

PROMPT_RULE = (
    "This page's planned figure is the named step or diagram figure, and each listed icon slot was "
    "picked for one of its items. Place at least one of these slots (more where each one supports "
    "its own item): <image href=\"source-slot-ID\"> 32-64px square directly beside the text of the "
    "item its description names. Use only offered slots; never draw, invent or fetch another icon."
)

REPAIR_INSTRUCTION = (
    "This step or diagram page was offered the icons below for its items but placed none of them. "
    "Place at least one of these offered icon slots as <image href=\"source-slot-ID\"> 32-64px "
    "square directly beside the text of the item its description names, and move or reflow that "
    "item's neighbours only as needed to make room. Use only these offered slots; never draw or "
    "invent another icon. Preserve every word, number, unit and relation; never shrink, clip, hide "
    "or delete text."
)

_OTHER_QID_LIMIT = 4


def icon_use_policy(snapshot: object) -> bool:
    """Whether a deck was admitted with this policy (frozen at admission)."""
    return isinstance(snapshot, Mapping) and snapshot.get(SNAPSHOT_KEY) == REVISION


def required_icon_use(snapshot: object, offer: object, index: int, *, icons_optional: bool) -> dict | None:
    """``{"figure", "slots": {slot id: description}}`` for a page that must place an icon, else ``None``.

    ``offer`` is the driver's per-page projection (``asset_slots.SvgAssetOffer``).
    Only a deck admitted with the policy, whose icons are otherwise optional
    (new-copy pages; elsewhere every offered icon is already required), on a page
    planned as a step or diagram figure with at least one flattened vector icon.
    """
    if not icon_use_policy(snapshot) or not icons_optional or offer is None:
        return None
    archetypes = getattr(offer, "receipt", {}).get(RECEIPT_KEY)
    figure = archetypes.get(str(index)) if isinstance(archetypes, Mapping) else None
    if figure not in REQUIRED_ARCHETYPES:
        return None
    vectors = offer.vector[index] if 0 <= index < len(offer.vector) else {}
    slots = {slot: str(entry.get("description") or "") for slot, entry in sorted(vectors.items())
             if entry.get("kind") == "icon" and entry.get("vector") is not None}
    if not slots:
        return None
    return {"figure": figure, "slots": slots}


def icon_use_prompt(requirement: Mapping, manifest: Mapping) -> str:
    """The per-page prompt block that names the required icon slots."""
    slots = requirement.get("slots") if isinstance(requirement, Mapping) else None
    if (not isinstance(slots, Mapping) or not slots or requirement.get("figure") not in REQUIRED_ARCHETYPES
            or not set(slots) <= set(manifest)):
        raise ValueError("svg_required_icon_use_invalid")
    return "\n\n" + json.dumps({"required_icon_use": {
        "figure": requirement["figure"],
        "at_least_one_of": [{"slot_id": slot, "description": slots[slot]} for slot in sorted(slots)],
        "rule": PROMPT_RULE}}, ensure_ascii=False)


def apply_icon_use_quality(quality: dict, payload: Mapping) -> None:
    """Fail a page that was required to place an offered icon and placed none (a layout failure)."""
    offer = payload.get("assetOffer") if isinstance(payload, Mapping) else None
    vector = offer.get("vectorIcons") if isinstance(offer, Mapping) else None
    requirement = vector.get(PAYLOAD_KEY) if isinstance(vector, Mapping) else None
    slots = requirement.get("slots") if isinstance(requirement, Mapping) else None
    if not isinstance(slots, Mapping) or not slots:
        return
    used = {str(slot) for slot in vector.get("used") or []}
    if used & set(slots):
        return
    quality["passed"] = False
    quality.setdefault("failures", []).append({
        "kind": FAILURE_KIND, "figure": requirement.get("figure"),
        "icons": [{"slot_id": slot, "description": slots[slot]} for slot in sorted(slots)]})


def icon_use_repair_hint(quality: Mapping) -> str | None:
    """The correction instruction naming the offered icons, or ``None`` without this failure."""
    failures = [item for item in quality.get("failures") or [] if isinstance(item, Mapping)]
    witness = next((item for item in failures if item.get("kind") == FAILURE_KIND), None)
    if witness is None:
        return None
    # The page's other failures stay named (with a few qids) so one repair can
    # resolve them together.
    others: dict[str, dict] = {}
    for item in failures:
        if item.get("kind") != FAILURE_KIND:
            entry = others.setdefault(str(item.get("kind")), {"count": 0, "qids": []})
            entry["count"] += 1
            if isinstance(item.get("qid"), str) and len(entry["qids"]) < _OTHER_QID_LIMIT:
                entry["qids"].append(item["qid"])
    return json.dumps({"kind": "svg_icon_use_repair", "instruction": REPAIR_INSTRUCTION,
                       "figure": witness.get("figure"), "offered_icons": witness.get("icons") or [],
                       "other_failures": others}, ensure_ascii=False, separators=(",", ":"))


__all__ = [
    "DIAGRAM_ARCHETYPES", "FAILURE_KIND", "PAYLOAD_KEY", "RECEIPT_KEY", "REQUIRED_ARCHETYPES", "REVISION",
    "SNAPSHOT_KEY", "STEP_ARCHETYPES", "apply_icon_use_quality", "icon_use_policy", "icon_use_prompt",
    "icon_use_repair_hint", "required_icon_use",
]
