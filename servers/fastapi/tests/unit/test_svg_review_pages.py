"""reviewPages has one rule, shared by every writer of a published SVG deck."""

from services.generation_core.quality.page_outcome import review_page_indices
import pytest


def test_only_verified_and_passed_pages_leave_review():
    qualities = [
        {"verified": True, "passed": True, "classification": "passed"},
        {"verified": False, "passed": True},
        {"verified": True, "passed": False},
        {},
        "not-a-mapping",
    ]
    assert review_page_indices(qualities) == [1, 2, 3, 4]


def test_a_fully_classified_clean_deck_has_no_review_pages():
    assert review_page_indices([{"verified": True, "passed": True}] * 3) == []


def test_svg_quality_status_public_projection_keeps_closed_states_and_no_source():
    from services.workspace_operation_runner import sanitize_workspace_event_payload

    result = sanitize_workspace_event_payload({
        "kind": "quality.review", "mode": "analyze_only", "source_format": "svg",
        "qualityStatus": {
            "artifact": {"status": "available", "pageCount": 2, "source": "private-source"},
            "measured": {"status": "passed", "currentPages": [0, 1, True, -1]},
            "semanticCurrent": {"status": "partial", "currentPages": [0]},
            "designFindings": {"status": "flagged", "flaggedPages": [0]},
            "deliveryPages": {
                "missingBodyPlaceholders": {"pageCount": 1, "pageIndices": [0, True, -1], "source": "private"},
                "unverifiedPages": {"pageCount": True, "pageIndices": [1]},
                "raw": "private-answer",
            },
            "totalPages": 2, "reviewedPages": [0], "advisoryOnly": True,
            "raw_response": "private-answer", "pageDigests": ["private-digest"],
        },
    }, operation_kind="quality.review")
    assert result["source_format"] == "svg" and result["mode"] == "analyze_only"
    assert result["qualityStatus"]["measured"] == {"status": "passed", "currentPages": [0, 1]}
    assert result["qualityStatus"]["semanticCurrent"]["status"] == "partial"
    assert result["qualityStatus"]["deliveryPages"] == {
        "missingBodyPlaceholders": {"pageCount": 1, "pageIndices": [0]}}
    assert "private" not in str(result)
    assert sanitize_workspace_event_payload({"qualityStatus": {"artifact": {"status": []}}},
        operation_kind="quality.review") == {"qualityStatus": {}}


def _review_slide(text="original", png=b"saved-render"):
    from types import SimpleNamespace
    from services.svg_contract import source_digest
    from utils.hashing import sha256_hex

    svg = f'<svg xmlns="http://www.w3.org/2000/svg"><text>{text}</text></svg>'
    return SimpleNamespace(svg_content=svg, is_svg=lambda: True,
        content={"svgReceipt": {"png_sha256": sha256_hex(png), "quality": {
            "source_digest": source_digest(svg), "png_digest": "sha256:" + sha256_hex(png),
            "measurement_complete": True, "passed": True, "verified": True}}})


def test_partial_review_preserves_only_current_untouched_page_evidence():
    from services.svg_export_visual_review import (
        assemble_page_advisory, current_page_advisories, split_page_advisories, svg_quality_status,
    )

    slides = [_review_slide("a"), _review_slide("b"), _review_slide("c")]
    original = split_page_advisories({"model": "reviewer", "slides": []}, slides, [0, 1, 2])
    slides[1] = _review_slide("changed")
    untouched = current_page_advisories(slides, original)
    assert set(untouched) == {0, 2}
    assert assemble_page_advisory(slides, list(untouched.values())) is None
    status = svg_quality_status(slides, None, page_advisories=list(untouched.values()))
    assert status["semanticCurrent"]["status"] == "partial"
    assert status["reviewedPages"] == [0, 2]
    revised = split_page_advisories({"model": "reviewer", "slides": [{"index": 0, "issues": ["text_too_small"]}]}, slides, [1])
    complete = assemble_page_advisory(slides, [*untouched.values(), *revised])
    assert complete is not None
    assert complete["vision"]["slides"][0]["index"] == 1
    status = svg_quality_status(slides, complete)
    assert status["semanticCurrent"]["status"] == "current"
    assert status["measured"]["status"] == "passed"
    assert status["designFindings"]["flaggedPages"] == [1]


