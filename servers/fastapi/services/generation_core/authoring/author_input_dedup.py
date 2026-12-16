"""Exact-duplicate removal from the svg authoring request (``svg-author-input-dedup/v2``).

A whole-page source restyle request repeats some values verbatim: a text block's top-level
``runs`` and ``runStyles`` are the concatenation of its paragraphs' ``runs`` and
``runStyles``; a one-run paragraph lists its text again as its only run; every geometry
repeats its fact's ``source_id`` as ``sourceBlockId`` and, when every axis came from one
place, ``geometry.source`` once per axis as ``sources``; visual-intent evidence quotes the
string at its own ``source_path``; and each design example repeats whole
``expression_advice`` entries as ``use_for``. Measured on a real 35-page deck these copies
were about 16% of the user payload.

v2 omits only those copies, and only when the copy is byte-identical (compact JSON) to the
value it repeats, so every omitted value can be rebuilt exactly from what is still shown
(``INPUT_DEDUP_RULES`` tells the model how). Nothing else changes: unknown fields, values
that merely look alike, and any value that differs in one byte stay as they are.

It is a prompt projection only. Binding, restoration, receipts, checkpoints and the review
path read the canonical facts. A deck pins the revision once at admission
(``SNAPSHOT_KEY``); a snapshot without the pin keeps its prompt bytes.
"""

from __future__ import annotations

import json
import re

SNAPSHOT_KEY = "author_input_dedup"
INPUT_DEDUP_V2 = "svg-author-input-dedup/v2"
INPUT_DEDUP_TEMPLATE = "svg-author-input-dedup/v2-compact-template"
_KNOB_OFF = frozenset({"", "off", "0", "false", "no", "none", "v1"})
_WHOLE_PAGE_CONTRACT = {"version": "svg-source-whole-page/v1"}
_GEOMETRY_AXES = frozenset({"x", "y", "cx", "cy"})

INPUT_DEDUP_RULES = (
    "\nSource input encoding: exact duplicate copies are omitted from the request, never information. "
    "When a source block or table cell with paragraphs has no top-level runs or runStyles, they are the "
    "concatenation of its paragraphs' runs or runStyles; a paragraph without runs is one run of its whole text. "
    "A geometry without sourceBlockId belongs to its fact's source_id; a geometry without sources took every "
    "axis from geometry.source. A visual_intent source_evidence block without text quotes the exact string at "
    "its source_path. A design example's use_for_advice lists indices into expression_advice.\n"
)


def parse_input_dedup_knob(value: str | None) -> str | None:
    """``SVG_AUTHOR_INPUT_DEDUP_VERSION`` text -> the revision to pin, or ``None``.

    ``v2`` pins this revision; ``v1``, ``off`` and the other off words pin nothing (the
    request keeps the unpinned assembly). Any other text raises
    ``ValueError("svg_author_input_dedup_knob_invalid")``: a typo never silently changes a deck.
    """
    text = (value or "").strip().lower()
    if text in _KNOB_OFF:
        return None
    if text == "v2":
        return INPUT_DEDUP_V2
    raise ValueError("svg_author_input_dedup_knob_invalid")


def admission_input_dedup(request) -> str | None:
    """The revision a fresh whole-page source restyle admission pins; the knob is read only here."""
    if getattr(request, "source_mode", None) != "source_content_restyle":
        return None
    from utils.get_env_concurrency import get_svg_author_input_dedup_version_env

    revision = parse_input_dedup_knob(get_svg_author_input_dedup_version_env())
    if revision is None:
        return None
    from models.generate_presentation_request import uses_registered_source_template

    # Only the ordinary registered-template page request uses this serializer.
    # Supplied instructions and skill prompts have their own wire formats.
    if uses_registered_source_template(request) and getattr(request, "svg_design_skill_pin", None) is None:
        from services.svg_templates.supplied_authoring import PROFILE_KEY

        selection = getattr(request, "_svg_template_selection", None)
        if (isinstance(selection, dict) and selection.get("mode") == "template-redesign"
                and PROFILE_KEY not in selection.get("style_projection", {})):
            return INPUT_DEDUP_TEMPLATE
    return revision


