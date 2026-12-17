"""Deterministic fixed-frame extraction; original body layouts remain evidence."""
from __future__ import annotations

from collections import Counter
import json
import re
from pathlib import Path
from zipfile import ZipFile

from lxml import etree

from models.svg_template_frame import (
    FrameIssue, FrameRect, SvgTemplateBodyEvidence, SvgTemplateFrame,
    SvgTemplateFrameElement, SvgTemplatePackage, SvgTemplateUnavailableFont, SvgTemplateHeaderField,
)
from services.document_canvas import document_canvas_from_source_slide_size
from services.source_content.pptx_extraction_constants import NS, R_NS
from services.source_content.pptx_package_parts import _ordered_slide_parts, _relationship_map
from services.source_content.pptx_typography import PptxTypographyResolver, placeholder_of
from services.source_content.security import admit_pptx_package
from services.svg_templates.frame_fonts import (
    artifact_digest, build_font_manifest, bundled_font_assets, bytes_digest,
    embedded_font_assets, font_asset_for, verified_server_font_assets,
    font_validation_scope, named_family_weight,
)
from services.svg_templates.frame_ooxml import (
    OoxmlFrameContext, group_leaves, shape_bounds, shape_id, slide_number_field, svg_node, xml_digest,
)
from services.svg_templates.frame_selection import is_contents_heading

MAX_TEMPLATE_PAGES = 100
#: Pages analysed when the request names none: page 1 and the first page of
#: every other slide layout. A template is its furniture, not every page.
DEFAULT_REPRESENTATIVE_PAGES = 12
#: A default selection of a single page is topped up with evenly spaced ones to this many.
_TOPPED_UP_PAGES = 4
MAX_TEMPLATE_ASSET_BYTES = 80 * 1024 * 1024
MAX_TEMPLATE_PACKAGE_BYTES = 64 * 1024 * 1024
_DYNAMIC = {"title": "title", "ctrTitle": "title", "sldNum": "page_number"}
_FIXED_PLACEHOLDERS = {*_DYNAMIC, "ftr", "dt", "hdr"}
_LATENT_PLACEHOLDERS = {"ftr", "dt", "hdr", "sldNum"}


def _children(root):
    tree = root.find("p:cSld/p:spTree", NS)
    return tuple(child for child in tree if etree.QName(child).localname not in {"nvGrpSpPr", "grpSpPr", "extLst"}) if tree is not None else ()


def _latent_placeholder_visibility(context, ancestry):
    """A master placeholder is a definition, not an instantiated slide field.

    Actual slide instances qualify unless the nearest explicit header/footer
    flag disables them. A slide can also explicitly enable a field inherited
    from its layout/master. Master/layout defaults alone never instantiate it.
    """
    slide_part = ancestry[0]
    instances = {ph.type for shape in _children(context.root(slide_part))
                 if (ph := placeholder_of(shape)) is not None and ph.type in _LATENT_PLACEHOLDERS}
    flags, explicitly_enabled_on_slide, nearest_part = {}, set(), {}
    for part in ancestry:
        root = context.root(part)
        header_footer = root.find("p:hf", NS)
        if header_footer is not None:
            for field in _LATENT_PLACEHOLDERS:
                raw = header_footer.get(field)
                if raw is None:
                    continue
                if raw not in {"true", "false", "1", "0"}:
                    raise ValueError("svg_template_header_footer_visibility_invalid")
                flags.setdefault(field, raw in {"true", "1"})
                if part == slide_part and raw in {"true", "1"}:
                    explicitly_enabled_on_slide.add(field)
        for shape in _children(root):
            ph = placeholder_of(shape)
            if ph is not None and ph.type in _LATENT_PLACEHOLDERS:
                nearest_part.setdefault(ph.type, part)
    return {field: nearest_part.get(field) for field in _LATENT_PLACEHOLDERS
            if flags.get(field, True) and (field in instances or field in explicitly_enabled_on_slide)}


def _repeat_key(shape, package, part):
    """Non-text furniture repeats without OOXML object id/name differences."""
    from copy import deepcopy
    copied = deepcopy(shape)
    for marker in copied.findall(".//p:cNvPr", NS):
        marker.attrib.clear()
        # PowerPoint gives every shape of every slide its own creation id
        # (``a16:creationId`` in ``a:extLst``): the same furniture is never
        # byte-alike on two pages unless these are dropped.
        for extension in marker.findall("a:extLst", NS):
            marker.remove(extension)
    # The width of an unwrapped text box is whatever the last editor measured
    # for its text: the same label has a different one on every page.
    unwrapped = copied.find("p:txBody/a:bodyPr", NS)
    extent = copied.find("p:spPr/a:xfrm/a:ext", NS)
    if unwrapped is not None and unwrapped.get("wrap") == "none" and extent is not None:
        extent.attrib.pop("cx", None)
    relationships = _relationship_map(package, part)
    for blip in copied.findall(".//a:blip", NS):
        key = f"{{{R_NS}}}embed"
        relation = relationships.get(blip.get(key, ""))
        if relation is not None and relation[1].endswith("/image"):
            blip.set(key, bytes_digest(package.read(relation[0])))
    # Text is deliberately retained: matching coordinates alone cannot turn
    # changing body content into fixed furniture.
    return xml_digest(copied)


def _slot_key(shape, package, part):
    """``_repeat_key`` without the text: the same text box at the same place."""
    from copy import deepcopy
    copied = deepcopy(shape)
    for text in copied.iterfind(".//a:t", NS):
        text.text = ""
    return _repeat_key(copied, package, part)


def _shape_text(shape) -> str:
    return "".join(text.text or "" for text in shape.iterfind(".//a:t", NS)).strip()


def _backs_body_label(shape, bounds, *, context, typography, part, repeats, variable_slots,
                      header_holders, explicit_header_holders, cleanup) -> bool:
    """Keep a strip and its changing caption together in body design evidence."""
    label = shape.getnext()
    if (label is None or label.tag != f"{{{NS['p']}}}sp" or placeholder_of(label) is not None
            or not _shape_text(label) or shape_id(label) in header_holders
            or part + "#" + shape_id(label) in explicit_header_holders
            or part + "#" + shape_id(label) in cleanup):
        return False
    marker = label.find("p:nvSpPr/p:cNvPr", NS)
    if marker is None or marker.get("hidden", "0") in {"1", "true"}:
        return False
    if (repeats[_repeat_key(label, context.package, part)] >= 2
            and _slot_key(label, context.package, part) not in variable_slots):
        return False
    try:
        box = shape_bounds(label, typography, part, context.scale)
    except ValueError:
        return False
    # Both boxes must describe the same band, not a logo, corner badge or page number.
    return (bounds.width > bounds.height and bounds.width * .75 <= box.width <= bounds.width + 1
            and box.x >= bounds.x - 1 and box.x + box.width <= bounds.x + bounds.width + 1
            and bounds.height * .6 <= box.height <= bounds.height + 1
            and box.y >= bounds.y - 1 and box.y + box.height <= bounds.y + bounds.height + 1)


def _variable_slots(context, package, slides) -> set[str]:
    """Slide-level text slots whose text differs between slides of the deck.

    A requirement-ID box drawn at one place on 74 pages with 46 different
    values is page content, even where a value repeats on several pages, so it
    must not become fixed furniture (the real proposal deck's "요구사항 ID").
    """
    texts: dict[str, set[str]] = {}
    for part in slides:
        for shape in _children(context.root(part)):
            if shape.find(".//a:t", NS) is None or placeholder_of(shape) is not None:
                continue
            texts.setdefault(_slot_key(shape, package, part), set()).add(_shape_text(shape))
    return {key for key, values in texts.items() if len(values) > 1}


_CHAPTER_NUMBER = re.compile(r"^(?:[0-9]{1,2}|[\u2160-\u216B]|[IVXivx]{1,4})[.)]?$")


def _simple_text(shape) -> str | None:
    """The text of a one-paragraph, one-run shape (what a dynamic field can replace)."""
    paragraphs = [paragraph for paragraph in shape.iterfind("p:txBody/a:p", NS)
                  if "".join(text.text or "" for text in paragraph.iterfind(".//a:t", NS)).strip()]
    if len(paragraphs) != 1:
        return None
    runs = [run for run in paragraphs[0] if etree.QName(run).localname in {"r", "fld", "br"}]
    if len(runs) != 1 or etree.QName(runs[0]).localname != "r":
        return None
    return _shape_text(shape) or None


class _ChapterSlots:
    """Text-box slots shared by chapter layouts: ``key_for(bounds)`` -> dynamic key.

    Chapter layouts are usually copies of one another, but PowerPoint gives
    every copy its own creation id, may mark it user-drawn, some keep the tab
    inside a group (child coordinates) and a longer name may get a wider box.
    A slot is therefore matched by its centre on the slide (within 8 px) and
    its height (within 4 px).
    """

    def __init__(self):
        self.slots: list[tuple[float, float, float, str]] = []

    @staticmethod
    def _close(slot, bounds) -> bool:
        x, y, height = slot[:3]
        return (abs(x - (bounds.x + bounds.width / 2)) <= 8 and abs(y - (bounds.y + bounds.height / 2)) <= 8
                and abs(height - bounds.height) <= 4)

    def key_for(self, bounds) -> str | None:
        if bounds is None:
            return None
        return next((slot[3] for slot in self.slots if self._close(slot, bounds)), None)

    def add(self, bounds) -> str:
        key = self.key_for(bounds)
        if key is None:
            key = f"slot-{len(self.slots)}"
            self.slots.append((bounds.x + bounds.width / 2, bounds.y + bounds.height / 2, bounds.height, key))
        return key


