"""Page-local selection from a frozen brief and its own admitted template material."""
from __future__ import annotations

import json
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from statistics import median

from services.generation_core.drivers.svg.visual_intent import build_deck_visual_intents, source_content_evidence
from services.svg_templates.body_composition import content_kinds, page_style_exemplars
from services.svg_templates.selection_material import template_package
from utils.outline_utils import explicit_outline_title

from .selection import _headings, _mapping, _source_kinds, adaptive_role


_BODY_ROLES = {"content", "summary", "appendix"}
_MEDIA = {"table", "chart", "picture"}


def _source(content) -> tuple[Mapping, str]:
    if isinstance(content, str):
        if not content.lstrip().startswith(("{", "[")):
            return {}, source_content_evidence(content)["text"]
        try:
            content = json.loads(content)
        except (ValueError, RecursionError):
            return {}, ""
    source = _mapping(content)
    if "source_facts" in source:
        # Project only visible text and titles. JSON keys, IDs and geometry must
        # not make an image page look dense, even after prompt deduplication.
        evidence = source_content_evidence(json.dumps(source, ensure_ascii=False))
        if evidence["basis"] == "original_source_facts":
            return source, evidence["text"]
        values = (_mapping(_mapping(fact).get("data")).get("text") for fact in source.get("source_facts") or ())
        return source, "\n".join(value for value in values if isinstance(value, str))
    return source, "\n".join(source[k] for k in ("title", "text") if isinstance(source.get(k), str))


def _aspect(boxes, width, height):
    ratios = [box[width] / box[height] for box in boxes
              if all(type(box.get(key)) in (int, float) and box[key] > 0 for key in (width, height))]
    return median(ratios) if ratios else None


def _share(images, other):
    return images / max(1, images + other)


@dataclass(frozen=True)
class _Page:
    role: str
    density: str
    flow: str
    hierarchy: str
    groups: int
    characters: int
    blocks: int
    kinds: frozenset[str]
    image_share: float
    image_aspect: float | None

    def signals(self, fixed: bool) -> dict[str, set[str]]:
        kinds = self.kinds & {"table", "chart"}
        return {
            "role": {self.role}, "density": {self.density}, "flow": {self.flow},
            "frame": {"fixed" if fixed else "free"}, "hierarchy": {self.hierarchy},
            "kind": set(kinds), "image": {"image"} if self.image_share else set(),
            "image_share": {"dominant" if self.image_share >= .5 else "supporting" if self.image_share else "none"},
        }


def _role(page, intent, source, text, facts):
    role = adaptive_role(page.get("role") or "content")
    if role == "content":
        role = adaptive_role(intent.get("page_role") or role)
    if role == "content":
        role = adaptive_role(_mapping(page.get("template_page")).get("role") or role)
    if role != "content":
        return role
    titles = [_mapping(f.get("data")).get("text") for f in facts if f.get("semantic_role") == "title"]
    title = titles[0] if len(titles) == 1 else None
    if not facts:
        title = source.get("title") or explicit_outline_title(text)
    if isinstance(title, str):
        refined = adaptive_role(" ".join(title.split()).rstrip(".!"))
        if refined in {"cover", "contents", "section", "summary", "closing", "appendix"}:
            return refined
    return role


def _hierarchy(text, facts):
    if facts:
        roles = [f.get("semantic_role") for f in facts]
        groups = sum(role in {"section", "heading", "subtitle"} for role in roles)
        nested = "section" in roles and "heading" in roles
    else:
        levels = [level for _, level, _ in _headings(text.splitlines())]
        first = min(levels, default=1)
        groups = sum(level > first for level in levels)
        if not groups and len(levels) > 1:
            groups = len(levels)
        nested = len(set(levels)) > 2
    return ("nested" if nested else "grouped" if groups else "flat"), max(1, groups)


