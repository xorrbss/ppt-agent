"""SVG_IN_GENERATION_REVIEW=opt_in: a fresh deck is reviewed while it generates only on request.

With the knob at ``opt_in`` (the default since 2026-11-22) a fresh deck whose own
request does not set ``vision_qa`` seals plan v9; with ``always`` every quality-first
deck seals plan v8 as before. Plan v9 is v8 without the in-generation review. ``recover_deck`` then buys no
review, no review repair and no final selected review, publication records the
review as unavailable, and the owner's saved quality review reviews the deck
later under its generating job. Stored and resumed decks keep their frozen plan.
"""
from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from models.sql.presentation import PresentationModel
from services import svg_authoring_profile as profiles
from services import svg_export_operation as export_operation
from services import svg_quality_recovery_review as saved_review
from services.generation_core.drivers.svg import publish
from services.generation_core.drivers.svg import quality as deck_quality
from services.generation_core.drivers.svg import quality_recovery
from services.generation_core.drivers.svg.quality import REVIEW_FLAG_KEY, apply_quality_recovery_publication
from services.svg_partial_recovery import _recovery_review_allocation
from utils.get_env_concurrency import get_svg_in_generation_review_env
from utils.hashing import canonical_json_digest

from test_svg_page_error_class import _RecoveryHarness, _raising, _stage_error
from test_svg_page_quality_publication import PNG, _Session, _deck, _outline, _published, _request, _storage

V8 = "svg-quality-recovery-plan/v8"
V9 = "svg-quality-recovery-plan/v9"


@pytest.fixture
def opt_in(monkeypatch):
    monkeypatch.setenv("SVG_IN_GENERATION_REVIEW", "opt_in")


def _snapshot(plan):
    snapshot = dict(authoring_profile=dict(profiles.ART_DIRECTION_PROFILE_V9),
                    quality_recovery_policy=dict(profiles.QUALITY_RECOVERY_POLICY_V2),
                    quality_recovery_plan=plan)
    snapshot["digest"] = canonical_json_digest(snapshot, allow_nan=True)
    return snapshot


# --------------------------------------------------------------------------
# the knob and the sealed plan
# --------------------------------------------------------------------------


@pytest.mark.parametrize(("value", "expected"), [
    (None, "opt_in"), ("", "opt_in"), ("bogus", "opt_in"),
    ("always", "always"), ("ALWAYS", "always"),
    ("opt_in", "opt_in"), ("OPT-IN", "opt_in"),
])
def test_the_knob_defaults_to_opt_in(monkeypatch, value, expected):
    if value is None:
        monkeypatch.delenv("SVG_IN_GENERATION_REVIEW", raising=False)
    else:
        monkeypatch.setenv("SVG_IN_GENERATION_REVIEW", value)
    assert get_svg_in_generation_review_env() == expected


@pytest.mark.parametrize("vision_qa", [False, True])
def test_always_keeps_plan_v8_for_every_fresh_deck(monkeypatch, vision_qa):
    monkeypatch.setenv("SVG_IN_GENERATION_REVIEW", "always")
    plan = profiles.seal_new_quality_recovery_plan(SimpleNamespace(vision_qa=vision_qa), 4)
    assert plan == profiles._global_projection_plan(4) and plan["schema"] == V8


@pytest.mark.parametrize("vision_qa", [False, True])
def test_unset_knob_seals_by_the_requests_own_vision_qa(monkeypatch, vision_qa):
    monkeypatch.delenv("SVG_IN_GENERATION_REVIEW", raising=False)
    plan = profiles.seal_new_quality_recovery_plan(SimpleNamespace(vision_qa=vision_qa), 4)
    assert plan["schema"] == (V8 if vision_qa else V9)


@pytest.mark.parametrize("count", [1, 2, 8, 9, 12])
def test_opt_in_seals_v9_without_review_budget(opt_in, count):
    request = SimpleNamespace(vision_qa=False)
    plan = profiles.seal_new_quality_recovery_plan(request, count)
    v8 = profiles._global_projection_plan(count)

    assert plan["schema"] == V9 and plan["in_generation_review"] is False
    assert plan["review_round_limit"] == plan["review_call_limit"] == 0
    assert "final_selected_review_control" not in plan
    # Everything outside the review is v8's.
    unchanged = {key: value for key, value in v8.items()
                 if key not in {"schema", "review_round_limit", "review_call_limit",
                                "final_selected_review_control"}}
    assert {key: plan[key] for key in unchanged} == unchanged
    assert plan["page_attempt_limit"] == 3
    assert request._svg_quality_recovery_policy == profiles.QUALITY_RECOVERY_POLICY_V2
    assert profiles.read_quality_recovery_plan(_snapshot(plan)) == plan
    execution = profiles.read_quality_recovery_execution_plan(_snapshot(plan))
    assert execution["review_call_limit"] == execution["phase_group_limit"] == 0
    assert "final_selected_review" not in execution
    assert profiles.svg_quality_review_admission_budget(request, count) == 0
    assert profiles.in_generation_review_admitted(_snapshot(plan)) is False


