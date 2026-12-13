"""Closed single-element edits against a revision's server-owned canonical SVG."""
from __future__ import annotations

import math
import re
import uuid
import xml.etree.ElementTree as ET
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from services.svg_contract import SVG_NS, _numbers, source_digest
from services.svg_exact_text_edit import exact_svg_text_replacement

CONTEXT_KEY = "svg_direct_edit"
BODY_ID = "svg-system-template-body"
Path = Annotated[list[Annotated[int, Field(strict=True, ge=0, lt=4096)]], Field(min_length=1, max_length=32)]
Distance = Annotated[float, Field(strict=True, ge=-16384, le=16384, allow_inf_nan=False)]
Size = Annotated[float, Field(strict=True, gt=0, le=16384, allow_inf_nan=False)]


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Target(_Closed):
    path: Path
    tag: Literal["text", "tspan", "rect", "image", "circle", "ellipse"]


class Text(_Target):
    action: Literal["text"]
    old_text: str = Field(min_length=1, max_length=4096)
    new_text: str = Field(min_length=1, max_length=4096)


class Move(_Target):
    action: Literal["move"]
    dx: Distance
    dy: Distance


class Resize(_Target):
    action: Literal["resize"]
    width: Size
    height: Size


class Format(_Target):
    action: Literal["format"]
    font_size: Annotated[float, Field(strict=True, ge=1, le=512)] | None = None
    weight: Literal["400", "700"] | None = None
    anchor: Literal["start", "middle", "end"] | None = None
    fill: str | None = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")


class SwapImages(_Target):
    action: Literal["swap_images"]
    other_path: Path


Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Percent = Annotated[int, Field(strict=True, ge=0, lt=100)]


class ImageTarget(_Target):
    tag: Literal["image"]
    original_id: uuid.UUID
    original_sha256: Sha256


class ReplaceImage(ImageTarget):
    action: Literal["replace_image"]
    attachment_id: uuid.UUID
    attachment_sha256: Sha256


class CropImage(ImageTarget):
    action: Literal["crop_image"]
    left: Percent
    top: Percent
    right: Percent
    bottom: Percent

    @model_validator(mode="after")
    def valid_crop(self):
        if (self.left + self.right >= 100 or self.top + self.bottom >= 100
                or not any((self.left, self.top, self.right, self.bottom))):
            raise ValueError("svg_direct_invalid_crop")
        return self


class Undo(_Closed):
    action: Literal["undo"]
    operation_id: uuid.UUID


class SvgDirectEdit(_Closed):
    slide_id: uuid.UUID
    index: int = Field(strict=True, ge=0)
    expected_revision: int = Field(strict=True, ge=0)
    source_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    change: Text | Move | Resize | Format | SwapImages | ReplaceImage | CropImage | Undo = Field(discriminator="action")


def _check_page(slide, deck):
    from services.svg_document_constraints import require_local_svg_edit, svg_direct_edit_block_reason

    require_local_svg_edit(deck, slide)
    if (deck.lifecycle_status != "published" or not slide.is_svg() or not deck.is_svg() or not slide.svg_content
            or svg_direct_edit_block_reason(deck.theme, slide) is not None):
        raise ValueError("svg_direct_protected")


