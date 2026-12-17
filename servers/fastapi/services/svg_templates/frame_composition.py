"""Adapt fixed furniture and compose server layers around unrestricted bodies."""
from __future__ import annotations

import base64
import re
from copy import deepcopy

from lxml import etree

from models.document_canvas import DocumentCanvasMetadata
from models.svg_template_frame import (HEADER_TEXT_KEYS, OPTIONAL_HEADER_KEYS, FrameRect, SvgTemplateFrame,
                                       SvgTemplateFrameAdaptation)
from services.source_content.security import secure_xml
from services.svg_templates.frame_fonts import (artifact_digest, bytes_digest, font_asset_for, font_validation_scope,
                                                matched_font_asset, measure_text, resolve_font_manifest)
from services.svg_templates.frame_ooxml import SVG_NS, svg_node
from utils.svg_validation import validate_svg

_POLICY = {"version": "physical-frame-adaptation/v1", "font_scale": "physical",
           "body_minimum_fraction": .15, "no_automatic_font_shrink": True}
BACKGROUND_ID = "svg-system-template-background"
BODY_ID = "svg-system-template-body"
FOREGROUND_ID = "svg-system-template-foreground"


def _inside(inner, outer, tolerance=.001):
    return (inner.x >= outer.x - tolerance and inner.y >= outer.y - tolerance
            and inner.x + inner.width <= outer.x + outer.width + tolerance
            and inner.y + inner.height <= outer.y + outer.height + tolerance)


def _intersects(a, b):
    return (a.x < b.x + b.width and b.x < a.x + a.width
            and a.y < b.y + b.height and b.y < a.y + a.height)


def _verify_frame(frame):
    if artifact_digest(frame) != frame.digest:
        raise ValueError("svg_template_frame_digest_mismatch")
    if frame.schema_version == "svg-template-frame/v3":
        from services.svg_templates.frame_glyphs import validate_frame_glyph_authority
        validate_frame_glyph_authority(frame)