def _layout_text_boxes(context, typography, part):
    """``(shape, slide bounds)`` of every plain text box of a layout, groups flattened."""
    from services.svg_templates.frame_ooxml import group_leaves, shape_bounds
    for shape in _children(context.root(part)):
        kind = etree.QName(shape).localname
        if kind == "grpSp":
            for leaf, bounds, failure in group_leaves(shape, context.scale):
                if failure is None and etree.QName(leaf).localname == "sp":
                    yield leaf, bounds
        elif kind == "sp" and placeholder_of(shape) is None:
            try:
                yield shape, shape_bounds(shape, typography, part, context.scale)
            except ValueError:
                continue


_PAGE_NUMBER_TEXT = re.compile(r"^\d{1,2}$")
#: A header text at least this large (pt) and the largest of its page is its title.
#: Below it a text is a label (a requirement ID, a date), not a page title.
_MIN_TITLE_SIZE_PT = 12.0
_TITLE_SIZE_PT = 18.0


def _first_run_size(typography, part, shape):
    """The point size of the shape's first run, or ``None`` when it cannot be resolved."""
    try:
        text_context = typography.shape_context(shape, part_name=part)
        for paragraph in shape.findall("p:txBody/a:p", NS):
            for run in paragraph:
                if etree.QName(run).localname == "r":
                    size = text_context.run_style(run, paragraph).get("sizePt")
                    if size:
                        return float(size)
    except (ValueError, KeyError, TypeError):
        return None
    return None


#: Two pages draw a path group at the same place when its leaves lie within this many px.
_PATH_PLACE_TOLERANCE_PX = 4.0


def _path_group(context, shape, canvas):
    """``(number leaf, path leaf, place)`` of a header group holding a number and one other text.

    ``place`` is the slide geometry of the two leaves, without the path's
    width (a longer path may get a wider box) and without any text or run, so
    the same group can be found on other pages whatever they write in it.
    """
    if (etree.QName(shape).localname != "grpSp" or placeholder_of(shape) is not None
            or shape.find(".//a:t", NS) is None):
        return None
    try:
        found = [(leaf, box) for leaf, box, failure in group_leaves(shape, context.scale)
                 if failure is None and box is not None]
    except ValueError:
        return None
    if not found or max(box.y + box.height for _, box in found) > canvas.height_px * .25:
        return None
    texts = [(leaf, box) for leaf, box in found if leaf.find(".//a:t", NS) is not None and _shape_text(leaf)]
    numbers = [(leaf, box) for leaf, box in texts if _PAGE_NUMBER_TEXT.match(_shape_text(leaf))]
    paths = [(leaf, box) for leaf, box in texts if not _PAGE_NUMBER_TEXT.match(_shape_text(leaf))]
    if len(numbers) != 1 or len(paths) != 1:
        return None
    (number, number_box), (path, path_box) = numbers[0], paths[0]
    place = (number_box.x, number_box.y, number_box.width, number_box.height,
             path_box.x, path_box.y, path_box.height)
    return number, path, place


def _same_place(first, second) -> bool:
    return all(abs(a - b) <= _PATH_PLACE_TOLERANCE_PX for a, b in zip(first, second, strict=True))


def _path_places(context, slides, canvas) -> list[tuple[tuple[float, ...], set[tuple[str, str]]]]:
    """Every place of the deck's header path groups, with the texts drawn there.

    A path is page content only where the deck writes different paths at its
    place. One written alike on every page (a constant section label) is not a
    path and is classified as before this check existed: a slide-level group
    has no bounds of its own, so it stays body design evidence. ``_slot_key``/``_repeat_key`` cannot tell: pages of one
    section share the path, and PowerPoint splits the same text into
    different runs page to page, so the real proposal deck gives one path
    group a different key on each page. Places are therefore matched by leaf
    geometry and texts compared as visible text, runs joined.
    """
    places: list[tuple[tuple[float, ...], set[tuple[str, str]]]] = []
    for part in slides:
        for shape in _children(context.root(part)):
            group = _path_group(context, shape, canvas)
            if group is None:
                continue
            number, path, place = group
            texts = next((texts for known, texts in places if _same_place(known, place)), None)
            if texts is None:
                texts = set()
                places.append((place, texts))
            texts.add((_shape_text(number), _shape_text(path)))
    return places


_NUMBERED_PATH = re.compile(
    r"(?P<prefix> *(?:[^\W\d_]+ +)?)(?P<chapter_number>[1-9][0-9]*)[.)] +"
    r"(?P<chapter_title>\S(?:.*?\S)?) *[|›»>→｜] *"
    r"(?P<section_number>[1-9][0-9]*(?:\.[0-9]+)*)[.)] +(?P<breadcrumb>\S(?:.*\S)?) *"
)


def _path_patterns(match, runs):
    """Keep literal slices in their source runs, emitting each value just once."""
    offset = 0
    patterns = []
    for run in runs:
        end = offset + len(run)
        pattern = ""
        for key in ("chapter_number", "chapter_title", "section_number", "breadcrumb"):
            start, stop = match.span(key)
            if start >= end or stop <= offset:
                continue
            if start >= offset:
                pattern += match.string[offset:start] + "{" + key + "}"
            offset = min(stop, end)
        patterns.append(pattern + match.string[offset:end])
        offset = end
    return tuple(patterns)


def _draft_edge_fields(context, slides, canvas):
    """Prove ungrouped header paths and footer folios from whole-deck evidence."""
    places = {}
    numbered = set()
    for index, part in enumerate(slides, 1):
        for shape in _children(context.root(part)):
            marker = shape.find("p:nvSpPr/p:cNvPr", NS)
            if marker is None or marker.get("hidden") in {"1", "true"}:
                continue
            ph = placeholder_of(shape)
            if (ph is not None and ph.type == "sldNum") or slide_number_field(shape):
                numbered.add(part)
            if ph is not None or shape.find("p:txBody/a:p/a:r/a:t", NS) is None:
                continue
            try:
                box = shape_bounds(shape, context.typography, part, context.scale)
            except ValueError:
                continue
            if box is None or box.y < 0 or box.y + box.height > canvas.height_px:
                continue
            footer = box.y >= canvas.height_px * .78
            if not footer and box.y + box.height > canvas.height_px * .15:
                continue
            paragraphs = shape.findall("p:txBody/a:p", NS)
            runs = tuple(node.text or "" for node in shape.findall("p:txBody/a:p/a:r/a:t", NS))
            if (len(paragraphs) != 1 or len(runs) > 100 or len(runs) != len(paragraphs[0].findall("a:r", NS))
                    or any(etree.QName(node).localname in {"br", "fld"} for node in paragraphs[0])):
                runs = ()
            place = (footer, box.x, box.y, box.width, box.height)
            places.setdefault(place, []).append((index, part, shape_id(shape), runs))

    proposals = {}
    for (footer, *_), rows in places.items():
        if len(rows) < 2 or len({row[1] for row in rows}) != len(rows):
            continue
        key = "page_number" if footer else "breadcrumb"
        if footer:
            if not all(runs == (str(index),) for index, _, _, runs in rows):
                continue
            patterns = [("{page_number}",)] * len(rows)
        else:
            matches = []
            for _, _, _, runs in rows:
                text = "".join(runs)
                if (len(runs) < 2 or len(text) > 500 or re.search(r"[\t\r\n{}]", text)
                        or len(re.findall(r"[|›»>→｜]", text)) != 1):
                    break
                match = _NUMBERED_PATH.fullmatch(text)
                if not match:
                    break
                matches.append(match)
            if len(matches) != len(rows) or len({m["prefix"] for m in matches}) != 1:
                continue
            chapters = {(m["chapter_number"], m["chapter_title"]) for m in matches}
            sections = {(m["chapter_number"], m["section_number"], m["breadcrumb"]) for m in matches}
            if (len(chapters) < 2 or len(chapters) != len({n for n, _ in chapters})
                    or len(chapters) != len({t for _, t in chapters})
                    or len(sections) != len({(n, s) for n, s, _ in sections})
                    or len({s for _, s, _ in sections}) < 2 or len({t for _, _, t in sections}) < 2):
                continue
            patterns = [_path_patterns(m, row[3]) for m, row in zip(matches, rows, strict=True)]
        for (_, part, sid, _), pattern in zip(rows, patterns, strict=True):
            if footer and part in numbered:
                continue
            proposals.setdefault((part, key), []).append((sid, SvgTemplateHeaderField(
                key=key, run_templates=pattern, hide_when_missing=True, fit_policy="shrink-wrap/v1")))
    fields = {}
    for (part, _), candidates in proposals.items():
        if len(candidates) == 1:
            sid, field = candidates[0]
            fields.setdefault(part, {})[part + "#" + sid] = field
    return fields


