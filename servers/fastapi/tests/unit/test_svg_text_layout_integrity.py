"""Deterministic text-layout checks on a measured SVG page.

The 2026-11-14 sample passed the vision review with text 4.3px past its card,
5px from a card edge and printed at 14-15px. These tests rebuild that measured
geometry (the browser metrics the renderer records) and pin both the failures
and the clean cases the checks must leave alone.
"""
from __future__ import annotations

import asyncio
import json
from copy import deepcopy

import pytest

from services.document_canvas import document_canvas_for_orientation, document_canvas_from_source_slide_size
from services.document_canvas_generation import svg_readability_policy
from services.generation_core.authoring.author_slide_svg import SvgAuthorResult
from services.generation_core.drivers.svg import text_layout_integrity as layout
from services.generation_core.quality.page_failure_kind import LAYOUT, page_failure_kind, quality_keeps_content
from tests.unit.test_svg_attempt_cause import loop_harness  # noqa: F401 - pytest fixture

NS = "http://www.w3.org/2000/svg"
W, H = 1280, 720
POLICY_16_9 = svg_readability_policy(document_canvas_from_source_slide_size(width_emu=12192000, height_emu=6858000))


def _svg(body: str) -> str:
    return f'<svg xmlns="{NS}" width="{W}" height="{H}" viewBox="0 0 {W} {H}">{body}</svg>'


def _rect(qid, x, y, width, height):
    return {"qid": qid, "tag": "rect", "bbox": {"x": x, "y": y, "width": width, "height": height},
            "has_owned_text": False}


def _text(qid, x, y, width, text, *, font=16.0, ink_height=None, line_box=True):
    """A measured one-line text: ink ``ink_height`` tall, line box 1.4em tall around it."""
    ink_height = font * 0.8 if ink_height is None else ink_height
    ink = {"x": x, "y": y, "width": width, "height": ink_height}
    line = {"x": x, "y": y - font * 0.3, "width": width, "height": font * 1.4}
    return {"qid": qid, "tag": "text", "bbox": line, "font_size": font, "has_owned_text": True,
            "owned_text": text, "text_fragments": [line],
            "text_ink_fragments": [ink] if line_box else None}


def _quality(*elements):
    return {"passed": True, "measurement_complete": True, "failures": [],
            "browser_metrics": {"elements": list(elements)}}


def _kinds(quality):
    return [failure["kind"] for failure in quality["failures"]]


CARD = _svg('<rect x="956" y="394" width="234" height="101" fill="#EEF2FF"/>'
            '<text x="960" y="420" font-size="16">x</text>')


def test_factory_overflow_past_the_card_edge_fails():
    # Live holdout_factory X0 svg-42: card 956..1190, glyph advance ends at 1194.3.
    quality = _quality(_rect("svg-1", 956, 394, 234, 101),
                       _text("svg-2", 970, 420, 224.3, "원본 이미지는 직접 조회하지 않음"))
    layout.apply_text_layout_quality(quality, CARD, width=W, height=H)
    assert quality["passed"] is False and quality["geometry_passed"] is False
    [failure] = quality["failures"]
    assert failure["kind"] == layout.CONTAINER_OVERFLOW_KIND
    assert failure["side"] == "right" and failure["overflow_px"] == 4.3
    assert failure["container_qid"] == "svg-1"


def test_glyph_advance_within_tolerance_is_not_an_overflow():
    quality = _quality(_rect("svg-1", 956, 394, 234, 101), _text("svg-2", 970, 420, 220.8, "끝까지 들어감"))
    layout.apply_text_layout_quality(quality, CARD, width=W, height=H)
    # 0.8px past the edge: glyph side bearing, reported only as a tight inset.
    assert _kinds(quality) == [layout.CONTAINER_INSET_KIND]


def test_clean_card_with_comfortable_insets_passes():
    quality = _quality(_rect("svg-1", 956, 394, 234, 101), _text("svg-2", 970, 420, 200, "여유 있는 카드 본문"))
    layout.apply_text_layout_quality(quality, CARD, width=W, height=H)
    assert quality["passed"] is True and quality["failures"] == []