@font_validation_scope()
def adapt_frame(frame: SvgTemplateFrame, target_canvas: DocumentCanvasMetadata | dict) -> SvgTemplateFrameAdaptation:
    _verify_frame(frame)
    target = DocumentCanvasMetadata.model_validate(target_canvas)
    if frame.schema_version in {"svg-template-frame/v2", "svg-template-frame/v3"} and target != frame.source_canvas:
        raise ValueError("svg_template_native_layout_canvas_adaptation_unsupported")
    physical = target.physical_size
    if not (50 * 36000 <= physical.width_emu <= 1000 * 36000
            and 50 * 36000 <= physical.height_emu <= 1000 * 36000
            and .25 <= physical.width_emu / physical.height_emu <= 4):
        raise ValueError("svg_template_target_canvas_unsupported")
    if any(issue.severity == "blocked" for issue in frame.issues):
        raise ValueError("svg_template_frame_unsupported")
    resolve_font_manifest(frame.font_manifest)
    if frame.schema_version in {"svg-template-frame/v2", "svg-template-frame/v3"}:
        from services.svg_templates.frame_native_text import native_frame_mapping
        native_frame_mapping(frame)
        version = frame.schema_version.rsplit("/v", 1)[1]
        policy = {**_POLICY, "version": "physical-frame-native-identity/v" + version}
        key = artifact_digest({"frame": frame.digest, "canvas": target.model_dump(mode="json"),
                               "fonts": frame.font_manifest.digest, "policy": policy})
        result = SvgTemplateFrameAdaptation(schema_version="svg-template-frame-adaptation/v" + version,
            adaptation_id="adapt-" + key[7:31], source_frame_digest=frame.digest,
            target_canvas=target, policy_digest=artifact_digest(policy), frame=frame, digest="")
        return result.model_copy(update={"digest": artifact_digest(result)})
    source = frame.source_canvas
    scale = source.emu_per_unit / target.emu_per_unit
    dw, dh = target.width_px - source.width_px * scale, target.height_px - source.height_px * scale
    elements = []
    page = FrameRect(x=0, y=0, width=target.width_px, height=target.height_px)
    for element in frame.elements:
        box = element.bounds
        dx = dw * {"left": 0, "center": .5, "right": 1}[element.anchor_x]
        dy = dh * {"top": 0, "center": .5, "bottom": 1}[element.anchor_y]
        width, height = box.width * scale, box.height * scale
        if element.size_policy == "span-between-anchors":
            width += dw
        if element.layer == "background":
            height += dh
        if element.dynamic_key in {"title", "breadcrumb"}:
            width += dw
        if width < 0 or height < 0:
            raise ValueError("svg_template_adaptation_fixed_element_does_not_fit")
        adapted_bounds = FrameRect(x=box.x * scale + dx, y=box.y * scale + dy,
                                   width=width, height=height)
        if element.kind == "text" and not _inside(adapted_bounds, page):
            # A transparent text box is not painted furniture. Trim only empty
            # horizontal container space; the actual glyph coordinates below
            # keep their physical size and anchor-derived position unchanged.
            # Vertically too: a footer box may hang a few pixels below the page
            # (its text lies inside; the glyph check below decides).
            left = max(0, adapted_bounds.x)
            right = min(page.width, adapted_bounds.x + adapted_bounds.width)
            top = max(0, adapted_bounds.y)
            bottom = min(page.height, adapted_bounds.y + adapted_bounds.height)
            if right <= left or bottom <= top:
                raise ValueError("svg_template_adaptation_fixed_element_does_not_fit")
            adapted_bounds = adapted_bounds.model_copy(update={"x": left, "width": right - left,
                                                               "y": top, "height": bottom - top})
        # A background paint (a full-bleed picture or rectangle) may overhang the
        # page: PowerPoint clips it at the slide edge and so does the SVG
        # viewport, so the overhang is invisible and carries no layout meaning.
        # Its true bounds stay unchanged (colour sampling maps pixels by them).
        # Source EMU/canvas rounding can put edge decoration a fraction of a
        # pixel outside the viewport; the viewport clips it just as Office does.
        # Larger overhangs and backgrounds fully off the page remain blocked.
        overhanging_background = element.layer == "background" and _intersects(adapted_bounds, page)
        if not _inside(adapted_bounds, page, tolerance=.5) and not overhanging_background:
            raise ValueError("svg_template_adaptation_fixed_element_does_not_fit")
        node =secure_xml(element.svg.encode(), part_name="frame-element.svg")
        # The existing SVG contract only accepts translations. Bake all physical
        # scale into explicit coordinates; never relax the global SVG allowlist.
        for child in node.iter():
            for key in ("x", "x1", "x2", "cx"):
                if key in child.attrib:
                    child.set(key, str(float(child.get(key)) * scale + dx))
            for key in ("y", "y1", "y2", "cy"):
                if key in child.attrib:
                    child.set(key, str(float(child.get(key)) * scale + dy))
            for key in ("width", "height", "rx", "ry", "r", "font-size", "stroke-width", "letter-spacing"):
                if key in child.attrib:
                    child.set(key, str(float(child.get(key)) * scale))
            if etree.QName(child).localname == "path" and "d" in child.attrib:
                child.set("d", _adapt_path_data(child.get("d"), scale, dx, dy))
            if etree.QName(child).localname == "image":
                child.set("width", str(max(1, round(float(child.get("width"))))))
                child.set("height", str(max(1, round(float(child.get("height"))))))
        if element.kind == "rect":
            node.set("width", str(width))
            node.set("height", str(height))
        elif element.kind == "line" and element.size_policy == "span-between-anchors":
            if float(node.get("x1")) > float(node.get("x2")):
                # A flipH line runs right to left: keep its direction.
                node.set("x1", str(adapted_bounds.x + width))
                node.set("x2", str(adapted_bounds.x))
            else:
                node.set("x2", str(adapted_bounds.x + width))
        text_region = element.text_region
        if text_region is not None:
            text_region = FrameRect(x=text_region.x * scale + dx, y=text_region.y * scale + dy,
                width=text_region.width * scale + (dw if element.dynamic_key in {"title", "breadcrumb"} else 0),
                height=text_region.height * scale)
            if element.kind == "text":
                left = max(adapted_bounds.x, text_region.x)
                right = min(adapted_bounds.x + adapted_bounds.width, text_region.x + text_region.width)
                if right <= left:
                    raise ValueError("svg_template_adaptation_text_space_insufficient")
                text_region = text_region.model_copy(update={"x": left, "width": right - left})
        if element.kind == "text" and not element.dynamic_key:
            for text in node.iter(f"{{{SVG_NS}}}text"):
                run_width, ascent, descent = _line_extent(frame, text)
                paint = FrameRect(x=float(text.get("x")), y=float(text.get("y")) - ascent,
                                  width=run_width, height=ascent + descent)
                if not _inside(paint, text_region or adapted_bounds, tolerance=.5):
                    raise ValueError("svg_template_adaptation_text_does_not_fit")
        elements.append(element.model_copy(update={"bounds": adapted_bounds, "text_region": text_region,
                                                   "svg": etree.tostring(node, encoding="unicode")}))
    body = frame.body_region
    body_region = FrameRect(x=body.x * scale, y=body.y * scale,
        width=max(0, body.width * scale + dw), height=max(0, body.height * scale + dh))
    if not _inside(body_region, page) or body_region.height < target.height_px * .15 or body_region.width < target.width_px * .15:
        raise ValueError("svg_template_adaptation_body_space_insufficient")
    # Compare physical boxes against the original frame contract. Reserved
    # interior regions follow their actual corresponding elements.
    forbidden = []
    for original in frame.forbidden_regions:
        candidates = [new.bounds for old, new in zip(frame.elements, elements, strict=True) if old.bounds == original]
        if not candidates:
            raise ValueError("svg_template_adaptation_reservation_unresolved")
        forbidden.extend(candidates)
    for index, element in enumerate(elements):
        if element.layer == "background":
            continue
        for other_index, other in enumerate(elements[:index]):
            if other.layer == "background":
                continue
            if (_intersects(element.bounds, other.bounds)
                    and not _intersects(frame.elements[index].bounds, frame.elements[other_index].bounds)):
                raise ValueError("svg_template_adaptation_new_collision")
    adapted = frame.model_copy(update={"source_canvas": target, "elements": tuple(elements),
                                       "body_region": body_region, "forbidden_regions": tuple(forbidden), "digest": ""})
    adapted = adapted.model_copy(update={"digest": artifact_digest(adapted)})
    key = artifact_digest({"frame": frame.digest, "canvas": target.model_dump(mode="json"),
        "fonts": frame.font_manifest.digest, "policy": _POLICY})
    result = SvgTemplateFrameAdaptation(
        schema_version="svg-template-frame-adaptation/v2" if frame.schema_version.endswith("/v2") else "svg-template-frame-adaptation/v1",
        adaptation_id="adapt-" + key[7:31], source_frame_digest=frame.digest,
        target_canvas=target, policy_digest=artifact_digest(_POLICY), frame=adapted, digest="")
    return result.model_copy(update={"digest": artifact_digest(result)})


