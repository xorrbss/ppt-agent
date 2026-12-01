"""SVG_INSET_LOCAL_FIX: text a few px inside its box's minimum inset is corrected without a provider call.

The geometry below is the measured shape the checkpoints of 2026-11-07..21 show
(text 1-3px short of the 6px minimum at a card's top or bottom, number badges
24px tall around 13px glyphs). Failures come from ``text_layout_integrity``
itself, and the "remeasurement" moves the measured ink exactly as the candidate
moved the SVG, then runs the same check again.
"""
from __future__ import annotations

import asyncio
import copy
import json
import xml.etree.ElementTree as ET
from types import SimpleNamespace

import pytest

from services.generation_core.drivers.svg import inset_local_fix as inset
from services.generation_core.drivers.svg import text_layout_integrity as layout
from services.svg_contract import source_digest
from tests.unit.test_svg_attempt_cause import loop_harness  # noqa: F401 - pytest fixture

NS = "http://www.w3.org/2000/svg"
W, H = 1280, 720
PINNED = {inset.SNAPSHOT_KEY: inset.REVISION}


def _svg(body: str) -> str:
    return f'<svg xmlns="{NS}" width="{W}" height="{H}" viewBox="0 0 {W} {H}">{body}</svg>'


def _rect(qid, x, y, width, height, tag="rect"):
    return {"qid": qid, "tag": tag, "bbox": {"x": x, "y": y, "width": width, "height": height},
            "has_owned_text": False}


def _text(qid, x, y, width, text, *, font=16.0, ink_height=12.8):
    """A measured one-line text whose glyph ink starts at ``y`` and is ``ink_height`` tall."""
    ink = {"x": x, "y": y, "width": width, "height": ink_height}
    line = {"x": x, "y": y - font * 0.3, "width": width, "height": font * 1.4}
    return {"qid": qid, "tag": "text", "bbox": line, "font_size": font, "has_owned_text": True,
            "owned_text": text, "text_fragments": [line], "text_ink_fragments": [ink]}


def _measured(svg, *elements):
    """The page's measurement of ``svg`` with the text-layout check applied to it."""
    quality = {"passed": True, "measurement_complete": True, "failures": [], "source_digest": source_digest(svg),
               "browser_metrics": {"elements": list(elements)}}
    layout.apply_text_layout_quality(quality, svg, width=W, height=H)
    return quality


def _remeasured(local, quality):
    """``quality`` re-read after the candidate: every moved text's ink and every grown box follow the edit."""
    candidate = local["svg"]
    elements = copy.deepcopy(quality["browser_metrics"]["elements"])
    by_qid = {item["qid"]: item for item in elements}
    for change in local["changes"]:
        for qid in change["text_qids"]:
            for key in ("text_fragments", "text_ink_fragments"):
                for rect in by_qid[qid][key]:
                    rect["x"] += change["translate_x"]
                    rect["y"] += change["translate_y"]
        box = by_qid[change["container_qid"]]["bbox"]
        grow = change["enlarge_px"]
        box["x"] -= grow.get("left", 0)
        box["y"] -= grow.get("top", 0)
        box["width"] += grow.get("left", 0) + grow.get("right", 0)
        box["height"] += grow.get("top", 0) + grow.get("bottom", 0)
    return _measured(candidate, *elements)


def _node(svg, index):
    return list(ET.fromstring(svg).iter())[index]


CARD = _svg('<rect x="0" y="0" width="1280" height="720" fill="#FFFFFF"/>'
            '<rect x="100" y="100" width="300" height="80" fill="#EEF2FF"/>'
            '<text x="116" y="120" font-size="16">Quarterly revenue</text>')