def test_five_pixel_bottom_inset_fails_and_six_passes():
    # Live holdout_factory X0 svg-30/svg-37: glyph ink 5px above the card bottom.
    bottom = 394 + 101
    tight = _quality(_rect("svg-1", 956, 394, 234, 101),
                     _text("svg-2", 970, bottom - 5 - 12.8, 120, "SIEM 신규 구축 제외"))
    layout.apply_text_layout_quality(tight, CARD, width=W, height=H)
    [failure] = tight["failures"]
    assert failure["kind"] == layout.CONTAINER_INSET_KIND
    assert (failure["side"], failure["inset_px"], failure["minimum_px"]) == ("bottom", 5.0, 6.0)
    clear = _quality(_rect("svg-1", 956, 394, 234, 101),
                     _text("svg-2", 970, bottom - 6 - 12.8, 120, "SIEM 신규 구축 제외"))
    layout.apply_text_layout_quality(clear, CARD, width=W, height=H)
    assert clear["failures"] == []


def test_line_box_only_text_is_judged_horizontally_only():
    # Without glyph ink the line box carries the font's leading: no vertical verdict.
    quality = _quality(_rect("svg-1", 956, 394, 234, 101),
                       _text("svg-2", 970, 489, 120, "줄 상자만 측정됨", line_box=False))
    layout.apply_text_layout_quality(quality, CARD, width=W, height=H)
    assert quality["failures"] == []


def test_missing_ink_entries_fall_back_to_the_line_box_per_fragment():
    item = _text("svg-2", 970, 420, 224.3, "원본 이미지는 직접 조회하지 않음")
    item["text_ink_fragments"] = [None]
    quality = _quality(_rect("svg-1", 956, 394, 234, 101), item)
    layout.apply_text_layout_quality(quality, CARD, width=W, height=H)
    assert _kinds(quality) == [layout.CONTAINER_OVERFLOW_KIND]


def test_box_painted_after_the_text_is_not_its_container():
    svg = _svg('<text x="960" y="420" font-size="16">x</text>'
               '<rect x="956" y="394" width="234" height="101" fill="#EEF2FF"/>')
    quality = _quality(_text("svg-1", 970, 420, 224.3, "위에 덮인 상자"), _rect("svg-2", 956, 394, 234, 101))
    layout.apply_text_layout_quality(quality, svg, width=W, height=H)
    assert quality["failures"] == []


@pytest.mark.parametrize("paint", ['fill="none"', 'fill="#EEF2FF" opacity="0"', 'fill="none" stroke="#000" stroke-width="0"'])
def test_unpainted_rect_is_not_a_container(paint):
    svg = _svg(f'<rect x="956" y="394" width="234" height="101" {paint}/><text x="960" y="420">x</text>')
    quality = _quality(_rect("svg-1", 956, 394, 234, 101), _text("svg-2", 970, 420, 224.3, "투명한 상자"))
    layout.apply_text_layout_quality(quality, svg, width=W, height=H)
    assert quality["failures"] == []


def test_thin_rules_and_the_page_background_are_not_containers():
    svg = _svg('<rect x="0" y="0" width="1280" height="720" fill="#FFF"/>'
               '<rect x="956" y="410" width="234" height="12" fill="#2563EB"/>'
               '<text x="960" y="420">x</text>')
    quality = _quality(_rect("svg-1", 0, 0, W, H), _rect("svg-2", 956, 410, 234, 12),
                       _text("svg-3", 958, 412, 300, "배경과 선 위의 글자"))
    layout.apply_text_layout_quality(quality, svg, width=W, height=H)
    assert quality["failures"] == []


