"""Source facts a LOCAL design review needs, without the producer's render metadata.

A source-restyle deck keeps every page's original source unit as JSON in
``ctx.quality_review_contents``. That raw form feeds the recovery binding and
the review input digests, so it never changes here. Sent to the reviewer
as-is, though, it is mostly per-run fonts, colours, EMU geometry, offsets and
producer hashes (about 105k characters per page on a real 35-page deck),
none of which a design reviewer looking at the rendered page can use.

``project_source_unit`` keeps the meaning a reviewer judges against: block
identity, kind, role and order; every visible text with its paragraph,
bullet and level structure; table cell matrices with merges; chart type,
categories, series, titles and axis facts; image identity, occurrence and
alt text; connector attachments and any non-trivial comparison projection.
A field is dropped only when it has the producer's known type; anything
unknown is kept, and a unit that is not a valid source unit is returned
unchanged. The result is deterministic for a given input.

The pure validators below are shared with the GLOBAL wire projection in
``vision_advisory_prompt._global_source_context``. Under a v8 quality plan that
projection (``source-relations/v4``) sends each GLOBAL page this same unit
projection and drops the per-page render contracts, fixed authoring guidance and
digests with the ``global_*`` helpers here; earlier plans keep ``source-relations/v3``.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any

LOCAL_SOURCE_PROJECTION_REVISION = "local-source-review/v1"

LOCAL_SOURCE_PROJECTION_RULES = (
    " Each page.content is the original source unit in review projection " + LOCAL_SOURCE_PROJECTION_REVISION
    + ": block identity, kind, role and order, every source text with bullet and level structure, table cell "
    "matrices with merges, chart values and titles, image identities and connector relations. Original fonts, "
    "colours, sizes, geometry, text offsets and producer hashes are deliberately omitted; their absence is not "
    "missing source content and is no evidence about the original styling.")

_ALIGNMENTS = frozenset({"l", "ctr", "r", "just", "justLow", "dist", "thaiDist"})
_TRIVIAL_COMPARISON = {"unicodeForm": "NFC", "lineEnding": "LF"}
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


def finite_number(value) -> bool:
    try:
        return type(value) in {int, float} and math.isfinite(value)
    except OverflowError:
        return False


def known_run_styles(styles, runs) -> bool:
    """Exactly the producer's per-run style records, one per run."""
    required = {"sizePt", "bold", "italic", "color", "fontFamily"}
    positions = {"sourceParagraphIndex", "sourceRunIndex", "sourceFlatRunIndex", "textStart", "textEnd"}
    return isinstance(styles, list) and len(styles) == len(runs) and all(
        isinstance(style, dict) and set(style) == required | positions
        and (style["sizePt"] is None or finite_number(style["sizePt"]) and style["sizePt"] > 0)
        and type(style["bold"]) is bool and type(style["italic"]) is bool
        and (style["color"] is None or isinstance(style["color"], str)
             and re.fullmatch(r"#[0-9A-Fa-f]{6}", style["color"]) is not None)
        and (style["fontFamily"] is None or isinstance(style["fontFamily"], str))
        and all(type(style[key]) is int and style[key] >= 0 for key in positions - {"sourceRunIndex"})
        and (style["sourceRunIndex"] is None or type(style["sourceRunIndex"]) is int and style[
            "sourceRunIndex"] >= 0)
        and style["textEnd"] >= style["textStart"]
        for style in styles)


def known_body_layout(layout) -> bool:
    """Exactly the producer's text-body insets and fitting flags."""
    margins = {"marginLeftEmu", "marginRightEmu", "marginTopEmu", "marginBottomEmu"}
    optional_numbers = {"rotationDegrees", "fontScalePct", "lineSpaceReductionPct"}
    return (isinstance(layout, dict)
        and set(layout) == margins | optional_numbers | {"anchor", "wrap", "vertical", "upright", "autoFit"}
        and all(type(layout[key]) is int for key in margins)
        and all(layout[key] is None or finite_number(layout[key]) for key in optional_numbers)
        and isinstance(layout["anchor"], str) and layout["anchor"] in {"t", "ctr", "b", "just", "dist"}
        and isinstance(layout["wrap"], str) and layout["wrap"] in {"none", "square"}
        and isinstance(layout["vertical"], str) and layout["vertical"] in {
            "horz", "vert", "vert270", "wordArtVert", "eaVert", "mongolianVert", "wordArtVertRtl"}
        and type(layout["upright"]) is bool
        and (layout["autoFit"] is None or isinstance(layout["autoFit"], str)
             and layout["autoFit"] in {"none", "normal", "shape"}))


