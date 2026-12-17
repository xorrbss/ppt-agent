import uuid
from typing import Any, List, Literal, Optional

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    field_validator,
    model_validator,
    model_serializer,
)
from pydantic.alias_generators import to_camel

from models.svg_canvas import SvgCanvasInput
from models.common_header_design import CommonHeaderDesignInput

from enums.tone import Tone
from enums.verbosity import Verbosity
from models.authored_vnext.master.base import Digest, MasterId, StrictCamelModel


GenerationMode = Literal[
    "auto",
    "registered-template",
    "brand-style",
    "free-design",
    "fidelity-first",
    "editable-first",
]

CodexGenerationPreset = Literal[
    "luna-medium",
    "luna-high",
    "sol-low",
    "sol-medium",
    "sol-high",
    "sol6-low",
    "sol6-medium",
    "sol6-high",
    "astra-low",
    "astra-medium",
    "astra63-low",
    "astra63-medium",
    "astra63-premium",
]


class AuthoredMasterPinInput(StrictCamelModel):
    """Small public pin accepted by the existing presentation flow.

    Layout/font digests are deliberately server-owned.  They are resolved from
    the immutable published revision after the caller's three-field pin passes
    the published-head check.
    """

    master_id: MasterId
    revision: int = Field(ge=1)
    digest: Digest


class SourceContentPolicy(StrictCamelModel):
    """Page-locked text/image policy for authored source-content reflow."""

    # The caller must choose the source text contract. ``verbatim`` preserves
    # source wording and fails closed when a page cannot fit; ``outline`` is the
    # explicit opt-in that permits concise rephrasing inside the same page.
    text: Literal["verbatim", "outline"] = "verbatim"
    # Kept as booleans so already-queued v1 requests remain readable. The
    # authored reflow contract does not project source tables or charts.
    preserve_all_table_cells: bool = False
    preserve_all_chart_values: bool = False
    preserve_all_image_occurrences: Literal[True] = True
    preserve_source_order: Literal[True] = True
    preserve_source_slide_count: Literal[True] = True
    allow_slide_expansion: Literal[False] = False
    allow_summarization: bool = False
    overflow_policy: Literal["same_page_recompose_or_fail"] = "same_page_recompose_or_fail"


class SourceContentManifestPinInput(StrictCamelModel):
    manifest_id: str = Field(min_length=5, max_length=200)
    digest: Digest


class RasterApprovalPinInput(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True, alias_generator=to_camel)
    contract_version: Literal["raster-reconstruction-approval/v1"] = "raster-reconstruction-approval/v1"
    operation_id: uuid.UUID
    analysis_id: uuid.UUID
    analysis_revision: int = Field(ge=1)
    analysis_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    approved_region_ids: tuple[str, ...]
    full_page_preserve_pages: tuple[int, ...] = ()
    automatic_preserve_pages: tuple[int, ...] = ()
    automatic_redesign_pages: tuple[int, ...] = ()
    approval_digest: str = Field(pattern=r"^[0-9a-f]{64}$")


class SvgTemplatePinInput(StrictCamelModel):
    template_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
    revision: int = Field(ge=1)
    digest: Digest


def uses_registered_source_template(request: Any) -> bool:
    pin = getattr(request, "svg_template_pin", None)
    template_id = (pin.get("templateId", "") if isinstance(pin, dict)
                   else getattr(pin, "template_id", ""))
    return (getattr(request, "source_mode", None) == "source_content_restyle"
            and getattr(request, "svg_template_mode", None) == "template-redesign"
            and bool(template_id) and not template_id.startswith("builtin:"))


