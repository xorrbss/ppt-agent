"""A flagged SVG deck exports, is re-reviewed and is edited; integrity still refuses.

Decks are published by the real ``_publish`` over gates sealed by the real
``_seal_design_gate`` (fixtures shared with ``test_svg_page_quality_publication``);
export admission, the saved review, flag replacement, classification and the
deck status fields are the production functions. Only the reviewer's answer,
the database rows and the storage boundary are fixtures.
"""
from __future__ import annotations

import asyncio
import uuid
from copy import deepcopy
from types import SimpleNamespace

import pytest

from models.sql.presentation import PresentationModel
from services.generation_core.drivers.svg import publish
from services.generation_core.drivers.svg import quality as deck_quality
from services.generation_core.drivers.svg.quality import (
    REVIEW_FLAG_KEY, _candidate_local_valid, apply_quality_recovery_publication,
)
from services.generation_core.quality.advisory_record import content_digest, advisory_record
from services.generation_core.quality.flag_classification import (
    FAILURE_PLACEHOLDER_OUTCOME, REVIEW_REQUIRED, SOURCE_VISIBILITY_REASON,
)
from services.generation_core.quality.terminal_slide_flag_only import flagged_entry
from services.generation_core.quality.vision_advisory_prompt import DESIGN_REVIEW_PROMPT_VERSION
from services import svg_export_operation as export_operation
from services import svg_quality_recovery_review as saved_review
from services.public_export_errors import PublicExportOperationError
from services.svg_contract import source_digest
from services.svg_export_source_preservation import source_preservation_receipts, sealed_whole_page_manifest
from services.svg_export_visual_review import svg_visual_review
from services.svg_page_publication import (
    classify_svg_page_quality, set_svg_page, svg_deck_quality_fields,
)
from test_svg_page_quality_publication import (
    PNG, _FAILED_STRUCTURE, _Session, _axes, _deck, _measured, _outline, _published, _request, _source_page,
    _storage,
)
from test_svg_source_layout import manifest_for
from utils.hashing import sha256_hex


def _publish_deck(monkeypatch, **deck):
    """Publish a policy deck through ``_publish`` and return its rows at revision 1."""
    presentation_id = uuid.uuid4()
    fixture = _deck(monkeypatch, presentation_id=presentation_id, **deck)
    _storage(monkeypatch)
    presentation = PresentationModel(id=presentation_id, owner_id=fixture.owner, content="deck", n_slides=3,
                                     mode="svg", revision=0)
    session = _Session(presentation, SimpleNamespace(owner_id=fixture.owner, presentation_id=presentation_id,
                                                     owner_scope=fixture.owner))
    advisory = deck.pop("advisory", fixture.advisory) if "advisory" in deck else fixture.advisory
    asyncio.run(publish._publish(_request(), presentation_id, _outline(3), "ko", session, fixture.job,
        fixture.snapshot, ["content"] * 3, fixture.pages, quality_summary=fixture.summary, advisory=advisory))
    _, slides = _published(session)
    presentation.revision = 1  # what publish_presentation_revision records
    for slide in slides:
        slide.speaker_note = ""
    return fixture, presentation, slides


def _unreviewed_deck(monkeypatch):
    presentation_id = uuid.uuid4()
    fixture = _deck(monkeypatch, presentation_id=presentation_id)
    _storage(monkeypatch)
    presentation = PresentationModel(id=presentation_id, owner_id=fixture.owner, content="deck", n_slides=3,
                                     mode="svg", revision=0)
    session = _Session(presentation)
    asyncio.run(publish._publish(_request(), presentation_id, _outline(3), "ko", session, fixture.job,
        fixture.snapshot, ["content"] * 3, fixture.pages, quality_summary=fixture.summary, advisory=None))
    _, slides = _published(session)
    presentation.revision = 1
    return fixture, presentation, slides


# --------------------------------------------------------------------------
# 1. export admission: interactive exports a flagged deck, release-v1 refuses
# --------------------------------------------------------------------------


def test_a_flagged_deck_passes_interactive_export_admission_and_release_refuses(monkeypatch):
    _, presentation, slides = _publish_deck(monkeypatch, axes={1: _FAILED_STRUCTURE}, retained={1})
    assert slides[1].content["svgReceipt"]["quality"]["verified"] is False
    publication = export_operation._quality_recovery_export_gate(presentation, slides)
    assert publication == presentation.theme["svg"]["qualityRecoveryPublication"]
    assert isinstance(export_operation.svg_export_admission_snapshot(presentation, slides), str)
    with pytest.raises(ValueError, match="svg_export_published_source_required"):
        export_operation.svg_export_admission_snapshot(presentation, slides, require_passed=True)
    with pytest.raises(ValueError, match="svg_quality_recovery_export_review_required"):
        export_operation._quality_recovery_export_gate(presentation, slides, require_passed=True)
    # The receipt never reports a flagged deck as passed.
    review = svg_visual_review(slides=slides, advisory=presentation.theme["svg"]["advisory"])
    assert review["status"] == "failed"


def test_a_clean_deck_still_passes_the_release_gate(monkeypatch):
    _, presentation, slides = _publish_deck(monkeypatch)
    assert export_operation._quality_recovery_export_gate(presentation, slides, require_passed=True)
    assert export_operation.svg_export_admission_snapshot(presentation, slides, require_passed=True)


def test_a_deck_without_a_design_review_exports_interactively(monkeypatch):
    _, presentation, slides = _unreviewed_deck(monkeypatch)
    assert presentation.theme["svg"]["designReview"] == {"status": "unavailable"}
    assert export_operation._quality_recovery_export_gate(presentation, slides) is None
    assert export_operation.svg_export_admission_snapshot(presentation, slides)
    asyncio.run(export_operation.require_quality_recovery_export_parent(None, presentation, slides))
    with pytest.raises(ValueError, match="svg_quality_recovery_export_review_required"):
        export_operation._quality_recovery_export_gate(presentation, slides, require_passed=True)
    assert svg_visual_review(slides=slides, advisory=presentation.theme["svg"].get("advisory"))["status"] == "failed"


def test_a_publication_an_edit_superseded_is_history_not_a_refusal(monkeypatch):
    _, presentation, slides = _publish_deck(monkeypatch, axes={1: _FAILED_STRUCTURE})
    presentation.revision = 2
    assert export_operation._quality_recovery_export_gate(presentation, slides) is None
    with pytest.raises(ValueError, match="svg_quality_recovery_export_review_required"):
        export_operation._quality_recovery_export_gate(presentation, slides, require_passed=True)