def test_saved_png_change_cannot_rebind_old_page_review_to_new_render():
    from services.svg_export_visual_review import (
        assemble_page_advisory, current_page_advisories, legacy_page_advisories, split_page_advisories, svg_visual_review,
    )

    slides = [_review_slide()]
    records = split_page_advisories({"slides": []}, slides, [0])
    full = assemble_page_advisory(slides, records)
    slides[0] = _review_slide(png=b"different-render")
    assert current_page_advisories(slides, records) == {}
    assert legacy_page_advisories(slides, full) == []
    assert svg_visual_review(slides=slides, advisory=full)["reasonCode"] == "svg_visual_advisory_stale"


def test_legacy_svg_only_review_cannot_prove_current_png_or_unreviewed_subset():
    from services.generation_core.quality.advisory_record import advisory_record
    from services.svg_export_visual_review import (
        assemble_page_advisory, legacy_page_advisories, slide_page_digests,
        split_page_advisories, svg_quality_status, svg_visual_review,
    )

    slides = [_review_slide("a"), _review_slide("b")]
    legacy = advisory_record({"model": "old-reviewer", "slides": []}, slide_page_digests(slides))
    slides[0] = _review_slide("a", png=b"new-render-same-svg")
    assert legacy_page_advisories(slides, legacy) == []
    review = svg_visual_review(slides=slides, advisory=legacy)
    assert review["status"] == "failed"
    assert review["reasonCode"] == "svg_visual_advisory_png_evidence_missing"
    status = svg_quality_status(slides, legacy)
    assert status["semanticCurrent"]["status"] != "current"
    assert status["reviewedPages"] == []
    subset = split_page_advisories({"model": "new-reviewer", "slides": []}, slides, [0])
    assert assemble_page_advisory(slides, subset) is None
    status = svg_quality_status(slides, legacy, page_advisories=subset)
    assert status["semanticCurrent"]["status"] == "partial"
    assert status["reviewedPages"] == [0]


def test_incomplete_matching_measurement_and_delivery_evidence_stay_unverified():
    from services.svg_export_visual_review import svg_quality_status

    slide = _review_slide()
    slide.content["svgReceipt"]["quality"]["measurement_complete"] = False
    status = svg_quality_status([slide], None)
    assert status["measured"]["status"] == "unmeasured"
    assert status["measured"]["currentPages"] == []
    assert status["deliveryPages"]["unverifiedPages"]["pageIndices"] == [0]

    slides = [_review_slide(str(index)) for index in range(11)]
    receipts = [item.content["svgReceipt"] for item in slides]
    for index, outcome in ((1, "verbatim_flag_only"), (2, "verbatim_flag_only"),
                           (3, "svg_fallback_page"), (4, "svg_failure_placeholder"),
                           (5, "unknown_outcome"), (6, "svg_source_fallback_page"),
                           (8, "svg_template_fallback_page"), (9, "svg_failure_placeholder")):
        receipts[index]["terminal"] = {"remakeOutcome": outcome}
        receipts[index]["quality"]["verified"] = False
    for index in (1, 2):
        receipts[index]["quality"].update(passed=False, failures=[{"kind": "text_overlap"}])
    receipts[1]["source_preservation"] = {
        "contract_version": "svg-source-preservation/v1",
        "svg_digest": receipts[1]["quality"]["source_digest"], "rendering_verified": True,
        "bindings": [{"kind": "text"}], "checks": dict.fromkeys(
            ("source_ids_exact", "text_exact", "table_structure_exact", "image_occurrences_exact"), True)}
    receipts[7]["quality"]["verified"] = False  # A review flag is not proof of source preservation.
    slides[8].svg_content += "changed"  # Stale fallback cannot establish today's body.
    receipts[9]["quality"]["measurement_complete"] = False
    receipts[10]["terminal"] = {}  # A missing outcome does not identify a content-preserving rescue.
    from services.workspace_quality_review_payload import sanitize_svg_quality_status
    delivery = sanitize_svg_quality_status(svg_quality_status(slides, None))["deliveryPages"]
    assert delivery == {
        "cleanPages": {"pageCount": 1, "pageIndices": [0]},
        "sourcePreservedWarnings": {"pageCount": 1, "pageIndices": [1]},
        "layoutWarnings": {"pageCount": 1, "pageIndices": [2]},
        "reviewWarnings": {"pageCount": 1, "pageIndices": [7]},
        "fullContentFallbacks": {"pageCount": 1, "pageIndices": [3]},
        "missingBodyPlaceholders": {"pageCount": 1, "pageIndices": [4]},
        "unverifiedPages": {"pageCount": 5, "pageIndices": [5, 6, 8, 9, 10]},
    }
    from services.svg_export_visual_review import page_measurement_current
    for field in ("quality", "receipt", "content"):
        for malformed in (["malformed"], "malformed", 1, True):
            malformed_slide = _review_slide()
            if field == "quality":
                malformed_slide.content["svgReceipt"]["quality"] = malformed
            elif field == "receipt":
                malformed_slide.content["svgReceipt"] = malformed
            else:
                malformed_slide.content = malformed
            assert page_measurement_current(malformed_slide) is False, (field, malformed)
            status = svg_quality_status([malformed_slide], None)
            assert status["measured"]["status"] == "unmeasured", (field, malformed)
            assert status["deliveryPages"]["unverifiedPages"] == {
                "pageCount": 1, "pageIndices": [0]}, (field, malformed)
            assert status["deliveryPages"]["cleanPages"]["pageCount"] == 0