@pytest.mark.parametrize("short", [1, 2, 3])
@pytest.mark.parametrize("side", ["top", "bottom"])
def test_top_or_bottom_text_one_to_three_px_tight_is_moved_and_then_passes(side, short):
    top = 100 + 6 - short if side == "top" else 180 - 6 + short - 12.8
    quality = _measured(CARD, _rect("svg-1", 0, 0, W, H), _rect("svg-2", 100, 100, 300, 80),
                        _text("svg-3", 116, top, 150, "Quarterly revenue"))
    [failure] = quality["failures"]
    assert failure["kind"] == layout.CONTAINER_INSET_KIND and failure["side"] == side

    local = inset.text_inset_repair(CARD, quality, width=W, height=H)

    assert local["status"] == "candidate_requires_remeasurement" and local["provider_calls"] == 0
    [change] = local["changes"]
    assert change["translate_y"] == (short if side == "top" else -short) and change["enlarge_px"] == {}
    assert float(_node(local["svg"], 3).get("y")) == pytest.approx(120 + change["translate_y"])
    assert _node(local["svg"], 3).get("x") == "116" and _node(local["svg"], 2).get("height") == "80"
    again = _remeasured(local, quality)
    assert again["passed"] is True and again["failures"] == []


BADGE = _svg('<rect x="72" y="264" width="30" height="24" fill="#2457D6"/>'
             '<text x="81" y="280" font-size="13" fill="#FFFFFF">01</text>')


def test_box_too_short_for_a_move_is_enlarged_at_its_tight_edge():
    # Live shape: a 24px badge around 13px glyphs, 5px from the top and 6px from the bottom.
    quality = _measured(BADGE, _rect("svg-1", 72, 264, 30, 24), _text("svg-2", 81.7, 269, 10.7, "01", ink_height=13))
    local = inset.text_inset_repair(BADGE, quality, width=W, height=H)

    [change] = local["changes"]
    assert change["translate_y"] == 0 and change["enlarge_px"] == {"top": 1}
    badge = _node(local["svg"], 1)
    assert (badge.get("y"), badge.get("height")) == ("263", "25")
    assert _node(local["svg"], 2).get("y") == "280"  # the text stays where the author put it
    assert _remeasured(local, quality)["passed"] is True


def test_band_tight_on_both_edges_grows_both_and_every_label_stays():
    band = _svg('<rect x="72" y="400" width="600" height="24" fill="#E5E7EB"/>'
                '<text x="86" y="416" font-size="14">Item</text><text x="304" y="416" font-size="14">Owner</text>')
    # Live shape: a 24px header band whose labels sit 3-4px from its top and bottom.
    quality = _measured(band, _rect("svg-1", 72, 400, 600, 24),
                        _text("svg-2", 86, 403, 30, "Item", ink_height=17),
                        _text("svg-3", 304, 404, 50, "Owner", ink_height=14))
    local = inset.text_inset_repair(band, quality, width=W, height=H)
    [change] = local["changes"]
    assert change["enlarge_px"] == {"top": 3, "bottom": 2} and change["text_qids"] == ["svg-2", "svg-3"]
    assert _remeasured(local, quality)["passed"] is True


def test_a_move_that_would_touch_a_rule_under_the_text_is_refused():
    ruled = _svg('<rect x="100" y="100" width="300" height="80" fill="#EEF2FF"/>'
                 '<text x="116" y="120" font-size="16">Quarterly revenue</text>'
                 '<line x1="116" y1="119" x2="380" y2="119" stroke="#999999"/>')
    quality = _measured(ruled, _rect("svg-1", 100, 100, 300, 80),
                        _text("svg-2", 116, 103, 150, "Quarterly revenue"), _rect("svg-3", 116, 117, 264, 0, "line"))
    assert inset.text_inset_repair(ruled, quality, width=W, height=H)["reason"] == "available_region_insufficient"


def test_a_box_that_would_grow_into_its_neighbour_is_refused():
    stacked = _svg('<rect x="72" y="240" width="30" height="24" fill="#999999"/>'
                   '<rect x="72" y="264" width="30" height="24" fill="#2457D6"/>'
                   '<text x="81" y="280" font-size="13">01</text>')
    quality = _measured(stacked, _rect("svg-1", 72, 240, 30, 24), _rect("svg-2", 72, 264, 30, 24),
                        _text("svg-3", 81.7, 269, 10.7, "01", ink_height=13))
    assert inset.text_inset_repair(stacked, quality, width=W, height=H)["reason"] == "available_region_insufficient"


