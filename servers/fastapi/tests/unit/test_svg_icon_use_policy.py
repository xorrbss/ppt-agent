"""Offered icons a step or diagram page must use (owner decision 2026-11-15, policy b).

In 24 live decks the deck's icons were selected and offered but every page's
receipt showed ``vectorIcons.used == []``. These tests pin the policy: a deck
admitted with it records each figure page's planned archetype, a step or diagram
page with offered vector icons is told to place one and fails (as a layout
failure, with a repair hint naming the icons) when it places none, and every
other page, deck and offer keeps the optional policy and its bytes.
"""
from __future__ import annotations

import asyncio
import json
from copy import deepcopy
from types import SimpleNamespace

import pytest

from services.generation_core.authoring.author_slide_svg import SvgAuthorResult
from services.generation_core.drivers.svg import icon_use_policy as policy
from services.generation_core.drivers.svg.asset_slots import SvgAssetOffer
from services.generation_core.quality.page_failure_kind import LAYOUT, page_failure_kind, quality_keeps_content
from services.ppt_writing_policy import WRITING_POLICY_ID
from tests.unit.test_author_slide_svg_asset_offer import ICON, _data_url, _stub_provider, _style
from tests.unit.test_author_slide_svg_asset_offer import _svg as _page_svg
from tests.unit.test_generation_core_asset_offer import _build, fakes  # noqa: F401 - pytest fixture
from tests.unit.test_svg_attempt_cause import loop_harness  # noqa: F401 - pytest fixture

PINNED = {policy.SNAPSHOT_KEY: policy.REVISION}
ICON_A, ICON_B, SPOT = "source-slot-icona", "source-slot-iconb", "source-slot-spot"
#: Stands in for a flattened vector icon; only its presence is read.
FLATTENED = object()


def _vector(kind="icon", description="icon: 수집", vector=FLATTENED):
    return {"data_url": "data:image/png;base64,", "description": description, "required": False,
            "allowOmit": True, "kind": kind, "vector": vector}


def _offer(archetype="process", *, vectors=None, page=0, count=2):
    vectors = {ICON_A: _vector(), ICON_B: _vector(description="icon: 분석")} if vectors is None else vectors
    pages = [{} for _ in range(count)]
    pages[page] = vectors
    receipt = {} if archetype is None else {policy.RECEIPT_KEY: {str(page): archetype}}
    return SvgAssetOffer(raster=[{} for _ in range(count)], vector=pages,
                         slots=[{slot: {"kind": entry["kind"], "mode": "flattened"} for slot, entry in page_.items()}
                                for page_ in pages], receipt=receipt)


def test_snapshot_pin_gates_the_policy():
    assert policy.icon_use_policy(PINNED)
    assert not policy.icon_use_policy({})
    assert not policy.icon_use_policy({policy.SNAPSHOT_KEY: "svg-icon-use/v0"})
    assert not policy.icon_use_policy(None)


@pytest.mark.parametrize("archetype", sorted(policy.REQUIRED_ARCHETYPES))
def test_step_and_diagram_pages_with_offered_icons_must_place_one(archetype):
    requirement = policy.required_icon_use(PINNED, _offer(archetype), 0, icons_optional=True)
    assert requirement == {"figure": archetype, "slots": {ICON_A: "icon: 수집", ICON_B: "icon: 분석"}}


@pytest.mark.parametrize("archetype", ["kpi", "gauge", "comparison", "before_after", "icon_list", "checklist",
                                       "scene", "none"])
def test_other_figures_keep_optional_icons(archetype):
    assert archetype not in policy.REQUIRED_ARCHETYPES
    assert policy.required_icon_use(PINNED, _offer(archetype), 0, icons_optional=True) is None


@pytest.mark.parametrize("snapshot, offer, index, optional", [
    ({}, _offer(), 0, True),                                   # deck admitted before the policy
    (PINNED, _offer(), 0, False),                              # every offered icon already required
    (PINNED, None, 0, True),                                   # no offer at all
    (PINNED, _offer(archetype=None), 0, True),                 # offer without archetypes (stored, unavailable)
    (PINNED, _offer(vectors={}), 0, True),                     # figure page offered no icon
    (PINNED, _offer(vectors={SPOT: _vector(kind="spot")}), 0, True),       # step pictures only
    (PINNED, _offer(vectors={ICON_A: _vector(vector=None)}), 0, True),     # not a flattened vector icon
    (PINNED, _offer(), 1, True),                               # another page
])
def test_no_requirement_without_policy_icons_or_plan(snapshot, offer, index, optional):
    assert policy.required_icon_use(snapshot, offer, index, icons_optional=optional) is None