def _line_extent(frame: SvgTemplateFrame, text) -> tuple[float, float, float]:
    """Width, ascent and descent of one fixed text line: its own run plus the
    runs of its tspans, each in its own face, size and spacing."""
    width = ascent = descent = 0.0
    runs = [(text, text.text or "")] + [(span, span.text or "") for span in text.iter(f"{{{SVG_NS}}}tspan")]
    for source, value in runs:
        def attribute(name, default=None, source=source):
            return source.get(name, text.get(name, default))
        asset = font_asset_for(frame.font_manifest, attribute("font-family"), int(attribute("font-weight", "400")))
        run_width, run_ascent, run_descent = measure_text(asset, value, float(attribute("font-size")))
        width += run_width + float(attribute("letter-spacing", "0")) * len(value)
        ascent, descent = max(ascent, run_ascent), max(descent, run_descent)
    return width, ascent, descent


def _relative_luminance(rgb) -> float:
    def channel(value):
        value = value / 255
        return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4
    red, green, blue = (channel(float(value)) for value in rgb)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def body_background(frame: SvgTemplateFrame) -> dict:
    """The template paint under the body region, for choosing legible body colours.

    Background-layer elements are composited in paint order over white: a
    solid rect that covers the region replaces the colour; a background image
    contributes its own pixels inside the region (alpha-blended). The result is
    the region's mean colour and the body text colour (white or near-black)
    with the stronger contrast against it.
    """
    import numpy as np
    from io import BytesIO
    from PIL import Image

    region = frame.body_region
    mean = np.array([255.0, 255.0, 255.0])
    for element in frame.elements:
        if element.layer != "background":
            continue
        node = secure_xml(element.svg.encode(), part_name="frame-element.svg")
        box = element.bounds
        covers = (box.x <= region.x + .5 and box.y <= region.y + .5
                  and box.x + box.width >= region.x + region.width - .5
                  and box.y + box.height >= region.y + region.height - .5)
        if element.kind == "rect" and covers:
            fill = node.get("fill", "")
            if re.fullmatch(r"#[0-9A-Fa-f]{6}", fill):
                mean = np.array([int(fill[i:i + 2], 16) for i in (1, 3, 5)], dtype=float)
        elif element.kind == "image":
            image_node = next(node.iter(f"{{{SVG_NS}}}image"), None)
            href = image_node.get("href", "") if image_node is not None else ""
            if not href.startswith("data:image/") or box.width <= 0 or box.height <= 0:
                continue
            with Image.open(BytesIO(base64.b64decode(href.split(",", 1)[1], validate=True))) as decoded:
                pixels = np.asarray(decoded.convert("RGBA"), dtype=float)
            height, width = pixels.shape[:2]
            left = int(max(0, (region.x - box.x) / box.width * width))
            right = int(min(width, (region.x + region.width - box.x) / box.width * width))
            top = int(max(0, (region.y - box.y) / box.height * height))
            bottom = int(min(height, (region.y + region.height - box.y) / box.height * height))
            if right <= left or bottom <= top:
                continue
            crop = pixels[top:bottom, left:right]
            alpha = crop[..., 3:4] / 255
            blended = (crop[..., :3] * alpha + mean * (1 - alpha)).reshape(-1, 3).mean(axis=0)
            # The part of the region the image does not cover keeps the colour beneath.
            overlap = (max(0.0, min(box.x + box.width, region.x + region.width) - max(box.x, region.x))
                       * max(0.0, min(box.y + box.height, region.y + region.height) - max(box.y, region.y)))
            share = min(1.0, overlap / max(1e-9, region.width * region.height))
            mean = blended * share + mean * (1 - share)
    luminance = _relative_luminance(mean)
    contrast_white = 1.05 / (luminance + 0.05)
    contrast_dark = (luminance + 0.05) / (_relative_luminance((17, 17, 17)) + 0.05)
    return {"mean_color": "#%02X%02X%02X" % tuple(int(round(value)) for value in mean),
            "tone": "dark" if contrast_white > contrast_dark else "light",
            "text_color": "#FFFFFF" if contrast_white > contrast_dark else "#111111"}


