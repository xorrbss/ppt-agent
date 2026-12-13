"""Real preparation keeps executor diagnostics out of retry and publication data."""

import asyncio
from datetime import timedelta
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
import uuid

import pytest
from sqlalchemy import select

from models.presentation_outline_model import PresentationOutlineModel, SlideOutlineModel
from models.sql.authored_slide_checkpoint import AuthoredSlideCheckpoint
from models.sql.presentation_generation_job import PresentationGenerationJob
from models.sql.public_admission import PublicOperationAdmission, PublicProviderLogicalCall
from models.sql.workspace import WorkspaceOperation
from services import presentation_generation_pipeline as pipeline
from services import svg_presentation_checkpoint as checkpoints
from services import svg_presentation_prepare as prepare
from services import svg_presentation_service as facade
from services.authored_canvas import canvas_metadata_for_aspect_ratio
from services.generation_core.assets.offer import AssetOffer, OFFER_SCHEMA_VERSION
from services.generation_core.drivers.svg.publish import svg_slide_content
from utils.datetime_utils import get_current_utc_datetime
from test_authored_checkpoint_service import _checkpoint_database, _linked_operation, _running_authored_job


@pytest.mark.parametrize("unknown_kind", [False, True])
def test_direct_uploaded_image_enters_strict_source_manifest_without_changing_bytes(tmp_path, monkeypatch, unknown_kind):
    from copy import deepcopy
    from dataclasses import replace
    from PIL import Image
    from pydantic import ValidationError
    from services import svg_generation_assets as assets
    from services.source_images import registry
    from services.source_images.models import SourceImageCandidate
    from services.svg_asset_manifest import ArtifactPointer, RasterDerivative
    from utils.authored_image_slots import source_slot_id_for_asset
    from utils.hashing import sha256_hex

    path = tmp_path / "source.png"
    Image.new("RGB", (320, 180), (20, 70, 120)).save(path)
    original = path.read_bytes()
    raw = registry._with_upload_context(registry._probe_uploaded_image(path),
        {str(path): {"original_name": path.name, "workspace_asset_id": str(uuid.uuid4())}}, include_document_images=True)
    assert raw.source_locator["extractionKind"] == "uploaded_raster"
    candidate = SourceImageCandidate(asset_id=str(uuid.uuid4()), path=path, mime_type=raw.mime_type,
        width=raw.width, height=raw.height, digest=raw.digest, source_locator=raw.source_locator)
    if unknown_kind:
        candidate = replace(candidate, source_locator={**candidate.source_locator, "extractionKind": "unknown_raster"})
    provenance = deepcopy(candidate.source_locator)
    previews = []
    real_derivative = assets.persist_derivative_if_current
    real_manifest = assets.persist_manifest_if_current

    async def persist_derivative(_session, _service, *, preview, **kwargs):
        previews.append(preview)
        return RasterDerivative(ref=uuid.uuid4(), sha256=preview.sha256, width=preview.width, height=preview.height,
            media_type=preview.media_type, byte_size=len(preview.payload), recipe_digest=preview.recipe_digest)

    pointer = ArtifactPointer(ref=uuid.uuid4(), sha256="a" * 64)
    persist_manifest = AsyncMock(return_value=pointer)
    monkeypatch.setattr(assets, "persist_derivative_if_current", persist_derivative)
    monkeypatch.setattr(assets, "persist_manifest_if_current", persist_manifest)
    slot_id = source_slot_id_for_asset(candidate.asset_id)
    pending = assets.prepare_source_manifest(None, None, context=object(), revision=1,
        presentation_id=uuid.uuid4(), planned=[{slot_id: candidate}], source_preservation_required=True)
    if unknown_kind:
        with pytest.raises(ValidationError) as caught:
            asyncio.run(pending)
        assert any(item["type"] == "literal_error" and item["loc"] == ("slots", 0, "extractionKind")
                   for item in caught.value.errors())
        persist_manifest.assert_not_awaited()
    else:
        manifest, saved = asyncio.run(pending)
        slot = manifest.slots[0]
        assert slot.extraction_kind == "direct_image" and slot.source_locator.source_format == "image"
        assert slot.source_locator.object_id == "direct-upload"
        assert slot.source_asset_id == uuid.UUID(candidate.asset_id) and slot.source_sha256 == sha256_hex(original)
        assert (slot.source_width, slot.source_height) == (320, 180)
        assert slot.policy.required and manifest.offered_pages[0].slot_ids == (slot_id,)
        assert saved == pointer.model_dump(mode="json", by_alias=True)
        persist_manifest.assert_awaited_once()
    assert previews[0].source_sha256 == sha256_hex(original)
    assert candidate.source_locator == provenance and path.read_bytes() == original

    if unknown_kind:
        return
    # One real artifact authority seam: generation and preview share the same
    # bytes/geometry writer, while only the live preview claim may publish.
    async def preview_scenario():
        from sqlalchemy import func
        from sqlmodel import SQLModel
        from models.sql.presentation import PresentationModel
        from models.sql.public_artifact import PublicArtifact, PublicArtifactPublication
        from services.artifact_store import DurableArtifactService, LocalDevelopmentArtifactObjectStore
        from services.svg_asset_persistence import SvgPublicationContext, load_placement_manifest_pointer
        from services import workspace_authored_preview_operation_handlers as handlers
        from services.provider_usage_instrumentation import public_operation_scope
        from services.workspace_operation_principal import PRINCIPAL_TENANT_PAYLOAD_KEY
        from test_authored_checkpoint_service import _principal

        monkeypatch.setenv("ENVIRONMENT", "test")
        monkeypatch.setattr(assets, "persist_derivative_if_current", real_derivative)
        monkeypatch.setattr(assets, "persist_manifest_if_current", real_manifest)
        engine, maker = await _checkpoint_database(tmp_path, monkeypatch)
        try:
            async with engine.begin() as connection:
                await connection.run_sync(SQLModel.metadata.create_all,
                    tables=[PublicArtifact.__table__, PublicArtifactPublication.__table__])
            owner = uuid.uuid4()
            with _principal(owner):
                _, job = await _running_authored_job(maker, total_slides=1)
                operation_id, _ = await _linked_operation(maker, job, owner_id=owner, admitted=True)
                service = DurableArtifactService(LocalDevelopmentArtifactObjectStore(tmp_path / "objects"))
                async with maker() as session:
                    presentation = await session.get(PresentationModel, job.presentation_id)
                    presentation.revision = 1
                    operation = await session.get(WorkspaceOperation, operation_id)
                    operation.attempt_number = 1
                    operation.expected_revision = 1
                    operation.lease_expires_at = get_current_utc_datetime() + timedelta(minutes=5)
                    operation.request_payload = {PRINCIPAL_TENANT_PAYLOAD_KEY: "tenant-a",
                                                 "context": {"slide_index": 0, "mode": "author"}}
                    await session.flush()
                    context = SvgPublicationContext(operation_id=operation_id, owner_id=owner,
                        tenant_id="tenant-a", attempt_number=1, attempt_token=operation.attempt_token,
                        fencing_token=operation.fencing_token)
                    candidates = {}
                    for _ in range(3):
                        item = replace(candidate, asset_id=str(uuid.uuid4()))
                        candidates[source_slot_id_for_asset(item.asset_id)] = item
                    source, source_pointer = await assets.prepare_source_manifest(session, service,
                        context=context, revision=1, presentation_id=presentation.id,
                        planned=[candidates], source_preservation_required=True)
                    svg = '<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="720" viewBox="0 0 1280 720"><text x="30" y="40" font-family="Arial" font-size="24" fill="#111111">Source images</text><g transform="translate(10 20)">' + ''.join(
                        f'<image href="{slot}" x="{30 + index * 350}" y="80" width="320" height="180" preserveAspectRatio="xMidYMid meet"/>'
                        for index, slot in enumerate(candidates)) + '</g></svg>'
                    generation, generation_svg = await assets.screen_placement(session, service,
                        context=context, revision=2, manifest=source, source_pointer=source_pointer,
                        svg=svg, page_index=0, candidates=candidates, width=1280, height=720)
                    expected = await load_placement_manifest_pointer(session, service,
                        pointer=generation["screenPlacement"], owner_id=owner, tenant_id="tenant-a")
                    operation.kind = "slide.regenerate.preview"
                    await session.flush()
                    task = SimpleNamespace(id=f"workspace-page-preview-{operation_id}", owner_id=owner)
                    kwargs = dict(presentation=presentation, task=task, manifest=source,
                        source_pointer=source_pointer, svg=svg, page_index=0, width=1280, height=720)
                    loader = AsyncMock(return_value=original)
                    monkeypatch.setattr("services.svg_export_assets._load_original_bytes", loader)
                    monkeypatch.setattr(handlers, "_assert_preview_not_dispatched", AsyncMock())
                    result = []
                    async def background(*_args):
                        # Represents provider completion before asset placement; the
                        # actual worker scope must remain installed across the await.
                        await asyncio.sleep(0)
                        result.append(await assets.preview_screen_placement(session, service, **kwargs))
                    monkeypatch.setattr(handlers, "_run_preview_background", background)
                    claim = SimpleNamespace(operation_id=operation_id, presentation_id=presentation.id,
                        attempt_token=operation.attempt_token, fencing_token=operation.fencing_token)
                    await handlers._run_fenced_svg_preview(SimpleNamespace(claim=claim),
                        (uuid.uuid4(), job.id, None), 0, SimpleNamespace(mode="author"), task.id)
                    envelope, materialized, actual = result[0]
                    assert envelope["sourceManifest"] == source_pointer
                    assert materialized == generation_svg and len(actual.placements) == 3
                    for left, right in zip(actual.placements, expected.placements, strict=True):
                        assert (left.x, left.y, left.width, left.height) == (right.x, right.y, right.width, right.height)
                        assert left.derivative.sha256 == right.derivative.sha256
                        assert left.derivative.recipe_digest == right.derivative.recipe_digest
                    assert [(item.x, item.y) for item in actual.placements] == [(40, 100), (390, 100), (740, 100)]
                    assert loader.await_count == 3
                    assert all(call.kwargs["owner_id"] == owner and call.kwargs["tenant_id"] == "tenant-a"
                               for call in loader.await_args_list)
                    count = await session.scalar(select(func.count()).select_from(PublicArtifact))
                    with pytest.raises(ValueError, match="svg_asset_preview_fence_required"):
                        await assets.preview_screen_placement(session, service, **kwargs)
                    with public_operation_scope(operation_id, attempt_token="stale", fencing_token=9):
                        with pytest.raises(ValueError, match="svg_asset_preview_fence_lost"):
                            await assets.preview_screen_placement(session, service, **kwargs)
                    with public_operation_scope(operation_id, attempt_token=operation.attempt_token, fencing_token=9):
                        with _principal(uuid.uuid4()):
                            with pytest.raises(ValueError, match="svg_asset_preview_fence_required"):
                                await assets.preview_screen_placement(session, service, **kwargs)
                        with _principal(owner, "other-tenant"):
                            with pytest.raises(ValueError, match="svg_asset_preview_fence_lost"):
                                await assets.preview_screen_placement(session, service, **kwargs)
                        operation.lease_expires_at = get_current_utc_datetime() - timedelta(seconds=1)
                        await session.flush()
                        with pytest.raises(ValueError, match="svg_asset_preview_fence_lost"):
                            await assets.preview_screen_placement(session, service, **kwargs)
                    assert await session.scalar(select(func.count()).select_from(PublicArtifact)) == count
                    assert loader.await_count == 3
        finally:
            await engine.dispose()
    asyncio.run(preview_scenario())


