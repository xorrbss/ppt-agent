"""Reviewed text replaces semantic values, never guessed source character ranges."""
from __future__ import annotations

from string import Formatter
import re

from lxml import etree

from models.svg_template_frame import OPTIONAL_HEADER_KEYS
from services.source_content.security import secure_xml
from services.svg_templates.frame_fonts import artifact_digest, font_asset_for, measure_text

S = "http://www.w3.org/2000/svg"
_STYLE = ("font-family", "font-weight", "font-size", "fill", "letter-spacing")


def dynamic_source_identity(key, source_part, source_shape_id, source_xml_digest):
    return {"key": key, "source_part": source_part, "source_shape_id": source_shape_id,
            "source_xml_digest": source_xml_digest}


def dynamic_element_id(identity):
    return "svg-system-template-d-" + artifact_digest(identity)[7:]


def validate_dynamic_element_id(element_id, identity):
    if (not isinstance(element_id, str) or re.fullmatch(
            r"svg-system-template-d-[0-9a-f]{64}", element_id) is None
            or element_id != dynamic_element_id(identity)):
        raise ValueError("svg_template_native_layout_binding_mismatch")


def _inventory(element, node):
    texts = list(node.iter(f"{{{S}}}text"))
    paragraphs = element.header_typography.paragraphs
    if len(texts) != len(paragraphs):
        raise ValueError("svg_template_header_run_inventory_mismatch")
    result = []
    for text, paragraph in zip(texts, paragraphs, strict=True):
        runs = [text, *text]
        if (len(runs) != paragraph.run_count or any(
                child.tag != f"{{{S}}}tspan" or len(child) for child in text)):
            raise ValueError("svg_template_header_run_inventory_mismatch")
        result.append([(run, tuple(run.get(key, text.get(key, "0" if key == "letter-spacing" else ""))
                                  for key in _STYLE)) for run in runs])
    return result


def validate_header_typography(element):
    if element.header_typography is None:
        return
    if element.dynamic_key is None or element.header_field is None or element.header_field.key == "fixed":
        raise ValueError("svg_template_header_run_inventory_mismatch")
    node = secure_xml(element.svg.encode(), part_name="reviewed-header.svg")
    runs = _inventory(element, node)
    patterns = element.header_field.run_templates
    if patterns is not None:
        if len(patterns) != sum(len(paragraph) for paragraph in runs):
            raise ValueError("svg_template_header_run_inventory_mismatch")
        return
    styles = {style for paragraph in runs for _, style in paragraph}
    layouts = {tuple((key, value) for key, value in paragraph.model_dump().items() if key != "run_count")
               for paragraph in element.header_typography.paragraphs}
    if len(styles) != 1 or len(layouts) != 1:
        raise ValueError("svg_template_header_run_template_required")


class _HeaderFormatter(Formatter):
    def format_field(self, value, format_spec):
        if format_spec:
            try:
                value = int(value)
            except (TypeError, ValueError) as error:
                raise ValueError("svg_template_dynamic_value_invalid") from error
        return super().format_field(value, format_spec)


def _values(patterns, values, hide):
    fields = {field for pattern in patterns for _, field, _, _ in Formatter().parse(pattern) if field is not None}
    if not fields <= values.keys():
        raise ValueError("svg_template_header_value_missing")
    if hide and fields == {"chapter_number", "chapter_title", "section_number", "breadcrumb"}:
        # A standalone breadcrumb already contains the chapter. When a rich
        # path has dedicated chapter and number runs, only the leaf belongs
        # in its last run. Never split an arbitrary source label on punctuation.
        chapter = str(values["chapter_title"]).strip()
        leaf = str(values["breadcrumb"]).strip()
        number = str(values["section_number"]).strip()
        title = str(values.get("title") or "").strip()
        if not number or not chapter or not leaf or leaf == chapter:
            return None
        if title and leaf == f"{chapter} › {title}":
            leaf = re.sub(r"^" + re.escape(number) + r"(?:\.(?!\d)|\)|\s)\s*", "", title, count=1)
        elif leaf.startswith(chapter + " › "):
            return None
        if not leaf or leaf == chapter:
            return None
        values = {**values, "breadcrumb": leaf}
    if (hide and any(not str(values[field]).strip() for field in fields & OPTIONAL_HEADER_KEYS)
            or not any(str(values[field]).strip() for field in fields)):
        return None
    result = [_HeaderFormatter().vformat(pattern, (), values) for pattern in patterns]
    if any("\n" in text or "\r" in text or "\t" in text for text in result) or sum(map(len, result)) > 2000:
        raise ValueError("svg_template_dynamic_value_invalid")
    return result


def _height(paragraph, natural):
    return paragraph.line_height if paragraph.line_height is not None else natural * paragraph.line_spacing


