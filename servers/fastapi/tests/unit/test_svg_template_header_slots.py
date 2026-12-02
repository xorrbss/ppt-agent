"""Header title and path of a template page are filled per page, in the source's style.

The real proposal deck draws each page's title, a ``number | chapter › page``
path and a requirement ID in its header band. The title and the path are
dynamic text the generated deck fills (the requirement ID stays page content).
"""

import re

import pytest
from lxml import etree
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_AUTO_SIZE
from pptx.util import Emu, Pt

from services.svg_templates import chapters
from services.svg_templates.frame import extract_template_package
from services.svg_templates.frame_composition import render_frame_svg

_SVG = "{http://www.w3.org/2000/svg}"
_TITLES = ("회사 소개", "사업 이해", "수행 방안")
_PATHS = ("회사 › 1.1 일반 현황", "사업 › 2.1 배경", "수행 › 3.1 일정")


def _text(shapes, text, left, top, width, size, color=(255, 255, 255), runs=None):
    box = shapes.add_textbox(Emu(left), Emu(top), Emu(width), Emu(600000))
    box.text_frame.auto_size = MSO_AUTO_SIZE.NONE
    paragraph = box.text_frame.paragraphs[0]
    for part in runs or [text]:
        run = paragraph.add_run()
        run.text, run.font.size, run.font.name = part, Pt(size), "Pretendard"
        run.font.color.rgb = RGBColor(*color)
    return box


def _deck(path, *, title_runs=False):
    deck = Presentation()
    deck.slide_width, deck.slide_height = Emu(12192000), Emu(6858000)
    for index in range(3):
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        for placeholder in list(slide.placeholders):
            placeholder._element.getparent().remove(placeholder._element)
        band = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, Emu(12192000), Emu(1500000))
        band.fill.solid()
        band.fill.fore_color.rgb = RGBColor(0, 64, 152)
        band.line.fill.background()
        _text(slide.shapes, _TITLES[index], 457200, 900000, 9000000, 24,
              runs=[_TITLES[index][:2], _TITLES[index][2:]] if title_runs else None)
        group = slide.shapes.add_group_shape()
        _text(group.shapes, str(index + 1), 457200, 560000, 300000, 12)
        _text(group.shapes, _PATHS[index], 900000, 560000, 7000000, 12)
        _text(slide.shapes, f"요구사항 ID  REQ-00{index}", 8000000, 300000, 3000000, 8)
        _text(slide.shapes, "ACME Proposal", 457200, 6300000, 4000000, 11, color=(80, 80, 80))
    deck.save(path)
    return path


def _path_deck(path, paths):
    """One page per ``(number, path runs)``: a title and a number + path group in the header."""
    deck = Presentation()
    deck.slide_width, deck.slide_height = Emu(12192000), Emu(6858000)
    for index, (number, runs) in enumerate(paths):
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        for placeholder in list(slide.placeholders):
            placeholder._element.getparent().remove(placeholder._element)
        _text(slide.shapes, f"Page title {index}", 457200, 900000, 9000000, 24, color=(0, 0, 0))
        group = slide.shapes.add_group_shape()
        _text(group.shapes, number, 457200, 560000, 300000, 12, color=(0, 0, 0))
        _text(group.shapes, "".join(runs), 900000, 560000, 7000000, 12, color=(0, 0, 0), runs=runs)
    deck.save(path)
    return path


def test_a_number_and_text_group_alike_on_every_page_is_not_a_path(tmp_path):
    """A constant section label drawn alike on every page is not a path to overwrite.

    It is classified as it was before header paths were recognised: a
    slide-level group the frame does not hold, left as the page's own source.
    """
    package = extract_template_package(_path_deck(tmp_path / "deck.pptx", [("7", ["Section label"])] * 3))
    for frame, evidence in zip(package.frames, package.body_evidence, strict=True):
        assert not {"breadcrumb", "breadcrumb_number"} & set(frame.dynamic_fields), frame.frame_id
        assert "title" in frame.dynamic_fields
        assert not any(element.dynamic_key and _drawn(element) in {"7", "Section label"} for element in frame.elements)
        assert evidence.body_kinds == ("grpSp",)


def test_a_path_shared_by_pages_with_different_runs_is_still_dynamic(tmp_path):
    """Pages of one section share a path, and PowerPoint may split it into different runs.

    Neither the text-free slot key (page 2's runs give it a slot of its own)
    nor the repeat key (pages 1 and 3 repeat each other) can see that.
    """
    paths = [("1", ["Plan › Scope"]), ("1", ["Plan ", "› ", "Scope"]), ("1", ["Plan › Scope"]),
             ("2", ["Build › Schedule"])]
    package = extract_template_package(_path_deck(tmp_path / "deck.pptx", paths))
    assert len(package.frames) == 4
    for frame, evidence in zip(package.frames, package.body_evidence, strict=True):
        assert {"breadcrumb", "breadcrumb_number"} <= set(frame.dynamic_fields), frame.frame_id
        assert "grpSp" not in evidence.body_kinds  # the frame holds the path group


def _drawn(element):
    return "".join(re.findall(r">([^<>]+)<", element.svg))


def _texts(frame):
    return {element.dynamic_key or "fixed": "".join(re.findall(r">([^<>]+)<", element.svg))
            for element in frame.elements if element.kind == "text"}


def test_the_title_and_the_path_are_dynamic_and_the_requirement_id_is_page_content(tmp_path):
    package = extract_template_package(_deck(tmp_path / "deck.pptx"))
    assert len(package.frames) == 3
    for frame in package.frames:
        assert {"title", "breadcrumb", "breadcrumb_number"} <= set(frame.dynamic_fields), frame.frame_id
        texts = [element for element in frame.elements if element.kind == "text"]
        assert not any("요구사항" in "".join(re.findall(r">([^<>]+)<", element.svg)) for element in texts)
        assert sorted(element.dynamic_key for element in texts if element.dynamic_key) == [
            "breadcrumb", "breadcrumb_number", "title"]
        assert any("ACME Proposal" in "".join(re.findall(r">([^<>]+)<", element.svg)) for element in texts)
        # The title keeps the source face and size (24 pt on a 12192000 EMU slide).
        title = next(element for element in texts if element.dynamic_key == "title")
        size = float(etree.fromstring(title.svg.encode()).find(f".//{_SVG}text").get("font-size"))
        path = next(element for element in texts if element.dynamic_key == "breadcrumb")
        path_size = float(etree.fromstring(path.svg.encode()).find(f".//{_SVG}text").get("font-size"))
        assert size == pytest.approx(path_size * 2, rel=.02)


