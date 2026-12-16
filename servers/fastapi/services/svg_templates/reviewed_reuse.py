"""Reuse an unchanged published frame for an explicitly supplied authoring profile.

No new source render or visual approval is claimed. Reuse the approved images
and package, binding the verified extraction to the new analysis operation.
"""
from copy import deepcopy
import uuid

from sqlalchemy import select

from models.sql.svg_template import SvgTemplateVersion
from models.sql.workspace import WorkspaceOperation
from models.svg_template_frame import SvgTemplatePackage
from services.database import async_session_maker
from services.svg_templates.catalog import get_template, scoped
from services.svg_templates.frame_review import validate_frame_review
from services.svg_templates.lifecycle import _analysis_payload, _origin
from services.svg_templates.storage import load_material
from services.svg_templates.source_review import verify_source_review_assets
from services.svg_templates.retention import retain_artifacts
from services.svg_templates.supplied_authoring import project_registered_profile
from services.workspace_operation_handler_registry import WorkspaceOperationResult, WorkspaceOperationLeaseLost
from utils.datetime_utils import get_current_utc_datetime
from utils.hashing import canonical_json_bytes


async def reuse_reviewed_draft(context, payload):
    from services.svg_templates.registration import MAX_DRAFT_CHECKPOINT_BYTES
    pin = payload["reuse_reviewed_version"]
    async with async_session_maker() as session:
        source = await get_template(session, pin["template_id"])
        if source.archived:
            raise ValueError("svg_template_archived")
        version = await session.scalar(select(SvgTemplateVersion).where(
            SvgTemplateVersion.template_id == source.id, SvgTemplateVersion.revision == pin["revision"],
            SvgTemplateVersion.digest == pin["digest"], *scoped(SvgTemplateVersion)))
        if version is None or version.kind != "framed" or payload.get("authoring_profile") is None:
            raise ValueError("svg_template_review_reuse_invalid")
        expected = await _analysis_payload(session, source, version)
        for key in expected.keys() | {"fixed_glyph_preview", "font_substitutions"}:
            if key != "authoring_profile" and payload.get(key) != expected.get(key):
                raise ValueError("svg_template_review_reuse_changed")
        material = await load_material(session, version)
        package = SvgTemplatePackage.model_validate(material["package"])
        evidence = deepcopy(version.review_evidence)
        validate_frame_review(package, evidence,
                              selected_frame_ids=tuple(frame.frame_id for frame in package.frames))
        await verify_source_review_assets(session, evidence)
        original = await _origin(session, source, version)
        if original is None:
            raise ValueError("svg_template_registration_provenance_unavailable")
        extraction = None
        if "design_extraction" in evidence:
            from services.svg_templates.extraction.persistence import load_analysis

            record = evidence["design_extraction"]
            if not isinstance(record, dict):
                raise ValueError("svg_template_extraction_material_mismatch")
            extraction = await load_analysis(session, record, package, operation_id=original.id)
        elif expected.get("extraction_schema"):
            raise ValueError("svg_template_extraction_missing")
        profile = project_registered_profile(material["style_projection"], payload["authoring_profile"])
        result = {"package": deepcopy(material["package"]), "style_projection": profile,
                  "source_snapshot_id": str(version.source_snapshot_id), "review_evidence": evidence,
                  "source_previews": deepcopy((original.result or {}).get("source_previews", {})),
                  "representative_frame_id": payload.get("representative_frame_id"),
                  "registration_mode": payload["registration_mode"],
                  "review_reuse": {"source_pin": deepcopy(pin), "evidence_digest": evidence["digest"],
                                   "new_render_performed": False}}
        await context.raise_if_cancelled()
        claim = context.claim
        template = await get_template(session, payload["template_id"])
        if template.draft_operation_id != claim.operation_id:
            raise WorkspaceOperationLeaseLost()
        operation = await session.scalar(select(WorkspaceOperation).where(
            WorkspaceOperation.id == claim.operation_id, WorkspaceOperation.attempt_token == claim.attempt_token,
            WorkspaceOperation.fencing_token == claim.fencing_token, WorkspaceOperation.state == "running",
            WorkspaceOperation.lease_expires_at > get_current_utc_datetime()).with_for_update())
        if operation is None:
            raise WorkspaceOperationLeaseLost()
        artifact_ids = [entry[role]["artifact_id"] for entry in evidence["frames"]
                        for role in ("source_image_ref", "frame_image_ref")
                        if isinstance(entry.get(role), dict) and entry[role].get("artifact_id")]
        if extraction is not None:
            from services.svg_templates.extraction.persistence import attach_record, store_analysis

            # Publication and generation both verify the new package's operation.
            rebound = await store_analysis(session, extraction, claim.operation_id)
            attach_record(evidence, rebound)
            result["review_reuse"].update(source_evidence_digest=version.review_evidence["digest"],
                                          evidence_digest=evidence["digest"])
            artifact_ids.append(rebound["artifact"]["artifactId"])
        if len(canonical_json_bytes(result)) > MAX_DRAFT_CHECKPOINT_BYTES:
            raise ValueError("svg_template_checkpoint_size_limit")
        await retain_artifacts(session, template_id=template.id, artifact_ids=artifact_ids)
        operation.result = result
        template.registration_state = "review-required"
        await session.commit()
        return WorkspaceOperationResult(payload=result)