def _wrap(value, width_of, width):
    lines, remaining = [], value
    while remaining:
        left, right = 0, len(remaining)
        while left < right:
            middle = (left + right + 1) // 2
            if width_of(remaining[:middle]) <= width:
                left = middle
            else:
                right = middle - 1
        if not left:
            return None
        cut = left
        if cut < len(remaining):
            boundary = remaining.rfind(" ", 0, cut)
            if boundary > 0:
                cut = boundary + 1
        lines.append(remaining[:cut])
        remaining = remaining[cut:]
    return lines


def compose_reviewed_header(element, node, frame, values):
    validate_header_typography(element)
    inventory = _inventory(element, node)
    field = element.header_field
    if element.dynamic_key == "governing" or field.key == "governing":
        if element.dynamic_key != "governing" or field.key != "governing":
            raise ValueError("svg_template_governing_selection_required")
        if len(str(values.get("governing", ""))) > 500:
            raise ValueError("svg_template_governing_overflow")
    rich = field.run_templates is not None
    patterns = field.run_templates if rich else (field.text_template or "{" + field.key + "}",)
    replacements = _values(patterns, values, field.hide_when_missing)
    if replacements is None:
        return etree.Element(f"{{{S}}}g", id=node.get("id"))
    if not "".join(replacements).strip():
        raise ValueError("svg_template_dynamic_value_invalid")
    region = element.text_region or element.bounds
    typography = element.header_typography
    prepared = [[(run, style, font_asset_for(frame.font_manifest, style[0], int(style[1])),
                  float(style[2]), float(style[4])) for run, style in paragraph] for paragraph in inventory]
    factor, floor = 1.0, min(.6, 10 / max(item[3] for paragraph in prepared for item in paragraph))
    while True:
        lines, cursor = [], 0
        if rich:
            for paragraph, layout in zip(prepared, typography.paragraphs, strict=True):
                parts = []
                for run, style, asset, size, spacing in paragraph:
                    value = replacements[cursor]
                    cursor += 1
                    width, ascent, descent = measure_text(asset, value, size * factor)
                    parts.append((run, value, size * factor, width + spacing * len(value), ascent, descent))
                natural = max(part[4] + part[5] for part in parts)
                lines.append((parts, layout, natural, _height(layout, natural)))
        else:
            run, _style, asset, size, spacing = prepared[0][0]
            layout = typography.paragraphs[0]
            def width_of(value):
                return measure_text(asset, value, size * factor)[0] + spacing * len(value)
            wrapped = _wrap(replacements[0], width_of, region.width)
            if wrapped is not None:
                for value in wrapped:
                    width, ascent, descent = measure_text(asset, value, size * factor)
                    natural = ascent + descent
                    lines.append(([(run, value, size * factor, width + spacing * len(value), ascent, descent)],
                                  layout, natural, _height(layout, natural)))
        total = sum(line[3] for line in lines) + sum(
            lines[index - 1][1].space_after + line[1].space_before for index, line in enumerate(lines) if index)
        fits = bool(lines) and total <= region.height + .1 and all(
            sum(part[3] for part in parts) <= region.width + typography.paragraphs[0].offset - layout.offset + .1
            and natural <= region.height + .1 for parts, layout, natural, _ in lines)
        if fits:
            break
        if factor <= floor:
            raise ValueError("svg_template_dynamic_text_overflow")
        factor = max(floor, factor * .95)
    # Preserve inherited run styles; only reviewed values, font size and positions change.
    texts = list(node.iter(f"{{{S}}}text"))
    if not rich:
        text = texts[0]
        for child in list(text):
            text.remove(child)
        for other in texts[1:]:
            other.getparent().remove(other)
        text.text = None
        text.set("font-size", str(prepared[0][0][3] * factor))
        text.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    y = region.y + {"t": 0, "ctr": .5, "b": 1}[typography.anchor] * (region.height - total)
    previous = None
    for index, (parts, layout, natural, height) in enumerate(lines):
        if previous is not None:
            y += previous.space_after + layout.space_before
        width = sum(part[3] for part in parts)
        offset = layout.offset - typography.paragraphs[0].offset
        x = region.x + offset + {"l": 0, "ctr": .5, "r": 1}[layout.alignment] * (region.width - offset - width)
        baseline = y + max(0, height - natural) + max(part[4] for part in parts)
        if baseline + max(part[5] for part in parts) > region.y + region.height + .5:
            raise ValueError("svg_template_dynamic_text_overflow")
        if rich:
            text = parts[0][0]
            text.set("x", str(x)); text.set("y", str(baseline))
            text.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
            for run, value, size, *_ in parts:
                run.text = value
                run.set("font-size", str(size))
        else:
            line_id = "svg-system-template-line-" + artifact_digest({"parent": text.get("id"), "line": index})[7:]
            span = etree.SubElement(text, f"{{{S}}}tspan", id=line_id, x=str(x), y=str(baseline))
            span.text = parts[0][1]
            if index == 0:
                text.set("x", str(x)); text.set("y", str(baseline))
        y += height
        previous = layout
    return node
