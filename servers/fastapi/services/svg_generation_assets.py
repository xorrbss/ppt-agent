"""Opt-in generation adapter for the existing fenced artifact service."""
from __future__ import annotations

import base64
import uuid
import xml.etree.ElementTree as ET

from services.svg_asset_manifest import SourceManifest, PlacementManifest, decide_preservation_policy
from services.svg_asset_persistence import (SvgPublicationContext, persist_derivative_if_current,
    persist_manifest_if_current, load_source_manifest_pointer)
from services.svg_contract import source_digest
from utils.hashing import sha256_hex

def slot_writer_enabled(*, strategy: str | None = None, durable: bool = False) -> bool:
    """New durable SVG requests publish canonical assets without local setup."""
    return strategy == "svg" and durable


async def publication_context(session, job):
    from sqlalchemy import select
    from models.sql.public_admission import PublicOperationAdmission
    from models.sql.workspace import WorkspaceOperation
    from utils.owner_context import get_current_owner_id, get_current_tenant_id
    if job is None or job.workspace_operation_id is None:
        raise ValueError("svg_asset_durable_operation_required")
    operation = await session.get(WorkspaceOperation, job.workspace_operation_id)
    owner, tenant = get_current_owner_id(), get_current_tenant_id()
    if (operation is None or owner is None or operation.owner_id != owner
            or operation.state != "running" or not operation.attempt_token
            or operation.attempt_token != job.attempt_token
            or operation.fencing_token != getattr(job, "_workspace_fencing_token", None)
            or operation.expected_revision is None):
        raise ValueError("svg_asset_publication_fence_lost")
    # Workers restore owner context, while durable admission owns tenant identity.
    admission = await session.scalar(select(PublicOperationAdmission).where(
        PublicOperationAdmission.operation_id == operation.id,
        PublicOperationAdmission.owner_id == owner,
        PublicOperationAdmission.operation_kind == "generation",
        PublicOperationAdmission.state == "active",
    ))
    if (admission is None or not admission.tenant_id
            or (tenant is not None and tenant != admission.tenant_id)
            or admission.fence != (operation.fencing_token
                if operation.contract_version == "public-operation/v2" else 0)):
        raise ValueError("svg_asset_publication_fence_lost")
    tenant = admission.tenant_id
    return SvgPublicationContext(operation_id=operation.id, owner_id=owner, tenant_id=tenant,
        attempt_number=operation.attempt_number, attempt_token=operation.attempt_token,
        fencing_token=operation.fencing_token), operation.expected_revision + 1


def _source_bytes(candidate):
    if candidate.path.stat().st_size > 32 * 1024 * 1024:
        raise ValueError("svg_asset_source_byte_budget_exceeded")
    payload = candidate.path.read_bytes()
    if sha256_hex(payload) != candidate.digest.removeprefix("sha256:"):
        raise ValueError("svg_source_image_digest_mismatch")
    return payload