def test_prompt_block_names_the_required_slots():
    requirement = {"figure": "hierarchy", "slots": {ICON_B: "icon: 분석", ICON_A: "icon: 수집"}}
    block = policy.icon_use_prompt(requirement, {ICON_A: {}, ICON_B: {}})
    data = json.loads(block)["required_icon_use"]
    assert data["figure"] == "hierarchy" and data["rule"] == policy.PROMPT_RULE
    assert data["at_least_one_of"] == [{"slot_id": ICON_A, "description": "icon: 수집"},
                                       {"slot_id": ICON_B, "description": "icon: 분석"}]
    assert "never draw, invent or fetch another icon" in policy.PROMPT_RULE
    with pytest.raises(ValueError, match="svg_required_icon_use_invalid"):
        policy.icon_use_prompt(requirement, {ICON_A: {}})
    with pytest.raises(ValueError, match="svg_required_icon_use_invalid"):
        policy.icon_use_prompt({"figure": "kpi", "slots": {ICON_A: ""}}, {ICON_A: {}})


def _payload(used, requirement=None):
    vector = {"offered": [ICON_A, ICON_B], "used": used, "optional": [ICON_A, ICON_B]}
    if requirement is not False:
        vector[policy.PAYLOAD_KEY] = requirement or {"figure": "process",
                                                     "slots": {ICON_A: "icon: 수집", ICON_B: "icon: 분석"}}
    return {"assetOffer": {"slots": {}, "vectorIcons": vector}}


def test_a_page_that_placed_none_of_its_required_icons_fails_as_layout():
    quality = {"passed": True, "geometry_passed": True}
    policy.apply_icon_use_quality(quality, _payload([]))
    assert quality["passed"] is False and quality["geometry_passed"] is True
    assert quality["failures"] == [{"kind": policy.FAILURE_KIND, "figure": "process", "icons": [
        {"slot_id": ICON_A, "description": "icon: 수집"}, {"slot_id": ICON_B, "description": "icon: 분석"}]}]
    assert page_failure_kind(policy.FAILURE_KIND) == LAYOUT
    assert quality_keeps_content(quality)


@pytest.mark.parametrize("payload", [
    _payload([ICON_B]),                       # one is enough
    _payload([], requirement=False),          # no requirement recorded
    _payload([], requirement={"figure": "process", "slots": {}}),
    {}, {"assetOffer": {}}, {"assetOffer": {"vectorIcons": {"offered": [], "used": []}}},
])
def test_no_failure_when_an_icon_is_placed_or_nothing_was_required(payload):
    quality = {"passed": True}
    policy.apply_icon_use_quality(quality, payload)
    assert quality == {"passed": True}


def test_repair_hint_names_the_offered_icons_and_the_other_failures():
    quality = {"passed": True}
    policy.apply_icon_use_quality(quality, _payload([]))
    quality["failures"].append({"kind": "text_overlap", "qid": "svg-4"})
    hint = json.loads(policy.icon_use_repair_hint(quality))
    assert hint["kind"] == "svg_icon_use_repair" and hint["figure"] == "process"
    assert [icon["slot_id"] for icon in hint["offered_icons"]] == [ICON_A, ICON_B]
    assert hint["other_failures"] == {"text_overlap": {"count": 1, "qids": ["svg-4"]}}
    assert "never shrink" in hint["instruction"] and "never draw or invent" in hint["instruction"]
    assert policy.icon_use_repair_hint({"failures": [{"kind": "text_overlap"}]}) is None


def test_offer_records_figure_archetypes_only_when_asked(fakes):  # noqa: F811
    assert policy.RECEIPT_KEY not in _build().receipt
    recorded = _build(record_figure_archetypes=True).receipt[policy.RECEIPT_KEY]
    # The scene page draws a picture, not an icon figure; the cover page has no figure.
    assert recorded == {"2": "process"}


@pytest.mark.parametrize("snapshot, expected", [({}, {}), (PINNED, {"record_figure_archetypes": True})])
def test_only_a_pinned_deck_asks_the_offer_for_its_figure_archetypes(monkeypatch, snapshot, expected):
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