@pytest.mark.parametrize(("case", "code"), [
    ("publication_digest", "svg_quality_recovery_export_review_required"),
    ("future_revision", "svg_quality_recovery_export_review_required"),
    ("parent_identity", "svg_quality_recovery_export_parent_invalid"),
    ("page_bytes", "svg_quality_recovery_export_review_required"),
    ("owner", "svg_quality_recovery_export_review_required"),
    ("snapshot", "svg_authoring_profile_snapshot_digest_mismatch"),
])
def test_integrity_still_refuses_an_interactive_export(monkeypatch, case, code):
    _, presentation, slides = _publish_deck(monkeypatch, axes={1: _FAILED_STRUCTURE})
    svg = presentation.theme["svg"]
    if case == "publication_digest":
        svg["qualityRecoveryPublication"]["sourceContentDigests"] = []
    elif case == "future_revision":
        presentation.revision = 0
    elif case == "parent_identity":
        svg["qualityRecoveryPublication"]["parentJobId"] = "not-a-uuid"
    elif case == "page_bytes":
        receipt = slides[0].content["svgReceipt"]
        slides[0].svg_content = "<svg>tampered</svg>"
        receipt["quality"]["source_digest"] = source_digest(slides[0].svg_content)
    elif case == "owner":
        monkeypatch.setattr("utils.owner_context.get_current_owner_id", lambda: uuid.uuid4())
    else:
        svg["styleSnapshot"] = {**svg["styleSnapshot"], "canvas": {"width": 1280, "height": 721}}
    with pytest.raises(ValueError, match=code):
        export_operation._quality_recovery_export_gate(presentation, slides)


def test_a_measurement_that_does_not_describe_the_bytes_refuses_every_policy(monkeypatch):
    _, presentation, slides = _unreviewed_deck(monkeypatch)
    slides[2].content["svgReceipt"]["quality"]["source_digest"] = source_digest("<svg>other</svg>")
    for require_passed in (False, True):
        with pytest.raises(ValueError, match="svg_export_published_source_required"):
            export_operation.svg_export_admission_snapshot(presentation, slides, require_passed=require_passed)


def test_a_superseded_v2_review_carries_no_producer_into_the_export_receipt(monkeypatch):
    _, presentation, slides = _publish_deck(monkeypatch)
    publication = dict(presentation.theme["svg"]["qualityRecoveryPublication"],
                       schema="svg-quality-recovery-publication/v2", reviewOperationId=str(uuid.uuid4()))
    publication.pop("digest")
    presentation.theme["svg"]["qualityRecoveryPublication"] = {**publication, "digest": content_digest(publication)}
    presentation.revision = 2

    class NoHeaderAuthority:
        async def scalars(self, _statement):
            return SimpleNamespace(all=lambda: [])

    context = asyncio.run(export_operation.svg_source_review_context(NoHeaderAuthority(), presentation, slides))
    assert context["producer"] is None


# --------------------------------------------------------------------------
# 2. source pages: a flagged quality outcome exports, a mismatch stays fatal
# --------------------------------------------------------------------------


def _source_deck(monkeypatch, *, case):
    manifest = manifest_for([("text", {"text": "원문 그대로 125%"})])
    if case == "placeholder":
        payload = dict(svg_content="<svg>placeholder</svg>", quality=_measured("<svg>placeholder</svg>"),
                       png_sha256=sha256_hex(PNG), attempts=[],
                       terminal=flagged_entry(index=0, reason="author:placeholder", attempted=False,
                                              outcome=FAILURE_PLACEHOLDER_OUTCOME))
    else:
        payload = _source_page(manifest, rendering_verified=case != "rendering_unverified",
                               passed=case != "residual")
    pages = [(payload, None)]
    summary = deck_quality.reclassify_pages(pages)
    owner, presentation_id = uuid.uuid4(), uuid.uuid4()
    monkeypatch.setattr("utils.owner_context.get_current_owner_id", lambda: owner)
    _storage(monkeypatch)
    session = _Session(PresentationModel(id=presentation_id, owner_id=owner, content="deck", n_slides=1,
                                         mode="svg", revision=0))
    request = _request(_source_content_svg_reflow=True, _source_content_manifest=manifest)
    asyncio.run(publish._publish(request, presentation_id, _outline(1), "ko", session, None, {}, ["content"],
                                 pages, quality_summary=summary))
    _, slides = _published(session)
    return manifest, session.presentation, slides


def _canvas(slides):
    receipt = slides[0].content["svgReceipt"].get("source_preservation") or {"canvas": {"width": 1280, "height": 720}}
    return SimpleNamespace(width_px=receipt["canvas"]["width"], height_px=receipt["canvas"]["height"])


@pytest.mark.parametrize("case", ["clean", "rendering_unverified", "residual", "placeholder"])
def test_flagged_source_pages_pass_export_and_mutation_admission(monkeypatch, case):
    from services.svg_document_mutations import _preserve_source_pages
    manifest, presentation, slides = _source_deck(monkeypatch, case=case)
    receipts = source_preservation_receipts(presentation, slides, _canvas(slides))
    assert (receipts[0] is None) is (case == "placeholder")
    assert _preserve_source_pages(presentation, slides, _canvas(slides), source_manifest=manifest) is True
    claim = SimpleNamespace(owner_id=presentation.owner_id, owner_scope="scope")
    if case == "placeholder":
        assert asyncio.run(sealed_whole_page_manifest(None, claim=claim, presentation=presentation,
                                                      slides=slides, receipts=receipts)) is None


def test_an_unverified_source_page_without_its_flag_stays_refused(monkeypatch):
    from services.svg_document_mutations import SourcePublicationBindingRejected, _preserve_source_pages
    manifest, presentation, slides = _source_deck(monkeypatch, case="rendering_unverified")
    receipt = slides[0].content["svgReceipt"]
    flag = receipt[REVIEW_FLAG_KEY]
    assert SOURCE_VISIBILITY_REASON in (flag.get("reasons") or [flag["reason"]])
    for key in (REVIEW_FLAG_KEY, "flag"):
        receipt.pop(key)
    with pytest.raises(PublicExportOperationError, match="svg_source_export_rendering_unverified"):
        source_preservation_receipts(presentation, slides, _canvas(slides))
    with pytest.raises(SourcePublicationBindingRejected):
        _preserve_source_pages(presentation, slides, _canvas(slides), source_manifest=manifest)


def test_a_source_receipt_that_does_not_bind_the_bytes_stays_refused(monkeypatch):
    from services.svg_document_mutations import SourcePublicationBindingRejected, _preserve_source_pages
    manifest, presentation, slides = _source_deck(monkeypatch, case="residual")
    slides[0].svg_content = slides[0].svg_content.replace("원문", "요약")
    with pytest.raises(PublicExportOperationError, match="svg_source_export_receipt_input_mismatch"):
        source_preservation_receipts(presentation, slides, _canvas(slides))
    with pytest.raises(SourcePublicationBindingRejected):
        _preserve_source_pages(presentation, slides, _canvas(slides), source_manifest=manifest)