def _header_text_slots(context, typography, package, slide_part, canvas, variable_slots, repeats, deck_pages,
                       path_places, draft_fields=()):
    """The page-specific header texts of a slide that a generated page can fill.

    The real proposal deck puts each page's title, a path (``3 | 프로젝트 수행전략
    › 3.1 …``) and a requirement ID in the header band, as slide text whose
    value differs on every page. Dropping them leaves a fifth of the page empty,
    so the compiler keeps the two a generated page can write as dynamic text,
    with the source's own face, size and colour:

    * ``title``: the largest of the page's header texts, at least 18 pt (12 pt
      within the top 15 % of the page) and not a bare page number;
    * ``breadcrumb`` and ``breadcrumb_number``: a group holding a number and a
      wider text (the chapter number and its path), where ``path_places``
      shows the deck writes at least two different paths at its place.

    Anything else in the band that varies (the requirement ID) stays page
    content, as before. Returns ``(leaf id -> dynamic key, ids of the
    top-level shapes that hold a slot)``.
    """
    roles: dict[str, str] = {}
    holders: set[str] = set()
    if deck_pages < 2:
        return roles, holders  # one page cannot show which of its texts vary per page
    titles = []
    limit = canvas.height_px * .25
    for shape in _children(context.root(slide_part)):
        kind = etree.QName(shape).localname
        if kind not in {"sp", "grpSp"} or placeholder_of(shape) is not None:
            continue
        if shape.find(".//a:t", NS) is None:
            continue
        # A title is page content: its text differs between pages, or no other
        # page repeats it. (A path group is judged by ``path_places`` below:
        # pages of one section share its text, and its runs may differ.)
        if slide_part + "#" + shape_id(shape) in draft_fields:
            continue
        if kind == "sp" and (_slot_key(shape, package, slide_part) not in variable_slots
                             and repeats[_repeat_key(shape, package, slide_part)] >= 2):
            continue
        if kind == "sp":
            try:
                bounds = shape_bounds(shape, typography, slide_part, context.scale)
            except ValueError:
                continue
            if bounds is None or bounds.y + bounds.height > limit:
                continue
            size = _first_run_size(typography, slide_part, shape)
            # Under 18 pt a text is a title only at the very top of the page: lower
            # down it is as likely a section heading of the body.
            top_only = size is not None and size < _TITLE_SIZE_PT and bounds.y + bounds.height > canvas.height_px * .15
            if (size is not None and size >= _MIN_TITLE_SIZE_PT and not top_only and _shape_text(shape)
                    and not _PAGE_NUMBER_TEXT.match(_shape_text(shape))):
                titles.append((size, bounds.width, shape))
            continue
        group = _path_group(context, shape, canvas)
        if group is None:
            continue
        number, path, place = group
        if any(_same_place(known, place) and len(texts) >= 2 for known, texts in path_places):
            roles[shape_id(number)] = "breadcrumb_number"
            roles[shape_id(path)] = "breadcrumb"
            holders.add(shape_id(shape))
    if titles:
        _, _, title = max(titles, key=lambda item: (item[0], item[1]))
        roles[shape_id(title)] = "title"
        holders.add(shape_id(title))
    return roles, holders


def _chapter_slots(context, package, typography):
    """Layout text slots that name a chapter: ``(geometry, {slot key: dynamic key})``.

    A deck with one layout per chapter (the real proposal deck: Ⅰ 회사소개 …
    Ⅵ 추가 제안) puts each chapter's number and name in the same text box at
    the same place on every chapter layout. Such a slot is chapter furniture
    whose text the generated deck must replace with its own chapters, not the
    source's. A number-like slot is ``chapter_number``, any other
    ``chapter_title``.
    """
    texts: dict[str, dict[str, str]] = {}
    geometry = _ChapterSlots()
    layouts = sorted(name for name in package.namelist()
                     if re.fullmatch(r"ppt/slideLayouts/slideLayout\d+\.xml", name))
    for part in layouts:
        for shape, bounds in _layout_text_boxes(context, typography, part):
            text = _simple_text(shape)
            if text is not None and bounds is not None:
                texts.setdefault(geometry.add(bounds), {})[part] = text
    slots = {}
    for key, by_layout in texts.items():
        values = list(by_layout.values())
        if len(values) >= 2 and len(set(values)) >= 2:
            # An appendix layout may say "별첨" where chapters say Ⅰ…Ⅵ.
            numbers = sum(bool(_CHAPTER_NUMBER.match(value)) for value in values)
            slots[key] = "chapter_number" if numbers * 3 >= len(values) * 2 else "chapter_title"
    return geometry, slots


def _background(context, ancestry, frame_id):
    for part in ancestry:
        node = context.root(part).find("p:cSld/p:bg", NS)
        if node is None:
            continue
        properties = node.find("p:bgPr", NS)
        if properties is None:
            reference = node.find("p:bgRef", NS)
            theme = context.theme(part)
            if reference is None or theme is None:
                raise ValueError("svg_template_background_style_unsupported")
            index = int(reference.get("idx", "0"))
            # DrawingML's style matrix uses 1-based fill indices; background
            # fills have the distinct 1001-based index range.
            category = "bgFillStyleLst" if index >= 1001 else "fillStyleLst"
            offset = index - 1001 if index >= 1001 else index - 1
            choices = theme.find("a:themeElements/a:fmtScheme/a:" + category, NS)
            if choices is None or offset < 0 or offset >= len(choices):
                raise ValueError("svg_template_background_style_unsupported")
            fill = choices[offset]
            if etree.QName(fill).localname != "solidFill":
                raise ValueError("svg_template_background_unsupported")
            placeholder = context.color(next(iter(reference), None), part)
            color = context.color(fill, part, placeholder=placeholder)
        else:
            picture = properties.find("a:blipFill", NS)
            if picture is not None and properties.find("a:solidFill", NS) is None and not any(
                    etree.QName(child).localname not in {"blipFill", "effectLst"} or
                    (etree.QName(child).localname == "effectLst" and len(child)) for child in properties):
                element_id = frame_id + "-background"
                svg = context.background_image(picture, part, element_id)
                bounds = FrameRect(x=0, y=0, width=context.canvas.width_px, height=context.canvas.height_px)
                return SvgTemplateFrameElement(element_id=element_id, source_part=part,
                    source_shape_id="background", source_xml_digest=xml_digest(node), kind="image",
                    layer="background", bounds=bounds, svg=etree.tostring(svg, encoding="unicode"),
                    size_policy="span-between-anchors")
            fill = properties.find("a:solidFill", NS)
            if fill is None or any(etree.QName(child).localname not in {"solidFill", "effectLst"} or
                                   (etree.QName(child).localname == "effectLst" and len(child)) for child in properties):
                raise ValueError("svg_template_background_unsupported")
            color = context.color(fill, part)
        bounds = FrameRect(x=0, y=0, width=context.canvas.width_px, height=context.canvas.height_px)
        svg = svg_node("rect", id=frame_id + "-background", x=0, y=0,
                       width=bounds.width, height=bounds.height, fill=color)
        return SvgTemplateFrameElement(element_id=frame_id + "-background", source_part=part,
            source_shape_id="background", source_xml_digest=xml_digest(node), kind="rect",
            layer="background", bounds=bounds, svg=etree.tostring(svg, encoding="unicode"),
            size_policy="span-between-anchors")
    # OOXML's unstyled slide background is white, not transparent.
    bounds = FrameRect(x=0, y=0, width=context.canvas.width_px, height=context.canvas.height_px)
    svg = svg_node("rect", id=frame_id + "-background", x=0, y=0,
                   width=bounds.width, height=bounds.height, fill="#FFFFFF")
    return SvgTemplateFrameElement(element_id=frame_id + "-background", source_part=ancestry[0],
        source_shape_id="implicit-background", source_xml_digest=artifact_digest({"background": "FFFFFF"}),
        kind="rect", layer="background", bounds=bounds, svg=etree.tostring(svg, encoding="unicode"),
        size_policy="span-between-anchors")


#: Conversion failures about how decoration is drawn, not what it says: such a
#: fixed shape may be preserved as an image (design D-1). Text never is.
RASTERIZABLE = frozenset({
    "svg_template_paint_unsupported", "svg_template_effect_unsupported",
    "svg_template_image_crop_unsupported", "svg_template_image_effect_unsupported",
    "svg_template_image_format_unsupported", "svg_template_image_stretch_unsupported",
    "svg_template_primitive_unsupported", "svg_template_geometry_missing",
    "svg_template_transform_unsupported", "svg_template_line_style_unsupported",
    "svg_template_color_transform_unsupported", "svg_template_color_unsupported",
    "svg_template_color_unresolved", "svg_template_style_unresolved",
    "svg_template_background_unsupported", "svg_template_background_style_unsupported",
    "svg_template_image_bytes_exceeded", "svg_template_image_pixels_exceeded",
})


def _cover_subtitle(context, part):
    """Only an instantiated, unambiguous slide placeholder proves this role."""
    candidates = []
    for shape in _children(context.root(part)):
        ph = placeholder_of(shape)
        marker = shape.find("p:nvSpPr/p:cNvPr", NS)
        if (ph is not None and ph.type == "subTitle" and marker is not None
                and marker.get("hidden") not in {"1", "true"} and _shape_text(shape)):
            candidates.append(shape)
    if len(candidates) == 1 and _simple_text(candidates[0]):
        return shape_id(candidates[0])
    return None


def _cover_heading(context, part, backdrop, cleanup):
    """Propose only a clearly dominant heading on a split cover for draft review."""
    candidates = []
    canvas = context.canvas
    for shape in backdrop.itersiblings():
        if shape.tag != backdrop.tag or not _shape_text(shape):
            continue
        marker = shape.find("p:nvSpPr/p:cNvPr", NS)
        if (marker is None or marker.get("hidden") in {"1", "true"}
                or part + "#" + shape_id(shape) in cleanup):
            continue
        if placeholder_of(shape) is not None:
            return None  # The placeholder chain owns title semantics.
        size = _first_run_size(context.typography, part, shape)
        if not size:
            return None
        candidates.append((size, shape))
    if len(candidates) < 2:
        return None
    candidates.sort(key=lambda entry: entry[0], reverse=True)
    size, heading = candidates[0]
    if (size < max(_TITLE_SIZE_PT, candidates[1][0] * 1.4)
            or heading.find("p:txBody/a:p/a:r/a:t", NS) is None
            or not any(c.isalpha() for c in _shape_text(heading))):
        return None
    try:
        box = shape_bounds(heading, context.typography, part, context.scale)
    except ValueError:
        return None
    if (box.width < canvas.width_px * .3 or box.y < 0
            or box.y + box.height > canvas.height_px * .6):
        return None
    return shape_id(heading)


