"""Path-free, version-pinned SVG template catalogue and registration API."""
from __future__ import annotations

from typing import Literal
import base64
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select, update

from models.svg_template_pin import TemplatePin
from models.sql.svg_template import SvgTemplate, SvgTemplateVersion
from models.sql.workspace import WorkspaceOperation
from services.database import get_async_session
from services.references import ReferenceProviderError
from services.assets import AssetGatewayError
from services.artifact_store import ArtifactStoreError
from services.svg_templates.catalog import (capability, list_templates, get_template, principal, scoped,
                                           template_card, resolve_template_selection)
from services.svg_templates.registration import register_template, draft_detail, publish_template, new_operation, revise_draft
from services.svg_templates.availability import user_templates_enabled, require_new_template_admission
from models.svg_template_frame import FrameRect, SvgTemplateHeaderField, SvgTemplateCleanupSelection
from services.workspace_service import WorkspaceServiceError
from services.svg_templates.design_instructions import DesignInstructions
from services.svg_templates.skill_extraction.improvement import AiImprove

SVG_TEMPLATES_ROUTER = APIRouter(prefix="/svg-templates/v1", tags=["SVG Templates"])


class Wire(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class FontSubstitution(Wire):
    """An explicit, recorded replacement for a source font the server cannot use."""
    source_family: str = Field(alias="sourceFamily", min_length=1, max_length=128)
    target_family: str = Field(alias="targetFamily", min_length=1, max_length=128)
    target_weight: int = Field(alias="targetWeight", ge=100, le=900)


from models.svg_template_authoring import SvgTemplateAuthoringProfile


class SubmittedDesignInstructions(DesignInstructions):
    # Improvement provenance belongs to the server-side clone operation.
    source: Literal["user", "extracted"] = "user"


class RegistrationRequest(Wire):
    authoring_profile: SvgTemplateAuthoringProfile | None = Field(default=None, alias="authoringProfile")
    name: str = Field(min_length=1, max_length=160)
    reference_snapshot_id: uuid.UUID = Field(alias="referenceSnapshotId")
    registration_mode: Literal["framed", "style-only"] = Field(default="framed", alias="registrationMode")
    template_id: uuid.UUID | None = Field(default=None, alias="templateId")
    expected_head_revision: int = Field(default=0, ge=0, alias="expectedHeadRevision")
    conversation_id: uuid.UUID | None = Field(default=None, alias="conversationId")
    native_fixed_text_layout: bool = Field(default=False, alias="nativeFixedTextLayout", strict=True)
    fixed_glyph_preview: bool = Field(default=False, alias="fixedGlyphPreview", strict=True)
    # 1-based source pages to analyse; omitted: page 1 plus the first page of each layout.
    source_pages: list[int] | None = Field(default=None, alias="sourcePages", min_length=1, max_length=100)
    font_substitutions: list[FontSubstitution] | None = Field(default=None, alias="fontSubstitutions",
                                                              max_length=32)
    design_instructions: SubmittedDesignInstructions | None = Field(default=None, alias="designInstructions")
    extract_design_skill: bool = Field(default=False, alias="extractDesignSkill", strict=True)
    skill_provider: Literal["codex"] | None = Field(default=None, alias="skillProvider")
    optimize_design: bool | None = Field(default=None, alias="optimizeDesign", strict=True)

    @model_validator(mode="after")
    def validate_fixed_glyph_selector(self):
        if self.skill_provider is not None and not self.extract_design_skill:
            raise ValueError("svg_design_skill_registration_conflict")
        if self.optimize_design is not None and self.registration_mode != "framed":
            raise ValueError("svg_template_design_optimization_requires_frame")
        if self.extract_design_skill and (
            self.design_instructions is not None or self.registration_mode != "framed"
            or self.template_id is not None
        ):
            raise ValueError("svg_design_skill_registration_conflict")
        if self.fixed_glyph_preview and (self.registration_mode != "framed" or not self.native_fixed_text_layout):
            raise ValueError("svg_template_fixed_glyph_selector_invalid")
        return self

    @field_validator("name")
    @classmethod
    def validate_name(cls, value):
        value = value.strip()
        if not value:
            raise ValueError("template name must not be blank")
        return value


class GenerateStyleRequest(Wire):
    name: str = Field(min_length=1, max_length=60, strict=True)
    prompt: str = Field(min_length=4, max_length=2000, strict=True)
    request_id: uuid.UUID = Field(alias="requestId")

    @field_validator("name", "prompt")
    @classmethod
    def validate_text(cls, value, info):
        value = value.strip()
        if len(value) < (4 if info.field_name == "prompt" else 1) or "\x00" in value:
            raise ValueError("svg_template_generated_input_invalid")
        return value


class DesignPreviewRequest(Wire):
    template_pin: TemplatePin = Field(alias="templatePin")
    content: str = Field(min_length=1, max_length=65536)

    @field_validator("content")
    @classmethod
    def require_content(cls, value: str) -> str:
        if not value.strip() or any(0xD800 <= ord(c) <= 0xDFFF for c in value):
            raise ValueError("svg_template_preview_content_invalid")
        return value


class DesignPreviewResponse(Wire):
    template_pin: TemplatePin = Field(alias="templatePin")
    state: Literal["ready", "review"]
    scope: Literal["page", "component", "none"]
    reason_code: str | None = Field(default=None, alias="reasonCode")
    preview_url: str | None = Field(default=None, alias="previewUrl")
    selection_digest: str | None = Field(default=None, alias="selectionDigest")
    guidance_revision: str | None = Field(default=None, alias="guidanceRevision")
    frame_id: str | None = Field(default=None, alias="frameId")
    page_digest: str | None = Field(default=None, alias="pageDigest")
    layout_digest: str | None = Field(default=None, alias="layoutDigest")
    pattern: str | None = None
    automatic_fields: list[str] | None = Field(default=None, alias="automaticFields")


class CapabilityRequest(Wire):
    template_pin: TemplatePin = Field(alias="templatePin")
    mode: Literal["free-design", "template-redesign"]
    canvas: dict
    source_mode: str | None = Field(default=None, alias="sourceMode")
    has_company_master: bool = Field(default=False, alias="hasCompanyMaster")
    has_common_title_design: bool = Field(default=False, alias="hasCommonTitleDesign")


class PublicationRequest(Wire):
    operation_id: uuid.UUID = Field(alias="operationId")
    expected_head_revision: int = Field(ge=0, alias="expectedHeadRevision")
    selected_frame_ids: list[str] = Field(default_factory=list, alias="selectedFrameIds", max_length=200)
    confirm_review: bool = Field(alias="confirmReview")
    style_only: bool = Field(default=False, alias="styleOnly")


class PreparationRequest(Wire):
    template_pin: TemplatePin = Field(alias="templatePin")
    canvas: dict
    frame_ids: list[str] = Field(default_factory=list, alias="frameIds", max_length=200)


class FrameReview(Wire):
    frame_id: str = Field(alias="frameId", min_length=1, max_length=128)
    fixed_shape_ids: list[str] = Field(alias="fixedShapeIds", max_length=500)
    body_region: FrameRect = Field(alias="bodyRegion")
    role: Literal["cover", "contents", "section", "body", "ending"] = "body"
    header_fields: dict[str, SvgTemplateHeaderField] = Field(default_factory=dict, alias="headerFields", max_length=100)
    shared_body_header: bool = Field(default=False, alias="sharedBodyHeader", strict=True)
    cleanup_removals: list[SvgTemplateCleanupSelection] | None = Field(default=None, alias="cleanupRemovals", max_length=500)


class DraftRevisionRequest(Wire):
    skill_provider: Literal["codex"] | None = Field(default=None, alias="skillProvider")
    authoring_profile: SvgTemplateAuthoringProfile | None = Field(default=None, alias="authoringProfile")
    operation_id: uuid.UUID = Field(alias="operationId")
    expected_head_revision: int = Field(alias="expectedHeadRevision", ge=0)
    frame_reviews: list[FrameReview] = Field(alias="frameReviews", default_factory=list, max_length=200)
    representative_frame_id: str | None = Field(alias="representativeFrameId", default=None)
    #: Replaces the draft's explicit font substitutions; omitted keeps them.
    font_substitutions: list[FontSubstitution] | None = Field(default=None, alias="fontSubstitutions",
                                                              max_length=32)
    design_instructions: SubmittedDesignInstructions | None = Field(default=None, alias="designInstructions")


class TemplateUpdateRequest(Wire):
    expected_head_revision: int = Field(alias="expectedHeadRevision", ge=0)
    name: str | None = Field(default=None, min_length=1, max_length=160)
    frame_reviews: list[FrameReview] | None = Field(default=None, alias="frameReviews", max_length=200)
    representative_frame_id: str | None = Field(default=None, alias="representativeFrameId", min_length=1, max_length=128)
    font_substitutions: list[FontSubstitution] | None = Field(default=None, alias="fontSubstitutions", max_length=32)
    design_instructions: SubmittedDesignInstructions | None = Field(default=None, alias="designInstructions")

    @model_validator(mode="after")
    def validate_review_ids(self):
        reviews = self.frame_reviews or []
        if len({item.frame_id for item in reviews}) != len(reviews):
            raise ValueError("svg_template_duplicate_frame_review")
        return self


class TemplateCloneRequest(Wire):
    authoring_profile: SvgTemplateAuthoringProfile | None = Field(default=None, alias="authoringProfile")
    expected_head_revision: int = Field(alias="expectedHeadRevision", ge=1)
    name: str = Field(min_length=1, max_length=160)
    ai_improve: AiImprove | None = Field(default=None, alias="aiImprove")

    @field_validator("ai_improve")
    @classmethod
    def require_options_when_present(cls, value):
        if value is None:
            raise ValueError("svg_template_design_improvement_options_required")
        return value


def public_error(error):
    if isinstance(error, ArtifactStoreError):
        return HTTPException(409, "svg_template_artifact_unavailable")
    if isinstance(error, (ReferenceProviderError, AssetGatewayError, WorkspaceServiceError)):
        return HTTPException(error.status_code, error.code)
    if isinstance(error, ValueError):
        return HTTPException(422, str(error) if str(error).startswith("svg_template_") else "svg_template_validation_failed")
    return error


@SVG_TEMPLATES_ROUTER.get("")
async def catalog(session=Depends(get_async_session)):
    return {"templates": await list_templates(session)}


@SVG_TEMPLATES_ROUTER.get("/availability")
async def availability():
    return {"enabled": user_templates_enabled()}


@SVG_TEMPLATES_ROUTER.post("/register", status_code=202)
async def register(request: RegistrationRequest, session=Depends(get_async_session)):
    try:
        return await register_template(session, name=request.name.strip(), snapshot_id=request.reference_snapshot_id,
            authoring_profile=request.authoring_profile.model_dump() if request.authoring_profile else None,
            registration_mode=request.registration_mode, template_id=request.template_id,
            expected_head_revision=request.expected_head_revision, conversation_id=request.conversation_id,
            native_fixed_text_layout=request.native_fixed_text_layout, fixed_glyph_preview=request.fixed_glyph_preview,
            source_pages=request.source_pages,
            design_instructions=request.design_instructions,
            **({"extract_design_skill": True} if request.extract_design_skill else {}),
            **({"skill_provider": request.skill_provider} if request.skill_provider else {}),
            **({"optimize_design": request.optimize_design} if request.optimize_design is not None else {}),
            font_substitutions=[item.model_dump() for item in request.font_substitutions]
                if request.font_substitutions is not None else None)
    except (ReferenceProviderError, AssetGatewayError, WorkspaceServiceError, ValueError) as error:
        raise public_error(error) from error


@SVG_TEMPLATES_ROUTER.post("/generate-style", status_code=202)
async def generate_style(request: GenerateStyleRequest, session=Depends(get_async_session)):
    from services.svg_templates.generated_registration import register_generated_style
    try:
        return await register_generated_style(session, name=request.name, prompt=request.prompt,
                                              request_id=request.request_id)
    except (WorkspaceServiceError, ValueError) as error:
        raise public_error(error) from error


@SVG_TEMPLATES_ROUTER.post("/design-preview", response_model=DesignPreviewResponse,
                           response_model_exclude_none=True)
async def preview_design(request: DesignPreviewRequest, response: Response, session=Depends(get_async_session)):
    """Preview one body page of a published redesign. Component previews require review."""
    from services.svg_templates.design_preview import design_preview

    response.headers["Cache-Control"] = "private, no-store"
    try:
        return await design_preview(session, pin=request.template_pin.model_dump(by_alias=True),
                                    content=request.content)
    except (ReferenceProviderError, AssetGatewayError, ArtifactStoreError, WorkspaceServiceError, ValueError) as error:
        raise public_error(error) from error


@SVG_TEMPLATES_ROUTER.post("/capability")
async def check_capability(request: CapabilityRequest, session=Depends(get_async_session)):
    try:
        return await capability(session, template_pin=request.template_pin.model_dump(by_alias=True),
            mode=request.mode, canvas=request.canvas, source_mode=request.source_mode,
            has_company_master=request.has_company_master, has_common_title_design=request.has_common_title_design)
    except (ReferenceProviderError, AssetGatewayError, ArtifactStoreError, ValueError) as error:
        return {"state": "blocked", "reasonCode": getattr(error, "code", "svg_template_validation_failed"),
                "nextAction": "review-template", "templatePin": request.template_pin.model_dump(by_alias=True)}


@SVG_TEMPLATES_ROUTER.get("/operations/{operation_id}")
async def operation_detail(operation_id: uuid.UUID, session=Depends(get_async_session)):
    owner, tenant = principal()
    operation = await session.scalar(select(WorkspaceOperation).where(WorkspaceOperation.id == operation_id,
        WorkspaceOperation.owner_id == owner, WorkspaceOperation.kind.in_(["svg.template.analyze", "svg.template.prepare"])))
    if operation is None or operation.request_payload.get("principal_tenant_id") != tenant:
        raise HTTPException(404, "svg_template_operation_not_found")
    return {"operationId": str(operation.id), "state": operation.state, "progress": operation.progress,
            "result": operation.result, "errorCode": operation.error_code}


@SVG_TEMPLATES_ROUTER.post("/adaptations", status_code=202)
async def prepare(request: PreparationRequest, session=Depends(get_async_session)):
    require_new_template_admission()
    if len(request.frame_ids) != len(set(request.frame_ids)):
        raise HTTPException(422, "svg_template_duplicate_frame_selection")
    pin = request.template_pin.model_dump(by_alias=True)
    try:
        selection = await resolve_template_selection(session, pin=pin, mode="template-redesign", canvas=request.canvas)
    except (ReferenceProviderError, AssetGatewayError, ArtifactStoreError, ValueError) as error:
        raise public_error(error) from error
    allowed = {frame["frame_id"] for frame in selection["package"].get("frames", [])}
    if not set(request.frame_ids).issubset(allowed):
        raise HTTPException(422, "svg_template_frame_selection_invalid")
    # The operation's timeline is titled with the template's own name, as analysis is.
    template = await get_template(session, pin["templateId"])
    _, operation = await new_operation(session, kind="svg.template.prepare", name=template.name,
        payload={"template_pin": pin, "canvas": request.canvas,
                 "frame_ids": request.frame_ids})
    await session.commit()
    return {"operationId": str(operation.id), "state": operation.state}


@SVG_TEMPLATES_ROUTER.get("/{template_id}/draft")
async def draft(template_id: uuid.UUID, session=Depends(get_async_session)):
    return await draft_detail(session, template_id)


@SVG_TEMPLATES_ROUTER.patch("/{template_id}/draft", status_code=202)
async def correct_draft(template_id: uuid.UUID, request: DraftRevisionRequest, session=Depends(get_async_session)):
    if len({item.frame_id for item in request.frame_reviews}) != len(request.frame_reviews):
        raise HTTPException(422, "svg_template_duplicate_frame_review")
    return await revise_draft(session, template_id=template_id, operation_id=request.operation_id,
        **({"skill_provider": request.skill_provider} if request.skill_provider else {}),
        authoring_profile=request.authoring_profile.model_dump() if request.authoring_profile else None,
        expected_head_revision=request.expected_head_revision,
        frame_reviews={item.frame_id: item.model_dump(exclude={"frame_id"}) for item in request.frame_reviews},
        representative_frame_id=request.representative_frame_id,
        design_instructions=request.design_instructions,
        font_substitutions=[item.model_dump() for item in request.font_substitutions]
            if request.font_substitutions is not None else None)


@SVG_TEMPLATES_ROUTER.get("/{template_id}/versions")
async def published_versions(template_id: uuid.UUID, session=Depends(get_async_session)):
    template = await get_template(session, template_id)
    if template.archived:
        raise HTTPException(409, "svg_template_archived")
    rows = await session.execute(
        select(SvgTemplateVersion.revision, SvgTemplateVersion.digest)
        .where(SvgTemplateVersion.template_id == template.id, *scoped(SvgTemplateVersion),
               SvgTemplateVersion.revision <= template.head_revision)
        .order_by(SvgTemplateVersion.revision.desc())
    )
    return {"versions": [{"templateId": str(template.id), "revision": revision, "digest": digest}
                         for revision, digest in rows]}


@SVG_TEMPLATES_ROUTER.get("/{template_id}/versions/{revision}")
async def version(template_id: uuid.UUID, revision: int, session=Depends(get_async_session)):
    template = await get_template(session, template_id)
    version = await session.scalar(select(SvgTemplateVersion).where(SvgTemplateVersion.template_id == template.id,
        SvgTemplateVersion.revision == revision, *scoped(SvgTemplateVersion)))
    if version is None:
        raise HTTPException(404, "svg_template_version_not_found")
    from services.svg_templates.storage import load_material
    material = await load_material(session, version)
    return {"template": template_card(template, version), "package": material["package"],
            "reviewEvidence": version.review_evidence}


@SVG_TEMPLATES_ROUTER.get("/{template_id}/versions/{revision}/preview", name="svg_template_preview")
async def preview(template_id: uuid.UUID, revision: int, session=Depends(get_async_session)):
    template = await get_template(session, template_id)
    version = await session.scalar(select(SvgTemplateVersion).where(SvgTemplateVersion.template_id == template.id,
        SvgTemplateVersion.revision == revision, *scoped(SvgTemplateVersion)))
    if version is None:
        raise HTTPException(404, "svg_template_version_not_found")
    from services.svg_templates.storage import load_material, template_frame_preview
    material = await load_material(session, version)
    payload = await template_frame_preview(session, version, material)
    if payload is not None:
        return Response(payload, media_type="image/png",
            headers={"Cache-Control": "private, max-age=300", "X-Content-Type-Options": "nosniff"})
    examples = material["style_projection"].get("references", {}).get("content", [])
    if not examples:
        raise HTTPException(404, "svg_template_preview_unavailable")
    data_url = examples[0].get("data_url", "")
    if not data_url.startswith(("data:image/png;base64,", "data:image/jpeg;base64,", "data:image/webp;base64,")):
        raise HTTPException(409, "svg_template_preview_invalid")
    header, encoded = data_url.split(",", 1)
    payload = base64.b64decode(encoded, validate=True)
    return Response(payload, media_type=header[5:].split(";", 1)[0],
        headers={"Cache-Control": "private, max-age=300", "X-Content-Type-Options": "nosniff"})


@SVG_TEMPLATES_ROUTER.post("/{template_id}/publish")
async def publish(template_id: uuid.UUID, request: PublicationRequest, session=Depends(get_async_session)):
    try:
        return await publish_template(session, template_id=template_id, operation_id=request.operation_id,
            expected_head_revision=request.expected_head_revision, selected_frame_ids=request.selected_frame_ids,
            confirm_review=request.confirm_review, style_only=request.style_only)
    except (ReferenceProviderError, AssetGatewayError, ArtifactStoreError, ValueError) as error:
        raise public_error(error) from error


@SVG_TEMPLATES_ROUTER.post("/{template_id}/archive")
async def archive(template_id: uuid.UUID, session=Depends(get_async_session)):
    template = await get_template(session, template_id)
    await session.execute(update(SvgTemplate).where(SvgTemplate.id == template.id, *scoped(SvgTemplate)).values(
        archived=True, registration_state="archived"))
    await session.commit()
    return {"templateId": str(template.id), "registrationState": "archived"}


@SVG_TEMPLATES_ROUTER.get("/{template_id}")
async def detail(template_id: uuid.UUID, session=Depends(get_async_session)):
    from services.svg_templates.lifecycle import published_detail
    try:
        return await published_detail(session, template_id)
    except (ReferenceProviderError, AssetGatewayError, ArtifactStoreError, ValueError) as error:
        raise public_error(error) from error


@SVG_TEMPLATES_ROUTER.patch("/{template_id}", status_code=202)
async def save(template_id: uuid.UUID, request: TemplateUpdateRequest, session=Depends(get_async_session)):
    from services.svg_templates.lifecycle import update_template
    try:
        return await update_template(session, template_id=template_id,
            expected_head_revision=request.expected_head_revision, name=request.name,
            frame_reviews={item.frame_id: item.model_dump(exclude={"frame_id"}) for item in request.frame_reviews}
                if request.frame_reviews is not None else None,
            representative_frame_id=request.representative_frame_id,
            design_instructions=request.design_instructions,
            font_substitutions=[item.model_dump() for item in request.font_substitutions]
                if request.font_substitutions is not None else None)
    except (ReferenceProviderError, AssetGatewayError, ArtifactStoreError, WorkspaceServiceError, ValueError) as error:
        raise public_error(error) from error


@SVG_TEMPLATES_ROUTER.post("/{template_id}/clone", status_code=202)
async def clone(template_id: uuid.UUID, request: TemplateCloneRequest, session=Depends(get_async_session)):
    from services.svg_templates.lifecycle import clone_template
    try:
        return await clone_template(session, template_id=template_id, name=request.name,
                                    authoring_profile=request.authoring_profile.model_dump() if request.authoring_profile else None,
                                    expected_head_revision=request.expected_head_revision,
                                    ai_improve=request.ai_improve)
    except (ReferenceProviderError, AssetGatewayError, ArtifactStoreError, WorkspaceServiceError, ValueError) as error:
        raise public_error(error) from error


@SVG_TEMPLATES_ROUTER.delete("/{template_id}")
async def delete(template_id: uuid.UUID, expected_head_revision: int = Query(alias="expectedHeadRevision", ge=0),
                 session=Depends(get_async_session)):
    from services.svg_templates.lifecycle import delete_template
    return await delete_template(session, template_id=template_id, expected_head_revision=expected_head_revision)