async def prepare_source_manifest(session, service, *, context, revision, presentation_id,
                                  planned, saved_pointer=None, source_preservation_required=False, inherited_operation_id=None,
                                  reviewable_source_occurrences=frozenset()):
    """Pin one metadata-only document input; retries reuse its artifact refs."""
    if saved_pointer is not None:
        manifest = await load_source_manifest_pointer(session, service, pointer=saved_pointer,
            owner_id=context.owner_id, tenant_id=context.tenant_id)
        if manifest.presentation_id != presentation_id or manifest.source_revision != revision:
            await _verify_inherited_source_manifest(session, manifest, saved_pointer,
                context=context, presentation_id=presentation_id, operation_id=inherited_operation_id)
        candidates = {slot: candidate for page in planned for slot, candidate in page.items()}
        if {slot.slot_id: slot.source_sha256 for slot in manifest.slots} != {
            slot: candidate.digest.removeprefix("sha256:") for slot, candidate in candidates.items()
        } or {page.page_index: set(page.slot_ids) for page in manifest.offered_pages} != {
            i: set(page) for i, page in enumerate(planned)
        }:
            raise ValueError("svg_asset_source_plan_conflict")
        return manifest, saved_pointer
    from services.svg_image_derivative import build_model_preview
    unique = {slot: candidate for page in planned for slot, candidate in page.items()}
    previews = {}
    # Finish every local decoder/budget check before persisting or purchasing.
    for slot_id, candidate in unique.items():
        previews[slot_id] = build_model_preview(
            _source_bytes(candidate), expected_media_type=candidate.mime_type,
            max_bytes=1536 * 1024, max_edge=4096)
    slots = []
    for slot_id, candidate in unique.items():
        preview = previews[slot_id]
        derivative = await persist_derivative_if_current(session, service, context=context, preview=preview,
            publication_name="svg-model-" + sha256_hex(slot_id.encode())[:32], revision=revision)
        if derivative is None:
            raise ValueError("svg_asset_publication_fence_lost")
        original_locator = candidate.source_locator or {}
        source_format = original_locator.get("sourceFormat", "image")
        extraction_kind = original_locator.get(
            "extractionKind", "direct_image" if not candidate.source_locator else "embedded_raster")
        if source_format == "image" and extraction_kind == "uploaded_raster":
            extraction_kind = "direct_image"
        locator = dict(sourceFormat=source_format,
            coordinateSpace=original_locator.get("coordinateSpace") or
                ("document-order" if source_format == "docx"
                 else "page-normalized" if source_format in {"pptx", "pdf"} else "intrinsic"),
            pageIndex=original_locator.get("pageIndex", candidate.source_slide_index),
            objectId=original_locator.get("objectId", original_locator.get("objectLocator")),
            blockPath=original_locator.get("blockPath"))
        try:
            occurrence_id = uuid.UUID(candidate.occurrence_id) if candidate.occurrence_id else None
        except (ValueError, AttributeError):
            occurrence_id = uuid.uuid5(presentation_id, f"source-occurrence:{candidate.occurrence_id}")
        slots.append(dict(slotId=slot_id, sourceAssetId=uuid.UUID(candidate.asset_id),
            occurrenceId=occurrence_id or uuid.uuid5(presentation_id, slot_id),
            sourceSha256=candidate.digest.removeprefix("sha256:"),
            sourceWidth=candidate.width, sourceHeight=candidate.height,
            semanticDescription=candidate.semantic_description or candidate.source_heading or "Source image",
            sourceLocator=locator, extractionKind=extraction_kind,
            sourceAppearanceSha256=preview.source_appearance_sha256, preservationClass="supporting",
            # A planned illustration/icon (AssetOffer) is never a source to preserve.
            policy=decide_preservation_policy(selected=True, preservation_class="supporting",
                                              source_preservation_required=source_preservation_required
                                              and not original_locator.get("assetOffer")
                                              and candidate.occurrence_id not in reviewable_source_occurrences),
            selectionReason=(f"asset_offer_{original_locator['assetOffer']}"
                             if original_locator.get("assetOffer") else "existing_source_image_plan"),
            modelDerivative=derivative))
    manifest = SourceManifest.seal(dict(presentationId=presentation_id, sourceRevision=revision, slots=slots,
        offeredPages=[dict(pageIndex=i, slotIds=list(page)) for i, page in enumerate(planned)]))
    pointer = await persist_manifest_if_current(session, service, context=context, manifest=manifest,
        publication_name="svg-source-manifest", revision=revision)
    if pointer is None:
        raise ValueError("svg_asset_publication_fence_lost")
    return manifest, pointer.model_dump(mode="json", by_alias=True)


async def author_images(session, service, *, context, manifest, page_index):
    from services.svg_asset_manifest import read_derivative_bytes
    offered = next(page.slot_ids for page in manifest.offered_pages if page.page_index == page_index)
    result = {}
    for slot in manifest.slots:
        if slot.slot_id not in offered:
            continue
        derivative = slot.model_derivative
        payload = await read_derivative_bytes(artifact_service=service, session=session, derivative=derivative,
            owner_id=context.owner_id, tenant_id=context.tenant_id, max_bytes=1536 * 1024, max_pixels=16_777_216)
        data_url = f"data:{derivative.media_type};base64," + base64.b64encode(payload).decode()
        result[slot.slot_id] = dict(data_url=data_url,
            description=slot.semantic_description, required=slot.policy.required, allowOmit=slot.policy.allow_omit,
            **({"kind": slot.selection_reason.removeprefix("asset_offer_")}
               if slot.selection_reason.startswith("asset_offer_") else {}))
    return result