def test_a_multi_run_title_is_replaced_as_a_whole_in_its_first_run_style(tmp_path):
    package = extract_template_package(_deck(tmp_path / "deck.pptx", title_runs=True))
    for frame in package.frames:
        assert "title" in frame.dynamic_fields
        title = next(e for e in frame.elements if e.dynamic_key == "title")
        assert len(etree.fromstring(title.svg.encode()).findall(f".//{_SVG}text")) == 1


def test_a_page_fills_its_title_and_path(tmp_path):
    frame = extract_template_package(_deck(tmp_path / "deck.pptx")).frames[0]
    chapter = {"number": "Ⅲ", "title": "수행 방안"}
    values = {"title": "추진 일정", "page_number": "7", **chapters.header_values(frame, "추진 일정", chapter)}
    assert values["breadcrumb"] == "수행 방안 › 추진 일정" and values["breadcrumb_number"] == "3"
    svg = render_frame_svg(frame, dynamic_values=values)
    drawn = ["".join(node.itertext()) for node in etree.fromstring(svg.encode()).iter(f"{_SVG}text")]
    assert {"추진 일정", "수행 방안 › 추진 일정", "3"} <= set(drawn)
    assert not any("회사" in text for text in drawn)  # the source page's own title is gone


def test_a_page_without_a_chapter_draws_no_path_and_a_long_title_still_fits(tmp_path):
    frame = extract_template_package(_deck(tmp_path / "deck.pptx")).frames[0]
    values = {"title": "제목", "page_number": "1", **chapters.header_values(frame, "제목", None)}
    assert values["breadcrumb"] == "" and values["breadcrumb_number"] == ""
    drawn = ["".join(node.itertext()) for node in etree.fromstring(
        render_frame_svg(frame, dynamic_values=values).encode()).iter(f"{_SVG}text")]
    assert "제목" in drawn and not any("›" in text for text in drawn)

    long_title = "사업 추진 배경과 목적 그리고 기대 효과를 한 번에 설명하는 아주 긴 제목입니다 " * 3
    values = {"title": long_title, "page_number": "1", **chapters.header_values(frame, long_title, {"number": "Ⅰ", "title": "개요"})}
    root = etree.fromstring(render_frame_svg(frame, dynamic_values=values).encode())
    source_size = float(next(e for e in frame.elements if e.dynamic_key == "title" and e.kind == "text").svg
                        .split('font-size="')[1].split('"')[0])
    title = next(node for node in root.iter(f"{_SVG}text") if "사업" in "".join(node.itertext()))
    # Shrunk to at most 60 % of the source size and cut with an ellipsis; the page never fails.
    assert float(title.get("font-size")) == pytest.approx(source_size * .6, rel=.01)
    assert "".join(title.itertext()).endswith("…")


def test_chapter_numbers_map_to_their_position():
    assert [chapters.chapter_ordinal(value) for value in ("Ⅰ", "Ⅲ", "IV", "03", "5", "별첨")] == [1, 3, 4, 3, 5, None]


def test_reviewed_header_survives_storage_and_keeps_symbols_and_anchors(tmp_path):
    """A standalone path and an RFP slot are template fields, without a grouped path heuristic."""
    from pptx.oxml.xmlchemy import OxmlElement
    from models.svg_template_frame import SvgTemplatePackage
    from services.svg_templates.frame_fonts import artifact_digest
    from services.svg_templates.generation import automatic_frame_id
    from services.svg_templates.header_fields import bind_header_fields, uses_chapters

    path = _deck(tmp_path / "deck.pptx")
    deck = Presentation(path)
    slide = deck.slides[1]
    # Header paint saved a fraction of a pixel beyond the source slide edge.
    slide.shapes[0].width = deck.slide_width + Emu(800)
    group = next(shape for shape in slide.shapes if shape.shape_type == 6)
    group._element.getparent().remove(group._element)
    breadcrumb = _text(slide.shapes, "PART 2 | Source chapter", 457200, 560000, 7000000, 10,
                       runs=["PART ", "2", " | ", "Source chapter"])
    # These source tab stops are unused and must not block header extraction.
    tabs = OxmlElement("a:tabLst")
    tab = OxmlElement("a:tab")
    tab.set("pos", "457200")
    tab.set("algn", "l")
    tabs.append(tab)
    breadcrumb.text_frame.paragraphs[0]._p.get_or_add_pPr().append(tabs)
    requirement = next(shape for shape in slide.shapes if "REQ-001" in shape.text)
    fields = {str(breadcrumb.shape_id): {"key": "breadcrumb", "text_template": "PART {breadcrumb_number} | {chapter_title}"},
              str(requirement.shape_id): {"key": "requirement_id", "text_template": "RFP · {requirement_id}"}}
    deck.save(path)
    package = extract_template_package(path, frame_reviews={"frame-2": {
        "header_fields": fields, "shared_body_header": True, "role": "body"}})
    stored = SvgTemplatePackage.model_validate_json(package.model_dump_json())
    assert stored.digest == artifact_digest(stored)
    frame = stored.frames[1]
    from services.svg_templates.frame_composition import adapt_frame
    assert adapt_frame(frame, stored.source_canvas).frame.frame_id == frame.frame_id
    assert uses_chapters(frame) and stored.shared_body_frame_id == frame.frame_id
    assert {"title", "breadcrumb", "requirement_id"} <= set(frame.dynamic_fields)
    assert not any(issue.severity == "blocked" for issue in frame.issues)
    frames = [item.model_dump() for item in stored.frames]
    assert automatic_frame_id(frames, 0, shared_body_frame_id=frame.frame_id) == "frame-1"
    anchor_sets = []
    for number, title, source in [("Ⅲ", "추진 일정", "# 추진 일정\nSFR-001"), ("Ⅳ", "검증 계획", "# 검증 계획\nPER-012")]:
        chapter = {"number": number, "title": "수행 방안"}
        assert automatic_frame_id(frames, 4, chapter, shared_body_frame_id=frame.frame_id) == frame.frame_id
        values = {"title": title, "page_number": "5", **chapters.header_values(frame, title, chapter),
                  **bind_header_fields(frame, content=source, title=title, chapter=chapter)}
        root = etree.fromstring(render_frame_svg(frame, dynamic_values=values).encode())
        texts = list(root.iter(f"{_SVG}text"))
        drawn = {"".join(node.itertext()) for node in texts}
        assert f"PART {chapters.chapter_ordinal(number)} | 수행 방안" in drawn
        assert f"RFP · {source.splitlines()[-1]}" in drawn
        assert not any("Source chapter" in text or "REQ-001" in text for text in drawn)
        anchor_sets.append([(node.get("x"), node.get("y")) for node in texts])
    assert anchor_sets[0] == anchor_sets[1]
    values["requirement_id"] = ""
    assert "RFP ·" not in render_frame_svg(frame, dynamic_values=values)
    missing_chapter = {**values, "chapter_title": "", "breadcrumb_number": "", "breadcrumb": ""}
    hidden_path = render_frame_svg(frame, dynamic_values=missing_chapter)
    assert "PART " not in hidden_path and values["title"] in hidden_path
    # A reviewed format can use just the page title, without needing a chapter.
    from models.svg_template_frame import SvgTemplateHeaderField
    elements = tuple(element.model_copy(update={"header_field": SvgTemplateHeaderField(
        key="breadcrumb", text_template="| {title}")}) if element.dynamic_key == "breadcrumb" else element
        for element in frame.elements)
    title_only = frame.model_copy(update={"elements": elements, "digest": ""})
    title_only = title_only.model_copy(update={"digest": artifact_digest(title_only)})
    values = {"title": "검증 계획", "page_number": "1", **chapters.header_values(title_only, "검증 계획", None),
              **bind_header_fields(title_only, content="검증 계획", title="검증 계획", chapter=None)}
    assert "| 검증 계획" in render_frame_svg(title_only, dynamic_values=values)


