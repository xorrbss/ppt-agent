"""A v7 quality plan rewrites a reviewed page only for an objective defect.

The first quality-first review fails pages on taste axes (density, hierarchy,
brand, deck flow) inconsistently between runs, and rewriting them bought a
repair and a second review without a visible improvement. A fresh admission
therefore seals ``svg-quality-recovery-plan/v7``: a taste-only failure stays in
the sealed gate as evidence and is recorded as advisory, never rewritten; an
objective defect is rewritten with exactly the repair order v6 gives it.
Stored v3-v6 plans keep rewriting every failed axis.
"""
from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

import pytest

from services import svg_authoring_profile as profiles
from services.generation_core.drivers.svg import quality, quality_recovery
from services.generation_core.drivers.svg.review_instrumentation import vision_review_receipt
from tests.unit.test_svg_axis_review import _fresh
from tests.unit.test_svg_page_error_class import _RecoveryHarness, _raising, _stage_error
from tests.unit.test_svg_review_read_retries import _provider, _run
from utils.hashing import canonical_json_digest

V7 = profiles._objective_rewrite_plan
V6 = profiles._full_review_plan


def _reviewed(monkeypatch, plan, *, axes, issues=()):
    """The real three-page full review whose page 0 carries ``axes`` and ``issues``."""
    harness = _fresh(monkeypatch, 3, plan)
    reviewed = _provider(harness)

    async def provider(renders, **kwargs):
        result = await reviewed(renders, **kwargs)
        page = result["designReview"]["pages"][0]
        for name, (severity, scope) in axes.items():
            page["axes"][name].update(verdict="failed", severity=severity, repairScope=scope,
                                      visibleEvidence=f"Visible {name} shortfall.")
        page["issues"] = list(issues)
        return result

    advisory = _run(harness, provider)
    return harness, advisory


def test_a_fresh_admission_seals_the_objective_rewrite_plan(monkeypatch):
    monkeypatch.setenv("SVG_IN_GENERATION_REVIEW", "always")
    # v8 is v7 plus the GLOBAL wire projection; the rewrite trigger is v7's.
    plan = {key: value for key, value in profiles.seal_new_quality_recovery_plan(SimpleNamespace(), 5).items()
            if key != "global_wire_projection"}
    plan["schema"] = "svg-quality-recovery-plan/v7"
    assert plan == V7(5)
    assert plan["rewrite_trigger"] == profiles.OBJECTIVE_REWRITE_TRIGGER
    # Budgets and review shape are v6's.
    assert {key: value for key, value in plan.items() if key not in {"schema", "rewrite_trigger"}} == {
        key: value for key, value in V6(5).items() if key != "schema"}
    snapshot = dict(authoring_profile=profiles.ART_DIRECTION_PROFILE_V8,
                    quality_recovery_policy=profiles.QUALITY_RECOVERY_POLICY_V2, quality_recovery_plan=plan)
    snapshot["digest"] = canonical_json_digest(snapshot, allow_nan=True)
    assert profiles.read_quality_recovery_plan(snapshot) == plan
    assert profiles.read_quality_recovery_execution_plan(snapshot)["rewrite_trigger"] == "objective-defect/v1"
    for forged in ({**plan, "rewrite_trigger": "none"}, {**V6(5), "rewrite_trigger": "objective-defect/v1"}):
        snapshot["quality_recovery_plan"] = forged
        snapshot["digest"] = canonical_json_digest(
            {key: value for key, value in snapshot.items() if key != "digest"}, allow_nan=True)
        with pytest.raises(ValueError, match="svg_quality_recovery_plan_invalid"):
            profiles.read_quality_recovery_plan(snapshot)


@pytest.mark.parametrize("axis", ["density_balance", "hierarchy_emphasis", "brand_expression",
                                  "repetition_deck_flow"])
@pytest.mark.parametrize("severity", ["major"])
def test_a_taste_only_failure_is_advisory_under_v7(monkeypatch, axis, severity):
    harness, advisory = _reviewed(monkeypatch, V7, axes={axis: (severity, "design_rewrite")},
                                  issues=["cramped", "unbalanced"])
    gate = advisory["vision"]["designGate"]
    # The sealed gate keeps the reviewer's verdict and evidence unchanged.
    assert gate["blockingPages"] == [0]
    assert gate["pages"][0]["axes"][axis]["verdict"] == "failed"
    assert gate["pages"][0]["axes"][axis]["visibleEvidence"] == f"Visible {axis} shortfall."
    assert quality.quality_recovery_decisions(harness.ctx, harness.pages, advisory) == {}
    assert quality.quality_recovery_advisory_pages(harness.ctx, harness.pages, advisory) == [
        dict(index=0, targetAxes=[axis], reason="taste_only_review")]


