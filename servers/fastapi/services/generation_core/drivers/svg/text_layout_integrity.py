"""Deterministic text-layout checks on a measured SVG page.

The deck vision review grades five design axes (hierarchy, structure, brand,
density, repetition). It passed every page of a 12-slide sample (2026-11-14)
whose text ran 4.3px past the right edge of its card, sat 5px from a card or
band edge, printed at 14-15px, or could end a paragraph on a connective. None of
those reached a failure: the renderer only fails text that leaves the canvas,
is clipped, hidden, overlaps other text or prints below the physical
readability policy's 9.5pt floor. Each has a deterministic signal in the
browser measurement the renderer already takes, so it is checked here and
recorded as a page failure. The existing static repair in
``render._attempt_render`` then asks the author for one corrected page, and a
page that still fails publishes flagged for review (``page_failure_kind``
lists every kind below as a layout failure: all words stay on the page).

Inputs are the existing measurement only: ``quality["browser_metrics"]``
elements (qid, tag, bbox, text and ink fragments, font size) and the canonical
SVG those qids index (``svg_renderer.svg_preview_html`` numbers
``root.iter()`` in document order). Server furniture (``svg-system-*``: the
common header, page number and template frame) and server or declared charts
(``native-chart*``) are not the author's text and are skipped; a framed
template's body wrapper (``svg-system-template-body``) holds the author's body
and is not furniture. Native table cells keep their own geometry verifier (``render.native_table_line_pitch_hint``),
so only their type size is read here.

Which text belongs to a native object is decided in one place
(``native_membership``). Revision 1 read it from the id prefix alone
(``native-table*``, ``native-chart*``). A framed template's author names its
native groups ``body-native-*`` (``svg_templates.generation``), so on template
pages revision 1 judged declared table cells against their own cell rects: of
the 170 tight-inset records of 2026-11-07..21 whose measured page is stored, 137
were such cells (replayed from the stored measurement). Revision 2
reads the page's native declarations (``native_declarations.PAYLOAD_KEY``) when
their record binds the measured page, and falls back to the id prefixes of both
namings only when it does not.

A deck freezes this check at admission (``SNAPSHOT_KEY``); a stored or resumed
deck admitted before it keeps the verdicts it was measured with: a deck pinned
to revision 1 keeps the prefix rule, a fresh admission pins revision 2.
"""
from __future__ import annotations

import json
import math
import xml.etree.ElementTree as ET
from collections.abc import Mapping

from services.document_canvas import parse_canvas_metadata
from services.document_canvas_generation import validate_svg_readability_policy
from services.svg_templates.frame_composition import BODY_ID as TEMPLATE_BODY_ID
from services.svg_text_overlap import INK, comparison_fragments

SNAPSHOT_KEY = "text_layout_integrity"
#: Native objects recognised by id prefix alone (decks admitted 2026-11-14..21).
REVISION_V1 = "svg-text-layout-integrity/v1"
#: Native objects recognised by the page's bound declarations (fresh admissions).
REVISION_V2 = "svg-text-layout-integrity/v2"
REVISION = REVISION_V2
REVISIONS = frozenset({REVISION_V1, REVISION_V2})

CONTAINER_OVERFLOW_KIND = "text_container_overflow"
CONTAINER_INSET_KIND = "text_container_inset_tight"
PRESENTATION_FONT_KIND = "text_below_presentation_floor"
UNFINISHED_FRAGMENT_KIND = "text_unfinished_fragment"
FAILURE_KINDS = (CONTAINER_OVERFLOW_KIND, CONTAINER_INSET_KIND, PRESENTATION_FONT_KIND,
                 UNFINISHED_FRAGMENT_KIND)

#: Glyph ink may pass its box edge by this much before it is an overflow. The
#: measured horizontal extent is the glyph advance, which includes the last
#: glyph's side bearing and anti-aliased edge; under one CSS pixel it is not
#: readable ink outside the box. The 2026-11-14 defect overflowed by 4.3px.
CONTAINER_OVERFLOW_TOLERANCE_PX = 1.0