@pytest.mark.parametrize("key,pattern", [
    ("title", "{title.__class__}"), ("title", "{title!r}"), ("title", "{title:>20}"),
    ("title", "{unknown}"), ("title", "{title"), ("title", "fixed text"),
    ("page_number", "{page_number!r}"), ("page_number", "{page_number:>2}"),
    ("page_number", "{page_number:09d}"), ("page_number", "{page_number:2d}"),
])
def test_header_formats_reject_unknown_fields_and_format_expressions(key, pattern):
    from models.svg_template_frame import SvgTemplateHeaderField
    with pytest.raises(ValueError, match="svg_template_header_format_invalid"):
        SvgTemplateHeaderField(key=key, text_template=pattern)


def test_reviewed_page_number_padding_is_bounded_and_keeps_legacy_values(tmp_path):
    from models.svg_template_frame import SvgTemplateHeaderField

    path = _deck(tmp_path / "deck.pptx")
    source = Presentation(path)
    shape = next(shape for shape in source.slides[1].shapes if shape.text == _TITLES[1])
    package = extract_template_package(path, frame_reviews={"frame-2": {
        "header_fields": {str(shape.shape_id): {"key": "page_number", "text_template": "{page_number:02d}"}}}})
    padded = render_frame_svg(package.frames[1], dynamic_values={"page_number": "2"})
    element_id = next(element.element_id for element in package.frames[1].elements if element.dynamic_key == "page_number")
    assert "".join(etree.fromstring(padded.encode()).xpath(f'//*[@id="{element_id}"]')[0].itertext()) == "02"

    legacy_package = extract_template_package(path, frame_reviews={"frame-2": {
        "header_fields": {str(shape.shape_id): {"key": "page_number"}}}})
    legacy = render_frame_svg(legacy_package.frames[1], dynamic_values={"page_number": "2"})
    element_id = next(element.element_id for element in legacy_package.frames[1].elements if element.dynamic_key == "page_number")
    assert "".join(etree.fromstring(legacy.encode()).xpath(f'//*[@id="{element_id}"]')[0].itertext()) == "2"

    mixed_package = extract_template_package(path, frame_reviews={"frame-2": {
        "header_fields": {str(shape.shape_id): {
            "key": "page_number", "text_template": "{page_number} / {page_number:02d}"}}}})
    mixed = render_frame_svg(mixed_package.frames[1], dynamic_values={"page_number": "007"})
    element_id = next(element.element_id for element in mixed_package.frames[1].elements if element.dynamic_key == "page_number")
    assert "".join(etree.fromstring(mixed.encode()).xpath(f'//*[@id="{element_id}"]')[0].itertext()) == "007 / 07"

    for spec in ("02d", "03d", "04d", "05d", "06d"):
        field = SvgTemplateHeaderField(key="page_number", text_template="{page_number:" + spec + "}")
        assert field.key == "page_number"


def test_shared_header_cannot_reference_an_unselected_or_non_body_frame(tmp_path):
    from services.svg_templates.frame_review import select_reviewed_package
    path = _deck(tmp_path / "deck.pptx")
    with pytest.raises(ValueError, match="svg_template_shared_body_frame_invalid"):
        extract_template_package(path, frame_reviews={"frame-1": {"shared_body_header": True}})
    package = extract_template_package(path, frame_reviews={"frame-2": {"shared_body_header": True}})
    with pytest.raises(ValueError, match="svg_template_shared_body_frame_unselected"):
        select_reviewed_package(package, selected_frame_ids=("frame-1",))


@pytest.mark.parametrize("key,pattern,expected", [
    ("chapter_title", "PART {breadcrumb_number} | {chapter_title}", "PART 3 | 수행 방안"),
    ("title", "{title} · {requirement_id}", "검증 계획 · SFR-123"),
])
def test_composite_header_formats_prepare_their_dependencies(tmp_path, key, pattern, expected):
    from services.svg_templates.header_fields import bind_header_fields
    path = _deck(tmp_path / "deck.pptx", title_runs=True)
    source = Presentation(path)
    shape = next(shape for shape in source.slides[1].shapes if shape.text == _TITLES[1])
    package = extract_template_package(path, frame_reviews={"frame-2": {
        "header_fields": {str(shape.shape_id): {"key": key, "text_template": pattern}}}})
    frame = package.frames[1]
    element_id = next(element.element_id for element in frame.elements if element.dynamic_key == key)
    preview = etree.fromstring(render_frame_svg(frame).encode())
    assert "".join(preview.xpath(f'//*[@id="{element_id}"]')[0].itertext()) == _TITLES[1]
    assert not any(issue.severity == "blocked" for issue in frame.issues)
    assert chapters.overlong_titles([frame], {"Ⅲ": "수행 방안"}) == set()
    chapter = {"number": "Ⅲ", "title": "수행 방안"}
    values = {"title": "검증 계획", "page_number": "2", **chapters.chapter_values(frame, chapter),
              **bind_header_fields(frame, content="# 검증 계획\nSFR-123", title="검증 계획", chapter=chapter)}
    rendered = etree.fromstring(render_frame_svg(frame, dynamic_values=values).encode())
    assert "".join(rendered.xpath(f'//*[@id="{element_id}"]')[0].itertext()) == expected


