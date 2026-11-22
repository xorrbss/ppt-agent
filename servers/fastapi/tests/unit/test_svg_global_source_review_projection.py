"""A v8 plan sends the GLOBAL deck-flow review the review projection of each source page.

The GLOBAL request of a 35-page source deck carried about 706k characters of
user text, 523k of them source units in the ``source-relations/v3`` transport
(producer shape names and indices, per-paragraph wrappers, image hashes) and
another 100k of per-page render contracts, authoring guidance and digests.
``source-relations/v4`` sends each unit in the LOCAL review projection and drops
those repeated fields; every source text, relation, rendered text and local
verdict stays. Only a fresh admission seals v8, so a deck admitted under an
earlier plan keeps the v3 request byte for byte, and the review context, its
input digests and the recovery binding keep the raw units either way.
"""

import json
import logging
from copy import deepcopy
from types import SimpleNamespace

import pytest

from services import svg_authoring_profile as profiles
from services.generation_core.drivers.svg import quality as deck_quality
from services.generation_core.drivers.svg.visual_intent import _page_intent, enrich_visual_intent
from services.generation_core.quality import vision_advisory_prompt as prompt
from services.generation_core.quality.source_review_projection import (
    GLOBAL_SOURCE_PROJECTION_REVISION,
    GLOBAL_SOURCE_PROJECTION_RULES,
    LOCAL_SOURCE_PROJECTION_REVISION,
    global_visual_intent,
    project_source_unit,
)
from tests.unit.test_svg_local_source_review_projection import _content, _unit
from utils.hashing import canonical_json_digest

HEX = "c" * 64
V3 = "source-relations/v3"
SOURCE_TEXT = "04 · DevAX 를 써야 하는 이유\n개발이 쉽고 빠르다\n합계 17.50억원"


def _preservation(index):
    return {"contract_version": "svg-source-preservation/v1", "source_page_id": f"source-slide:{index}",
            "source_page_index": index, "page_count": 2, "manifest_digest": "sha256:" + HEX,
            "canvas": {"width": 1188, "height": 840}, "native_tables": [], "source_authoring_contract": {},
            "whole_page_native_groups": [], "source_native_charts": [], "rendering_verified": True,
            "source_chart_contract": {"sourceFacts": "pptx-native-chart-facts/v1",
                                      "supportedChartTypes": ["bar", "column"]},
            "font_policy": {"minimum_px": 13.4, "unit": "SVG units", "policy": "svg-physical-readability/v1"},
            "font_profile": "svg-template-noto-sans-kr/v1|sha256:" + HEX,
            "bindings": [
                {"source_id": "source-slide:4:text:3", "kind": "text", "element_id": "source-text-1",
                 "text": "04 · DevAX 를 써야 하는 이유", "start": 0, "end": 22},
                {"source_id": "source-slide:4:shape:9", "kind": "shape", "element_id": "source-fact-9",
                 "geometry_digest": "sha256:" + HEX},
                {"source_id": "source-slide:4:image:7", "kind": "image", "element_id": "source-image-7",
                 "slot_id": "slot-7", "asset_digest": HEX},
            ]}


def _local_review(index):
    axes = {axis: {"verdict": "passed", "severity": "none", "visibleEvidence": "Clear grouping.",
                   "repairScope": "none"} for axis in prompt.DESIGN_LOCAL_AXES}
    return {"index": index, "evaluated": True, "axes": axes, "issues": [], "designTargets": []}


def _global_context(wire=GLOBAL_SOURCE_PROJECTION_REVISION, count=2):
    pages = [dict(index=index, content=_content(), sourceNativeRequirements={}, referenceRoles=["content"],
                  authorExampleDigests=None, inputDigest="sha256:" + HEX, preservation=_preservation(index),
                  visualIntent=enrich_visual_intent(SOURCE_TEXT, "content", index),
                  renderedText=["04 · DevAX 를 써야 하는 이유", "개발이 쉽고 빠르다", "17.50억원"],
                  renderedSvgDigest=HEX, renderedPngDigest=HEX, localReview=_local_review(index),
                  localSourcePreservation={"verified": True, "manifestDigest": "sha256:" + HEX,
                                           "sourceDigest": "sha256:" + HEX})
             for index in range(count)]
    return dict(policy={"version": 2}, reviewScope="global", style={"style_id": "s"}, examples=[],
                exampleDigests=[], priorCandidates={}, pages=pages, roles=["content"] * count,
                composition={"groups": []}, mandatoryEvidence=[True] * count, deckComplete=True,
                representativeIndices=[], globalScopeRevision="rendered-source-deck-flow/v2",
                globalWireProjectionRevision=wire,
                localReviewSummary={"coverageComplete": True, "pageCount": count, "evaluatedPageCount": count})


def _messages(context):
    return prompt.build_advisory_messages(b"sheet", slide_count=len(context["pages"]), required=True,
                                          pngs=[b"png"] * len(context["pages"]), design_context=context)


def _sent(messages):
    return json.loads(messages[1].content[0].text)