def native_geometry(value) -> bool:
    """Exactly the producer's resolved EMU frame and its provenance."""
    required = {"x", "y", "cx", "cy", "source", "sources"}
    optional = {"sourceBlockId", "rotationDegrees", "flipH", "flipV"}
    provenance = {"slide", "layout", "master", "group"}
    return (isinstance(value, dict) and required <= set(value) <= required | optional
        and all(type(value[key]) is int for key in ("x", "y", "cx", "cy"))
        and value["cx"] >= 0 and value["cy"] >= 0
        and isinstance(value["source"], str) and value["source"] in provenance | {"mixed"}
        and isinstance(value["sources"], dict)
        and {"x", "y", "cx", "cy"} <= set(value["sources"]) <= {"x", "y", "cx", "cy", "rotationDegrees",
            "flipH", "flipV"}
        and all(isinstance(source, str) and source in provenance for source in value["sources"].values())
        and ("sourceBlockId" not in value or isinstance(value["sourceBlockId"], str))
        and ("rotationDegrees" not in value or finite_number(value["rotationDegrees"]))
        and all(key not in value or type(value[key]) is bool for key in ("flipH", "flipV")))


def _index(value) -> bool:
    return value is None or type(value) is int and value >= 0


def _optional_text(value) -> bool:
    return value is None or isinstance(value, str)


# Producer fields of a shape payload and when each one is known render noise.
_SOURCE_FIELDS = {
    "shapeId": lambda value: isinstance(value, str),
    "sourceSlideIndex": _index,
    "sourceShapeIndex": _index,
    "shapeName": _optional_text,
    "placeholderIdx": lambda value: value is None or type(value) is int,
    "placeholderType": lambda value: value is None,
    "geometry": lambda value: value == {} or native_geometry(value),
}

_PARAGRAPH_FIELDS = {
    "sourceParagraphIndex": _index,
    "textStart": _index,
    "textEnd": _index,
    "alignment": lambda value: value is None or isinstance(value, str) and value in _ALIGNMENTS,
    **{key: lambda value: value is None or finite_number(value) for key in (
        "marginLeftEmu", "indentEmu", "spaceBeforePt", "spaceBeforePct", "spaceAfterPt", "spaceAfterPct",
        "lineSpacingPct", "lineSpacingPt")},
    "bullet": lambda value: value is False,
    "level": lambda value: value == 0 and type(value) is int,
    "bulletFontFamily": _optional_text,
    "bulletFontFollowsText": lambda value: type(value) is bool,
    "bulletImageDataUri": lambda value: value is None or isinstance(value, str) and value.startswith("data:"),
    "bulletImageDigest": _optional_text,
    "bulletImageRelationshipId": _optional_text,
    **{key: lambda value: value is None for key in (
        "bulletKind", "bulletChar", "bulletAutoNumType", "bulletStartAt")},
}


def _drop_known(value: dict, fields: dict) -> dict:
    return {key: item for key, item in value.items() if not (key in fields and fields[key](item))}


def _runs_match(value: dict) -> bool:
    runs = value.get("runs")
    return (isinstance(value.get("text"), str) and isinstance(runs, list)
            and all(isinstance(run, str) for run in runs) and "".join(runs) == value["text"])


def _text_body(value: dict, fields: dict) -> dict:
    """Text and its paragraph structure; run copies only when proven equal."""
    if not _runs_match(value):
        return _drop_known(value, fields)
    result = {key: item for key, item in value.items() if key != "runs"}
    if "runStyles" in value and known_run_styles(value["runStyles"], value["runs"]):
        result.pop("runStyles")
    if "textBody" in value and known_body_layout(value["textBody"]):
        result.pop("textBody")
    if "dominantSizePt" in value and (value["dominantSizePt"] is None or finite_number(value["dominantSizePt"])):
        result.pop("dominantSizePt")
    result = _drop_known(result, fields)
    paragraphs = value.get("paragraphs")
    if isinstance(paragraphs, list) and all(isinstance(paragraph, dict) for paragraph in paragraphs):
        projected = [_text_body(paragraph, _PARAGRAPH_FIELDS) for paragraph in paragraphs]
        texts = [paragraph.get("text") for paragraph in paragraphs]
        joined = (all(isinstance(text, str) for text in texts)
                  and "\n".join(texts) == value["text"])
        if joined and all(set(paragraph) == {"text"} for paragraph in projected):
            result.pop("paragraphs")  # Plain lines: the text already holds them in order.
        elif joined:
            result.pop("text")
            result["paragraphs"] = projected
        else:
            result["paragraphs"] = projected
    return result