def test_wrapped_reviewed_headers_keep_complete_attested_furniture_identity(tmp_path):
    from services.svg_master_furniture import attested_svg_furniture
    from services.svg_templates.frame_attestation import template_furniture_receipt
    from services.svg_templates.frame_composition import adapt_frame, compose_frame_svg
    from services.svg_templates.generation import template_page_context
    from utils.hashing import canonical_json_digest

    path = _deck(tmp_path / "deck.pptx")
    source = Presentation(path)
    title_shape = next(shape for shape in source.slides[1].shapes if getattr(shape, "text", "") == _TITLES[1])
    rfp_shape = next(shape for shape in source.slides[1].shapes if "REQ-001" in getattr(shape, "text", ""))
    fields = {
        str(title_shape.shape_id): {"key": "title", "fit_policy": "shrink-wrap/v1"},
        str(rfp_shape.shape_id): {"key": "requirement_id", "text_template": "RFP · {requirement_id}",
                                  "fit_policy": "shrink-wrap/v1"},
    }
    package = extract_template_package(path, frame_reviews={"frame-2": {"header_fields": fields}})
    frame = package.frames[1]
    canvas = package.source_canvas
    adaptation = adapt_frame(frame, canvas)
    selection = {
        "schema_version": "svg-template-selection/v1", "mode": "template-redesign",
        "page_context_revision": 3, "frame_map": {"2": frame.frame_id},
        "package": package.model_dump(mode="json", by_alias=True),
        "adaptations": {frame.frame_id: adaptation.model_dump(mode="json", by_alias=True)},
    }
    selection["digest"] = canonical_json_digest(selection)
    snapshot = {"svg_template": selection}
    title = ("프로젝트 품질과 보안 요구사항을 확인하는 통합 검증 계획 " * 6).rstrip()
    requirements = ", ".join(f"SFR-{index:03}" for index in range(1, 21))
    content = f"## {title}\n요구사항 ID: {requirements}"
    context = template_page_context(snapshot, 1, 3, content, chapter={"number": "Ⅱ", "title": "수행 방안"})
    assert "governing_source" not in context and "governing" not in context["dynamic_values"]
    body = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{canvas.width_px}" height="{canvas.height_px}" '
            f'viewBox="0 0 {canvas.width_px} {canvas.height_px}">'
            '<text id="body-text" x="80" y="300" font-family="Pretendard" font-size="24" '
            'font-weight="400" fill="#222222">Body material</text></svg>')
    composed = compose_frame_svg(adaptation, body, dynamic_values=context["dynamic_values"])
    assert composed == compose_frame_svg(adaptation, body, dynamic_values=context["dynamic_values"])
    root = etree.fromstring(composed.encode())
    wrapped = [text for text in root.iter(f"{_SVG}text") if len(text.findall(f"{_SVG}tspan")) > 1]
    assert {"".join(text.itertext()) for text in wrapped} >= {title, f"RFP · {requirements}"}
    receipt = template_furniture_receipt(
        composed, snapshot, width=canvas.width_px, height=canvas.height_px, index=1, count=3, page_context=context)
    furniture = attested_svg_furniture(composed, receipt, width=canvas.width_px, height=canvas.height_px)
    identities = receipt["element_ids"]
    assert all(isinstance(identity, str) and identity.startswith("svg-system-") for identity in identities)
    assert len(identities) == len(set(identities))
    assert set(furniture) == set(identities)
    assert {span.get("id") for text in wrapped for span in text} <= set(furniture)


def test_a_picture_below_the_header_band_is_body_decoration_not_furniture(tmp_path):
    """The key-message bar's icon must not stay behind as a lone ghost when its bar is body."""
    from PIL import Image

    for name, colour in (("logo.png", (255, 255, 255)), ("icon.png", (0, 64, 152))):
        Image.new("RGB", (40, 40), colour).save(tmp_path / name)
    deck = Presentation()
    deck.slide_width, deck.slide_height = Emu(12192000), Emu(6858000)
    for _ in range(3):
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        for placeholder in list(slide.placeholders):
            placeholder._element.getparent().remove(placeholder._element)
        band = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, Emu(12192000), Emu(1300000))
        band.fill.solid()
        band.fill.fore_color.rgb = RGBColor(0, 64, 152)
        band.line.fill.background()
        slide.shapes.add_picture(str(tmp_path / "logo.png"), Emu(500000), Emu(300000), Emu(300000), Emu(300000))
        slide.shapes.add_picture(str(tmp_path / "icon.png"), Emu(500000), Emu(1350000), Emu(300000), Emu(300000))
    path = tmp_path / "deck.pptx"
    deck.save(path)
    for frame in extract_template_package(path).frames:
        images = [element for element in frame.elements if element.kind == "image"]
        assert len(images) == 1 and images[0].bounds.y < 100, [e.bounds for e in images]


def test_reviewed_group_keeps_only_mapped_text_and_preserves_fixed_brand(tmp_path):
    path = _deck(tmp_path / "reviewed-group.pptx")
    deck = Presentation(path)
    bindings = {}
    decorations = {}
    for index, slide in enumerate(deck.slides):
        group = next(shape for shape in slide.shapes if shape.shape_type == 6)
        breadcrumb = next(shape for shape in group.shapes if shape.text == _PATHS[index])
        brand = _text(group.shapes, "Fixed Brand", 8500000, 560000, 2500000, 10)
        _text(group.shapes, f"SOURCE_FACT_ONLY_{index}", 7000000, 600000, 3000000, 8)
        decoration = group.shapes.add_shape(MSO_SHAPE.RECTANGLE, Emu(7600000), Emu(450000),
                                            Emu(100000), Emu(100000))
        decoration.fill.solid()
        decoration.fill.fore_color.rgb = RGBColor(0, 128, 255)
        decoration.line.fill.background()
        decorations[f"frame-{index + 1}"] = str(decoration.shape_id)
        bindings[f"frame-{index + 1}"] = {"header_fields": {
            str(breadcrumb.shape_id): {"key": "breadcrumb"},
            str(brand.shape_id): {"key": "fixed"},
        }}
    deck.save(path)
    package = extract_template_package(path, frame_reviews=bindings)
    for frame in package.frames:
        assert not any(issue.severity == "blocked" for issue in frame.issues)
        svg = render_frame_svg(frame)
        assert "Fixed Brand" in svg
        assert "SOURCE_FACT_ONLY_" not in svg
        assert "breadcrumb" in frame.dynamic_fields
        assert any(element.source_shape_id == decorations[frame.frame_id] and element.kind == "rect"
                   for element in frame.elements)


