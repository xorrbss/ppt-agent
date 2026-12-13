"""Scoped catalogue metadata changes and immutable published-template revisions."""
from __future__ import annotations

from copy import deepcopy
import uuid

from fastapi import HTTPException
from sqlalchemy import select, update

from models.sql.svg_template import SvgTemplate, SvgTemplateAssetBinding, SvgTemplateVersion
from models.sql.workspace import WorkspaceOperation
from services.references import admit_reference_snapshot
from services.svg_templates.availability import require_new_template_admission
from services.svg_templates.catalog import get_template, principal, scoped, template_card
from services.svg_templates.registration import frame_reviews_wire, new_operation, revised_registration_payload
from services.svg_templates.storage import load_material


def _name(value: str) -> str:
    value = value.strip()
    if not value or len(value) > 160:
        raise HTTPException(422, "svg_template_name_invalid")
    return value


async def _head(session, template):
    version = await session.scalar(select(SvgTemplateVersion).where(
        SvgTemplateVersion.template_id == template.id,
        SvgTemplateVersion.revision == template.head_revision, *scoped(SvgTemplateVersion)))
    if version is None:
        raise HTTPException(409, "svg_template_published_version_required")
    return version


async def _origin(session, template, version):
    """Find the scoped analysis that produced this immutable publication."""
    reference = version.package.get("artifact_ref", {})
    try:
        operation_id = uuid.UUID(str(reference.get("createdByOperationId", "")))
    except ValueError:
        return None
    owner, tenant = principal()
    operation = await session.scalar(select(WorkspaceOperation).where(
        WorkspaceOperation.id == operation_id, WorkspaceOperation.owner_id == owner,
        WorkspaceOperation.kind == "svg.template.analyze",
        WorkspaceOperation.request_payload["principal_tenant_id"].as_string() == tenant))
    if operation is None or operation.state != "succeeded":
        return None
    payload = operation.request_payload.get("generation_settings", {}).get("svg_template_registration", {})
    result = operation.result or {}
    if (payload.get("template_id") != str(template.id)
            or payload.get("source_snapshot_id") != str(version.source_snapshot_id)
            or result.get("source_snapshot_id") != str(version.source_snapshot_id)):
        return None
    return operation


async def published_detail(session, template_id) -> dict:
    template = await get_template(session, template_id)
    version = await _head(session, template)
    material = await load_material(session, version)
    package = material["package"]
    operation = await _origin(session, template, version)
    payload = (operation.request_payload.get("generation_settings", {}).get("svg_template_registration", {})
               if operation else {})
    frame_ids = {frame["frame_id"] for frame in package.get("frames", [])}
    preview_keys = frame_ids | {"frame:" + item for item in frame_ids}
    preview_keys.update(str(frame["source_page"]) for frame in package.get("frames", []))
    previews = (operation.result or {}).get("source_previews", {}) if operation else {}
    return {"template": template_card(template, version), "package": deepcopy(package),
            "reviewEvidence": deepcopy(version.review_evidence),
            "source_previews": {key: value for key, value in previews.items() if key in preview_keys},
            "frameReviews": frame_reviews_wire({key: value for key, value in payload.get("frame_reviews", {}).items()
                                               if key in frame_ids}),
            "representativeFrameId": payload.get("representative_frame_id"),
            "fontSubstitutions": [{"sourceFamily": item["source_family"], "targetFamily": item["target_family"],
                                   "targetWeight": item["target_weight"]}
                                  for item in payload.get("font_substitutions", [])]}


def _require_head(template, expected_head_revision):
    if template.archived or template.head_revision != expected_head_revision:
        raise HTTPException(409, "svg_template_head_conflict")


async def _available_draft(session, template):
    if template.draft_operation_id is None:
        return
    owner, tenant = principal()
    previous = await session.scalar(select(WorkspaceOperation).where(
        WorkspaceOperation.id == template.draft_operation_id, WorkspaceOperation.owner_id == owner,
        WorkspaceOperation.request_payload["principal_tenant_id"].as_string() == tenant))
    if previous is None or previous.state not in {"failed", "cancelled"}:
        raise HTTPException(409, "svg_template_draft_conflict")