def _snapshot(plan):
    snapshot = dict(authoring_profile=profiles.ART_DIRECTION_PROFILE_V8,
                    quality_recovery_policy=profiles.QUALITY_RECOVERY_POLICY_V2, quality_recovery_plan=plan)
    snapshot["digest"] = canonical_json_digest(snapshot, allow_nan=True)
    return snapshot


@pytest.mark.parametrize("count", [1, 5, 35])
def test_a_fresh_admission_seals_v8_and_v8_is_v7_plus_the_wire_projection(monkeypatch, count):
    monkeypatch.setenv("SVG_IN_GENERATION_REVIEW", "always")
    plan = profiles.seal_new_quality_recovery_plan(SimpleNamespace(), count)
    assert plan["schema"] == "svg-quality-recovery-plan/v8"
    assert plan["global_wire_projection"] == profiles.GLOBAL_WIRE_PROJECTION == GLOBAL_SOURCE_PROJECTION_REVISION
    assert {key: value for key, value in plan.items() if key not in {"schema", "global_wire_projection"}} == {
        key: value for key, value in profiles._objective_rewrite_plan(count).items() if key != "schema"}
    assert profiles.read_quality_recovery_plan(_snapshot(plan)) == plan
    v7 = profiles._objective_rewrite_plan(count)
    for forged in ({key: value for key, value in plan.items() if key != "global_wire_projection"},
                   {**plan, "global_wire_projection": V3},
                   {**v7, "global_wire_projection": GLOBAL_SOURCE_PROJECTION_REVISION}):
        with pytest.raises(ValueError, match="svg_quality_recovery_plan_invalid"):
            profiles.read_quality_recovery_plan(_snapshot(forged))


def test_only_a_v8_plan_pins_the_v4_wire_projection():
    assert deck_quality._global_wire_projection(_snapshot(profiles._global_projection_plan(12))) == \
        GLOBAL_SOURCE_PROJECTION_REVISION
    for plan in (profiles._objective_rewrite_plan(12), profiles._full_review_plan(12),
                 profiles._axis_review_plan(12)):
        assert deck_quality._global_wire_projection(_snapshot(plan)) == V3
    for snapshot in (None, {}, {"style_id": "s"}):
        assert deck_quality._global_wire_projection(snapshot) == V3


def test_a_v4_global_request_sends_the_review_projection_and_says_what_was_omitted():
    context = _global_context()
    before = deepcopy(context)
    messages = _messages(context)
    sent = _sent(messages)
    assert context == before  # The digest-bound context keeps its raw units.
    assert sent["sourceContentProjection"] == LOCAL_SOURCE_PROJECTION_REVISION
    assert GLOBAL_SOURCE_PROJECTION_RULES in messages[0].content
    for index, page in enumerate(sent["pages"]):
        source = before["pages"][index]
        assert page["content"] == project_source_unit(_content())
        assert page["renderedText"] == source["renderedText"]
        assert page["localReview"] == source["localReview"]
        assert page["localSourcePreservation"] == {"verified": True}
        assert "renderedSvgDigest" not in page and "renderedPngDigest" not in page
        preservation = page["preservation"]
        for omitted in ("canvas", "font_policy", "font_profile", "source_chart_contract", "bindings",
                        "manifest_digest"):
            assert omitted not in preservation
        assert preservation["localBindingVerification"] == {
            "verified": True, "counts": {"text": 1, "shape": 1, "image": 1}, "retainedUnknownBindingCount": 0}
        assert preservation["rendering_verified"] is True and preservation["native_tables"] == []
        intent = page["visualIntent"]
        assert intent["density"]["level"] == source["visualIntent"]["density"]["level"]
        assert intent["reading_flow"]["intent"] == source["visualIntent"]["reading_flow"]["intent"]
        assert "guidance" not in intent["density"] and "guidance" not in intent["reading_flow"]
        assert "semantics" not in intent["source_evidence"]
        assert intent["emphasis"] == source["visualIntent"]["emphasis"]
        assert intent["repetition"] == source["visualIntent"]["repetition"]
    # Every source text the v3 transport carried is still sent.
    v3_content = prompt._global_source_context(prompt_public(_global_context(V3)))["pages"][0]["content"]
    blob = json.dumps(sent["pages"][0]["content"], ensure_ascii=False)
    for text in _texts(v3_content):
        assert json.dumps(text, ensure_ascii=False)[1:-1] in blob
    v3_sent = _sent(_messages(_global_context(V3)))
    assert len(json.dumps(sent, ensure_ascii=False)) * 5 < len(json.dumps(v3_sent, ensure_ascii=False)) * 3


def prompt_public(context):
    """The request's recursive metadata filter, applied before the GLOBAL projection."""
    dropped = {"policy", "binding", "runtimeBinding", "snapshotDigest", "styleDigest", "exampleDigests",
               "authorExampleDigests", "inputDigest", "priorCandidates", "priorSheet", "examples",
               "blindVariantLabel", "version", "style_id", "id", "revision", "profile_version",
               "_globalPagePanelImages", "space_advance", "space_advance_fallback"}

    def public(value):
        if isinstance(value, dict):
            return {key: public(item) for key, item in value.items() if key not in dropped}
        if isinstance(value, list):
            return [public(item) for item in value]
        return value
    return public(context)