_CELL_FIELDS = {
    **_PARAGRAPH_FIELDS,
    "sourceCellId": _optional_text,
    "gridSpan": lambda value: value == 1 and type(value) is int,
    "rowSpan": lambda value: value == 1 and type(value) is int,
    "hMerge": lambda value: value is False,
    "vMerge": lambda value: value is False,
    "mergeCovered": lambda value: value is False,
}


def _table(payload: dict) -> dict:
    rows = payload.get("rows")
    if not (isinstance(rows, list) and all(isinstance(row, list) and all(isinstance(cell, dict) for cell in row)
                                           for row in rows)):
        return _drop_known(payload, _SOURCE_FIELDS)
    cells = [[cell.get("text") for cell in row] for row in rows]
    details = []
    for row_index, row in enumerate(rows):
        for column_index, cell in enumerate(row):
            projected = _text_body(cell, _CELL_FIELDS)
            if projected.get("mergeCovered") is not True and projected.get("mergeOrigin") == {
                    "row": cell.get("row"), "column": cell.get("column")}:
                projected.pop("mergeOrigin")  # An origin names itself.
            projected.pop("text", None)  # Exactly cells[row][column].
            row_value, column_value = projected.pop("row", row_index), projected.pop("column", column_index)
            if projected:
                details.append({"row": row_value, "column": column_value, **projected})
            elif (row_value, column_value) != (row_index, column_index):
                details.append({"row": row_value, "column": column_value})
    result = {key: value for key, value in _drop_known(payload, _SOURCE_FIELDS).items()
              if key not in {"rows", "cells"}}
    result["cells"] = cells
    if payload.get("cells") not in (None, cells):
        result["sourceCells"] = payload["cells"]
    if details:
        result["cellDetails"] = details
    for key in ("columnWidthsEmu", "rowHeightsEmu"):
        values = result.get(key)
        if isinstance(values, list) and all(type(value) is int and value >= 0 for value in values):
            result.pop(key)
    return result


def _chart(payload: dict) -> dict:
    result = _drop_known(payload, _SOURCE_FIELDS)
    for key in ("values", "formulas"):  # Raw cache strings and workbook references of the series below.
        if isinstance(result.get(key), list) and all(isinstance(item, str) for item in result[key]):
            result.pop(key)
    if isinstance(result.get("sourcePart"), str):
        result.pop("sourcePart")
    native = result.get("nativeSource")
    if isinstance(native, dict) and native.get("version") == "pptx-native-chart-facts/v1":
        facts = {}
        if isinstance(native.get("title"), str) and native["title"]:
            facts["title"] = native["title"]
        if isinstance(native.get("grouping"), str):
            facts["grouping"] = native["grouping"]
        axes = native.get("axes")
        if isinstance(axes, list) and all(isinstance(axis, dict) for axis in axes):
            facts["axes"] = [{key: value for key, value in axis.items()
                              if key == "kind" or key == "title" and value
                              or key == "numberFormat" and value != "General"
                              or key == "orientation" and value not in {None, "minMax"}
                              or key in {"minimum", "maximum", "logBase", "displayUnits", "customUnits"}
                              and value is not None} for axis in axes]
        result["nativeSource"] = facts
    return result


def _image(payload: dict) -> dict:
    result = _drop_known(payload, _SOURCE_FIELDS)
    asset, digest = result.get("assetId"), result.get("contentDigest")
    if (isinstance(asset, str) and isinstance(digest, str) and _DIGEST.fullmatch(digest)
            and asset == "scma_" + digest.removeprefix("sha256:")):
        result.pop("contentDigest")  # The asset ID is this same media digest.
    if type(result.get("sizeBytes")) is int:
        result.pop("sizeBytes")
    crop = result.get("crop")
    if isinstance(crop, dict) and all(finite_number(value) for value in crop.values()):
        result.pop("crop")
    if isinstance(result.get("colorTransforms"), list):
        result.pop("colorTransforms")
    cropped = result.get("croppedFrom")
    if isinstance(cropped, dict) and set(cropped) == {"contentDigest", "crop"}:
        result.pop("croppedFrom")
    transformed = result.get("colorTransformedFrom")
    if isinstance(transformed, dict) and set(transformed) == {"contentDigest", "colorTransforms"}:
        result.pop("colorTransformedFrom")  # Appearance is already sealed into the image asset.
    return result