def test_other_failure_kinds_leave_the_page_to_the_provider_repair():
    quality = _measured(CARD, _rect("svg-2", 100, 100, 300, 80), _text("svg-3", 116, 105, 150, "Quarterly revenue"))
    quality["failures"].append({"kind": "text_overlap", "qid": "svg-3"})
    assert inset.text_inset_repair(CARD, quality, width=W, height=H)["reason"] == "other_failures_require_recomposition"
    unbound = _measured(CARD, _rect("svg-2", 100, 100, 300, 80), _text("svg-3", 116, 105, 150, "Quarterly revenue"))
    unbound["source_digest"] = "sha256:other"
    assert inset.text_inset_repair(CARD, unbound, width=W, height=H)["reason"] == "measurement_binding_unavailable"


# --------------------------------------------------------------------------
# Native objects: a page with a declared table is corrected outside the table
# --------------------------------------------------------------------------

NATIVE = _svg('<rect x="100" y="100" width="300" height="80" fill="#EEF2FF"/>'
              '<text x="116" y="120" font-size="16">Quarterly revenue</text>'
              '<g id="kpi-table"><rect x="600" y="100" width="300" height="40" fill="#FFFFFF"/>'
              '<text x="606" y="124" font-size="16">Cell</text></g>')
NATIVE_RECORD = {"objects": [{"id": "kpi-table", "kind": "table", "raw": {"rows": [["Cell"]], "headerRows": 0}}],
                 "dropped": []}


def _native_payload(svg):
    from services.generation_core.drivers.svg.native_declarations import bind_native_declarations

    payload = {"attempts": [{"kind": "author"}]}
    bind_native_declarations(payload, svg, copy.deepcopy(NATIVE_RECORD))
    return payload


def test_native_page_moves_text_outside_the_table_and_its_declaration_follows():
    from services.generation_core.drivers.svg.native_declarations import bound_declarations

    quality = _measured(NATIVE, _rect("svg-1", 100, 100, 300, 80), _text("svg-2", 116, 104, 150, "Quarterly revenue"),
                        _rect("svg-4", 600, 100, 300, 40), _text("svg-5", 606, 110, 40, "Cell"))
    payload = _native_payload(NATIVE)
    local = inset.text_inset_repair(NATIVE, quality, width=W, height=H, native_ids=inset.native_group_ids(payload))
    assert local["changes"][0]["text_qids"] == ["svg-2"]
    assert ET.tostring(_node(local["svg"], 3)) == ET.tostring(_node(NATIVE, 3))  # the table group is untouched
    assert inset.follow_geometry_edit(payload, NATIVE, local["svg"]) is True
    assert bound_declarations(payload, local["svg"])[1] is True


def test_native_page_text_inside_a_declared_group_is_never_moved():
    quality = _measured(NATIVE, _rect("svg-4", 600, 100, 300, 40), _text("svg-5", 606, 104, 40, "Cell"))
    assert quality["failures"][0]["container_qid"] == "svg-4"
    payload = _native_payload(NATIVE)
    local = inset.text_inset_repair(NATIVE, quality, width=W, height=H, native_ids=inset.native_group_ids(payload))
    assert local["reason"] == "native_object_member"
    # A declared group that changed anyway is never carried over.
    edited = NATIVE.replace('x="606"', 'x="607"')
    assert inset.follow_geometry_edit(payload, NATIVE, edited) is False
    assert inset.follow_geometry_edit({"attempts": [{}]}, NATIVE, edited) is None


# --------------------------------------------------------------------------
# The render step: pinned decks only, trial measurement, unchanged fallback
# --------------------------------------------------------------------------

def _arguments(svg, quality, payload, *, snapshot=PINNED):
    async def checkpoint(*args, **kwargs):
        return None

    ctx = SimpleNamespace(snapshot=snapshot, source_reflow=False, raster_reconstruction=False,
                          canvas=SimpleNamespace(width_px=W, height_px=H))
    return dict(ctx=ctx, request=None, presentation_id=None, index=0, content="", payload=payload,
                svg=svg, ordinal=0, job=None, checkpoint=checkpoint, async_session_maker=None,
                write_png=None, observations=None, quality=quality, recovery_readability_policy=None,
                template_page=None, template_source_manifest=None, cache_remeasurement=None)