def test_a_missing_receipt_on_a_page_that_is_not_a_placeholder_stays_refused(monkeypatch):
    _, presentation, slides = _source_deck(monkeypatch, case="placeholder")
    slides[0].content["svgReceipt"]["terminal"]["remakeOutcome"] = "verbatim_flag_only"
    with pytest.raises(PublicExportOperationError, match="svg_source_export_receipt_required"):
        source_preservation_receipts(presentation, slides, _canvas(slides))


# --------------------------------------------------------------------------
# 3. re-review: works on a flagged deck and replaces the design verdict
# --------------------------------------------------------------------------


def _prepare(monkeypatch, presentation, slides, **kwargs):
    monkeypatch.setattr("services.svg_authoring_profile.read_quality_recovery_plan",
                        lambda _snapshot: dict(slide_count=3, review_group_size=5))
    # The production runtime names its worker; the shared publish fixture's runtime does not.
    monkeypatch.setattr(saved_review, "saved_review_runtime",
                        lambda: {"fixture": "runtime", "worker": {"checkpointReuseEligible": False}})
    return saved_review.prepare_saved_review(presentation, slides, [], [PNG] * len(slides),
                                             operation_id=uuid.uuid4(), owner_scope="scope", **kwargs)


def _answer(prepared, axes=None):
    """The reviewer's parsed answer: a local and a global judgement of every page."""
    count = len(prepared["pages"])
    pages = [dict(index=index, evaluated=True, issues=[], axes=_axes((axes or {}).get(index)))
             for index in range(count)]
    return dict(slides=[], promptVersion=DESIGN_REVIEW_PROMPT_VERSION, model="fixture-model",
                reviewedPageIndices=list(range(count)), reviewedPngDigests=[sha256_hex(PNG)] * count,
                designReview=dict(localPages=deepcopy(pages), pages=pages, deckFlow={"evaluated": True}))


def test_a_saved_review_judges_a_flagged_page_on_its_measurement(monkeypatch):
    _, presentation, slides = _publish_deck(monkeypatch, axes={1: _FAILED_STRUCTURE})
    payload = {**slides[1].content["svgReceipt"], "svg_content": slides[1].svg_content}
    assert _candidate_local_valid(payload) is False  # the cycle: verified carries the old verdict
    prepared = _prepare(monkeypatch, presentation, slides)
    assert prepared["context"]["mandatoryEvidence"] == [True, True, True]


def test_a_measurement_that_no_longer_describes_the_page_refuses_the_review(monkeypatch):
    _, presentation, slides = _publish_deck(monkeypatch, axes={1: _FAILED_STRUCTURE})
    slides[0].content["svgReceipt"]["quality"]["png_digest"] = "sha256:" + "0" * 64
    with pytest.raises(ValueError, match="svg_quality_review_measurement_stale"):
        _prepare(monkeypatch, presentation, slides)


def test_template_frame_baseline_binds_actual_fenced_publisher_slides(monkeypatch):
    from utils.hashing import canonical_json_digest

    presentation_id = uuid.uuid4()
    fixture = _deck(monkeypatch, presentation_id=presentation_id)
    revision = _storage(monkeypatch)
    fixture.snapshot["svg_template"] = {"mode": "template-redesign"}
    fixture.snapshot["digest"] = canonical_json_digest({key: value for key, value in fixture.snapshot.items() if key != "digest"})
    fixture.job.svg_style_snapshot = fixture.snapshot
    fixture.job.authored_outline = {"slides": [{"chapter": None} for _ in fixture.pages]}
    frames = [SimpleNamespace(frame_id=f"frame-{index}", digest="sha256:" + str(index) * 64, role="body")
              for index in range(len(fixture.pages))]
    for index, (payload, _) in enumerate(fixture.pages):
        payload["svg_template_page"] = {"page_index": index, "page_count": len(fixture.pages),
            "frame_id": frames[index].frame_id, "frame_digest": frames[index].digest, "role": "body"}
    # Page preservation is covered by its own publication contract tests. Here the
    # real publisher and baseline builder bind the generated, not fixture, UUIDs.
    monkeypatch.setattr("services.svg_templates.generation.validate_template_publication", lambda *args: None)
    monkeypatch.setattr("services.svg_templates.generation.context_frame", lambda snapshot, context: frames[context["page_index"]])
    monkeypatch.setattr("utils.owner_context.get_current_tenant_id", lambda: "tenant")
    presentation = PresentationModel(id=presentation_id, owner_id=fixture.owner, content="deck", n_slides=3,
                                     mode="svg", revision=0)
    session = _Session(presentation)
    asyncio.run(publish._publish(_request(), presentation_id, _outline(3), "ko", session, fixture.job,
        fixture.snapshot, ["content"] * 3, fixture.pages, quality_summary=fixture.summary, advisory=None))
    _, slides = _published(session)
    baseline = revision.call_args.kwargs["result"]["templateFrameBaseline"]
    assert baseline["presentationId"] == str(presentation_id)
    assert baseline["operationId"] == str(fixture.job.workspace_operation_id)
    assert baseline["jobId"] == str(fixture.job.id)
    assert baseline["ownerId"] == str(fixture.owner) and baseline["tenantId"] == "tenant"
    assert baseline["sourceRevision"] == 1
    assert baseline["snapshotDigest"] == canonical_json_digest(fixture.snapshot)
    assert [entry["slideId"] for entry in baseline["slides"]] == [str(slide.id) for slide in slides]
    assert [entry["index"] for entry in baseline["slides"]] == list(range(len(slides)))
    assert [entry["frameId"] for entry in baseline["slides"]] == [frame.frame_id for frame in frames]
    assert all(entry["frameRole"] == "body" and entry["pageRole"] == "body" for entry in baseline["slides"])
    assert baseline["digest"] == canonical_json_digest({key: value for key, value in baseline.items() if key != "digest"})


@pytest.mark.parametrize("authority_kind,failure", [
    (kind, failure) for kind in ("workspace", "public") for failure in (
        None, "no_operations", "snapshot_tamper", "checkpoint_tamper", "tenant", "parent_owner",
        "pin", "pending", "revision", "preview", "rollback", "missing_checkpoint", "missing_admission")
] + [("workspace", failure) for failure in (
    "account_inactive", "account_generation", "account_malformed", "payload_revision", "execution_profile")]
  + [(kind, "structure_" + failure) for kind in ("workspace", "public") for failure in (
      "success", "missing", "tenant", "order", "snapshot", "document", "checkpoint", "gap", "body_tenant", "body_kind")]
  + [("workspace", "baseline_" + failure) for failure in ("success", "missing", "digest", "id", "coverage", "chapter", "frame", "tenant")])