def _shape(payload: dict) -> dict:
    result = _drop_known(payload, _SOURCE_FIELDS)
    if isinstance(result.get("customGeometry"), dict):
        result.pop("customGeometry")
        result["customGeometry"] = True
    if result.get("preset", object()) is None:
        result.pop("preset")
    return result


_PAYLOADS = {
    "text": lambda payload: _text_body(payload, _SOURCE_FIELDS),
    "source_note": lambda payload: _text_body(payload, _SOURCE_FIELDS),
    "table": _table,
    "chart": _chart,
    "image": _image,
    "shape": _shape,
}


def _block(block: dict) -> dict:
    result = {key: value for key, value in block.items()
              if key not in {"payload", "content_digest", "native_candidate", "fallback_asset_id",
                             "comparison_projection"}}
    payload = _PAYLOADS[block["kind"]](dict(block["payload"]))
    if payload:
        result["payload"] = payload
    if block.get("comparison_projection") not in (None, _TRIVIAL_COMPARISON):
        result["comparison_projection"] = block["comparison_projection"]
    if block.get("fallback_asset_id") is not None:
        result["fallback_asset_id"] = block["fallback_asset_id"]
    for key in ("content_digest", "native_candidate"):
        value = block.get(key)
        if key in block and not (key == "content_digest" and isinstance(value, str) and _DIGEST.fullmatch(value)
                                 or key == "native_candidate" and type(value) is bool):
            result[key] = value
    return result


def project_source_unit(content: Any) -> Any:
    """The review projection of one raw source unit JSON string, else the input itself."""
    if not isinstance(content, str):
        return content
    try:
        source = json.loads(content)
        if not isinstance(source, dict) or not isinstance(source.get("blocks"), list):
            return content
        from services.source_content.contracts import SourceContentUnit
        SourceContentUnit.model_validate(source)
    except (ValueError, TypeError):
        return content
    return {**source, "blocks": [_block(block) for block in source["blocks"]]}


def local_source_review_context(context: dict) -> dict:
    """Project each LOCAL page's source unit; every other scope and field is unchanged.

    Apply after any recursive key filtering of the context: source IDs such as
    a connector's ``stCxn.id`` live inside the projected content.
    """
    pages = context.get("pages")
    if context.get("reviewScope") != "local" or not isinstance(pages, list):
        return context
    projected, applied = [], False
    for page in pages:
        if isinstance(page, dict) and "content" in page:
            content = project_source_unit(page["content"])
            if content is not page["content"]:
                applied = True
                page = {**page, "content": content}
        projected.append(page)
    if not applied:
        return context
    return {**context, "pages": projected, "sourceContentProjection": LOCAL_SOURCE_PROJECTION_REVISION}


#: GLOBAL wire projection of a plan that seals ``global_wire_projection`` (plan v8).
#: Earlier plans keep ``source-relations/v3`` byte for byte.
GLOBAL_SOURCE_PROJECTION_REVISION = "source-relations/v4"

GLOBAL_SOURCE_PROJECTION_RULES = (
    " Under global wire projection " + GLOBAL_SOURCE_PROJECTION_REVISION + " each page.content is the original "
    "source unit in review projection " + LOCAL_SOURCE_PROJECTION_REVISION + ": block identity, kind, role and "
    "order, every source text with bullet and level structure, table cell matrices with merges, chart values and "
    "titles, image identities and connector relations. Producer shape names and indices, fonts, sizes, geometry, "
    "offsets and hashes are omitted. preservation keeps its verified binding counts and native object relations "
    "without the deck-wide canvas, font and chart contracts; visualIntent keeps levels, focal text and repetition "
    "facts without its fixed authoring guidance; rendered and source digests are omitted. None of these absences "
    "is missing source content or evidence about the deck.")

_HEX_DIGEST = re.compile(r"(?:sha256:)?[0-9a-f]{64}")