#: The smallest distance glyph ink may keep from the edge of the box it sits in.
#: The server's own deterministic cell layout pads a cell's line box by 6px
#: (``source_fallback._CELL_PADDING_PX``), so its ink is always further in than
#: this: the check is never stricter than the layout the server itself draws.
#: The 2026-11-14 defects measured 5px.
MIN_CONTAINER_INSET_PX = 6.0

#: A painted rect thinner than this on either side is a rule, accent bar, swatch
#: or marker, never a box that holds a line of body text.
MIN_CONTAINER_SIDE_PX = 16.0

#: A painted rect covering this share of the canvas is the page background.
BACKGROUND_AREA_RATIO = 0.9

#: The smallest type a presentation page prints, in physical points (owner decision
#: 2026-11-15): 8pt, about 10.7px on the 1280x720 canvas at 0.75pt per px. The physical
#: readability policy keeps its separate 9.5pt legibility floor; this one applies to
#: ``purpose == "presentation"``.
MIN_PRESENTATION_FONT_PT = 8.0

#: Lines join one visual line when their ink centres differ by at most this
#: share of the type size (a baseline shift between tspans of one line).
SAME_LINE_CENTRE_EM = 0.3
#: ...and the horizontal gap between them is at most this many ems; a wider
#: gap is a separate column or a label beside a value.
SAME_LINE_GAP_EM = 2.0
#: Consecutive lines of one paragraph sit at most this many ems apart (top to
#: top); 1.8em covers line heights up to 180% of the type size.
PARAGRAPH_LINE_PITCH_EM = 1.8
#: Lines of one paragraph share their left, centre or right edge within this.
PARAGRAPH_ALIGNMENT_PX = 1.5
#: Lines of one paragraph share their type size within this.
PARAGRAPH_FONT_TOLERANCE_PX = 0.5

#: A paragraph's last line ending in one of these reads as cut off mid-sentence.
#: Only endings that cannot close a Korean or English sentence or label are
#: listed: punctuation that announces a continuation, standalone conjunctions
#: and prepositions, and Korean connective verb endings. Noun-final syllables
#: that double as particles (이, 가, 과, 의, 는) are deliberately absent: they end
#: ordinary nouns (게이트웨이, 결과).
UNFINISHED_PUNCTUATION = (",", "，", "、")
#: Matched exactly (case-sensitive): a label such as "엣지 A" or "Sign in" ends a
#: line legitimately, so single letters and phrasal-verb particles are absent.
UNFINISHED_WORDS = frozenset({
    "및", "또는", "혹은", "그리고", "그러나", "하지만", "또한",
    "and", "or", "but", "of", "the", "with",
})
UNFINISHED_SUFFIXES = ("하고", "하며", "하여", "하거나", "하지만", "되고", "되며", "되어", "이며", "이고",
                       "으며", "면서")

_FURNITURE_PREFIX = "svg-system-"
_NATIVE_CHART_PREFIX = "native-chart"
_NATIVE_TABLE_PREFIX = "native-table"
#: The id prefixes the author rules give native groups: ``native-*`` on a free
#: page, ``body-native-*`` inside a framed template's body. Revision 2 reads
#: them only when the page has no declaration record bound to it.
_FALLBACK_PREFIXES = {"chart": (_NATIVE_CHART_PREFIX, "body-native-chart"),
                      "table": (_NATIVE_TABLE_PREFIX, "body-native-table")}
_EXCERPT_CHARS = 60
_WITNESS_LIMIT = 8
_OTHER_QID_LIMIT = 4

REPAIR_INSTRUCTION = (
    "Each witness is a measured text defect on this page. text_container_overflow: the glyphs run past the "
    "edge of the box the text starts in. text_container_inset_tight: the glyphs come closer than minimum_px "
    "to that box's edge. text_below_presentation_floor: text prints below minimum_px. "
    "text_unfinished_fragment: a paragraph's last line ends on a connective or comma, so it reads as cut off. "
    "Enlarge or move the box, rewrap at natural boundaries or recompose the region so every glyph keeps at "
    "least the minimum inset inside its box; raise small text to at least the floor and reflow its "
    "neighbours to make room; finish or rephrase a cut-off sentence from this slide's own content without "
    "adding facts. Preserve every word, number, unit and relation; never shrink, clip, hide or delete text."
)


