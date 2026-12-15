"""Materialize an optional, server-owned data component in an authored SVG.

Only an exact, empty, direct-child placeholder may be expanded. Source-preserving
pages never participate. V8 may bind a verified data subgroup. No provider-generated SVG is parsed
as data and no template source content is added to the model request.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import math
import re
from typing import TYPE_CHECKING
from xml.etree import ElementTree as ET

from models.canvas_defaults import DEFAULT_CANVAS_SIZE_PX
from services.document_canvas_generation import generation_font_floor, svg_quality_font_floor
from utils.hashing import canonical_json_digest
from utils.svg_validation import SVG_NS, validate_svg
from .composition import draw_component
from .composition_input import Proposal, proposal
from .design_patterns import ADAPTIVE_REVISION, COMPONENT_REVISIONS, INTEGRATED_REVISIONS
from .composition_palette import role_colors
from .design_variants import _contrast, _mix

if TYPE_CHECKING:
    from .composition_native import NativePlan

_NS = "{" + SVG_NS + "}"
_PREFIX = "body-composition-"
_INVALID = "svg_template_component_marker_invalid"


def _overlaps(box, region):
    x, y, w, h = box
    return (region["x"] < x+w and region["x"]+region["width"] > x
            and region["y"] < y+h and region["y"]+region["height"] > y)


def _check_clear(root, box):
    """Reserve full-width bands for text on a validated scratch tree.

    The slot spans the body width. Baseline envelopes are conservative estimates,
    not browser ink measurements. Reject ambiguous continuation positions.
    """
    from services.svg_common_header_v2_geometry import paint_boxes

    text_boxes = {}
    for index, node in enumerate(root.iter()):
        # paint_boxes indexes by id, including for ordinarily anonymous shapes.
        node.set("id", str(index))
        if node.tag != _NS + "text":
            continue
        bands = text_boxes[str(index)] = []
        for span in node.iter():
            if span is not node and ("transform" in span.attrib or "y" not in span.attrib
                                     or len(span) or span.get("stroke", "none") != "none"):
                raise ValueError(_INVALID)
            size = float(span.get("font-size", node.get("font-size")))
            bands.append({"x": 0, "width": 1, "y": float(span.get("y")) - 1.2 * size,
                          "height": 1.7 * size})
    for key, boxes in paint_boxes(root, text_boxes).items():
        for region in boxes:
            if key in text_boxes:
                region.update(x=box[0], width=box[2])
            if _overlaps(box, region):
                raise ValueError("svg_template_component_paint_conflict")


@dataclass
class Component:
    marker: str
    box: list[int]
    layer: ET.Element
    pattern: str
    fields: tuple[str, ...]
    canvas: tuple[int, int]
    layout: dict | None = None
    native: NativePlan | None = None

    def brief(self):
        if self.layout is not None or "takeaway" in self.fields:
            return {
                "xywh": self.box.copy(), "automatic_fields": self.fields,
                "use": "The frame and this component already render all fields. Return the canvas "
                       'with just one empty <g id="' + self.marker + '"/> directly under svg. '
                       "If incompatible, omit the marker and draw the complete body.",
            }
        return {
            "xywh": self.box.copy(), "automatic_fields": self.fields,
            "use": "Reserve xywh. Put one empty <g id=\""+self.marker+"\"/> directly under svg. "
                   "The server draws the full "+self.pattern+" including its labels there. "
                   "Keep all other paint outside xywh, including backgrounds. Give every tspan x and y. "
                   "Write only the other narrative outside. If incompatible, omit the marker and draw everything.",
        }

    def materialize(self, root):
        if not ET.iselement(root):
            raise ValueError(_INVALID)
        matches = []
        for node in root.iter():
            for key, value in node.items():
                if not isinstance(key, str) or not isinstance(value, str):
                    raise ValueError(_INVALID)
                name = key.rsplit("}", 1)[-1].lower()
                if name == "id" and value.strip().lower().startswith(_PREFIX):
                    matches.append(node)
                elif name == "href" and value.strip().lower().startswith("#" + _PREFIX):
                    raise ValueError(_INVALID)
        if not matches:
            return False
        marker = matches[0]
        if (len(matches) != 1 or marker not in root or marker.tag != _NS + "g"
                or marker.attrib != {"id": self.marker} or len(marker) or (marker.text or "").strip(" \t\r\n")
                or not len(self.layer) or root.tag != _NS + "svg" or set(root.attrib) - {"id", "width", "height", "viewBox", "fill"}
                or any(not isinstance(n.tag, str) or not n.tag.startswith(_NS)
                       or ("id" in n.attrib and not n.get("id").startswith("body-")) for n in root.iter())):
            raise ValueError(_INVALID)
        # Validate the actual merged SVG before changing either input.
        scratch = deepcopy(root)
        placeholder = scratch[list(root).index(marker)]
        placeholder.extend(self.layer)
        try:
            validate_svg(ET.tostring(scratch, encoding="unicode"), width=self.canvas[0], height=self.canvas[1],
                         allow_system_page_number=False)
        except (ValueError, TypeError, RecursionError) as exc:
            raise ValueError(_INVALID) from exc
        placeholder[:] = []
        # The clearance probe replaces IDs. Keep the original IDs for collision checks.
        _check_clear(deepcopy(scratch) if self.native is not None else scratch, self.box)
        if self.native is not None:
            from .composition_native import attach_native
            if attach_native(self.native, scratch, placeholder, marker, self.canvas):
                return True
        marker.extend(deepcopy(list(self.layer)))
        return True


def _style(context, case):
    from .font_metrics import resolve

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
    faces = [f for f in context.get("font_faces", ())
             if isinstance(f.get("family"), str) and re.fullmatch(r"[\w '-]{1,120}", f["family"])
             and f["family"].strip() == f["family"]
             and type(f.get("weight")) is int and f["weight"] in range(100, 1000, 100)]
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
        metrics = resolve(face["family"], face["weight"])
        if (metrics is None or metrics.face.italic
                or not metrics.face.variable and metrics.face.weight != face["weight"]):
            return None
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


def _project(candidate, expected, style, floor):
    """Translate the preview painter's text into the authoring SVG dialect."""
    allowed = {(f["font_family"], f["font_weight"]) for f in style["fonts"].values()}
    seen = {}
    for text in candidate.layer.iter("text"):
        slot = text.get("id")
        key = candidate.bindings.get(slot)
        if (key not in expected or key in seen or text.get("data-fit") != "ok"
                or text.get("data-font-substitutions") or not len(text)):
            raise ValueError("svg_template_component_binding_invalid")
        seen[key] = "".join(text.itertext())
        for span in text:
            # typeset emits an optional local alias followed by the requested face.
            family = span.get("font-family", "").rsplit(", ", 1)[-1].removeprefix("'").removesuffix("'")
            weight = int(span.get("font-weight"))
            size = float(span.get("font-size"))
            if (span.tag != "tspan" or len(span) or span.get("font-style") != "normal"
                    or (family, weight) not in allowed or not math.isfinite(size) or size < floor):
                raise ValueError("svg_template_component_font_invalid")
            span.set("font-family", family)
            # The generation contract uses natural advances at explicit run origins.
            for attr in ("font-style", "textLength", "lengthAdjust"):
                span.attrib.pop(attr, None)
        text.attrib.pop("text-rendering", None)
        for attr in ("x", "y", "font-family", "font-size", "font-weight", "fill"):
            text.set(attr, text[0].attrib[attr])
    if not expected or seen != expected or len(seen) != len(candidate.bindings):
        raise ValueError("svg_template_component_binding_invalid")
    for element in candidate.layer.iter():
        element.tag = _NS + element.tag
        for key in tuple(element.attrib):
            if key.startswith("data-") or key == "id":
                del element.attrib[key]


