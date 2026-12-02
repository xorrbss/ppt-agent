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
    assert ">02</text>" in padded

    legacy_package = extract_template_package(path, frame_reviews={"frame-2": {
        "header_fields": {str(shape.shape_id): {"key": "page_number"}}}})
    legacy = render_frame_svg(legacy_package.frames[1], dynamic_values={"page_number": "2"})
    assert ">2</text>" in legacy

    mixed_package = extract_template_package(path, frame_reviews={"frame-2": {
        "header_fields": {str(shape.shape_id): {
            "key": "page_number", "text_template": "{page_number} / {page_number:02d}"}}}})
    mixed = render_frame_svg(mixed_package.frames[1], dynamic_values={"page_number": "007"})
    assert ">007 / 07</text>" in mixed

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
    assert _TITLES[1] in render_frame_svg(frame)
    assert not any(issue.severity == "blocked" for issue in frame.issues)
    assert chapters.overlong_titles([frame], {"Ⅲ": "수행 방안"}) == set()
    chapter = {"number": "Ⅲ", "title": "수행 방안"}
    values = {"title": "검증 계획", "page_number": "2", **chapters.chapter_values(frame, chapter),
              **bind_header_fields(frame, content="# 검증 계획\nSFR-123", title="검증 계획", chapter=chapter)}
    assert expected in render_frame_svg(frame, dynamic_values=values)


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