def text_layout_policy(snapshot: object) -> bool:
    """Whether a deck was admitted with these checks (frozen at admission)."""
    return text_layout_revision(snapshot) is not None


def text_layout_revision(snapshot: object) -> str | None:
    """The revision of these checks a deck was admitted with, or ``None``."""
    revision = snapshot.get(SNAPSHOT_KEY) if isinstance(snapshot, Mapping) else None
    return revision if revision in REVISIONS else None


class NativeMembership:
    """Which native object, if any, an element belongs to, from its ancestor ids.

    ``declared`` maps the ids of the page's declared native groups to their kind
    (``"table"`` or ``"chart"``); when it is ``None`` the ids are matched against
    ``prefixes`` (``{kind: (prefix, ...)}``) instead.
    """

    __slots__ = ("basis", "declared", "prefixes")

    def __init__(self, *, declared: Mapping[str, str] | None = None,
                 prefixes: Mapping[str, tuple[str, ...]] | None = None, basis: str):
        self.declared = dict(declared) if declared is not None else None
        self.prefixes = dict(prefixes or {})
        self.basis = basis

    def _is(self, ids: tuple[str, ...], kind: str) -> bool:
        if self.declared is not None:
            return any(self.declared.get(identifier) == kind for identifier in ids)
        prefixes = self.prefixes.get(kind, ())
        return bool(prefixes) and _excluded(ids, prefixes)

    def chart(self, ids: tuple[str, ...]) -> bool:
        return self._is(ids, "chart")

    def table(self, ids: tuple[str, ...]) -> bool:
        return self._is(ids, "table")


#: Revision 1's rule, byte for byte: the free-page id prefixes only.
V1_MEMBERSHIP = NativeMembership(prefixes={"chart": (_NATIVE_CHART_PREFIX,), "table": (_NATIVE_TABLE_PREFIX,)},
                                 basis="v1_id_prefix")


def native_membership(snapshot: object, payload: object = None, svg: str | None = None) -> NativeMembership:
    """The one rule this check uses to tell native table and chart content from the author's text.

    A deck pinned to revision 1 keeps its id-prefix rule. Revision 2 reads the
    page's native declarations when their record binds ``svg`` (the measured
    page): every declared group, whatever its id, is a native object and an
    undeclared group is not. Without a bound record (no declaration on the page,
    a stale record, or no payload) it falls back to the id prefixes of both the
    free-page and the framed-template namings.
    """
    if text_layout_revision(snapshot) != REVISION_V2:
        return V1_MEMBERSHIP
    if isinstance(payload, Mapping) and isinstance(svg, str):
        from services.generation_core.drivers.svg.native_declarations import bound_declarations

        record, current = bound_declarations(payload, svg)
        if record is not None and current:
            declared = {str(item["id"]): str(item.get("kind")) for item in record.get("objects") or ()
                        if isinstance(item, Mapping) and isinstance(item.get("id"), str) and item["id"]
                        and item.get("kind") in ("table", "chart")}
            return NativeMembership(declared=declared, basis="declarations")
    return NativeMembership(prefixes=_FALLBACK_PREFIXES, basis="id_prefix_fallback")


def _number(value) -> bool:
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def _box(rect) -> tuple[float, float, float, float] | None:
    """``(left, top, right, bottom)`` of a measured rect, or ``None`` if unusable."""
    if not isinstance(rect, Mapping):
        return None
    x, y = rect.get("x", rect.get("left")), rect.get("y", rect.get("top"))
    width, height = rect.get("width"), rect.get("height")
    if not all(_number(value) for value in (x, y, width, height)) or width < 0 or height < 0:
        return None
    return x, y, x + width, y + height


def _ink(item) -> tuple[tuple[float, float, float, float], list, bool] | None:
    """The union box of an element's text fragments, the fragments, and whether all are glyph ink.

    Fragments are read as ``svg_text_overlap`` reads them: glyph ink where the
    probe established it, else the line box. Both share the glyph advance
    horizontally; only glyph ink bounds the text vertically (a line box adds
    the font's leading), so the vertical sides are judged on ink alone.
    """
    fragments = comparison_fragments(item)
    boxes = [_box(rect) for rect, _basis in fragments]
    if not boxes or any(box is None for box in boxes):
        return None
    union = (min(box[0] for box in boxes), min(box[1] for box in boxes),
             max(box[2] for box in boxes), max(box[3] for box in boxes))
    return union, boxes, all(basis == INK for _rect, basis in fragments)


