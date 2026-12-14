"""Shared v6 composition selection and verified, isolated body painting."""
from __future__ import annotations

from fractions import Fraction
import re
from xml.etree import ElementTree as ET

from . import composition_charts, composition_diagrams, composition_tables
from .pattern_review import _data_geometry
from .transfer_layout import Painter

POLICY = "svg-transfer-review/v6"
INTEGRATED_POLICY = "svg-transfer-review/v7"

_RENDERERS = {
    "chart": composition_charts,
    "table": composition_tables,
    "architecture": composition_diagrams,
    "timeline": composition_diagrams,
}

# Identical terms are used for the model's brief and the deterministic painter.
ADVICE = {
    "period_line": "Use the full width for the ordered trend. Label observations directly, emphasize turning points and put notes below.",
    "ranked_bars": "Use horizontal bars with aligned category labels and direct values. Retain the supplied order.",
    "paired_dumbbell": "Keep each pair on one row on a common scale. Label both endpoints and preserve the direction of change.",
    "signed_focus": "Anchor gains and losses to a visible zero line. Keep the sign on each value and put notes below.",
    "composition_table": "Keep every category and amount in its row. Compare components with proportional bars beside the totals.",
    "density_table": "Allocate columns by content, right-align numeric values and emphasize only the measure supported by the message.",
    "dependency_graph": "Layer the directed graph by dependencies. Route every specified link and preserve independent branches.",
    "milestone_strip": "Place ordered milestones on an ordinal rail with times, actions and owners aligned. Do not imply proportional time.",
}


def propose(page):
    renderer = _RENDERERS.get(page.get("type"))
    if renderer is None or page.get("visual", "auto") != "auto":
        return None
    return renderer.propose(page)


def _shares(page, name):
    """Only an exact source total in the same units warrants a share label."""
    if name == "composition_table":
        from .semantic_tables import _plan
        if len(page["columns"]) > 6 or any(re.search(
                r"비중|구성비|점유율|share|percent|[%％]", s, re.I) for s in page["columns"]):
            return {}
        kind, _, parts = _plan(page)
        if kind != "composition_bar" or any(v < 0 for v in parts):
            return {}
        total = parts[-1]
        korean = any(re.search("[가-힣]", s) for s in page["columns"])
    elif name == "ranked_bars":
        unit = page.get("unit", "")
        if not unit or re.search(r"%|％|/|당|률|율|평균|average|rate", unit, re.I):
            return {}
        parts = [Fraction(str(row["value"])) for row in page["series"]]
        total = sum(parts)
        # A ranking can be a subset. Never assume the sum is a population.
        text = " ".join(n["body"] for n in page.get("notes", ()))
        amount = (r"(?<![0-9.,+-])(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?\s*"
                  + re.escape(unit) + r"(?![A-Za-z0-9%％])")
        # A named subtotal and the full denominator may share a sentence.
        # Prefer an explicit population over a generic sum, never conflicting totals.
        for scope in (r"전체|연간|총|grand total\b|annual\b", r"합계|total\b"):
            claims = re.findall(r"(?:" + scope + r")[^\d.\n]{0,20}" + amount, text, re.I)
            if claims:
                break
        if not claims or {Fraction(x.replace(",", "") + y) for x, y in claims} != {total}:
            return {}
        korean = bool(re.search("[가-힣]", text))
    else:
        return {}
    if total <= 0 or any(v < 0 or v > total for v in parts):
        return {}
    values = {"derived.share.heading": "구성비" if korean else "Share"}
    for i, part in enumerate(parts):
        tenths = round(1000 * part / total)
        if (part > 0 and tenths == 0) or (part < total and tenths == 1000):
            return {}
        values[f"derived.share.{i}"] = f"{tenths / 10:g}%"
    return values


def draw_component(frame, style, view_box, page, name):
    """Draw only on a disposable layer. Never mask invalid input as a fit issue."""
    root = ET.Element("svg", {"viewBox": view_box})
    candidate = Painter(frame, root, style)
    candidate.cells = {}
    candidate.derived = {}
    try:
        if "focus_surface" in candidate.colors:
            candidate.derived = _shares(page, name)
        count = _RENDERERS[page["type"]].draw(candidate, page, name)
    except ValueError as exc:
        if str(exc) not in {"v6_layout_ineligible", "svg_transfer_outside_body"}:
            raise
        return None, "layout_ineligible"
    if set(candidate.derived) != {k for k in candidate.bindings.values() if k.startswith("derived.")}:
        raise ValueError("svg_template_component_binding_invalid")
    if not count:
        return None, "missing_marks"
    if any(node.get("data-fit") != "ok" for node in candidate.layer.iter("text")):
        return None, "text_overflow"
    issue = _data_geometry(candidate, columns=False)
    if not issue and "data_ink" in candidate.colors:
        from .composition_quality import review_component
        issue = review_component(candidate, page)
    if issue:
        return None, issue
    return candidate, None


def try_body(base, frame, style, page):
    name = propose(page)
    if not name:
        return None, None
    candidate, reason = draw_component(frame, style, base.root.get("viewBox"), page, name)
    if reason:
        return None, {"pattern": name, "reason": reason}
    base.root.remove(base.layer)
    base.root.append(candidate.layer)
    candidate.root = base.root
    return candidate, {"selected": name, "reason": "selected",
                       "attempts": [{"pattern": name, "reason": "eligible"}]}
