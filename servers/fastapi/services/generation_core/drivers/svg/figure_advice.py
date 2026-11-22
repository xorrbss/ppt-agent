"""The deck's figure plan, passed to the page author as advice (plan item S1).

``docs/svg-mode-improvement-plan-20261105.md`` S1. The deck's infographic plan
(``assets/infographic_plan.py``, one LLM call before any page is authored)
decides which figure each page's content has the shape of, the one point that
figure makes and the item it singles out. Before this module that decision
reached only the asset offer (icons and pictures); the page author composed
every page without it, and free-generation decks came back as thirty pages of
one two-column text pattern with no figures.

A deck admitted with ``SVG_AUTHOR_FIGURE_ADVICE`` on freezes this revision in
its style snapshot (``SNAPSHOT_KEY``). Only such a deck's asset offer records
each figure page's advice (``RECEIPT_KEY``) in the offer receipt, which is
sealed in page 0's checkpoint, so a resumed page and every repair or rewrite
attempt of a page read the same advice as its first attempt. The page's author
request carries one short advisory block in its per-page part, after the
page's own facts; the deck's cached system block never changes.

The block is a suggestion to a free composer, not a layout: it names a figure
type and what that figure means, the takeaway and the emphasised item, and
nothing else (no coordinates, sizes, slots or node list). The author is told to
compose freely when the content does not fit the suggestion. Every deck
without the pin, every page without a planned figure, and a scene page (its
picture is already an offered slot) send byte-identical requests.
"""
from __future__ import annotations

import json
from collections.abc import Mapping

SNAPSHOT_KEY = "author_figure_advice"
REVISION = "svg-author-figure-advice/v1"

#: Offer receipt key: ``{page index as a string: advice}`` of each figure page.
RECEIPT_KEY = "figureAdvice"
#: Author receipt key and the prompt block's top-level key.
PROMPT_KEY = "figure_advice"

#: What each planned figure means, in the plan's own vocabulary
#: (``utils/llm_calls/author_infographic_plan._ARCHETYPE_GUIDE``). Copied rather
#: than read from the plan prompt: these are the author prompt bytes of decks
#: pinned to ``REVISION`` and must not move when the plan prompt is reworded.
FIGURE_MEANINGS = {
    "process": "ordered steps that happen one after another",
    "cycle": "steps that loop back to the first",
    "hierarchy": "a tree of what reports to, or contains, what",
    "layers": "stacked tiers, such as a system's levels or a maturity ladder",
    "comparison": "two or more options set side by side on the same criteria",
    "before_after": "the same measures at two moments, current and future",
    "timeline": "dated events or periods in sequence",
    "roadmap": "phases with durations, in parallel or in series",
    "funnel": "a set that narrows stage by stage to a selection",
    "pyramid": "a base that supports narrower levels above it",
    "matrix": "items placed on two axes",
    "kpi": "a few headline numbers with their units",
    "gauge": "one number against a target, range or share",
    "icon_list": "parallel items of equal weight",
    "checklist": "criteria or requirements that are met or not",
    "hub_spoke": "one central thing and the things that connect to it",
    "venn": "sets that overlap, and what sits in the overlap",
    "swimlane": "parallel tracks with steps in each",
    "branch": "a decision that splits into alternatives",
}

ADVISORY_RULE = (
    "Advice, not a layout. The deck's figure plan read this page's content as having the shape of "
    "suggested_figure. When the content really has that shape, build the page body around that figure "
    "in your own composition, so that it shows the takeaway and singles out the emphasis item; when "
    "the content does not fit it, choose another composition freely. This advice never adds, removes "
    "or rewords content and never requires new text; every other instruction takes precedence over it."
)

_TEXT_LIMIT = 80
_INVALID = "svg_figure_advice_invalid"


def figure_advice_policy(snapshot: object) -> bool:
    """Whether a deck was admitted with figure advice (frozen at admission)."""
    return isinstance(snapshot, Mapping) and snapshot.get(SNAPSHOT_KEY) == REVISION


def plan_figure_advice(plan) -> dict:
    """``{page index as a string: advice}`` for each page the plan draws as a figure.

    ``plan`` is the deck's final ``AuthoredInfographicPlan`` (after any scene
    demotion). A quiet page and a scene page get no entry.
    """
    advice: dict = {}
    for slide in plan.slides:
        if slide.archetype not in FIGURE_MEANINGS or not slide.nodes:
            continue
        entry: dict = {"figure": slide.archetype}
        if slide.takeaway:
            entry["takeaway"] = slide.takeaway
        if slide.emphasis is not None and 0 <= slide.emphasis < len(slide.nodes):
            entry["emphasis"] = slide.nodes[slide.emphasis].label
        advice[str(slide.index)] = entry
    return advice


def _valid(entry: object) -> bool:
    if not isinstance(entry, Mapping) or entry.get("figure") not in FIGURE_MEANINGS:
        return False
    if set(entry) - {"figure", "takeaway", "emphasis"}:
        return False
    return all(isinstance(entry[key], str) and 0 < len(entry[key]) <= _TEXT_LIMIT
               for key in ("takeaway", "emphasis") if key in entry)


def page_figure_advice(snapshot: object, offer: object, index: int) -> dict | None:
    """The page's advice, or ``None`` without the pin, an offer, or a planned figure.

    ``offer`` is the driver's per-page projection (``asset_slots.SvgAssetOffer``),
    whose receipt is the sealed offer receipt. An entry that does not have the
    recorded shape is ignored rather than sent.
    """
    if not figure_advice_policy(snapshot) or offer is None:
        return None
    recorded = getattr(offer, "receipt", {}).get(RECEIPT_KEY)
    entry = recorded.get(str(index)) if isinstance(recorded, Mapping) else None
    if not _valid(entry):
        return None
    return {key: entry[key] for key in ("figure", "takeaway", "emphasis") if key in entry}


def figure_advice_prompt(advice: Mapping) -> str:
    """The per-page advisory block appended to the author request."""
    if not _valid(advice):
        raise ValueError(_INVALID)
    block: dict = {"suggested_figure": advice["figure"], "figure_meaning": FIGURE_MEANINGS[advice["figure"]]}
    if "takeaway" in advice:
        block["takeaway"] = advice["takeaway"]
    if "emphasis" in advice:
        block["emphasis"] = advice["emphasis"]
    block["advice"] = ADVISORY_RULE
    return "\n\n" + json.dumps({PROMPT_KEY: block}, ensure_ascii=False)


__all__ = [
    "ADVISORY_RULE", "FIGURE_MEANINGS", "PROMPT_KEY", "RECEIPT_KEY", "REVISION", "SNAPSHOT_KEY",
    "figure_advice_policy", "figure_advice_prompt", "page_figure_advice", "plan_figure_advice",
]