def snapshot_input_dedup(snapshot) -> str | None:
    """The pinned revision of a frozen snapshot, ``None`` when unpinned; fails closed otherwise."""
    if not isinstance(snapshot, dict) or SNAPSHOT_KEY not in snapshot:
        return None
    revision = snapshot[SNAPSHOT_KEY]
    if revision not in (INPUT_DEDUP_V2, INPUT_DEDUP_TEMPLATE):
        raise ValueError("svg_author_input_dedup_unsupported")
    if snapshot.get("source_authoring_contract") != _WHOLE_PAGE_CONTRACT:
        raise ValueError("svg_author_input_dedup_scope_invalid")
    if revision == INPUT_DEDUP_TEMPLATE:
        selection = snapshot.get("svg_template")
        binding = snapshot.get("source_template_binding")
        if (not isinstance(selection, dict) or selection.get("mode") != "template-redesign"
                or not isinstance(binding, dict) or not binding.get("selectionDigest")
                or binding["selectionDigest"] != selection.get("digest")
                or "design_skill_policy" in snapshot or "supplied_template_authoring" in snapshot):
            raise ValueError("svg_author_input_dedup_scope_invalid")
    return revision


def _same(left, right) -> bool:
    """Byte-identical as compact JSON: ``1``, ``1.0`` and ``true`` are different values here."""
    try:
        return (json.dumps(left, ensure_ascii=False, separators=(",", ":"), sort_keys=False)
                == json.dumps(right, ensure_ascii=False, separators=(",", ":"), sort_keys=False))
    except (TypeError, ValueError):
        return False


def _size(value) -> int:
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))


def _text_body(body):
    """A text block or table cell without its paragraph-repeated copies; ``body`` is not altered."""
    paragraphs = body.get("paragraphs")
    if not isinstance(paragraphs, list) or not paragraphs or not all(isinstance(p, dict) for p in paragraphs):
        return body
    result = dict(body)
    for key in ("runs", "runStyles"):
        if key in result and all(isinstance(p.get(key), list) for p in paragraphs) and _same(
                result[key], [item for paragraph in paragraphs for item in paragraph[key]]):
            del result[key]
    if all(isinstance(p.get("runs"), list) for p in paragraphs):
        shown = []
        for paragraph in paragraphs:
            text = paragraph.get("text")
            if isinstance(text, str) and _same(paragraph["runs"], [text]):
                paragraph = {key: value for key, value in paragraph.items() if key != "runs"}
            shown.append(paragraph)
        result["paragraphs"] = shown
    return result


def _geometry(geometry, source_id):
    if not isinstance(geometry, dict):
        return geometry
    result = dict(geometry)
    if isinstance(source_id, str) and _same(result.get("sourceBlockId"), source_id):
        del result["sourceBlockId"]
    sources, source = result.get("sources"), result.get("source")
    if (isinstance(sources, dict) and set(sources) == _GEOMETRY_AXES and isinstance(source, str)
            and all(_same(value, source) for value in sources.values())):
        del result["sources"]
    return result


def _fact(fact):
    if not isinstance(fact, dict) or not isinstance(fact.get("data"), dict):
        return fact
    data = _text_body(fact["data"])
    if "geometry" in data:
        data = {**data, "geometry": _geometry(data["geometry"], fact.get("source_id"))}
    rows = data.get("rows")
    if isinstance(rows, list) and all(isinstance(row, list) for row in rows):
        data = {**data, "rows": [[_text_body(cell) if isinstance(cell, dict) else cell for cell in row]
                                 for row in rows]}
    return {**fact, "data": data}


def dedup_source_content(prompt_source):
    """``(value, omitted_bytes)``: whole-page source content without its exact duplicate copies.

    Only the parsed ``source_facts`` object is projected; a string (an unparsed request) is
    returned unchanged with ``None``.
    """
    if not isinstance(prompt_source, dict) or not isinstance(prompt_source.get("source_facts"), list):
        return prompt_source, None
    value = {**prompt_source, "source_facts": [_fact(fact) for fact in prompt_source["source_facts"]]}
    return value, _size(prompt_source) - _size(value)


