"""Chapter tabs: detected per layout, planned per deck, filled per page."""

import asyncio
from types import SimpleNamespace

import pytest
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.text import MSO_AUTO_SIZE
from pptx.util import Emu, Pt

from models.presentation_outline_model import PresentationOutlineModel, SlideOutlineModel
from services.svg_templates import chapters
from services.svg_templates.frame import extract_template_package
from utils.llm_calls.plan_template_chapters import parse_template_chapters


def _chapter_deck(path, labels=(("Ⅰ", "회사소개"), ("Ⅱ", "인력 투입"), ("Ⅲ", "수행전략"))):
    """One layout per chapter; each layout's tab names its chapter."""
    deck = Presentation()
    deck.slide_width, deck.slide_height = Emu(12192000), Emu(6858000)
    layouts = list(deck.slide_layouts)[:len(labels)]
    for layout, (number, title) in zip(layouts, labels, strict=True):
        for placeholder in list(layout.placeholders):
            placeholder._element.getparent().remove(placeholder._element)
        slide = deck.slides.add_slide(layout)
        for placeholder in list(slide.placeholders):
            placeholder._element.getparent().remove(placeholder._element)
        for text, top in ((number, 50000), (title, 500000)):
            box = slide.shapes.add_textbox(Emu(457200), Emu(top), Emu(1400000), Emu(420000))
            box.text_frame.auto_size = MSO_AUTO_SIZE.NONE
            run = box.text_frame.paragraphs[0].add_run()
            run.text, run.font.size, run.font.name = text, Pt(11), "Pretendard"
            run.font.color.rgb = RGBColor(20, 20, 20)
            element = box._element
            element.getparent().remove(element)
            layout.shapes._spTree.append(element)
    deck.save(path)
    return path


def test_chapter_tabs_are_detected_across_chapter_layouts(tmp_path):
    package = extract_template_package(_chapter_deck(tmp_path / "deck.pptx"))
    for frame in package.frames:
        assert {"chapter_number", "chapter_title"} <= set(frame.dynamic_fields), frame.frame_id
    assert chapters.number_style(package.frames) == "roman-unicode"


def test_a_chapter_plan_must_cover_the_deck_in_order():
    content = {"chapters": [{"start": 2, "title": "제안 개요"}, {"start": 4, "title": "수행 방안"}]}
    assert parse_template_chapters(content, 8, max_title_chars=8, max_chapters=9) == [(1, "제안 개요"), (3, "수행 방안")]
    for bad in ({"chapters": []}, {"chapters": [{"start": 1, "title": "가"}]},
                {"chapters": [{"start": 1, "title": "가"}, {"start": 1, "title": "나"}]},
                {"chapters": [{"start": 2, "title": "가"}, {"start": 9, "title": "나"}]},
                {"chapters": [{"start": 2, "title": "아주 긴 장 이름입니다"}]}):
        with pytest.raises(ValueError, match="svg_template_chapter_plan_invalid"):
            parse_template_chapters(bad, 8, max_title_chars=8, max_chapters=9)


def test_numbers_follow_the_source_style():
    assert [chapters.format_number(i, "roman-unicode") for i in range(3)] == ["Ⅰ", "Ⅱ", "Ⅲ"]
    assert chapters.format_number(1, "zero-padded") == "02" and chapters.format_number(1, "arabic") == "2"
    assert chapters.format_number(3, "roman-ascii") == "IV"


def test_every_page_gets_its_chapter_and_a_saved_page_keeps_it(tmp_path):
    outline = PresentationOutlineModel(slides=[SlideOutlineModel(content=f"# 쪽 {i}") for i in range(5)])
    titles = chapters.assign_chapters(outline, [(1, "제안 개요"), (3, "수행 방안")], "roman-unicode")
    assert titles == {"Ⅰ": "제안 개요", "Ⅱ": "수행 방안"}
    assert outline.slides[0].chapter is None
    assert [slide.chapter["number"] for slide in outline.slides[1:]] == ["Ⅰ", "Ⅰ", "Ⅱ", "Ⅱ"]
    # Outlines without chapters keep their old JSON (and digests).
    assert "chapter" not in SlideOutlineModel(content="x").model_dump()

    package = extract_template_package(_chapter_deck(tmp_path / "deck.pptx"))
    frame = package.frames[0]
    values = chapters.chapter_values(frame, outline.slides[3].chapter)
    assert values == {"chapter_number": "Ⅱ", "chapter_title": "수행 방안"}
    assert chapters.chapter_values(frame, None, cover=True) == {"chapter_number": "", "chapter_title": ""}
    with pytest.raises(ValueError, match="svg_template_chapter_missing"):
        chapters.chapter_values(frame, None)
    assert chapters.chapter_from_context({"dynamic_values": values}) == {"number": "Ⅱ", "title": "수행 방안"}
    assert chapters.chapter_from_context({"dynamic_values": {"title": "x"}}) is None
    # A cover published with empty chapter fields has no chapter on refresh either.
    cover = chapters.chapter_values(frame, None, cover=True)
    saved = chapters.chapter_from_context({"dynamic_values": cover})
    assert saved is None
    assert chapters.chapter_values(frame, saved, cover=True) == cover