def trusted_frame_images(frame: SvgTemplateFrame) -> dict[str, str]:
    result = {}
    for element in frame.elements:
        node = secure_xml(element.svg.encode(), part_name="frame-element.svg")
        for child in node.iter(f"{{{SVG_NS}}}image"):
            result[child.get("id", element.element_id)] = bytes_digest(base64.b64decode(child.get("href").split(",", 1)[1], validate=True))
    return result


def _fit_header_text(asset, value, size, spacing, region_width, *, truncate=True):
    """A page's own header text must not fail the page for being long: shrink it to
    60 % of the source size, then cut it with an ellipsis. Returns ``(value, size, width)``.
    This is a behaviour change from before commit 98e41a0d9, when an over-wide dynamic title
    failed the page with ``svg_template_dynamic_text_overflow`` before any body was authored;
    chapter tab fields still fail that way."""
    def width_of(text, at):
        return measure_text(asset, text, at)[0] + spacing * len(text)
    floor = size * .6
    while width_of(value, size) > region_width and size > floor:
        size = max(floor, size * .95)
    if not truncate and width_of(value, size) > region_width:
        raise ValueError("svg_template_dynamic_text_overflow")
    while len(value) > 1 and width_of(value, size) > region_width:
        value = value[:-2].rstrip() + "\u2026" if len(value) > 2 else value[:-1]
    return value, size, width_of(value, size)


def _fit_reviewed_header(asset, value, size, spacing, region):
    """Fit complete reviewed text inside its reserved box, with a readable floor."""
    def width_of(text, at):
        return measure_text(asset, text, at)[0] + spacing * len(text)

    single_floor = size * .6
    while width_of(value, size) > region.width and size > single_floor:
        size = max(single_floor, size * .95)
    if width_of(value, size) <= region.width:
        return [value], size
    floor = min(single_floor, 10.0)
    while True:
        lines, remaining = [], value
        while remaining:
            # Binary search keeps long, unbroken identifiers bounded too. Split
            # only between code points, and retain every original character.
            left, right = 0, len(remaining)
            while left < right:
                middle = (left + right + 1) // 2
                if width_of(remaining[:middle], size) <= region.width:
                    left = middle
                else:
                    right = middle - 1
            if left == 0:
                break
            cut = left
            if cut < len(remaining):
                boundary = remaining.rfind(" ", 0, cut)
                if boundary > 0:
                    cut = boundary + 1
            lines.append(remaining[:cut])
            remaining = remaining[cut:]
        _, ascent, descent = measure_text(asset, value, size)
        height = ascent + descent
        if not remaining and height * (1 + 1.1 * (len(lines) - 1)) <= region.height:
            return lines, size
        if size <= floor:
            raise ValueError("svg_template_dynamic_text_overflow")
        size = max(floor, size * .95)


def _set_wrapped_header(text, lines, asset, size, spacing, region, alignment):
    _, ascent, descent = measure_text(asset, "".join(lines), size)
    line_height = (ascent + descent) * 1.1
    top = region.y + (region.height - (ascent + descent + line_height * (len(lines) - 1))) / 2
    text.text = None
    text.set("font-size", str(size))
    text.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    for index, line in enumerate(lines):
        width = measure_text(asset, line, size)[0] + spacing * len(line)
        x = region.x + {"l": 0, "ctr": .5, "r": 1}[alignment] * (region.width - width)
        y = top + ascent + index * line_height
        if not _inside(FrameRect(x=x, y=y - ascent, width=width, height=ascent + descent), region, tolerance=.5):
            raise ValueError("svg_template_dynamic_text_overflow")
        span = etree.SubElement(text, f"{{{SVG_NS}}}tspan", id=f"{text.get('id')}-child-{index}",
                                x=str(x), y=str(y))
        span.text = line
    text.set("x", text[0].get("x"))
    text.set("y", text[0].get("y"))