def _profile(page: dict, *, infer_patterns: bool = False) -> _Page:
    intent = _mapping(page.get("visual_intent"))
    source, text = _source(page.get("source_content"))
    facts = [f for f in source.get("source_facts") or () if isinstance(f, Mapping)]
    role = _role(page, intent, source, text, facts)
    hierarchy, groups = _hierarchy(text, facts)
    measured = build_deck_visual_intents([text])[0]
    density = _mapping(intent.get("density")).get("level") or measured["density"]["level"]
    flow = _mapping(intent.get("reading_flow")).get("intent") or measured["reading_flow"]["intent"]

    evidence = _source_kinds(source, intent)
    kinds = evidence & {"table", "chart"}
    if not facts:
        inferred, _ = content_kinds(text)
        kinds.update(inferred)
    elif infer_patterns:
        inferred, _ = content_kinds(text)
        kinds.update(set(inferred) - _MEDIA)
    if flow == "ordered_sequence":
        kinds.add("flow")
    if hierarchy == "nested":
        kinds.add("hierarchy")
    pictures = [_mapping(_mapping(f.get("data")).get("geometry")) for f in facts if f.get("kind") == "image"]
    offers = [item for item in _mapping(page.get("source_images")).values() if _mapping(item).get("kind") != "icon"]
    count = max(len(pictures), len(offers), int("image" in evidence))
    if count:
        kinds.add("picture")
    if kinds - {"list"}:
        kinds.discard("list")
    other = (sum(f.get("kind") in {"text", "table", "chart"} for f in facts)
             if facts else measured["density"]["source_line_count"])
    return _Page(role, density, flow, hierarchy, groups, measured["density"]["character_count"], other + count,
                 frozenset(kinds or {"list"}), _share(count, other), _aspect(pictures, "cx", "cy"))


def _distance(a, b):
    return abs(a - b) / max(a, b, 1)


def _measure(example: dict) -> dict:
    items = example["items"]
    kinds = set(example["kinds"])
    pictures = [item for item in items if item["kind"] == "picture"]
    aspect = _aspect(pictures, "w", "h")
    amount = sum((item.get("text") or {}).get("chars", 0) for item in items)
    share = _share(len(pictures), example["text_items"] + len(kinds & {"table", "chart"}))
    return {"aspect": aspect, "amount": amount, "share": share}


def skill_examples(package: dict) -> list[dict]:
    """Freeze matching metrics and style vocabulary only, never slide copy or coordinates."""
    from services.svg_templates.registration_analysis import _page_role

    roles = {f["source_page"]: adaptive_role(_page_role(f)[0]) for f in package.get("frames") or ()}
    result = []
    for item in (package.get("body_composition") or {}).get("exemplars") or ():
        styles = page_style_exemplars({"exemplars": [item]}, "", content_typography=True)
        if styles:
            result.append({"role": roles.get(item["source_page"], "content"), "kinds": item["kinds"],
                           "sections": item["sections"], "metrics": _measure(item), "styles": styles})
    return result


def _fit(page: _Page, example: dict, role: str) -> tuple:
    kinds = set(example["kinds"])
    metrics = example["metrics"] if "metrics" in example else _measure(example)
    aspect, amount, share = metrics["aspect"], metrics["amount"], metrics["share"]
    # Native media compatibility precedes softer hierarchy and reading-load cues.
    # Compare relative distances so long documents do not overwhelm all other cues.
    return (len((kinds ^ page.kinds) & _MEDIA),
            role != page.role,
            len(kinds ^ page.kinds) / len(kinds | page.kinds)
            + _distance(example["sections"], page.groups) + _distance(amount, page.characters)
            + abs(share - page.image_share)
            + (_distance(aspect, page.image_aspect) if aspect and page.image_aspect else 0),
            example["source_page"] if "source_page" in example else tuple(example["styles"]))