def _edge_background(context, part, shape, bounds: FrameRect, elements, cleanup, frame_id):
    """Recognize a painted side of a split canvas, never the labels on it."""
    width, height = context.canvas.width_px, context.canvas.height_px
    left = abs(bounds.x) <= 1
    right = abs(bounds.x + bounds.width - width) <= 1
    if (left == right or abs(bounds.y) > 1 or abs(bounds.y + bounds.height - height) > 1
            or not context.canvas.safe_area.x < bounds.width < width - context.canvas.safe_area.x
            or shape.find(".//a:t", NS) is not None or shape.find(".//a:fld", NS) is not None
            or not elements or elements[-1].layer != "background"):
        return None
    try:
        element = context.emit(shape, part, bounds=bounds,
            element_id=f"svg-system-template-{frame_id}-fixed-{len(elements)}")
    except ValueError:
        return None
    if element.kind not in {"rect", "path"} or element.dynamic_key:
        return None
    paint = etree.fromstring(element.svg.encode()).get("fill", "none")
    if paint == "none" or paint == etree.fromstring(elements[-1].svg.encode()).get("fill"):
        return None

    # A sidebar may carry a heading, or a cover may leave it completely
    # empty. Require independent text on the canvas and reject a split
    # through a text box. Only later siblings can witness a backdrop.
    split = bounds.x + bounds.width if left else bounds.x
    preset = shape.find("p:spPr/a:prstGeom", NS)
    diagonal = preset is not None and preset.get("prst") == "rtTriangle"
    inside = alongside = 0
    for sibling in shape.itersiblings():
        if sibling.tag != shape.tag:
            continue
        marker = sibling.find("p:nvSpPr/p:cNvPr", NS)
        if (marker is None or marker.get("hidden") in {"1", "true"}
                or part + "#" + shape_id(sibling) in cleanup):
            continue
        ph = placeholder_of(sibling)
        if ph and ph.type in _LATENT_PLACEHOLDERS:
            continue
        try:
            box = shape_bounds(sibling, context.typography, part, context.scale)
        except ValueError:
            return None
        if not _shape_text(sibling):
            # Another full-height paint can obscure or redefine the split.
            if box.y <= 1 and box.y + box.height >= height - 1 and _overlaps(bounds, box):
                return None
            continue
        if box.width <= 0 or box.height <= 0 or box.y >= height or box.y + box.height <= 0:
            continue
        if box.x < -1 or box.x + box.width > width + 1:
            return None
        if box.x + 1 < split < box.x + box.width - 1:
            # The bounding box of a sloping backdrop is not a divider.
            # A crossing text box cannot prove either column in this case.
            if diagonal:
                continue
            return None
        if (box.x + box.width <= split + 1) == left:
            inside += 1
        else:
            alongside += 1
    if not alongside and inside < 2:
        return None
    return element.model_copy(update={"layer": "background", "anchor_x": "left" if left else "right",
                                      "size_policy": "physical-fixed"})


def _emu(bounds, context):
    if bounds is None:
        return None
    return tuple(round(value * context.scale) for value in (bounds.x, bounds.y, bounds.width, bounds.height))


def _overlaps(a, b) -> bool:
    """Overlapping or touching: shapes sharing an edge blend at it, so they
    stay one image."""
    return a.x <= b.x + b.width and b.x <= a.x + a.width and a.y <= b.y + b.height and b.y <= a.y + a.height


class _RasterRuns:
    """Consecutive raster candidates of one frame, in paint order."""

    def __init__(self, *, enabled: bool, dynamic_shape_refs=()):
        self.enabled = enabled
        self.dynamic_shape_refs = set(dynamic_shape_refs)
        self.runs: list[dict] = []
        self.open: dict | None = None

    def close(self):
        self.open = None

    def background(self, elements, part, reason) -> bool:
        if not self.enabled or reason not in RASTERIZABLE:
            return False
        self.runs.append({"position": len(elements), "shapes": [], "reasons": {reason}, "boxes": [],
                          "background_part": part, "layer": "background", "refs": [part + "#background"]})
        self.open = None
        return True

    def add(self, elements, part, shape, reason, *, bounds=None, emu=None, hide_text=False,
            background=False, dynamic_key=None) -> bool:
        from services.svg_templates.raster_preservation import RasterShape
        if not self.enabled or reason not in RASTERIZABLE:
            return False
        if not hide_text and (dynamic_key is not None or any(
                part + "#" + shape_id(item) in self.dynamic_shape_refs
                for item in (shape, *shape.findall(".//p:sp", NS)))):
            # A raster may preserve fixed paint, but must never freeze a title,
            # requirement ID or another per-page header value into source pixels.
            return False
        layer = "background" if background else "foreground"
        # Separate images keep paint order exactly, so consecutive decoration
        # is merged only where known boxes overlap or touch (blending at the
        # shared edge). One image spanning a top tab and a bottom logo would
        # reserve the whole body; a shape whose box is unknown (a rotated
        # tab) is never merged.
        separate = (self.open is not None and (
            bounds is None or len(self.open["boxes"]) != len(self.open["shapes"])
            or not any(_overlaps(bounds, box) for box in self.open["boxes"])))
        if self.open is None or self.open["layer"] != layer or separate:
            self.open = {"position": len(elements), "shapes": [], "reasons": set(), "background_part": None,
                         "layer": layer, "refs": [], "boxes": []}
            self.runs.append(self.open)
        if bounds is not None:
            self.open["boxes"].append(bounds)
        self.open["shapes"].append(RasterShape(part=part, element=shape, emu_rect=emu, hide_text=hide_text))
        if bounds is not None and not hide_text:
            # Replaced by the run image's own bounds once it is rendered. A
            # shape whose text stays vector keeps its bounds for that text.
            self.open.setdefault("source_bounds", []).append(bounds)
        self.open["reasons"].add(reason)
        self.open["refs"].append(part + "#" + shape_id(shape))
        return True


def _emit_fixed(context, runs, elements, issues, frame_id, part, shape, bounds, *, emu, dynamic_key=None,
                header_text=False):
    """Convert one fixed shape. With a renderer, paint the converter cannot draw
    becomes an image and any text the shape carries stays vector text above it."""
    try:
        elements.append(context.emit(shape, part, bounds=bounds, dynamic_key=dynamic_key, header_text=header_text,
                                     element_id=f"svg-system-template-{frame_id}-fixed-{len(elements)}"))
        runs.close()
        return
    except ValueError as error:
        reason = str(error)
    if reason == "svg_template_text_shape_paint_unsupported" and runs.enabled:
        from copy import deepcopy
        paint = deepcopy(shape)
        body = paint.find("p:txBody", NS)
        if body is not None:
            paint.remove(body)
        try:
            elements.append(context.emit(paint, part, bounds=bounds,
                                         element_id=f"svg-system-template-{frame_id}-fixed-{len(elements)}"))
            runs.close()
        except ValueError as paint_error:
            if not runs.add(elements, part, shape, str(paint_error), bounds=bounds, emu=emu, hide_text=True):
                issues.append(FrameIssue(reason_code=str(paint_error), severity="blocked",
                                         source_part=part, shape_id=shape_id(shape)))
                return
        try:
            elements.append(context.emit(shape, part, bounds=bounds, dynamic_key=dynamic_key, text_only=True,
                                         header_text=header_text,
                                         element_id=f"svg-system-template-{frame_id}-fixed-{len(elements)}"))
            runs.close()
        except ValueError as text_error:
            issues.append(FrameIssue(reason_code=str(text_error), severity="blocked",
                                     source_part=part, shape_id=shape_id(shape)))
        return
    if not runs.add(elements, part, shape, reason, bounds=bounds, emu=emu,
                    dynamic_key=dynamic_key):
        issues.append(FrameIssue(reason_code=reason, severity="blocked", source_part=part, shape_id=shape_id(shape)))