def _tight_card():
    quality = _measured(CARD, _rect("svg-2", 100, 100, 300, 80), _text("svg-3", 116, 105, 150, "Quarterly revenue"))
    quality["passed"] = False
    payload = {"attempts": [{"kind": "author", "quality": quality}], "initial_quality": {"stage": "first_response"},
               "svg_content": None}
    return quality, payload


def test_a_passing_candidate_is_kept_without_a_provider_call(monkeypatch):
    from services.generation_core.drivers.svg import render

    quality, payload = _tight_card()
    seen = {}

    async def fake_attempt_render(**kwargs):
        seen.update(kwargs)
        kwargs["payload"]["attempts"][-1]["quality"] = {"passed": True, "failures": []}
        kwargs["payload"].update(quality={"passed": True, "failures": []}, svg_content=kwargs["svg"])
        return ("published", b"png")

    monkeypatch.setattr(render, "_attempt_render", fake_attempt_render)
    result = asyncio.run(render._local_text_inset_repair(**_arguments(CARD, quality, payload)))

    assert result == ("published", b"png")
    assert seen["local_trial"] is True and seen["allow_existing_common_header"] is True
    assert float(_node(seen["svg"], 3).get("y")) == 121
    record = payload["attempts"][-1][inset.ATTEMPT_KEY]
    assert record["remeasured"] is True and record["remeasurement_passed"] is True
    assert "repair_hint" not in payload and payload["initial_quality"] == {"stage": "first_response"}


def test_a_failing_trial_restores_the_page_for_the_unchanged_provider_repair(monkeypatch):
    from services.generation_core.drivers.svg import render

    quality, payload = _tight_card()
    before = copy.deepcopy(payload)

    async def fake_attempt_render(**kwargs):
        kwargs["payload"]["attempts"][-1]["quality"] = {"passed": False, "failures": [{"kind": "text_overlap"}]}
        kwargs["payload"]["svg_content"] = kwargs["svg"]
        kwargs["payload"]["initial_quality"] = {"stage": "overwritten"}
        return render.LOCAL_TRIAL_FAILED

    monkeypatch.setattr(render, "_attempt_render", fake_attempt_render)
    assert asyncio.run(render._local_text_inset_repair(**_arguments(CARD, quality, payload))) is None

    record = payload["attempts"][-1].pop(inset.ATTEMPT_KEY)
    assert record["remeasured"] is True and record["remaining_failure_kinds"] == ["text_overlap"]
    assert payload == before
    assert payload["attempts"][-1]["quality"] is quality  # the caller's own measurement, by identity
    # The attempt already had its correction: the provider repair runs on the next pass.
    payload["attempts"][-1][inset.ATTEMPT_KEY] = record
    assert asyncio.run(render._local_text_inset_repair(**_arguments(CARD, quality, payload))) is None


def test_a_refused_candidate_never_renders(monkeypatch):
    from services.generation_core.drivers.svg import render

    stacked = _svg('<rect x="72" y="240" width="30" height="24" fill="#999999"/>'
                   '<rect x="72" y="264" width="30" height="24" fill="#2457D6"/>'
                   '<text x="81" y="280" font-size="13">01</text>')
    quality = _measured(stacked, _rect("svg-1", 72, 240, 30, 24), _rect("svg-2", 72, 264, 30, 24),
                        _text("svg-3", 81.7, 269, 10.7, "01", ink_height=13))
    payload = {"attempts": [{"kind": "author", "quality": quality}]}

    async def fake_attempt_render(**kwargs):
        raise AssertionError("a refused candidate must not be measured")

    monkeypatch.setattr(render, "_attempt_render", fake_attempt_render)
    assert asyncio.run(render._local_text_inset_repair(**_arguments(stacked, quality, payload))) is None
    assert payload["attempts"][-1][inset.ATTEMPT_KEY]["reason"] == "available_region_insufficient"