def _adapt_path_data(data, scale, dx, dy):
    """Scale and move absolute ``M``/``L``/``A``/``Z`` path data (the frame's own preset paths)."""
    tokens = re.findall(r"[MLAZ]|-?\d+(?:\.\d+)?(?:e-?\d+)?", data)
    out, index = [], 0
    while index < len(tokens):
        command = tokens[index]
        index += 1
        if command not in "MLAZ" or len(command) != 1:
            raise ValueError("svg_template_adaptation_path_unsupported")
        arity = {"M": 2, "L": 2, "A": 7, "Z": 0}[command]
        values = [float(value) for value in tokens[index:index + arity]]
        if len(values) != arity:
            raise ValueError("svg_template_adaptation_path_unsupported")
        index += arity
        if command in "ML":
            values = [values[0] * scale + dx, values[1] * scale + dy]
        elif command == "A":
            values = [values[0] * scale, values[1] * scale, values[2], values[3], values[4],
                      values[5] * scale + dx, values[6] * scale + dy]
        out.append(command + " ".join(f"{value:.4f}".rstrip("0").rstrip(".") or "0" for value in values))
    return " ".join(out)


def _element_node(element, frame, values, *, require_dynamic):
    node = secure_xml(element.svg.encode(), part_name="frame-element.svg")
    if element.dynamic_key:
        key = element.dynamic_key
        if key == "governing" or element.header_field is not None and element.header_field.key == "governing":
            if key != "governing" or element.header_field is None or element.header_field.key != "governing":
                raise ValueError("svg_template_governing_selection_required")
            if key in values and len(str(values[key])) > 500:
                raise ValueError("svg_template_governing_overflow")
        if key not in values:
            if key == "subtitle":
                return svg_node("g", id=node.get("id"))
            if require_dynamic:
                raise ValueError("svg_template_dynamic_value_missing:" + key)
            return node
        if element.header_field is not None and element.header_field.hide_when_missing:
            from services.svg_templates.header_fields import field_dependencies

            dependencies = field_dependencies(element.header_field)
            if dependencies <= values.keys() and any(not str(values[field]).strip() for field in dependencies):
                return svg_node("g", id=node.get("id"))
        if element.header_typography is not None:
            from services.svg_templates.frame_header_typography import compose_reviewed_header
            return compose_reviewed_header(element, node, frame, values)
        texts = list(node.iter(f"{{{SVG_NS}}}text"))
        if len(texts) != 1:
            raise ValueError("svg_template_dynamic_text_invalid")
        text = texts[0]
        value = str(values[key])
        pattern = element.header_field.text_template if element.header_field is not None else None
        if key in OPTIONAL_HEADER_KEYS and not value.strip() and pattern is None:
            # A page without this header text draws nothing there.
            return svg_node("g", id=node.get("id"))
        if pattern is not None:
            from string import Formatter
            pattern_parts = list(Formatter().parse(pattern))
            fields = {field for _, field, _, _ in pattern_parts if field is not None}
            if not fields <= values.keys():
                raise ValueError("svg_template_header_value_missing")
            if element.header_field.hide_when_missing and any(
                    not str(values[field]).strip() for field in fields & OPTIONAL_HEADER_KEYS):
                # Hide the whole reviewed field, including its punctuation, when
                # an optional chapter/RFP value needed by that format is absent.
                return svg_node("g", id=node.get("id"))
            if not any(str(values[field]).strip() for field in fields):
                return svg_node("g", id=node.get("id"))

            class ReviewedHeaderFormatter(Formatter):
                def format_field(self, field_value, format_spec):
                    if format_spec:
                        try:
                            field_value = int(field_value)
                        except (TypeError, ValueError) as error:
                            raise ValueError("svg_template_dynamic_value_invalid") from error
                    return super().format_field(field_value, format_spec)

            value = ReviewedHeaderFormatter().vformat(pattern, (), values)
        if not value.strip() or len(value) > 2000 or "\n" in value:
            raise ValueError("svg_template_dynamic_value_invalid")
        asset = font_asset_for(frame.font_manifest, text.get("font-family"), int(text.get("font-weight", "400")))
        size = float(text.get("font-size"))
        spacing = float(text.get("letter-spacing", "0"))
        region = element.text_region or element.bounds
        if key in HEADER_TEXT_KEYS or element.header_field is not None:
            for child in list(text):
                text.remove(child)
            if element.header_field is not None and element.header_field.fit_policy == "shrink-wrap/v1":
                lines, size = _fit_reviewed_header(asset, value, size, spacing, region)
                if len(lines) > 1:
                    _set_wrapped_header(text, lines, asset, size, spacing, region, element.text_align)
                    return node
                width = measure_text(asset, value, size)[0] + spacing * len(value)
            else:
                value, size, width = _fit_header_text(asset, value, size, spacing, region.width,
                                                     truncate=element.header_field is None)
            text.set("font-size", str(size))
        else:
            width = measure_text(asset, value, size)[0] + spacing * len(value)
        _, ascent, descent = measure_text(asset, value, size)
        x, y = float(text.get("x")), float(text.get("y"))
        if element.text_align in {"l", "ctr", "r"}:
            x = region.x + {"l": 0, "ctr": .5, "r": 1}[element.text_align] * (region.width - width)
        text.set("x", str(x))
        measured = FrameRect(x=x, y=y - ascent, width=width, height=ascent + descent)
        if not _inside(measured, region, tolerance=.5):
            raise ValueError("svg_template_dynamic_text_overflow")
        text.text = value
    return node


