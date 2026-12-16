"""Exercise the framed registration wire contract used by design extraction."""
from copy import deepcopy
import json
from uuid import UUID

import pytest
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.util import Inches, Pt

from services.svg_templates.frame import extract_template_package
from services.svg_templates.frame_fonts import artifact_digest
from services.svg_templates.frame_review import frame_region_review_digest, review_image_pair_digest
from services.svg_templates.skill_extraction.evidence import build_design_evidence
from services.svg_trusted_fonts import DEFAULT_FONT_FAMILY, FONT_FAMILY
from services import svg_uploaded_design_reference
from utils.hashing import canonical_json_digest

_PRIVATE = "PRIVATE_CUSTOMER_MARKER"
_INVALID = "^svg_template_design_evidence_invalid$"


def _seal(record, digest=artifact_digest):
    record["digest"] = digest({key: value for key, value in record.items() if key != "digest"})


def _bind_review_pair(review, entry, frame):
    entry["region_review_digest"] = frame_region_review_digest(
        frame, source_image_digest=entry["source_image_digest"], frame_image_digest=entry["frame_image_digest"]
    )
    entry["review"]["reviewed_image_pair_digest"] = review_image_pair_digest(review, entry)


@pytest.fixture
def registration(tmp_path, monkeypatch):
    return _registration(tmp_path, monkeypatch)


def _registration(tmp_path, monkeypatch, *, extraction_pages=None):
    deck = Presentation()
    for _ in range(3):
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        band = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, deck.slide_width, Inches(0.35))
        band.fill.solid()
        band.fill.fore_color.rgb = RGBColor(29, 55, 77)
        band.line.fill.background()
        run = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(2)) \
            .text_frame.paragraphs[0].add_run()
        run.text, run.font.size, run.font.name = _PRIVATE, Pt(28), FONT_FAMILY
    path = tmp_path / (_PRIVATE + ".pptx")
    deck.save(path)
    package = extract_template_package(path, source_pages=[1, 3], extraction_pages=extraction_pages)
    monkeypatch.setattr(svg_uploaded_design_reference, "_pptx_examples", lambda *_: ([], "signals-only", []))
    profile = svg_uploaded_design_reference.project_uploaded_design_reference(
        path, expected_sha256=package.source_digest,
        media_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
        snapshot_id=UUID(int=1), snapshot_content_sha256="c" * 64,
        width=package.source_canvas.width_px, height=package.source_canvas.height_px,
    )
    # Unrelated registration metadata must stay out of the projection.
    profile["references"] = {"content": [{"data_url": "data:image/png;base64,AAAA", "label": _PRIVATE}]}
    profile["design_instructions"] = {"text": _PRIVATE}
    _seal(profile, canonical_json_digest)
    return package, profile


def _review(package):
    environment = artifact_digest("local-test-renderer")
    review = {"schema_version": "svg-template-review/v1", "source_digest": package.source_digest,
              "package_digest": package.digest, "renderer": {"kind": "libreoffice", "version": "test",
              "environment_digest": environment, "font_manifest_digest": package.font_manifest.digest}, "frames": []}
    for index, frame in enumerate(reversed(package.frames), 1):
        source_digest = artifact_digest({"page": frame.source_page})
        frame_digest = artifact_digest({"frame": frame.frame_id})
        entry = {"frame_id": frame.frame_id, "frame_digest": frame.digest,
                 "font_manifest_digest": frame.font_manifest.digest, "source_environment_digest": environment,
                 "source_image_digest": source_digest, "frame_image_digest": frame_digest,
                 "source_image_ref": {"artifact_id": str(UUID(int=2 * index)), "sha256": source_digest[7:]},
                 "frame_image_ref": {"artifact_id": str(UUID(int=2 * index + 1)), "sha256": frame_digest[7:]},
                 "review": {"classification_approved": False, "preservation_approved": False}}
        _bind_review_pair(review, entry, frame)
        review["frames"].append(entry)
    _seal(review)
    return review


def _extract(package, review, profile):
    return build_design_evidence(package=package.model_dump(mode="json", by_alias=True),
                                 review_evidence=review, style_projection=profile)


@pytest.mark.parametrize("case", ["rebind", "wrong_origin", "forged_ref", "legacy"])
def test_reviewed_md_clone_preserves_extraction(tmp_path, monkeypatch, case):
    import asyncio

    pages = []
    package, profile = _registration(tmp_path, monkeypatch, extraction_pages=pages)
    asyncio.run(_exercise_clone(monkeypatch, case, package, profile, pages))