@pytest.mark.parametrize("axes,issues", [
    ({"density_balance": ("major", "design_rewrite")}, ["illegible"]),
    ({"hierarchy_emphasis": ("major", "local_repair")}, ["illegible", "cramped"]),
    ({"information_structure": ("major", "design_rewrite")}, ["broken_figure"]),
    ({"information_structure": ("major", "local_repair")}, []),
    ({"brand_expression": ("critical", "design_rewrite")}, []),
    ({"density_balance": ("major", "design_rewrite"), "information_structure": ("major", "local_repair")}, []),
])
def test_an_objective_defect_keeps_the_v6_repair_order(monkeypatch, axes, issues):
    v7, v7_advisory = _reviewed(monkeypatch, V7, axes=axes, issues=issues)
    decisions = quality.quality_recovery_decisions(v7.ctx, v7.pages, v7_advisory)
    assert set(decisions) == {0}
    assert sorted(decisions[0]["target_axes"]) == sorted(axes)
    assert quality.quality_recovery_advisory_pages(v7.ctx, v7.pages, v7_advisory) == []
    monkeypatch.undo()
    v6, v6_advisory = _reviewed(monkeypatch, V6, axes=axes, issues=issues)
    assert decisions == quality.quality_recovery_decisions(v6.ctx, v6.pages, v6_advisory)


@pytest.mark.parametrize("plan", [V6, profiles._axis_review_plan])
def test_a_stored_plan_keeps_rewriting_a_taste_only_failure(monkeypatch, plan):
    harness, advisory = _reviewed(monkeypatch, plan, axes={"density_balance": ("major", "design_rewrite")})
    decisions = quality.quality_recovery_decisions(harness.ctx, harness.pages, advisory)
    assert decisions[0]["target_axes"] == ["density_balance"]
    assert decisions[0]["repair_scope"] == "design_rewrite"
    assert quality.quality_recovery_advisory_pages(harness.ctx, harness.pages, advisory) == []


def _recovery(monkeypatch, tmp_path, plan, advisory_pages):
    attempt_loop = _raising(_stage_error(1, "svg_source_quality_failed"))
    harness = _RecoveryHarness(monkeypatch, tmp_path, attempt_loop)
    monkeypatch.setattr(quality_recovery, "read_quality_recovery_execution_plan",
                        profiles.read_quality_recovery_execution_plan)
    snapshot = dict(authoring_profile=profiles.ART_DIRECTION_PROFILE_V8,
                    quality_recovery_policy=profiles.QUALITY_RECOVERY_POLICY_V2, quality_recovery_plan=plan)
    snapshot["digest"] = canonical_json_digest(snapshot, allow_nan=True)
    harness.ctx.snapshot = snapshot
    # The sealed review reported no objective defect.
    harness.quality.quality_recovery_decisions = lambda *_args: {}
    monkeypatch.setattr(quality, "quality_recovery_advisory_pages", lambda *_args: deepcopy(advisory_pages))
    pages, advisory = harness.run()
    return harness, attempt_loop, pages, advisory


def test_a_taste_only_deck_buys_no_repair_and_no_second_review(monkeypatch, tmp_path):
    advisory_pages = [dict(index=1, targetAxes=["density_balance"], reason="taste_only_review")]
    harness, attempt_loop, pages, advisory = _recovery(monkeypatch, tmp_path, V7(3), advisory_pages)

    attempt_loop.assert_not_awaited()
    assert harness.quality.deck_advisory.await_count == 1
    assert advisory is harness.advisory
    execution = pages[0][0]["quality_recovery_execution"]
    assert execution["advisoryOnlyPages"] == advisory_pages
    assert len(execution["rounds"]) == 1
    assert all("quality_recovery" not in payload for payload, _ in pages)
    assert vision_review_receipt(pages, advisory)["advisoryOnlyPages"] == advisory_pages


def test_a_stored_plan_records_no_advisory_pages(monkeypatch, tmp_path):
    _, _, pages, advisory = _recovery(
        monkeypatch, tmp_path, V6(3), [dict(index=1, targetAxes=["density_balance"], reason="taste_only_review")])

    assert "advisoryOnlyPages" not in pages[0][0]["quality_recovery_execution"]
    assert "advisoryOnlyPages" not in vision_review_receipt(pages, advisory)


def test_receipt_shape_is_unchanged_without_advisory_pages():
    pages = [({"quality_recovery_execution": {"rounds": []}}, None)]
    assert "advisoryOnlyPages" not in vision_review_receipt(pages, None)
