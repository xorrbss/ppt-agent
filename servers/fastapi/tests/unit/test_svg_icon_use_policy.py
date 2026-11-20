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


# --- model-drawn pictures of a template-picture deck: every offered one must be placed -------------

PICTURE_PIN = {"template_pictures": True, policy.PICTURE_USE_KEY: policy.PICTURE_USE_REVISION}
SPOT_B = "source-slot-spotb"


def _spots():
    return {SPOT: _vector(kind="spot", description="picture: 수집"),
            SPOT_B: _vector(kind="spot", description="picture: 분석")}


@pytest.mark.parametrize("snapshot, expected", [
    (PICTURE_PIN, True),
    ({}, False),
    ({policy.PICTURE_USE_KEY: policy.PICTURE_USE_REVISION}, False),      # the knob's own pin is missing
    ({"template_pictures": True}, False),                                # a deck admitted before the rule
    ({**PICTURE_PIN, policy.PICTURE_USE_KEY: "svg-template-picture-use/v0"}, False),
    ({**PICTURE_PIN, policy.PICTURE_USE_KEY: "svg-template-picture-use/v1"}, True),   # admitted before v2
    ({**PICTURE_PIN, policy.PICTURE_USE_KEY: "svg-template-picture-use/v3"}, False),
    (None, False),
])
def test_picture_use_is_gated_by_its_own_frozen_pin(snapshot, expected):
    assert policy.picture_use_policy(snapshot) is expected


@pytest.mark.parametrize("archetype", ["process", "roadmap", "before_after", "kpi", None])
def test_a_page_offered_pictures_must_place_all_of_them_whatever_its_figure(archetype):
    snapshot = {**PINNED, **PICTURE_PIN}
    requirement = policy.required_icon_use(snapshot, _offer(archetype, vectors=_spots()), 0, icons_optional=True)
    assert requirement == {"figure": archetype or "picture", "slots": {},
                           "pictures": {SPOT: "picture: 수집", SPOT_B: "picture: 분석"}}


def test_pictures_and_icons_on_one_page_keep_both_requirements():
    vectors = {ICON_A: _vector(), **_spots()}
    requirement = policy.required_icon_use({**PINNED, **PICTURE_PIN}, _offer("process", vectors=vectors), 0,
                                           icons_optional=True)
    assert requirement == {"figure": "process", "slots": {ICON_A: "icon: 수집"},
                           "pictures": {SPOT: "picture: 수집", SPOT_B: "picture: 분석"}}


def test_without_the_pin_pictures_stay_optional_and_the_icon_requirement_is_unchanged():
    assert policy.required_icon_use(PINNED, _offer("process", vectors=_spots()), 0, icons_optional=True) is None
    mixed = {ICON_A: _vector(), **_spots()}
    assert policy.required_icon_use(PINNED, _offer("process", vectors=mixed), 0, icons_optional=True) == {
        "figure": "process", "slots": {ICON_A: "icon: 수집"}}
    # A pinned deck's page without any picture keeps the exact icon-only shape.
    assert policy.required_icon_use({**PINNED, **PICTURE_PIN}, _offer("process"), 0, icons_optional=True) == {
        "figure": "process", "slots": {ICON_A: "icon: 수집", ICON_B: "icon: 분석"}}


def test_a_picture_slot_without_a_flattened_drawing_is_not_required():
    vectors = {SPOT: _vector(kind="spot", vector=None)}
    assert policy.required_icon_use({**PINNED, **PICTURE_PIN}, _offer("process", vectors=vectors), 0,
                                    icons_optional=True) is None


def test_prompt_block_lists_every_picture_and_keeps_the_icon_rule_for_icons():
    requirement = {"figure": "process", "slots": {ICON_A: "icon: 수집"},
                   "pictures": {SPOT_B: "picture: 분석", SPOT: "picture: 수집"}}
    block = json.loads(policy.icon_use_prompt(requirement, {ICON_A: {}, SPOT: {}, SPOT_B: {}}))["required_icon_use"]
    assert block["all_of"] == [{"slot_id": SPOT, "description": "picture: 수집"},
                               {"slot_id": SPOT_B, "description": "picture: 분석"}]
    assert block["at_least_one_of"] == [{"slot_id": ICON_A, "description": "icon: 수집"}]
    assert block["rule"] == policy.PROMPT_RULE and block["picture_rule"] == policy.PICTURE_PROMPT_RULE
    only = json.loads(policy.icon_use_prompt({"figure": "picture", "slots": {}, "pictures": {SPOT: "x"}},
                                             {SPOT: {}}))["required_icon_use"]
    assert "at_least_one_of" not in only and "rule" not in only and only["figure"] == "picture"
    for bad in ({"figure": "process", "slots": {}, "pictures": {}},
                {"figure": "process", "slots": {}, "pictures": {"source-slot-unknown": "x"}},
                {"figure": 3, "slots": {}, "pictures": {SPOT: "x"}}):
        with pytest.raises(ValueError, match="svg_required_icon_use_invalid"):
            policy.icon_use_prompt(bad, {SPOT: {}})