@pytest.fixture(params=[None, "3"], ids=["default-profile", "explicit-profile"])
def prepared_generation(request, tmp_path, monkeypatch):
    if request.param is None:
        monkeypatch.delenv("SVG_AUTHOR_CONCURRENCY", raising=False)
    else:
        monkeypatch.setenv("SVG_AUTHOR_CONCURRENCY", request.param)
    generation_request = SimpleNamespace(
        strategy="svg", authored_style="default", include_title_slide=False,
        instructions=None, _source_content_authored_reflow=False,
    )
    outline = PresentationOutlineModel(slides=[SlideOutlineModel(content="Quarterly results")])
    snapshot = {"digest": "sha256:style", "contract_version": "svg-static/v1"}
    canvas = canvas_metadata_for_aspect_ratio("16:9").canvas_contract()
    monkeypatch.setattr(facade, "require_svg_creation_admission", lambda _: None)
    monkeypatch.setattr(facade, "pin_svg_style", lambda _: snapshot)
    monkeypatch.setattr(facade, "request_canvas_contract", lambda _: canvas)
    monkeypatch.setattr("services.svg_generation_admission.prepare_private_svg_recovery_authority", AsyncMock())
    monkeypatch.setattr("services.svg_trusted_fonts.read_trusted_pretendard_faces", lambda: ())
    monkeypatch.setattr("services.authored_source_images.collect_source_image_candidates", AsyncMock(return_value=[]))
    monkeypatch.setattr("services.artifact_store.configured_public_artifact_service", lambda: object())
    monkeypatch.setattr("services.svg_generation_assets.publication_context", AsyncMock(return_value=(object(), 1)))
    pointer = {"ref": str(uuid.uuid4()), "sha256": "a" * 64}
    monkeypatch.setattr("services.svg_generation_assets.prepare_source_manifest", AsyncMock(
        return_value=(SimpleNamespace(slots=[], offered_pages=[]), pointer)))

    async def illustration_offer(_request, _outline, _roles, job, *, checkpoint, **_kwargs):
        # A settled deck-level provider result, before the first page author call.
        seed = await checkpoint(job, 0)
        seed["assetOfferPlan"] = {"schemaVersion": OFFER_SCHEMA_VERSION, "slots": [], "receipt": {}}
        await checkpoint(job, 0, payload=seed)
        return AssetOffer()

    monkeypatch.setattr("services.generation_core.drivers.svg.asset_slots.resolve_offer", illustration_offer)

    async def scenario():
        engine, maker = await _checkpoint_database(tmp_path, monkeypatch)
        try:
            monkeypatch.setattr(facade, "async_session_maker", maker)
            monkeypatch.setattr(checkpoints, "async_session_maker", maker)
            _, job = await _running_authored_job(maker, total_slides=1)
            await _linked_operation(maker, job)
            job._workspace_fencing_token = 9
            job.request_payload = {"strategy": "svg", "include_title_slide": False}
            async with maker() as session:
                stored = await session.get(PresentationGenerationJob, job.id)
                stored.request_payload = job.request_payload
                session.add(AuthoredSlideCheckpoint(job_id=job.id, slide_index=0, role="content"))
                await session.commit()
            async with maker() as session:
                ctx = await prepare._prepare_generation(
                    generation_request, job.presentation_id, outline, session, job,
                )
            async with maker() as session:
                rows = list(await session.scalars(select(AuthoredSlideCheckpoint).where(
                    AuthoredSlideCheckpoint.job_id == job.id,
                )))
            assert ctx.canonical_assets is True
            return ctx, job, rows
        finally:
            await engine.dispose()

    return asyncio.run(scenario())


