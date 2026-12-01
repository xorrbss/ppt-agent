"""The v2 terminal ladder (``terminal.LADDER_REVISION``): template placeholder and last-valid remeasure.

Measured 2026-11-20 on dense template-redesign decks: a page whose whole
outline does not fit the frame's body region failed the template fallback's
body-paint proof, and a template deck had no rung after it, so one dense page
failed the deck. A page whose second answer failed validation also lost its
first, measured drawing. A deck admitted with the v2 ladder pin publishes a
flagged template placeholder for the first, and measures the previous valid
drawing again for the second; a deck without the pin walks today's ladder.

Faked are only the browser (box metrics read from the SVG's own attributes)
and the checkpoint/PNG stores; the template composition, proof and publication
check are the real ones. Synthetic content only.
"""
from __future__ import annotations

import asyncio
import base64
from copy import deepcopy
import hashlib
from types import SimpleNamespace
from unittest.mock import AsyncMock
import xml.etree.ElementTree as ET

import pytest

import test_svg_template_glyph_frame_fallback as glyph_harness
from test_svg_template_glyph_frame_fallback import (
    COUNT, CONTENTS, _Session, _ctx as _glyph_ctx, _exhausted, _metrics, _request,
)
from test_svg_terminal_rescue import _Stores, _ctx, _error, _quality, _rendered_payload
from services.authored_checkpoint_errors import AuthoredStageError
from services.generation_core.drivers.svg import collect, terminal
from services.svg_contract import SVG_NS, source_digest
from services.svg_templates.frame_fonts import bytes_digest, font_validation_scope
from services.svg_templates.generation import validate_template_publication_page
from utils.hashing import canonical_json_digest

PIN = {terminal.LADDER_SNAPSHOT_KEY: terminal.LADDER_REVISION}
PLACEHOLDER_ENTRY = {"index": 1, "reason": "author:placeholder", "remakeAttempted": False,
                     "remakeOutcome": "svg_failure_placeholder"}

#: The shape of the dense page that failed (2026-11-20): a heading, a lead sentence,
#: a five-column table of five rows, a note, a four-column table, a two-column table
#: and closing notes (about 1,250 characters). Fictional wording.
_STAGES = "\n".join(
    f"| {n}단계 {name} | 2031년 {n}월~{n + 1}월 | {name} 결과서, 점검 목록 | {name} 범위의 작업과 검토 수행 | "
    f"{name} 승인 후 다음 단계 시작 |" for n, name in enumerate(("현황 조사", "기준 설계", "구축과 이전", "통합 점검",
                                                                     "운영 안정"), start=1))
_LAYERS = "\n".join(f"| {n} | {name} 계층 | {name} 구성 요소와 공통 모듈 | {n + 1}번 계층 |"
                    for n, name in enumerate(("화면", "업무", "연계", "저장"), start=1))
DENSE = (
    "## 전환 다섯 단계와 통합 구조\n"
    "전환은 단계별 승인과 점검 통과를 조건으로 차례로 진행하며, 마지막 안정화 단계에서 병행 운영을 거쳐 이전 체계를 닫는다.\n"
    "### 1. 전환 단계와 일정\n"
    "| 단계 | 기간 | 주요 산출물 | 수행 내용 | 다음 단계 조건 |\n| --- | --- | --- | --- | --- |\n"
    f"{_STAGES}\n"
    "- 기존 유지 계약은 통합 점검이 시작되는 달에 끝나므로, 이전 체계를 닫을 때까지의 지원 방안을 정해야 한다.\n"
    "### 2. 네 계층과 호출 순서\n"
    "| 순서 | 계층 | 구성 | 호출 대상 |\n| --- | --- | --- | --- |\n"
    f"{_LAYERS}\n"
    "- 각 계층은 바로 아래 계층만 호출하며, 저장 계층은 외부 호출을 받지 않는다.\n"
    "### 3. 자료 이전 차수\n"
    "| 차수 | 이전 대상 |\n| --- | --- |\n"
    "| 1차 | 기준 자료(품목, 거래처) |\n| 2차 | 재고와 구매 |\n| 3차 | 생산과 판매 |\n| 4차 | 회계 |\n"
    "- 차수마다 추출, 정제, 적재, 검증, 승인의 다섯 절차를 거치며, 검증에서 차이가 나오면 같은 차수를 다시 수행한다.\n"
)
#: The dense deck's body region (68, 187, 1144 x 655 on a 1280 x 912 canvas), scaled to 16:9.
DENSE_BODY_REGION = (68, 148, 1144, 517)