def test_source_parent_replays_only_admitted_template_header_applications(monkeypatch, authority_kind, failure):
    from models.sql.workspace import WorkspaceOperation
    from models.sql.presentation_generation_job import PresentationGenerationJob
    from models.sql.presentation_version import PresentationVersionModel
    from models.sql.user import User
    from services.svg_templates import presentation_apply, selection_material
    from utils.hashing import canonical_json_digest

    owner, deck_id, parent_id, job_id = (uuid.uuid4() for _ in range(4))
    structural = isinstance(failure, str) and failure.startswith("structure_")
    baseline_case = isinstance(failure, str) and failure.startswith("baseline_")
    slide_ids = [str(uuid.uuid4()) for _ in range(3)]
    def sealed(value):
        return {**value, "digest": canonical_json_digest(value)}
    def snapshot(revision, sequence):
        mapping = {"1": "frame-" + str(sequence)}
        if structural or baseline_case:
            mapping = {str(index): f"frame-{revision}-{index}" for index in (1, 2, 3)}
            if structural and sequence >= 3:
                mapping["2"], mapping["3"] = mapping["3"], mapping["2"]
        selection = sealed({"template_pin": {
            "templateId": str(deck_id), "revision": revision, "digest": "sha256:" + str(revision) * 64},
            "frame_map": mapping})
        return sealed({"tokens": {"body_font": "Same font"}, "svg_template": selection})
    target_revisions = (1, 2, 1, 2)
    snapshots = [snapshot(revision, index) for index, revision in enumerate((1, *target_revisions))]
    original_generation = deepcopy(snapshots[0])
    if baseline_case:
        for value in snapshots:
            mapping = value["svg_template"]["frame_map"]
            mapping["1"], mapping["2"] = mapping["2"], mapping["1"]
            value["svg_template"]["digest"] = canonical_json_digest({
                key: item for key, item in value["svg_template"].items() if key != "digest"})
            value["digest"] = canonical_json_digest({key: item for key, item in value.items() if key != "digest"})
    deck = SimpleNamespace(id=deck_id, owner_id=owner, revision=13 if baseline_case else 12,
                           theme={"svg": {"styleSnapshot": deepcopy(snapshots[-1])}})
    parent = SimpleNamespace(id=parent_id, owner_id=owner, presentation_id=deck_id,
                             state="succeeded", kind="presentation.generate", result_revision=1)
    job = SimpleNamespace(id=job_id, state="published", presentation_id=deck_id,
        workspace_operation_id=parent_id, svg_style_snapshot=original_generation,
        authored_outline={"slides": [{"chapter": None} for _ in range(3)]},
        request_payload={"_internal_svg_style_snapshot": original_generation})
    admissions = {parent_id: SimpleNamespace(owner_id=owner, tenant_id="tenant")}
    operations, versions = [], {}
    # Actual lifecycle: apply v1 at r2, apply v2 at r3, rollback at r10,
    # reapply v2 at r11, followed by a body edit at r12.
    for index, revision in enumerate((3, 4, 11, 12) if baseline_case else (2, 3, 10, 11)):
        op_id, version_id = uuid.uuid4(), uuid.uuid4()
        action = "rollback" if index == 2 else "apply"
        request = {"expectedRevision": revision - 1, "templateRevision": target_revisions[index],
                   "previewDigest": "a" * 64, "idempotencyKey": "header-" + str(index)}
        if action == "rollback":
            request = {key: value for key, value in request.items() if key in {"expectedRevision", "idempotencyKey"}}
        operation = SimpleNamespace(id=op_id, owner_id=owner, presentation_id=deck_id, owner_scope="scope",
            kind="template.apply", state="succeeded", expected_revision=revision - 1,
            result_revision=revision, completed_at=True, cancel_requested_at=None, attempt_token=None,
            fencing_token=1, contract_version="public-operation/v2" if authority_kind == "public" else None,
            execution_profile_version=None, phase=None, deadline_at=None,
            request_payload={"principal_tenant_id": "tenant", "expected_revision": revision - 1,
                "account_deletion_generation": 0, "context": {"target": "template_header", "action": action,
                "request": request}}, result={"kind": "template.apply", "target": "template_header",
                "action": action, "restoreVersionId": str(version_id), "previewDigest": "a" * 64,
                "templatePin": snapshots[index + 1]["svg_template"]["template_pin"]})
        operations.append(operation)
        if authority_kind == "public":
            admissions[op_id] = SimpleNamespace(owner_id=owner, tenant_id="tenant", state="succeeded", fence=1)
        ids = ([slide_ids[1], slide_ids[0], slide_ids[2]] if baseline_case else
               slide_ids if not structural or index < 2 else [slide_ids[0], slide_ids[2], slide_ids[1]])
        before = deepcopy(snapshots[index])
        if structural and index == 2:
            mapping = before["svg_template"]["frame_map"]
            mapping["2"], mapping["3"] = mapping["3"], mapping["2"]
            before["svg_template"]["digest"] = canonical_json_digest({
                key: value for key, value in before["svg_template"].items() if key != "digest"})
            before = sealed({key: value for key, value in before.items() if key != "digest"})
        versions[version_id] = SimpleNamespace(presentation_id=deck_id, slides=[{
            "id": item, "index": position, "content": {"svgReceipt": {"svg_template_page": {"role": "body"}}}}
            for position, item in enumerate(ids)])
        versions[version_id].slides[0][presentation_apply.SNAPSHOT_KEY] = before

    structural_operations = []
    if structural:
        a, b, c = slide_ids
        added, duplicate = str(uuid.uuid4()), str(uuid.uuid4())
        cases = [({"action": "add", "after_slide_id": a}, {"slide_id": added}, [a, added, b, c]),
                 ({"action": "duplicate", "slide_id": b}, {"slide_id": duplicate}, [a, added, b, duplicate, c]),
                 ({"action": "reorder", "slide_ids": [a, added, c, duplicate, b]}, {}, [a, added, c, duplicate, b]),
                 ({"action": "delete", "slide_id": duplicate}, {"deleted_slide_id": duplicate}, [a, added, c, b]),
                 ({"action": "delete", "slide_id": added}, {"deleted_slide_id": added}, [a, c, b])]
        for index, (context, extra, order) in enumerate(cases):
            operation = deepcopy(operations[0])
            operation.id = uuid.uuid4()
            operation.kind = "presentation.slides.reorder"
            operation.expected_revision, operation.result_revision = index + 3, index + 4
            operation.request_payload.update(context=context, expected_revision=index + 3)
            operation.result = {"action": context["action"], "changed": True, "order": order, **extra}
            structural_operations.append(operation)
            if authority_kind == "public":
                admissions[operation.id] = SimpleNamespace(owner_id=owner, tenant_id="tenant", state="succeeded", fence=1)
        if failure == "structure_missing": structural_operations.clear()
        elif failure == "structure_tenant":
            if authority_kind == "public": admissions[structural_operations[0].id].tenant_id = "other"
            else: structural_operations[0].request_payload["principal_tenant_id"] = "other"
        elif failure == "structure_order": structural_operations[-1].result["order"] = [a, b, c]
        elif failure == "structure_document": structural_operations[0].presentation_id = uuid.uuid4()
        elif failure == "structure_snapshot":
            before = list(versions.values())[2].slides[0][presentation_apply.SNAPSHOT_KEY]
            before["tokens"]["body_font"] = "Other font"
            before["digest"] = canonical_json_digest({key: value for key, value in before.items() if key != "digest"})
        elif failure == "structure_checkpoint": list(versions.values())[2].slides.reverse()
    if baseline_case:
        operation = deepcopy(operations[0])
        operation.id, operation.kind = uuid.uuid4(), "presentation.slides.reorder"
        operation.expected_revision, operation.result_revision = 1, 2
        order = [slide_ids[1], slide_ids[0], slide_ids[2]]
        operation.request_payload.update(context={"action": "reorder", "slide_ids": order}, expected_revision=1)
        operation.result = {"action": "reorder", "changed": True, "order": order}
        structural_operations.append(operation)
    for revision in ((5, 6, 7, 8, 9, 10, 13) if baseline_case else (9, 12) if structural else (4, 5, 6, 7, 8, 9, 12)):
        operation = deepcopy(operations[0])
        operation.id, operation.kind = uuid.uuid4(), "presentation.edit"
        operation.expected_revision, operation.result_revision = revision - 1, revision
        operation.request_payload.update(context={}, expected_revision=revision - 1)
        operation.result = {"edited": True}
        structural_operations.append(operation)
        if authority_kind == "public":
            admissions[operation.id] = SimpleNamespace(owner_id=owner, tenant_id="tenant", state="succeeded", fence=1)
        if revision == 9:
            if failure == "structure_gap": structural_operations.remove(operation)
            elif failure == "structure_body_kind": operation.kind = "design.apply"
            elif failure == "structure_body_tenant":
                if authority_kind == "public": admissions[operation.id].tenant_id = "other"
                else: operation.request_payload["principal_tenant_id"] = "other"
    if failure == "no_operations": operations.clear()
    elif failure == "snapshot_tamper": deck.theme["svg"]["styleSnapshot"] = sealed({"tokens": {"body_font": "Other"}})
    elif failure == "checkpoint_tamper": next(iter(versions.values())).slides[0][presentation_apply.SNAPSHOT_KEY] = snapshots[1]
    elif failure == "tenant":
        if authority_kind == "public": admissions[operations[-1].id].tenant_id = "other"
        else: operations[-1].request_payload["principal_tenant_id"] = "other"
    elif failure == "parent_owner": parent.owner_id = uuid.uuid4()
    elif failure == "pin": operations[-1].result["templatePin"] = snapshots[0]["svg_template"]["template_pin"]
    elif failure == "pending": operations[-1].state = "running"
    elif failure == "revision": operations[-1].result_revision += 1
    elif failure == "preview": operations[-1].result["previewDigest"] = "b" * 64
    elif failure == "rollback":
        operations[0].request_payload["context"] = {"target": "template_header", "action": "rollback",
            "request": {"expectedRevision": 1, "idempotencyKey": "invalid-first-rollback"}}
        operations[0].result["action"] = "rollback"
    elif failure == "missing_checkpoint": versions.clear()
    elif failure == "missing_admission":
        admissions.pop(operations[-1].id, None)
        operations[-1].contract_version = "public-operation/v2"
    elif failure == "account_malformed": operations[-1].request_payload["account_deletion_generation"] = False
    elif failure == "payload_revision": operations[-1].request_payload["expected_revision"] += 1
    elif failure == "execution_profile": operations[-1].execution_profile_version = "public-generation-export/v2"

    account_reads = []
    class Session:
        async def get(self, model, key):
            if model is WorkspaceOperation: return parent if key == parent_id else None
            if model is PresentationGenerationJob: return job if key == job_id else None
            if model is PresentationVersionModel: return versions.get(key)
            raise AssertionError(model)
        async def scalar(self, query):
            if query.column_descriptions[0]["entity"] is User:
                account_reads.append(query)
                return None if failure == "account_inactive" else 1 if failure == "account_generation" else 0
            return next((admissions[value] for value in query.compile().params.values() if value in admissions), None)
        async def scalars(self, query):
            params = query.compile().params
            if "template.apply" in params.values(): return operations
            bounds = [value for key, value in params.items() if key.startswith("result_revision_")]
            return sorted([op for op in structural_operations if bounds[0] < op.result_revision <= bounds[1]],
                          key=lambda op: op.result_revision)

    async def ensure_material(*args): pass
    reconstructed = []
    async def resolve_target(_session, current, revision, template_id):
        index = len(reconstructed)
        assert current == snapshots[index] and revision == target_revisions[index]
        reconstructed.append(("apply", revision))
        return deepcopy(snapshots[index + 1])
    async def resolve_previous(_session, historical, historical_slides):
        assert len(reconstructed) == 2 and len(historical_slides) == 3
        history = historical.theme["svg"][presentation_apply.HISTORY_KEY]
        prior = versions[uuid.UUID(history["versionId"])].slides[0][presentation_apply.SNAPSHOT_KEY]
        assert prior == snapshots[1] and history["snapshotDigest"] == canonical_json_digest(prior)
        reconstructed.append(("rollback", 1))
        return deepcopy(snapshots[3])
    monkeypatch.setattr(selection_material, "ensure_snapshot_material", ensure_material)
    monkeypatch.setattr(presentation_apply, "target_snapshot", resolve_target)
    monkeypatch.setattr(presentation_apply, "previous_snapshot", resolve_previous)
    def page_frame(snapshot, index, count, **kwargs):
        return SimpleNamespace(frame_id=snapshot["svg_template"]["frame_map"].get(str(index + 1), "added-frame"),
                               digest="sha256:" + "f" * 64, role="body")
    monkeypatch.setattr("services.svg_templates.generation.page_frame", page_frame)
    monkeypatch.setattr("models.sql.workspace.get_workspace_owner_scope", lambda: "scope")
    monkeypatch.setattr("utils.owner_context.get_current_tenant_id", lambda: "tenant")
    if baseline_case:
        monkeypatch.setattr("services.svg_templates.generation.context_frame", lambda snapshot, context:
            page_frame(snapshot, context["page_index"], context["page_count"]))
        original_pages = [SimpleNamespace(id=item, index=index, content={"svgReceipt": {"svg_template_page": {
            "page_index": index, "page_count": 3, "role": "body",
            "frame_id": original_generation["svg_template"]["frame_map"][str(index + 1)],
            "frame_digest": "sha256:" + "f" * 64}}}) for index, item in enumerate(slide_ids)]
        original_generation["svg_template"]["mode"] = "template-redesign"
        # The fixture selection seal must reflect its explicit generation mode.
        original_generation["svg_template"]["digest"] = canonical_json_digest({
            key: item for key, item in original_generation["svg_template"].items() if key != "digest"})
        original_generation["digest"] = canonical_json_digest({
            key: item for key, item in original_generation.items() if key != "digest"})
        for value in snapshots:
            value["svg_template"]["mode"] = "template-redesign"
            value["svg_template"]["digest"] = canonical_json_digest({
                key: item for key, item in value["svg_template"].items() if key != "digest"})
            value["digest"] = canonical_json_digest({key: item for key, item in value.items() if key != "digest"})
        for index, version in enumerate(versions.values()):
            version.slides[0][presentation_apply.SNAPSHOT_KEY] = deepcopy(snapshots[index])
        deck.theme["svg"]["styleSnapshot"] = deepcopy(snapshots[-1])
        parent.result = {"templateFrameBaseline": publish.template_frame_baseline(job=job,
            snapshot=original_generation, slides=original_pages, owner_id=owner, tenant_id="tenant", source_revision=1)}
        baseline = parent.result["templateFrameBaseline"]
        if failure == "baseline_missing": parent.result.clear()
        elif failure == "baseline_digest": baseline["digest"] = "invalid"
        elif failure == "baseline_id": baseline["slides"][0]["slideId"] = str(uuid.uuid4())
        elif failure == "baseline_coverage": baseline["slides"].pop()
        elif failure == "baseline_chapter": baseline["slides"][0]["chapter"] = {"number": "1", "title": "invented"}
        elif failure == "baseline_frame": baseline["slides"][0]["frameId"] = "invented"
        elif failure == "baseline_tenant": baseline["tenantId"] = "other"
        if failure not in {"baseline_digest", "baseline_missing"}:
            baseline["digest"] = canonical_json_digest({key: item for key, item in baseline.items() if key != "digest"})
    publication = {"parentOperationId": str(parent_id), "parentJobId": str(job_id),
                   "sourceGenerationRevision": 1, "sourceRevision": deck.revision}
    call = export_operation.require_quality_recovery_source_parent(Session(), deck, publication)
    if failure and failure not in {"structure_success", "baseline_success"}:
        with pytest.raises(ValueError, match="svg_quality_recovery_export_parent_invalid"):
            asyncio.run(call)
    else:
        asyncio.run(call)
        assert reconstructed == [("apply", 1), ("apply", 2), ("rollback", 1), ("apply", 2)]
        assert len(account_reads) == (1 if authority_kind == "workspace" else 0)


