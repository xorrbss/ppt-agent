"""The deck's figure plan reaches the page author as advice (plan item S1).

A deck admitted with ``SVG_AUTHOR_FIGURE_ADVICE`` on pins the advice revision;
its asset offer records each figure page's planned figure, takeaway and
emphasis, and every author attempt of such a page (first, repair, rewrite)
carries one advisory block in the per-page request. A deck without the pin,
and every page without a planned figure, keeps its request bytes, and the
deck's cached system block never changes.
"""
from __future__ import annotations

import asyncio
import json
from copy import deepcopy
from types import SimpleNamespace

import pytest

from models.authored_infographic_plan import AuthoredInfographicPlan, AuthoredSlideInfographic, InfographicNode
from services.generation_core.authoring.author_slide_svg import SvgAuthorResult
from services.generation_core.drivers.svg import figure_advice as advice_mod
from services.generation_core.drivers.svg import icon_use_policy
from services.generation_core.drivers.svg.asset_slots import SvgAssetOffer
from services.ppt_writing_policy import WRITING_POLICY_ID
from tests.unit.test_author_slide_svg_asset_offer import _stub_provider, _style
from tests.unit.test_author_slide_svg_asset_offer import _svg as _page_svg
from tests.unit.test_generation_core_asset_offer import _build, fakes  # noqa: F401 - pytest fixture
from tests.unit.test_svg_attempt_cause import loop_harness  # noqa: F401 - pytest fixture
from utils import get_env, get_env_concurrency

PINNED = {advice_mod.SNAPSHOT_KEY: advice_mod.REVISION}
ADVICE = {"figure": "process", "takeaway": "3단계 대응", "emphasis": "분석"}


def _nodes(*labels):
    return tuple(InfographicNode(label=label) for label in labels)


def _plan():
    return AuthoredInfographicPlan(slides=(
        AuthoredSlideInfographic(index=0),
        AuthoredSlideInfographic(index=1, archetype="scene", weight="hero", takeaway="현장 점검",
                                 nodes=_nodes("센서", "경보", "현장")),
        AuthoredSlideInfographic(index=2, archetype="process", weight="hero", takeaway="3단계 대응",
                                 nodes=_nodes("수집", "분석", "대응"), emphasis=1),
        AuthoredSlideInfographic(index=3, archetype="kpi", weight="standard",
                                 nodes=_nodes("수집", "분석", "대응")),
    ))


def _offer(receipt=None, count=4):
    receipt = {advice_mod.RECEIPT_KEY: {"2": dict(ADVICE)}} if receipt is None else receipt
    return SvgAssetOffer(raster=[{} for _ in range(count)], vector=[{} for _ in range(count)],
                         slots=[{} for _ in range(count)], receipt=receipt)


# --- the pin, the recorded advice and the page's advice ------------------------------------------------

def test_snapshot_pin_gates_the_advice():
    assert advice_mod.figure_advice_policy(PINNED)
    assert not advice_mod.figure_advice_policy({})
    assert not advice_mod.figure_advice_policy({advice_mod.SNAPSHOT_KEY: "svg-author-figure-advice/v0"})
    assert not advice_mod.figure_advice_policy(None)


def test_plan_advice_covers_figure_pages_only():
    # The cover is quiet and the scene's figure is its offered picture: neither is advised.
    assert advice_mod.plan_figure_advice(_plan()) == {
        "2": {"figure": "process", "takeaway": "3단계 대응", "emphasis": "분석"},
        "3": {"figure": "kpi"},
    }


def test_every_plan_figure_but_scene_has_a_meaning():
    from models.authored_infographic_plan import ARCHETYPES

    assert set(advice_mod.FIGURE_MEANINGS) == set(ARCHETYPES) - {"none", "scene"}