# --------------------------------------------------------------------------
# a framed (v2) template deck with the dense deck's body region
# --------------------------------------------------------------------------


def _framed_snapshot(*, pinned: bool) -> dict:
    from models.svg_template_frame import FrameRect, SvgTemplateFontAsset, SvgTemplateFrame, SvgTemplateFrameElement
    from services.svg_canvas import svg_canvas_for_aspect_ratio
    from services.svg_templates.frame_composition import adapt_frame
    from services.svg_templates.frame_fonts import artifact_digest, build_font_manifest
    from services.svg_trusted_fonts import FONT_DIRECTORY

    canvas = svg_canvas_for_aspect_ratio("16:9")
    font_bytes = (FONT_DIRECTORY / "Pretendard-Regular.ttf").read_bytes()
    font = SvgTemplateFontAsset(asset_id="pretendard", digest=bytes_digest(font_bytes), family="Pretendard",
                                face="Regular", weight=400, data_base64=base64.b64encode(font_bytes).decode())
    element = SvgTemplateFrameElement(
        element_id="header", source_part="slide1.xml", source_shape_id="1",
        source_xml_digest="sha256:" + "a" * 64, kind="rect", layer="foreground",
        bounds=FrameRect(x=0, y=0, width=1280, height=20),
        svg=f'<rect xmlns="{SVG_NS}" id="svg-system-template-header" x="0" y="0" width="1280" height="20" '
            'fill="#123456"/>')
    x, y, width, height = DENSE_BODY_REGION
    frame = SvgTemplateFrame(frame_id="frame-1", source_page=0, source_digest="sha256:" + "b" * 64,
                             source_canvas=canvas, elements=(element,),
                             body_region=FrameRect(x=x, y=y, width=width, height=height),
                             font_manifest=build_font_manifest((font,)), digest="")
    frame = frame.model_copy(update={"digest": artifact_digest(frame)})
    selection = {
        "schema_version": "svg-template-selection/v1", "mode": "template-redesign",
        "template_pin": {"templateId": "test", "revision": 1, "digest": "sha256:" + "c" * 64},
        "frame_map": {str(page): "frame-1" for page in range(1, 4)},
        "package": {"frames": [frame.model_dump(mode="json")], "body_evidence": [],
                    "font_manifest": frame.font_manifest.model_dump(mode="json")},
        "adaptations": {"frame-1": adapt_frame(frame, canvas).model_dump(mode="json")},
    }
    selection["digest"] = canonical_json_digest(selection)
    return {"svg_template": selection, **(PIN if pinned else {})}


def _measuring_browser(monkeypatch):
    """A browser that reports a box for every element, read from the SVG."""

    async def render(svg, **_kwargs):
        quality = {"passed": True, "verified": False, "failures": [], "measurement_complete": True,
                   "source_digest": source_digest(svg), "browser_metrics": {"elements": _metrics(svg)}}
        return SimpleNamespace(png=b"png:" + hashlib.sha256(svg.encode()).digest(), quality=quality)

    mock = AsyncMock(side_effect=render)
    monkeypatch.setattr("services.svg_renderer.render_svg_with_metrics", mock)
    return mock


def _exhausted_payload():
    return {"schema_version": "svg-slide-checkpoint/v1", "source_format": "svg", "input_digest": "in",
            "attempts": [{"kind": "provider", "receipt": {"validation_error": "svg_contract_invalid"}}] * 3,
            "svg_content": None}