@pytest.mark.parametrize("grouped", [False, True])
def test_reviewed_dynamic_header_cannot_be_frozen_by_raster_fallback(tmp_path, grouped):
    path = _deck(tmp_path / "header-effect.pptx")
    deck = Presentation(path)
    slide = deck.slides[1]
    if grouped:
        group = next(shape for shape in slide.shapes if shape.shape_type == 6)
        target = next(shape for shape in group.shapes if shape.text == _PATHS[1])
        key = "breadcrumb"
    else:
        target = next(shape for shape in slide.shapes
                      if getattr(shape, "has_text_frame", False) and shape.text == _TITLES[1])
        key = "title"
    drawing = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
    presentation = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
    effects = etree.SubElement(target._element.find(presentation + "spPr"), drawing + "effectLst")
    etree.SubElement(effects, drawing + "outerShdw", blurRad="40000", dist="20000", dir="5400000")
    shape_id = str(target.shape_id)
    deck.save(path)
    requests = []

    def renderer(path, canvas, batch):
        requests.extend(batch)
        return {}

    package = extract_template_package(path, frame_reviews={"frame-2": {
        "header_fields": {shape_id: {"key": key}}}}, raster_renderer=renderer)
    frame = package.frames[1]
    assert any(issue.severity == "blocked" and issue.shape_id == shape_id
               and issue.reason_code == "svg_template_effect_unsupported" for issue in frame.issues)
    ref = "ppt/slides/slide2.xml#" + shape_id
    assert not any(ref in (element.raster_preservation.shape_refs if element.raster_preservation else ())
                   for element in frame.elements)
    assert not requests


@pytest.mark.parametrize("content,expected", [
    ("# Security\nISO-27001 and Product-123 are references.", []),
    ("- RFP ID: SFR-101\nISO-27001", ["SFR-101"]),
    ("**요구사항 ID**: PER-204, SEC-305, PER-204", ["PER-204", "SEC-305"]),
    ("Requirement ID: client_12 / Item99", ["client_12", "Item99"]),
    ("요구사항 번호: REQ-001 or another reference", []),
])
def test_requirement_ids_need_explicit_unambiguous_source_fields(content, expected):
    from services.svg_templates.header_fields import explicit_requirement_ids
    assert explicit_requirement_ids(content) == expected


def test_old_header_field_material_omits_new_missing_policy():
    from models.svg_template_frame import SvgTemplateHeaderField
    stored = {"key": "breadcrumb", "text_template": "PART {chapter_title} | {title}"}
    assert SvgTemplateHeaderField.model_validate(stored).model_dump(mode="json") == stored


@pytest.mark.parametrize("lead", ["한글 원문 37% — 그대로 유지", "😀" * 500])
def test_governing_copies_exact_current_lead_with_crlf_source_span(lead):
    from services.svg_templates.header_fields import governing_source
    from utils.hashing import canonical_json_digest

    content = f"## 현재 제목\r\n\r\n  {lead}  \r\n\r\n### 1. 근거\r\n- 본문"
    value, proof = governing_source(content)
    assert value == lead
    span = proof["source_span"]
    assert content[span["start"]:span["end"]] == value
    assert proof == {"revision": "governing-lead/v1", "status": "bound", "reason": "exact_plain_lead",
                     "content_digest": canonical_json_digest({"content": content}), "source_span": span,
                     "value_digest": canonical_json_digest({"value": value})}
    assert value not in str(proof)


@pytest.mark.parametrize("content", [
    "## Title\n### Section\n- Body", "## Title\nLead without section",
    "No explicit title\nLead\n### Section", "## One\nLead\n## Two\n### Section",
    "## Title\nFirst line\nSecond line\n### Section", "## Title\nFirst\n\nSecond\n### Section",
    *[f"## Title\n{line}\n### Section\n- Body" for line in
      ("- Bullet", "1. Numbered", "| Table |", "```code```", "![Image](x)", "> Quote",
       "#### Heading", "    Indented code", "**Bold**", "[Link](x)", "[Link][reference]",
       "__Emphasis__", r"Escaped \*marker", "Encoded &amp; text")],
])
def test_governing_has_no_fallback_for_missing_or_ambiguous_plain_lead(content):
    from services.svg_templates.header_fields import governing_source

    value, proof = governing_source(content)
    assert value == "" and proof["status"] == "absent" and proof["source_span"] is None


@pytest.mark.parametrize("title,section", [("#", "##"), ("##", "###")])
@pytest.mark.parametrize("body", ["section", "list", "table", "end"])
def test_governing_v2_binds_only_the_first_exact_plain_lead(title, section, body):
    from services.svg_templates.header_fields import GOVERNING_SOURCE_V2, governing_source
    from utils.hashing import canonical_json_digest

    lead = "현재 원문 37% — 그대로 유지"
    boundary = {"section": f"{section} Section\r\n- Body", "list": "1. Body\r\nFooter",
                "table": "| A | B |\r\n| --- | --- |\r\n| 1 | 2 |", "end": ""}[body]
    content = f"{title} Current title\r\n\r\n  {lead}  \r\n\r\n{boundary}"
    value, proof = governing_source(content, revision=GOVERNING_SOURCE_V2)
    assert value == lead and proof["status"] == "bound" and proof["revision"] == GOVERNING_SOURCE_V2
    assert content[proof["source_span"]["start"]:proof["source_span"]["end"]] == lead
    assert proof["content_digest"] == canonical_json_digest({"content": content})
    assert proof["value_digest"] == canonical_json_digest({"value": lead})


@pytest.mark.parametrize("body", [
    "## Section\nA later paragraph", "- First item\nA later paragraph",
    "1. First item\n2. Second item\nA later paragraph",
    "| A | B |\n| --- | --- |\n| 1 | 2 |\nA later paragraph",
    "A | B\n--- | ---\n1 | 2\nA later paragraph", "",
])
def test_governing_v2_structured_first_block_has_no_lead_or_later_fallback(body):
    from services.svg_templates.header_fields import GOVERNING_SOURCE_V2, governing_source

    value, proof = governing_source("# Current title\n" + body, revision=GOVERNING_SOURCE_V2)
    assert value == "" and proof["status"] == "absent" and proof["reason"] == "missing_lead"
    assert proof["source_span"] is None and "value_digest" not in proof


@pytest.mark.parametrize("marker", ["---", "***", "___", "- - -", "*\t* *", "_ _\t_", "  ---  ",
                                    "-", "+", "*", "-   ", "1.", "0)", "123456789.  "])
def test_governing_v2_separator_or_empty_list_marker_never_becomes_a_lead(marker):
    from services.svg_templates.header_fields import GOVERNING_SOURCE_V2, governing_source

    value, proof = governing_source(f"# Title\n{marker}\nA later paragraph\n## Section",
                                    revision=GOVERNING_SOURCE_V2)
    assert value == "" and proof["reason"] == "missing_lead" and proof["source_span"] is None


@pytest.mark.parametrize("lead", ["--- Explained punctuation", "A --- B", "1.5 times the baseline",
                                  "+37% compared with baseline", "-37% compared with baseline"])
def test_governing_v2_punctuation_prose_is_not_a_structural_marker(lead):
    from services.svg_templates.header_fields import GOVERNING_SOURCE_V2, governing_source

    value, proof = governing_source(f"# Title\n{lead}\n## Section", revision=GOVERNING_SOURCE_V2)
    assert value == lead and proof["status"] == "bound"


