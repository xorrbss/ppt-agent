"""Shared v6 composition selection and verified, isolated body painting."""
from __future__ import annotations

from xml.etree import ElementTree as ET

from . import composition_charts, composition_diagrams, composition_tables
from .pattern_review import _data_geometry
from .transfer_layout import Painter

POLICY = "svg-transfer-review/v6"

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


def draw_component(frame, style, view_box, page, name):
    """Draw only on a disposable layer. Never mask invalid input as a fit issue."""
    root = ET.Element("svg", {"viewBox": view_box})
    candidate = Painter(frame, root, style)
    candidate.cells = {}
    try:
        count = _RENDERERS[page["type"]].draw(candidate, page, name)
    except ValueError as exc:
        if str(exc) not in {"v6_layout_ineligible", "svg_transfer_outside_body"}:
            raise
        return None, "layout_ineligible"
    if not count:
        return None, "missing_marks"
    if any(node.get("data-fit") != "ok" for node in candidate.layer.iter("text")):
        return None, "text_overflow"
    issue = _data_geometry(candidate, columns=False)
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