def _picture_payload(used, requirement=None):
    requirement = requirement or {"figure": "roadmap", "slots": {},
                                  "pictures": {SPOT: "picture: 수집", SPOT_B: "picture: 분석"}}
    return {"assetOffer": {"slots": {}, "vectorIcons": {
        "offered": [SPOT, SPOT_B], "used": used, "optional": [SPOT, SPOT_B], policy.PAYLOAD_KEY: requirement}}}


def test_a_page_that_left_a_required_picture_out_fails_as_layout_and_names_the_missing_ones():
    quality = {"passed": True, "geometry_passed": True}
    policy.apply_icon_use_quality(quality, _picture_payload([SPOT]))
    assert quality["passed"] is False and quality["geometry_passed"] is True
    assert quality["failures"] == [{"kind": policy.FAILURE_KIND, "figure": "roadmap",
                                    "pictures": [{"slot_id": SPOT_B, "description": "picture: 분석"}]}]
    assert page_failure_kind(policy.FAILURE_KIND) == LAYOUT and quality_keeps_content(quality)


def test_all_pictures_placed_passes_and_icons_alone_do_not_excuse_a_missing_picture():
    quality = {"passed": True}
    policy.apply_icon_use_quality(quality, _picture_payload([SPOT_B, SPOT]))
    assert quality == {"passed": True}
    both = {"figure": "process", "slots": {ICON_A: "icon: 수집"}, "pictures": {SPOT: "picture: 수집"}}
    quality = {"passed": True}
    policy.apply_icon_use_quality(quality, _picture_payload([ICON_A], both))
    assert quality["failures"][0]["pictures"] == [{"slot_id": SPOT, "description": "picture: 수집"}]
    assert "icons" not in quality["failures"][0]
    quality = {"passed": True}
    policy.apply_icon_use_quality(quality, _picture_payload([SPOT], both))
    assert quality["failures"][0]["icons"] == [{"slot_id": ICON_A, "description": "icon: 수집"}]
    assert "pictures" not in quality["failures"][0]


def test_picture_repair_hint_names_the_missing_pictures_and_keeps_the_icon_hint_unchanged():
    quality = {"passed": True}
    policy.apply_icon_use_quality(quality, _picture_payload([SPOT]))
    quality["failures"].append({"kind": "text_overlap", "qid": "svg-4"})
    hint = json.loads(policy.icon_use_repair_hint(quality))
    assert hint["kind"] == "svg_icon_use_repair" and hint["instruction"] == policy.PICTURE_REPAIR_INSTRUCTION
    assert hint["missing_pictures"] == [{"slot_id": SPOT_B, "description": "picture: 분석"}]
    assert hint["other_failures"] == {"text_overlap": {"count": 1, "qids": ["svg-4"]}}
    icons_only = {"passed": True}
    policy.apply_icon_use_quality(icons_only, _payload([]))
    assert json.loads(policy.icon_use_repair_hint(icons_only))["instruction"] == policy.REPAIR_INSTRUCTION
    assert "missing_pictures" not in json.loads(policy.icon_use_repair_hint(icons_only))


# --- picture-use v2: a mistyped slot id is named on the retry instead of failing it blind ------------

PICTURE_PIN_V1 = {"template_pictures": True, policy.PICTURE_USE_KEY: policy.PICTURE_USE_REVISION_V1}
#: Slot ids as the offer writes them (20 hex digits), so a mistyped one looks like the live failure.
LIVE_SPOTS = [f"source-slot-{index:x}4cafddc61862b6afdc8" for index in range(5)]
TYPO = "source-slot-04cafddc61862b6afcd8"
#: sha256 of the v1 picture blocks, recorded from the code of 2ff1df3b5 (before revision two existed).
V1_MIXED_BLOCK_SHA256 = "e40b58756f0b4d3e400bf5f43bb8f98860e74f886afdb619144a49b519536b65"
V1_PICTURE_BLOCK_SHA256 = "ce8382e4e0d360ac1da4adf97141a5a2d7dbfd69493fd94dfabac23f36523ae4"
MIXED = {"figure": "process", "slots": {ICON_A: "icon: 수집"},
         "pictures": {SPOT_B: "picture: 분석", SPOT: "picture: 수집"}}