def element_map(slide, deck):
    """Use the renderer's saved qids and bounds. Never inject preview markup into the editor."""
    from models.presentation_profiles import resolve_svg_element_capabilities
    from services.svg_authoring_profile import CURRENT_ART_DIRECTION_PROFILE, read_authoring_profile
    from services.svg_contract import SVG_CONTRACT_VERSION
    from services.svg_export_visual_review import page_measurement_current
    from services.svg_presentation_checkpoint import quality_browser_metrics
    from services.svg_renderer import SVG_RENDERER_VERSION
    from utils.outline_utils import explicit_outline_title

    _check_page(slide, deck)
    snapshot = deck.theme["svg"]["styleSnapshot"]
    receipt = slide.content["svgReceipt"]
    quality = receipt["quality"]
    source = slide.content.get("source")
    pages = (deck.outlines or {}).get("slides")
    profile = read_authoring_profile(snapshot)
    if (not profile or profile["version"] < CURRENT_ART_DIRECTION_PROFILE["version"]
            or not page_measurement_current(slide)
            or quality.get("renderer_version") != SVG_RENDERER_VERSION
            or quality.get("contract_version") != SVG_CONTRACT_VERSION
            or quality.get("fixed_glyph_preview") is not None or quality.get("passed") is not True
            or not isinstance(source, str) or not source.strip() or not isinstance(pages, list)
            or not 0 <= slide.index < len(pages) or pages[slide.index].get("content") != source):
        raise ValueError("svg_direct_measurement")
    metrics = quality_browser_metrics(quality)
    if (not isinstance(metrics, dict) or metrics.get("probe_error") or metrics.get("fonts_ready") is not True
            or not quality.get("wrapper_digest") or metrics.get("source_digest") != quality["wrapper_digest"]):
        raise ValueError("svg_direct_measurement")
    measured = {}
    for item in metrics.get("elements") or []:
        qid = item.get("qid")
        if qid in measured:
            raise ValueError("svg_direct_measurement")
        measured[qid] = item
    template = (snapshot.get("svg_template") or {}).get("mode") == "template-redesign"
    editable_body(slide.svg_content, template)
    root = ET.fromstring(slide.svg_content)
    qids = {node: f"svg-{index}" for index, node in enumerate(root.iter())}
    body = next(node for node in root if node.get("id") == BODY_ID) if template else root
    title = explicit_outline_title(source)
    elements = []

    def walk(parent, path):
        for index, node in enumerate(parent):
            if node.get("id", "").startswith("svg-system-"):
                continue
            tag = node.tag.rsplit("}", 1)[-1]
            address = path + [index]
            if tag == "g" or (tag == "text" and len(node)):
                walk(node, address)
                continue
            item = measured.get(qids[node])
            if (tag not in {"text", "tspan", "rect", "image", "ellipse", "circle"}
                    or not item or item.get("tag") != tag or item.get("css_visible") is not True
                    or item.get("effective_opacity", 0) <= 0):
                continue
            box = item.get("bbox") or {}
            bounds = [box.get("x", box.get("left")), box.get("y", box.get("top")),
                      box.get("width"), box.get("height")]
            if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in bounds) or min(bounds[2:]) <= 0:
                continue
            actions = [] if tag == "tspan" else ["move"]
            entry = {"path": address, "tag": tag, "bounds": bounds, "actions": actions}
            if tag in {"text", "tspan"}:
                label = node.text or ""
                if (not label.strip() or item.get("has_owned_text") is not True or item.get("glyph_clipped")
                        or item.get("font_loaded") is not True or item.get("effective_opacity", 0) < 0.9):
                    continue
                actions.append("format")
                if (len(label) <= 4096 and source.count(label) == 1 and label != title
                        and not any(c in label for c in "\t\n\r")):
                    actions.append("text")
                entry.update(text=label, font_size=item.get("font_size"))
            elif tag in {"image", "rect", "circle", "ellipse"}:
                actions.append("resize")
            elements.append(entry)

    walk(body, [])
    for entry in elements:
        if entry["tag"] == "image":
            node = _target(body, entry["path"], "image")
            # Only the options endpoint can authorize individual image inputs.
            if (not template and not snapshot.get("svg_template") and not receipt.get("system_furniture")
                    and not receipt.get("svg_template_page") and content_has_slots(slide)
                    and node.get("href", "").startswith("source-slot-")):
                entry["image_tools"] = True
            for other in elements:
                if (other is entry or other["tag"] != "image" or other["path"][:-1] != entry["path"][:-1]):
                    continue
                peer = _target(body, other["path"], "image")
                if node.get("transform") == peer.get("transform") and node.get("href") != peer.get("href"):
                    entry["actions"].append("swap_images")
                    break
    capabilities = resolve_svg_element_capabilities(deck, {a for entry in elements for a in entry["actions"]})
    return capabilities, elements


def content_has_slots(slide):
    manifest = slide.content.get("svgAssetManifest")
    return (isinstance(manifest, dict) and manifest.get("canonicalVersion") == "svg-static/v2"
            and manifest.get("sourcePageIndex", slide.index) == slide.index)


def require_image_target(elements, path):
    if not any(e["tag"] == "image" and e["path"] == path and e.get("image_tools")
               and "resize" in e["actions"] for e in elements):
        raise ValueError("svg_direct_protected")