@pytest.mark.parametrize("snapshot, offer, index", [
    ({}, _offer(), 2),                                                     # deck admitted without the pin
    (PINNED, None, 2),                                                     # no offer at all
    (PINNED, _offer(receipt={}), 2),                                       # offer sealed without advice
    (PINNED, _offer(), 1),                                                 # a page without a figure
    (PINNED, _offer(receipt={advice_mod.RECEIPT_KEY: {"2": {"figure": "scene"}}}), 2),
    (PINNED, _offer(receipt={advice_mod.RECEIPT_KEY: {"2": {"figure": "process", "x": 10}}}), 2),
    (PINNED, _offer(receipt={advice_mod.RECEIPT_KEY: {"2": {"figure": "process", "takeaway": ""}}}), 2),
    (PINNED, _offer(receipt={advice_mod.RECEIPT_KEY: ["process"]}), 2),
])
def test_no_advice_without_pin_offer_or_a_recorded_figure(snapshot, offer, index):
    assert advice_mod.page_figure_advice(snapshot, offer, index) is None


def test_a_pinned_figure_page_reads_its_recorded_advice():
    assert advice_mod.page_figure_advice(PINNED, _offer(), 2) == ADVICE


def test_prompt_block_is_advice_without_layout():
    block = advice_mod.figure_advice_prompt(ADVICE)
    assert block.startswith("\n\n")
    data = json.loads(block)[advice_mod.PROMPT_KEY]
    assert data == {"suggested_figure": "process", "figure_meaning": advice_mod.FIGURE_MEANINGS["process"],
                    "takeaway": "3단계 대응", "emphasis": "분석", "advice": advice_mod.ADVISORY_RULE}
    rule = advice_mod.ADVISORY_RULE
    assert "not a layout" in rule and "choose another composition freely" in rule
    assert "never adds, removes or rewords content" in rule
    for layout_word in ("px", "x=", "coordinate", "slot", "column"):
        assert layout_word not in block
    assert json.loads(advice_mod.figure_advice_prompt({"figure": "kpi"}))[advice_mod.PROMPT_KEY].keys() == {
        "suggested_figure", "figure_meaning", "advice"}
    with pytest.raises(ValueError, match="svg_figure_advice_invalid"):
        advice_mod.figure_advice_prompt({"figure": "none"})


# --- the offer records it only for a pinned deck -------------------------------------------------------

def test_offer_records_advice_only_when_asked(fakes, monkeypatch):  # noqa: F811
    from services.generation_core.assets import infographic_plan

    async def plan(*_args, **_kwargs):
        return _plan()

    monkeypatch.setattr(infographic_plan, "resolve_infographic_plan", plan)
    roles = ["cover", "content", "content", "content"]
    outline = SimpleNamespace(slides=[SimpleNamespace(content=f"# 슬라이드 {i}\n- 수집 분석 대응 센서 경보")
                                      for i in range(4)])
    unpinned = _build(outline=outline, roles=roles).receipt
    assert advice_mod.RECEIPT_KEY not in unpinned
    pinned = _build(outline=outline, roles=roles, record_figure_advice=True).receipt
    assert pinned[advice_mod.RECEIPT_KEY] == advice_mod.plan_figure_advice(_plan())
    assert {key: value for key, value in pinned.items() if key != advice_mod.RECEIPT_KEY} == unpinned


@pytest.mark.parametrize("snapshot, expected", [
    ({}, {}),
    (PINNED, {"record_figure_advice": True}),
    ({**PINNED, icon_use_policy.SNAPSHOT_KEY: icon_use_policy.REVISION},
     {"record_figure_archetypes": True, "record_figure_advice": True}),
])
def test_only_a_pinned_deck_asks_the_offer_for_its_advice(monkeypatch, snapshot, expected):
    from services.generation_core.assets.offer import AssetOffer
    from services.generation_core.drivers.svg import asset_slots

    calls = []

    async def build(*_args, **kwargs):
        calls.append(kwargs)
        return AssetOffer(receipt={"status": "built"})

    async def checkpoint(*_args, **_kwargs):
        return {}

    monkeypatch.setattr(asset_slots, "_build", build)
    monkeypatch.setattr(asset_slots, "_native_literal_pages", lambda *a, **k: None)
    monkeypatch.setattr("services.image_generation_service.ImageGenerationService", lambda *a: SimpleNamespace(
        is_image_generation_disabled=True, image_gen_func=None))
    monkeypatch.setattr("utils.asset_directory_utils.get_images_directory", lambda: "/synthetic")
    monkeypatch.setattr("utils.get_env.get_svg_illustration_mode_env", lambda: "off")
    monkeypatch.setattr("utils.get_env.get_svg_illustration_parts_env", lambda: ("cover", "scene"))
    monkeypatch.setattr(asset_slots, "template_step_pictures", lambda request: False)
    request = SimpleNamespace(svg_template_pin=None, svg_template_mode=None)
    asyncio.run(asset_slots.resolve_offer(request, SimpleNamespace(slides=[]), [], None,
                                          profile=SimpleNamespace(), checkpoint=checkpoint, durable=True,
                                          style_snapshot=snapshot))
    assert calls == [{"icons_only": True, "projection_revision": "svg-asset-projection/v1", **expected}]