def test_server_furniture_and_native_charts_are_skipped():
    svg = _svg('<g id="svg-system-page-number"><rect x="1200" y="680" width="60" height="30" fill="#000"/>'
               '<text x="1204" y="700" font-size="10">12</text></g>'
               '<g id="native-chart-1"><rect x="100" y="100" width="200" height="100" fill="#EEE"/>'
               '<text x="101" y="120" font-size="10">축 레이블</text></g>')
    quality = _quality(_rect("svg-2", 1200, 680, 60, 30), _text("svg-3", 1204, 690, 70, "12", font=10),
                       _rect("svg-5", 100, 100, 200, 100), _text("svg-6", 101, 110, 50, "축 레이블", font=10))
    layout.apply_text_layout_quality(quality, svg, width=W, height=H, readability_policy=POLICY_16_9)
    assert quality["failures"] == []


def test_template_body_wrapper_is_not_furniture():
    svg = _svg('<g id="svg-system-template-body"><rect x="956" y="394" width="234" height="101" fill="#EEF2FF"/>'
               '<text x="960" y="420" font-size="14">x</text></g>')
    quality = _quality(_rect("svg-2", 956, 394, 234, 101),
                       _text("svg-3", 970, 420, 224.3, "원본 이미지는 직접 조회하지 않음", font=10))
    layout.apply_text_layout_quality(quality, svg, width=W, height=H, readability_policy=POLICY_16_9)
    assert sorted(_kinds(quality)) == sorted([layout.CONTAINER_OVERFLOW_KIND, layout.PRESENTATION_FONT_KIND])


def test_native_table_cells_keep_their_own_geometry_check_but_not_their_type_size():
    svg = _svg('<g id="native-table-1"><rect x="100" y="100" width="200" height="40" fill="#EEE"/>'
               '<text x="101" y="120" font-size="10">셀</text></g>')
    quality = _quality(_rect("svg-2", 100, 100, 200, 40), _text("svg-3", 101, 112, 260, "넘치는 셀 글자", font=10))
    layout.apply_text_layout_quality(quality, svg, width=W, height=H, readability_policy=POLICY_16_9)
    assert _kinds(quality) == [layout.PRESENTATION_FONT_KIND]


V2 = {layout.SNAPSHOT_KEY: layout.REVISION_V2}
V1 = {layout.SNAPSHOT_KEY: layout.REVISION_V1}
# A framed template page: the author's table group is named body-native-table-* and
# declared; a plain card beside it holds ordinary body text. Synthetic geometry.
TEMPLATE_TABLE = _svg(
    '<g id="svg-system-template-body">'
    '<g id="body-native-table-plan"><rect x="100" y="100" width="200" height="40" fill="#EEE"/>'
    '<text x="104" y="124" font-size="10">셀</text></g>'
    '<rect x="600" y="100" width="300" height="100" fill="#EEF2FF"/>'
    '<text x="620" y="140" font-size="16">카드</text></g>')
# qids follow root.iter(): svg-0 root, svg-1 body, svg-2 table group, svg-3 cell rect,
# svg-4 cell text, svg-5 card, svg-6 card text.
CELL_TIGHT = (_rect("svg-3", 100, 100, 200, 40), _text("svg-4", 102, 112, 60, "가로 2px 셀 글자", font=10))
CARD_TIGHT = (_rect("svg-5", 600, 100, 300, 100), _text("svg-6", 603, 140, 120, "가로 3px 카드 글자"))


def _declared(svg, *objects):
    from services.generation_core.drivers.svg.native_declarations import bind_native_declarations

    payload: dict = {}
    bind_native_declarations(payload, svg, {"objects": [{"id": identifier, "kind": kind, "raw": {}}
                                                        for identifier, kind in objects], "dropped": []})
    return payload


def _layout_kinds(svg, membership, *elements, policy=None):
    quality = _quality(*elements)
    layout.apply_text_layout_quality(quality, svg, width=W, height=H, readability_policy=policy,
                                     membership=membership)
    return _kinds(quality)