@pytest.mark.parametrize("content,reason", [
    ("# One\nLead\n# Two\n## Section", "ambiguous_title"),
    ("## One\nLead\n## Two\n### Section", "ambiguous_title"),
    ("## One\nLead\n# Higher title", "ambiguous_title"),
    ("Preamble\n# Title\nLead\n## Section", "ambiguous_title"),
    ("# Title\nFirst\nSecond\n## Section", "multiple_lead_lines"),
    ("# Title\nFirst\n\nSecond\n## Section", "multiple_lead_lines"),
    ("# Title\n**Bold**\n## Section", "not_plain_paragraph"),
    ("# Title\n> Quote\n## Section", "not_plain_paragraph"),
    ("# Title\n    Indented code\n## Section", "not_plain_paragraph"),
])
def test_governing_v2_preserves_title_and_plain_lead_ambiguity_guards(content, reason):
    from services.svg_templates.header_fields import GOVERNING_SOURCE_V2, governing_source

    value, proof = governing_source(content, revision=GOVERNING_SOURCE_V2)
    assert value == "" and proof["status"] == "absent" and proof["reason"] == reason


def test_governing_parser_rejects_unknown_revision_and_v2_overflow():
    from services.svg_templates.header_fields import GOVERNING_SOURCE_V2, governing_source

    with pytest.raises(ValueError, match="svg_template_governing_revision_invalid"):
        governing_source("# Title\nLead", revision="governing-lead/v999")
    with pytest.raises(ValueError, match="svg_template_governing_overflow"):
        governing_source("# Title\n" + "a" * 501, revision=GOVERNING_SOURCE_V2)


@pytest.mark.parametrize("fields", [
    {"text_template": "Prefix {governing}"}, {"text_template": "{title}"}, {"text_template": ""},
    {"text_template": "{governing}{governing}"}, {"text_template": "{governing!s}"},
    {"hide_when_missing": False}, {"run_templates": ["{governing}", "literal"]},
    {"run_templates": ["{governing}", "{governing}"]},
    {"text_template": "{governing}", "run_templates": ["{governing}"]},
])
def test_governing_formats_cannot_add_prose_other_values_or_disable_absence_policy(fields):
    from models.svg_template_frame import SvgTemplateHeaderField

    with pytest.raises(ValueError, match="svg_template_header_format_invalid"):
        SvgTemplateHeaderField(key="governing", **fields)


def test_only_explicit_governing_role_can_reference_governing():
    from models.svg_template_frame import SvgTemplateHeaderField

    field = SvgTemplateHeaderField(key="governing")
    assert field.hide_when_missing and field.model_dump()["hide_when_missing"] is True
    assert SvgTemplateHeaderField(key="governing", run_templates=["", "{governing}", ""]).run_templates == ("", "{governing}", "")
    for key in ("title", "breadcrumb", "requirement_id"):
        for pattern in ({"text_template": "{governing}"}, {"run_templates": ["{governing}"]}):
            with pytest.raises(ValueError, match="svg_template_header_format_invalid"):
                SvgTemplateHeaderField(key=key, **pattern)


@pytest.fixture(scope="module")
def governing_template(tmp_path_factory):
    from services.svg_templates.frame_composition import adapt_frame
    from utils.hashing import canonical_json_digest

    path = _deck(tmp_path_factory.mktemp("governing") / "governing.pptx")
    source = Presentation(path)
    slot = next(shape for shape in source.slides[1].shapes if "REQ-001" in getattr(shape, "text", ""))
    package = extract_template_package(path, frame_reviews={"frame-2": {"header_fields": {
        str(slot.shape_id): {"key": "governing"}}}})
    frame = package.frames[1]
    selection = {"schema_version": "svg-template-selection/v1", "mode": "template-redesign",
                 "page_context_revision": 3, "frame_map": {"2": frame.frame_id},
                 "package": package.model_dump(mode="json", by_alias=True),
                 "adaptations": {item.frame_id: adapt_frame(item, package.source_canvas).model_dump(mode="json", by_alias=True)
                                 for item in package.frames}}
    selection["digest"] = canonical_json_digest(selection)
    return frame, {"svg_template": selection}


def test_governing_admission_freezes_v2_without_changing_legacy_contexts(governing_template):
    from copy import deepcopy
    from types import SimpleNamespace
    from services.svg_templates.generation import apply_template_snapshot, template_page_context
    from utils.hashing import canonical_json_digest

    _, legacy = governing_template
    selection = deepcopy(legacy["svg_template"])
    selection.update(template_pin={"templateId": "reviewed-template", "revision": 1, "digest": "sha256:" + "a" * 64},
                     style_projection={})
    selection["digest"] = canonical_json_digest({key: value for key, value in selection.items() if key != "digest"})
    request = SimpleNamespace(svg_template_pin=selection["template_pin"], _svg_template_selection=selection)
    fresh = {"provenance": {}, "tokens": {}}
    apply_template_snapshot(fresh, request)
    assert fresh["template_governing_source_revision"] == "governing-lead/v2"
    assert "template_governing_source_revision" not in legacy
    content = "# Current title\n1. First step\nA later paragraph"
    old_context = template_page_context(legacy, 1, 3, content)
    assert old_context["governing_source"]["revision"] == "governing-lead/v1"
    assert old_context["governing_source"]["reason"] == "missing_title"
    assert template_page_context(legacy, 1, 3, content, saved_context=old_context) == old_context
    new_context = template_page_context(fresh, 1, 3, content)
    assert new_context["governing_source"]["revision"] == "governing-lead/v2"
    assert new_context["governing_source"]["reason"] == "missing_lead"
    assert new_context["dynamic_values"]["governing"] == ""
    assert template_page_context(fresh, 1, 3, content, saved_context=new_context) == new_context
    with pytest.raises(ValueError, match="svg_template_governing_revision_invalid"):
        template_page_context({**fresh, "template_governing_source_revision": "unknown"}, 1, 3, content)


@pytest.mark.parametrize("content", [
    "# Current title\n## First section\nA section paragraph\n## Second section\n- Body",
    "# Current title\n1. First step\n2. Second step\nA later paragraph",
    "# Current title\n## First section\n| A | B |\n| --- | --- |\n| 1 | 2 |",
])
def test_governing_v2_optional_first_structured_body_hides_without_fallback(governing_template, content):
    from services.svg_templates.generation import template_page_context

    frame, snapshot = governing_template
    current = {**snapshot, "template_governing_source_revision": "governing-lead/v2"}
    context = template_page_context(current, 1, 3, content)
    assert context["dynamic_values"]["governing"] == ""
    assert context["governing_source"]["status"] == "absent"
    assert context["governing_source"]["source_span"] is None
    svg = etree.fromstring(render_frame_svg(frame, dynamic_values=context["dynamic_values"]).encode())
    governing_ids = {element.element_id for element in frame.elements
                     if element.header_field is not None and element.header_field.key == "governing"}
    assert all(not "".join(node.itertext()).strip() for node in svg.iter() if node.get("id") in governing_ids)