async def screen_placement(session, service, *, context, revision, manifest, source_pointer,
                            svg, page_index, candidates, width, height, saved_envelope=None,
                            system_furniture=None):
    from services.svg_image_derivative import build_purpose_derivative
    from services.svg_asset_resolver import resolve_svg_for_render
    from services.svg_master_furniture import attested_svg_furniture
    contract = {slot.slot_id: {"required": slot.policy.required, "allowOmit": slot.policy.allow_omit}
                for slot in manifest.slots if slot.slot_id in next(page.slot_ids for page in manifest.offered_pages if page.page_index == page_index)}
    furniture = attested_svg_furniture(svg, system_furniture, source_manifest=contract,
                                       width=width, height=height) if system_furniture else {}
    if saved_envelope is not None:
        from services.svg_asset_persistence import load_placement_manifest_pointer
        if (saved_envelope.get("sourceManifest") != source_pointer
                or saved_envelope.get("slideRevision") != revision):
            raise ValueError("svg_asset_screen_revision_conflict")
        placement = await load_placement_manifest_pointer(session, service,
            pointer=saved_envelope.get("screenPlacement"), owner_id=context.owner_id, tenant_id=context.tenant_id)
        if placement.canonical_svg_digest == source_digest(svg):
            materialized = await resolve_svg_for_render(svg, manifest=manifest,
                derivatives={item.slot_id: item.derivative for item in placement.placements}, session=session,
                owner_id=context.owner_id, tenant_id=context.tenant_id, width=width, height=height,
                service=service, placement_manifest=placement, page_index=page_index, system_furniture=system_furniture)
            return saved_envelope, materialized
    slots = {slot.slot_id: slot for slot in manifest.slots}
    placements = []
    placed_slots = set()
    # Parent translations must be accounted for in immutable placement geometry.
    def visit(node, tx=0., ty=0.):
        transform = node.get("transform")
        if transform:
            from services.svg_contract import _numbers
            values = _numbers(transform.removeprefix("translate(").removesuffix(")"))
            tx += values[0]
            ty += values[1] if len(values) > 1 else 0
        if node.tag.rsplit("}", 1)[-1] == "image" and node.get("id") not in furniture:
            yield node, tx, ty
        for child in node:
            yield from visit(child, tx, ty)
    for ordinal, (node, tx, ty) in enumerate(visit(ET.fromstring(svg))):
        slot_id = node.get("href")
        if slot_id in placed_slots:
            raise ValueError("svg_asset_duplicate_slot_placement")
        placed_slots.add(slot_id)
        slot, candidate = slots[slot_id], candidates[slot_id]
        preview = build_purpose_derivative(_source_bytes(candidate), purpose="screen",
            width_css_px=float(node.get("width")), height_css_px=float(node.get("height")))
        derivative = await persist_derivative_if_current(session, service, context=context, preview=preview,
            publication_name=f"svg-screen-{page_index}-{ordinal}-{sha256_hex(svg.encode())[:12]}",
            revision=revision)
        if derivative is None:
            raise ValueError("svg_asset_publication_fence_lost")
        placements.append(dict(slotId=slot_id, occurrenceId=slot.occurrence_id,
            x=float(node.get("x")) + tx, y=float(node.get("y")) + ty,
            width=float(node.get("width")), height=float(node.get("height")), derivative=derivative))
    placement = PlacementManifest.seal(dict(canonicalSvgDigest=source_digest(svg), sourceManifestDigest=manifest.digest,
        slideRevision=revision, purpose="screen", placements=placements, rendererVersion="svg-browser/v1"))
    placement.validate_source(manifest, page_index=page_index)
    pointer = await persist_manifest_if_current(session, service, context=context, manifest=placement,
        publication_name=f"svg-screen-manifest-{page_index}-{sha256_hex(svg.encode())[:12]}", revision=revision)
    if pointer is None:
        raise ValueError("svg_asset_publication_fence_lost")
    materialized = await resolve_svg_for_render(svg, manifest=manifest,
        derivatives={item.slot_id: item.derivative for item in placement.placements},
        session=session, owner_id=context.owner_id, tenant_id=context.tenant_id,
        width=width, height=height, service=service, page_index=page_index, placement_manifest=placement,
        system_furniture=system_furniture)
    envelope = dict(schemaVersion="svg-slide-assets/v1", canonicalVersion="svg-static/v2",
        sourceManifest=source_pointer, screenPlacement=pointer.model_dump(mode="json", by_alias=True),
        sourcePageIndex=page_index, slideRevision=revision)
    return envelope, materialized