def test_fresh_admission_pins_the_policy_and_replay_keeps_it():
    from models.generate_presentation_request import GeneratePresentationRequest
    from services.svg_generation_admission import pin_svg_style

    request = GeneratePresentationRequest(content="hello", template="authored", strategy="svg",
                                          common_header_mode="free")
    snapshot = pin_svg_style(request)
    assert snapshot[policy.SNAPSHOT_KEY] == policy.REVISION
    assert pin_svg_style(request) == deepcopy(snapshot)


def _author(monkeypatch, **kwargs):
    from services.generation_core.authoring import author_slide_svg as module
    from services.generation_core.drivers.svg.embed_assets import flatten_icon_svg

    icon = flatten_icon_svg(ICON.read_text(encoding="utf-8"), color="#1E5EFF")
    manifest = {ICON_A: {"data_url": _data_url((0, 0, 0, 0)), "description": "icon: 수집", "required": False,
                         "allowOmit": True, "kind": "icon", "vector": icon}}
    response = _page_svg(f'<image href="{ICON_A}" x="40" y="200" width="48" height="48" '
                         'preserveAspectRatio="xMidYMid meet"/>')
    seen: dict = {}
    _stub_provider(monkeypatch, response, seen)
    result = asyncio.run(module.author_slide_svg("# 제목", _style(), "content", 1, 3, source_images=manifest,
                                                 canonical_source_images=True,
                                                 writing_policy=WRITING_POLICY_ID, **kwargs))
    texts = []
    for message in seen["messages"]:
        parts = [message.content] if isinstance(message.content, str) else message.content
        texts.extend(part if isinstance(part, str) else getattr(part, "text", "") for part in parts)
    return result, "\n".join(texts)


def test_author_prompt_carries_the_block_only_with_a_requirement(monkeypatch):
    result, prompt = _author(monkeypatch, required_icon_use={"figure": "process", "slots": {ICON_A: "icon: 수집"}})
    assert result.receipt["vector_icons_used"] == [ICON_A]
    assert "required_icon_use" in prompt and ICON_A in prompt.split("required_icon_use", 1)[1]
    _result, unchanged = _author(monkeypatch)
    assert "required_icon_use" not in unchanged
    assert unchanged == prompt.replace(policy.icon_use_prompt(
        {"figure": "process", "slots": {ICON_A: "icon: 수집"}}, {ICON_A: {}}), "")


def test_static_repair_asks_for_an_offered_icon_and_the_repaired_page_passes(loop_harness, monkeypatch):  # noqa: F811
    """Wiring: the requirement reaches the author, render fails the page and the static repair names the icons."""
    h = loop_harness
    h.ctx.snapshot = {**h.ctx.snapshot, **PINNED}
    h.ctx.asset_offer = _offer("process", count=h.ctx.count)
    responses = [SvgAuthorResult('<svg data-index="0"/>', "raw-1",
                                 {"attempt_ordinal": 1, "validation_error": None, "vector_icons_used": []}),
                 SvgAuthorResult('<svg data-index="0"/>', "raw-2",
                                 {"attempt_ordinal": 2, "validation_error": None, "vector_icons_used": [ICON_B]})]
    # A new-copy deck: its icons are optional (``author.optional_vector_kinds``).
    monkeypatch.setattr("services.generation_core.drivers.svg.author.optional_vector_kinds",
                        lambda request, ctx: frozenset({"illustration", "spot", "icon"}))

    async def provider(*, index, before_dispatch, **kwargs):
        await before_dispatch()
        h.calls.append((index, deepcopy(h.saved[index]), kwargs))
        return responses.pop(0)

    monkeypatch.setattr("services.generation_core.authoring.author_slide_svg.author_slide_svg", provider)
    asyncio.run(h.run())
    assert all(call[2]["required_icon_use"] == {"figure": "process",
                                                "slots": {ICON_A: "icon: 수집", ICON_B: "icon: 분석"}}
               for call in h.calls)
    assert [call[1]["attempts"][-1]["attempt_cause"]["code"] for call in h.calls] == [
        "initial", f"static_quality:{policy.FAILURE_KIND}"]
    hint = json.loads(h.calls[1][1]["repair_hint"])
    assert hint["kind"] == "svg_icon_use_repair"
    assert [icon["slot_id"] for icon in hint["offered_icons"]] == [ICON_A, ICON_B]
    assert h.saved[0]["assetOffer"]["vectorIcons"][policy.PAYLOAD_KEY]["figure"] == "process"
    assert h.saved[0]["quality"]["passed"] is True