def _rescue(ctx, stores, payload, content, *, error=None):
    return asyncio.run(terminal.rescue_terminal_page(
        ctx=ctx, request=SimpleNamespace(instructions=None, _document_canvas=None, writing_policy=None,
                                         strategy="svg", aspect_ratio="16:9", content="deck"),
        index=1, content=content, payload=payload, error=error or _error(1), job=None,
        checkpoint=stores.checkpoint, write_png=stores.write_png, read_png=stores.read_png,
        presentation_id=None, async_session_maker=None))


def _shown(svg):
    return [" ".join("".join(node.itertext()).split()) for node in ET.fromstring(svg).iter(f"{{{SVG_NS}}}text")]


def test_a_dense_page_that_overflows_the_body_region_publishes_the_template_placeholder(monkeypatch):
    browser_mock = _measuring_browser(monkeypatch)
    snapshot_ = _framed_snapshot(pinned=True)
    ctx, stores = _ctx(snapshot=snapshot_), _Stores()

    page, png = _rescue(ctx, stores, _exhausted_payload(), DENSE)

    # The template fallback was tried first and refused: its body ran past the region.
    assert browser_mock.await_count == 2
    fallback_svg = browser_mock.await_args_list[0].args[0]
    assert "통합 점검" in " ".join(_shown(fallback_svg))
    assert page["terminal"] == PLACEHOLDER_ENTRY
    assert page["terminal_error"] == "svg_repair_budget_exhausted"
    assert page["attempts"] == _exhausted_payload()["attempts"]
    body = ET.fromstring(page["svg_content"]).find(".//*[@id='svg-system-template-body']")
    assert [text for text in (" ".join("".join(node.itertext()).split())
                              for node in body.iter(f"{{{SVG_NS}}}text")) if text] == ["전환 다섯 단계와 통합 구조"]
    assert 'id="svg-system-template-header"' in page["svg_content"]
    assert page["quality"]["template_preservation"]["body_paint_measured"] is True
    assert png == b"png:" + hashlib.sha256(page["svg_content"].encode()).digest()
    assert stores.saved[1] is page
    # The deck's own publication check accepts the page, with the context of the slide's content.
    validate_template_publication_page(snapshot_, page, index=1, count=3, content=DENSE)


def test_without_the_pin_the_dense_page_still_fails_the_deck(monkeypatch):
    browser_mock = _measuring_browser(monkeypatch)
    ctx, stores = _ctx(snapshot=_framed_snapshot(pinned=False)), _Stores()

    assert _rescue(ctx, stores, _exhausted_payload(), DENSE) is None
    assert browser_mock.await_count == 1  # the template fallback alone, as before


def test_a_page_whose_fallback_fits_still_publishes_the_fallback(monkeypatch):
    _measuring_browser(monkeypatch)
    ctx, stores = _ctx(snapshot=_framed_snapshot(pinned=True)), _Stores()
    page, _png = _rescue(ctx, stores, _exhausted_payload(), "# 실행 일정\n- 1분기: 계획 확정\n- 2분기: 실행")
    assert page["terminal"]["remakeOutcome"] == "svg_template_fallback_page"


def test_a_resumed_deck_reuses_the_template_placeholder(monkeypatch):
    _measuring_browser(monkeypatch)
    ctx, stores = _ctx(snapshot=_framed_snapshot(pinned=True)), _Stores()
    ctx.quality_recovery_input_binding = {"operation": "op-1", "runtime": "r-1"}
    ctx.quality_recovery_checkpoint_reuse_eligible = True

    page, png = _rescue(ctx, stores, _exhausted_payload(), DENSE)

    saved = deepcopy(stores.saved[1])
    assert stores.read_png(saved) == png and saved.get("svg_content") and saved.get("quality")
    assert collect._saved_page_reusable(ctx, saved, 1) is True
    # Evidence bound to another run is integrity, as for any rescued page.
    ctx.quality_recovery_input_binding = {"operation": "op-2", "runtime": "r-1"}
    with pytest.raises(ValueError, match="local_evidence_stale"):
        collect._saved_page_reusable(ctx, saved, 1)