def test_v2_skips_declared_body_native_table_cells_but_reads_their_type_size():
    payload = _declared(TEMPLATE_TABLE, ("body-native-table-plan", "table"))
    membership = layout.native_membership(V2, payload, TEMPLATE_TABLE)
    assert membership.basis == "declarations"
    assert _layout_kinds(TEMPLATE_TABLE, membership, *CELL_TIGHT) == []
    # The cell's type size is still read, as for every native table cell.
    assert _layout_kinds(TEMPLATE_TABLE, membership, *CELL_TIGHT, policy=POLICY_16_9) == [layout.PRESENTATION_FONT_KIND]


def test_v1_keeps_judging_body_native_table_cells_against_their_cell_rects():
    payload = _declared(TEMPLATE_TABLE, ("body-native-table-plan", "table"))
    membership = layout.native_membership(V1, payload, TEMPLATE_TABLE)
    assert membership is layout.V1_MEMBERSHIP
    assert _layout_kinds(TEMPLATE_TABLE, membership, *CELL_TIGHT) == [layout.CONTAINER_INSET_KIND]
    # The default (no membership given) is revision 1's rule.
    assert _layout_kinds(TEMPLATE_TABLE, layout.V1_MEMBERSHIP, *CELL_TIGHT) == _layout_kinds(
        TEMPLATE_TABLE, layout.native_membership({}, payload, TEMPLATE_TABLE), *CELL_TIGHT)


def test_v2_still_judges_the_authors_text_beside_a_declared_table():
    payload = _declared(TEMPLATE_TABLE, ("body-native-table-plan", "table"))
    membership = layout.native_membership(V2, payload, TEMPLATE_TABLE)
    quality = _quality(*CELL_TIGHT, *CARD_TIGHT)
    layout.apply_text_layout_quality(quality, TEMPLATE_TABLE, width=W, height=H, membership=membership)
    [failure] = quality["failures"]
    assert (failure["kind"], failure["qid"], failure["container_qid"]) == (layout.CONTAINER_INSET_KIND, "svg-6", "svg-5")


def test_v2_reads_a_declared_chart_by_its_declaration_not_its_name():
    svg = _svg('<g id="sales"><rect x="100" y="100" width="200" height="100" fill="#EEE"/>'
               '<text x="101" y="120" font-size="10">축</text></g>')
    elements = (_rect("svg-2", 100, 100, 200, 100), _text("svg-3", 101, 110, 50, "축 레이블", font=10))
    chart = layout.native_membership(V2, _declared(svg, ("sales", "chart")), svg)
    assert _layout_kinds(svg, chart, *elements, policy=POLICY_16_9) == []
    assert sorted(_layout_kinds(svg, layout.V1_MEMBERSHIP, *elements, policy=POLICY_16_9)) == sorted(
        [layout.CONTAINER_INSET_KIND, layout.PRESENTATION_FONT_KIND])


def test_v2_judges_an_undeclared_group_whatever_its_name_when_declarations_bind():
    # The page's record binds and declares no table: a group merely named like one is
    # the author's own drawing and no native verifier will read it.
    svg = _svg('<g id="native-table-1"><rect x="100" y="100" width="200" height="40" fill="#EEE"/>'
               '<text x="101" y="120" font-size="10">셀</text></g>'
               '<g id="body-native-chart-real"><rect x="400" y="100" width="200" height="100" fill="#EEE"/></g>')
    payload = _declared(svg, ("body-native-chart-real", "chart"))
    membership = layout.native_membership(V2, payload, svg)
    elements = (_rect("svg-2", 100, 100, 200, 40), _text("svg-3", 102, 112, 60, "선언 안 된 표"))
    assert _layout_kinds(svg, membership, *elements) == [layout.CONTAINER_INSET_KIND]
    assert _layout_kinds(svg, layout.V1_MEMBERSHIP, *elements) == []