def _style(node) -> dict[str, str]:
    result = {}
    for part in (node.get("style") or "").split(";"):
        if ":" in part:
            key, value = part.split(":", 1)
            result[key.strip().lower()] = value.strip()
    return result


def _zero(value) -> bool:
    try:
        return value is not None and float(str(value).strip().rstrip("%")) == 0
    except ValueError:
        return False


def _nodes(svg: str) -> list[tuple[ET.Element, tuple[str, ...], dict[str, str]]]:
    """Every node in ``root.iter()`` order with its ancestor ids and inherited paint."""
    result = []

    def visit(node, ids, paint):
        style = _style(node)
        paint = dict(paint)
        for key in ("fill", "stroke", "fill-opacity", "stroke-opacity", "stroke-width"):
            value = style.get(key, node.get(key))
            if value is not None:
                paint[key] = value
        own = node.get("id")
        ids = (*ids, own) if own else ids
        result.append((node, ids, {**paint, "opacity": style.get("opacity", node.get("opacity"))}))
        for child in node:
            visit(child, ids, paint)

    visit(ET.fromstring(svg), (), {})
    return result


def _painted(paint: Mapping[str, str | None]) -> bool:
    if _zero(paint.get("opacity")):
        return False
    fill = (paint.get("fill") or "").strip().lower()
    stroke = (paint.get("stroke") or "").strip().lower()
    filled = fill not in ("none", "transparent") and not _zero(paint.get("fill-opacity"))
    stroked = (stroke not in ("", "none", "transparent") and not _zero(paint.get("stroke-opacity"))
               and not _zero(paint.get("stroke-width")))
    return filled or stroked


def _excluded(ids: tuple[str, ...], prefixes: tuple[str, ...]) -> bool:
    # A framed template wraps the author's whole body in a server group; that
    # wrapper is not furniture, so it never excludes what it holds.
    return any(identifier.startswith(prefixes) for identifier in ids if identifier != TEMPLATE_BODY_ID)


def _excerpt(text: str, *, tail: bool = False) -> str:
    text = " ".join(text.split())
    if len(text) <= _EXCERPT_CHARS:
        return text
    return "…" + text[-_EXCERPT_CHARS:] if tail else text[:_EXCERPT_CHARS] + "…"


def _round(value: float) -> float:
    return round(value, 1)


def _measured_items(svg: str, metrics: Mapping,
                    membership: NativeMembership = V1_MEMBERSHIP) -> tuple[list[dict], list[dict]]:
    """``(texts, containers)`` of the author's body, each joined to its SVG node.

    ``membership`` (``native_membership``) decides which elements belong to a
    native chart (skipped) or table (text read for its type size only, rects
    never a container).
    """
    nodes = _nodes(svg)
    texts, containers = [], []
    for item in metrics.get("elements") or []:
        qid = item.get("qid") if isinstance(item, Mapping) else None
        if not isinstance(qid, str) or not qid.startswith("svg-") or not qid[4:].isdigit():
            continue
        order = int(qid[4:])
        if order >= len(nodes):
            continue
        node, ids, paint = nodes[order]
        if (_excluded(ids, (_FURNITURE_PREFIX,)) or membership.chart(ids) or item.get("css_visible") is False
                or not _number(item.get("effective_opacity", 1)) or item.get("effective_opacity", 1) <= 0):
            continue
        if item.get("has_owned_text"):
            ink = _ink(item)
            text = item.get("owned_text") or ""
            if ink is not None and text.strip():
                texts.append({"qid": qid, "order": order, "ink": ink[0], "fragments": ink[1],
                              "vertical_ink": ink[2], "text": text, "font_px": item.get("font_size"),
                              "native_table": membership.table(ids)})
        elif item.get("tag") == "rect" and node.tag.rsplit("}", 1)[-1] == "rect":
            box = _box(item.get("bbox"))
            rotation = item.get("rotation_degrees")
            if (box is not None and _painted(paint) and rotation in (0, None)
                    and not membership.table(ids)):
                containers.append({"qid": qid, "order": order, "box": box})
    return texts, containers