def test_a_deck_without_a_publication_is_reviewed_under_its_generation(monkeypatch):
    fixture, presentation, slides = _unreviewed_deck(monkeypatch)
    with pytest.raises(ValueError, match="svg_quality_recovery_review_parent_invalid"):
        _prepare(monkeypatch, presentation, slides)
    job = SimpleNamespace(id=fixture.job.id)
    operation = SimpleNamespace(id=fixture.job.workspace_operation_id, result_revision=1)

    class Rows:
        def __init__(self, rows):
            self.rows = rows

        async def execute(self, _statement):
            return SimpleNamespace(all=lambda: self.rows)

    parent = asyncio.run(saved_review.generation_source_parent(Rows([(job, operation)]), presentation))
    assert parent["parentJobId"] == str(job.id) and parent["sourceGenerationRevision"] == 1
    with pytest.raises(ValueError, match="parent_invalid"):
        asyncio.run(saved_review.generation_source_parent(Rows([]), presentation))
    prepared = _prepare(monkeypatch, presentation, slides, source_parent=parent)
    assert prepared["publication"] == parent


@pytest.mark.parametrize(("axes", "expected_status", "expected_reason"), [
    (None, "passed", None),
    ({1: _FAILED_STRUCTURE}, REVIEW_REQUIRED, "design:information_structure"),
])
def test_a_completed_review_replaces_the_design_flag(monkeypatch, axes, expected_status, expected_reason):
    _, presentation, slides = _publish_deck(monkeypatch, axes={1: {"density_balance": ("failed", "major",
                                                                                        "local_repair")}})
    assert slides[1].content["svgReceipt"][REVIEW_FLAG_KEY]["reason"] == "design:density_balance"
    prepared = _prepare(monkeypatch, presentation, slides)
    review_id = uuid.uuid4()
    record, _ = saved_review.seal_saved_review(prepared, slides, _answer(prepared, axes),
                                               SimpleNamespace(expected_revision=1, operation_id=review_id))
    gate = record["vision"]["designGate"]
    changed, design_review = saved_review.apply_saved_review_flags(slides, gate)
    assert changed == [1]
    assert design_review["status"] == "reviewed" and design_review["gateDigest"] == gate["digest"]
    assert design_review["flaggedPages"] == ([] if expected_reason is None else [1])
    receipt = slides[1].content["svgReceipt"]
    if expected_reason is None:
        assert REVIEW_FLAG_KEY not in receipt and "flag" not in receipt
        assert receipt["quality"]["verified"] is True
    else:
        assert receipt[REVIEW_FLAG_KEY]["reason"] == expected_reason
        assert receipt["quality"]["classification"] == REVIEW_REQUIRED
    fields = svg_deck_quality_fields(slides, presentation.theme["svg"])
    assert fields["qualityStatus"] == expected_status
    assert [entry["slideId"] for entry in fields["flaggedSlides"]] == (
        [] if expected_reason is None else [str(slides[1].id)])
    # The page evidence the review sealed still describes the flagged pages.
    assert record["savedPageReviewEvidence"] == saved_review.seal_saved_page_evidence(
        slides, prepared["snapshot"], gate, runtime=prepared["runtime"])