def test_a_store_failure_while_publishing_the_placeholder_still_fails(monkeypatch):
    _measuring_browser(monkeypatch)
    ctx, stores = _ctx(snapshot=_framed_snapshot(pinned=True)), _Stores()

    def lost_store(_png):
        raise OSError("checkpoint store unavailable")

    with pytest.raises(OSError):
        asyncio.run(terminal.rescue_terminal_page(
            ctx=ctx, request=SimpleNamespace(instructions=None, _document_canvas=None, writing_policy=None,
                                             strategy="svg", aspect_ratio="16:9", content="deck"),
            index=1, content=DENSE, payload=_exhausted_payload(), error=_error(1), job=None,
            checkpoint=stores.checkpoint, write_png=lost_store, read_png=stores.read_png))


def test_a_layout_only_table_verdict_is_kept_by_flag_only(monkeypatch):
    # Change A's kind reaches the rescue as a layout failure: the page is kept, flagged.
    renderer = _measuring_browser(monkeypatch)
    stores = _Stores()
    svg = (f'<svg xmlns="{SVG_NS}" width="1280" height="720" viewBox="0 0 1280 720"><text x="10" y="40" '
           'font-family="Pretendard" font-size="20" fill="#111111">표</text></svg>')
    failures = [{"kind": "native_requested_table_not_editable", "reason": "native_table_background_not_solid"}]
    payload = _rendered_payload(stores, svg, _quality(svg, passed=False, failures=failures), cleared=True)
    kept, png = _rescue(_ctx(), stores, payload, "표 페이지")
    assert kept["terminal"]["remakeOutcome"] == "verbatim_flag_only" and kept["svg_content"] == svg
    assert png == b"png:" + svg.encode()
    renderer.assert_not_awaited()
    missing = _rendered_payload(stores, svg, _quality(svg, passed=False, failures=[
        {"kind": "native_requested_table_missing"}]), cleared=True)
    assert _rescue(_ctx(), stores, missing, "표 페이지")[0]["terminal"]["remakeOutcome"] != "verbatim_flag_only"


# --------------------------------------------------------------------------
# a fixed-glyph (v3) frame deck
# --------------------------------------------------------------------------


@pytest.fixture
def snapshot(tmp_path):
    """The glyph-frame harness's v3 template deck (``test_svg_template_glyph_frame_fallback.snapshot``)."""
    from models.svg_template_frame import SvgTemplateFrame, SvgTemplatePackage
    from services.svg_templates.frame import extract_template_package
    from services.svg_templates.frame_composition import adapt_frame
    from services.svg_templates.frame_fonts import artifact_digest, bundled_font_assets
    from services.svg_templates.frame_glyphs import validate_frame_glyph_authority
    from test_svg_template_native_fixed_text import _portable_source

    assets = tuple(asset for asset in bundled_font_assets() if asset.weight == 400)
    source = tmp_path / "source.pptx"
    _portable_source(source, assets[0].family)
    with font_validation_scope():
        package = extract_template_package(source, font_assets=assets, native_fixed_text_layout=True)
        v2 = package.frames[0]
        data = v2.model_dump(mode="json")
        data.update(schema_version="svg-template-frame/v3", fixed_glyph_preview=glyph_harness._glyph_authority(v2),
                    digest="")
        frame = SvgTemplateFrame.model_validate(data)
        frame = frame.model_copy(update={"digest": artifact_digest(frame)})
        validate_frame_glyph_authority(frame)
        v3 = package.model_copy(update={"schema_version": "svg-template-package/v3",
                                        "compiler_version": "ooxml-frame/3", "frames": (frame,), "digest": ""})
        v3 = SvgTemplatePackage.model_validate(v3.model_dump(mode="json"))
        v3 = v3.model_copy(update={"digest": artifact_digest(v3)})
        selection = {"schema_version": "svg-template-selection/v1", "mode": "template-redesign",
                     "package": v3.model_dump(mode="json"),
                     "frame_map": {str(page): frame.frame_id for page in range(1, COUNT + 1)},
                     "adaptations": {frame.frame_id: adapt_frame(frame, frame.source_canvas).model_dump(mode="json")},
                     "template_pin": {"templateId": "00000000-0000-0000-0000-000000000001",
                                      "revision": 1, "digest": v3.digest}}
        selection["digest"] = canonical_json_digest(selection)
        yield {"svg_template": selection}