def _container(text: dict, containers: list[dict], canvas_area: float) -> dict | None:
    """The smallest painted rect under the text's first glyph, painted before it."""
    left, top, right, bottom = text["fragments"][0]
    anchor_x, anchor_y = left + min(1.0, (right - left) / 2), (top + bottom) / 2
    best = None
    for container in containers:
        x0, y0, x1, y1 = container["box"]
        width, height = x1 - x0, y1 - y0
        if (container["order"] >= text["order"] or min(width, height) < MIN_CONTAINER_SIDE_PX
                or width * height >= BACKGROUND_AREA_RATIO * canvas_area
                or not (x0 < anchor_x < x1 and y0 < anchor_y < y1)):
            continue
        if best is None or width * height < (best["box"][2] - best["box"][0]) * (best["box"][3] - best["box"][1]):
            best = container
    return best


def container_failures(texts: list[dict], containers: list[dict], *, width: float, height: float) -> list[dict]:
    """Overflow and tight-inset failures of each text against the box it starts in."""
    failures = []
    for text in texts:
        if text["native_table"]:
            continue
        container = _container(text, containers, width * height)
        if container is None:
            continue
        (x0, y0, x1, y1), (left, top, right, bottom) = container["box"], text["ink"]
        # Positive: how far ink is inside that edge; negative: how far past it.
        insets = {"left": left - x0, "right": x1 - right}
        if text["vertical_ink"]:
            insets.update(top=top - y0, bottom=y1 - bottom)
        side = min(insets, key=insets.get)
        common = {"qid": text["qid"], "text": _excerpt(text["text"]), "side": side,
                  "container_qid": container["qid"],
                  "container_box": [_round(x0), _round(y0), _round(x1 - x0), _round(y1 - y0)],
                  "text_box": [_round(left), _round(top), _round(right - left), _round(bottom - top)]}
        if -insets[side] > CONTAINER_OVERFLOW_TOLERANCE_PX:
            failures.append({"kind": CONTAINER_OVERFLOW_KIND, **common, "overflow_px": _round(-insets[side])})
        elif insets[side] < MIN_CONTAINER_INSET_PX:
            failures.append({"kind": CONTAINER_INSET_KIND, **common, "inset_px": _round(insets[side]),
                             "minimum_px": MIN_CONTAINER_INSET_PX})
    return failures


def presentation_font_floor_px(readability_policy: object) -> float | None:
    """The presentation floor in canvas px, or ``None`` for a non-presentation or absent policy."""
    policy = validate_svg_readability_policy(readability_policy)
    if policy is None or policy["purpose"] != "presentation":
        return None
    canvas = parse_canvas_metadata(policy["canvas"])
    point_per_px = policy["width_emu"] / canvas.width_px / 12700
    return MIN_PRESENTATION_FONT_PT / point_per_px


def font_floor_failures(texts: list[dict], *, floor_px: float | None) -> list[dict]:
    """One failure naming the text that prints below the presentation floor."""
    if floor_px is None:
        return []
    small = [text for text in texts if _number(text["font_px"]) and text["font_px"] + 1e-6 < floor_px]
    if not small:
        return []
    return [{"kind": PRESENTATION_FONT_KIND, "minimum_pt": MIN_PRESENTATION_FONT_PT,
             "minimum_px": _round(floor_px), "count": len(small),
             "smallest_px": min(text["font_px"] for text in small),
             "samples": [{"qid": text["qid"], "text": _excerpt(text["text"]), "font_px": text["font_px"]}
                         for text in small[:_WITNESS_LIMIT]]}]


