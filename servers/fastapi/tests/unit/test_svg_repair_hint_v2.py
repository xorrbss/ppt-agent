"""SVG_REPAIR_HINT_V2: one hint naming every failing defect class, budgeted without cutting JSON."""

from __future__ import annotations

import json

import pytest

from services.generation_core.drivers.svg import repair_hint_v2 as v2
from services.generation_core.drivers.svg.render import (
    _common_header_body_repair_hint, template_region_hint,
)

REGION_QUALITY = {"failures": [
    {"kind": "svg_template_body_outside_allowed_region", "qid": f"svg-{n}", "past_edge_px": 10 + n}
    for n in range(6)]}


def _timeline(count):
    return v2.timeline_hint([{"task": f"t{n}", "overlap_px": n} for n in range(count)])


def test_two_defect_classes_are_both_listed_most_severe_first():
    region = template_region_hint(REGION_QUALITY, limit=None)
    # Passed in the wrong order on purpose: severity decides, not insertion.
    text = v2.compose_repair_hint([
        v2.Defect(v2.PRIORITY_READABILITY, "readability", v2.readability_hint(
            {"failures": [{"kind": "text_too_small", "qid": "svg-9"}]},
            {"purpose": "print", "width_emu": 1, "height_emu": 2, "minimum_font_pt": 9}, None)),
        v2.Defect(v2.PRIORITY_TEMPLATE_REGION, "template_region", region),
    ])
    body = json.loads(text)
    assert body["kind"] == "svg_repair_v2"
    assert [item["kind"] for item in body["defects"]] == [
        "svg_template_body_region_repair", "svg_readability_repair"]
    assert body["defects"][0]["failures"][0]["qid"] == "svg-0"
    assert body["defects"][1]["failures"][0]["qid"] == "svg-9"
    assert "omitted" not in body


def test_no_defect_gives_no_hint_and_plain_text_is_wrapped():
    assert v2.compose_repair_hint([v2.Defect(1, "x", None)]) is None
    body = json.loads(v2.compose_repair_hint([v2.Defect(1, "note", "plain words")]))
    assert body["defects"] == [{"kind": "note", "text": "plain words"}]


def test_budget_drops_low_priority_evidence_then_items_and_stays_valid_json():
    defects = [v2.Defect(v2.PRIORITY_TIMELINE, "timeline_caption", _timeline(40)),
               v2.Defect(v2.PRIORITY_TEXT_OVERLAP, "text_overlap", json.dumps(
                   {"kind": "text_overlap_witnesses", "witnesses": [{"a": "x" * 80}] * 30}))]
    text = v2.compose_repair_hint(defects, budget=1200)
    body = json.loads(text)
    assert len(text) <= 1200
    assert body["defects"][0]["kind"] == "timeline_caption_bar_ink_overlap"
    assert body["omitted"]["evidence_entries"] > 0
    # The most severe class keeps as much evidence as the budget leaves it.
    assert body["defects"][0]["witnesses"][0] == {"task": "t0", "overlap_px": 0}

    tight = json.loads(v2.compose_repair_hint(defects, budget=700))
    assert [item["kind"] for item in tight["defects"]] == ["timeline_caption_bar_ink_overlap"]
    assert tight["omitted"]["defects"] == 1


def test_most_severe_entry_is_never_dropped_even_over_budget():
    text = v2.compose_repair_hint([v2.Defect(1, "only", _timeline(3))], budget=10)
    assert json.loads(text)["defects"][0]["kind"] == "timeline_caption_bar_ink_overlap"


def test_output_is_deterministic_for_any_input_order():
    first = [v2.Defect(20, "b", _timeline(2)), v2.Defect(20, "a", json.dumps({"kind": "a"})),
             v2.Defect(10, "c", json.dumps({"kind": "c"}))]
    assert v2.compose_repair_hint(first) == v2.compose_repair_hint(list(reversed(first)))
    assert [item["kind"] for item in json.loads(v2.compose_repair_hint(first))["defects"]] == [
        "c", "a", "timeline_caption_bar_ink_overlap"]


def test_readability_hint_has_no_instruction_an_svg_author_cannot_follow():
    text = v2.readability_hint({"failures": []},
        {"purpose": "print", "width_emu": 1, "height_emu": 2, "minimum_font_pt": 9}, None)
    assert "physical_space_insufficient" not in text and "fail with" not in text


def test_off_path_helpers_keep_their_bytes():
    # Default limit still cuts at 3,000 characters exactly as before; limit=None keeps the JSON whole.
    big = {"failures": [{"kind": "svg_template_body_outside_allowed_region", "qid": f"svg-{n}", "pad": "x" * 900}
                        for n in range(4)]}
    cut = template_region_hint(big)
    assert len(cut) == 3000
    whole = template_region_hint(big, limit=None)
    assert whole.startswith(cut) and json.loads(whole)["failures"]
    contract = {"body_box": [0, 0, 10, 10]}
    quality = {"failures": [{"kind": "svg_common_header_body_intrusion", "qid": "svg-1", "pad": "y" * 4000}],
               "browser_metrics": {"elements": [{"qid": "svg-1", "tag": "text", "bbox": [0, 0, 1, 1]}]}}
    assert len(_common_header_body_repair_hint(quality, contract)) == 3000
    assert json.loads(_common_header_body_repair_hint(quality, contract, limit=None))["witnesses"][0]["qid"] == "svg-1"
    assert template_region_hint({"failures": []}) is None


@pytest.mark.parametrize("on", [False, True])
def test_fresh_admission_pins_repair_hint_only_when_on(monkeypatch, on):
    from models.generate_presentation_request import GeneratePresentationRequest
    from services.svg_generation_admission import pin_svg_style

    if on:
        monkeypatch.setenv("SVG_REPAIR_HINT_V2", "on")
    else:
        monkeypatch.delenv("SVG_REPAIR_HINT_V2", raising=False)
    snapshot = pin_svg_style(GeneratePresentationRequest(content="deck", strategy="svg"))
    assert v2.repair_hint_v2_policy(snapshot) is on
    assert (v2.SNAPSHOT_KEY in snapshot) is on
