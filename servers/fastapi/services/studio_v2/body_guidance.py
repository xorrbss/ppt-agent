"""Resolve type hierarchy from approved observations, never from example copy."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from math import isfinite


def _positive(value):
    return type(value) in (int, float) and isfinite(value) and value > 0


@dataclass(frozen=True)
class BodyGuide:
    frame_id: str
    scale: float | None = None
    heading_gap: float | None = None
    regular_body: bool = False

    @classmethod
    def from_case(cls, frame_id, case):
        profile = case.get("layout_profile", {})
        style = case.get("local_style", {})
        scale = profile.get("heading_body_scale")
        if not _positive(scale):
            sizes = [s for s in style.get("font_size", ()) if _positive(s)]
            scale = max(sizes) / min(sizes) if len(set(sizes)) > 1 else None
        gap = profile.get("heading_body_gap_y")
        weight = profile.get("body", {}).get("font_weight")
        if weight is None and style.get("font_weight"):
            weight = style["font_weight"][0]
        return cls(frame_id, min(1.5, scale) if _positive(scale) and scale > 1 else None,
                   gap if _positive(gap) and gap < 1 else None,
                   _positive(weight) and weight < 600)


def approved_guides(frames, rules, package, style_projection):
    """Re-use the V1 registration projection only if no extraction was recorded.

    A reviewed outline without a text exemplar is not typography evidence.
    Failed replay and ambiguous frame associations never grant placement rights.
    """
    if rules["status"] == "analysis_missing":
        from services.svg_templates.extraction.admission import SCHEMA
        from services.svg_templates.extraction.design_cases import registered_design

        design = registered_design(package, style_projection, SCHEMA)
        examples = {case["source_page"]: case for case in design["cases"]
                    if case["registration"]["basis"] == "exemplar" and "text" in case["families"]}
        observed = {f["frame_id"]: examples[f["source_page"]] for f in frames
                    if f["source_page"] in examples}
    else:
        observed = {c["frame_id"]: c["guidance"] for c in rules["cases"] if c["eligible_for_guidance"]}
    return tuple(BodyGuide.from_case(f["frame_id"], observed.get(f["frame_id"], {}))
                 for f in frames if f["role"] == "body" and not f["unavailable_reason"])


def source_size(page):
    """Find the typical body size, excluding the title, lead and furniture."""
    skip = {s["id"] for s in page.heading}
    if page.lead:
        skip.add(page.lead["id"])
    sizes = Counter(round(s["font_px"], 1) for s in page.elements
                    if s["kind"] == "text" and s["id"] not in skip and s.get("role") != "footer"
                    and _positive(s.get("font_px")) and s.get("text", "").strip())
    return min(sizes, key=lambda size: (-sizes[size], size)) if sizes else None