@pytest.mark.parametrize("state", ["absent", "stale", "no_payload"])
def test_v2_falls_back_to_both_id_prefixes_without_bound_declarations(state):
    payload = {"absent": {}, "stale": _declared(CARD, ("body-native-table-plan", "table")),
               "no_payload": None}[state]
    membership = layout.native_membership(V2, payload, TEMPLATE_TABLE)
    assert membership.basis == "id_prefix_fallback"
    assert _layout_kinds(TEMPLATE_TABLE, membership, *CELL_TIGHT, *CARD_TIGHT) == [layout.CONTAINER_INSET_KIND]
    free = _svg('<g id="native-table-1"><rect x="100" y="100" width="200" height="40" fill="#EEE"/>'
                '<text x="101" y="120" font-size="10">셀</text></g>')
    elements = (_rect("svg-2", 100, 100, 200, 40), _text("svg-3", 102, 112, 60, "셀 글자"))
    assert _layout_kinds(free, layout.native_membership(V2, payload, free), *elements) == []


def test_presentation_floor_is_eight_points():
    assert layout.presentation_font_floor_px(POLICY_16_9) == pytest.approx(8 / 0.75)
    a4 = svg_readability_policy(document_canvas_for_orientation("landscape"))
    # A4 landscape: 9000 EMU per px, so 8pt is 8 * 12700 / 9000 px.
    assert layout.presentation_font_floor_px(a4) == pytest.approx(8 * 12700 / 9000)
    source = svg_readability_policy(document_canvas_for_orientation("landscape"), source_restyle=True)
    assert layout.presentation_font_floor_px(source) is None
    assert layout.presentation_font_floor_px(None) is None


def test_text_below_eight_points_fails_the_floor_and_eleven_pixels_passes():
    svg = _svg('<text x="100" y="100">a</text><text x="100" y="200">b</text><text x="100" y="300">c</text>')
    quality = _quality(_text("svg-1", 100, 100, 100, "작은 본문", font=10),
                       _text("svg-2", 100, 200, 100, "더 작은 본문", font=9),
                       _text("svg-3", 100, 300, 100, "충분한 본문", font=11))
    layout.apply_text_layout_quality(quality, svg, width=W, height=H, readability_policy=POLICY_16_9)
    [failure] = quality["failures"]
    assert failure["kind"] == layout.PRESENTATION_FONT_KIND
    assert (failure["count"], failure["smallest_px"], failure["minimum_px"]) == (2, 9, pytest.approx(8 / 0.75, abs=0.05))
    assert [sample["qid"] for sample in failure["samples"]] == ["svg-1", "svg-2"]
    unpinned = _quality(_text("svg-1", 100, 100, 100, "작은 본문", font=10))
    layout.apply_text_layout_quality(unpinned, svg, width=W, height=H)
    assert unpinned["failures"] == []


@pytest.mark.parametrize(("text", "ending"), [
    ("보안 통제를 강화하며", "하며"), ("데이터를 수집하고", "하고"), ("운영 및", "및"),
    ("관제, 분석,", ","), ("Collect logs and", "and"), ("결과를 검증하면서", "면서"),
])
def test_unfinished_endings(text, ending):
    assert layout.unfinished_ending(text) == ending


@pytest.mark.parametrize("text", [
    "엣지 A", "Sign in", "Plan A", "보안 통제를 강화합니다.", "게이트웨이", "결과", "운영 정책 확정", "Log in",
])
def test_finished_endings(text):
    assert layout.unfinished_ending(text) is None


def _paragraph(lines, *, align="left", font=16.0, x=100.0, width=300.0):
    elements, body = [], ""
    for i, (text, line_width) in enumerate(lines):
        left = {"left": x, "right": x + width - line_width, "centre": x + (width - line_width) / 2}[align]
        elements.append(_text(f"svg-{i + 1}", left, 100 + i * 24, line_width, text, font=font))
        body += f'<text x="{left}" y="{100 + i * 24}">x</text>'
    return _svg(body), _quality(*elements)