def _sha256(text: str) -> str:
    import hashlib
    return hashlib.sha256(text.encode()).hexdigest()


def test_fresh_admissions_pin_v2_and_both_revisions_require_the_same_pictures():
    assert policy.PICTURE_USE_REVISION == "svg-template-picture-use/v2"
    assert policy.PICTURE_USE_REVISION_V1 == "svg-template-picture-use/v1"
    assert policy.picture_use_revision(PICTURE_PIN) == policy.PICTURE_USE_REVISION
    assert policy.picture_use_revision(PICTURE_PIN_V1) == policy.PICTURE_USE_REVISION_V1
    assert policy.picture_use_revision({policy.PICTURE_USE_KEY: policy.PICTURE_USE_REVISION}) is None
    for pin in (PICTURE_PIN, PICTURE_PIN_V1):
        assert policy.required_icon_use({**PINNED, **pin}, _offer("process", vectors=_spots()), 0,
                                        icons_optional=True) == {
            "figure": "process", "slots": {}, "pictures": {SPOT: "picture: 수집", SPOT_B: "picture: 분석"}}


@pytest.mark.parametrize("snapshot", [None, {}, PINNED, PICTURE_PIN_V1, {**PINNED, **PICTURE_PIN_V1},
                                      {**PICTURE_PIN, policy.PICTURE_USE_KEY: "svg-template-picture-use/v3"}])
def test_every_deck_but_a_v2_one_keeps_the_v1_picture_block_bytes(snapshot):
    manifest = {ICON_A: {}, SPOT: {}, SPOT_B: {}}
    assert _sha256(policy.icon_use_prompt(MIXED, manifest, snapshot=snapshot)) == V1_MIXED_BLOCK_SHA256
    assert _sha256(policy.icon_use_prompt(MIXED, manifest)) == V1_MIXED_BLOCK_SHA256
    only = {"figure": "picture", "slots": {}, "pictures": {SPOT: "picture: 수집"}}
    assert _sha256(policy.icon_use_prompt(only, {SPOT: {}}, snapshot=snapshot)) == V1_PICTURE_BLOCK_SHA256
    # The icon-only block has no picture rule and ignores the snapshot.
    icons = {"figure": "process", "slots": {ICON_A: "icon: 수집"}}
    assert (policy.icon_use_prompt(icons, {ICON_A: {}}, snapshot=PICTURE_PIN)
            == policy.icon_use_prompt(icons, {ICON_A: {}}, snapshot=snapshot))


def test_a_v2_deck_is_asked_to_copy_every_slot_id_exactly():
    manifest = {ICON_A: {}, SPOT: {}, SPOT_B: {}}
    v2 = json.loads(policy.icon_use_prompt(MIXED, manifest, snapshot=PICTURE_PIN))["required_icon_use"]
    v1 = json.loads(policy.icon_use_prompt(MIXED, manifest, snapshot=PICTURE_PIN_V1))["required_icon_use"]
    assert v2["picture_rule"] == policy.PICTURE_PROMPT_RULE_V2
    assert "character for character" in policy.PICTURE_PROMPT_RULE_V2
    # v2 differs from v1 only by the smaller picture size with its inset and the copy sentence.
    assert "80-160px" in policy.PICTURE_PROMPT_RULE and "80-160px" not in policy.PICTURE_PROMPT_RULE_V2
    assert "64-96px wide for a step picture" in policy.PICTURE_PROMPT_RULE_V2
    assert "within 8px of the edge of the box" in policy.PICTURE_PROMPT_RULE_V2
    head, tail = policy.PICTURE_PROMPT_RULE.split(policy._PICTURE_SIZE_V1)
    assert policy.PICTURE_PROMPT_RULE_V2.startswith(head + policy._PICTURE_SIZE_V2 + tail)
    assert {key: value for key, value in v2.items() if key != "picture_rule"} == {
        key: value for key, value in v1.items() if key != "picture_rule"}