def _frame_pattern(frame: dict, role: str) -> dict:
    # Coarse visual balance only. Never project SVG, template copy, coordinates,
    # frame IDs, artifact refs or original body placements into the guidance.
    box, canvas = frame["body_region"], frame["source_canvas"]["logicalSize"]
    margins = {"top": box["y"] / canvas["height"], "left": box["x"] / canvas["width"],
               "bottom": 1 - (box["y"] + box["height"]) / canvas["height"],
               "right": 1 - (box["x"] + box["width"]) / canvas["width"]}
    largest = round(max(margins.values()), 3)
    return {"role": role, "outer_emphasis": [side for side, value in margins.items()
                                             if largest > 0 and round(value, 3) == largest]}


def _match(page: _Page, examples, roles: dict):
    def role(item):
        return item["role"] if "metrics" in item else roles.get(item["source_page"], "content")

    body_role = "content" if page.role in {"data", "timeline", "architecture"} else page.role
    eligible = {body_role}
    if body_role in _BODY_ROLES:
        eligible.add("content")
    choices = [item for item in examples if role(item) in eligible
               and set(item["kinds"]) & page.kinds and not (set(item["kinds"]) & _MEDIA) - page.kinds]
    return min(choices, key=lambda item: _fit(page, item, role(item)), default=None), body_role, eligible


def _references(package: dict, context: Mapping, page: _Page, floor: float) -> dict:
    from services.svg_templates.registration_analysis import _page_role

    frames = package.get("frames") or ()
    examples = (package.get("body_composition") or {}).get("exemplars") or ()
    roles = {frame["source_page"]: adaptive_role(_page_role(frame)[0]) for frame in frames}
    best, body_role, eligible = _match(page, examples, roles)
    if context:
        frame = next((f for f in frames if f["frame_id"] == context["frame_id"]), None)
        if frame is None:
            raise ValueError("svg_design_skill_frame_unbound")
    else:
        # Free mode uses a visual reference only. Never change the server's
        # frame map, chapter bindings, template_page or source obligations.
        bodies = {entry["source_page"]: Counter(entry["body_kinds"]) for entry in package.get("body_evidence", ())}

        def frame_fit(candidate):
            source = candidate["source_page"]
            objects = bodies.get(source)
            load = (_distance(objects.total(), page.blocks) + abs(objects["pic"] / objects.total() - page.image_share)
                    if objects else float("inf"))
            return (roles[source] != body_role, best is None or source != best["source_page"], load, source)

        frame = min((f for f in frames if roles[f["source_page"]] in eligible), key=frame_fit, default=None)
    result = {"frame_pattern": _frame_pattern(frame, roles[frame["source_page"]])} if frame else {}
    if best:
        result["body_patterns"] = sorted(page.kinds.intersection(best["kinds"]))
        result["visual_reference"] = page_style_exemplars({"exemplars": [best]}, "", floor=floor)
    return result


def page_guidance(snapshot: dict, page: dict, *, floor: float) -> tuple[dict, dict]:
    profile = _profile(page, infer_patterns=bool(snapshot.get("skill_examples")))
    context = _mapping(page.get("template_page"))
    signals = profile.signals(bool(context))
    guidance = {key: next(iter(signals[key])) for key in ("role", "frame", "flow", "hierarchy", "density", "image_share")}
    guidance["content_forms"] = sorted(profile.kinds)
    selection = snapshot.get("svg_template")
    if selection and selection.get("mode") in {"free-design", "template-redesign"}:
        if (selection["mode"] == "template-redesign") != bool(context):
            raise ValueError("svg_design_skill_frame_unbound")
        guidance.update(_references(template_package(selection), context, profile, floor))
    elif not selection and snapshot.get("skill_examples"):
        best, _, _ = _match(profile, snapshot["skill_examples"], {})
        if best:
            guidance["body_patterns"] = sorted(profile.kinds.intersection(best["kinds"]))
            guidance["visual_reference"] = best["styles"]
    return signals, guidance