def test_native_page_trial_requires_the_declarations_to_still_bind(monkeypatch):
    from services.generation_core.drivers.svg import render
    from services.generation_core.drivers.svg.native_declarations import PAYLOAD_KEY, native_binding_digest

    quality = _measured(NATIVE, _rect("svg-1", 100, 100, 300, 80), _text("svg-2", 116, 104, 150, "Quarterly revenue"))
    quality["passed"] = False
    payload = _native_payload(NATIVE)
    payload["attempts"][-1]["quality"] = quality
    seen = {}

    async def fake_attempt_render(**kwargs):
        seen.update(kwargs, digest=kwargs["payload"][PAYLOAD_KEY]["svgDigest"])
        return render.LOCAL_TRIAL_FAILED

    monkeypatch.setattr(render, "_attempt_render", fake_attempt_render)
    assert asyncio.run(render._local_text_inset_repair(**_arguments(NATIVE, quality, payload))) is None
    assert seen["local_trial"] == "native_bound" and seen["digest"] == native_binding_digest(seen["svg"])
    # Restored with the page: the record binds the author's page again.
    assert payload[PAYLOAD_KEY]["svgDigest"] == native_binding_digest(NATIVE)


def test_knob_off_deck_keeps_its_behaviour(monkeypatch):
    from services.generation_core.drivers.svg import render

    quality, payload = _tight_card()
    before = copy.deepcopy(payload)

    async def fake_attempt_render(**kwargs):
        raise AssertionError("a deck admitted without the pin never runs the correction")

    monkeypatch.setattr(render, "_attempt_render", fake_attempt_render)
    for snapshot in ({}, {inset.SNAPSHOT_KEY: "svg-inset-local-fix/v0"}):
        assert asyncio.run(render._local_text_inset_repair(**_arguments(CARD, quality, payload,
                                                                         snapshot=snapshot))) is None
    assert payload == before


def _loop(h, monkeypatch, readings, *, pinned):
    from services.generation_core.authoring.author_slide_svg import SvgAuthorResult

    h.ctx.snapshot = {**h.ctx.snapshot, layout.SNAPSHOT_KEY: layout.REVISION, **(PINNED if pinned else {})}
    page = CARD

    async def provider(*, index, before_dispatch, **kwargs):
        await before_dispatch()
        h.calls.append((index, copy.deepcopy(h.saved[index]), kwargs))
        return SvgAuthorResult(page, "raw-response",
                               {"attempt_ordinal": kwargs["receipt_attempt_ordinal"], "validation_error": None})

    async def render(svg_text, **_kwargs):
        reading = readings.pop(0)
        quality = {"passed": True, "measurement_complete": True, "failures": [], "verified": True,
                   "source_digest": source_digest(svg_text), "browser_metrics": {"elements": reading}}
        return SimpleNamespace(png=b"png", quality=quality)

    monkeypatch.setattr("services.generation_core.authoring.author_slide_svg.author_slide_svg", provider)
    monkeypatch.setattr("services.svg_renderer.render_svg_with_metrics", render)
    asyncio.run(h.run())


def _reading(ink_top):
    return [_rect("svg-1", 0, 0, W, H), _rect("svg-2", 100, 100, 300, 80),
            _text("svg-3", 116, ink_top, 150, "Quarterly revenue")]


@pytest.mark.parametrize("pinned", [True, False])
def test_attempt_loop_publishes_a_corrected_page_without_a_second_provider_call(loop_harness, monkeypatch,  # noqa: F811
                                                                                pinned):
    h = loop_harness
    # Glyph ink 5px under the card top; the second reading is of the corrected page
    # (pinned) or of the provider's repaired page (not pinned).
    _loop(h, monkeypatch, [_reading(105), _reading(106)], pinned=pinned)
    assert h.saved[0]["quality"]["passed"] is True
    if pinned:
        assert len(h.calls) == 1
        record = h.saved[0]["attempts"][-1][inset.ATTEMPT_KEY]
        assert record["remeasurement_passed"] is True and record["changes"][0]["translate_y"] == 1
        assert 'y="121"' in h.saved[0]["svg_content"]
    else:
        assert [call[1]["attempts"][-1]["attempt_cause"]["code"] for call in h.calls] == [
            "initial", f"static_quality:{layout.CONTAINER_INSET_KIND}"]
        assert inset.ATTEMPT_KEY not in h.saved[0]["attempts"][0]