def test_svg_review_request_rejects_repair_mode_and_boolean_indices():
    import pytest
    from pydantic import ValidationError
    from models.svg_quality_review import SvgQualityReviewRequest

    for payload in ({"mode": "analyze_and_fix"}, {"scope": "subset", "slide_indices": [True]},
                    {"scope": "current", "slide_indices": []}):
        with pytest.raises(ValidationError):
            SvgQualityReviewRequest.model_validate(payload)


def _review_execution(monkeypatch, *, is_svg=True):
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock
    import uuid
    from services import svg_quality_review_service as module

    slide = _review_slide()
    presentation = SimpleNamespace(id=uuid.uuid4(), owner_id=None, lifecycle_status="published", revision=7,
                                   is_svg=lambda: is_svg, theme={"svg": {"reviewPages": []}})
    # The header-revision authority lookup (design operations) finds nothing.
    no_rows = SimpleNamespace(all=lambda: [])
    session = SimpleNamespace(get=AsyncMock(return_value=presentation), scalar=AsyncMock(return_value=presentation),
                              scalars=AsyncMock(return_value=no_rows),
                              add=Mock(), commit=AsyncMock(), rollback=AsyncMock())
    # Compatibility task lookup is separate from the presentation lookup.
    async def get(model, key):
        return presentation if model is module.PresentationModel else None
    session.get = AsyncMock(side_effect=get)
    @asynccontextmanager
    async def factory():
        yield session
    claim = SimpleNamespace(operation_id=uuid.uuid4(), presentation_id=presentation.id, owner_id=None, owner_scope=None,
        expected_revision=7, attempt_token="current-attempt", fencing_token=3, attempt_number=1,
        request_payload={"context": {"scope": "all", "slide_indices": [], "mode": "analyze_only"}})
    context = SimpleNamespace(claim=claim, progress=AsyncMock(return_value=True), raise_if_cancelled=AsyncMock())
    monkeypatch.setattr(module, "_assert_fence", AsyncMock())
    monkeypatch.setattr(module, "_slides", AsyncMock(return_value=[slide]))
    monkeypatch.setattr(module, "_read_png", lambda receipt: b"saved-render")
    monkeypatch.setattr(module, "run_vision_advisory", AsyncMock(return_value={"slides": [], "model": "reviewer"}))
    monkeypatch.setattr(module, "publish_presentation_revision", AsyncMock(return_value=7))
    return module, factory, context, presentation, slide, session