# --- the knob is read at admission only ------------------------------------------------------------------

@pytest.mark.parametrize("value, expected", [(None, False), ("off", False), ("on", True), (" ON ", True),
                                            ("true", False)])
def test_setting_is_default_off(monkeypatch, value, expected):
    monkeypatch.setattr(get_env, "get_setting_env", lambda name, settings=None: value)
    assert get_env_concurrency.get_svg_author_figure_advice_env() is expected


def test_setting_is_registered_default_off():
    from constants.settings_registry import get_settings_by_key

    entry = get_settings_by_key()["SVG_AUTHOR_FIGURE_ADVICE"]
    assert entry["default"] == "off" and entry["choices"] == ["off", "on"]
    assert entry["targets"] == ["fastapi.runtime"]


def _admit(monkeypatch, value):
    from models.generate_presentation_request import GeneratePresentationRequest
    from services.svg_generation_admission import pin_svg_style

    monkeypatch.setattr(get_env, "get_svg_author_figure_advice_env", lambda settings=None: value)
    request = GeneratePresentationRequest(content="hello", template="authored", strategy="svg",
                                          common_header_mode="free")
    return request, pin_svg_style(request)


def test_fresh_admission_pins_the_advice_only_when_on(monkeypatch):
    _request, off = _admit(monkeypatch, False)
    assert advice_mod.SNAPSHOT_KEY not in off
    request, on = _admit(monkeypatch, True)
    assert on[advice_mod.SNAPSHOT_KEY] == advice_mod.REVISION
    # Nothing else in the frozen style moves: only the pin and the digest that covers it.
    assert {k: v for k, v in on.items() if k not in {advice_mod.SNAPSHOT_KEY, "digest"}} == {
        k: v for k, v in off.items() if k != "digest"}

    # A replay of the admitted request never reads the process setting again.
    def unexpected_live_read(settings=None):
        raise AssertionError("a frozen deck consulted SVG_AUTHOR_FIGURE_ADVICE")

    monkeypatch.setattr(get_env, "get_svg_author_figure_advice_env", unexpected_live_read)
    from services.svg_generation_admission import pin_svg_style
    assert pin_svg_style(request) == deepcopy(on)


# --- the author request ----------------------------------------------------------------------------------

def _author(monkeypatch, snapshot=None, index=1, **kwargs):
    from services.generation_core.authoring import author_slide_svg as module

    seen: dict = {}
    _stub_provider(monkeypatch, _page_svg(""), seen)
    result = asyncio.run(module.author_slide_svg("# 제목\n- 수집\n- 분석\n- 대응", snapshot or _style(), "content",
                                                 index, 4, writing_policy=WRITING_POLICY_ID, **kwargs))
    texts = []
    for message in seen["messages"]:
        parts = [message.content] if isinstance(message.content, str) else message.content
        texts.append("".join(part if isinstance(part, str) else getattr(part, "text", "") for part in parts))
    return result, texts


def test_author_request_carries_the_block_only_with_advice(monkeypatch):
    result, with_advice = _author(monkeypatch, figure_advice=dict(ADVICE))
    assert result.receipt["figure_advice"] == ADVICE
    block = advice_mod.figure_advice_prompt(ADVICE)
    assert block in with_advice[-1]
    _result, without = _author(monkeypatch)
    assert "figure_advice" not in _result.receipt
    assert all(advice_mod.PROMPT_KEY not in text for text in without)
    # Off is byte-identical: the advised request is the plain request plus exactly the block.
    assert without[:-1] == with_advice[:-1]
    assert without[-1] == with_advice[-1].replace(block, "")