def _apply_raster_runs(renderer, path, canvas, context, pending) -> None:
    """Render every frame's runs at once and insert the images in paint order."""
    import base64
    from io import BytesIO

    from PIL import Image

    from models.svg_template_frame import SvgTemplateAsset, SvgTemplateRasterPreservation
    from services.svg_templates.raster_preservation import RASTER_SCALE, RasterRequest

    requests = [RasterRequest(key=f"{state['frame_id']}:{index}", shapes=tuple(run["shapes"]),
                              background_part=run["background_part"])
                for state in pending for index, run in enumerate(state["runs"].runs)]
    if not requests:
        return
    try:
        results = renderer(path, canvas, requests)
    except ValueError as error:
        for state in pending:
            for run in state["runs"].runs:
                for ref in run["refs"]:
                    part, shape = ref.split("#", 1)
                    state["issues"].append(FrameIssue(reason_code=str(error), severity="blocked",
                                                      source_part=part, shape_id=shape))
        return
    page_area = canvas.width_px * canvas.height_px
    for state in pending:
        frame_id, elements = state["frame_id"], state["elements"]
        # A foreground run painted before every foreground element and covering
        # most of the page (a picture-filled divider shape) is a background
        # layer under the body (design D-2), decided in paint order.
        foreground_before, cursor = False, 0
        for index, run in enumerate(state["runs"].runs):
            result = results.get(f"{frame_id}:{index}")
            foreground_before = foreground_before or any(
                item.layer == "foreground" for item in elements[cursor:run["position"]])
            cursor = run["position"]
            if (run["layer"] == "foreground" and result is not None and not foreground_before
                    and result.width * result.height >= page_area * .7):
                run["layer"] = "background"
            foreground_before = foreground_before or (run["layer"] == "foreground" and result is not None)
        for run in state["runs"].runs:
            for box in run.get("source_bounds", ()):
                if box in state["fixed_bounds"]:
                    state["fixed_bounds"].remove(box)
        # Insert from the last run back, so earlier positions stay valid.
        for index, run in reversed(list(enumerate(state["runs"].runs))):
            result = results.get(f"{frame_id}:{index}")
            if result is None:
                continue
            digest = bytes_digest(result.data)
            with Image.open(BytesIO(result.data)) as image:
                width, height = image.size
            asset = SvgTemplateAsset(asset_id="image-" + digest[7:23], digest=digest, media_type=result.media_type,
                                     data_base64=base64.b64encode(result.data).decode("ascii"),
                                     width=width, height=height)
            context.assets[asset.asset_id] = asset
            bounds = FrameRect(x=result.x, y=result.y, width=result.width, height=result.height)
            element_id = f"svg-system-template-{frame_id}-raster-{index}"
            node = svg_node("image", id=element_id, x=bounds.x, y=bounds.y, width=round(bounds.width),
                            height=round(bounds.height), href=f"data:{result.media_type};base64,{asset.data_base64}",
                            preserveAspectRatio="xMidYMid meet")
            background = run["layer"] == "background"
            element = SvgTemplateFrameElement(element_id=element_id, source_part=run["refs"][0].split("#")[0],
                source_shape_id=",".join(ref.split("#", 1)[1] for ref in run["refs"])[:200],
                source_xml_digest=artifact_digest({"refs": run["refs"], "image": digest}), kind="image",
                layer=run["layer"], bounds=bounds, svg=etree.tostring(node, encoding="unicode"),
                anchor_x="right" if bounds.x > canvas.width_px * .65 else "left",
                anchor_y="bottom" if bounds.y >= canvas.height_px * .7 else "top",
                size_policy="aspect-locked",
                raster_preservation=SvgTemplateRasterPreservation(renderer=result.renderer,
                    renderer_version=result.renderer_version, scale=float(RASTER_SCALE),
                    approximate=result.approximate, shape_refs=tuple(run["refs"]),
                    reasons=tuple(sorted(run["reasons"]))))
            if background and run["background_part"] is not None:
                # The slide background run replaces the implicit white background.
                elements[:] = [item for item in elements if item.source_shape_id != "implicit-background"]
                elements.insert(0, element)
                continue
            elements.insert(run["position"], element)
            if not background:
                state["fixed_bounds"].append(bounds)


def representative_pages(context, slides) -> tuple[int, ...]:
    """0-based default selection: page 1, then the first page of each other layout."""
    chosen, layouts = [], set()
    for index, part in enumerate(slides):
        layout = context.related(part, "/slideLayout")
        if index == 0 or layout not in layouts:
            chosen.append(index)
            layouts.add(layout)
        if len(chosen) >= DEFAULT_REPRESENTATIVE_PAGES:
            break
    if len(chosen) == 1 < len(slides):
        # A deck that keeps every page on one layout (exported from another
        # tool) would give the cover alone, which has no furniture of its own:
        # add evenly spaced pages so body pages are analysed too.
        wanted = min(_TOPPED_UP_PAGES, len(slides))
        for step in range(wanted):
            page = round(step * (len(slides) - 1) / (wanted - 1))
            if page not in chosen and len(chosen) < wanted:
                chosen.append(page)
        chosen.sort()
    return tuple(chosen)


def _font_substitutions(raw) -> dict:
    """``{casefolded source family: SvgTemplateFontSubstitution}`` from the request."""
    from models.svg_template_frame import SvgTemplateFontSubstitution
    result = {}
    for item in raw or ():
        record = SvgTemplateFontSubstitution.model_validate(item)
        key = record.source_family.casefold()
        if key in result or key == record.target_family.casefold():
            raise ValueError("svg_template_font_substitution_invalid")
        result[key] = record
    return result


#: The server face review suggests for a source font it cannot use (D-3).
SUGGESTED_SUBSTITUTE_FAMILY = "Pretendard"


def suggested_substitute_weight(family: str, weight: int) -> int:
    """Nearest bundled weight (400/700): a weight digit in the family name
    ("Paperlogy 7 Bold") wins over the run's bold flag."""
    import re
    digit = re.search(r"(?<!\d)([1-9])(?!\d)", family)
    value = int(digit.group(1)) * 100 if digit else weight
    return 700 if value >= 600 else 400


def _selected_pages(source_pages, slide_count) -> tuple[int, ...] | None:
    if source_pages is None:
        return None
    pages = tuple(source_pages)
    if (not pages or len(pages) > MAX_TEMPLATE_PAGES or len(set(pages)) != len(pages)
            or any(type(page) is not int or not 1 <= page <= slide_count for page in pages)):
        raise ValueError("svg_template_source_pages_invalid")
    return tuple(sorted(page - 1 for page in pages))