@pytest.mark.parametrize("tamper", [None, "seal", "svg", "png", "record", "owner", "document"])
def test_source_summary_projects_only_current_sealed_blocking_axes(monkeypatch, tamper):
    from services.svg_export_visual_review import (
        split_page_advisories, svg_quality_status, source_review_findings,
    )
    from services.workspace_operation_runner import sanitize_workspace_event_payload
    _, presentation, slides = _publish_deck(monkeypatch)
    prepared = _prepare(monkeypatch, presentation, slides)
    record, _ = saved_review.seal_saved_review(prepared, slides, _answer(prepared, {1: _FAILED_STRUCTURE}),
        SimpleNamespace(expected_revision=1, operation_id=uuid.uuid4()))
    gate = record["vision"]["designGate"]
    saved_review.apply_saved_review_flags(slides, gate)
    assert gate["blockingPages"] == [1] and gate["pages"][1]["failedAxes"] == ["information_structure"]
    assert slides[1].content["svgReceipt"]["quality"]["passed"] is True
    assert slides[1].content["svgReceipt"]["quality"]["verified"] is False
    if tamper in {"owner", "document"}:
        gate["binding"]["ownerId" if tamper == "owner" else "presentationId"] = str(uuid.uuid4())
        gate["digest"] = content_digest({key: value for key, value in gate.items() if key != "digest"})
        record = {**record, **advisory_record(
            record["vision"], record["pageDigests"])}
    records = split_page_advisories(record["vision"], slides, range(len(slides)))
    record["pageAdvisories"] = records
    if tamper == "seal": gate["digest"] = "sha256:" + "0" * 64
    elif tamper == "svg": slides[1].svg_content += " "
    elif tamper == "png": slides[1].content["svgReceipt"]["png_sha256"] = "0" * 64
    elif tamper == "record": records[1]["digest"] = "sha256:" + "0" * 64
    status = svg_quality_status(slides, record, page_advisories=records)
    findings = source_review_findings(slides, record, page_advisories=records)
    projected = [entry["index"] for entry in findings if entry["issues"]]
    if tamper is None:
        assert status["semanticCurrent"]["status"] == "current"
        assert status["designFindings"] == {"status": "flagged", "flaggedPages": [1]}
        assert projected == [1]
        assert findings[1]["issues"] == ["design:information_structure"]
        safe = sanitize_workspace_event_payload({"slide_results": [dict(slide_index=1,
            remaining_issues=findings[1]["issues"])]}, operation_kind="quality.review")
        assert safe["slide_results"][0]["remaining_issues"]
    else:
        assert status["designFindings"] == {"status": "unavailable", "flaggedPages": []}
        assert projected == []