async def _exercise_clone(monkeypatch, case, package, profile, pages):
    from contextlib import nullcontext
    from hashlib import sha256
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from uuid import uuid4

    from models.sql.public_artifact import ArtifactRef, artifact_storage_key
    from services.svg_templates import catalog, reviewed_reuse as reuse, storage
    from services.svg_templates.extraction import persistence
    from services.svg_templates.extraction.bundle import build_bundle
    from services.svg_templates.frame_review import validate_frame_review
    from services.svg_templates.supplied_authoring import PROFILE_KEY

    owner, tenant = uuid4(), "tenant"
    origin, target = uuid4(), uuid4()
    objects = {}

    class Store:
        async def persist_bytes(self, session, *, payload, **fields):
            digest = sha256(payload).hexdigest()
            key = artifact_storage_key(owner_id=owner, tenant_id=tenant, digest=digest)
            ref = ArtifactRef(artifact_id=uuid4(), sha256=digest, size_bytes=len(payload),
                              storage_key=key, **fields)
            objects[ref.artifact_id] = (ref, payload)
            return ref

        async def resolve_ref(self, session, *, artifact_id, owner_id, tenant_id, expected_digest, **kwargs):
            ref, _ = objects[artifact_id]
            assert (owner_id, tenant_id, expected_digest) == (ref.owner_id, ref.tenant_id, ref.sha256)
            return ref

        async def read_verified_ref_bytes(self, ref, *, max_bytes):
            current, data = objects[ref.artifact_id]
            assert len(data) <= max_bytes
            return data, SimpleNamespace(covers=lambda candidate: candidate == current)

    for module in (catalog, persistence):
        monkeypatch.setattr(module, "principal", lambda: (owner, tenant))
    for module in (storage, persistence):
        monkeypatch.setattr(module, "configured_public_artifact_service", Store)

    session = AsyncMock()
    wire = package.model_dump(mode="json", by_alias=True)
    envelope, _ = await storage.persist_material(session, package=wire, style_projection=profile, operation_id=origin)
    evidence = _review(package)
    for entry in evidence["frames"]:
        entry["review"].update(method="human-source-frame-comparison", decision_id=str(uuid4()),
                               classification_approved=True, preservation_approved=True)
    _seal(evidence)
    invalid = case in ("wrong_origin", "forged_ref")
    if case != "legacy":
        bundle = build_bundle(pages, package)
        record = await persistence.store_analysis(session, bundle, uuid4() if invalid else origin)
        if case == "forged_ref":
            # The sealed claim agrees with the package, but the stored object belongs to another operation.
            record["artifact"]["createdByOperationId"] = str(origin)
        persistence.attach_record(evidence, record)

    source = SimpleNamespace(id=uuid4(), archived=False)
    draft = SimpleNamespace(id=uuid4(), draft_operation_id=target)
    version = SimpleNamespace(kind="framed", package=envelope, review_evidence=evidence, source_snapshot_id=uuid4())
    operation = SimpleNamespace(id=target, result=None)
    context = SimpleNamespace(claim=SimpleNamespace(operation_id=target, attempt_token=uuid4(), fencing_token=1),
                              raise_if_cancelled=AsyncMock())
    session.scalar.side_effect = [version, operation]
    monkeypatch.setattr(reuse, "async_session_maker", lambda: nullcontext(session))
    monkeypatch.setattr(reuse, "scoped", lambda model: ())
    monkeypatch.setattr(reuse, "get_template", AsyncMock(side_effect=[source, draft]))
    monkeypatch.setattr(reuse, "_analysis_payload", AsyncMock(return_value={"registration_mode": "framed"}))
    monkeypatch.setattr(reuse, "_origin", AsyncMock(return_value=SimpleNamespace(id=origin, result={})))
    monkeypatch.setattr(reuse, "verify_source_review_assets", AsyncMock())
    monkeypatch.setattr(reuse, "retain_artifacts", AsyncMock())
    payload = {"template_id": str(draft.id), "registration_mode": "framed",
               "reuse_reviewed_version": {"template_id": str(source.id), "revision": 1, "digest": package.digest},
               "authoring_profile": {"instruction": "# Layout\nKeep the source hierarchy."}}
    before = deepcopy((version, objects))
    if invalid:
        with pytest.raises(ValueError, match="svg_template_extraction_operation_mismatch"):
            await reuse.reuse_reviewed_draft(context, payload)
        session.commit.assert_not_awaited()
        assert operation.result is None and (version, objects) == before
        return

    result = (await reuse.reuse_reviewed_draft(context, payload)).payload
    session.commit.assert_awaited_once()
    assert result == operation.result
    assert version == before[0] and before[1].items() <= objects.items()
    assert result["package"] == wire
    assert result["style_projection"][PROFILE_KEY]["instruction"] == payload["authoring_profile"]["instruction"]
    clone = result["review_evidence"]
    assert clone["frames"] == evidence["frames"]
    assert result["review_reuse"]["evidence_digest"] == clone["digest"]
    validate_frame_review(package, clone, selected_frame_ids=tuple(f.frame_id for f in package.frames))
    if case == "legacy":
        assert clone == evidence and objects == before[1]
    else:
        assert clone["digest"] != evidence["digest"]
        assert result["review_reuse"]["source_evidence_digest"] == evidence["digest"]
        assert clone["design_extraction"]["artifact"]["artifactId"] in reuse.retain_artifacts.await_args.kwargs["artifact_ids"]
        rebound = clone["design_extraction"]
        assert rebound["artifact"]["createdByOperationId"] == str(target)
        assert rebound["artifact"]["sha256"] == record["artifact"]["sha256"]
        original = await persistence.load_analysis(session, record, package, operation_id=origin)
        assert await persistence.load_analysis(session, rebound, package, operation_id=target) == original