def check_baseline(edit, slide, deck):
    if (slide.id != edit.slide_id or slide.index != edit.index or deck.revision != edit.expected_revision
            or not slide.svg_content or source_digest(slide.svg_content) != edit.source_digest):
        raise ValueError("svg_direct_stale")
    _, elements = element_map(slide, deck)
    change = edit.change
    if isinstance(change, Undo):
        return
    if isinstance(change, ImageTarget):
        return require_image_target(elements, change.path)
    if not any(e["tag"] == change.tag and e["path"] == change.path and change.action in e["actions"]
               for e in elements):
        raise ValueError("svg_direct_protected")
    if isinstance(change, SwapImages) and not any(e["path"] == change.other_path
            and "swap_images" in e["actions"] for e in elements):
        raise ValueError("svg_direct_protected")


def editable_body(svg: str, template: bool) -> str:
    from services.svg_templates.frame_composition import strip_template_furniture

    if "<!" in svg or "<?" in svg:
        raise ValueError("svg_direct_structure")
    body = strip_template_furniture(svg) if template else svg
    if template and body == svg:
        raise ValueError("svg_direct_structure")
    root = ET.fromstring(body)
    if (root.tag != f"{{{SVG_NS}}}svg" or root.get("id") == "svg-raster-redesign"
            or any(n.get("id", "").startswith(("native-table-", "native-chart-", "body-native-table-",
                                                 "body-native-chart-", "svg-system-template-"))
                   or any(key.startswith("data-") for key in n.attrib) for n in root.iter())):
        raise ValueError("svg_direct_protected")
    return body


def _target(root, path, tag):
    # Paths count element children only, relative to the verified editable body.
    node = root
    for offset in path:
        if node.tag not in {f"{{{SVG_NS}}}svg", f"{{{SVG_NS}}}g", f"{{{SVG_NS}}}text"} or offset >= len(node):
            raise ValueError("svg_direct_structure")
        node = node[offset]
        if node.get("id", "").startswith("svg-system-") or node.get("opacity") == "0":
            raise ValueError("svg_direct_protected")
    if node.tag != f"{{{SVG_NS}}}{tag}":
        raise ValueError("svg_direct_stale")
    return node


def _number(value):
    return str(round(value, 4))


def require_visible_edit(svg, quality, change, template):
    """Reject ambiguous paint intersections involving the edited element only.

    The source-text guard covers later rectangles. Here image boxes are also
    protected, and even partial coverage by a curve, stroke or image is unsafe.
    """
    from services.svg_presentation_checkpoint import quality_browser_metrics

    if not isinstance(change, (Move, Resize, SwapImages, ImageTarget)):
        return
    metrics = quality_browser_metrics(quality) or {}
    if (quality.get("measurement_complete") is not True or quality.get("passed") is not True
            or quality.get("source_digest") != source_digest(svg) or not quality.get("wrapper_digest")
            or metrics.get("source_digest") != quality["wrapper_digest"] or metrics.get("probe_error")):
        raise ValueError("svg_direct_occlusion")
    rows = metrics.get("elements") or []
    measured = {item["qid"]: item for item in rows}
    if len(measured) != len(rows):
        raise ValueError("svg_direct_occlusion")
    root = ET.fromstring(svg)
    body = next(n for n in root if n.get("id") == BODY_ID) if template else root
    changed = {_target(body, change.path, change.tag)}
    if isinstance(change, SwapImages):
        changed.add(_target(body, change.other_path, "image"))
    parents = {child: node for node in root.iter() for child in node}

    def inherited(node, key, default):
        while node is not None:
            if key in node.attrib:
                return node.get(key)
            node = parents.get(node)
        return default

    surfaces = {}
    for order, node in enumerate(root.iter()):
        tag = node.tag.rsplit("}", 1)[-1]
        if tag in {"svg", "g"}:
            continue
        item = measured.get(f"svg-{order}")
        if not item or item.get("tag") != tag:
            raise ValueError("svg_direct_occlusion")
        text = tag in {"text", "tspan"}
        if text and not item.get("has_owned_text") and not (node.text or "").strip():
            continue
        if item.get("css_visible") is False or item.get("effective_opacity") == 0:
            continue
        box = item["bbox"]
        x, y, w, h = (box[key] for key in ("x", "y", "width", "height"))
        stroke = inherited(node, "stroke", "none")
        pad = 0 if stroke in ("none", "transparent") else float(inherited(node, "stroke-width", "1")) / 2
        if tag in {"path", "polygon", "polyline"} and inherited(node, "stroke-linejoin", "miter") == "miter":
            pad *= 4
        if (not all(math.isfinite(v) for v in (x, y, w, h, pad)) or min(w, h, pad) < 0
                or item.get("css_visible") is not True or not 0 < item.get("effective_opacity", 0) <= 1):
            raise ValueError("svg_direct_occlusion")
        if node in changed and (min(w, h) <= 0 or item.get("viewport_intersection_ratio", 0) < 0.999
                                or tag == "image" and item["effective_opacity"] < 0.9):
            raise ValueError("svg_direct_occlusion")
        surfaces[node] = (order, text or tag == "image", (x-pad, y-pad, x+w+pad, y+h+pad))

    for node in changed:
        if node not in surfaces:
            raise ValueError("svg_direct_occlusion")
        order, protected, a = surfaces[node]
        for other, (peer_order, peer_protected, b) in surfaces.items():
            # A label or picture may legitimately sit on an earlier background.
            if other is node or not (peer_protected if peer_order < order else protected):
                continue
            if max(a[0], b[0]) < min(a[2], b[2]) and max(a[1], b[1]) < min(a[3], b[3]):
                raise ValueError("svg_direct_occlusion")