def test_a_forged_v9_plan_is_refused():
    plan = profiles._post_generation_review_plan(4)
    for forged in ({**plan, "review_call_limit": 4}, {**plan, "in_generation_review": True},
                   {**plan, "review_round_limit": 2}):
        with pytest.raises(ValueError, match="svg_quality_recovery_plan_invalid"):
            profiles.read_quality_recovery_plan(_snapshot(forged))


def test_the_users_own_vision_qa_still_seals_v8_under_opt_in(opt_in):
    request = SimpleNamespace(vision_qa=True)
    plan = profiles.seal_new_quality_recovery_plan(request, 5)
    assert plan == profiles._global_projection_plan(5)
    assert profiles.svg_quality_review_admission_budget(request, 5) > 0
    assert profiles.in_generation_review_admitted(_snapshot(plan)) is True


def test_a_restyle_deck_seals_v9_under_opt_in(opt_in):
    # A source-content request cannot carry the user's vision_qa
    # (source_content_generation_option_conflict) ...
    restyle = SimpleNamespace(source_mode="source_content_restyle", vision_qa=False)
    assert profiles.seal_new_quality_recovery_plan(restyle, 6)["schema"] == V9
    # ... and the flag a source reflow forces internally is not the user's opt-in.
    forced = SimpleNamespace(source_mode=None, vision_qa=True, _source_content_authored_reflow=True)
    assert profiles.seal_new_quality_recovery_plan(forced, 6)["schema"] == V9


def test_a_raster_reconstruction_deck_is_untouched(opt_in):
    assert profiles.seal_new_quality_recovery_plan(
        SimpleNamespace(source_mode="raster_reconstruction", vision_qa=False), 3) is None


@pytest.mark.parametrize(("knob", "stored"), [
    ("opt_in", profiles._global_projection_plan(3)),
    ("always", profiles._post_generation_review_plan(3)),
    ("opt_in", profiles._objective_rewrite_plan(3)),
])
def test_an_admitted_deck_keeps_its_frozen_plan(monkeypatch, knob, stored):
    monkeypatch.setenv("SVG_IN_GENERATION_REVIEW", knob)
    request = SimpleNamespace(vision_qa=False, _svg_style_snapshot=_snapshot(stored))
    assert profiles.seal_new_quality_recovery_plan(request, 3) == stored
    assert profiles.svg_quality_review_admission_budget(request, 3) == (
        0 if stored["schema"] == V9 else profiles.svg_quality_review_admission_budget(
            SimpleNamespace(_svg_style_snapshot=_snapshot(profiles._global_projection_plan(3))), 3))


def test_a_resumed_v9_deck_admits_no_review(opt_in):
    snapshot = _snapshot(profiles._post_generation_review_plan(5))
    review_calls, format_control, final_control = _recovery_review_allocation(
        SimpleNamespace(vision_qa=False), snapshot, 5)
    assert (review_calls, format_control, final_control) == (0, None, None)


# --------------------------------------------------------------------------
# the single consumer point: no vqa call, no review repair
# --------------------------------------------------------------------------


def _v9_recovery(monkeypatch, tmp_path):
    attempt_loop = _raising(_stage_error(1, "svg_source_quality_failed"))
    harness = _RecoveryHarness(monkeypatch, tmp_path, attempt_loop)
    plan = profiles._post_generation_review_plan(3)
    harness.ctx.snapshot = _snapshot(plan)
    monkeypatch.setattr(quality_recovery, "read_quality_recovery_execution_plan",
                        profiles.read_quality_recovery_execution_plan)
    run_advisory = AsyncMock()
    outline = SimpleNamespace(slides=[SimpleNamespace(content=f"page {i}") for i in range(3)])
    pages, advisory = asyncio.run(quality_recovery.recover_deck(
        harness.ctx, SimpleNamespace(), None, outline, harness.job, harness.pages, harness.state,
        harness.hooks, run_advisory, attempt_loop, harness.quality))
    return harness, attempt_loop, run_advisory, pages, advisory


def test_a_v9_deck_buys_no_review_and_no_review_repair(monkeypatch, tmp_path):
    harness, attempt_loop, run_advisory, pages, advisory = _v9_recovery(monkeypatch, tmp_path)

    harness.quality.deck_advisory.assert_not_awaited()
    run_advisory.assert_not_awaited()
    attempt_loop.assert_not_awaited()
    assert pages is harness.pages
    assert all("quality_recovery" not in payload and "quality_recovery_execution" not in payload
               for payload, _ in pages)
    assert advisory["vision"] == {"skipped": quality_recovery.IN_GENERATION_REVIEW_NOT_REQUESTED}


