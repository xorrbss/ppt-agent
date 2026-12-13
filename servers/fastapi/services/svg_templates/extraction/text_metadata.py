"""Resolve DrawingML text metrics without retaining the source text."""

from __future__ import annotations

from math import isfinite
import re

from lxml import etree

from services.source_content.pptx_extraction_constants import NS
from services.svg_templates.frame_fonts import named_family_weight


_A = "{" + NS["a"] + "}"
_RUN_TAGS = {_A + "r", _A + "fld", _A + "br"}
_ALIGNMENT = {"l": "left", "ctr": "center", "r": "right", "just": "justify", "justLow": "justify"}
_ANCHOR = {"t": "top", "ctr": "middle", "b": "bottom"}


def _run_style(context, shape, part, resolved, properties, scale, style, issues):
    size = resolved.get("sizePt")
    if size and isfinite(size) and size > 0 and 0 < scale <= 1:
        style["font_size"] = round(size * scale * 12700 / context.scale, 4)
    else:
        issues.append("font_size_unresolved")
    family = resolved.get("fontFamily")
    bold = bool(resolved.get("bold"))
    weight = 700 if bold else 400
    if family:
        substitution = context.font_substitutions.get(family.casefold())
        if substitution is not None:
            family = substitution.target_family
            weight = context.substitute_weight(substitution, bold)
        else:
            weight = named_family_weight(family, weight, context.font_manifest.assets)
    if family and re.fullmatch(r"[\w @()+\-]{1,100}", family):
        style["font_family"] = family
    else:
        issues.append("font_family_unresolved")
    style["font_weight"] = weight
    if resolved.get("italic"):
        style["italic"] = True
    for prop in properties:
        if prop is None:
            continue
        for paint in prop:
            if paint.tag == f"{{{NS['a']}}}solidFill":
                color = resolved.get("color")
                # The resolver returns the base sRGB literal before tint/shade transforms.
                if color and re.fullmatch(r"#?[0-9a-fA-F]{6}", color) and len(paint[0]) == 0:
                    style["text_color"] = "#" + color.lstrip("#").upper()
                else:
                    style["text_color"] = context.color(paint, part)
                return
            if isinstance(paint.tag, str) and etree.QName(paint).localname.endswith("Fill"):
                issues.append("text_fill_unsupported")
                return
    font_color = shape.find("p:style/a:fontRef/*", NS)
    if font_color is not None:
        style["text_color"] = context.color(font_color, part)
    else:
        issues.append("text_color_unresolved")


def _spacing(properties, scale, issues):
    for prop in properties:
        if prop is not None and prop.get("spc") is not None:
            try:
                # Character spacing is in hundredths of a point.
                return round(int(prop.get("spc")) * 127 / scale, 4)
            except (ValueError, OverflowError):
                issues.append("text_spacing_unresolved")
                break
    return 0.0


def _paragraph(layout, runs, point_px, line_scale, em, issues):
    align = _ALIGNMENT.get(layout.get("alignment") or "l")
    if align is None:
        issues.append("text_alignment_unsupported")

    def gap(name):
        pt = layout.get(name + "Pt")
        if pt is not None:
            return round(pt * point_px, 4)
        return round((layout.get(name + "Pct") or 0) * em / 100, 4)

    line_pt = layout.get("lineSpacingPt")
    line_pct = layout.get("lineSpacingPct")
    if (line_pt is not None and line_pt <= 0) or (line_pct is not None and line_pct <= 0):
        issues.append("text_line_spacing_unsupported")
        line_pt = line_pct = None
    multiplier = line_pct / 100 if line_pct is not None else 1.0
    result = {
        "align": align or "left",
        "line_spacing": 1.0 if line_pt is not None else round(multiplier * line_scale, 6),
        "before": gap("spaceBefore"),
        "after": gap("spaceAfter"),
        "length": sum(run["length"] for run in runs),
        "runs": runs,
    }
    if line_pt is not None:
        result["line_px"] = round(line_pt * point_px * line_scale, 4)
    return result


def read_text_metadata(context, shape, part, item):
    """Keep run lengths in the same order as objects._paragraph_text."""
    issues = []
    text = context.typography.shape_context(shape, part_name=part)
    body = text.text_body_layout(shape)
    anchor = _ANCHOR.get(body["anchor"])
    if anchor is None:
        issues.append("text_anchor_unsupported")
    if body["wrap"] not in {"none", "square"}:
        issues.append("text_wrap_unsupported")
    if body["vertical"] != "horz" or body["rotationDegrees"]:
        issues.append("text_orientation_unsupported")

    font_scale = line_scale = 1.0
    if body.get("autoFit") == "normal":
        if body.get("fontScalePct") is not None:
            font_scale = body["fontScalePct"] / 100
        line_scale -= (body.get("lineSpaceReductionPct") or 0) / 100
        if not 0 < line_scale <= 1:
            issues.append("text_line_spacing_unsupported")
            line_scale = 1.0

    point_px = 12700 / context.scale
    paragraphs = []
    sampled = False
    for paragraph in shape.iterfind("p:txBody/a:p", NS):
        runs = []
        inherited = tuple(text._paragraph_chain(paragraph))
        for run in paragraph:
            if run.tag not in _RUN_TAGS:
                continue
            value = "\n" if run.tag == _A + "br" else run.findtext("a:t", "", NS) or ""
            properties = (run.find("a:rPr", NS), *inherited)
            style = {}
            try:
                resolved = text.run_style(run, paragraph)
                _run_style(context, shape, part, resolved, properties, font_scale, style, issues)
            except (ValueError, TypeError, OverflowError, IndexError, RecursionError, SyntaxError):
                issues.append("text_style_unresolved")
            if not sampled and value.strip():
                item["style"].update(style)
                sampled = True
            style.pop("italic", None)
            runs.append({
                "length": len(value),
                **style,
                "spacing": _spacing(properties, context.scale, issues),
            })

        layout = text.paragraph_layout(paragraph)
        # Resolve percentage gaps against the largest scaled em, including empty marks.
        em = max((run.get("font_size", 0) for run in runs), default=0)
        if not em and (layout.get("spaceBeforePct") or layout.get("spaceAfterPct")):
            em = (text.mark_style(paragraph).get("sizePt") or 0) * point_px * font_scale
            if not em:
                issues.append("text_spacing_unresolved")
        paragraphs.append(_paragraph(layout, runs, point_px, line_scale, em, issues))

    item["issues"].extend(dict.fromkeys(issues))
    item["typography"] = {
        "anchor": anchor or "top",
        "wrap": body["wrap"] != "none",
        "insets": [
            round(body["margin" + side + "Emu"] / context.scale, 4)
            for side in ("Left", "Top", "Right", "Bottom")
        ],
        "paragraphs": paragraphs,
    }