@pytest.mark.parametrize("snapshot", [None, {}, PINNED, PICTURE_PIN_V1,
                                      {**PICTURE_PIN, "template_pictures": False}])
def test_an_unknown_slot_is_the_bare_code_for_every_deck_but_a_v2_one(snapshot):
    assert policy.unknown_slot_error(snapshot, [TYPO], offered={LIVE_SPOTS[0]: {}}, used=set(),
                                     requirement={"figure": "process", "slots": {},
                                                  "pictures": {LIVE_SPOTS[0]: "x"}}) == policy.UNKNOWN_SLOT_CODE


def test_a_v2_unknown_slot_names_the_written_href_and_the_unplaced_slots_required_pictures_first():
    from services.generation_core.drivers.svg.attempt_cause import static_cause
    from services.generation_failure_class import classify_generation_failure

    offered = {**{slot: {} for slot in LIVE_SPOTS}, ICON_A: {}, "source-slot-photo": {}}
    requirement = {"figure": "process", "slots": {ICON_A: "icon: 수집"},
                   "pictures": {slot: f"picture {index}" for index, slot in enumerate(LIVE_SPOTS)}}
    used = set(LIVE_SPOTS[:2] + LIVE_SPOTS[3:])            # four of five pictures placed
    error = policy.unknown_slot_error(PICTURE_PIN, [TYPO, TYPO, None], offered=offered, used=used,
                                      requirement=requirement)
    code, separator, rest = error.partition(": ")
    assert (code, separator) == (policy.UNKNOWN_SLOT_CODE, ": ")
    detail = json.loads(rest)
    assert detail["instruction"] == policy.UNKNOWN_SLOT_INSTRUCTION
    assert detail["unknown_hrefs"] == [TYPO, ""]
    assert detail["unplaced_offered_slots"] == [LIVE_SPOTS[2], ICON_A, "source-slot-photo"]
    assert "unplaced_not_listed" not in detail
    assert len(error) <= 600
    # The code before the colon still classifies the retry and the page's failure.
    assert static_cause(validation_error=error) == {"code": "static_quality:" + policy.UNKNOWN_SLOT_CODE}
    assert classify_generation_failure(error) == classify_generation_failure(policy.UNKNOWN_SLOT_CODE)
    assert error.split(":", 1)[0] == policy.UNKNOWN_SLOT_CODE


def test_a_v2_unknown_slot_detail_fits_the_correction_the_retry_keeps():
    offered = {f"source-slot-{index:020x}": {} for index in range(40)}
    pictures = {slot: "" for slot in list(offered)[30:]}
    long_hrefs = [f"https://example.invalid/{index}/" + "x" * 300 for index in range(5)]
    error = policy.unknown_slot_error(PICTURE_PIN, long_hrefs, offered=offered, used=set(),
                                      requirement={"figure": "process", "slots": {}, "pictures": pictures})
    assert len(error) <= 600
    detail = json.loads(error.partition(": ")[2])
    # The hrefs give way before the slot ids do: one is kept, cut to 80 characters.
    assert len(detail["unknown_hrefs"]) == 1 and len(detail["unknown_hrefs"][0]) == 80
    listed = detail["unplaced_offered_slots"]
    assert len(listed) >= 5
    assert listed and listed == (sorted(pictures) + sorted(set(offered) - set(pictures)))[:len(listed)]
    assert detail["unplaced_not_listed"] == 40 - len(listed)
    # An href that escapes to several times its length leaves no room for a slot: it is dropped
    # and the slot ids are listed instead, so the retry always learns a valid id.
    escaped = json.loads(policy.unknown_slot_error(
        PICTURE_PIN, [chr(1) * 300], offered=offered, used=set(),
        requirement={"figure": "process", "slots": {}, "pictures": pictures}).partition(": ")[2])
    assert escaped["unknown_hrefs"] == [] and len(escaped["unplaced_offered_slots"]) >= 7
    # Nothing unplaced: the list is empty and nothing is reported as left out.
    assert json.loads(policy.unknown_slot_error(PICTURE_PIN, [TYPO], offered={SPOT: {}}, used={SPOT})
                      .partition(": ")[2])["unplaced_offered_slots"] == []