# The fixed advice texts ``drivers/svg/visual_intent`` writes for each density
# level, reading-flow intent and source evidence block. They are authoring
# guidance derived from the level or intent the projection keeps.
_DENSITY_GUIDANCE = {
    "dense": "Use deliberate hierarchy and meaningful groups; expand available space before reducing readable type.",
    "sparse": "Give the main message visual weight and whitespace without adding unsupported material.",
    "balanced": "Balance emphasis and supporting detail with readable type and whitespace.",
}
_FLOW_GUIDANCE = {
    "comparison": "Make the source comparison dimensions easy to align and inspect.",
    "ordered_sequence": "Keep the explicitly ordered source sequence legible; connect only supported steps.",
    "data_relationships": "Preserve table labels, row/column associations and every requested value.",
    "message_and_evidence": "Lead with the source message, then arrange its supporting evidence for a clear "
                            "reading order.",
}
_EVIDENCE_SEMANTICS = (
    "Exact source evidence, not a summary, a claim ranking or a layout plan. Choose the focal message and relative "
    "importance from these facts and user instructions; preserve required original titles and wording. Relationship "
    "keywords are advisory cues, never proof of a connection or permission to add one.")


def known_shape_geometry_binding(binding) -> bool:
    """A verified shape binding whose only extra field is its custom geometry digest."""
    return (isinstance(binding, dict) and set(binding) == {"source_id", "kind", "element_id", "geometry_digest"}
            and binding["kind"] == "shape"
            and all(isinstance(binding[key], str) for key in ("source_id", "element_id"))
            and isinstance(binding["geometry_digest"], str) and _HEX_DIGEST.fullmatch(binding["geometry_digest"])
            is not None)


def global_preservation(preservation):
    """Drop the deck-wide render contracts each page repeats, when of the producer's type.

    Apply after the GLOBAL binding projection. The style carries the canvas; the
    font floor, font profile and chart contract are local gate inputs, identical
    on every page of a deck. Native table, chart and group relations are kept.
    """
    if not isinstance(preservation, dict):
        return preservation
    result = dict(preservation)
    canvas = result.get("canvas")
    if (isinstance(canvas, dict) and set(canvas) == {"width", "height"}
            and all(finite_number(value) for value in canvas.values())):
        result.pop("canvas")
    policy = result.get("font_policy")
    if (isinstance(policy, dict) and "minimum_px" in policy and set(policy) <= {"minimum_px", "unit", "policy"}
            and finite_number(policy["minimum_px"])
            and all(isinstance(policy[key], str) for key in set(policy) - {"minimum_px"})):
        result.pop("font_policy")
    if isinstance(result.get("font_profile"), str):
        result.pop("font_profile")
    contract = result.get("source_chart_contract")
    if isinstance(contract, dict) and all(
            isinstance(value, str) or isinstance(value, list) and all(isinstance(item, str) for item in value)
            for value in contract.values()):
        result.pop("source_chart_contract")
    return result


def global_visual_intent(intent):
    """Drop the fixed authoring guidance texts; levels, intents and facts are kept."""
    if not isinstance(intent, dict) or intent.get("contract_version") != "svg-visual-intent/v1":
        return intent
    result = dict(intent)
    density = result.get("density")
    if isinstance(density, dict) and density.get("guidance") == _DENSITY_GUIDANCE.get(density.get("level")):
        result["density"] = {key: value for key, value in density.items() if key != "guidance"}
    flow = result.get("reading_flow")
    if isinstance(flow, dict) and flow.get("guidance") == _FLOW_GUIDANCE.get(flow.get("intent")):
        result["reading_flow"] = {key: value for key, value in flow.items() if key != "guidance"}
    evidence = result.get("source_evidence")
    if isinstance(evidence, dict) and evidence.get("semantics") == _EVIDENCE_SEMANTICS:
        result["source_evidence"] = {key: value for key, value in evidence.items() if key != "semantics"}
    return result


def global_page_digests(page: dict) -> dict:
    """Drop rendered and source digests a reviewer cannot read; verification flags are kept."""
    result = {key: value for key, value in page.items()
              if not (key in {"renderedSvgDigest", "renderedPngDigest"} and isinstance(value, str)
                      and _HEX_DIGEST.fullmatch(value))}
    preserved = result.get("localSourcePreservation")
    if isinstance(preserved, dict):
        result["localSourcePreservation"] = {
            key: value for key, value in preserved.items()
            if not (key in {"manifestDigest", "sourceDigest"} and isinstance(value, str)
                    and _HEX_DIGEST.fullmatch(value))}
    return result


__all__ = [
    "GLOBAL_SOURCE_PROJECTION_REVISION", "GLOBAL_SOURCE_PROJECTION_RULES", "LOCAL_SOURCE_PROJECTION_REVISION",
    "LOCAL_SOURCE_PROJECTION_RULES", "finite_number", "global_page_digests", "global_preservation",
    "global_visual_intent", "known_body_layout", "known_run_styles", "known_shape_geometry_binding",
    "local_source_review_context", "native_geometry", "project_source_unit",
]