def _texts(value, key=None):
    if isinstance(value, dict):
        for name, item in value.items():
            yield from _texts(item, name)
    elif isinstance(value, list):
        for item in value:
            yield from _texts(item, key)
    elif isinstance(value, str) and key in {"text", "altText", "title"} and value:
        yield value


def test_a_v3_global_request_keeps_its_transport():
    messages = _messages(_global_context(V3))
    sent = _sent(messages)
    assert "sourceContentProjection" not in sent
    assert GLOBAL_SOURCE_PROJECTION_RULES not in messages[0].content
    page = sent["pages"][0]
    assert page["renderedSvgDigest"] == HEX
    assert page["localSourcePreservation"]["manifestDigest"] == "sha256:" + HEX
    assert page["content"]["blocks"][0]["payload"]["shapeName"] == "Rectangle 2"
    assert page["preservation"]["canvas"] == {"width": 1188, "height": 840}
    # v3 keeps a shape binding with a geometry digest as an unknown binding.
    assert page["preservation"]["bindings"] == [_preservation(0)["bindings"][1]]
    assert "guidance" in page["visualIntent"]["density"]


def test_v4_on_a_page_set_without_complete_local_evidence_is_the_v3_transport():
    for broken in ("summary", "renderedText"):
        v4, v3 = _global_context(), _global_context(V3)
        for context in (v4, v3):
            if broken == "summary":
                context.pop("localReviewSummary")
            else:
                context["pages"][0].pop("renderedText")
        sent_v4 = prompt._global_source_context(prompt_public(v4))
        sent_v3 = prompt._global_source_context(prompt_public(v3))
        assert "sourceContentProjection" not in sent_v4
        assert {**sent_v4, "globalWireProjectionRevision": V3} == sent_v3


def test_a_page_whose_content_is_not_a_source_unit_keeps_the_v3_unit_transport():
    unknown = _unit()
    unknown["blocks"][0]["kind"] = "future-kind"
    context = _global_context()
    context["pages"][1]["content"] = json.dumps(unknown, ensure_ascii=False)
    sent = prompt._global_source_context(prompt_public(context))
    assert sent["pages"][1]["content"] == json.dumps(unknown, ensure_ascii=False)
    assert sent["pages"][0]["content"] == project_source_unit(_content())


def test_only_the_producer_guidance_texts_are_dropped():
    contents = {"dense": "\n".join(f"line {index}" for index in range(20)), "sparse": "제목",
                "balanced": "\n".join(["제목", "본문" * 150, "근거", "결론"])}
    flows = {"comparison": "A vs B", "ordered_sequence": "process\n1. one\n2. two",
             "data_relationships": "| a | b |\n| 1 | 2 |", "message_and_evidence": "제목\n본문"}
    intents = [_page_intent(text, "content", 0) for text in [*contents.values(), *flows.values()]]
    assert {intent["density"]["level"] for intent in intents} == set(contents)
    assert {intent["reading_flow"]["intent"] for intent in intents} == set(flows)
    for intent in intents + [enrich_visual_intent(SOURCE_TEXT, "content", 0)]:
        projected = global_visual_intent(intent)
        assert "guidance" not in projected["density"] and "guidance" not in projected["reading_flow"]
        assert "semantics" not in projected.get("source_evidence", {})
    changed = enrich_visual_intent(SOURCE_TEXT, "content", 0)
    changed["density"]["guidance"] = "A changed instruction is evidence."
    changed["source_evidence"]["semantics"] = "Changed semantics."
    projected = global_visual_intent(changed)
    assert projected["density"]["guidance"] == "A changed instruction is evidence."
    assert projected["source_evidence"]["semantics"] == "Changed semantics."


def test_review_input_digests_keep_the_raw_units():
    context = _global_context()
    digest = deck_quality._group_review_input_digest(context, [b"png"] * 2, 0, 7, [0, 1])
    assert digest == deck_quality._group_review_input_digest(deepcopy(context), [b"png"] * 2, 0, 7, [0, 1])
    assert context["pages"][0]["content"] == _content()
    # The pinned revision is part of the request, so v3 and v4 requests never share a seal.
    assert digest != deck_quality._group_review_input_digest(_global_context(V3), [b"png"] * 2, 0, 7, [0, 1])


def test_the_size_log_reports_the_projected_global_pages(caplog):
    context = _global_context()
    messages = _messages(context)
    with caplog.at_level(logging.INFO, logger=prompt.LOGGER.name):
        prompt._log_review_request(messages, context)
    line = next(record.getMessage() for record in caplog.records if "review_request" in record.getMessage())
    projected = prompt._global_source_context(context)["pages"]
    assert f"'pages': {len(json.dumps(projected, ensure_ascii=False, separators=(',', ':')))}" in line
