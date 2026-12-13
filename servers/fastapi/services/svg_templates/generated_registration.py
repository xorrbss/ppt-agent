"""One paid style generation per scoped request, then retained-source replays only."""
from __future__ import annotations

from uuid import NAMESPACE_URL, UUID, uuid5

from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError

from models.sql.svg_template import SvgTemplate
from models.sql.workspace import WorkspaceOperation, get_workspace_owner_scope
from services.assets import AssetGatewayError
from services.references import ReferenceProviderError
from services.svg_templates.availability import require_new_template_admission
from services.svg_templates.catalog import principal, scoped, template_card
from services.svg_templates.design_instructions import freeze_design_instructions
from services.svg_templates.generated_source import load_generated_profile, persist_generated_source
from services.workspace_operation_handler_registry import WorkspaceOperationLeaseLost, WorkspaceOperationResult
from services.workspace_service import workspace_idempotency_hash
from utils.datetime_utils import get_current_utc_datetime
from utils.hashing import canonical_json_digest


_KIND = "svg.template.analyze"
_INVALID = "svg_template_generated_source_mismatch"


def _operation_scope():
    owner, tenant = principal()
    return (WorkspaceOperation.owner_id == owner, WorkspaceOperation.owner_scope == get_workspace_owner_scope(),
            WorkspaceOperation.kind == _KIND,
            WorkspaceOperation.request_payload["principal_tenant_id"].as_string() == tenant)


async def register_generated_style(session, *, name: str, prompt: str, request_id: UUID):
    from services.svg_templates.registration import new_operation

    require_new_template_admission()
    owner, tenant = principal()
    # Bootstrap deduplicates within a presentation. Claim this primary key
    # before creating a presentation so concurrent first submissions serialize.
    template_id = uuid5(NAMESPACE_URL, canonical_json_digest(
        ["svg.generate-style/v1", str(owner), tenant, str(request_id)]))
    key = str(template_id)
    payload = {"template_id": key, "generated_source": True, "generation_prompt": prompt,
               "registration_mode": "style-only", "expected_head_revision": 0}
    target = select(SvgTemplate).where(SvgTemplate.id == template_id, *scoped(SvgTemplate))
    template = await session.scalar(target)
    if template is None:
        template = SvgTemplate(id=template_id, owner_id=owner, tenant_id=tenant, kind="style", name=name)
        session.add(template)
        try:
            await session.flush()
        except IntegrityError:
            await session.rollback()
            template = await session.scalar(target)
            if template is None:
                raise
        else:
            try:
                _, operation = await new_operation(session, kind=_KIND, name=name, payload=payload,
                                                   idempotency_key=key)
                template.draft_operation_id = operation.id
                response = {"template": template_card(template), "operationId": str(operation.id)}
                await session.commit()
                return response
            except BaseException:
                await session.rollback()
                raise

    operation = await session.scalar(select(WorkspaceOperation).where(
        *_operation_scope(), WorkspaceOperation.idempotency_key_hash == workspace_idempotency_hash(key),
        WorkspaceOperation.request_payload["generation_settings"]["svg_template_registration"]
        ["template_id"].as_string() == key))
    if (template.archived or operation is None or operation.request_payload.get("prompt") != name
            or operation.request_payload["generation_settings"]["svg_template_registration"] != payload):
        raise HTTPException(409, "svg_template_generated_request_conflict")
    return {"template": template_card(template), "operationId": str(operation.id)}


def _check_payload(template, payload):
    initial = "generation_prompt" in payload
    allowed = {"template_id", "registration_mode", "expected_head_revision", "generated_source"}
    allowed |= ({"generation_prompt"} if initial else
                {"source_snapshot_id", "design_instructions", "frame_reviews", "representative_frame_id"})
    if (payload.get("generated_source") is not True or payload.get("registration_mode") != "style-only"
            or payload.get("template_id") != str(template.id) or template.kind != "style"
            or type(payload.get("expected_head_revision")) is not int or set(payload) - allowed
            or initial == ("source_snapshot_id" in payload)
            or payload.get("frame_reviews") or payload.get("representative_frame_id") is not None):
        raise ValueError(_INVALID)
    if initial:
        prompt = payload["generation_prompt"]
        if (payload.get("expected_head_revision") != 0
                or not isinstance(prompt, str) or not 4 <= len(prompt.strip()) <= 2000):
            raise ValueError(_INVALID)


async def _profile(session, *, template, payload, snapshot_id, version_id=None):
    profile = await load_generated_profile(session, template_id=template.id, snapshot_id=snapshot_id,
                                           version_id=version_id)
    # A reviewed edit is an overlay. Never accept a replacement source,
    # palette, font, or generated instruction from the request.
    override = payload.get("design_instructions")
    if override is not None:
        if not isinstance(override, dict) or override.get("source") != "user":
            raise ValueError(_INVALID)
        profile = freeze_design_instructions(profile, override)
    return profile


def is_generated_registration(payload, result):
    profile = result.get("style_projection") or {}
    return ("generated_source" in payload or "generation_prompt" in payload or "generated_source" in result
            or (profile.get("provenance") or {}).get("source_format") == "generated")