def test_attempt_loop_sends_a_page_the_correction_did_not_pass_to_the_provider_unchanged(loop_harness,  # noqa: F811
                                                                                         monkeypatch):
    h = loop_harness
    # The corrected page still measures tight (4px, unlike the author's 5px): the trial fails.
    _loop(h, monkeypatch, [_reading(105), _reading(104), _reading(107)], pinned=True)
    assert [call[1]["attempts"][-1]["attempt_cause"]["code"] for call in h.calls] == [
        "initial", f"static_quality:{layout.CONTAINER_INSET_KIND}"]
    dispatched = h.calls[1][1]
    first = dispatched["attempts"][0]
    assert first[inset.ATTEMPT_KEY]["remeasurement_passed"] is False
    # The provider repair is asked about the author's page and its own measurement.
    hint = json.loads(dispatched["repair_hint"])
    assert hint["kind"] == "svg_text_layout_repair" and hint["witnesses"][0]["inset_px"] == 5.0
    assert [failure["inset_px"] for failure in first["quality"]["failures"]] == [5.0]
    assert first[inset.ATTEMPT_KEY]["remaining_failure_kinds"] == [layout.CONTAINER_INSET_KIND]
    assert h.saved[0]["quality"]["passed"] is True


@pytest.mark.parametrize("on", [False, True])
def test_fresh_admission_pins_the_correction_only_when_on(monkeypatch, on):
    from models.generate_presentation_request import GeneratePresentationRequest
    from services.svg_generation_admission import pin_svg_style

    if on:
        monkeypatch.setenv("SVG_INSET_LOCAL_FIX", "on")
    else:
        monkeypatch.setenv("SVG_INSET_LOCAL_FIX", "off")
    snapshot = pin_svg_style(GeneratePresentationRequest(content="deck", strategy="svg"))
    assert inset.inset_fix_policy(snapshot) is on
    assert (inset.SNAPSHOT_KEY in snapshot) is on


@pytest.mark.parametrize("raw", [None, "", "bogus", "on"])
def test_default_is_on_and_only_an_explicit_off_disables(monkeypatch, raw):
    from utils.get_env_concurrency import get_svg_inset_local_fix_env

    if raw is None:
        monkeypatch.delenv("SVG_INSET_LOCAL_FIX", raising=False)
    else:
        monkeypatch.setenv("SVG_INSET_LOCAL_FIX", raw)
    assert get_svg_inset_local_fix_env() is True


@pytest.mark.parametrize("raw", ["off", "false", "0"])
def test_explicit_off_disables(monkeypatch, raw):
    from utils.get_env_concurrency import get_svg_inset_local_fix_env

    monkeypatch.setenv("SVG_INSET_LOCAL_FIX", raw)
    assert get_svg_inset_local_fix_env() is False


def test_tight_card_is_corrected_in_the_real_renderer():
    """The measured geometry of a real render, corrected and measured again by the same renderer."""
    from services.svg_renderer import render_svg_with_metrics
    from utils.slide_capture import find_chrome

    if find_chrome() is None:
        pytest.skip("headless Chrome is required")

    def page(baseline):
        return _svg('<rect x="0" y="0" width="1280" height="720" fill="#FFFFFF"/>'
                    '<rect x="100" y="100" width="420" height="120" fill="#EEF2FF"/>'
                    f'<text x="120" y="{baseline}" font-family="Noto Sans KR" font-size="28" fill="#111111">'
                    'Revenue grew</text>')

    def measure(svg):
        quality = asyncio.run(render_svg_with_metrics(svg, width=W, height=H)).quality
        layout.apply_text_layout_quality(quality, svg, width=W, height=H)
        return quality

    probe = measure(page(150))
    [text] = [item for item in probe["browser_metrics"]["elements"] if item.get("has_owned_text")]
    ink_top = text["text_ink_fragments"][0]["y"]
    baseline = 150 - round(ink_top - (100 + 4))  # glyph ink 4px below the card top
    svg = page(baseline)
    first = measure(svg)
    assert [failure["kind"] for failure in first["failures"]] == [layout.CONTAINER_INSET_KIND]

    local = inset.text_inset_repair(svg, first, width=W, height=H)
    assert local["status"] == "candidate_requires_remeasurement"
    again = measure(local["svg"])
    assert again["passed"] is True and again["failures"] == []