def test_a_chapter_name_that_does_not_fit_the_tab_is_reported(tmp_path):
    package = extract_template_package(_chapter_deck(tmp_path / "deck.pptx"))
    frames = [frame for frame in package.frames]
    assert not chapters.overlong_titles(frames, {"Ⅰ": "개요"})
    assert chapters.overlong_titles(frames, {"Ⅰ": "아주아주 긴 장 이름이 탭을 넘칩니다 정말로"}) == {"Ⅰ"}


def test_planning_retries_once_with_a_smaller_budget_then_fails(monkeypatch, tmp_path):
    package = extract_template_package(_chapter_deck(tmp_path / "deck.pptx"))
    monkeypatch.setattr(chapters, "chapter_frames", lambda selection: list(package.frames))
    calls = []

    async def plan(titles, *, max_title_chars, language):
        calls.append(max_title_chars)
        return [(0, "아주아주 긴 장 이름이 탭을 넘칩니다 정말로")]

    import utils.llm_calls.plan_template_chapters as planner
    monkeypatch.setattr(planner, "plan_template_chapters", plan)
    outline = PresentationOutlineModel(slides=[SlideOutlineModel(content="# 표지"), SlideOutlineModel(content="# 하나"),
                                               SlideOutlineModel(content="# 둘")])
    request = SimpleNamespace(_svg_template_selection={"mode": "template-redesign"}, language="Korean")
    with pytest.raises(ValueError, match="svg_template_chapter_title_too_long"):
        asyncio.run(chapters.plan_outline_chapters(request, outline))
    assert len(calls) == 2 and calls[1] < calls[0]

    async def short(titles, *, max_title_chars, language):
        return [(1, "개요"), (2, "방안")]

    monkeypatch.setattr(planner, "plan_template_chapters", short)
    asyncio.run(chapters.plan_outline_chapters(request, outline))
    assert [slide.chapter for slide in outline.slides] == [None, {"number": "Ⅰ", "title": "개요"},
                                                          {"number": "Ⅱ", "title": "방안"}]


def _selection_snapshot(package):
    from services.svg_templates.frame import adapt_template_frame
    from utils.hashing import canonical_json_digest

    dumped = package.model_dump(mode="json", by_alias=True)
    adaptations = {frame.frame_id: adapt_template_frame(frame, frame.source_canvas).model_dump(mode="json", by_alias=True)
                   for frame in package.frames}
    selection = {"template_pin": {"templateId": "t", "revision": 1, "digest": "sha256:" + "a" * 64},
                 "mode": "template-redesign", "package": dumped, "style_projection": {}, "adaptations": adaptations,
                 "source_snapshot_id": "s", "version_id": "v", "schema_version": "svg-template-selection/v1",
                 "frame_map": {}, "canvas": dumped["source_canvas"]}
    selection["digest"] = canonical_json_digest(selection)
    return {"svg_template": selection}


def test_the_outline_preflight_fills_chapter_tabs_from_the_outline(tmp_path):
    """A live run failed with svg_template_chapter_missing: the preflight built
    page contexts without the outline's chapters."""
    from services.svg_templates.generation import preflight_template_outline

    snapshot = _selection_snapshot(extract_template_package(_chapter_deck(tmp_path / "deck.pptx")))
    outline = PresentationOutlineModel(slides=[SlideOutlineModel(content=f"# 쪽 {i}") for i in range(3)])
    with pytest.raises(ValueError, match="svg_template_chapter_missing"):
        preflight_template_outline(snapshot, outline)
    chapters.assign_chapters(outline, [(1, "개요"), (2, "방안")], "roman-unicode")
    preflight_template_outline(snapshot, outline)


def test_the_cover_belongs_to_no_chapter_and_the_first_body_page_starts_chapter_one():
    """Page 1 is the cover: a plan that starts a chapter there is invalid, and the
    first body page (page 2 here) starts chapter Ⅰ."""
    from utils.llm_calls.plan_template_chapters import build_template_chapter_messages

    content = {"chapters": [{"start": 2, "title": "회사 개요"}, {"start": 5, "title": "수행 방안"}]}
    plan = parse_template_chapters(content, 8, max_title_chars=8, max_chapters=9)
    assert plan == [(1, "회사 개요"), (4, "수행 방안")]
    with pytest.raises(ValueError, match="svg_template_chapter_plan_invalid"):
        parse_template_chapters({"chapters": [{"start": 1, "title": "표지"}]}, 8, max_title_chars=8, max_chapters=9)
    with pytest.raises(ValueError, match="svg_template_chapter_plan_invalid"):
        # A page between the cover and the first chapter would have no chapter for its tab.
        parse_template_chapters({"chapters": [{"start": 3, "title": "개요"}]}, 8, max_title_chars=8, max_chapters=9)

    outline = PresentationOutlineModel(slides=[SlideOutlineModel(content=f"# 쪽 {i}") for i in range(8)])
    titles = chapters.assign_chapters(outline, plan, "roman-unicode")
    assert titles == {"Ⅰ": "회사 개요", "Ⅱ": "수행 방안"}
    assert outline.slides[0].chapter is None
    assert [slide.chapter["number"] for slide in outline.slides[1:]] == ["Ⅰ"] * 3 + ["Ⅱ"] * 4

    messages = build_template_chapter_messages(["표지", "목차", "회사 개요"], max_title_chars=8,
                                               language="Korean", max_chapters=9)
    assert "cover" in messages[0].content and "starts at page 2" in messages[0].content