def _visual_lines(texts: list[dict]) -> list[dict]:
    """Join the measured text pieces that share one rendered line (tspans, inline runs)."""
    pieces = sorted((text for text in texts if _number(text["font_px"]) and text["font_px"] > 0),
                    key=lambda text: ((text["ink"][1] + text["ink"][3]) / 2, text["ink"][0]))
    rows: list[list[dict]] = []
    for piece in pieces:
        centre = (piece["ink"][1] + piece["ink"][3]) / 2
        for row in rows:
            first = row[0]
            if abs(centre - (first["ink"][1] + first["ink"][3]) / 2) <= SAME_LINE_CENTRE_EM * first["font_px"]:
                row.append(piece)
                break
        else:
            rows.append([piece])
    lines = []
    for row in rows:
        row.sort(key=lambda text: text["ink"][0])
        segment = [row[0]]
        for piece in row[1:]:
            if piece["ink"][0] - max(item["ink"][2] for item in segment) > SAME_LINE_GAP_EM * piece["font_px"]:
                lines.append(segment)
                segment = [piece]
            else:
                segment.append(piece)
        lines.append(segment)
    return [{"qid": segment[-1]["qid"], "text": "".join(item["text"] for item in segment),
             "font_px": segment[0]["font_px"],
             "left": min(item["ink"][0] for item in segment), "right": max(item["ink"][2] for item in segment),
             "top": min(item["ink"][1] for item in segment)} for segment in lines]


def _continues(line: dict, following: dict) -> bool:
    pitch = following["top"] - line["top"]
    if (abs(following["font_px"] - line["font_px"]) > PARAGRAPH_FONT_TOLERANCE_PX
            or not 0 < pitch <= PARAGRAPH_LINE_PITCH_EM * line["font_px"]):
        return False
    return any(abs(a - b) <= PARAGRAPH_ALIGNMENT_PX for a, b in (
        (line["left"], following["left"]), (line["right"], following["right"]),
        ((line["left"] + line["right"]) / 2, (following["left"] + following["right"]) / 2)))


def unfinished_ending(text: str) -> str | None:
    """The connective or punctuation a line ends on when it cannot close a sentence."""
    stripped = text.rstrip()
    if not stripped:
        return None
    if stripped.endswith(UNFINISHED_PUNCTUATION):
        return stripped[-1]
    last = stripped.split()[-1]
    if last in UNFINISHED_WORDS:
        return last
    return next((suffix for suffix in UNFINISHED_SUFFIXES if last.endswith(suffix)), None)


def fragment_failures(texts: list[dict]) -> list[dict]:
    """A failure for each paragraph whose last line ends mid-sentence."""
    lines = _visual_lines([text for text in texts if not text["native_table"]])
    failures = []
    for line in lines:
        if any(_continues(line, other) for other in lines if other is not line):
            continue
        ending = unfinished_ending(line["text"])
        if ending is not None:
            failures.append({"kind": UNFINISHED_FRAGMENT_KIND, "qid": line["qid"],
                             "text": _excerpt(line["text"], tail=True), "ending": ending})
    return failures


def measured_body_contrast(svg: str, metrics: Mapping, png: bytes) -> dict:
    """Bound contrast in actual body ink, including paints flattened by the browser.

    Independent channel extrema overestimate the difference between any two
    pixels. A low upper bound proves collapse even on a complex background.
    A high bound does NOT prove legibility. No colour is inferred or changed.
    """
    from io import BytesIO
    from PIL import Image
    from utils.color_contrast import contrast_ratio

    result = {"method": "ink-rgb-bound/v1", "checked": 0, "skipped": 0, "collapsed": []}
    if not isinstance(metrics, Mapping) or not metrics.get("elements") or not png:
        return result
    texts, _ = _measured_items(svg, metrics)
    result["skipped"] = len(texts)
    if not texts:
        return result
    with Image.open(BytesIO(png)) as image:
        if image.mode not in ("RGB", "RGBA") or image.size != (metrics.get("width"), metrics.get("height")):
            return result
        # Bound work even if a malformed page repeats canvas-sized text boxes.
        budget = 4 * image.width * image.height
        for item in texts:
            if not item["vertical_ink"] or not any(c.isalnum() for c in item["text"]):
                continue
            x, y, right, bottom = item["ink"]
            if not (0 <= x < right <= image.width and 0 <= y < bottom <= image.height):
                continue
            if right - x < 8 or bottom - y < 5:
                continue
            box = (max(0, math.floor(x) - 1), max(0, math.floor(y) - 1),
                   min(image.width, math.ceil(right) + 1), min(image.height, math.ceil(bottom) + 1))
            area = (box[2] - box[0]) * (box[3] - box[1])
            if area > budget:
                continue
            budget -= area
            extrema = image.crop(box).getextrema()
            if len(extrema) == 4 and extrema[3][0] != 255:
                continue
            dark, light = zip(*extrema[:3])
            upper = contrast_ratio("#%02X%02X%02X" % light, "#%02X%02X%02X" % dark)
            result["checked"] += 1
            result["skipped"] -= 1
            # Only severe collapse. This is not a general accessibility score.
            if upper < 1.8:
                result["collapsed"].append({"qid": item["qid"], "upper": math.ceil(upper * 1000) / 1000})
    return result