@pytest.mark.parametrize("align", ["left", "right", "centre"])
def test_paragraph_ending_on_a_connective_fails(align):
    svg, quality = _paragraph([("클라우드 전환을 추진하고 보안", 280), ("통제를 강화하며", 140)], align=align)
    layout.apply_text_layout_quality(quality, svg, width=W, height=H)
    [failure] = quality["failures"]
    assert failure["kind"] == layout.UNFINISHED_FRAGMENT_KIND
    assert (failure["qid"], failure["ending"]) == ("svg-2", "하며")


def test_connective_inside_a_wrapped_paragraph_is_not_a_fragment():
    svg, quality = _paragraph([("수집 및", 80), ("분석을 자동화합니다.", 200)])
    layout.apply_text_layout_quality(quality, svg, width=W, height=H)
    assert quality["failures"] == []


def test_label_beside_a_value_is_not_a_paragraph_tail():
    svg = _svg('<text x="100" y="100">a</text><text x="400" y="100">b</text>')
    quality = _quality(_text("svg-1", 100, 100, 60, "엣지 A"), _text("svg-2", 400, 100, 60, "120 ms"))
    layout.apply_text_layout_quality(quality, svg, width=W, height=H)
    assert quality["failures"] == []


def test_incomplete_or_absent_measurement_is_left_to_the_renderer():
    quality = _quality(_rect("svg-1", 956, 394, 234, 101), _text("svg-2", 970, 420, 224.3, "넘침"))
    quality["measurement_complete"] = False
    layout.apply_text_layout_quality(quality, CARD, width=W, height=H)
    assert quality["passed"] is True and quality["failures"] == []
    bare = {"passed": True, "failures": [], "measurement_complete": True}
    layout.apply_text_layout_quality(bare, CARD, width=W, height=H)
    assert bare["failures"] == []


def test_every_kind_is_a_layout_failure_that_keeps_the_page():
    for kind in layout.FAILURE_KINDS:
        assert page_failure_kind(kind) == LAYOUT
    assert quality_keeps_content({"passed": False, "failures": [{"kind": kind} for kind in layout.FAILURE_KINDS]})


def test_repair_hint_names_the_witnesses_and_the_other_failures():
    failures = [{"kind": layout.CONTAINER_OVERFLOW_KIND, "qid": f"svg-{i}", "text": "t"} for i in range(10)]
    failures += [{"kind": "small_body_text", "qid": "svg-40"}, {"kind": "text_overlap", "qid": "svg-41"}]
    hint = json.loads(layout.text_layout_repair_hint({"failures": failures}))
    assert hint["kind"] == "svg_text_layout_repair"
    assert len(hint["witnesses"]) == 8 and hint["witness_count"] == 10
    assert hint["other_failures"] == {"small_body_text": {"count": 1, "qids": ["svg-40"]},
                                      "text_overlap": {"count": 1, "qids": ["svg-41"]}}
    assert "never shrink" in hint["instruction"]
    assert layout.text_layout_repair_hint({"failures": failures[10:]}) is None


def test_snapshot_pin_gates_the_check():
    assert layout.text_layout_policy({layout.SNAPSHOT_KEY: layout.REVISION})
    # A deck admitted with revision 1 keeps running the check (with its own native rule).
    assert layout.text_layout_policy(V1) and layout.text_layout_revision(V1) == layout.REVISION_V1
    assert layout.REVISION == layout.REVISION_V2 == "svg-text-layout-integrity/v2"
    assert not layout.text_layout_policy({})
    assert not layout.text_layout_policy({layout.SNAPSHOT_KEY: "svg-text-layout-integrity/v0"})
    assert not layout.text_layout_policy(None)


def test_fresh_admission_pins_the_check_and_replay_keeps_it():
    from models.generate_presentation_request import GeneratePresentationRequest
    from services.svg_generation_admission import pin_svg_style

    request = GeneratePresentationRequest(content="hello", template="authored", strategy="svg",
                                          common_header_mode="free")
    snapshot = pin_svg_style(request)
    assert snapshot[layout.SNAPSHOT_KEY] == layout.REVISION
    assert pin_svg_style(request) == deepcopy(snapshot)