def test_real_prepare_retains_provenance_only_in_context_and_allows_retry(prepared_generation, monkeypatch):
    ctx, job, rows = prepared_generation
    row, = rows
    assert set(row.svg_checkpoint) == {
        "deck_visual_intents", "assetOfferPlan", "source_image_assignment", "source_manifest_ref",
    }
    assert row.author_started_at is None
    assert row.render_started_at is None
    metadata = ctx.runtime_profile_provenance["author_concurrency"]
    assert metadata["source"] in {"default", "env"}
    assert metadata["effective"] == ctx.runtime_profile.author_concurrency
    assert "executor_capacity" in metadata

    owner = uuid.uuid4()
    deadline = get_current_utc_datetime() + timedelta(hours=1)
    source = SimpleNamespace(
        id=job.workspace_operation_id, owner_id=owner, owner_scope=str(owner),
        presentation_id=job.presentation_id, conversation_id=uuid.uuid4(),
        kind="presentation.generate", state="failed", fencing_token=1,
        contract_version="public-operation/v2", execution_profile_version="public-generation-export/v2",
        deadline_at=deadline, retry_of_operation_id=None,
        request_payload={"job_id": str(job.id), "generation_request": job.request_payload},
    )
    child = SimpleNamespace(**{**vars(source), "id": uuid.uuid4(), "retry_of_operation_id": source.id})
    admission = SimpleNamespace(
        id=uuid.uuid4(), owner_id=owner, tenant_id="test-tenant", operation_kind="generation",
        state="failed", fence=1, deadline_at=deadline, slide_count=1,
        initial_request_count=1, retry_request_count=0,
        estimated_reserved_microunits=0, actual_reserved_microunits=0,
        actual_cost_unavailable_count=0, estimated_consumed_microunits=0,
        actual_consumed_microunits=0, planned_request_limit=3, retry_request_limit=1,
        estimated_cost_limit_microunits=100, actual_cost_limit_microunits=100,
    )
    call = SimpleNamespace(
        stage="illustration", slide_index=-1, retry_class="initial", state="reported",
        outcome="succeeded", reconciled_at=get_current_utc_datetime(),
        actual_cost_microunits=0, estimated_cost_microunits=0,
        provider_id="openai", model_id="test-model",
    )

    class HistorySession:
        async def scalar(self, statement):
            return {WorkspaceOperation: source, PublicOperationAdmission: admission,
                    PresentationGenerationJob: job}[statement.column_descriptions[0]["entity"]]

        async def scalars(self, statement):
            return {PublicProviderLogicalCall: [call], AuthoredSlideCheckpoint: rows}[
                statement.column_descriptions[0]["entity"]]

    monkeypatch.setattr(pipeline, "current_principal_context",
                        lambda: SimpleNamespace(owner_id=owner, tenant_id="test-tenant"))
    assert asyncio.run(pipeline._unused_terminal_generation_retry_budget(
        HistorySession(), source_operation=source, operation=child,
    )) == (2, 1, 100, 100)


def test_published_receipt_cannot_inherit_prepare_provenance(prepared_generation):
    ctx, _job, rows = prepared_generation
    payload = {**rows[0].svg_checkpoint,
               "svg_content": '<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="720"/>'}
    content = svg_slide_content(payload, role="content", source="generated", pt_per_px=0.75)
    assert "svgReceipt" in content
    serialized = json.dumps(content["svgReceipt"])
    assert "runtime_profile_provenance" not in serialized
    assert "executor_capacity" not in serialized
    assert "clamped_to_executor" not in serialized
    assert ctx.runtime_profile_provenance
