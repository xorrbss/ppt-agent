"""Reconstruct published source obligations from a sealed failed author page."""
from __future__ import annotations

from copy import deepcopy
import xml.etree.ElementTree as ET

from sqlalchemy import select

from utils.hashing import sha256_hex

RECOVERY_KIND = "published-source-xml-recovery/v1"


def _reject():
    raise ValueError("svg_source_remake_failed_target_unproven")


def _digest(value):
    from services.svg_partial_recovery import digest
    return digest(value)


async def failed_source_recovery_context(session, presentation, slides, index, snapshot, context):
    """Reprove immutable inputs and an official published XML failure, never its SVG."""
    from models.sql.presentation_generation_job import PresentationGenerationJob
    from models.sql.authored_slide_checkpoint import AuthoredSlideCheckpoint
    from models.sql.workspace import WorkspaceOperation
    from models.sql.public_admission import PublicOperationAdmission, PublicProviderLogicalCall
    from models.sql.source_content import SourceContentManifestRecord
    from services.source_content.manifest_store import _manifest_from_record, _scope
    from services.svg_source_layout import ValidatedSourcePages
    from services.svg_asset_persistence import load_source_manifest_pointer
    from services.artifact_store import configured_public_artifact_service
    from services.presentation_generation_staging import _request_from_durable_payload
    from services.svg_partial_recovery import (
        _expected_page_input_digest, _frozen_payload, _author_style_matches,
        _replay_output_view,
    )
    from services.svg_author_output_view import parse_author_response
    from services.generation_core.authoring.author_slide_svg import svg_author_semantic_slot
    from services.public_operation_admission_models import _logical_call_ordinal
    from utils.owner_context import get_current_owner_id, get_current_tenant_id

    target = slides[index]
    owner, tenant = get_current_owner_id(), get_current_tenant_id()
    marker = ((presentation.theme or {}).get("svg") or {}).get("sourcePreservation") or {}
    published = (target.content or {}).get("svgReceipt") or {}
    terminal = published.get("terminal")
    if (presentation.owner_id != owner or target.owner_id != owner
            or target.presentation != presentation.id or target.index != index
            or marker.get("schemaVersion") != "svg-source-preservation/v1"
            or marker.get("pageCount") != len(slides)
            or not isinstance(context, dict)
            or published.get("source_preservation") is not None
            or terminal != {"index": index, "reason": "author:placeholder",
                            "remakeAttempted": False, "remakeOutcome": "svg_failure_placeholder"}):
        _reject()
    jobs = (await session.scalars(select(PresentationGenerationJob).where(
        PresentationGenerationJob.presentation_id == presentation.id,
        PresentationGenerationJob.state == "published",
    ))).all()
    matches = []
    for job in jobs:
        if job.svg_style_snapshot != snapshot or job.published_at is None:
            continue
        operation = await session.get(WorkspaceOperation, job.workspace_operation_id)
        if (operation is None or operation.owner_id != owner
                or operation.presentation_id != presentation.id
                or operation.kind != "presentation.generate" or operation.state != "succeeded"
                or operation.result_revision != presentation.revision
                or operation.request_payload.get("principal_tenant_id") != tenant
                or str(operation.request_payload.get("job_id")) != str(job.id)
                or _frozen_payload(operation.request_payload.get("generation_request") or {})
                   != _frozen_payload(job.request_payload)):
            continue
        rows = (await session.scalars(select(AuthoredSlideCheckpoint).where(
            AuthoredSlideCheckpoint.job_id == job.id,
            AuthoredSlideCheckpoint.slide_index == index,
        ))).all()
        if len(rows) != 1:
            continue
        row = rows[0]
        payload = row.svg_checkpoint or {}
        if (row.author_status != "completed" or row.render_status != "completed"
                or payload.get("terminal") != terminal
                or payload.get("source_preservation") is not None
                or payload.get("svg_content") != target.svg_content
                or payload.get("source_digest") != published.get("source_digest")
                or payload.get("input_digest") != published.get("input_digest")
                or payload.get("source_manifest_ref") != published.get("source_manifest_ref")
                or payload.get("source_manifest_digest") != published.get("source_manifest_digest")
                or payload.get("svg_template_page") != context
                or payload.get("inflight")):
            continue
        matches.append((job, operation, row, payload))
    if len(matches) != 1:
        _reject()
    job, operation, row, payload = matches[0]
    binding = job.request_payload.get("_internal_svg_source_binding") or {}
    if (binding.get("ownerId") != str(owner)
            or binding.get("manifestDigest") != marker.get("manifestDigest")
            or len(binding.get("pageIds") or []) != len(slides)
            or job.request_payload.get("source_mode") != "source_content_restyle"
            or snapshot.get("source_authoring_contract", {}).get("version") != "svg-source-whole-page/v1"):
        _reject()
    records = (await session.scalars(select(SourceContentManifestRecord).where(
        SourceContentManifestRecord.owner_scope == _scope(owner),
        SourceContentManifestRecord.owner_id == owner,
        SourceContentManifestRecord.manifest_digest == binding.get("manifestDigest"),
        SourceContentManifestRecord.source_digest == binding.get("sourceDigest"),
    ))).all()
    if len(records) != 1:
        _reject()
    manifest = _manifest_from_record(records[0], owner_id=owner)
    if (str(manifest.manifest_id) != binding.get("manifestId")
            or str(manifest.reference_snapshot_id) != binding.get("referenceSnapshotId")
            or [str(unit.source_unit_id) for unit in manifest.units] != binding.get("pageIds")):
        _reject()
    validator = ValidatedSourcePages(manifest)
    pages = validator.pages_for(snapshot.get("source_chart_contract"))
    if len(pages) != len(slides):
        _reject()
    asset = await load_source_manifest_pointer(
        session, configured_public_artifact_service(), pointer=payload.get("source_manifest_ref"),
        owner_id=owner, tenant_id=tenant,
    )
    if asset.presentation_id != presentation.id or asset.digest != payload.get("source_manifest_digest"):
        _reject()
    offered = [page for page in asset.offered_pages if page.page_index == index]
    if len(offered) != 1:
        _reject()
    page_assets = {slot.slot_id: slot.model_dump(mode="json", by_alias=True)
                   for slot in asset.slots if slot.slot_id in offered[0].slot_ids}
    request = _request_from_durable_payload(job.request_payload)
    from utils.svg_template_fonts import source_font_profile
    expected_input = _digest({"page": _expected_page_input_digest(request, job, index, page_assets),
        "source_manifest": manifest.manifest_digest, "font_profile": source_font_profile(snapshot),
        "source_page": pages[index].model_dump(mode="json"), "source_layout_version": "svg-source-layout/v2"})
    if expected_input != payload.get("input_digest"):
        _reject()
    attempts = payload.get("attempts") or []
    if not attempts or not isinstance(attempts[-1], dict):
        _reject()
    attempt = attempts[-1]
    receipt, raw = attempt.get("receipt"), attempt.get("raw_response")
    if not isinstance(receipt, dict) or not isinstance(raw, str) or not raw:
        _reject()
    ordinal = receipt.get("attempt_ordinal")
    if (type(ordinal) is not int or ordinal < 1
            or receipt.get("raw_digest") != "sha256:" + sha256_hex(raw.encode())
            or not _author_style_matches(payload, receipt, job, index)):
        _reject()
    view, facts = _replay_output_view(job, manifest, index, None)
    try:
        parse_author_response(raw, view=view, source_facts=facts)
    except ET.ParseError as error:
        if str(error) != receipt.get("validation_error"):
            _reject()
    else:
        _reject()
    admissions = (await session.scalars(select(PublicOperationAdmission).where(
        PublicOperationAdmission.operation_id == operation.id,
        PublicOperationAdmission.owner_id == str(owner),
        PublicOperationAdmission.tenant_id == tenant,
    ))).all()
    if len(admissions) != 1:
        _reject()
    calls = (await session.scalars(select(PublicProviderLogicalCall).where(
        PublicProviderLogicalCall.admission_id == admissions[0].id,
        PublicProviderLogicalCall.slide_index == index,
    ))).all()
    if not calls or any(c.state != "reported" or c.reconciled_at is None for c in calls):
        _reject()
    stage = "author" if ordinal == 1 else "repair"
    semantic = _logical_call_ordinal(operation_id=operation.id, stage=stage,
        slide_index=index, logical_call_ordinal=None,
        logical_call_key=svg_author_semantic_slot(index, ordinal))
    selected = [c for c in calls if c.logical_call_ordinal == semantic
                and c.stage == ("author" if ordinal == 1 else "repair")]
    if len(selected) != 1:
        _reject()
    call = selected[0]
    if (call.outcome != "succeeded" or call.provider_id != receipt.get("provider")
            or call.model_id != receipt.get("requested_model")
            or type(call.output_tokens) is not int or call.output_tokens < 1):
        _reject()
    proof = {"version": RECOVERY_KIND, "job_id": str(job.id),
             "operation_id": str(operation.id), "index": index,
             "checkpoint_digest": _digest(payload), "target_slide_id": str(target.id),
             "target_svg_digest": "sha256:" + sha256_hex(target.svg_content.encode()),
             "input_digest": payload["input_digest"], "raw_digest": receipt["raw_digest"],
             "attempt_ordinal": ordinal, "call_id": str(call.id),
             "output_tokens": call.output_tokens, "source_manifest_digest": binding["manifestDigest"],
             "asset_manifest_digest": asset.digest, "style_digest": _digest(snapshot)}
    return {"manifest": manifest, "verifier": validator, "receipt": None,
            "recovery": proof, "assets_source": asset,
            "source_pointer": deepcopy(payload["source_manifest_ref"]),
            "template_content": job.authored_outline["slides"][index].get("content", "")}