async def preview_screen_placement(session, service, *, presentation, task, manifest, source_pointer,
                                   svg, page_index, candidates=None, width, height, system_furniture=None):
    """Use the preview's live operation claim with the existing fenced asset writer."""
    from sqlalchemy import or_, select
    from models.sql.workspace import WorkspaceOperation
    from services.artifact_store import _locked_current_operation
    from services.provider_usage_instrumentation import _PUBLIC_OPERATION_FENCE
    from services.svg_asset_persistence import load_placement_manifest_pointer
    from services.workspace_operation_principal import PRINCIPAL_TENANT_PAYLOAD_KEY
    from utils.datetime_utils import get_current_utc_datetime
    from utils.owner_context import get_current_owner_id, get_current_tenant_id

    owner, tenant = get_current_owner_id(), get_current_tenant_id()
    fence = _PUBLIC_OPERATION_FENCE.get()
    if (owner is None or not tenant or owner != presentation.owner_id or task.owner_id != owner
            or fence is None or not fence.attempt_token or fence.fencing_token is None
            or task.id != f"workspace-page-preview-{fence.operation_id}"):
        raise ValueError("svg_asset_preview_fence_required")
    now = get_current_utc_datetime()
    operation = await session.scalar(select(WorkspaceOperation).where(
        WorkspaceOperation.id == fence.operation_id, WorkspaceOperation.owner_id == owner,
        WorkspaceOperation.presentation_id == presentation.id,
        WorkspaceOperation.kind == "slide.regenerate.preview", WorkspaceOperation.state == "running",
        WorkspaceOperation.attempt_token == fence.attempt_token,
        WorkspaceOperation.fencing_token == fence.fencing_token,
        WorkspaceOperation.expected_revision == presentation.revision,
        WorkspaceOperation.cancel_requested_at.is_(None), WorkspaceOperation.lease_expires_at > now,
        or_(WorkspaceOperation.deadline_at.is_(None), WorkspaceOperation.deadline_at > now)
    ).execution_options(populate_existing=True))
    payload = operation.request_payload if operation is not None else {}
    target = payload.get("context") or {}
    if (operation is None or payload.get(PRINCIPAL_TENANT_PAYLOAD_KEY) != tenant
            or type(target.get("slide_index")) is not int or target["slide_index"] != page_index
            or target.get("mode", "author") != "author"):
        raise ValueError("svg_asset_preview_fence_lost")
    context = SvgPublicationContext(operation_id=operation.id, owner_id=owner, tenant_id=tenant,
        attempt_number=operation.attempt_number, attempt_token=fence.attempt_token,
        fencing_token=fence.fencing_token)
    # Preview already has a generation admission; its own attempt, never the
    # completed source generation job's attempt, owns these immutable artifacts.
    if await _locked_current_operation(session, **context.fence()) is None:
        raise ValueError("svg_asset_preview_fence_lost")
    original = await load_source_manifest_pointer(session, service, pointer=source_pointer,
        owner_id=owner, tenant_id=tenant)
    if (original != manifest or manifest.presentation_id != presentation.id
            or manifest.source_revision > presentation.revision):
        raise ValueError("svg_asset_preview_source_mismatch")
    offered = next((set(page.slot_ids) for page in manifest.offered_pages if page.page_index == page_index), None)
    if offered is None:
        raise ValueError("svg_asset_preview_source_mismatch")
    from pathlib import Path
    from tempfile import TemporaryDirectory
    from types import SimpleNamespace
    from services.svg_export_assets import _load_original_bytes

    # The existing original-asset loader proves owned canonical bytes. Temporary
    # candidates only bridge its bytes to the unchanged generation writer.
    with TemporaryDirectory(prefix="svg-preview-source-") as temporary:
        if candidates is None:
            candidates = {}
            for slot in manifest.slots:
                if slot.slot_id not in offered:
                    continue
                payload = await _load_original_bytes(slot, session=session,
                    owner_id=owner, tenant_id=tenant)
                path = Path(temporary) / slot.source_sha256
                path.write_bytes(payload)
                candidates[slot.slot_id] = SimpleNamespace(path=path, digest=slot.source_sha256)
        if any(slot.slot_id not in candidates
                or candidates[slot.slot_id].digest.removeprefix("sha256:") != slot.source_sha256
                for slot in manifest.slots if slot.slot_id in offered):
            raise ValueError("svg_asset_preview_source_mismatch")
        envelope, materialized = await screen_placement(session, service, context=context,
            revision=presentation.revision + 1, manifest=manifest, source_pointer=source_pointer,
            svg=svg, page_index=page_index, candidates=candidates, width=width, height=height,
            system_furniture=system_furniture)
    placement = await load_placement_manifest_pointer(session, service,
        pointer=envelope["screenPlacement"], owner_id=owner, tenant_id=tenant)
    return envelope, materialized, placement


