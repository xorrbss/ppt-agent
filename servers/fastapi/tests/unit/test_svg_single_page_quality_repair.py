"""A one-page SVG deck reaches the same vision review and repair round as a larger deck.

``recover_deck`` repairs a reviewed page only when the sealed plan holds a second
review round to check the repair (``review_round_limit`` above one); with a
single round it marks every defect ``review_attempt_budget_exhausted``. A fresh
admission therefore seals a plan whose round limit does not depend on the page
count, while stored plans keep the single-round shape they were admitted with.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from services import svg_authoring_profile as profiles
from services.generation_core.drivers.svg import quality_recovery
from utils.hashing import canonical_json_digest

from test_svg_page_error_class import _RecoveryHarness, _raising, _stage_error

REAL_EXECUTION_PLAN = profiles.read_quality_recovery_execution_plan


def _snapshot(plan):
    snapshot = dict(authoring_profile=profiles.ART_DIRECTION_PROFILE_V8,
                    quality_recovery_policy=profiles.QUALITY_RECOVERY_POLICY_V2, quality_recovery_plan=plan)
    snapshot["digest"] = canonical_json_digest(snapshot, allow_nan=True)
    return snapshot


def _single_page_recovery(monkeypatch, tmp_path, plan):
    """The real recovery loop over one reviewed page that carries a design defect."""
    attempt_loop = _raising(_stage_error(0, "svg_source_quality_failed"))
    harness = _RecoveryHarness(monkeypatch, tmp_path, attempt_loop)
    # Read the sealed plan through the real reader instead of the 3-page fixture plan.
    monkeypatch.setattr(quality_recovery, "read_quality_recovery_execution_plan", REAL_EXECUTION_PLAN)
    harness.pages = harness.pages[:1]
    harness.ctx.snapshot = _snapshot(plan)
    harness.quality.quality_recovery_decisions = lambda *_args: {0: {
        "repair_scope": "design_rewrite", "issues": [], "target_axes": ["information_structure"]}}

    outline = SimpleNamespace(slides=[SimpleNamespace(content="page 0")])
    pages, advisory = asyncio.run(quality_recovery.recover_deck(
        harness.ctx, SimpleNamespace(), None, outline, harness.job, harness.pages, harness.state,
        harness.hooks, None, attempt_loop, harness.quality))
    return attempt_loop, pages


def test_a_fresh_one_page_deck_repairs_a_reviewed_defect(monkeypatch, tmp_path):
    monkeypatch.setenv("SVG_IN_GENERATION_REVIEW", "always")
    plan = profiles.seal_new_quality_recovery_plan(SimpleNamespace(), 1)
    attempt_loop, pages = _single_page_recovery(monkeypatch, tmp_path, plan)

    attempt_loop.assert_awaited_once()
    assert plan["review_round_limit"] == 2
    assert pages[0][0]["quality_recovery"]["status"] == "retained"
    assert pages[0][0]["quality_recovery"]["reason"] == "svg_source_quality_failed"


def test_a_fresh_plan_does_not_depend_on_the_page_count_for_its_review_rounds(monkeypatch):
    monkeypatch.setenv("SVG_IN_GENERATION_REVIEW", "always")
    limits = {count: profiles.seal_new_quality_recovery_plan(SimpleNamespace(), count)["review_round_limit"]
              for count in (1, 2, 5, 8, 9)}
    assert set(limits.values()) == {2}


def test_a_stored_one_page_plan_keeps_its_single_review_round(monkeypatch, tmp_path):
    stored = profiles._full_review_plan_v5(1)
    assert stored["schema"] == "svg-quality-recovery-plan/v5" and stored["review_round_limit"] == 1
    assert profiles.read_quality_recovery_plan(_snapshot(stored)) == stored
    attempt_loop, pages = _single_page_recovery(monkeypatch, tmp_path, stored)

    attempt_loop.assert_not_awaited()
    assert pages[0][0]["quality_recovery"] == {
        "status": "unresolved", "reason": "review_attempt_budget_exhausted"}


@pytest.mark.parametrize("count", [1, 2, 8, 9, 12])
def test_the_fresh_plan_validates_and_forged_round_limits_do_not(monkeypatch, count):
    monkeypatch.setenv("SVG_IN_GENERATION_REVIEW", "always")
    plan = profiles.seal_new_quality_recovery_plan(SimpleNamespace(), count)
    assert plan["schema"] == "svg-quality-recovery-plan/v8"
    assert profiles.read_quality_recovery_plan(_snapshot(plan)) == plan
    execution = profiles.read_quality_recovery_execution_plan(_snapshot(plan))
    assert execution["phase_group_limit"] * execution["review_round_limit"] == execution["review_call_limit"]
    with pytest.raises(ValueError, match="svg_quality_recovery_plan_invalid"):
        profiles.read_quality_recovery_plan(_snapshot({**plan, "review_round_limit": 1}))