def test_analyze_only_handler_rejects_authored_before_provider_call(monkeypatch):
    import asyncio
    import pytest
    from services.workspace_operation_handler_registry import NonRetryableWorkspaceOperationError
    from services.workspace_quality_operation_handler import WorkspaceQualityReviewOperationHandler

    module, factory, context, _, _, _ = _review_execution(monkeypatch, is_svg=False)
    handler = WorkspaceQualityReviewOperationHandler(session_factory=factory)
    with pytest.raises(NonRetryableWorkspaceOperationError, match="svg_quality_review_svg_required"):
        asyncio.run(handler.execute(context))
    module.run_vision_advisory.assert_not_awaited()


def test_svg_review_publishes_advice_under_cas_without_revision_or_drawing_change(monkeypatch):
    import asyncio

    module, factory, context, presentation, slide, session = _review_execution(monkeypatch)
    before = slide.svg_content, slide.content.copy(), presentation.revision
    result = asyncio.run(module.execute_svg_quality_review(context, factory))
    assert result.result_revision == 7
    assert (slide.svg_content, slide.content, presentation.revision) == before
    assert result.payload["mode"] == "analyze_only"
    assert result.payload["fixed_count"] == 0
    kwargs = module.publish_presentation_revision.await_args.kwargs
    assert kwargs["advance_revision"] is False
    assert kwargs["expected_revision"] == 7
    assert kwargs["operation_id"] == context.claim.operation_id
    assert kwargs["attempt_token"] == "current-attempt"
    module.run_vision_advisory.assert_awaited_once()
    session.commit.assert_awaited_once()


@pytest.mark.parametrize("target", ["source_svg", "final_pptx"])
def test_review_context_reaches_source_and_final_png_review(monkeypatch, target):
    import asyncio
    import uuid
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from services import svg_final_pptx_review as final_review
    from services.svg_templates import review_context

    module, factory, context, presentation, slide, session = _review_execution(monkeypatch)
    facts = {"schemaVersion": "svg-template-review-context/v1", "pages": [{"pageIndex": 0, "pageCount": 1}]}
    monkeypatch.setattr(review_context, "saved_template_review_context", AsyncMock(return_value=facts))
    context.claim.request_payload["context"]["target"] = target
    if target == "final_pptx":
        from models.sql.public_artifact import PublicArtifact
        from models.sql.workspace import WorkspaceOperation
        artifact_id, export_id = uuid.uuid4(), uuid.uuid4()
        context.claim.request_payload["context"]["artifact_id"] = str(artifact_id)
        public = SimpleNamespace(id=artifact_id, owner_id=presentation.owner_id, kind="presentation-pptx",
                                 tenant_id=None, sha256="a" * 64, to_ref=lambda: None)
        export = SimpleNamespace(id=export_id, state="succeeded", owner_id=presentation.owner_id,
                                 presentation_id=presentation.id, expected_revision=presentation.revision)
        old_get = session.get
        async def get(model, key):
            if model is PublicArtifact:
                return public
            if model is WorkspaceOperation:
                return export
            return await old_get(model, key)
        session.get = AsyncMock(side_effect=get)
        session.scalar = AsyncMock(return_value=SimpleNamespace(operation_id=export_id))
        monkeypatch.setattr("utils.owner_context.get_current_tenant_id", lambda: None)
        monkeypatch.setattr("services.svg_export_operation.require_current_header_revision_authority",
                            AsyncMock(return_value=None))
        monkeypatch.setattr("services.artifact_store.configured_public_artifact_service", lambda:
                            SimpleNamespace(read_ref_bytes=AsyncMock(return_value=b"pptx")))
        async def render(inputs, claim, **kwargs):
            assert inputs["templateReviewContext"] == facts
            return {**inputs, "pngs": [b"office-render"]}
        monkeypatch.setattr(final_review, "render_final_review_inputs", render)
    class ReviewCaptured(Exception):
        pass
    module.run_vision_advisory.side_effect = ReviewCaptured()
    with pytest.raises(ReviewCaptured):
        asyncio.run(module.execute_svg_quality_review(context, factory))
    call = module.run_vision_advisory.await_args
    assert call.kwargs["template_context"] == facts
    assert "design_context" not in call.kwargs
    assert call.args[0] == ([b"office-render"] if target == "final_pptx" else [b"saved-render"])
    assert call.kwargs.get("source_pngs") == ([b"saved-render"] if target == "final_pptx" else None)