def test_cached_system_block_is_unchanged_by_advice(monkeypatch):
    """A cacheable-layout deck (the default admitted profile) keeps one system block for all pages."""
    _request, snapshot = _admit(monkeypatch, True)
    from services.svg_authoring_profile import read_authoring_profile, uses_cacheable_author_layout

    assert uses_cacheable_author_layout(read_authoring_profile(snapshot))
    _r1, advised = _author(monkeypatch, snapshot, index=1, figure_advice=dict(ADVICE))
    _r2, other = _author(monkeypatch, snapshot, index=2, figure_advice={"figure": "kpi"})
    _r3, plain = _author(monkeypatch, snapshot, index=3)
    assert advised[0] == other[0] == plain[0]
    assert advice_mod.PROMPT_KEY not in advised[0] and advice_mod.SNAPSHOT_KEY not in advised[0]
    assert advice_mod.figure_advice_prompt(ADVICE) in advised[-1]


# --- every attempt of the page carries the same advice ---------------------------------------------------

def test_first_attempt_and_repair_carry_the_same_advice(loop_harness, monkeypatch):  # noqa: F811
    """Wiring: the sealed advice reaches the first attempt and the repair of the same page."""
    h = loop_harness
    h.ctx.snapshot = {**h.ctx.snapshot, **PINNED, icon_use_policy.SNAPSHOT_KEY: icon_use_policy.REVISION}
    icon = {"data_url": "data:image/png;base64,", "description": "icon: 수집", "required": False,
            "allowOmit": True, "kind": "icon", "vector": object()}
    vectors = [{} for _ in range(h.ctx.count)]
    vectors[0] = {"source-slot-icona": icon}
    h.ctx.asset_offer = SvgAssetOffer(
        raster=[{} for _ in range(h.ctx.count)], vector=vectors,
        slots=[{slot: {"kind": "icon", "mode": "flattened"} for slot in page} for page in vectors],
        receipt={icon_use_policy.RECEIPT_KEY: {"0": "process"}, advice_mod.RECEIPT_KEY: {"0": dict(ADVICE)}})
    # The first response places no required icon, so the page gets a static repair attempt.
    responses = [SvgAuthorResult('<svg data-index="0"/>', "raw-1",
                                 {"attempt_ordinal": 1, "validation_error": None, "vector_icons_used": []}),
                 SvgAuthorResult('<svg data-index="0"/>', "raw-2",
                                 {"attempt_ordinal": 2, "validation_error": None,
                                  "vector_icons_used": ["source-slot-icona"]})]
    monkeypatch.setattr("services.generation_core.drivers.svg.author.optional_vector_kinds",
                        lambda request, ctx: frozenset({"illustration", "spot", "icon"}))

    async def provider(*, index, before_dispatch, **kwargs):
        await before_dispatch()
        h.calls.append((index, deepcopy(h.saved[index]), kwargs))
        return responses.pop(0)

    monkeypatch.setattr("services.generation_core.authoring.author_slide_svg.author_slide_svg", provider)
    asyncio.run(h.run())
    assert len(h.calls) == 2 and h.calls[1][1].get("repair_hint")
    assert [call[2]["figure_advice"] for call in h.calls] == [ADVICE, ADVICE]


def test_an_unpinned_deck_sends_no_advice(loop_harness, monkeypatch):  # noqa: F811
    h = loop_harness
    h.ctx.asset_offer = _offer(receipt={advice_mod.RECEIPT_KEY: {"0": dict(ADVICE)}}, count=h.ctx.count)

    async def provider(*, index, before_dispatch, **kwargs):
        await before_dispatch()
        h.calls.append((index, deepcopy(h.saved[index]), kwargs))
        return SvgAuthorResult('<svg data-index="0"/>', "raw-1", {"attempt_ordinal": 1, "validation_error": None})

    monkeypatch.setattr("services.generation_core.authoring.author_slide_svg.author_slide_svg", provider)
    asyncio.run(h.run())
    assert h.calls and all("figure_advice" not in call[2] for call in h.calls)