@pytest.mark.parametrize("policy", [True, False])
def test_no_path_can_buy_an_in_generation_review_for_a_v9_deck(policy):
    """Neither the quality-first review nor the legacy contact-sheet advisory."""
    snapshot = _snapshot(profiles._post_generation_review_plan(2))
    if not policy:
        snapshot = {key: value for key, value in snapshot.items() if key != "quality_recovery_policy"}
    ctx = SimpleNamespace(snapshot=snapshot, runtime_profile=SimpleNamespace(vision_advisory=True))
    run_advisory = AsyncMock()
    pages = [({"svg_content": "<svg>a</svg>"}, PNG), ({"svg_content": "<svg>b</svg>"}, PNG)]
    with pytest.raises(ValueError, match="svg_in_generation_review_not_admitted"):
        asyncio.run(deck_quality.deck_advisory(ctx, pages, job=None, read_png=lambda _p: PNG,
                                               run_advisory=run_advisory))
    run_advisory.assert_not_awaited()


# --------------------------------------------------------------------------
# publication, export and the saved review
# --------------------------------------------------------------------------


def _v9_published(monkeypatch, tmp_path):
    harness, _, _, _, _ = _v9_recovery(monkeypatch, tmp_path)
    presentation_id = uuid.uuid4()
    fixture = _deck(monkeypatch, presentation_id=presentation_id, version=2)
    fixture.snapshot = _snapshot(profiles._post_generation_review_plan(3))
    advisory = asyncio.run(quality_recovery.recover_deck(
        SimpleNamespace(snapshot=fixture.snapshot, partial_recovery_manifest=None), SimpleNamespace(),
        presentation_id, _outline(3), fixture.job, fixture.pages, harness.state, harness.hooks,
        AsyncMock(), AsyncMock(), harness.quality))[1]
    _storage(monkeypatch)
    presentation = PresentationModel(id=presentation_id, owner_id=fixture.owner, content="deck", n_slides=3,
                                     mode="svg", revision=0)
    session = _Session(presentation)
    asyncio.run(publish._publish(_request(), presentation_id, _outline(3), "ko", session, fixture.job,
        fixture.snapshot, ["content"] * 3, fixture.pages, quality_summary=fixture.summary, advisory=advisory))
    _, slides = _published(session)
    presentation.revision = 1
    return fixture, advisory, presentation, slides


def test_publication_records_the_review_as_unavailable(monkeypatch, tmp_path):
    fixture, advisory, presentation, slides = _v9_published(monkeypatch, tmp_path)
    svg = presentation.theme["svg"]

    assert apply_quality_recovery_publication(fixture.snapshot, fixture.pages, advisory, job=fixture.job) == {
        "status": "unavailable", "reason": quality_recovery.IN_GENERATION_REVIEW_NOT_REQUESTED}
    assert svg["designReview"] == {"status": "unavailable",
                                   "reason": quality_recovery.IN_GENERATION_REVIEW_NOT_REQUESTED}
    assert "qualityRecoveryPublication" not in svg
    assert all(REVIEW_FLAG_KEY not in payload for payload, _ in fixture.pages)
    assert svg["qualityStatus"] == "passed" and svg["reviewPages"] == []
    # Interactive export admits the deck; release-v1 still needs a passed review.
    assert export_operation._quality_recovery_export_gate(presentation, slides) is None
    assert export_operation.svg_export_admission_snapshot(presentation, slides)
    with pytest.raises(ValueError, match="svg_quality_recovery_export_review_required"):
        export_operation._quality_recovery_export_gate(presentation, slides, require_passed=True)


def test_the_saved_review_can_review_a_v9_deck_under_its_generation(monkeypatch, tmp_path):
    fixture, _, presentation, slides = _v9_published(monkeypatch, tmp_path)
    monkeypatch.setattr(saved_review, "saved_review_runtime",
                        lambda: {"fixture": "runtime", "worker": {"checkpointReuseEligible": False}})
    job = SimpleNamespace(id=fixture.job.id)
    operation = SimpleNamespace(id=fixture.job.workspace_operation_id, result_revision=1)

    class Rows:
        async def execute(self, _statement):
            return SimpleNamespace(all=lambda: [(job, operation)])

    parent = asyncio.run(saved_review.generation_source_parent(Rows(), presentation))
    prepared = saved_review.prepare_saved_review(presentation, slides, [], [PNG] * len(slides),
        operation_id=uuid.uuid4(), owner_scope="scope", source_parent=parent)

    assert prepared["publication"] == parent
    assert prepared["changed"] == [0, 1, 2]
    assert prepared["context"]["binding"]["jobId"] == str(fixture.job.id)