def test_review_context_transport_retains_real_empty_band_findings(monkeypatch):
    import asyncio
    from services.generation_core.quality import vision_advisory as advisory
    from services.generation_core.quality.vision_advisory_prompt import build_advisory_messages
    from services.generation_core.quality.advisory_record import content_digest
    facts = {"schemaVersion": "svg-template-review-context/v1", "pages": [{"pageIndex": 3, "pageCount": 5}]}
    async def request(sheet, *, slide_count, required, pngs, template_context):
        assert template_context == facts and required and pngs == [b"png"]
        messages = build_advisory_messages(sheet, slide_count=slide_count, required=required,
                                          pngs=pngs, template_context=template_context)
        assert '"pageIndex":3' in messages[1].content[0].text
        return "reviewer", {"slides": [{"index": 1, "issues": ["empty_band"]}]}
    monkeypatch.setattr(advisory, "_request_advisory", request)
    result = asyncio.run(advisory.run_vision_advisory([b"png"], slide_count=1, required=True, template_context=facts))
    assert result["slides"] == [{"index": 0, "issues": ["empty_band"]}]
    assert result["templateContextDigest"] == content_digest(facts)
    assert result["promptVersion"] == "svg-required-visual-review/v1"


def test_svg_review_cas_fence_conflict_rolls_back_advice_and_reports_lease_loss(monkeypatch):
    import asyncio
    import pytest
    from services.presentation_publication_service import PresentationPublicationConflict
    from services.workspace_operation_handler_registry import WorkspaceOperationLeaseLost
    from services.svg_quality_review_service import _assert_fence as assert_fence
    from unittest.mock import AsyncMock

    module, factory, context, _, _, session = _review_execution(monkeypatch)
    module.publish_presentation_revision.side_effect = PresentationPublicationConflict("stale_operation_fence")
    with pytest.raises(WorkspaceOperationLeaseLost):
        asyncio.run(module.execute_svg_quality_review(context, factory))
    session.commit.assert_not_awaited()
    session.rollback.assert_awaited_once()
    context.claim.owner_scope = "fixture-owner"
    acquired = []
    statements = []
    async def admission(*_):
        acquired.append("admission")
    async def operation(statement):
        acquired.append("operation")
        statements.append(statement)
        return context.claim.operation_id
    monkeypatch.setattr(module, "_public_admission_for_operation", AsyncMock(side_effect=admission))
    session.scalar = AsyncMock(side_effect=operation)
    asyncio.run(assert_fence(session, context.claim, lock=True))
    assert acquired == ["admission", "operation"]
    assert statements[-1]._for_update_arg is not None
    predicate = str(statements[-1])
    assert all(name in predicate for name in ("owner_id", "owner_scope", "fencing_token",
        "attempt_token", "cancel_requested_at", "lease_expires_at", "expected_revision"))
    acquired.clear()
    asyncio.run(assert_fence(session, context.claim, lock=False))
    assert acquired == ["operation"] and statements[-1]._for_update_arg is None
    session.scalar = AsyncMock(return_value=None)
    with pytest.raises(WorkspaceOperationLeaseLost):
        asyncio.run(assert_fence(session, context.claim, lock=True))


def test_stale_measurement_and_missing_saved_png_stop_svg_review_before_provider(monkeypatch):
    import asyncio
    import pytest
    from services.workspace_operation_handler_registry import NonRetryableWorkspaceOperationError

    module, factory, context, _, slide, _ = _review_execution(monkeypatch)
    slide.content["svgReceipt"]["quality"]["source_digest"] = "sha256:stale"
    with pytest.raises(NonRetryableWorkspaceOperationError, match="measurement_stale"):
        asyncio.run(module.execute_svg_quality_review(context, factory))
    module.run_vision_advisory.assert_not_awaited()
    module, factory, context, _, slide, _ = _review_execution(monkeypatch)
    slide.content["svgReceipt"]["quality"]["measurement_complete"] = False
    with pytest.raises(NonRetryableWorkspaceOperationError, match="measurement_stale"):
        asyncio.run(module.execute_svg_quality_review(context, factory))
    module.run_vision_advisory.assert_not_awaited()
    module, factory, context, _, _, _ = _review_execution(monkeypatch)
    monkeypatch.setattr(module, "_read_png", lambda receipt: None)
    with pytest.raises(NonRetryableWorkspaceOperationError, match="render_unavailable"):
        asyncio.run(module.execute_svg_quality_review(context, factory))
    module.run_vision_advisory.assert_not_awaited()