def _component_box(context, edges, canvas, *, whole=False):
    if any(type(edges[k]) is not int for k in ("left", "top", "right", "bottom")):
        return None
    x, y = edges["left"], edges["top"]
    right, bottom = edges["right"], edges["bottom"]
    if not (0 <= x < right <= canvas[0] and 0 <= y < bottom <= canvas[1]):
        return None
    if "body_region" in context:
        from services.svg_templates.generation import template_body_edges
        if edges != template_body_edges(context):
            return None
    w, h = right - x, bottom - y
    if not whole:
        # Frozen revisions and partial authoring reserve both narrative bands.
        above, below = math.ceil(.15 * h), math.ceil(.11 * h)
        y += above
        h -= above + below
    if h <= 0 or (not whole and not 1 <= w / h <= 4):
        return None
    box = [x, y, w, h]
    for region in context.get("forbidden_regions", ()):
        if (not all(type(region[k]) in (int, float) and math.isfinite(region[k])
                    for k in ("x", "y", "width", "height"))
                or min(region["width"], region["height"]) <= 0 or _overlaps(box, region)):
            return None
    return box


def _adaptive_body(context, case, area, frame, style, view_box, choice, floor):
    from .composition_layout import add_bands, layouts

    for plan in layouts(context, area, case, choice.page, style, floor):
        painter, reason = draw_component({**frame, "body_box": list(plan.body)}, style,
                                         view_box, choice.page, choice.name)
        if painter is None:
            if reason == "missing_marks":
                return None
            continue
        labels = add_bands(painter, area, plan, choice.page)
        if any(t.get("data-fit") != "ok" or any(float(s.get("font-size")) < floor for s in t)
               for t in painter.layer.iter("text")):
            continue
        decision = {
            "body_box": list(plan.body), "basis": plan.basis,
            "bands": [{"role": b.key, "box": list(b.box)} for b in plan.bands],
            "frame_fields": sorted(context["rendered_narrative"]),
            "case": case.get("source_page"),
        }
        return painter, labels, decision
    return None