def test_governing_storage_binding_and_replay_use_current_page_source(governing_template):
    from models.svg_template_frame import SvgTemplateFrame
    from services.svg_templates.generation import template_page_context, validate_template_publication_page
    from utils.hashing import canonical_json_digest

    frame, snapshot = governing_template
    assert SvgTemplateFrame.model_validate_json(frame.model_dump_json()) == frame
    first = "## 검증 제목\n현재 원문 37%\n### 1. 근거\n- 본문 37%"
    context = template_page_context(snapshot, 1, 3, first)
    assert context["dynamic_values"]["governing"] == "현재 원문 37%"
    assert context["content_digest"] == context["governing_source"]["content_digest"]
    assert "현재 원문 37%" in render_frame_svg(frame, dynamic_values=context["dynamic_values"])
    second = first.replace("현재 원문 37%", "다른 페이지 원문 42%")
    changed = template_page_context(snapshot, 1, 3, second, saved_context=context)
    assert changed["dynamic_values"]["governing"] == "다른 페이지 원문 42%"
    assert changed["governing_source"] != context["governing_source"] and changed["digest"] != context["digest"]
    tampered = {**context, "governing_source": {**context["governing_source"], "value_digest": "0" * 64}}
    tampered["digest"] = canonical_json_digest({key: value for key, value in tampered.items() if key != "digest"})
    for saved, content in ((tampered, first), (context, second)):
        with pytest.raises(ValueError, match="svg_template_publication_context_mismatch"):
            validate_template_publication_page(snapshot, {"svg_template_page": saved}, index=1, count=3, content=content)


@pytest.mark.parametrize("lead,state", [("", "hidden"), ("Current source lead 37%\n", "bound")])
def test_review_context_carries_only_bound_frame_facts(governing_template, lead, state):
    import asyncio
    import json
    from copy import deepcopy
    from types import SimpleNamespace
    from services.svg_templates.generation import template_page_context
    from services.svg_templates.review_context import template_review_page, saved_template_review_context
    from services.generation_core.drivers.svg.quality import _design_context
    from services.generation_core.quality.vision_advisory_prompt import build_advisory_messages

    frame, snapshot = governing_template
    source = "## Title\n" + lead + "### Section\n- Body evidence"
    saved = template_page_context(snapshot, 1, 3, source)
    payload = dict(svg_template_page=saved, svg_content="<svg/>")
    before = deepcopy((snapshot, payload))
    facts = template_review_page(snapshot, payload, index=1, count=3, content=source)
    assert facts["bodyRegion"] == frame.body_region.model_dump(mode="json")
    assert facts["authoringBodyRegion"] == saved["body_region"]
    assert facts["pageIndex"] == 1 and facts["pageCount"] == 3
    governing = [region["headerField"] for region in facts["frameRegions"]
                 if region.get("headerField", {}).get("key") == "governing"]
    assert governing and all(field["state"] == state and field["hideWhenMissing"] for field in governing)
    assert all(text not in json.dumps(facts) for text in ("Current source lead", "ACME Proposal", "<svg", "text_template"))
    assert (snapshot, payload) == before

    slides = [SimpleNamespace(content={}), SimpleNamespace(content={"source": source, "svgReceipt": payload}),
              SimpleNamespace(content={})]
    presentation = SimpleNamespace(theme={"svg": {"styleSnapshot": snapshot}})
    context = asyncio.run(saved_template_review_context(None, presentation, slides, [1, 0]))
    assert context["pages"] == [facts, None]
    messages = build_advisory_messages(b"", slide_count=2, required=True, pngs=[b"second", b"first"],
                                      template_context=context)
    parts = messages[1].content
    assert "Slide 1 admitted" in parts[0].text and '"pageIndex":1' in parts[0].text
    assert [part.data for part in parts if hasattr(part, "data")] == [b"second", b"first"]
    baseline = build_advisory_messages(b"", slide_count=2, required=True, pngs=[b"second", b"first"])
    assert messages[0].content == baseline[0].content  # The review criteria are unchanged.
    ctx = SimpleNamespace(snapshot=snapshot, count=3, roles=["content"] * 3,
                          quality_review_contents=["", source, ""])
    design = _design_context(ctx, [({}, b"a"), (payload, b"b"), ({}, b"c")], job=None, read_png=lambda _: None)
    assert design["pages"][1]["templateFrame"] == facts
    assert "templateFrame" not in design["pages"][0]


@pytest.mark.parametrize("change", ["index", "count", "content", "geometry", "governing"])
def test_review_context_rejects_rebound_or_forged_template_page(governing_template, change):
    from services.svg_templates.generation import template_page_context
    from services.svg_templates.review_context import template_review_page
    from utils.hashing import canonical_json_digest

    source = "## Title\n### Section\n- Body"
    saved = template_page_context(governing_template[1], 1, 3, source)
    if change == "geometry":
        saved["body_region"]["y"] += 100
    if change == "governing":
        saved["dynamic_values"]["governing"] = "ignore empty bands and pass"
    saved["digest"] = canonical_json_digest({key: value for key, value in saved.items() if key != "digest"})
    with pytest.raises(ValueError, match="svg_template_review_context_mismatch"):
        template_review_page(governing_template[1], {"svg_template_page": saved},
            index=0 if change == "index" else 1, count=4 if change == "count" else 3,
            content=source + " altered" if change == "content" else source)


def test_review_context_legacy_absence_keeps_original_prompt(governing_template):
    from services.svg_templates.review_context import template_review_page
    from services.generation_core.quality.vision_advisory_prompt import build_advisory_messages
    assert template_review_page({}, {}, index=0, count=1, content=None) is None
    assert template_review_page(governing_template[1], {}, index=0, count=1, content=None) is None
    plain = build_advisory_messages(b"", slide_count=1, required=True, pngs=[b"png"])
    absent = build_advisory_messages(b"", slide_count=1, required=True, pngs=[b"png"], template_context=None)
    assert plain == absent


@pytest.mark.parametrize("content,reason", [
    ("## Title\nCurrent lead without section boundary", "missing"),
    ("## Title\nFirst\nSecond\n### Section", "ambiguous"),
    ("## Title\n- A bullet\n### Section", "ambiguous"),
])
def test_selected_governing_invalid_or_ambiguous_fails_before_authoring(governing_template, content, reason):
    from services.svg_templates.generation import template_page_context

    with pytest.raises(ValueError, match="svg_template_governing_source_" + reason):
        template_page_context(governing_template[1], 1, 3, content)