def optional_band(frame, values):
    """Only the adjacent, exclusive backing plate of a hidden optional footer."""
    if (not values or values.get("_frame_policy") != "source-frame/v2"
            or "governing" not in values or str(values["governing"]).strip()):
        return None
    slots = [(i, e) for i, e in enumerate(frame.elements) if e.dynamic_key == "governing"]
    if len(slots) != 1:
        return None
    index, slot = slots[0]
    if (not index or slot.header_field is None or slot.header_field.key != "governing"
            or not slot.header_field.hide_when_missing):
        return None
    plate = frame.elements[index - 1]
    b, t, body = plate.bounds, slot.bounds, frame.body_region
    if (plate.kind != "rect" or plate.layer != slot.layer or plate.dynamic_key
            or b.y < body.y + body.height - .5 or not _inside(t, b, tolerance=.5)
            or t.width < .7 * b.width or t.height < .55 * b.height):
        return None
    if any(_intersects(b, e.bounds) and not _inside(b, e.bounds)
           for j, e in enumerate(frame.elements) if j not in (index - 1, index)):
        return None
    return plate


def effective_body_region(frame, values):
    plate = optional_band(frame, values)
    body = frame.body_region
    if plate is None:
        return body
    # Retain the original safety gap and never cross the bottom of the removed plate.
    gap = max(2, plate.bounds.y - body.y - body.height)
    end = plate.bounds.y + plate.bounds.height - gap
    if end <= body.y + body.height:
        return body
    extra = FrameRect(x=body.x, y=body.y + body.height, width=body.width,
                      height=end - (body.y + body.height))
    if any(_intersects(extra, e.bounds) for e in frame.elements
           if e.layer == "foreground" and e.element_id != plate.element_id and e.dynamic_key != "governing"):
        return body
    if any(_intersects(extra, box) for box in frame.forbidden_regions):
        return body
    return FrameRect(x=body.x, y=body.y, width=body.width, height=end - body.y)


def render_frame_groups(frame: SvgTemplateFrame, *, dynamic_values: dict | None = None,
                        require_dynamic: bool = True) -> tuple[etree._Element, etree._Element]:
    _verify_frame(frame)
    background = svg_node("g", id=BACKGROUND_ID)
    foreground = svg_node("g", id=FOREGROUND_ID)
    hidden = optional_band(frame, dynamic_values)
    for element in frame.elements:
        try:
            node = _element_node(element, frame, dynamic_values or {}, require_dynamic=require_dynamic)
        except ValueError as error:
            if element.dynamic_key == "governing" and str(error) == "svg_template_dynamic_text_overflow":
                raise ValueError("svg_template_governing_overflow") from error
            raise
        if hidden is not None and hidden.element_id == element.element_id:
            # Preserve element identity and fixed-text attestation order.
            node = svg_node("g", id=node.get("id"))
        (background if element.layer == "background" else foreground).append(
            node)
    return background, foreground