async def verify_generated_draft(session, *, template, payload, result, version=None):
    try:
        return await _verify_generated_draft(session, template=template, payload=payload,
                                             result=result, version=version)
    except (ValueError, AssetGatewayError, ReferenceProviderError) as error:
        raise HTTPException(409, _INVALID) from error


async def _verify_generated_draft(session, *, template, payload, result, version):
    _check_payload(template, payload)
    if (result.get("generated_source") is not True or result.get("registration_mode") != "style-only"
            or result.get("package") != {} or result.get("review_evidence") != {}
            or result.get("source_previews") != {} or result.get("representative_frame_id") is not None):
        raise ValueError(_INVALID)
    try:
        snapshot_id = UUID(result["source_snapshot_id"])
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise ValueError(_INVALID) from error
    if ("source_snapshot_id" in payload and payload["source_snapshot_id"] != str(snapshot_id)
            or version is not None and version.source_snapshot_id != snapshot_id):
        raise ValueError(_INVALID)
    profile = await _profile(session, template=template, payload=payload, snapshot_id=snapshot_id,
                             version_id=version.id if version is not None else None)
    if profile != result.get("style_projection"):
        raise ValueError(_INVALID)
    if version is not None:
        # persist_material keeps full references in the artifact only.
        summary = {key: value for key, value in profile.items() if key != "references"}
        if (summary != version.style_projection or version.kind != "style"
                or version.revision != payload["expected_head_revision"] + 1):
            raise ValueError(_INVALID)
    # A revision can replay retained bytes only, never the paid prompt.
    retained = {"registration_mode": "style-only", "generated_source": True,
                "source_snapshot_id": str(snapshot_id), "template_id": str(template.id)}
    if "design_instructions" in payload:
        retained["design_instructions"] = payload["design_instructions"]
    return retained


async def _live_operation(session, claim, template, payload, *, lock=False):
    now = get_current_utc_datetime()
    owner, tenant = principal()
    if (claim.kind != _KIND or claim.owner_id != owner or claim.owner_scope != get_workspace_owner_scope()
            or claim.request_payload.get("principal_tenant_id") != tenant):
        raise WorkspaceOperationLeaseLost()
    query = select(WorkspaceOperation).where(
        *_operation_scope(), WorkspaceOperation.id == claim.operation_id,
        WorkspaceOperation.attempt_token == claim.attempt_token, WorkspaceOperation.fencing_token == claim.fencing_token,
        WorkspaceOperation.state == "running", WorkspaceOperation.cancel_requested_at.is_(None),
        WorkspaceOperation.lease_expires_at > now,
        or_(WorkspaceOperation.deadline_at.is_(None), WorkspaceOperation.deadline_at > now),
        WorkspaceOperation.attempt_number == 1, WorkspaceOperation.max_attempts == 1,
        WorkspaceOperation.retry_of_operation_id.is_(None))
    target = select(SvgTemplate.id).where(
        SvgTemplate.id == template.id, *scoped(SvgTemplate), SvgTemplate.archived.is_(False),
        SvgTemplate.kind == "style", SvgTemplate.draft_operation_id == claim.operation_id,
        SvgTemplate.head_revision == payload["expected_head_revision"])
    if lock:
        query, target = query.with_for_update(), target.with_for_update()
    operation = await session.scalar(query.execution_options(populate_existing=True))
    if (operation is None or operation.request_payload.get("generation_settings", {}).get(
            "svg_template_registration") != payload or await session.scalar(target) is None):
        raise WorkspaceOperationLeaseLost()
    return operation


async def analyze_generated_style(session, *, context, template, payload):
    _check_payload(template, payload)
    claim = context.claim
    live = await _live_operation(session, claim, template, payload)
    await context.raise_if_cancelled()
    copied_path = None
    try:
        if "generation_prompt" in payload:
            if live.idempotency_key_hash != workspace_idempotency_hash(str(template.id)) or live.result:
                raise ValueError(_INVALID)
            from services.svg_templates.skill_extraction.generate import generate_style_design
            design = await generate_style_design(session=session, operation_id=claim.operation_id,
                                                  prompt=payload["generation_prompt"])
            await context.raise_if_cancelled()
            snapshot_id, copied_path = await persist_generated_source(session, template_id=template.id, design=design)
        else:
            snapshot_id = UUID(payload["source_snapshot_id"])
        profile = await _profile(session, template=template, payload=payload, snapshot_id=snapshot_id)
        result = {"generated_source": True, "registration_mode": "style-only", "package": {},
                  "source_snapshot_id": str(snapshot_id), "style_projection": profile,
                  "source_previews": {}, "review_evidence": {}, "representative_frame_id": None}
        await context.raise_if_cancelled()
        live = await _live_operation(session, claim, template, payload, lock=True)
        live.result = result
        template.registration_state = "review-required"
        await session.commit()
    except BaseException:
        await session.rollback()
        if copied_path is not None:
            copied_path.unlink(missing_ok=True)
        raise
    return WorkspaceOperationResult(payload=result)