SKILL_INPUT_PROJECTION = "source-facts/v1"
SKILL_INPUT_RULES = (
    "\nIn source_content, render each text fact's data.text and each table cells[].text exactly once "
    "per identity. Row cells use the matching (row,column) cell text when omitted. Paragraph textSpan "
    "is [start,end) in that exact text (Unicode code points); runLengths partition that span in order. "
    "Omitted paragraph runs otherwise mean one run of its text. Omitted body runs/runStyles concatenate "
    "paragraph lists; runsWithBreaks inserts one LF between paragraphs. Expand styleRef by merging "
    "source_content.sourceStyles[index] into that object (zero-based). These are source annotations, "
    "not extra content or template instructions. A visual evidence block without text quotes its source_path."
)

_PARAGRAPH_STYLE = frozenset({
    "alignment", "marginLeftEmu", "indentEmu", "spaceBeforePt", "spaceBeforePct",
    "spaceAfterPt", "spaceAfterPct", "lineSpacingPct", "lineSpacingPt",
    "bullet", "bulletKind", "bulletChar", "bulletAutoNumType", "bulletStartAt",
    "bulletFontFamily", "bulletFontFollowsText", "bulletImageDataUri",
    "bulletImageDigest", "bulletImageRelationshipId",
})
_RUN_STYLE = frozenset({"sizePt", "bold", "italic", "color", "fontFamily"})