def prepare_component(content, intent, facts, snapshot, *, choice: Proposal | None = None):
    """Only offer a slot if the entire component can be drawn before authoring."""
    selection = snapshot.get("svg_template") or {}
    revision = selection.get("comparison_guidance")
    if revision not in COMPONENT_REVISIONS or selection.get("mode") != "template-redesign":
        return None
    case = facts.get("template_design_case") or {}
    hint = (case.get("composition") or {}).get("pattern")
    context = facts.get("template_page")
    if not hint or not context or context.get("role") in ("cover", "section", "contents", "ending"):
        return None
    if not content or not isinstance(context.get("frame_digest"), str) or not context["frame_digest"]:
        return None
    index = context.get("page_index")
    if type(index) is not int or index < 0 or ("page_count" in context and
            (type(context["page_count"]) is not int or index >= context["page_count"])):
        return None
    if "content_digest" in context and context["content_digest"] != canonical_json_digest({"content": content}):
        return None
    if choice is None:
        choice = proposal(content, intent, context.get("role"), adaptive=revision == ADAPTIVE_REVISION)
    if not isinstance(choice, Proposal) or choice.paintable is not True or choice.name != hint:
        return None
    try:
        canvas = DEFAULT_CANVAS_SIZE_PX
        if "canvas" in snapshot:
            canvas = (snapshot["canvas"]["width"], snapshot["canvas"]["height"])
        if any(type(n) is not int or n <= 0 for n in canvas):
            return None
        adaptive = revision == ADAPTIVE_REVISION and "rendered_narrative" in context
        box = _component_box(context, facts["template_body_edges"], canvas, whole=adaptive)
        style = _style(context, case)
        if not box or not style:
            return None
        if revision in INTEGRATED_REVISIONS:
            style["colors"] = role_colors(style["colors"], case, adaptive=revision == ADAPTIVE_REVISION)
        floor = generation_font_floor(None)
        policy = snapshot.get("readability_policy")
        if policy is not None:
            from services.document_canvas import parse_canvas_metadata
            floor = svg_quality_font_floor(policy)
            physical = parse_canvas_metadata(policy["canvas"])
            if policy["purpose"] != "presentation" or (physical.width_px, physical.height_px) != canvas:
                return None
            floor = max(floor, generation_font_floor(None, physical))
        frame = {"body_box": box, "bounds": {}, "bindings": {}}
        view_box = f"0 0 {canvas[0]} {canvas[1]}"
        decision = None
        if adaptive:
            from .composition_layout import EDITORIAL_REVISION, LEGACY_EDITORIAL_REVISION
            editorial = snapshot.get("template_composition_revision")
            if editorial in (LEGACY_EDITORIAL_REVISION, EDITORIAL_REVISION):
                colors = style["colors"]
                surface = _mix(colors["paper"], colors["section"], .085)
                colors["message_surface"] = surface if _contrast(surface, colors["section"]) >= 4.5 else colors["soft"]
                colors["plot_surface"] = _mix(colors["paper"], colors["section"], .055)
                if editorial == EDITORIAL_REVISION:
                    from .composition_palette import editorial_colors
                    editorial_colors(colors, case, choice.page["type"])
            prepared = _adaptive_body(context, case, box, frame, style, view_box, choice, floor)
            if prepared is None:
                return None
            candidate, labels, decision = prepared
        else:
            candidate, _ = draw_component(frame, style, view_box, choice.page, hint)
            if candidate is None:
                return None
        expected = _values(choice.page)
        expected.update(candidate.derived)
        # The adaptive paint pass already owns its message bands. Only data
        # bindings can be table cells. Narrative is checked by _project below.
        source_slots = {slot for slot, key in candidate.bindings.items()
                        if key not in candidate.derived and (not adaptive or key not in labels)}
        if choice.page["type"] == "table" and set(candidate.cells) != source_slots:
            return None
        if choice.page["type"] == "architecture":
            edges = [(int(g.get("data-from")), int(g.get("data-to"))) for g in candidate.layer.iter("g")
                     if "data-from" in g.attrib or "data-to" in g.attrib]
            if sorted(edges) != sorted(map(tuple, choice.page["links"])):
                return None
        if adaptive:
            expected.update(labels)
        elif revision in INTEGRATED_REVISIONS and "rendered_narrative" in context:
            from .composition_narrative import add_narrative
            edges = facts["template_body_edges"]
            full = [box[0], edges["top"], box[2], edges["bottom"] - edges["top"]]
            if not any(_overlaps(full, r) for r in context.get("forbidden_regions", ())):
                narrative = add_narrative(candidate, context, edges, choice.page, floor)
                if narrative:
                    expected.update(narrative)
                    box = candidate.box
        native = None
        if (revision == ADAPTIVE_REVISION and choice.page["type"] in ("chart", "table")
                and not snapshot.get("source_template_binding")
                and not snapshot.get("source_authoring_contract") and not snapshot.get("source_preservation")):
            from .composition_native import capture_native
            if choice != proposal(content, intent, context.get("role"), adaptive=True):
                return None
            native = capture_native(candidate, choice, content, context)
        _project(candidate, expected, style, floor)
        probe = ET.Element(_NS + "svg", width=str(canvas[0]), height=str(canvas[1]), viewBox=view_box)
        probe.extend(candidate.layer)
        result = validate_svg(ET.tostring(probe, encoding="unicode"), width=canvas[0], height=canvas[1])
        if result["text"] != "\n".join("".join(n.itertext()) for n in probe.iter(_NS + "text")):
            return None
    except (ValueError, TypeError, KeyError, IndexError, OverflowError, AttributeError):
        return None
    digest = canonical_json_digest({"frame": context["frame_digest"], "box": box,
                                    "data": expected, "pattern": hint, "page": context["page_index"]})
    if revision in INTEGRATED_REVISIONS:
        digest = canonical_json_digest({"component": digest, "policy": revision,
                                        "style": style, "content": context.get("content_digest")})
    if decision is not None:
        digest = canonical_json_digest({"component": digest, "layout": decision,
                                        "contract": case.get("layout_contract")})
    fields = tuple(dict.fromkeys(k.partition(".")[0] for k in expected if not k.startswith(("ordinal.", "derived."))))
    return Component(_PREFIX + digest.removeprefix("sha256:")[:16], box, candidate.layer, hint, fields, canvas,
                     decision, native)