def test_skipped_svg_advisory_never_publishes_task_or_theme_success(monkeypatch):
    import asyncio
    from copy import deepcopy
    import pytest
    from services.workspace_operation_handler_registry import NonRetryableWorkspaceOperationError

    module, factory, context, presentation, _, session = _review_execution(monkeypatch)
    before = deepcopy(presentation.theme)
    module.run_vision_advisory.return_value = {"skipped": "design_review_schema_or_coverage_invalid",
        "schemaRejectionReason": "axis_keys", "parsedPageCount": 1, "parsedPageIndexCoverage": True,
        "schemaRejectionFields": {"fieldNames": ["private-response-field"]}}
    with pytest.raises(NonRetryableWorkspaceOperationError, match="svg_quality_review_advisory_unavailable") as failure:
        asyncio.run(module.execute_svg_quality_review(context, factory))
    assert failure.value.detail["stage"] == "advisory:design_review_schema_or_coverage_invalid:axis_keys:terminal=unmeasured:indices=complete"
    assert failure.value.detail["current"] == failure.value.detail["total"] == 1
    assert "private-response-field" not in str(failure.value.detail)
    assert presentation.theme == before
    module.run_vision_advisory.assert_awaited_once()
    module.publish_presentation_revision.assert_not_awaited()
    session.add.assert_not_called()
    session.commit.assert_not_awaited()


def test_measurement_becoming_incomplete_during_review_blocks_publication(monkeypatch):
    import asyncio
    from copy import deepcopy
    import pytest
    from services.workspace_operation_handler_registry import NonRetryableWorkspaceOperationError

    module, factory, context, presentation, slide, session = _review_execution(monkeypatch)
    before = deepcopy(presentation.theme)
    async def incomplete_after_review(*args, **kwargs):
        slide.content["svgReceipt"]["quality"]["measurement_complete"] = False
        return {"model": "reviewer", "slides": []}
    module.run_vision_advisory.side_effect = incomplete_after_review
    with pytest.raises(NonRetryableWorkspaceOperationError, match="measurement_stale"):
        asyncio.run(module.execute_svg_quality_review(context, factory))
    assert presentation.theme == before
    module.run_vision_advisory.assert_awaited_once()
    module.publish_presentation_revision.assert_not_awaited()
    session.commit.assert_not_awaited()


def test_final_review_selection_rejects_client_evidence_and_partial_artifact_scope():
    import uuid
    import pytest
    from pydantic import ValidationError
    from models.svg_quality_review import SvgQualityReviewRequest
    artifact = uuid.uuid4()
    assert SvgQualityReviewRequest().target == "source_svg"
    assert SvgQualityReviewRequest(target="final_pptx", artifact_id=artifact).artifact_id == artifact
    for payload in ({"target": "final_pptx"},
                    {"target": "source_svg", "artifact_id": artifact},
                    {"target": "final_pptx", "artifact_id": artifact, "scope": "subset", "slide_indices": [0]},
                    {"target": "final_pptx", "artifact_id": artifact, "status": "passed"},
                    {"target": "final_pptx", "artifact_id": artifact, "evidence": {}}):
        with pytest.raises(ValidationError):
            SvgQualityReviewRequest.model_validate(payload)