@pytest.fixture
def browser(monkeypatch):
    renderer, placements = glyph_harness._Renderer(), glyph_harness._Placements()
    monkeypatch.setattr("utils.slide_capture_worker_client._render_html_in_isolated_worker_impl", renderer)
    monkeypatch.setattr("services.svg_generation_assets.screen_placement", placements)
    return renderer, placements


def _pinned(snapshot_, **extra):
    return {**snapshot_, **PIN, **extra}


def _glyph_rescue(ctx, stores, content, payload=None):
    payload = payload if payload is not None else _exhausted(1)
    stores.saved[1] = deepcopy(payload)
    error = AuthoredStageError(slide_index=1, stage="render", code="svg_repair_budget_exhausted", retryable=False)
    return payload, asyncio.run(terminal.rescue_terminal_page(
        ctx=ctx, request=_request(), index=1, content=content, payload=payload, error=error, job=None,
        checkpoint=stores.checkpoint, write_png=stores.write_png,
        read_png=lambda saved: stores.pngs.get(saved.get("png_sha256")), presentation_id=None,
        async_session_maker=_Session))


def test_a_glyph_frame_dense_page_publishes_the_template_placeholder(snapshot, browser):
    renderer, placements = browser
    pinned = _pinned(snapshot)
    ctx, stores = _glyph_ctx(pinned), _Stores()
    with font_validation_scope():
        _original, rescued = _glyph_rescue(ctx, stores, DENSE)
        assert rescued is not None
        page, png = rescued
        assert page["terminal"] == PLACEHOLDER_ENTRY
        assert page["attempts"][-1]["kind"] == "local"
        assert page["attempts"][-1]["receipt"]["template_placeholder"] == terminal.TEMPLATE_GLYPH_PLACEHOLDER_VERSION
        assert "template_fallback" not in page["attempts"][-1]["receipt"]
        shown = _shown(page["svg_content"])
        assert "전환 다섯 단계와 통합 구조" in shown and not any("통합 점검" in text for text in shown)
        assert page["fixedGlyphPreview"]["pngDigest"] == bytes_digest(png)
        assert placements.svgs[-1] == page["svg_content"]
        assert renderer.calls[-1]["canonical_svg"] == page["svg_content"]
        validate_template_publication_page(pinned, page, index=1, count=COUNT, content=DENSE)
        assert stores.saved[1] == page

        # Without the pin the same page keeps failing the deck, its checkpoint as it was.
        stores = _Stores()
        original, rescued = _glyph_rescue(_glyph_ctx(snapshot), stores, DENSE)
        assert rescued is None and stores.saved[1] == original


def test_a_glyph_frame_integrity_error_still_fails_the_deck(snapshot, monkeypatch):
    async def lost_fence(*_args, **_kwargs):
        raise ValueError("svg_asset_publication_fence_lost")

    monkeypatch.setattr("services.svg_generation_assets.screen_placement", lost_fence)
    ctx, stores = _glyph_ctx(_pinned(snapshot)), _Stores()
    with font_validation_scope(), pytest.raises(AuthoredStageError) as raised:
        _glyph_rescue(ctx, stores, DENSE)
    assert raised.value.code == "svg_asset_screen_derivative_failed"