@pytest.mark.parametrize("family", [FONT_FAMILY, DEFAULT_FONT_FAMILY])
def test_registration_wire_projects_original_refs_and_design_only(registration, family):
    package, profile = registration
    review = _review(package)
    for role in ("heading", "body"):
        profile["fonts"][role]["family"] = family
    _seal(profile, canonical_json_digest)
    prior_review, prior_profile = deepcopy(review), deepcopy(profile)

    result = _extract(package, review, profile)

    assert set(result) == {"source_digest", "pages"}
    assert result["source_digest"] == package.source_digest
    assert [page["source_page"] for page in result["pages"]] == [0, 2]
    original_images = {entry["frame_id"]: entry["source_image_ref"] for entry in review["frames"]}
    assert all(page["image_ref"] == original_images[page["frame_id"]] for page in result["pages"])
    structure = result["pages"][0]["structure"]
    assert structure["frames"][0]["elements"]
    assert structure["body"]["kind_counts"] == {"sp": 1}
    assert structure["design"]["fonts"]["heading"]["family"] == family
    assert structure["design"]["text_hierarchy"][0]["size_pt"] == 28
    assert "#1D374D" in structure["design"]["palette"]
    encoded = json.dumps(result)
    assert all(value not in encoded for value in (_PRIVATE, "ppt/slides", "data:image", "base64", "<svg"))
    assert (review, profile) == (prior_review, prior_profile)


def test_same_page_uses_stable_representative_and_combines_structure(registration):
    package, profile = registration
    alternate = package.frames[0].model_copy(update={"frame_id": "alternate", "role": "section"})
    alternate = alternate.model_copy(update={"digest": artifact_digest(alternate)})
    package = package.model_copy(update={"frames": (*package.frames, alternate)})
    package = package.model_copy(update={"digest": artifact_digest(package)})
    review = _review(package)

    page = _extract(package, review, profile)["pages"][0]

    assert page["frame_id"] == "alternate"
    assert page["image_ref"] == review["frames"][0]["source_image_ref"]
    assert [frame["role"] for frame in page["structure"]["frames"]] == ["section", "cover"]

    entry = review["frames"][0]
    entry["source_image_digest"] = artifact_digest("different render of the same source page")
    entry["source_image_ref"]["sha256"] = entry["source_image_digest"][7:]
    _bind_review_pair(review, entry, alternate)
    _seal(review)
    with pytest.raises(ValueError, match=_INVALID):
        _extract(package, review, profile)


@pytest.mark.parametrize("tamper", ["package", "review", "style", "source", "page", "ref", "blocked", "missing"])
def test_inconsistent_or_unavailable_registration_fields_fail_closed(registration, tamper):
    package, profile = registration
    review = _review(package)
    package_wire = package.model_dump(mode="json", by_alias=True)
    entry = review["frames"][0]
    if tamper == "package":
        package_wire["frames"][0]["role"] = "ending"
    elif tamper == "review":
        review["renderer"]["version"] = "edited"
    elif tamper == "style":
        profile["tokens"]["accent"] = "#FFFFFF"
    elif tamper == "source":
        profile["provenance"]["source_digest"] = artifact_digest("wrong source")
        _seal(profile, canonical_json_digest)
    elif tamper == "page":
        entry["source_page"] = 0
    elif tamper == "ref":
        entry["source_image_ref"]["sha256"] = "f" * 64
    elif tamper == "blocked":
        entry["status"] = "blocked"
    elif tamper == "missing":
        entry.pop("source_image_ref")
    if tamper not in {"package", "review", "style", "source"}:
        _seal(review)

    with pytest.raises(ValueError, match=_INVALID):
        build_design_evidence(package=package_wire, review_evidence=review, style_projection=profile)
