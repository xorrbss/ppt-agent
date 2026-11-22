"""One repair hint that names every failing defect class of a page (``SVG_REPAIR_HINT_V2``).

The v1 hint is an if/elif chain that picks a single defect class, so a page failing two checks
is told about one, repaired, and may fail on the other. It is also cut with string slicing at
3,000 characters, which can hand the author broken JSON, and one branch tells the author to
fail with a code an SVG-only output cannot express.

V2 lists each failing class as one entry of a single JSON object, most severe first, each entry
carrying its own evidence. A total budget is kept by dropping evidence entries and then whole
low-severity entries, never by cutting serialized text, and the object says how many it left
out. The policy is pinned in the deck snapshot at admission: a deck admitted without the pin
keeps the v1 hint bytes.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass

SNAPSHOT_KEY = "repair_hint_v2"
REVISION = "svg-repair-hint/v2"
DEFAULT_BUDGET = 3000

# Severity order, lowest number first: content or evidence lost, then structural placement,
# then drawn objects, then typography and readability, then wording.
PRIORITY_SOURCE_PAINT = 10
PRIORITY_SOURCE_CLASSIFICATION = 20
PRIORITY_TIMELINE = 30
PRIORITY_TEMPLATE_REGION = 40
PRIORITY_COMMON_HEADER = 50
PRIORITY_TABLE_DROP = 55
PRIORITY_NATIVE_CHART = 60
PRIORITY_UNDECLARED_CHART = 70
PRIORITY_TABLE_PITCH = 80
PRIORITY_TEXT_LAYOUT = 90
PRIORITY_ICON_USE = 100
PRIORITY_READABILITY = 110
PRIORITY_TEXT_OVERLAP = 120
PRIORITY_WRITING = 140
PRIORITY_FALLBACK = 200

LEAD_INSTRUCTION = (
    "This page failed more than one check. Repair every listed defect in one pass, most severe first;"
    " each entry carries its own evidence and instruction. Preserve every word, number, unit and"
    " relation; never delete, hide, clip or shrink text to make it fit."
)

READABILITY_INSTRUCTION = (
    "Repair only the smallest failing region, preserving every word, number, unit, relation and page"
    " count. Enlarge space or reflow related objects together. Never shrink fonts, hide or delete"
    " content. If local repair cannot fit, freely recompose this same page on the exact canvas,"
    " keeping all of its content."
)


def repair_hint_v2_policy(snapshot: object) -> bool:
    return isinstance(snapshot, Mapping) and snapshot.get(SNAPSHOT_KEY) == REVISION


@dataclass(frozen=True)
class Defect:
    priority: int
    name: str
    hint: str | None


def _entry(defect: Defect) -> dict:
    try:
        parsed = json.loads(defect.hint)
    except (TypeError, ValueError):
        parsed = None
    if isinstance(parsed, dict):
        return parsed
    return {"kind": defect.name, "text": str(defect.hint)}


def _dump(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _trim_one(entry: dict) -> int:
    """Drop the last element of this entry's longest evidence list; 0 when none has two."""
    longest = None
    for key in sorted(entry):
        value = entry[key]
        if isinstance(value, list) and len(value) > 1 and (longest is None or len(value) > len(entry[longest])):
            longest = key
    if longest is None:
        return 0
    entry[longest] = entry[longest][:-1]
    return 1


def compose_repair_hint(defects: list[Defect], *, budget: int = DEFAULT_BUDGET) -> str | None:
    """The single hint for ``defects`` (those with a hint), or ``None`` when there are none."""
    ordered = sorted((item for item in defects if item.hint), key=lambda item: (item.priority, item.name))
    entries = [_entry(item) for item in ordered]
    if not entries:
        return None
    omitted_defects = omitted_evidence = 0

    def render() -> str:
        body: dict = {"kind": "svg_repair_v2", "instruction": LEAD_INSTRUCTION, "defects": entries}
        if omitted_defects or omitted_evidence:
            body["omitted"] = {"defects": omitted_defects, "evidence_entries": omitted_evidence}
        return _dump(body)

    text = render()
    while len(text) > budget:
        # Lowest severity first: thin its evidence, then drop it; the most severe entry stays.
        trimmed = _trim_one(entries[-1])
        if trimmed:
            omitted_evidence += trimmed
        elif len(entries) > 1:
            entries.pop()
            omitted_defects += 1
        else:
            break
        text = render()
    return text


def timeline_hint(witnesses: list) -> str:
    return _dump({"kind": "timeline_caption_bar_ink_overlap",
        "instruction": "Preserve every source date, duration and dependency. Wrap the task caption in its explanation area and adjust the explanation and bars together until all caption glyphs are clear of the bars. Do not hide, clip or shrink required text.",
        "witnesses": witnesses})


def readability_hint(quality: Mapping, policy: Mapping, local_repair: object) -> str:
    return _dump({"kind": "svg_readability_repair", "failures": quality.get("failures", []),
        "physical_page": {key: policy[key] for key in ("purpose", "width_emu", "height_emu", "minimum_font_pt")},
        **({"quality_target_font_pt": policy["quality_target_font_pt"]}
           if "quality_target_font_pt" in policy else {}),
        "local_repair": local_repair, "instruction": READABILITY_INSTRUCTION})


def fallback_hint(quality: Mapping) -> str:
    return _dump({"kind": "svg_quality_failures", "failures": quality.get("failures", []),
        "body_font_floor_px": quality.get("body_font_floor_px"),
        "instruction": "Repair each listed failure; each names the measured element id it concerns."})