async def _analysis_payload(session, source, version):
    # Preserve extraction selectors and the reviewed mappings exactly. In
    # particular, do not guess native/glyph flags from rendered furniture.
    origin = await _origin(session, source, version)
    if origin is None:
        raise HTTPException(409, "svg_template_registration_provenance_unavailable")
    await admit_reference_snapshot(session, snapshot_id=version.source_snapshot_id)
    original = origin.request_payload["generation_settings"]["svg_template_registration"]
    keys = {"registration_mode", "native_fixed_text_layout", "fixed_glyph_preview", "source_pages",
            "font_substitutions", "frame_reviews", "representative_frame_id", "authoring_profile"}
    payload = {key: deepcopy(value) for key, value in original.items() if key in keys}
    if payload.get("registration_mode") not in {"framed", "style-only"}:
        raise HTTPException(409, "svg_template_registration_provenance_unavailable")
    # A style-only publication stays a style rather than silently becoming framed.
    if version.kind == "style":
        payload = {"registration_mode": "style-only"}
    else:
        package = (await load_material(session, version))["package"]
        # Previously unselected source pages must not reappear in an edit/clone.
        payload["source_pages"] = sorted({frame["source_page"] + 1 for frame in package.get("frames", [])})
        if not payload["source_pages"]:
            raise HTTPException(409, "svg_template_registration_provenance_unavailable")
        known = {frame["frame_id"] for frame in package["frames"]}
        payload["frame_reviews"] = {key: value for key, value in payload.get("frame_reviews", {}).items()
                                   if key in known}
    payload["source_snapshot_id"] = str(version.source_snapshot_id)
    return payload


async def _retain_source(session, *, source, version, target):
    owner, tenant = principal()
    rows = (await session.scalars(select(SvgTemplateAssetBinding).where(
        SvgTemplateAssetBinding.template_id == source.id,
        SvgTemplateAssetBinding.version_id == version.id,
        SvgTemplateAssetBinding.snapshot_id == version.source_snapshot_id,
        SvgTemplateAssetBinding.asset_id.is_not(None), *scoped(SvgTemplateAssetBinding)))).all()
    if not rows:
        raise HTTPException(409, "svg_template_source_retention_missing")
    for binding in rows:
        existing = await session.scalar(select(SvgTemplateAssetBinding.id).where(
            SvgTemplateAssetBinding.template_id == target.id,
            SvgTemplateAssetBinding.version_id.is_(None),
            SvgTemplateAssetBinding.snapshot_id == version.source_snapshot_id,
            SvgTemplateAssetBinding.asset_id == binding.asset_id, *scoped(SvgTemplateAssetBinding)))
        if existing is None:
            session.add(SvgTemplateAssetBinding(template_id=target.id, owner_id=owner, tenant_id=tenant,
                asset_id=binding.asset_id, snapshot_id=binding.snapshot_id, binding=deepcopy(binding.binding)))


async def _start_analysis(session, *, source, version, target, payload, name, expected_head_revision):
    prior_draft = target.draft_operation_id
    payload.update(template_id=str(target.id), expected_head_revision=expected_head_revision)
    await _retain_source(session, source=source, version=version, target=target)
    conversation, operation = await new_operation(session, kind="svg.template.analyze", payload=payload, name=name)
    changed = (await session.execute(update(SvgTemplate).where(
        SvgTemplate.id == target.id, *scoped(SvgTemplate), SvgTemplate.head_revision == expected_head_revision,
        SvgTemplate.draft_operation_id == prior_draft, SvgTemplate.archived.is_(False)).values(
            name=name, draft_operation_id=operation.id, registration_state="analyzing").returning(
                SvgTemplate.id))).scalar_one_or_none()
    if changed is None:
        raise HTTPException(409, "svg_template_draft_conflict")
    await session.commit()
    await session.refresh(target)
    return {"template": template_card(target, version if target.id == source.id else None),
            "operationId": str(operation.id), "conversationId": str(conversation.id),
            "presentationId": str(operation.presentation_id), "registrationState": "analyzing"}