def test_static_repair_asks_the_author_to_correct_a_measured_overflow(loop_harness, monkeypatch):  # noqa: F811
    """Wiring: the pinned check fails the page in render and the existing static repair runs."""
    h = loop_harness
    h.ctx.snapshot = {**h.ctx.snapshot, layout.SNAPSHOT_KEY: layout.REVISION}
    page = ('<rect x="956" y="394" width="234" height="101" fill="#EEF2FF"/>'
            '<text x="960" y="420" font-size="16">원본 이미지는 직접 조회하지 않음</text>')
    measured = [_quality(_rect("svg-1", 956, 394, 234, 101),
                         _text("svg-2", 970, 420, 224.3, "원본 이미지는 직접 조회하지 않음")),
                _quality(_rect("svg-1", 956, 394, 234, 101),
                         _text("svg-2", 970, 420, 200, "원본 이미지는 직접 조회하지 않음"))]

    async def provider(*, index, before_dispatch, **kwargs):
        await before_dispatch()
        h.calls.append((index, deepcopy(h.saved[index]), kwargs))
        return SvgAuthorResult(_svg(page), "raw-response",
                               {"attempt_ordinal": kwargs["receipt_attempt_ordinal"], "validation_error": None})

    async def render(_svg_text, **_kwargs):
        from types import SimpleNamespace
        return SimpleNamespace(png=b"png", quality={**measured.pop(0), "verified": True})

    monkeypatch.setattr("services.generation_core.authoring.author_slide_svg.author_slide_svg", provider)
    monkeypatch.setattr("services.svg_renderer.render_svg_with_metrics", render)
    asyncio.run(h.run())
    assert [call[1]["attempts"][-1]["attempt_cause"]["code"] for call in h.calls] == [
        "initial", f"static_quality:{layout.CONTAINER_OVERFLOW_KIND}"]
    hint = json.loads(h.calls[1][1]["repair_hint"])
    assert hint["kind"] == "svg_text_layout_repair"
    assert hint["witnesses"][0]["overflow_px"] == 4.3
    assert h.saved[0]["quality"]["passed"] is True


@pytest.mark.parametrize("pitch", [12.0, 22.0, 80.0])
def test_spacing_observes_multiline_ink_without_imposing_aesthetic_gate(pitch):
    svg = _svg('<text><tspan>First line</tspan><tspan>Second line</tspan></text>')
    quality = _quality(_text("svg-2", 100, 100, 120, "First line"),
                       _text("svg-3", 100, 100 + pitch, 120, "Second line"))
    layout.apply_text_layout_quality(quality, svg, width=W, height=H)
    record = quality["text_spacing_diagnostics"]
    [gap] = record["observations"]
    assert gap["relation"] == "multiline_text"
    assert gap["ink_gap_px"] == round(pitch - 12.8, 2)
    assert gap["ink_gap_em"] == round((pitch - 12.8) / 16, 3)
    assert gap["ink_top_pitch_px"] == pitch
    assert record["mode"] == "advisory"
    assert quality["passed"] and quality["failures"] == []
    assert layout.text_layout_repair_hint(quality) is None


def test_spacing_measures_wrapped_owner_fragments_and_separate_blocks():
    svg = _svg('<g><text>First block</text><text>Second block</text></g>')
    first = _text("svg-2", 100, 100, 120, "First block")
    second_line = _text("svg-2", 100, 122, 90, "continued")
    first["text_fragments"] += second_line["text_fragments"]
    first["text_ink_fragments"] += second_line["text_ink_fragments"]
    quality = _quality(first, _text("svg-3", 100, 160, 120, "Second block"))
    layout.apply_text_layout_quality(quality, svg, width=W, height=H)
    records = quality["text_spacing_diagnostics"]["observations"]
    assert [(item["relation"], item["ink_gap_px"]) for item in records] == [
        ("multiline_text", 9.2), ("aligned_text_blocks", 25.2),
    ]
    assert "paragraph_and_label_semantics_unproven" in quality["text_spacing_diagnostics"]["limitations"]