# --------------------------------------------------------------------------
# change C: the previous valid render, measured again
# --------------------------------------------------------------------------


def _overlapping_body(index):
    """A body whose two lines are drawn on top of each other: a layout failure only."""
    title, line = (text[2:] for text in CONTENTS[index].splitlines()[:2])
    return (f'<svg xmlns="{SVG_NS}" width="1280" height="720" viewBox="0 0 1280 720">'
            f'<text id="body-title" x="120" y="200" font-family="Pretendard" font-weight="400" font-size="32" '
            f'fill="#202020">{title}</text>'
            f'<text id="body-line" x="120" y="204" font-family="Pretendard" font-weight="400" font-size="32" '
            f'fill="#202020">{line}</text></svg>')


def _first_attempt_then_invalid_answer(ctx, stores):
    """Attempt 1 drew a page that failed a layout gate (sent back for repair); attempt 2's
    answer then failed validation, after replacing the attempt state with its own."""
    from services.generation_core.drivers.svg import render

    payload = {"schema_version": "svg-slide-checkpoint/v2", "source_format": "svg", "input_digest": "in-1",
               "attempts": [{"kind": "provider", "receipt": {}}], "fontAdvisories": [{"kind": "attempt-1"}]}
    result = asyncio.run(render.attempt_render(ctx=ctx, request=_request(), presentation_id=None, index=1,
        content=CONTENTS[1], payload=payload, svg=_overlapping_body(1), ordinal=0, job=None,
        checkpoint=stores.checkpoint, async_session_maker=_Session, write_png=stores.write_png))
    assert result is render.RETRY and payload["svg_content"] is None and "quality" not in payload
    first_svg = payload["last_valid_svg"]
    payload["attempts"].append({"kind": "provider", "receipt": {"validation_error": "svg_contract_invalid"}})
    payload["fontAdvisories"] = [{"kind": "attempt-2"}]  # what the second answer left
    stores.saved[1] = deepcopy(payload)
    return payload, first_svg


def _measured_failure_kinds(page):
    return {failure["kind"] for failure in page["quality"]["failures"]}


def test_the_previous_valid_render_is_measured_again_and_kept(snapshot, browser):
    pinned = _pinned(snapshot)
    ctx, stores = _glyph_ctx(pinned), _Stores()
    with font_validation_scope():
        payload, first_svg = _first_attempt_then_invalid_answer(ctx, stores)
        assert payload[terminal.LAST_VALID_RENDER_KEY]["state"]["fontAdvisories"] == [{"kind": "attempt-1"}]
        _original, rescued = _glyph_rescue(ctx, stores, CONTENTS[1], payload=payload)
    page, png = rescued
    assert page["terminal"]["remakeOutcome"] == "verbatim_flag_only"
    assert page["svg_content"] == first_svg
    assert "text_overlap" in _measured_failure_kinds(page) and page["quality"]["passed"] is False
    receipt = page["attempts"][-1]["receipt"]
    assert receipt["terminal_remeasure"] == terminal.LAST_VALID_REMEASURE_VERSION
    # The drawing was measured with its own attempt state, not the failed answer's.
    assert page["fontAdvisories"] == [{"kind": "attempt-1"}]
    assert page["fixedGlyphPreview"]["pngDigest"] == bytes_digest(png)
    validate_template_publication_page(pinned, page, index=1, count=COUNT, content=CONTENTS[1])


def test_without_the_pin_the_previous_render_is_not_measured_again(snapshot, browser):
    ctx, stores = _glyph_ctx(snapshot), _Stores()
    with font_validation_scope():
        payload, _first_svg = _first_attempt_then_invalid_answer(ctx, stores)
        assert terminal.LAST_VALID_RENDER_KEY not in payload
        _original, rescued = _glyph_rescue(ctx, stores, CONTENTS[1], payload=payload)
    assert rescued[0]["terminal"]["remakeOutcome"] == "svg_template_fallback_page"