@font_validation_scope()
def extract_template_package(pptx_path: str | Path, *, font_assets=None,
                             frame_reviews: dict[str, dict] | None = None,
                             native_fixed_text_layout: bool = False,
                             source_pages: list[int] | tuple[int, ...] | None = None,
                             analyze_all_pages: bool = False,
                             font_substitutions: list[dict] | None = None,
                             raster_renderer=None, extraction_pages: list[dict] | None = None,
                             extraction_values=None) -> SvgTemplatePackage:
    """Compile frames from selected source pages (1-based ``source_pages``).

    Without ``source_pages`` a deck of at most ``DEFAULT_REPRESENTATIVE_PAGES``
    pages is analysed whole; a longer deck is analysed through its
    representative pages. Frame ids and ``source_page`` keep the original
    page numbers either way.

    ``font_substitutions`` are the person's explicit replacements for source
    fonts the server cannot use (``source_family`` -> ``target_family`` at
    ``target_weight``). They are applied to fixed text and the frame font
    manifests and recorded on the package; nothing is substituted otherwise.

    ``raster_renderer`` (``raster_preservation.render_raster_requests``)
    preserves unsupported fixed decoration as images cut from a source
    render; without it such decoration blocks the frame as before.
    """
    if type(native_fixed_text_layout) is not bool:
        raise ValueError("svg_template_native_layout_selector_invalid")
    path = Path(pptx_path)
    report = admit_pptx_package(path)
    source_digest = bytes_digest(path.read_bytes())
    frames, evidence, package_issues = [], [], []
    with ZipFile(path) as package:
        all_slides = _ordered_slide_parts(package, report)
        typography = PptxTypographyResolver(package, relationship_map=_relationship_map)
        size = typography.slide_size()
        if size is None:
            raise ValueError("svg_template_source_canvas_missing")
        canvas = document_canvas_from_source_slide_size(width_emu=size["cx"], height_emu=size["cy"])
        candidates = tuple(bundled_font_assets() if font_assets is None else font_assets)
        font_manifest = build_font_manifest(candidates)
        context = OoxmlFrameContext(package, typography, canvas, font_manifest)
        context.native_fixed_text_layout = native_fixed_text_layout
        context.source_digest = source_digest
        substitutions = _font_substitutions(font_substitutions)
        context.font_substitutions = substitutions
        selection = _selected_pages(source_pages, len(all_slides))
        if selection is None and analyze_all_pages:
            selection = tuple(range(len(all_slides)))
        if selection is None:
            selection = (tuple(range(len(all_slides))) if len(all_slides) <= DEFAULT_REPRESENTATIVE_PAGES
                         else representative_pages(context, all_slides))
        if len(selection) > MAX_TEMPLATE_PAGES:
            raise ValueError("svg_template_page_limit_exceeded")
        slides = [all_slides[index] for index in selection]
        page_numbers = dict(zip(slides, selection, strict=True))
        observed = {}
        for part in slides:
            faces = set()
            ancestry = context.ancestry(part)
            latent_visible = _latent_placeholder_visibility(context, ancestry)
            for ancestor in ancestry:
                for shape in context.root(ancestor).findall(".//p:sp", NS):
                    placeholder = placeholder_of(shape)
                    if placeholder is not None and placeholder.type in _LATENT_PLACEHOLDERS:
                        if latent_visible.get(placeholder.type) != ancestor:
                            continue
                    elif ancestor != part and placeholder is not None:
                        continue
                    marker = shape.find(".//p:cNvPr", NS)
                    if marker is not None and marker.get("hidden", "0") in {"1", "true"}:
                        continue
                    text_context = typography.shape_context(shape, part_name=part)
                    for paragraph in shape.findall("p:txBody/a:p", NS):
                        for run in paragraph:
                            if etree.QName(run).localname not in {"r", "fld"}:
                                continue
                            style = text_context.run_style(run, paragraph)
                            if style.get("fontFamily"):
                                faces.add(context.resolve_face(style["fontFamily"], bool(style.get("bold"))))
            observed[part] = faces
        required_faces = set().union(*observed.values()) if observed else set()
        # Explicit supplied bytes have priority, then already verified server
        # bytes, then permissible embedded bytes. Never alias by filename alone.
        embedded = embedded_font_assets(package)
        missing_faces = {face for face in required_faces if not any(
            face[0].casefold() in {name.casefold() for name in (asset.family, *asset.family_aliases)}
            and face[1] == asset.weight for asset in (*candidates, *embedded))}
        font_discovery_diagnostics = {}
        installed = verified_server_font_assets(missing_faces, diagnostics=font_discovery_diagnostics)
        acquired = (*candidates, *installed, *embedded)
        explicit_targets = {record.target_family.casefold() for record in substitutions.values()}
        observed = {part: {(family, weight if family.casefold() in explicit_targets else
                            named_family_weight(family, weight, acquired)) for family, weight in faces}
                    for part, faces in observed.items()}
        required_faces = set().union(*observed.values()) if observed else set()
        unique = {}
        for asset in acquired:
            aliases = {name.casefold() for name in (asset.family, *asset.family_aliases)}
            if not required_faces or any(f.casefold() in aliases and w == asset.weight for f, w in required_faces):
                unique.setdefault((asset.family.casefold(), asset.weight), asset)
        font_manifest = build_font_manifest(tuple(unique.values()))
        context.font_manifest = font_manifest
        # Repetition is judged over the whole deck: more pages, better evidence.
        repeats = Counter(key for part in all_slides for key in {_repeat_key(shape, package, part) for shape in _children(context.root(part))})
        variable_slots = _variable_slots(context, package, all_slides)
        path_places = _path_places(context, all_slides, canvas)
        draft_fields = _draft_edge_fields(context, all_slides, canvas) if native_fixed_text_layout else {}
        chapter_geometry, chapter_keys = _chapter_slots(context, package, typography)

        def chapter_slot(bounds):
            return chapter_keys.get(chapter_geometry.key_for(bounds))
        pending, unavailable = [], set()
        for slide_part in slides:
            page_index = page_numbers[slide_part]
            frame_id = f"frame-{page_index + 1}"
            ancestry = context.ancestry(slide_part)
            review = (frame_reviews or {}).get(frame_id, {})
            if set(review) - {"fixed_shape_ids", "body_region", "role", "header_fields", "shared_body_header", "cleanup_removals"}:
                raise ValueError("svg_template_frame_review_field_invalid")
            header_fields = {
                key if "#" in key else slide_part + "#" + key: SvgTemplateHeaderField.model_validate(
                    {"hide_when_missing": value.get("key") != "fixed",
                     "fit_policy": "shrink-wrap/v1" if value.get("key") != "fixed" else None, **value})
                for key, value in review.get("header_fields", {}).items()
            }
            proposed = draft_fields.get(slide_part, {}) if not review else {}
            header_fields.update(proposed)
            text_shapes = {part + "#" + shape_id(shape): shape for part in ancestry
                           for shape in context.root(part).findall(".//p:sp", NS)
                           if shape.find("p:txBody/a:p/a:r/a:t", NS) is not None}
            if not header_fields.keys() <= text_shapes.keys():
                raise ValueError("svg_template_header_shape_invalid")
            header_owners = {part + "#" + shape_id(leaf): part + "#" + shape_id(shape)
                             for part in ancestry for shape in _children(context.root(part))
                             for leaf in (shape, *shape.findall(".//p:sp", NS))}
            explicit_header_holders = {header_owners[key] for key in header_fields}
            selected = review.get("fixed_shape_ids")
            selected = {key if "#" in key else slide_part + "#" + key for key in selected} if selected is not None else None
            available = {part + "#" + shape_id(shape) for part in ancestry for shape in _children(context.root(part))}
            if selected is not None:
                # Review lists what the frame shows: a group's leaves (groups
                # are flattened) and the shapes of a raster run. Each counts
                # as its top-level shape. The slide background is always kept.
                owners = {part + "#" + leaf.get("id"): part + "#" + shape_id(shape)
                          for part in ancestry for shape in _children(context.root(part))
                          if etree.QName(shape).localname == "grpSp"
                          for leaf in shape.iterfind(".//p:cNvPr", NS) if leaf.get("id")}
                selected = {owners.get(key, key) for key in selected
                            if key.rsplit("#", 1)[1] not in {"background", "implicit-background"}}
            if selected is not None and not selected <= available:
                raise ValueError("svg_template_fixed_shape_unknown")
            issues = []
            context.source_slide_part = slide_part
            required_families = {family for family, _ in observed[slide_part]}
            for family, weight in observed[slide_part]:
                try:
                    font_asset_for(font_manifest, family, weight)
                except ValueError:
                    unavailable.add((family, weight))
                    issues.append(FrameIssue(reason_code=font_discovery_diagnostics.get((family, weight),
                        "svg_template_font_unavailable"), severity="blocked", source_part=slide_part))
            elements, fixed_bounds, body_ids, body_bounds, body_kinds = [], [], [], [], []
            runs = _RasterRuns(enabled=raster_renderer is not None,
                               dynamic_shape_refs=(key for key, field in header_fields.items()
                                                   if field.key != "fixed"))
            try:
                elements.append(_background(context, ancestry, "svg-system-template-" + frame_id))
            except ValueError as error:
                background_part = next((part for part in ancestry
                                        if context.root(part).find("p:cSld/p:bg", NS) is not None), None)
                if not (background_part and runs.background(elements, background_part, str(error))):
                    issues.append(FrameIssue(reason_code=str(error), severity="blocked", source_part=slide_part))
            # Placeholder inheritance is instantiated once, at the nearest
            # slide/layout occurrence. Non-placeholder master/layout furniture
            # retains its actual paint order behind the slide.
            nearest = {}
            for part in ancestry:
                for shape in _children(context.root(part)):
                    ph = placeholder_of(shape)
                    if ph is not None:
                        nearest.setdefault((ph.type, ph.idx), (part, shape_id(shape)))
            latent_visible = _latent_placeholder_visibility(context, ancestry)
            header_roles, header_holders = _header_text_slots(
                context, typography, package, slide_part, canvas, variable_slots, repeats,
                len(all_slides), path_places, proposed)
            automatic_role = "cover" if page_index == 0 else "body"
            if not review and any(
                    header_roles.get(shape_id(s)) == "title" and is_contents_heading(_shape_text(s))
                    for s in _children(context.root(slide_part))):
                automatic_role = "contents"
            subtitle = (_cover_subtitle(context, slide_part)
                        if native_fixed_text_layout and frame_id not in (frame_reviews or {})
                        and automatic_role == "cover" else None)
            if subtitle is not None:
                ref = slide_part + "#" + subtitle
                header_holders.add(subtitle)
                header_fields[ref] = SvgTemplateHeaderField(key="subtitle", fit_policy="shrink-wrap/v1")
                runs.dynamic_shape_refs.add(ref)
            from services.svg_templates.frame_normalization import template_cleanup_receipts
            cleanup_candidates = []
            cleanup = template_cleanup_receipts(context, ancestry, source_digest=source_digest,
                protected_refs={*header_fields, *explicit_header_holders,
                                *(slide_part + "#" + key for key in header_holders)},
                selections=review.get("cleanup_removals") or (), candidates=cleanup_candidates)
            runs.dynamic_shape_refs.update(slide_part + "#" + key for key in header_roles
                                           if slide_part + "#" + key not in header_fields)
            edge_paint = None
            for part in reversed(ancestry):
                root = context.root(part)
                slide_root = context.root(slide_part)
                if part != slide_part and slide_root.get("showMasterSp", "1") in {"0", "false"}:
                    continue
                layout_part = next((item for item in ancestry if "/slideLayouts/" in item), None)
                if "/slideMasters/" in part and layout_part and context.root(layout_part).get("showMasterSp", "1") in {"0", "false"}:
                    continue
                for shape in _children(root):
                    if part + "#" + shape_id(shape) in cleanup:
                        continue  # no raster run, body evidence or reserved bounds
                    marker = shape.find(".//p:cNvPr", NS)
                    if marker is not None and marker.get("hidden", "0") in {"1", "true"}:
                        continue
                    ph = placeholder_of(shape)
                    # Suppressed or never-instantiated footer definitions are
                    # neither fixed content nor body design evidence. Overrides
                    # cannot make an invisible original element count as kept.
                    if ph is not None and ph.type in _LATENT_PLACEHOLDERS and latent_visible.get(ph.type) != part:
                        if selected is not None and part + "#" + shape_id(shape) in selected:
                            issues.append(FrameIssue(reason_code="svg_template_hidden_placeholder_selected",
                                severity="blocked", source_part=part, shape_id=shape_id(shape)))
                        continue
                    kind = etree.QName(shape).localname
                    try:
                        bounds = shape_bounds(shape, typography, part, context.scale)
                    except ValueError:
                        bounds = None
                    fixed = part != slide_part
                    if ph is not None:
                        fixed = ph.type in _FIXED_PLACEHOLDERS and nearest[(ph.type, ph.idx)] == (part, shape_id(shape))
                        # Master title/body prompt text must never become user content.
                        if part != slide_part and ph.type in {"title", "ctrTitle"}:
                            fixed = False
                    elif part == slide_part and bounds is not None:
                        if (kind == "sp" and selected is None and not body_ids and not runs.runs
                                and not edge_paint and not any(e.layer == "foreground" for e in elements)):
                            panel = _edge_background(context, part, shape, bounds, elements, cleanup, frame_id)
                            if panel is not None:
                                elements.append(panel)
                                edge_paint = panel
                                if (native_fixed_text_layout and automatic_role == "cover" and not review
                                        and "title" not in header_roles.values()):
                                    candidate = _cover_heading(context, part, shape, cleanup)
                                    if candidate is not None:
                                        ref = part + "#" + candidate
                                        header_holders.add(candidate)
                                        header_fields[ref] = SvgTemplateHeaderField(
                                            key="title", hide_when_missing=True, fit_policy="shrink-wrap/v1")
                                        runs.dynamic_shape_refs.add(ref)
                                continue
                        edge = bounds.y + bounds.height <= canvas.height_px * .25 or bounds.y >= canvas.height_px * .78
                        if edge and bounds.y < canvas.height_px * .5 and shape.find(".//a:t", NS) is None:
                            # A picture or shape that lies wholly below the header band is body
                            # decoration (the key-message bar's icon), not header furniture:
                            # kept alone it would float over the body with its bar gone.
                            band_bottom = max((e.bounds.y + e.bounds.height for e in elements
                                               if e.kind == "rect" and e.layer == "foreground" and e.bounds.y <= 1
                                               and e.bounds.width >= canvas.width_px * .9
                                               and e.bounds.height <= canvas.height_px * .3), default=None)
                            if band_bottom is not None and bounds.y >= band_bottom - 2:
                                edge = False
                        preset = shape.find("p:spPr/a:prstGeom", NS)
                        # Editors round a full-slide rectangle by a few hundred EMU
                        # (12191760 on a 12192000 slide), so allow a pixel.
                        page_background = (preset is not None and preset.get("prst") == "rect"
                            and abs(bounds.x) <= 1 and abs(bounds.y) <= 1
                            and abs(bounds.width - canvas.width_px) <= 1 and abs(bounds.height - canvas.height_px) <= 1)
                        # A picture covering the slide at the bottom of the
                        # slide's own paint order is its background (a cover or
                        # divider photo), not body content (design D-2).
                        page_background = page_background or (
                            runs.enabled and kind == "pic" and shape is _children(root)[0]
                            and bounds.width * bounds.height >= canvas.width_px * canvas.height_px * .7)
                        variable = (shape.find(".//a:t", NS) is not None
                                    and _slot_key(shape, package, part) in variable_slots)
                        # A single split page gives no repeat evidence for its headings.
                        fixed = page_background or (edge and not variable and (
                            repeats[_repeat_key(shape, package, part)] >= 2 or (len(all_slides) == 1 and not edge_paint)))
                        # A subtitle proves nothing about neighboring edge labels.
                        if subtitle is not None and len(all_slides) == 1 and shape.find(".//a:t", NS) is not None:
                            fixed = False
                        if (fixed and selected is None and len(all_slides) > 1
                                and bounds.y >= canvas.height_px * .78 and preset is not None
                                and preset.get("prst") in {"rect", "roundRect"}
                                and shape.find(".//a:t", NS) is None
                                and shape.find("p:spPr/a:solidFill", NS) is not None
                                and _backs_body_label(shape, bounds, context=context, typography=typography,
                                    part=part, repeats=repeats, variable_slots=variable_slots,
                                    header_holders=header_holders, explicit_header_holders=explicit_header_holders,
                                    cleanup=cleanup)):
                            fixed = False
                    if part == slide_part and shape_id(shape) in header_holders:
                        fixed = True  # a header title or path: its text is filled per page
                    if selected is not None:
                        fixed = part + "#" + shape_id(shape) in selected
                    if part + "#" + shape_id(shape) in explicit_header_holders:
                        fixed = True
                    if not fixed:
                        if part == slide_part:
                            body_ids.append(part + "#" + shape_id(shape))
                            body_kinds.append(kind)
                            if bounds is not None:
                                body_bounds.append(bounds)
                        continue
                    full_slide_picture = (kind == "pic" and bounds is not None
                                          and bounds.width * bounds.height >= canvas.width_px * canvas.height_px * .7)
                    if bounds is not None and not full_slide_picture:
                        fixed_bounds.append(bounds)
                    if full_slide_picture:
                        # A text-free picture covering the slide is a background
                        # layer under the body (D-2), never furniture over it.
                        if runs.enabled and not any(element.layer == "foreground" for element in elements):
                            try:
                                element = context.emit(shape, part, element_id=f"svg-system-template-{frame_id}-fixed-{len(elements)}")
                                elements.append(element.model_copy(update={"layer": "background",
                                                                           "size_policy": "span-between-anchors"}))
                                runs.close()
                            except ValueError as error:
                                if not runs.add(elements, part, shape, str(error), bounds=bounds,
                                                emu=_emu(bounds, context), background=True):
                                    issues.append(FrameIssue(reason_code=str(error), severity="blocked",
                                                             source_part=part, shape_id=shape_id(shape)))
                        else:
                            issues.append(FrameIssue(reason_code="svg_template_fullslide_raster_forbidden", severity="blocked",
                                                     source_part=part, shape_id=shape_id(shape)))
                        continue
                    if kind == "grpSp":
                        # A group is flattened: each leaf is converted at its
                        # slide position, so text inside it stays text.
                        for leaf, leaf_bounds, failure in group_leaves(shape, context.scale):
                            binding = header_fields.get(part + "#" + shape_id(leaf))
                            if (part + "#" + shape_id(shape) in explicit_header_holders
                                    and binding is None and leaf.find("p:txBody//a:t", NS) is not None):
                                # An explicit group review owns only its mapped text.
                                # Sibling facts are not reusable template furniture.
                                continue
                            if leaf_bounds is not None:
                                fixed_bounds.append(leaf_bounds)
                            if failure is not None:
                                if (etree.QName(leaf).localname == "grpSp" and any(
                                        part + "#" + shape_id(child) in header_fields
                                        for child in leaf.findall(".//p:sp", NS))):
                                    # A failed group transform cannot apply the reviewed
                                    # text selection. Neither omit it nor rasterise siblings.
                                    issues.append(FrameIssue(reason_code=failure, severity="blocked",
                                                             source_part=part, shape_id=shape_id(leaf)))
                                    continue
                                if not runs.add(elements, part, leaf, failure, bounds=leaf_bounds,
                                                emu=_emu(leaf_bounds, context)):
                                    issues.append(FrameIssue(reason_code=failure, severity="blocked",
                                                             source_part=part, shape_id=shape_id(leaf)))
                                continue
                            leaf_key = (chapter_slot(leaf_bounds)
                                        if "/slideLayouts/" in part and _simple_text(leaf) is not None else None)
                            if part == slide_part and shape_id(shape) in header_holders:
                                leaf_key = header_roles.get(shape_id(leaf))
                                if (leaf_key is None and leaf.find(".//a:t", NS) is not None
                                        and part + "#" + shape_id(shape) not in explicit_header_holders):
                                    continue  # other varying header text stays page content
                            if binding is not None:
                                leaf_key = None if binding.key == "fixed" else binding.key
                            _emit_fixed(context, runs, elements, issues, frame_id, part, leaf, leaf_bounds,
                                        emu=_emu(leaf_bounds, context), dynamic_key=leaf_key,
                                        header_text=binding is not None and binding.key != "fixed")
                        continue
                    dynamic_key = _DYNAMIC.get(ph.type) if ph else None
                    if dynamic_key is None and "/slideLayouts/" in part and _simple_text(shape) is not None:
                        dynamic_key = chapter_slot(bounds)
                    if dynamic_key is None and part == slide_part:
                        dynamic_key = header_roles.get(shape_id(shape))
                    binding = header_fields.get(part + "#" + shape_id(shape))
                    if binding is not None:
                        dynamic_key = None if binding.key == "fixed" else binding.key
                    try:
                        element = context.emit(shape, part, element_id=f"svg-system-template-{frame_id}-fixed-{len(elements)}",
                                               dynamic_key=dynamic_key,
                                               header_text=binding is not None and binding.key != "fixed")
                        if (element.kind == "rect" and bounds is not None and abs(bounds.x) <= 1 and abs(bounds.y) <= 1
                                and abs(bounds.width - canvas.width_px) <= 1 and abs(bounds.height - canvas.height_px) <= 1):
                            paint = etree.fromstring(element.svg.encode()).get("fill", "none")
                            if paint != "none" and any(previous.layer == "foreground" for previous in elements):
                                issues.append(FrameIssue(reason_code="svg_template_background_z_order_unsupported",
                                    severity="blocked", source_part=part, shape_id=shape_id(shape)))
                            element = element.model_copy(update={"layer": "background", "size_policy": "span-between-anchors"})
                            fixed_bounds.pop()
                        elements.append(element)
                        runs.close()
                    except ValueError as error:
                        own_transform = shape.find("p:spPr/a:xfrm", NS) is not None or kind == "grpSp"
                        if str(error) == "svg_template_text_shape_paint_unsupported" and runs.enabled:
                            _emit_fixed(context, runs, elements, issues, frame_id, part, shape, bounds,
                                        emu=None if own_transform else _emu(bounds, context),
                                        dynamic_key=dynamic_key,
                                        header_text=binding is not None and binding.key != "fixed")
                        elif not runs.add(elements, part, shape, str(error), bounds=bounds,
                                          emu=None if own_transform else _emu(bounds, context),
                                          dynamic_key=dynamic_key):
                            issues.append(FrameIssue(reason_code=str(error), severity="blocked", source_part=part, shape_id=shape_id(shape)))
            elements[:] = [element.model_copy(update={"header_field": header_fields[ref]})
                           if (ref := element.source_part + "#" + element.source_shape_id) in header_fields
                           else element for element in elements]
            from services.svg_templates.frame_header_typography import validate_header_typography
            for element in elements:
                if element.header_typography is not None:
                    try:
                        validate_header_typography(element)
                    except ValueError as error:
                        issues.append(FrameIssue(reason_code=str(error), severity="blocked",
                            source_part=element.source_part, shape_id=element.source_shape_id))
            pending.append(dict(slide_part=slide_part, page_index=page_index, frame_id=frame_id, review=review,
                                issues=issues, elements=elements, fixed_bounds=fixed_bounds, body_ids=body_ids,
                                body_bounds=body_bounds, body_kinds=body_kinds, runs=runs,
                                required_families=required_families, cleanup=cleanup, edge_paint=edge_paint,
                                role=review.get("role", automatic_role),
                                cleanup_candidates=cleanup_candidates))
        _apply_raster_runs(raster_renderer, path, canvas, context, pending)
        for state in pending:
            slide_part, page_index, frame_id, review = (state["slide_part"], state["page_index"],
                                                        state["frame_id"], state["review"])
            issues, elements, fixed_bounds = state["issues"], state["elements"], state["fixed_bounds"]
            body_ids, body_bounds, body_kinds = state["body_ids"], state["body_bounds"], state["body_kinds"]
            required_families = state["required_families"]
            margin = canvas.safe_area.x
            top, bottom = canvas.safe_area.y, canvas.safe_area.y + canvas.safe_area.height
            left, right = margin, margin + canvas.safe_area.width
            panel = state["edge_paint"]
            if state["role"] == "contents" and panel is not None and panel.kind == "rect":
                # Reserve the heading rail without pushing the whole contents
                # list below its title. Reviewed body regions still take priority.
                if panel.anchor_x == "left":
                    left = panel.bounds.x + panel.bounds.width + margin * .5
                else:
                    right = panel.bounds.x - margin * .5
                if right - left < canvas.width_px * .25:
                    left, right = margin, margin + canvas.safe_area.width
                    issues.append(FrameIssue(reason_code="svg_template_body_space_insufficient", severity="blocked"))
            forbidden = []
            for bounds in fixed_bounds:
                if state["role"] == "contents" and panel is not None and panel.kind == "rect" and (
                        bounds.x + bounds.width <= left or bounds.x >= right):
                    continue
                if bounds.y + bounds.height <= canvas.height_px * .4:
                    top = max(top, bounds.y + bounds.height + margin * .15)
                elif bounds.y >= canvas.height_px * .6:
                    bottom = min(bottom, bounds.y - margin * .15)
                else:
                    forbidden.append(bounds)
            body_region = FrameRect(x=left, y=top, width=right - left, height=max(0, bottom - top))
            if "body_region" in review:
                body_region = FrameRect.model_validate(review["body_region"])
                if (body_region.x < 0 or body_region.y < 0 or body_region.width <= 0 or body_region.height <= 0
                        or body_region.x + body_region.width > canvas.width_px
                        or body_region.y + body_region.height > canvas.height_px):
                    raise ValueError("svg_template_body_region_invalid")
                forbidden = [box for box in fixed_bounds if
                    box.x < body_region.x + body_region.width and body_region.x < box.x + box.width
                    and box.y < body_region.y + body_region.height and body_region.y < box.y + box.height]
            if body_region.height < canvas.height_px * .15:
                issues.append(FrameIssue(reason_code="svg_template_body_space_insufficient", severity="blocked"))
            # A background picture is furniture too (a cover, a chapter divider).
            if not state["edge_paint"] and not any(
                    element.layer == "foreground" or element.kind == "image" for element in elements):
                issues.append(FrameIssue(reason_code="svg_template_fixed_furniture_missing", severity="blocked"))
            if any(element.raster_preservation is not None for element in elements):
                issues.append(FrameIssue(reason_code="svg_template_raster_preservation_review_required",
                                         source_part=slide_part))
            issues.extend((FrameIssue(reason_code="source_render_review_required", source_part=slide_part),
                           FrameIssue(reason_code="classification_review_required", source_part=slide_part)))
            frame = SvgTemplateFrame(schema_version="svg-template-frame/v2" if native_fixed_text_layout else "svg-template-frame/v1",
                frame_id=frame_id, source_page=page_index, source_digest=source_digest,
                source_canvas=canvas, role=state["role"], elements=tuple(elements),
                body_region=body_region, forbidden_regions=tuple(forbidden),
                dynamic_fields=tuple(sorted({e.dynamic_key for e in elements if e.dynamic_key})),
                font_manifest=build_font_manifest(tuple(asset for asset in font_manifest.assets
                    # Every face of the families the page draws with, not only the
                    # weights its own furniture uses: its body text needs a bold too.
                    if not observed[slide_part] or any(family.casefold() in {name.casefold() for name in (asset.family, *asset.family_aliases)}
                           for family, _ in observed[slide_part])),
                    required_families=tuple(required_families)),
                issues=tuple(issues), cleanup_receipts=tuple(state["cleanup"].values()),
                cleanup_candidates=tuple(state["cleanup_candidates"]), digest="")
            frames.append(frame)
            evidence.append(SvgTemplateBodyEvidence(source_page=page_index, source_part=slide_part,
                source_digest=xml_digest(context.root(slide_part)), body_shape_ids=tuple(body_ids),
                body_bounds=tuple(body_bounds), body_kinds=tuple(body_kinds)))
        # Body component styles over every page whose layout has a body frame (style only).
        if extraction_pages is not None:
            from services.svg_templates.extraction.objects import read_page
            if extraction_pages:
                raise ValueError("svg_template_extraction_nonempty")
            for state, frame in zip(pending, frames, strict=True):
                extraction_pages.append(read_page(context, state["slide_part"], frame.source_page, frame,
                                                  source_values=extraction_values))
        # Body pages keep their own region; only explicit reviews can exclude non-body pages.
        regions, slide_regions, excluded_shape_ids = {}, {}, {}
        for state, frame in zip(pending, frames, strict=True):
            part = state["slide_part"]
            if frame.role == "body":
                slide_regions[part] = frame.body_region
                regions.setdefault(context.related(part, "/slideLayout"), frame.body_region)
            elif "role" in state["review"]:
                slide_regions[part] = None
            # Native group furniture is already flattened to leaves. Never treat a mixed
            # group's ID as authority to omit its unselected body siblings.
            excluded = {receipt.shape_id for receipt in frame.cleanup_receipts if receipt.source_part == part}
            for element in frame.elements:
                if element.raster_preservation is not None:
                    excluded.update(ref.split("#", 1)[1] for ref in element.raster_preservation.shape_refs
                                    if ref.startswith(part + "#"))
                elif element.source_part == part:
                    excluded.add(element.source_shape_id)
            excluded_shape_ids[part] = excluded
        from services.svg_templates.component_style import extract_component_style
        component_style = extract_component_style(context, all_slides, regions,
            slide_regions=slide_regions, excluded_shape_ids=excluded_shape_ids)
        from services.svg_templates.body_composition import extract_body_composition
        body_composition = extract_body_composition(context, all_slides, regions,
            slide_regions=slide_regions, excluded_shape_ids=excluded_shape_ids)
        # The manifest records every required family, including unresolved ones.
        font_manifest = build_font_manifest(font_manifest.assets,
            required_families=tuple({family for frame in frames for family in frame.font_manifest.required_families}))
        frames = [frame.model_copy(update={"digest": artifact_digest(frame)}) for frame in frames]
        assets = tuple(sorted(context.assets.values(), key=lambda a: a.asset_id))
        if sum(len(asset.data_base64) * 3 // 4 for asset in assets) > MAX_TEMPLATE_ASSET_BYTES:
            raise ValueError("svg_template_asset_bytes_exceeded")
    if not frames:
        raise ValueError("svg_template_frames_missing")
    if set(frame_reviews or {}) - {frame.frame_id for frame in frames}:
        raise ValueError("svg_template_frame_review_unknown")
    shared = [frame.frame_id for frame in frames
              if (frame_reviews or {}).get(frame.frame_id, {}).get("shared_body_header") is True]
    if len(shared) > 1 or any(frame.role != "body" for frame in frames if frame.frame_id in shared):
        raise ValueError("svg_template_shared_body_frame_invalid")
    applied = tuple(record for key, record in substitutions.items() if key in context.substituted_families)
    result = SvgTemplatePackage(schema_version="svg-template-package/v2" if native_fixed_text_layout else "svg-template-package/v1",
        font_substitutions=applied,
        unavailable_fonts=tuple(SvgTemplateUnavailableFont(source_family=family, source_weight=weight,
            suggested_family=SUGGESTED_SUBSTITUTE_FAMILY, suggested_weight=suggested_substitute_weight(family, weight))
            for family, weight in sorted(unavailable, key=lambda face: (face[0].casefold(), face[1]))
            if family.casefold() != SUGGESTED_SUBSTITUTE_FAMILY.casefold()),
        compiler_version="ooxml-frame/2" if native_fixed_text_layout else "ooxml-frame/1",
        source_digest=source_digest, source_canvas=canvas, frames=tuple(frames),
        body_evidence=tuple(evidence), assets=assets, font_manifest=font_manifest,
        shared_body_frame_id=shared[0] if shared else None,
        component_style=component_style, body_composition=body_composition,
        issues=tuple(package_issues), registration_state="review-required", digest="")
    total_bytes = 0
    for chunk in json.JSONEncoder(ensure_ascii=False, separators=(",", ":")).iterencode(result.model_dump(mode="json")):
        total_bytes += len(chunk.encode("utf-8"))
        if total_bytes > MAX_TEMPLATE_PACKAGE_BYTES:
            raise ValueError("svg_template_package_bytes_exceeded")
    return result.model_copy(update={"digest": artifact_digest(result)})


# Public entrypoints kept together for callers; implementation stays separated.
from services.svg_templates.frame_composition import (  # noqa: E402
    adapt_frame, compose_frame_svg as compose_frame_svg, validate_body_paint as validate_body_paint,
)

adapt_template_frame = adapt_frame