def _author_pictures(monkeypatch, snapshot, href):
    from services.generation_core.authoring import author_slide_svg as module
    from services.generation_core.drivers.svg.embed_assets import flatten_icon_svg

    picture = flatten_icon_svg(ICON.read_text(encoding="utf-8"), color="#1E5EFF")
    manifest = {slot: {"data_url": _data_url((0, 0, 0, 0)), "description": f"picture {index}", "required": False,
                       "allowOmit": True, "kind": "spot", "vector": picture}
                for index, slot in enumerate(LIVE_SPOTS[:2])}
    requirement = {"figure": "process", "slots": {}, "pictures": {slot: manifest[slot]["description"]
                                                                  for slot in manifest}}
    response = _page_svg("".join(f'<image href="{slot}" x="{40 + 200 * index}" y="200" width="120" height="120" '
                                 'preserveAspectRatio="xMidYMid meet"/>'
                                 for index, slot in enumerate([LIVE_SPOTS[0], href])))
    seen: dict = {}
    _stub_provider(monkeypatch, response, seen)
    result = asyncio.run(module.author_slide_svg("# 제목", {**_style(), **snapshot}, "content", 1, 3,
                                                 source_images=manifest, canonical_source_images=True,
                                                 writing_policy=WRITING_POLICY_ID, required_icon_use=requirement))
    texts = []
    for message in seen["messages"]:
        parts = [message.content] if isinstance(message.content, str) else message.content
        texts.extend(part if isinstance(part, str) else getattr(part, "text", "") for part in parts)
    return result, "\n".join(texts), requirement


def test_the_author_names_a_mistyped_picture_slot_only_for_a_v2_deck(monkeypatch):
    result, prompt, requirement = _author_pictures(monkeypatch, PICTURE_PIN, TYPO)
    error = result.receipt["validation_error"]
    assert error.startswith(policy.UNKNOWN_SLOT_CODE + ": ")
    detail = json.loads(error.partition(": ")[2])
    assert detail["unknown_hrefs"] == [TYPO] and detail["unplaced_offered_slots"] == [LIVE_SPOTS[1]]
    assert json.dumps(policy.PICTURE_PROMPT_RULE_V2, ensure_ascii=False) in prompt
    placed, _prompt, _requirement = _author_pictures(monkeypatch, PICTURE_PIN, LIVE_SPOTS[1])
    assert placed.receipt["validation_error"] is None
    assert placed.receipt["vector_icons_used"] == sorted(LIVE_SPOTS[:2])
    for snapshot in (PICTURE_PIN_V1, {}):
        unchanged, v1_prompt, _requirement = _author_pictures(monkeypatch, snapshot, TYPO)
        assert unchanged.receipt["validation_error"] == policy.UNKNOWN_SLOT_CODE
        manifest = dict.fromkeys(LIVE_SPOTS[:2], {})
        assert policy.icon_use_prompt(requirement, manifest) in v1_prompt
        assert "character for character" not in v1_prompt


def test_the_retry_after_an_unknown_slot_receives_the_named_slots(loop_harness, monkeypatch):  # noqa: F811
    """Wiring: ``render`` turns the v2 validation error into the retry's correction, unshortened."""
    h = loop_harness
    error = policy.unknown_slot_error(PICTURE_PIN, [TYPO], offered=dict.fromkeys(LIVE_SPOTS, {}),
                                      used=set(LIVE_SPOTS[:4]),
                                      requirement={"figure": "process", "slots": {},
                                                   "pictures": dict.fromkeys(LIVE_SPOTS, "")})
    responses = [SvgAuthorResult('<svg data-index="0"/>', "raw-1", {"attempt_ordinal": 1, "validation_error": error}),
                 SvgAuthorResult('<svg data-index="0"/>', "raw-2", {"attempt_ordinal": 2, "validation_error": None})]

    async def provider(*, index, before_dispatch, **kwargs):
        await before_dispatch()
        h.calls.append((index, deepcopy(h.saved[index]), kwargs))
        return responses.pop(0)

    monkeypatch.setattr("services.generation_core.authoring.author_slide_svg.author_slide_svg", provider)
    asyncio.run(h.run())
    assert [call[1]["attempts"][-1]["attempt_cause"]["code"] for call in h.calls] == [
        "initial", "static_quality:" + policy.UNKNOWN_SLOT_CODE]
    assert h.calls[1][2]["correction_hint"] == error
    assert json.loads(error.partition(": ")[2])["unplaced_offered_slots"] == [LIVE_SPOTS[4]]
    assert h.saved[0]["quality"]["passed"] is True