async def update_template(session, *, template_id, expected_head_revision, name=None,
                          frame_reviews=None, representative_frame_id=None, font_substitutions=None):
    """Rename metadata, or admit a separately reviewed immutable next revision."""
    require_new_template_admission()
    template = await get_template(session, template_id)
    _require_head(template, expected_head_revision)
    revised_name = _name(name) if name is not None else template.name
    has_review = frame_reviews is not None or representative_frame_id is not None or font_substitutions is not None
    if name is None and not has_review:
        raise HTTPException(422, "svg_template_update_required")
    if not has_review:
        changed = (await session.execute(update(SvgTemplate).where(
            SvgTemplate.id == template.id, *scoped(SvgTemplate),
            SvgTemplate.head_revision == expected_head_revision, SvgTemplate.archived.is_(False)).values(
                name=revised_name).returning(SvgTemplate.id))).scalar_one_or_none()
        if changed is None:
            raise HTTPException(409, "svg_template_head_conflict")
        await session.commit()
        await session.refresh(template)
        version = await _head(session, template) if template.head_revision else None
        return {"template": template_card(template, version)}
    await _available_draft(session, template)
    version = await _head(session, template)
    payload = await _analysis_payload(session, template, version)
    package = (await load_material(session, version))["package"]
    known = {frame["frame_id"] for frame in package.get("frames", [])}
    if (not set(frame_reviews or {}).issubset(known)
            or representative_frame_id is not None and representative_frame_id not in known
            or version.kind != "framed" and (frame_reviews or representative_frame_id is not None)):
        raise HTTPException(422, "svg_template_frame_selection_invalid")
    payload = revised_registration_payload(payload, frame_reviews=frame_reviews or {},
        expected_head_revision=expected_head_revision, representative_frame_id=representative_frame_id,
        font_substitutions=font_substitutions)
    try:
        return await _start_analysis(session, source=template, version=version, target=template,
            payload=payload, name=revised_name, expected_head_revision=expected_head_revision)
    except Exception:
        await session.rollback()
        raise


async def clone_template(session, *, template_id, name, expected_head_revision, authoring_profile=None):
    """Reanalyse retained source under a new identity; publication needs review."""
    require_new_template_admission()
    source = await get_template(session, template_id)
    _require_head(source, expected_head_revision)
    version = await _head(session, source)
    payload = await _analysis_payload(session, source, version)
    if authoring_profile is not None:
        from models.svg_template_authoring import SvgTemplateAuthoringProfile
        payload["authoring_profile"] = SvgTemplateAuthoringProfile.model_validate(authoring_profile).model_dump()
        payload["reuse_reviewed_version"] = {"template_id": str(source.id), "revision": version.revision,
                                             "digest": version.digest}
    owner, tenant = principal()
    target = SvgTemplate(owner_id=owner, tenant_id=tenant, name=_name(name), kind=version.kind)
    try:
        # Lock the source head against an archive/publication racing admission.
        current = await session.scalar(select(SvgTemplate).where(
            SvgTemplate.id == source.id, *scoped(SvgTemplate),
            SvgTemplate.head_revision == expected_head_revision, SvgTemplate.archived.is_(False)).with_for_update())
        if current is None:
            raise HTTPException(409, "svg_template_head_conflict")
        session.add(target)
        await session.flush()
        return await _start_analysis(session, source=source, version=version, target=target,
            payload=payload, name=target.name, expected_head_revision=0)
    except Exception:
        await session.rollback()
        raise


async def delete_template(session, *, template_id, expected_head_revision):
    """Hide a catalogue entry while keeping all existing deck pins usable."""
    template = await get_template(session, template_id)
    if template.head_revision != expected_head_revision:
        raise HTTPException(409, "svg_template_head_conflict")
    changed = (await session.execute(update(SvgTemplate).where(
        SvgTemplate.id == template.id, *scoped(SvgTemplate),
        SvgTemplate.head_revision == expected_head_revision).values(archived=True).returning(
            SvgTemplate.id))).scalar_one_or_none()
    if changed is None:
        raise HTTPException(409, "svg_template_head_conflict")
    await session.commit()
    await session.refresh(template)
    version = await _head(session, template) if template.head_revision else None
    return {"template": template_card(template, version), "registrationState": "archived"}