@font_validation_scope()
def verified_fixed_text(svg, canvas, frame: SvgTemplateFrame, dynamic_values: dict) -> set[str]:
    """Compare both layers and the unmodified root of compose_frame_svg."""
    from services.document_canvas import canvas_digest

    if canvas is None or canvas_digest(frame.source_canvas) != canvas_digest(canvas) or any(
        issue.severity == "blocked" for issue in frame.issues
    ):
        raise ValueError("svg_template_inline_frame_incompatible")
    if frame.fixed_glyph_preview is not None:
        # The inline renderer cannot authorize a fixed-glyph screen projection.
        raise ValueError("svg_template_inline_fixed_glyph_preview_unsupported")
    root = secure_xml(svg.encode(), part_name="studio.svg")
    expected = svg_node("svg", width=canvas.width_px, height=canvas.height_px,
                        viewBox=f"0 0 {canvas.width_px} {canvas.height_px}")
    body = svg_node("g", id=BODY_ID)
    if (root.tag != expected.tag or root.attrib != expected.attrib or len(root) != 3
            or root[1].tag != body.tag or root[1].attrib != body.attrib):
        raise ValueError("svg_template_inline_frame_structure_changed")
    layers = render_frame_groups(frame, dynamic_values=dynamic_values)
    # Serialize both layers standalone. Inclusive C14N introduces a spurious
    # empty default namespace on descendants when only one layer has a parent.
    if root.text or any(etree.tostring(actual) != etree.tostring(wanted)
                        for actual, wanted in zip((root[0], root[2]), layers, strict=True)):
        raise ValueError("svg_template_inline_frame_changed")
    # Only immutable frame text has its own approved typography. Do not
    # infer ownership from IDs or CSS supplied by the generated body.
    fixed = set()
    for layer, group in (("background", root[0]), ("foreground", root[2])):
        elements = (item for item in frame.elements if item.layer == layer)
        for item, node in zip(elements, group, strict=True):
            if item.dynamic_key is None:
                fixed.update(child for child in node.iter()
                             if child.tag in {f"{{{SVG_NS}}}text", f"{{{SVG_NS}}}tspan"})
    if any(not isinstance(node.tag, str) for node in root.iter()):
        raise ValueError("svg_template_frame_structure_changed")
    return {f"svg-{i}" for i, node in enumerate(root.iter()) if node in fixed}


@font_validation_scope()
def render_frame_svg(frame: SvgTemplateFrame, *, dynamic_values: dict | None = None) -> str:
    """Review candidate with original fixed text; no body or fidelity claim."""
    _verify_frame(frame)
    canvas = frame.source_canvas
    root = svg_node("svg", width=canvas.width_px, height=canvas.height_px,
                    viewBox=f"0 0 {canvas.width_px} {canvas.height_px}")
    root.extend(render_frame_groups(frame, dynamic_values=dynamic_values, require_dynamic=False))
    return etree.tostring(root, encoding="unicode")


def strip_template_furniture(svg: str) -> str:
    """The body of a composed template page, for showing a page back to its author.

    A repair prompt shows the model its previous page. Composed, that page also
    carries the frame: preserved decoration as base64 pictures (hundreds of KB)
    and svg-system-template IDs the body may not use. Shown as-is, repairs on the
    real proposal deck copied system IDs, appended stray text after the SVG or
    returned unrelated or empty bodies. Only the body group's children are kept,
    on the same canvas. Anything that is not a composed template page is
    returned unchanged.
    """
    try:
        root = secure_xml(svg.encode(), part_name="previous-page.svg")
    except Exception:
        return svg
    bodies = [child for child in root if child.get("id") == BODY_ID]
    if len(bodies) != 1:
        return svg
    page = svg_node("svg", **{key: root.get(key) for key in ("width", "height", "viewBox") if root.get(key)})
    for child in bodies[0]:
        page.append(deepcopy(child))
    return etree.tostring(page, encoding="unicode")