def derive_candidate(body, source, change):
    """Only typed deltas cross the wire. Never accept serialized or materialized SVG."""
    root = ET.fromstring(body)
    node = _target(root, change.path, change.tag)
    if isinstance(change, Text):
        if change.tag not in {"text", "tspan"} or len(node) or node.text != change.old_text:
            raise ValueError("svg_direct_structure")
        return exact_svg_text_replacement(source=source, svg=body, old_text=change.old_text,
                                          new_text=change.new_text)
    if isinstance(change, Move):
        if change.tag == "tspan" or not (change.dx or change.dy):
            raise ValueError("svg_direct_structure")
        match = re.fullmatch(r"translate\(([^()]+)\)", node.get("transform", "translate(0 0)"))
        if not match:
            raise ValueError("svg_direct_structure")
        values = _numbers(match[1])
        x, y = values[0], values[1] if len(values) == 2 else 0
        node.set("transform", f"translate({_number(x + change.dx)} {_number(y + change.dy)})")
    elif isinstance(change, Resize):
        if change.tag in {"rect", "image"}:
            node.set("width", _number(change.width))
            node.set("height", _number(change.height))
        elif change.tag in {"circle", "ellipse"}:
            circle = change.tag == "circle"
            if circle and change.width != change.height:
                raise ValueError("svg_direct_structure")
            for axis, extent in (("x", change.width), ("y", change.height)):
                radius = float(node.attrib["r" if circle else "r" + axis])
                start = float(node.get("c" + axis, "0")) - radius
                node.set("c" + axis, _number(start + extent / 2))
                if not circle:
                    node.set("r" + axis, _number(extent / 2))
            if circle:
                node.set("r", _number(change.width / 2))
        else:
            raise ValueError("svg_direct_structure")
    elif isinstance(change, Format):
        if change.tag not in {"text", "tspan"}:
            raise ValueError("svg_direct_structure")
        for key, value in (("font-size", change.font_size), ("font-weight", change.weight),
                           ("text-anchor", change.anchor), ("fill", change.fill)):
            if value is not None:
                node.set(key, str(value))
    elif isinstance(change, SwapImages):
        # Exchange boxes only. Each original keeps its slot, recipe, bytes and provenance.
        other = _target(root, change.other_path, "image")
        if (change.tag != "image" or node is other or change.path[:-1] != change.other_path[:-1]
                or node.get("transform") != other.get("transform")
                or node.get("href") == other.get("href")):
            raise ValueError("svg_direct_structure")
        for key in ("x", "y", "width", "height"):
            node.attrib[key], other.attrib[key] = other.attrib[key], node.attrib[key]
    else:
        raise ValueError("svg_direct_structure")
    return source, ET.tostring(root, encoding="unicode")


def verify_result(original, candidate, published, template):
    """Recomposition must retain the frame and every non-target body element."""
    def structure(node):
        return (node.tag, node.attrib, node.text or "", node.tail or "", tuple(map(structure, node)))

    def frame(svg):
        root = ET.fromstring(svg)
        groups = [child for child in root if child.get("id") == BODY_ID]
        if len(groups) != 1:
            raise ValueError("svg_direct_structure")
        groups[0][:] = []
        return structure(root)

    if ((template and frame(original) != frame(published))
            or structure(ET.fromstring(editable_body(published, template))) != structure(ET.fromstring(candidate))):
        raise ValueError("svg_direct_structure")