def test_a_recorded_state_of_another_drawing_is_not_used(snapshot, browser):
    ctx, stores = _glyph_ctx(_pinned(snapshot)), _Stores()
    with font_validation_scope():
        payload, _first_svg = _first_attempt_then_invalid_answer(ctx, stores)
        payload[terminal.LAST_VALID_RENDER_KEY]["svg_sha256"] = "0" * 64
        _original, rescued = _glyph_rescue(ctx, stores, CONTENTS[1], payload=payload)
    assert rescued[0]["terminal"]["remakeOutcome"] == "svg_template_fallback_page"
    assert not any("terminal_remeasure" in attempt.get("receipt", {}) for attempt in rescued[0]["attempts"])


# --------------------------------------------------------------------------
# authoring profile 9 (revision-eight behaviour): every measured failure raises
# --------------------------------------------------------------------------


def _profile_nine(snapshot_, *, pinned):
    from services.svg_authoring_profile import ART_DIRECTION_PROFILE_V9

    result = {**snapshot_, "authoring_profile": dict(ART_DIRECTION_PROFILE_V9), **(PIN if pinned else {})}
    result["digest"] = canonical_json_digest(result, allow_nan=True)
    return result


def test_profile_nine_previous_render_measured_below_a_gate_is_still_kept(snapshot, browser):
    pinned = _profile_nine(snapshot, pinned=True)
    ctx, stores = _glyph_ctx(pinned), _Stores()
    with font_validation_scope():
        payload, first_svg = _first_attempt_then_invalid_answer(ctx, stores)
        _original, (page, _png) = _glyph_rescue(ctx, stores, CONTENTS[1], payload=payload)
    assert page["terminal"]["remakeOutcome"] == "verbatim_flag_only" and page["svg_content"] == first_svg
    assert "text_overlap" in _measured_failure_kinds(page)
    validate_template_publication_page(pinned, page, index=1, count=COUNT, content=CONTENTS[1])


@pytest.mark.parametrize("pinned", [True, False])
def test_profile_nine_glyph_fallback_measured_below_a_gate(snapshot, browser, monkeypatch, pinned):
    # A deterministic body the render step measures below a layout gate (two lines drawn
    # over each other): profile nine raises for it after the page rendered.
    from services.generation_core.drivers.svg import fallback

    monkeypatch.setattr(fallback, "template_fallback_body_svg", lambda **_kwargs: _overlapping_body(1))
    snapshot_ = _profile_nine(snapshot, pinned=pinned)
    ctx, stores = _glyph_ctx(snapshot_), _Stores()
    with font_validation_scope():
        original, rescued = _glyph_rescue(ctx, stores, CONTENTS[1])
    if not pinned:
        assert rescued is None and stores.saved[1] == original  # today: the deck fails
        return
    page, png = rescued
    # v2: the rendered fallback passes the publication check, so it publishes flagged.
    assert page["terminal"]["remakeOutcome"] == "svg_template_fallback_page"
    assert "text_overlap" in _measured_failure_kinds(page)
    assert page["fixedGlyphPreview"]["pngDigest"] == bytes_digest(png)
    validate_template_publication_page(snapshot_, page, index=1, count=COUNT, content=CONTENTS[1])


def test_record_last_valid_render_is_a_no_op_without_the_pin():
    payload = {"fontAdvisories": [1], "assetOffer": {"a": 1}}
    terminal.record_last_valid_render({}, payload, "<svg/>")
    assert payload == {"fontAdvisories": [1], "assetOffer": {"a": 1}}
    terminal.record_last_valid_render(PIN, payload, "<svg/>")
    recorded = payload.pop(terminal.LAST_VALID_RENDER_KEY)
    assert recorded["state"] == {"fontAdvisories": [1], "assetOffer": {"a": 1}}
    recorded["state"]["assetOffer"]["a"] = 2
    assert payload["assetOffer"] == {"a": 1}  # a copy, not the live attempt state