@font_validation_scope()
def compose_frame_svg(frame: SvgTemplateFrame | SvgTemplateFrameAdaptation, body_svg: str, *,
                      dynamic_values: dict, source_manifest: dict | None = None,
                      preserve_source_body: bool = False, body_font_manifest=None,
                      source_body_proof=None) -> str:
    """Compose a candidate. validate_body_paint must gate final publication."""
    if isinstance(frame, SvgTemplateFrameAdaptation):
        if artifact_digest(frame) != frame.digest:
            raise ValueError("svg_template_adaptation_digest_mismatch")
        frame = frame.frame
    _verify_frame(frame)
    resolve_font_manifest(frame.font_manifest)
    if any(issue.severity == "blocked" for issue in frame.issues):
        raise ValueError("svg_template_frame_unsupported")
    canvas = frame.source_canvas
    frame_proven_body = False
    if source_body_proof is not None:
        # This internal tuple carries the admitted manifest and exact body
        # receipt, not an author-controlled request to disable text validation.
        from services.svg_source_layout import verify_source_receipt
        from services.source_content.template_composition import FRAME_CONTENT

        manifest, page_index, receipt = source_body_proof
        proof = receipt.get(FRAME_CONTENT)
        if (not preserve_source_body or receipt.get("template_composition")
                or not isinstance(proof, dict) or proof.get("frame") != frame.model_dump(mode="json")
                or proof.get("page_context", {}).get("dynamic_values") != dynamic_values):
            raise ValueError("svg_source_frame_admission_mismatch")
        verify_source_receipt(body_svg, receipt, manifest, page_index)
        frame_proven_body = True
    validate_svg(body_svg, width=canvas.width_px, height=canvas.height_px,
                 allow_system_page_number=False, source_manifest=source_manifest,
                 _allow_textless_frame_review=frame_proven_body)
    body = secure_xml(body_svg.encode(), part_name="body.svg")
    from services.svg_templates.glyph_fallback import checked_superset, materialize_body_fallbacks
    fonts = (checked_superset(frame.font_manifest, body_font_manifest)
             if body_font_manifest is not None else frame.font_manifest)
    # A repair is shown its previous composed page, whose id-less nodes had become body-node-N,
    # and copies some of those ids onto a drawing whose nodes sit at other positions. Measured
    # 2026-11-04: a retry then got a generated id equal to a copied one, failed
    # svg_contract_invalid_id (duplicate) and the page fell back. A generated id skips taken ones.
    taken = {node.get("id") for node in body.iter() if node.get("id")}
    from services.svg_text_defaults import _inherited
    parents = {child: parent for parent in body.iter() for child in parent}
    for index, node in enumerate(body.iter()):
        node_id = node.get("id")
        if node_id and (node_id.startswith("svg-system-") or
                        (not preserve_source_body and not node_id.startswith("body-"))):
            # The detail is the repair hint of the next attempt (attempt_cause keeps only the code).
            raise ValueError(f"svg_template_body_namespace_required: id {node_id[:60]!r} must start with body-")
        if not node_id and not preserve_source_body:
            node_id, suffix = f"body-node-{index}", 0
            while node_id in taken:
                suffix += 1
                node_id = f"body-node-{index}-{suffix}"
            taken.add(node_id)
        if node_id:
            node.set("id", node_id)
        if etree.QName(node).localname in {"text", "tspan"}:
            family = _inherited(node, "font-family", parents, None)
            weight = _inherited(node, "font-weight", parents, "400")
            weight = {"normal": "400", "bold": "700"}.get(weight, weight)
            asset, error = None, None
            try:
                asset = font_asset_for(fonts, family or "", int(weight))
            except ValueError as missing:
                # A weight this page lacks, of a family it has: write the face the browser's font
                # matching draws for it anyway (frame_fonts.matched_font_asset), so the page, its
                # measurement and the PPTX agree. Measured 2026-11-04: 10 of 25 template covers (a
                # cover frame with only Pretendard 700) failed their first draft on regular-weight
                # text, and 3 fell back after the retry failed the same way.
                error = missing
                asset = (None if preserve_source_body else
                         matched_font_asset(fonts, family or "", weight))
                if asset is not None:
                    node.set("font-weight", str(asset.weight))
            if asset is None:
                # Measured 2026-11-04: a cover allowing only one bold face failed twice, because the
                # retry saw the bare code and left some texts without font-weight (read as 400).
                faces = ", ".join(sorted({f"{item.family} {item.weight}" for item in frame.font_manifest.assets}))
                raise ValueError(
                    f"svg_template_font_unavailable: a {etree.QName(node).localname} uses font-family"
                    f" {(family or '')[:60]!r} weight {str(weight)[:12]}; this page has only the faces {faces}."
                    " Give every text an explicit font-family and font-weight from these faces"
                    " (a text without font-weight is weight 400).") from error
    if body_font_manifest is not None:
        materialize_body_fallbacks(body, frame.font_manifest, fonts)
    # Validate direct runs and tails with their inherited faces, never a parent's
    # concatenated text against its font when a child has an explicit face.
    from services.svg_renderer import _template_manifest_materials
    _template_manifest_materials(fonts, etree.tostring(body, encoding="unicode"))
    root = svg_node("svg", width=canvas.width_px, height=canvas.height_px,
                    viewBox=f"0 0 {canvas.width_px} {canvas.height_px}")
    background, foreground = render_frame_groups(frame, dynamic_values=dynamic_values)
    content = svg_node("g", id=BODY_ID)
    for child in body:
        content.append(deepcopy(child))
    root.extend((background, content, foreground))
    result = etree.tostring(root, encoding="unicode")
    validate_svg(result, width=canvas.width_px, height=canvas.height_px, source_manifest=source_manifest,
                 trusted_furniture_images=trusted_frame_images(frame))
    return result


def validate_body_paint(frame: SvgTemplateFrame, bounds: tuple[FrameRect | dict, ...], *,
                        dynamic_values: dict | None = None) -> dict:
    """Only trusted browser measurements before foreground occlusion qualify."""
    _verify_frame(frame)
    boxes = tuple(FrameRect.model_validate(box) for box in bounds)
    if not boxes:
        raise ValueError("svg_template_body_measurement_missing")
    allowed = effective_body_region(frame, dynamic_values)
    if any(not _inside(box, allowed, tolerance=.5) for box in boxes):
        raise ValueError("svg_template_body_outside_allowed_region")
    if any(_intersects(box, reserved) for box in boxes for reserved in frame.forbidden_regions):
        raise ValueError("svg_template_body_intersects_reserved_region")
    return {"frame_digest": frame.digest, "body_bounds_digest": artifact_digest([b.model_dump() for b in boxes]),
            "body_region_verified": True}