def test_a_saved_plan_with_an_uncovered_cover_is_reused_not_planned_again(monkeypatch, tmp_path):
    package = extract_template_package(_chapter_deck(tmp_path / "deck.pptx"))
    monkeypatch.setattr(chapters, "chapter_frames", lambda selection: list(package.frames))

    async def never(*args, **kwargs):
        raise AssertionError("a saved chapter plan is not planned again")

    import utils.llm_calls.plan_template_chapters as planner
    monkeypatch.setattr(planner, "plan_template_chapters", never)
    outline = PresentationOutlineModel(slides=[SlideOutlineModel(content="# 표지"), SlideOutlineModel(content="# 하나")])
    chapters.assign_chapters(outline, [(1, "개요")], "roman-unicode")
    request = SimpleNamespace(_svg_template_selection={"mode": "template-redesign"}, language="Korean")
    asyncio.run(chapters.plan_outline_chapters(request, outline))
    assert outline.slides[0].chapter is None
    assert outline.slides[1].chapter == {"number": "Ⅰ", "title": "개요"}


def test_a_partly_planned_outline_is_planned_again_and_a_cover_alone_is_not_planned(monkeypatch, tmp_path):
    package = extract_template_package(_chapter_deck(tmp_path / "deck.pptx"))
    monkeypatch.setattr(chapters, "chapter_frames", lambda selection: list(package.frames))
    calls = []

    async def plan(page_titles, **kwargs):
        calls.append(len(page_titles))
        return [(1, "개요")]

    import utils.llm_calls.plan_template_chapters as planner
    monkeypatch.setattr(planner, "plan_template_chapters", plan)
    request = SimpleNamespace(_svg_template_selection={"mode": "template-redesign"}, language="Korean")
    outline = PresentationOutlineModel(slides=[SlideOutlineModel(content=f"# 쪽 {i}") for i in range(3)])
    outline.slides[1].chapter = {"number": "Ⅰ", "title": "개요"}  # page 3 has none
    asyncio.run(chapters.plan_outline_chapters(request, outline))
    assert calls == [3] and outline.slides[2].chapter == {"number": "Ⅰ", "title": "개요"}

    cover_only = PresentationOutlineModel(slides=[SlideOutlineModel(content="# 표지")])
    asyncio.run(chapters.plan_outline_chapters(request, cover_only))
    assert calls == [3] and cover_only.slides[0].chapter is None


@pytest.mark.parametrize("reviewed,optional,supplied,expected_calls", [
    (True, True, False, 0),
    (True, True, True, 0),
    (True, False, False, 1),
    (False, True, False, 1),
])
def test_optional_reviewed_path_uses_only_supplied_chapters(
        monkeypatch, reviewed, optional, supplied, expected_calls):
    from services.svg_templates.header_fields import bind_header_fields
    from models.svg_template_frame import SvgTemplateHeaderField

    field = SvgTemplateHeaderField(key="breadcrumb", hide_when_missing=optional) if reviewed else None
    frame = SimpleNamespace(dynamic_fields=("breadcrumb",), elements=(
        SimpleNamespace(dynamic_key="breadcrumb", header_field=field),))
    monkeypatch.setattr(chapters, "chapter_frames", lambda selection: [frame])
    checked = []
    monkeypatch.setattr(chapters, "overlong_titles", lambda frames, titles: checked.append(titles) or set())
    calls = []

    async def plan(titles, **kwargs):
        calls.append(titles)
        return [(1, "Overview")]

    import utils.llm_calls.plan_template_chapters as planner
    monkeypatch.setattr(planner, "plan_template_chapters", plan)
    outline = PresentationOutlineModel(slides=[SlideOutlineModel(content="## Cover"),
        SlideOutlineModel(content="## Contents"), SlideOutlineModel(content="## Review responsibilities")])
    explicit = {"number": "II", "title": "Operations"}
    if supplied:
        # A partial explicit plan is valid for optional slots; missing pages stay empty.
        outline.slides[2].chapter = explicit.copy()
    request = SimpleNamespace(_svg_template_selection={"mode": "template-redesign"}, language="English")
    asyncio.run(chapters.plan_outline_chapters(request, outline))
    assert len(calls) == expected_calls
    if expected_calls:
        assert outline.slides[2].chapter == {"number": "Ⅰ", "title": "Overview"}
    else:
        assert outline.slides[1].chapter is None
        assert outline.slides[2].chapter == (explicit if supplied else None)
        values = bind_header_fields(frame, content=outline.slides[2].content,
            title="Review responsibilities", chapter=outline.slides[2].chapter)
        assert values["breadcrumb"] == ("Operations › Review responsibilities" if supplied else "")
        assert checked == [{"II": "Operations"} if supplied else {}]