async def recovery_candidate_assets(session, source, data):
    """Load only the server-stored fresh candidate placement for the sealed source."""
    from services.artifact_store import configured_public_artifact_service
    from services.svg_asset_persistence import load_placement_manifest_pointer
    from services.svg_contract import source_digest
    from utils.owner_context import get_current_owner_id, get_current_tenant_id
    envelope = data.get("source_recovery_assets")
    asset = source["assets_source"]
    if (not isinstance(envelope, dict)
            or envelope.get("schemaVersion") != "svg-slide-assets/v1"
            or envelope.get("sourceManifest") != source["source_pointer"]
            or envelope.get("sourcePageIndex") != source["recovery"]["index"]):
        _reject()
    placement = await load_placement_manifest_pointer(
        session, configured_public_artifact_service(), pointer=envelope.get("screenPlacement"),
        owner_id=get_current_owner_id(), tenant_id=get_current_tenant_id())
    if (placement.canonical_svg_digest != source_digest(data.get("candidate_svg") or "")
            or placement.source_manifest_digest != asset.digest
            or placement.slide_revision != envelope.get("slideRevision")
            or placement.purpose != "screen"):
        _reject()
    placement.validate_source(asset, page_index=source["recovery"]["index"])
    return asset, placement, None


def recovery_asset_target(target, data):
    """Provide fresh candidate asset metadata to the unchanged asset publish guard."""
    from types import SimpleNamespace
    return SimpleNamespace(index=target.index,
        content={**(target.content or {}), "svgAssetManifest": data["source_recovery_assets"]})