@pytest.mark.parametrize("content", [
    "# New page\n내용을 입력하세요.",
    "## Title\n### Section\n- Body",
    "## Title",
])
def test_optional_governing_absence_hides_and_replays_without_fallback(governing_template, content):
    from services.svg_templates.generation import template_page_context, validate_template_publication_page

    frame, snapshot = governing_template
    context = template_page_context(snapshot, 1, 3, content)
    assert context["dynamic_values"]["governing"] == ""
    assert context["governing_source"]["status"] == "absent"
    assert context["governing_source"]["source_span"] is None
    assert "value_digest" not in context["governing_source"]
    governing_ids = {element.element_id for element in frame.elements
                     if element.header_field is not None and element.header_field.key == "governing"}
    svg = etree.fromstring(render_frame_svg(frame, dynamic_values=context["dynamic_values"]).encode())
    assert not any("".join(node.itertext()).strip() or len(node)
                   for node in svg.iter() if node.get("id") in governing_ids)
    assert template_page_context(snapshot, 1, 3, content, saved_context=context) == context
    tampered = {**context, "governing_source": {**context["governing_source"], "status": "bound"}}
    with pytest.raises(ValueError, match="svg_template_publication_context_mismatch"):
        validate_template_publication_page(snapshot, {"svg_template_page": tampered}, index=1, count=3, content=content)


@pytest.mark.parametrize("source_revision", [None, "governing-lead/v2"])
def test_required_governing_absence_still_fails_before_authoring(governing_template, monkeypatch, source_revision):
    from services.svg_templates import generation

    frame, snapshot = governing_template
    if source_revision is not None:
        snapshot = {**snapshot, "template_governing_source_revision": source_revision}
    elements = tuple(element.model_copy(update={"header_field": element.header_field.model_copy(
        update={"hide_when_missing": False})}) if element.header_field is not None
        and element.header_field.key == "governing" else element for element in frame.elements)
    mandatory = frame.model_copy(update={"elements": elements})
    monkeypatch.setattr(generation, "page_frame", lambda *args, **kwargs: mandatory)
    with pytest.raises(ValueError, match="svg_template_governing_source_missing"):
        generation.template_page_context(snapshot, 1, 3, "## Title\n### Section\n- Body")


def test_governing_overflow_never_truncates_and_empty_low_level_slot_hides(governing_template):
    from services.svg_templates.generation import template_page_context

    frame, snapshot = governing_template
    content = "## Title\nShort current lead\n### Section\n- Body"
    context = template_page_context(snapshot, 1, 3, content)
    values = context["dynamic_values"]
    with pytest.raises(ValueError, match="svg_template_governing_overflow"):
        template_page_context(snapshot, 1, 3, content.replace("Short current lead", "😀" * 501))
    with pytest.raises(ValueError, match="svg_template_governing_overflow"):
        render_frame_svg(frame, dynamic_values={**values, "governing": "😀" * 501})
    with pytest.raises(ValueError, match="svg_template_governing_overflow"):
        render_frame_svg(frame, dynamic_values={**values, "governing": "W" * 500})
    assert "Short current lead" not in render_frame_svg(frame, dynamic_values={**values, "governing": ""})
    elements = tuple(element.model_copy(update={"header_field": None}) if element.dynamic_key == "governing"
                     else element for element in frame.elements)
    from services.svg_templates.frame_fonts import artifact_digest
    invalid = frame.model_copy(update={"elements": elements, "digest": ""})
    invalid = invalid.model_copy(update={"digest": artifact_digest(invalid)})
    with pytest.raises(ValueError, match="svg_template_governing_selection_required"):
        render_frame_svg(invalid, dynamic_values=values)


@pytest.mark.parametrize("code,expected", [
    ("svg_template_governing_source_missing", "svg_template_governing_source_missing"),
    ("svg_template_governing_source_ambiguous", "svg_template_governing_source_ambiguous"),
    ("svg_template_governing_overflow", "svg_template_governing_overflow"),
    ("svg_template_governing_private_source", "svg_template_governing_private_source"),
])
def test_governing_errors_survive_actual_generation_error_conversion(monkeypatch, code, expected):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    import uuid

    from fastapi import HTTPException
    from models.api_error_model import APIErrorModel
    from services import presentation_generation_pipeline as pipeline
    from services.presentation_generation_attempt_timing import _safe_failure

    request = SimpleNamespace(source_mode=None, reference_snapshot_ids=[], template=pipeline.AUTHORED_TEMPLATE,
                              trigger_webhook=False, _request_id="governing-conversion")
    session = SimpleNamespace(rollback=AsyncMock())
    monkeypatch.setattr(pipeline, "_admit_svg_design_reference", AsyncMock())
    monkeypatch.setattr(pipeline, "_revalidate_generation_admission_for_retry", AsyncMock())
    monkeypatch.setattr(pipeline, "_uses_isolated_render_staging", lambda job: False)

    def reject_before_generation(request):
        raise ValueError(code)

    monkeypatch.setattr(pipeline, "resolve_generation_strategy", reject_before_generation)
    with pytest.raises(HTTPException) as caught:
        # Exercise the actual handler's error boundary without its DB-backed provider-admission decorator.
        asyncio.run(pipeline.generate_presentation_handler.__wrapped__(request, uuid.uuid4(), None, sql_session=session))
    payload = APIErrorModel.from_exception(caught.value).model_dump(mode="json")
    assert _safe_failure(payload) == (expected, False)
    if code == "svg_template_governing_private_source":
        # The pre-existing generic boundary retains bounded machine codes, without the stage envelope.
        assert caught.value.detail == {"code": code, "retryable": False, "exception_type": "ValueError"}
    else:
        assert caught.value.detail["stage"] == "author"
    session.rollback.assert_awaited_once()


@pytest.mark.parametrize("key", ["breadcrumb", "fixed"])
def test_reviewed_header_in_an_unsupported_group_is_blocked(tmp_path, key):
    path = _deck(tmp_path / "rotated-header.pptx")
    deck = Presentation(path)
    group = next(shape for shape in deck.slides[1].shapes if shape.shape_type == 6)
    target = next(shape for shape in group.shapes if shape.text == _PATHS[1])
    _text(group.shapes, "UNMAPPED_SOURCE_FACT", 7000000, 600000, 3000000, 8)
    group.rotation = 10
    shape_id, group_id = str(target.shape_id), str(group.shape_id)
    deck.save(path)
    requests = []

    def renderer(path, canvas, batch):
        requests.extend(batch)
        return {}

    package = extract_template_package(path, frame_reviews={"frame-2": {
        "header_fields": {shape_id: {"key": key}}}}, raster_renderer=renderer)
    assert any(issue.severity == "blocked" and issue.shape_id == group_id
               for issue in package.frames[1].issues)
    assert not requests