def text_layout_failures(svg: str, metrics: Mapping, *, width: float, height: float,
                         readability_policy: object = None,
                         membership: NativeMembership = V1_MEMBERSHIP) -> list[dict]:
    """Every text-layout failure this page's measurement shows."""
    texts, containers = _measured_items(svg, metrics, membership)
    return (container_failures(texts, containers, width=width, height=height)
            + font_floor_failures(texts, floor_px=presentation_font_floor_px(readability_policy))
            + fragment_failures(texts))


def apply_text_layout_quality(quality: dict, svg: str, *, width: float, height: float,
                              readability_policy: object = None,
                              membership: NativeMembership = V1_MEMBERSHIP) -> None:
    """Record this page's text-layout failures in ``quality`` (layout failures: the page keeps its words).

    ``membership`` is ``native_membership(snapshot, payload, svg)`` for the
    deck's pinned revision; the default is revision 1's rule.
    """
    metrics = quality.get("browser_metrics")
    if not isinstance(metrics, Mapping) or quality.get("measurement_complete") is not True:
        return
    try:
        failures = text_layout_failures(svg, metrics, width=width, height=height,
                                        readability_policy=readability_policy, membership=membership)
    except ET.ParseError:
        return
    try:
        from services.generation_core.drivers.svg.text_spacing import DIAGNOSTIC_KEY, text_spacing_diagnostics

        quality[DIAGNOSTIC_KEY] = text_spacing_diagnostics(
            svg, metrics, width=width, height=height, membership=membership,
        )
    except Exception:
        # An advisory observer must never interrupt the established verdict.
        # Persist only a bounded reason, never exception text or source content.
        quality["text_spacing_diagnostics"] = {
            "version": "svg-text-spacing-observation/v1", "mode": "advisory",
            "unavailable_reason": "observer_failed",
        }
    if not failures:
        return
    quality.setdefault("failures", []).extend(failures)
    quality["passed"] = False
    quality["geometry_passed"] = False


def text_layout_repair_hint(quality: Mapping) -> str | None:
    """The correction instruction for this page's text-layout failures, with bounded witnesses."""
    failures = [item for item in quality.get("failures") or [] if isinstance(item, Mapping)]
    witnesses = [dict(item) for item in failures if item.get("kind") in FAILURE_KINDS]
    if not witnesses:
        return None
    # The page's other failures stay named (with a few qids) so one repair can
    # resolve them together; this hint replaces the generic readability one.
    others: dict[str, dict] = {}
    for item in failures:
        if item.get("kind") not in FAILURE_KINDS:
            entry = others.setdefault(str(item.get("kind")), {"count": 0, "qids": []})
            entry["count"] += 1
            if isinstance(item.get("qid"), str) and len(entry["qids"]) < _OTHER_QID_LIMIT:
                entry["qids"].append(item["qid"])
    hint = {"kind": "svg_text_layout_repair", "instruction": REPAIR_INSTRUCTION,
            "witnesses": witnesses[:_WITNESS_LIMIT], "witness_count": len(witnesses),
            "other_failures": others}
    return json.dumps(hint, ensure_ascii=False, separators=(",", ":"))


__all__ = [
    "CONTAINER_INSET_KIND", "CONTAINER_OVERFLOW_KIND", "FAILURE_KINDS", "NativeMembership", "PRESENTATION_FONT_KIND",
    "REVISION", "REVISIONS", "REVISION_V1", "REVISION_V2", "SNAPSHOT_KEY", "UNFINISHED_FRAGMENT_KIND",
    "V1_MEMBERSHIP", "apply_text_layout_quality", "native_membership", "presentation_font_floor_px",
    "text_layout_failures", "text_layout_policy", "text_layout_repair_hint", "text_layout_revision",
    "unfinished_ending",
]