def validate_svg_template_selection(request: Any) -> None:
    pin = request.svg_template_pin
    mode = request.svg_template_mode
    frame_map = request.svg_template_frame_map
    skill = getattr(request, "svg_design_skill_pin", None)
    if skill is not None:
        if request.strategy != "svg" or request.source_mode == "raster_reconstruction":
            raise ValueError("svg_design_skill_mode_unsupported")
        if ((pin is not None and pin != skill) or request.svg_design_reference_snapshot_id is not None
                or request.master_pin is not None):
            raise ValueError("svg_design_skill_selection_conflict")
    if (pin is None) != (mode is None):
        raise ValueError("svg_template_pin_mode_required")
    if frame_map is not None and mode != "template-redesign":
        raise ValueError("svg_template_frame_map_requires_redesign")
    if pin is None:
        return
    if request.strategy != "svg" or request.generation_mode not in {"auto", "free-design"}:
        raise ValueError("svg_template_strategy_required")
    if any(value is not None for value in (request.master_pin, request.svg_design_reference_snapshot_id)):
        raise ValueError("svg_template_selection_conflict")
    if "authored_style" in request.model_fields_set and request.authored_style is not None:
        raise ValueError("svg_template_authored_style_conflict")
    if request.source_mode is not None and not uses_registered_source_template(request):
        raise ValueError("svg_template_source_mode_unsupported")
    if mode == "template-redesign":
        if (request.common_header_mode in {"uniform", "reduced"} or request.common_header_design is not None
                or request.common_header_cover_exception):
            raise ValueError("svg_template_common_header_conflict")


def normalize_reduced_common_header(request: Any) -> None:
    """Admit ``common_header_mode="reduced"`` as the deterministic reduced header.

    The request continues as "uniform" (the header contract, title binding and
    every worker treat it so) and is marked so that admission seals no header
    design plan. Its cover exception defaults to true unless the caller set it.
    """
    if request.common_header_mode != "reduced":
        return
    if request.common_header_design is not None:
        raise ValueError("common_header_design_requires_svg_uniform")
    request.common_header_mode = "uniform"
    request._common_header_reduced = True
    if "common_header_cover_exception" not in request.model_fields_set:
        request.common_header_cover_exception = True
        request._common_header_cover_defaulted = True


class GeneratePresentationRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    _request_id: Optional[str] = PrivateAttr(default=None)
    _common_header_defaulted: bool = PrivateAttr(default=False)
    # True when this fresh request takes the deterministic reduced header:
    # ``common_header_mode="reduced"`` or the SVG_COMMON_HEADER_DEFAULT=reduced
    # default. The durable payload keeps the historical "uniform" without a
    # header design plan, which every worker already runs as that header.
    _common_header_reduced: bool = PrivateAttr(default=False)
    _common_header_cover_defaulted: bool = PrivateAttr(default=False)
    _authored_exact_snapshot_id: Optional[str] = PrivateAttr(default=None)
    _authored_composition_pin: Any = PrivateAttr(default=None)
    _authored_style_snapshot: Any = PrivateAttr(default=None)
    _authored_deck_metadata: Any = PrivateAttr(default=None)
    _authored_source_semantic_snapshot: Any = PrivateAttr(default=None)
    _authored_design_replay: bool = PrivateAttr(default=False)
    _reference_snapshots: tuple[Any, ...] = PrivateAttr(default=())
    _source_content_manifest: Any = PrivateAttr(default=None)
    _source_document_outline: Any = PrivateAttr(default=None)
    _source_content_authored_reflow: bool = PrivateAttr(default=False)
    _source_content_svg_reflow: bool = PrivateAttr(default=False)
    _svg_source_binding: Any = PrivateAttr(default=None)
    _raster_approval_pin: Any = PrivateAttr(default=None)
    _raster_analysis: Any = PrivateAttr(default=None)
    _raster_reflow: bool = PrivateAttr(default=False)
    _raster_reconstruction: bool = PrivateAttr(default=False)
    _raster_tenant_id: Optional[str] = PrivateAttr(default=None)
    _authored_source_readback_receipt: Any = PrivateAttr(default=None)
    _authored_local_fit_policy_revision: Optional[str] = PrivateAttr(default=None)
    # Authored rollout switches are pinned at staging and restored on retries;
    # services.authored_rollout_profile owns their values.
    _authored_rollout_profile: Any = PrivateAttr(default=None)
    # Resolved once at generation admission and reused by authoring, repair and
    # publication.  It is intentionally private: callers select source policy
    # through ``contentPolicy``; the server owns the effective profile.
    _authored_composition_profile: Any = PrivateAttr(default=None)
    _authored_canvas: Any = PrivateAttr(default=None)
    _document_canvas: Any = PrivateAttr(default=None)
    _svg_template_selection: Any = PrivateAttr(default=None)
    _svg_design_skill_instructions: Any = PrivateAttr(default=None)
    _svg_skill_examples: Any = PrivateAttr(default=None)
    _svg_style_snapshot: Any = PrivateAttr(default=None)
    _svg_header_title_plan: Any = PrivateAttr(default=None)
    _svg_header_design_plan: Any = PrivateAttr(default=None)
    _svg_uploaded_design_reference: Any = PrivateAttr(default=None)
    _bench_speed_arm: Optional[Literal["baseline", "brief_off"]] = PrivateAttr(default=None)
    _generation_strategy_reason: Optional[str] = PrivateAttr(default=None)
    # Chat-first async generation reuses the durable presentation shell and
    # awaiting-approval operation created by /presentation/create.  Legacy
    # generation ignores this field while the feature flag is disabled.
    presentation_id: Optional[uuid.UUID] = Field(default=None)

    provider_cost_cap_microunits: Optional[int] = Field(
        default=None, alias="providerCostCapMicrounits", strict=True, gt=0,
        exclude_if=lambda value: value is None,
        description="Optional lower provider cost ceiling for a new generation, in USD microunits.",
    )

    @model_validator(mode="before")
    @classmethod
    def validate_request_aliases(cls, value: Any) -> Any:
        if isinstance(value, dict) and "generation_quality" in value and "generationQuality" in value:
            raise ValueError("generation_quality_alias_conflict")
        if (isinstance(value, dict) and "provider_cost_cap_microunits" in value
                and "providerCostCapMicrounits" in value):
            raise ValueError("provider_cost_cap_alias_conflict")
        return value

    generation_quality: Literal["fast", "premium"] = Field(default="premium", alias="generationQuality")
    content: str = Field(..., description="The content for generating the presentation")
    # Server-pinned at new generation admission. An omitted value on a restored
    # durable request means the job predates this policy and retains its prompt.
    writing_policy: Optional[Literal["ppt-writing-policy/v1"]] = Field(
        default=None, alias="writingPolicy"
    )
    bench_speed_arm: Optional[Literal["baseline", "brief_off"]] = Field(
        default=None, alias="benchSpeedArm", exclude=True,
    )

    @field_validator("bench_speed_arm")
    @classmethod
    def validate_bench_speed_arm_gate(cls, value):
        from utils.get_env_canvas_bench import is_canvas_bench_enabled

        if value is not None and not is_canvas_bench_enabled():
            raise ValueError("bench_field_disabled")
        return value

    codex_generation_preset: Optional[CodexGenerationPreset] = Field(
        default=None,
        description="Request-scoped Codex model and reasoning preset.",
    )
    slides_markdown: Optional[List[str]] = Field(default=None, description="The markdown for the slides")
    instructions: Optional[str] = Field(default=None, description="The instruction for generating the presentation")
    tone: Tone = Field(default=Tone.DEFAULT, description="The tone to use for the text")
    verbosity: Verbosity = Field(default=Verbosity.STANDARD, description="How verbose the presentation should be")
    web_search: bool = Field(default=False, description="Whether to enable web search")
    n_slides: Optional[int] = Field(
        default=None,
        description="Number of slides to generate. If omitted, model auto-detects slide count.",
    )
    language: Optional[str] = Field(
        default=None,
        description="Language for the presentation. If omitted, model auto-detects language.",
    )
    template: str = Field(default="authored", description="Presentation source to use for generation")
    aspect_ratio: Literal["16:9", "4:3", "9:16", "9:13", "1:1", "21:9"] = Field(
        default="16:9",
        description="Authored presentation canvas aspect ratio.",
    )
    svg_canvas: Optional[SvgCanvasInput] = Field(default=None, alias="svgCanvas", exclude_if=lambda value: value is None)
    svg_design_reference_snapshot_id: Optional[uuid.UUID] = Field(default=None, alias="svgDesignReferenceSnapshotId", exclude_if=lambda value: value is None)
    svg_template_pin: Optional[SvgTemplatePinInput] = Field(default=None, alias="svgTemplatePin", exclude_if=lambda value: value is None)
    svg_design_skill_pin: Optional[SvgTemplatePinInput] = Field(
        default=None, alias="svgDesignSkillPin", exclude_if=lambda value: value is None,
    )
    svg_template_mode: Optional[Literal["free-design", "template-redesign"]] = Field(default=None, alias="svgTemplateMode", exclude_if=lambda value: value is None)
    svg_template_frame_map: Optional[dict[str, str]] = Field(default=None, alias="svgTemplateFrameMap", exclude_if=lambda value: value is None)
    page_size: Optional[Literal["A4"]] = None
    orientation: Optional[Literal["landscape", "portrait"]] = None

    @model_validator(mode="before")
    @classmethod
    def validate_canvas_selectors(cls, value: Any) -> Any:
        if isinstance(value, dict):
            custom = value.get("svg_canvas", value.get("svgCanvas"))
            if custom is not None and any(key in value for key in ("aspect_ratio", "page_size", "orientation")):
                raise ValueError("document_canvas_selectors_conflict")
            present = {key for key in ("page_size", "orientation") if key in value}
            if present:
                if present != {"page_size", "orientation"}:
                    raise ValueError("document_canvas_selectors_incomplete")
                if "aspect_ratio" in value:
                    raise ValueError("document_canvas_selectors_conflict")
                if value["page_size"] is None or value["orientation"] is None:
                    raise ValueError("document_canvas_selectors_null")
                if value["page_size"] != "A4":
                    raise ValueError("document_canvas_page_size_invalid")
                if value["orientation"] not in ("landscape", "portrait"):
                    raise ValueError("document_canvas_orientation_invalid")
        return value

    @model_serializer(mode="wrap")
    def serialize_canvas_selectors(self, handler):
        payload = handler(self)
        if self.svg_template_pin is not None and self.source_mode == "raster_reconstruction":
            payload.pop("authored_style", None)
            payload.pop("authoredStyle", None)
        if self.common_header_mode is None:
            payload.pop("common_header_mode", None)
            payload.pop("common_header_cover_exception", None)
        if self.svg_canvas is not None:
            for key in ("aspect_ratio", "page_size", "orientation"):
                payload.pop(key, None)
        elif self.page_size is not None:
            payload.pop("aspect_ratio", None)
        else:
            payload.pop("page_size", None)
            payload.pop("orientation", None)
        if self.source_mode == "source_content_restyle" and "aspect_ratio" not in self.model_fields_set:
            payload.pop("aspect_ratio", None)
            payload.pop("aspectRatio", None)
        return payload

    quality_profile: Literal["development", "release"] = Field(
        default="development",
        alias="qualityProfile",
        description=(
            "Requested Authored quality policy. Release remains subject to the "
            "server-owned pre-export and export evidence gates."
        ),
    )
    strategy: Optional[Literal["authored", "svg"]] = Field(
        default=None,
        description=(
            "Generation strategy. Omit it or pass svg, the only strategy: a "
            "request svg admission does not support is a 422 with its own code. "
            "authored was removed and is rejected with authored_strategy_removed "
            "-- see services.generation_core.admission.strategy."
        ),
    )
    # None is the historical request contract. Fresh SVG admission pins an
    # explicit choice; restoring an older durable job must keep None.
    # "reduced" is admission-only input: validation turns it into "uniform"
    # without a header design plan (see normalize_reduced_common_header).
    common_header_mode: Optional[Literal["uniform", "free", "reduced"]] = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    common_header_cover_exception: bool = False
    skill_fixed_header: bool = Field(default=False, strict=True, exclude_if=lambda value: not value)
    common_header_design: CommonHeaderDesignInput | None = Field(
        default=None, alias="commonHeaderDesign", exclude_if=lambda value: value is None,
    )
    generation_mode: GenerationMode = Field(
        default="auto",
        alias="generationMode",
        description="Public product routing intent; the server owns route resolution.",
    )
    generation_engine: Optional[Literal["authored", "deck-ir"]] = Field(
        default="authored",
        alias="generationEngine",
        description=(
            "Compatibility-only internal engine input. Product routing is owned "
            "by generationMode and its durable route receipt. 'deck-ir' is "
            "retired as an explicit client selection -- see "
            "reject_retired_deck_ir_engine_selection -- the server's internal "
            "auto-routing to that engine is unaffected."
        ),
    )
    source_mode: Optional[Literal["source_content_restyle", "raster_reconstruction"]] = Field(
        default=None,
        alias="sourceMode",
        description=(
            "Preserve an admitted immutable source manifest while applying the "
            "selected authored style and optional company standard."
        ),
    )
    source_content_manifest_pin: Optional[SourceContentManifestPinInput] = Field(
        default=None,
        alias="sourceContentManifestPin",
    )
    raster_approval_pin: Optional[RasterApprovalPinInput] = Field(
        default=None,
        alias="rasterApprovalPin",
    )
    content_policy: Optional[SourceContentPolicy] = Field(
        default=None,
        alias="contentPolicy",
    )
    include_table_of_contents: bool = Field(default=False, description="Whether to include a table of contents")
    include_title_slide: bool = Field(default=True, description="Whether to include a title slide")
    files: Optional[List[str]] = Field(
        default=None,
        json_schema_extra={"deprecated": True},
        description=(
            "Admission-only compatibility input. It is immediately copied into "
            "canonical assets and replaced by an immutable reference snapshot; "
            "it is never persisted in a generation job. New callers must upload "
            "through the asset gateway and pass reference_snapshot_ids."
        ),
    )
    reference_snapshot_ids: List[uuid.UUID] = Field(
        default_factory=list,
        max_length=16,
        description=("Server-created immutable reference snapshots admitted for generation."),
    )

    @field_validator("reference_snapshot_ids")
    @classmethod
    def validate_unique_reference_snapshot_ids(cls, value: List[uuid.UUID]) -> List[uuid.UUID]:
        if len(set(value)) != len(value):
            raise ValueError("duplicate_reference_snapshot")
        return value

    export_as: Literal["pptx", "pdf"] = Field(default="pptx", description="Export format")
    trigger_webhook: bool = Field(default=False, description="Whether to trigger subscribed webhooks")
    vision_qa: bool = Field(
        default=False,
        description=(
            "Opt-in high-quality pass: after composing/authoring, render and "
            "vision-critique each slide and re-do any flagged as broken. Slower "
            "and token-heavier; off by default."
        ),
    )
    # Authored-mode brand tokens (ignored by the template path). When omitted, authored
    # mode uses a brand-blue primary + language-aware fonts and no wordmark.
    primary_color: Optional[str] = Field(
        default=None, description="Authored mode: brand primary colour (hex, e.g. #2563EB)"
    )
    fonts: Optional[str] = Field(default=None, description="Authored mode: brand font family (e.g. 'Noto Sans KR')")
    wordmark: Optional[str] = Field(default=None, description="Authored mode: small footer wordmark text")
    authored_style: Optional[str] = Field(default=None, description="Authored mode: authored style preset id")
    master_pin: Optional[AuthoredMasterPinInput] = Field(
        default=None,
        alias="masterPin",
        description=(
            "Company standard: immutable published master identity "
            "({masterId, revision, digest}). The server validates the published head "
            "and projects its palette, fonts and brand furniture into the svg style. "
            "Mutually exclusive with svgTemplatePin and a design reference."
        ),
    )

    @model_validator(mode="after")
    def freeze_fixed_outline_slide_count(self) -> "GeneratePresentationRequest":
        # A supplied outline already fixes the deck cardinality. Normalize it
        # before queue admission and request fingerprinting; the generation
        # worker historically did this later, after capacity planning.
        if self.slides_markdown:
            self.n_slides = len(self.slides_markdown)
        return self

    @model_validator(mode="after")
    def validate_generation_mode(self) -> "GeneratePresentationRequest":
        normalize_reduced_common_header(self)
        validate_svg_template_selection(self)
        if self.common_header_design is not None and (
            self.strategy == "authored" or self.common_header_mode == "free"
        ):
            raise ValueError("common_header_design_requires_svg_uniform")
        if self.common_header_mode is not None and self.strategy == "authored":
            raise ValueError("common_header_svg_strategy_required")
        if self.common_header_cover_exception and self.common_header_mode != "uniform":
            raise ValueError("common_header_cover_exception_requires_uniform")
        if self.svg_design_reference_snapshot_id is not None and self.master_pin is not None:
            raise ValueError("svg_design_reference_conflict")
        if self.svg_design_reference_snapshot_id is not None and (
                self.strategy != "svg" or self.generation_mode not in {"auto", "free-design"}):
            raise ValueError("svg_design_reference_strategy_required")
        if self.strategy == "authored" and (self.svg_canvas is not None or self.aspect_ratio == "4:3"):
            raise ValueError("svg_canvas_strategy_required")
        if self.generation_mode == "editable-first":
            raise ValueError("capability_not_supported: editable-first")
        if self.generation_mode == "registered-template":
            # The design-pack route this mode selected was removed on 2026-11-03;
            # a durable job staged for it fails here with this code on replay.
            raise ValueError("registered_template_removed")
        return self

    @model_validator(mode="after")
    def default_template_redesign_verbosity(self) -> "GeneratePresentationRequest":
        # Template redesign decks carry the source deck's prose, so an omitted
        # verbosity resolves to text-heavy here, at admission. The value is
        # assigned (and so enters model_fields_set); the durable payload dumps
        # it and a restored job sees an explicit value that is never re-defaulted.
        if (
            "verbosity" not in self.model_fields_set
            and self.svg_template_pin is not None
            and self.svg_template_mode == "template-redesign"
        ):
            self.verbosity = Verbosity.TEXT_HEAVY
        return self

    @model_validator(mode="after")
    def validate_source_content_mode(self) -> "GeneratePresentationRequest":
        if self.source_mode is None:
            if (
                self.source_content_manifest_pin is not None
                or self.content_policy is not None
                or self.raster_approval_pin is not None
            ):
                raise ValueError("source_content_mode_required")
            return self
        if self.source_mode == "raster_reconstruction":
            if self.raster_approval_pin is None:
                raise ValueError("raster_approval_pin_required")
            if self.source_content_manifest_pin is not None:
                raise ValueError("raster_native_manifest_not_expected")
            if len(self.reference_snapshot_ids) != 1:
                raise ValueError("raster_single_source_snapshot_required")
            from services.generation_core.admission.strategy import (
                resolve_generation_strategy,
            )

            # D4 (2026-11-05): raster reconstruction quality is measured on A4
            # only, so the canvas must be an explicit A4 document canvas even
            # though svg now admits other canvases.
            if self.page_size != "A4" or resolve_generation_strategy(self) != "svg":
                raise ValueError("raster_a4_svg_required")
            if self.template.strip().lower() != "authored":
                raise ValueError("source_content_template_required")
            from utils.svg_template_rules import resolve_source_template_style

            self.authored_style = resolve_source_template_style(self.authored_style or "screenshot-blue").id
            # Both formats are supported: the isolated export worker routes any
            # svg-mode presentation (raster-reconstructed decks included)
            # through execute_svg_workspace_export for export.pptx/export.pdf
            # alike. Only the source-content *reflow* pathway's byte-for-byte
            # sourcePreservation receipts are pptx-only (svg_export_operation.py
            # raises svg_source_export_format_unsupported for those), and raster
            # reconstruction never sets that marker.
            if (
                self.export_as not in ("pptx", "pdf")
                or self.web_search
                or self.vision_qa
                or self.slides_markdown is not None
            ):
                raise ValueError("source_content_generation_option_conflict")
            self.include_title_slide = False
            self.include_table_of_contents = False
            return self
        if self.raster_approval_pin is not None:
            raise ValueError("raster_source_mode_required")
        if self.source_content_manifest_pin is None:
            raise ValueError("source_content_manifest_pin_required")
        if self.content_policy is None:
            raise ValueError("source_content_policy_required")
        if self.template.strip().lower() != "authored":
            raise ValueError("generation_strategy_conflict")
        if uses_registered_source_template(self):
            if (self.content_policy.text != "verbatim" or self.content_policy.allow_summarization
                    or not self.content_policy.preserve_all_table_cells
                    or not self.content_policy.preserve_all_chart_values):
                raise ValueError("source_content_preservation_policy_required")
        elif not (self.authored_style or "").strip():
            raise ValueError("source_content_template_required")
        if self.export_as != "pptx":
            raise ValueError("source_content_format_not_supported")
        if self.web_search or self.vision_qa:
            raise ValueError("source_content_generation_option_conflict")
        if self.slides_markdown is not None:
            raise ValueError("source_content_generation_option_conflict")
        return self