@pytest.mark.parametrize("partial", ["page", "flow"])
@pytest.mark.parametrize("failed", [True, False])
def test_source_summary_preserves_evaluated_failures_in_a_partial_gate(monkeypatch, partial, failed):
    from services.svg_authoring_profile import REVIEW_CONTRACT_VERSION
    from services.generation_core.quality.vision_advisory_prompt import DESIGN_REVIEW_PROMPT_VERSION
    from services.svg_export_visual_review import split_page_advisories, source_review_findings, svg_quality_status
    _, presentation, slides = _publish_deck(monkeypatch)
    prepared = _prepare(monkeypatch, presentation, slides)
    context = {**prepared["context"], "reviewContractVersion": REVIEW_CONTRACT_VERSION, "reviewScope": "full"}
    vision = _answer(prepared, {0: _FAILED_STRUCTURE} if failed else None)
    vision["promptVersion"] = DESIGN_REVIEW_PROMPT_VERSION
    page = vision["designReview"]["pages"][1]
    if partial == "page":
        page["evaluated"] = False
    else:
        page["axes"]["repetition_deck_flow"].update(verdict="unreviewed", severity="none", repairScope="none")
    gate = deck_quality._seal_design_gate(context, prepared["pages"], prepared["pngs"], vision)
    assert gate["pageCoverageComplete"] is False
    assert gate["pages"][0]["evaluated"] is True
    assert gate["blockingPages"] == ([0] if failed else [])
    assert (1 in gate["unreviewedPages"]) if partial == "page" else (1 in gate["flowUnreviewedPages"])
    vision["designGate"] = gate
    record = advisory_record(vision, gate["pageDigests"])
    record["pageAdvisories"] = split_page_advisories(vision, slides, range(len(slides)))
    findings = source_review_findings(slides, record)
    status = svg_quality_status(slides, record)
    if failed:
        assert findings[0]["issues"] == ["design:information_structure"]
        assert sum(len(entry["issues"]) for entry in findings) == 1
        assert status["designFindings"] == {"status": "flagged", "flaggedPages": [0]}
    else:
        assert all(entry["issues"] == [] for entry in findings)
        assert status["designFindings"] == {"status": "unavailable", "flaggedPages": []}


def test_source_summary_deduplicates_model_issues_without_changing_gate(monkeypatch):
    from services.svg_export_visual_review import split_page_advisories, source_review_findings
    from services.generation_core.quality.advisory_record import advisory_record
    _, presentation, slides = _publish_deck(monkeypatch)
    prepared = _prepare(monkeypatch, presentation, slides)
    record, _ = saved_review.seal_saved_review(prepared, slides, _answer(prepared, {1: _FAILED_STRUCTURE}),
        SimpleNamespace(expected_revision=1, operation_id=uuid.uuid4()))
    original_gate = deepcopy(record["vision"]["designGate"])
    record["vision"]["slides"] = [dict(index=1, issues=["illegible", "illegible", "design:information_structure"])]
    record = advisory_record(record["vision"], record["pageDigests"])
    record["pageAdvisories"] = split_page_advisories(record["vision"], slides, range(len(slides)))
    findings = source_review_findings(slides, record)
    assert findings[1]["issues"] == ["illegible", "design:information_structure"]
    assert record["vision"]["designGate"] == original_gate


def test_a_review_that_judged_no_page_keeps_every_page_verdict(monkeypatch):
    # A gate with every page unreviewed attributes nothing: no page gets
    # design:unreviewed, the deck reports the review unavailable once.
    _, presentation, slides = _publish_deck(monkeypatch, axes={1: _FAILED_STRUCTURE})
    before = [deepcopy(slide.content["svgReceipt"]) for slide in slides]
    prepared = _prepare(monkeypatch, presentation, slides)
    answer = _answer(prepared)
    answer["designReview"].pop("localPages")
    record, _ = saved_review.seal_saved_review(prepared, slides, answer,
                                               SimpleNamespace(expected_revision=1, operation_id=uuid.uuid4()))
    gate = record["vision"]["designGate"]
    assert gate["unreviewedPages"] == [0, 1, 2]
    changed, design_review = saved_review.apply_saved_review_flags(slides, gate)
    assert changed == [] and [slide.content["svgReceipt"] for slide in slides] == before
    assert design_review == {"status": "unavailable", "reason": "review_incomplete", "gateDigest": gate["digest"]}
    assert svg_deck_quality_fields(slides, presentation.theme["svg"])["reviewPages"] == [1]


def test_a_review_keeps_a_flag_reason_that_is_not_its_verdict(monkeypatch):
    _, presentation, slides = _publish_deck(monkeypatch, axes={1: _FAILED_STRUCTURE})
    receipt = slides[1].content["svgReceipt"]
    receipt[REVIEW_FLAG_KEY] = {**receipt[REVIEW_FLAG_KEY],
                                "reasons": ["design:information_structure", SOURCE_VISIBILITY_REASON]}
    prepared = _prepare(monkeypatch, presentation, slides)
    record, _ = saved_review.seal_saved_review(prepared, slides, _answer(prepared),
                                               SimpleNamespace(expected_revision=1, operation_id=uuid.uuid4()))
    saved_review.apply_saved_review_flags(slides, record["vision"]["designGate"])
    flag = slides[1].content["svgReceipt"][REVIEW_FLAG_KEY]
    assert flag["reasons"] == [SOURCE_VISIBILITY_REASON] and flag["reason"] == SOURCE_VISIBILITY_REASON
    assert svg_deck_quality_fields(slides, presentation.theme["svg"])["reviewPages"] == [1]


def test_a_later_review_verdict_does_not_revoke_a_header_revision(monkeypatch):
    _, _, slides = _publish_deck(monkeypatch, axes={1: _FAILED_STRUCTURE})
    assert export_operation._verified_apart_from_design_review(slides[1]) is True
    slides[1].content["svgReceipt"]["terminal"] = flagged_entry(
        index=1, reason="author:attempts_exhausted", attempted=False, outcome="svg_fallback_page")
    assert export_operation._verified_apart_from_design_review(slides[1]) is False


