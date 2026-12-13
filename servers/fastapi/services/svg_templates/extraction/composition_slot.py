"""Materialize an optional, server-owned data component in an authored SVG.

Only an exact, empty, direct-child placeholder may be expanded. Source-preserving
pages and native objects never participate. No provider-generated SVG is parsed
as data and no template source content is added to the model request.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import re
from xml.etree import ElementTree as ET

from utils.hashing import canonical_json_digest
from .composition import draw_component
from .composition_input import proposal
from .design_patterns import COMPOSITION_REVISION
from .design_variants import _contrast, _mix

_NS = "{http://www.w3.org/2000/svg}"
_PREFIX = "body-composition-"


@dataclass
class Component:
    marker: str
    box: list[int]
    layer: ET.Element
    pattern: str
    fields: tuple[str, ...]

    def brief(self):
        return {
            "xywh": self.box, "automatic_fields": self.fields,
            "use": "Reserve xywh. Put one empty <g id=\""+self.marker+"\"/> directly under svg. "
                   "The server draws the full "+self.pattern+" including its labels there. "
                   "Write only the other narrative outside. If incompatible, omit the marker and draw everything.",
        }

    def materialize(self, root):
        matches = [node for node in root.iter() if node.get("id", "").startswith(_PREFIX)]
        if not matches:
            return False
        marker = matches[0]
        if (len(matches) != 1 or marker not in list(root) or marker.tag not in {"g", _NS+"g"}
                or marker.attrib != {"id": self.marker} or len(marker) or (marker.text or "").strip()
                or root.get("transform")):
            raise ValueError("svg_template_component_marker_invalid")
        namespace = _NS if marker.tag.startswith(_NS) else ""
        for element in self.layer.iter():
            if namespace:
                element.tag = namespace + element.tag
            # The authoring contract owns element IDs and receipts, not the preview.
            for key in tuple(element.attrib):
                if key.startswith("data-") or key == "id":
                    del element.attrib[key]
        marker.extend(self.layer)
        return True


def _style(context, case):
    colors = []
    for source in (case.get("local_style") or {}, case.get("brand") or {}):
        for key in ("text_color", "fill", "stroke"):
            for c in source.get(key, ()):
                if isinstance(c, str) and re.fullmatch("#[0-9a-fA-F]{6}", c) and c not in colors:
                    colors.append(c)
    paper = (context.get("body_background") or {}).get("mean_color")
    if not isinstance(paper, str) or not re.fullmatch("#[a-fA-F0-9]{6}", paper):
        return None
    dark = [c for c in colors if _contrast(c, paper) >= 4.5]
    faces = [f for f in context.get("font_faces", ()) if f.get("family") and type(f.get("weight")) is int]
    if not dark or not faces:
        return None
    section = max(dark, key=lambda v: max(bytes.fromhex(v[1:])) - min(bytes.fromhex(v[1:])))
    ink = max(dark, key=lambda v: _contrast(v, paper))
    accent = next((c for c in colors if c != section and _contrast(c, paper) >= 2
                   and _contrast(c, section) >= 2), section)
    soft = _mix(paper, section, .07)
    if min(_contrast(soft, c) for c in (ink, section)) < 4.5:
        soft = paper
    palette = dict(paper=paper, section=section, soft=soft, ink=section, text=ink, accent=accent,
                   line=_mix(paper, section, .23), muted=section, highlight=accent)
    fonts = {}
    for name, weight in (("heading", 750), ("paragraph", 400)):
        face = min(faces, key=lambda f: abs(f["weight"] - weight))
        fonts[name] = {"font_family": face["family"], "font_weight": face["weight"]}
    return {"fonts": fonts, "colors": palette}


def _values(page):
    from .transfer import _leaves
    expected = {}
    for key in ("unit", "series", "notes", "columns", "rows", "items"):
        if key in page:
            expected.update(_leaves(page[key], key))
    for i in range(len(page.get("items", ()))):
        expected[f"ordinal.{i}"] = f"{i + 1:02d}"
    return expected


def prepare_component(content, intent, facts, snapshot):
    selection = snapshot.get("svg_template") or {}
    if selection.get("comparison_guidance") != COMPOSITION_REVISION or selection.get("mode") != "template-redesign":
        return None
    case = facts.get("template_design_case") or {}
    hint = (case.get("composition") or {}).get("pattern")
    context = facts.get("template_page")
    if not hint or not context:
        return None
    choice = proposal(content, intent, context.get("role"))
    if not choice or not choice.paintable or choice.name != hint:
        return None
    style = _style(context, case)
    if not style:
        return None
    edges = facts["template_body_edges"]
    x, y = edges["left"], edges["top"]
    w, h = edges["right"] - x, edges["bottom"] - y
    # Leave a separate narrative band above and below. Do not paint over exclusions.
    above, below = math.ceil(.15 * h), math.ceil(.11 * h)
    y += above
    h -= above + below
    if w <= 0 or h <= 0 or not 1 <= w / h <= 4:
        return None
    box = [x, y, w, h]
    for region in context.get("forbidden_regions", ()):
        if (region["x"] < x+w and region["x"]+region["width"] > x
                and region["y"] < y+h and region["y"]+region["height"] > y):
            return None
    frame = {"body_box": box, "bounds": {}, "bindings": {}}
    try:
        candidate, _ = draw_component(frame, style, f"0 0 {x+w} {y+h}", choice.page, hint)
        if candidate is None:
            return None
        expected = _values(choice.page)
        actual = {candidate.bindings[n.get("id")]: "".join(n.itertext())
                  for n in candidate.layer.iter("text")}
        if expected != actual or len(actual) != len(candidate.bindings):
            return None
        if choice.page["type"] == "table" and set(candidate.cells) != set(candidate.bindings):
            return None
        if any(n.get("data-font-substitutions") for n in candidate.layer.iter("text")):
            return None
    except ValueError:
        # Pilot projection may be ineligible. Preserve the full authoring route.
        return None
    digest = canonical_json_digest({"frame": context["frame_digest"], "box": box,
                                    "data": expected, "pattern": hint, "page": context["page_index"]})
    fields = tuple(dict.fromkeys(k.partition(".")[0] for k in expected if not k.startswith("ordinal.")))
    return Component(_PREFIX + digest[:16], box, candidate.layer, hint, fields)