def skill_source_content(source):
    """Project only whole-page text and table bodies, after selection and id aliasing."""
    if (not isinstance(source, dict) or source.get("source_authoring_contract") != _WHOLE_PAGE_CONTRACT
            or not isinstance(source.get("source_facts"), list) or "sourceStyles" in source):
        raise ValueError("svg_skill_input_projection_source_invalid")
    styles, indices = [], {}

    def styled(record, keys):
        if not isinstance(record, dict):
            return record
        if "styleRef" in record:
            raise ValueError("svg_skill_input_projection_conflict")
        style = {k: v for k, v in record.items() if k in keys}
        if not style:
            return record
        encoded = json.dumps(style, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        if encoded not in indices:
            indices[encoded] = len(styles)
            styles.append(style)
        return {**{k: v for k, v in record.items() if k not in keys}, "styleRef": indices[encoded]}

    def with_styles(record):
        if isinstance(record.get("runStyles"), list):
            return {**record, "runStyles": [styled(s, _RUN_STYLE) for s in record["runStyles"]]}
        return record

    def body(original, text):
        paragraphs = original.get("paragraphs")
        if not isinstance(paragraphs, list) or not paragraphs or not all(isinstance(p, dict) for p in paragraphs):
            return original
        value = with_styles(_text_body(original))
        # Only encode a complete, exact partition. Retain soft breaks inside
        # runs and distinguish them from the LF between PPTX paragraphs.
        exact = all(
            isinstance(p.get("runs"), list) and all(isinstance(r, str) for r in p["runs"])
            and "".join(p["runs"]) == p.get("text") for p in paragraphs
        ) and "\n".join(p["text"] for p in paragraphs) == text
        if "runsWithBreaks" in value:
            raise ValueError("svg_skill_input_projection_conflict")
        shown, start = [], 0
        for raw, paragraph in zip(paragraphs, value["paragraphs"], strict=True):
            item = styled(with_styles(paragraph), _PARAGRAPH_STYLE)
            if "textSpan" in item or "runLengths" in item:
                raise ValueError("svg_skill_input_projection_conflict")
            if exact:
                end = start + len(raw["text"])
                item = {k: v for k, v in item.items() if k not in ("text", "runs")}
                item.update(textSpan=[start, end], runLengths=[len(r) for r in raw["runs"]])
                start = end + 1
            shown.append(item)
        if exact and "runs" in value:
            flat = [run for p in paragraphs for run in (*p["runs"], "\n")][:-1]
            if _same(value["runs"], flat):
                del value["runs"]
                value["runsWithBreaks"] = True
        return {**value, "paragraphs": shown}

    def project(fact):
        if not isinstance(fact, dict) or not isinstance(fact.get("data"), dict):
            return fact
        data = fact["data"]
        if fact.get("kind") == "text":
            return {**fact, "data": body(data, data.get("text"))}
        rows, cells = data.get("rows"), fact.get("cells")
        if (fact.get("kind") != "table" or not isinstance(cells, list)
                or not isinstance(rows, list) or not all(isinstance(row, list) for row in rows)):
            return fact
        anchors = {}
        for cell in cells:
            if not isinstance(cell, dict) or any(type(cell.get(k)) is not int for k in ("row", "column")):
                return fact
            pos = cell["row"], cell["column"]
            if pos in anchors:
                return fact
            anchors[pos] = cell.get("text")
        shown = [[body(cell, cell.get("text", anchors.get((r, c)))) if isinstance(cell, dict) else cell
                  for c, cell in enumerate(row)] for r, row in enumerate(rows)]
        return {**fact, "data": {**data, "rows": shown}}

    result = {**source, "source_facts": [project(fact) for fact in source["source_facts"]]}
    if styles:
        result["sourceStyles"] = styles
    return result


_PATH_TOKEN = re.compile(r"(?:^|\.)([A-Za-z_][A-Za-z0-9_]*)|\[([0-9]+)\]")
_MISSING = object()


def _resolve(root, path):
    position, node = 0, root
    for match in _PATH_TOKEN.finditer(path):
        if match.start() != position:
            return _MISSING
        position = match.end()
        key, index = match.group(1), match.group(2)
        if key is not None:
            if not isinstance(node, dict) or key not in node:
                return _MISSING
            node = node[key]
        else:
            if not isinstance(node, list) or int(index) >= len(node):
                return _MISSING
            node = node[int(index)]
    return node if position == len(path) and position else _MISSING


def dedup_visual_intent(visual_intent, shown_source):
    """``(value, omitted_bytes)``: evidence blocks drop ``text`` that ``source_path`` resolves to exactly.

    Paths resolve against the source content exactly as the model is shown it, so a block whose
    path no longer resolves (an omitted copy, a table text kept once in cells) keeps its text.
    """
    evidence = visual_intent.get("source_evidence") if isinstance(visual_intent, dict) else None
    blocks = evidence.get("blocks") if isinstance(evidence, dict) else None
    if not isinstance(blocks, list) or not isinstance(shown_source, dict):
        return visual_intent, 0
    shown = []
    for block in blocks:
        if (isinstance(block, dict) and isinstance(block.get("source_path"), str)
                and isinstance(block.get("text"), str)
                and _same(_resolve(shown_source, block["source_path"]), block["text"])):
            block = {key: value for key, value in block.items() if key != "text"}
        shown.append(block)
    value = {**visual_intent, "source_evidence": {**evidence, "blocks": shown}}
    return value, _size(visual_intent) - _size(value)


def dedup_design_examples(expression_advice, reference_images):
    """``(value, omitted_bytes)``: each example's ``use_for`` as indices into ``expression_advice``.

    An example keeps ``use_for`` unless every entry is byte-identical to an advice entry.
    """
    if not isinstance(expression_advice, list) or not isinstance(reference_images, list):
        return reference_images, 0
    keys = [json.dumps(advice, ensure_ascii=False, separators=(",", ":")) for advice in expression_advice]
    shown = []
    for item in reference_images:
        use_for = item.get("use_for") if isinstance(item, dict) else None
        if isinstance(use_for, list):
            try:
                indices = [keys.index(json.dumps(advice, ensure_ascii=False, separators=(",", ":")))
                           for advice in use_for]
            except (ValueError, TypeError):
                indices = None
            if indices is not None:
                item = {**{key: value for key, value in item.items() if key != "use_for"},
                        "use_for_advice": indices}
        shown.append(item)
    return shown, _size(reference_images) - _size(shown)