async def _verify_inherited_source_manifest(session, manifest, pointer, *, context, presentation_id, operation_id,
                                            _episode_proofs=None):
    from models.sql.workspace import WorkspaceOperation
    from models.sql.presentation import PresentationModel
    from services.svg_timeout_repurchase import verify_append_only_child_lineage
    from services.svg_cached_author_render_lineage import (
        REVISIONS as CACHED_AUTHOR_RENDER_REVISIONS, verify_child_lineage,
    )
    from utils.hashing import canonical_json_sha256
    if operation_id is None:
        raise ValueError("svg_asset_source_revision_conflict")
    operation = await session.get(WorkspaceOperation, operation_id)
    if operation is None or operation.presentation_id != presentation_id:
        raise ValueError("svg_asset_source_revision_conflict")
    partial_manifest = None
    if operation.request_payload.get("recovery_revision") == "svg-partial-recovery/v1":
        from models.sql.presentation_generation_job import PresentationGenerationJob
        from services.svg_partial_recovery import verify_episode, verify_prepared_episode
        from sqlalchemy import select

        job = await session.scalar(select(PresentationGenerationJob).where(
            PresentationGenerationJob.workspace_operation_id == operation.id))
        if job is None:
            raise ValueError("svg_asset_source_revision_conflict")
        if operation.state == "running" and job.state in {"running", "staging"}:
            partial_manifest = await verify_prepared_episode(session, operation, job)
        else:
            # Only a publication preparation passes its own proof holder.
            partial_manifest = await verify_episode(session, operation, job,
                require_current_code=operation.state not in {"completed", "succeeded"},
                **({"_retained_proofs": _episode_proofs} if _episode_proofs is not None else {}))
        asset_binding = partial_manifest["source_asset_binding"]
        binding = dict(presentation_id=partial_manifest["presentation_id"],
            presentation_revision=partial_manifest["presentation_revision"],
            owner_id=partial_manifest["owner_id"], tenant_id=partial_manifest["tenant_id"],
            source_manifest_presentation_id=asset_binding["presentation_id"],
            source_manifest_revision=asset_binding["source_revision"],
            source_manifest_digest=asset_binding["digest"],
            source_manifest_pointer_digest=canonical_json_sha256(asset_binding["pointer"]))
    elif operation.request_payload.get("recovery_revision") in CACHED_AUTHOR_RENDER_REVISIONS:
        cached_manifest, _ = await verify_child_lineage(session, operation)
        binding = {
            **cached_manifest["source_manifest_asset_binding"],
            "presentation_id": cached_manifest["presentation_id"],
            "presentation_revision": cached_manifest["presentation_revision"],
            "owner_id": cached_manifest["owner_id"],
            "tenant_id": cached_manifest["tenant_id"],
            "source_manifest_parent_revision": cached_manifest["presentation_revision"],
        }
    else:
        binding, _ = await verify_append_only_child_lineage(session, operation)
    parent = await session.get(PresentationModel, manifest.presentation_id)
    parent_revision_valid = parent is not None and parent.revision == binding.get(
        "source_manifest_parent_revision", binding["presentation_revision"])
    if partial_manifest is not None and parent is not None:
        parent_revision_valid = parent_revision_valid or (
            operation.state == "succeeded"
            and operation.expected_revision == partial_manifest["presentation_revision"]
            and type(operation.result_revision) is int
            and operation.result_revision == partial_manifest["presentation_revision"] + 1
            and parent.id == operation.presentation_id == presentation_id
            and parent.revision == operation.result_revision)
    if (parent is None or str(manifest.presentation_id) != binding.get("source_manifest_presentation_id", binding["presentation_id"])
        or manifest.source_revision != binding["source_manifest_revision"]
        or not parent_revision_valid
        or parent.owner_id != context.owner_id or str(context.owner_id) != binding["owner_id"]
        or str(context.tenant_id) != binding["tenant_id"]
        or manifest.digest != binding["source_manifest_digest"]
        or canonical_json_sha256(pointer) != binding["source_manifest_pointer_digest"]):
        raise ValueError("svg_asset_source_revision_conflict")