@pytest.mark.parametrize("body", [
    '<text>Left column</text><text>Right column</text>',
    '<g><text>Left column</text></g><g><text>Right column</text></g>',
])
def test_spacing_does_not_join_unscoped_or_separately_grouped_text(body):
    svg = _svg(body)
    indices = (1, 2) if body.startswith("<text") else (2, 4)
    quality = _quality(_text(f"svg-{indices[0]}", 100, 100, 100, "Left column"),
                       _text(f"svg-{indices[1]}", 100, 122, 100, "Right column"))
    layout.apply_text_layout_quality(quality, svg, width=W, height=H)
    assert quality["text_spacing_diagnostics"]["observations"] == []


@pytest.mark.parametrize("attributes,line_box,reason", [
    ("", False, "glyph_ink_unavailable"),
    ('transform="rotate(30)"', True, "text_axes_unsupported"),
    ('transform="scale(2)"', True, "text_axes_unsupported"),
    ('writing-mode="vertical-rl"', True, "text_axes_unsupported"),
])
def test_spacing_does_not_normalize_unproven_ink_or_text_axes(attributes, line_box, reason):
    svg = _svg(f'<text {attributes}><tspan>First</tspan><tspan>Second</tspan></text>')
    quality = _quality(_text("svg-2", 100, 100, 100, "First", line_box=line_box),
                       _text("svg-3", 100, 122, 100, "Second", line_box=line_box))
    layout.apply_text_layout_quality(quality, svg, width=W, height=H)
    record = quality["text_spacing_diagnostics"]
    assert record["observations"] == []
    assert record["skipped_counts"] == {reason: 2}


def test_spacing_witnesses_are_bounded_without_copying_source_text():
    svg = _svg('<text>' + ''.join('<tspan>Confidential sentence.</tspan>' for _ in range(12)) + '</text>')
    quality = _quality(*[_text(f"svg-{index + 2}", 100, 100 + index * 22, 100, "Confidential sentence.")
                         for index in range(12)])
    layout.apply_text_layout_quality(quality, svg, width=W, height=H)
    record = quality["text_spacing_diagnostics"]
    assert record["observation_count"] == 11
    assert len(record["observations"]) == 8 and record["omitted_count"] == 3
    assert "Confidential" not in json.dumps(record)


def test_spacing_does_not_bridge_a_line_whose_ink_is_unknown():
    svg = _svg('<text><tspan>First.</tspan><tspan>Middle.</tspan><tspan>Last.</tspan></text>')
    quality = _quality(_text("svg-2", 100, 100, 100, "First."),
                       _text("svg-3", 100, 122, 100, "Middle.", line_box=False),
                       _text("svg-4", 100, 144, 100, "Last."))
    layout.apply_text_layout_quality(quality, svg, width=W, height=H)
    assert quality["text_spacing_diagnostics"]["observations"] == []


@pytest.mark.parametrize("text_width,passed", [(200, True), (224.3, False)])
def test_spacing_observer_failure_preserves_existing_verdict(monkeypatch, text_width, passed):
    from services.generation_core.drivers.svg import text_spacing

    def broken_observer(*args, **kwargs):
        raise RuntimeError("private observer exception details")

    monkeypatch.setattr(text_spacing, "text_spacing_diagnostics", broken_observer)
    quality = _quality(_rect("svg-1", 956, 394, 234, 101),
                       _text("svg-2", 970, 420, text_width, "Body text"))
    layout.apply_text_layout_quality(quality, CARD, width=W, height=H)
    assert quality["passed"] is passed
    assert _kinds(quality) == ([] if passed else [layout.CONTAINER_OVERFLOW_KIND])
    assert quality["text_spacing_diagnostics"] == {
        "version": "svg-text-spacing-observation/v1", "mode": "advisory",
        "unavailable_reason": "observer_failed",
    }