def test_svg_review_admission_owns_one_call_and_zero_retry_without_source_change(monkeypatch):
    import asyncio
    import uuid
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    import services.svg_quality_review_service as review
    import services.public_operation_admission as admission
    owner = uuid.uuid4()
    slide = _review_slide()
    before = slide.svg_content, slide.content.copy()
    presentation = SimpleNamespace(id=uuid.uuid4(), owner_id=owner, theme={})
    operation = SimpleNamespace(id=uuid.uuid4(), owner_id=owner, owner_scope=str(owner), max_attempts=3,
        request_payload={"context": {"mode": "analyze_only", "scope": "all"}})
    row = SimpleNamespace(retry_request_limit=9)
    admitted = AsyncMock(return_value=row)
    monkeypatch.setattr(admission, "admit_public_operation_compatible_v2", admitted)
    monkeypatch.setattr(admission, "current_principal_context", lambda: SimpleNamespace(owner_id=owner))
    monkeypatch.setattr(review, "_slides", AsyncMock(return_value=[slide]))
    monkeypatch.setattr(review, "_read_png", lambda receipt: b"saved-render")
    session = SimpleNamespace(flush=AsyncMock())
    asyncio.run(review.admit_svg_quality_review_operation(session, operation=operation, presentation=presentation))
    plan = admitted.await_args.kwargs["request_plan"]
    assert plan.initial_request_limit == 1 and plan.retry_request_limit == 0
    assert row.retry_request_limit == 0 and operation.max_attempts == 1
    assert (slide.svg_content, slide.content) == before


@pytest.mark.parametrize("defect", ["faithful", "loss", "missing_evidence", "invalid_region", "duplicate_page", "missing_source"])
def test_paired_fidelity_keeps_source_issues_and_requires_loss_evidence(monkeypatch, defect):
    import asyncio
    from services.generation_core.quality import vision_advisory as advisory
    from services.generation_core.quality.vision_advisory_prompt import (
        build_advisory_messages, paired_fidelity_json_schema, PAIRED_FIDELITY_PROMPT_VERSION)
    source, office = [b"source-one", b"source-two"], [b"office-one", b"office-two"]
    page = dict(index=1, issues=[], sourceIssues=["empty_band"], differences=[])
    if defect in {"loss", "missing_evidence", "invalid_region"}:
        page["issues"] = ["empty_band"]
        page["differences"] = [dict(issue="empty_band", sourceRegion=[0, .2, .9, .3],
            officeRegion=[0, .2, .9, .3], sourceEvidence="The source has a table in this region.",
            officeEvidence="The Office region is blank; the source table is absent.")]
        if defect == "missing_evidence": page["differences"] = []
        if defect == "invalid_region": page["differences"][0]["officeRegion"] = [0, .8, 1, .4]
    second = dict(index=1 if defect == "duplicate_page" else 2, issues=[], sourceIssues=[], differences=[])
    async def request(sheet, *, slide_count, required, pngs, source_pngs):
        assert source_pngs == source and pngs == office and required
        messages = build_advisory_messages(sheet, slide_count=slide_count, required=required,
            pngs=pngs, source_pngs=source_pngs)
        assert [part.data for part in messages[1].content if hasattr(part, "data")] == [
            source[0], office[0], source[1], office[1]]
        assert "sourceIssues" in paired_fidelity_json_schema(slide_count=2)["properties"]["slides"]["items"]["required"]
        return "reviewer", {"slides": [page, second]}
    monkeypatch.setattr(advisory, "_request_advisory", request)
    result = asyncio.run(advisory.run_vision_advisory(office, slide_count=2, required=True,
        source_pngs=source if defect != "missing_source" else source[:1]))
    if defect not in {"faithful", "loss"}:
        assert "skipped" in result and "slides" not in result
    else:
        assert result["promptVersion"] == PAIRED_FIDELITY_PROMPT_VERSION
        assert result["slides"][0]["sourceIssues"] == ["empty_band"]
        assert result["slides"][0]["issues"] == (["empty_band"] if defect == "loss" else [])
        from utils.hashing import sha256_hex
        assert result["reviewedSourcePngDigests"] == list(map(sha256_hex, source))
        from services.workspace_operation_runner import sanitize_workspace_event_payload
        safe = sanitize_workspace_event_payload({"slide_results": [dict(slide_index=0,
            remaining_issues=result["slides"][0]["issues"],
            source_design_issues=[*result["slides"][0]["sourceIssues"], "private-prose"],
            differences=page["differences"])]}, operation_kind="quality.review")
        assert safe["slide_results"][0]["source_design_issues"] == ["empty_band"]
        assert "private-prose" not in str(safe) and "sourceEvidence" not in str(safe)