# --------------------------------------------------------------------------
# 4. edit lifecycle: changed bytes drop the design verdict
# --------------------------------------------------------------------------


def _design_receipt(svg):
    flag = flagged_entry(index=0, reason="design:information_structure", attempted=False, outcome="not_attempted")
    return {"source_digest": sha256_hex(svg.encode()), REVIEW_FLAG_KEY: flag,
            "flag": {**flag, "classification": REVIEW_REQUIRED}, "png_sha256": sha256_hex(PNG),
            "quality": {**_measured(svg), "verified": False, "classification": REVIEW_REQUIRED}}


def test_new_bytes_are_classified_without_the_old_design_verdict():
    old, new = "<svg>old</svg>", "<svg>new</svg>"
    receipt = _design_receipt(old)
    same = classify_svg_page_quality(svg_content=old, quality=_measured(old), index=0, png_path="p.png",
                                     receipt=receipt)
    assert same["classification"] == REVIEW_REQUIRED
    edited = classify_svg_page_quality(svg_content=new, quality=_measured(new), index=0, png_path="p.png",
                                       receipt=receipt)
    assert edited["classification"] == "passed" and edited["verified"] is True
    receipt[REVIEW_FLAG_KEY]["reasons"] = ["design:information_structure", SOURCE_VISIBILITY_REASON]
    kept = classify_svg_page_quality(svg_content=new, quality=_measured(new), index=0, png_path="p.png",
                                     receipt=receipt)
    assert kept["classification"] == REVIEW_REQUIRED


def test_publishing_new_bytes_drops_the_design_flag_from_the_receipt():
    old, new = "<svg>old</svg>", "<svg>new</svg>"
    quality = classify_svg_page_quality(svg_content=new, quality=_measured(new), index=0, png_path="p.png",
                                        receipt=_design_receipt(old))
    fields = {}
    set_svg_page(fields, svg_content=new, content={"svgReceipt": _design_receipt(old)}, quality=quality, png=PNG)
    receipt = fields["content"]["svgReceipt"]
    assert REVIEW_FLAG_KEY not in receipt and "flag" not in receipt
    unchanged = {}
    set_svg_page(unchanged, svg_content=old, content={"svgReceipt": _design_receipt(old)})
    assert unchanged["content"]["svgReceipt"][REVIEW_FLAG_KEY]["reason"] == "design:information_structure"


@pytest.mark.parametrize("policy", [False, True])
def test_a_remake_clears_the_design_flag_and_rebuilds_the_deck_status(monkeypatch, policy):
    import test_svg_page_remake as remake_tests
    from services import svg_page_remake as remake
    session, presentation, target, task, capture = remake_tests._harness(monkeypatch)
    old = target.svg_content
    flag = flagged_entry(index=0, reason="design:information_structure", attempted=False, outcome="not_attempted")
    target.content["svgReceipt"].update({REVIEW_FLAG_KEY: flag, "flag": {**flag, "classification": REVIEW_REQUIRED},
                                         "source_digest": sha256_hex(old.encode())})
    task.data["source_digest"] = remake_tests.authored_page_source_digest(target)
    if policy:
        presentation.theme["svg"]["styleSnapshot"] = _deck(monkeypatch).snapshot
    result = asyncio.run(remake.publish_svg_candidate(session, presentation, [target], 0, task, snapshot=False))
    params = session.execute.await_args.args[0].compile(dialect=remake_tests.sqlite.dialect()).params
    receipt = params["content"]["svgReceipt"]
    svg = presentation.theme["svg"]
    if policy:
        # The deck review cannot certify the new page: unreviewed, still flagged.
        assert receipt[REVIEW_FLAG_KEY]["reason"] == "design:unreviewed"
        assert result["quality_status"] == svg["qualityStatus"] == REVIEW_REQUIRED
        assert [entry["reason"] for entry in svg["flaggedSlides"]] == ["design:unreviewed"]
    else:
        assert REVIEW_FLAG_KEY not in receipt and "flag" not in receipt
        assert result["quality_status"] == svg["qualityStatus"] == "passed"
        assert svg["reviewPages"] == [] and svg["flaggedSlides"] == []


# --------------------------------------------------------------------------
# 5. readability: a flagged page publishes, an unbound measurement does not
# --------------------------------------------------------------------------


def _readability_page(*, classification, policy_digest=None):
    from services.authored_canvas import presentation_canvas_metadata
    from services.document_canvas_generation import svg_readability_policy
    policy = svg_readability_policy(presentation_canvas_metadata({"svg": {}}))
    svg = "<svg>small text</svg>"
    quality = {**_measured(svg), "passed": False, "failures": [{"kind": "small_body_text"}],
               "verified": classification == "passed", "classification": classification,
               "physical_readability": {"policy": policy, "policy_digest": policy_digest or policy["digest"],
                                        "measurement_complete": True, "passed": False, "minimum_font_pt": 4}}
    return svg, {"svgReceipt": {"readability_policy": policy, "quality": quality,
                                "source_digest": sha256_hex(svg.encode())}}


def test_a_flagged_readability_failure_publishes():
    svg, content = _readability_page(classification=REVIEW_REQUIRED)
    fields = {}
    set_svg_page(fields, svg_content=svg, content=content)
    assert fields["svg_content"] == svg


@pytest.mark.parametrize(("classification", "digest"), [
    ("passed", None),  # a failure classification did not flag is not a page flag
    (REVIEW_REQUIRED, "sha256:" + "0" * 64),  # measured under another policy
])
def test_an_unflagged_or_unbound_readability_measurement_is_refused(classification, digest):
    svg, content = _readability_page(classification=classification, policy_digest=digest)
    with pytest.raises(ValueError, match="svg_readability_publication_failed"):
        set_svg_page({}, svg_content=svg, content=content)


# --------------------------------------------------------------------------
# 6. a staged deck's stage-review flag survives publication's verdict
# --------------------------------------------------------------------------


def test_publication_merges_its_verdict_onto_a_stage_review_flag(monkeypatch):
    fixture = _deck(monkeypatch, axes={1: _FAILED_STRUCTURE})
    stage = flagged_entry(index=1, reason="design:overlap", attempted=False, outcome="not_attempted")
    fixture.pages[1][0][REVIEW_FLAG_KEY] = deepcopy(stage)
    fixture.pages[2][0][REVIEW_FLAG_KEY] = {**deepcopy(stage), "index": 2}
    apply_quality_recovery_publication(fixture.snapshot, fixture.pages, fixture.advisory, job=fixture.job)
    merged = fixture.pages[1][0][REVIEW_FLAG_KEY]
    assert merged["reason"] == "design:information_structure"
    assert merged["reasons"] == ["design:information_structure", "design:overlap"]
    assert fixture.pages[2][0][REVIEW_FLAG_KEY]["reason"] == "design:overlap"
