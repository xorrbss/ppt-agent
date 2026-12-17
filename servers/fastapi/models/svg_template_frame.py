"""Immutable server-owned evidence for SVG template frames.

Extraction is deliberately distinct from preservation approval. These models
are persisted artifacts, never fields trusted directly from generation clients.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_serializer, model_validator

from models.document_canvas import DocumentCanvasMetadata
from models.svg_template_glyph import SvgTemplateFixedGlyphPreview


class FrameModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class FrameRect(FrameModel):
    x: float
    y: float
    width: float = Field(ge=0)
    height: float = Field(ge=0)


class FrameIssue(FrameModel):
    reason_code: str
    severity: Literal["review-required", "blocked"] = "review-required"
    source_part: str = ""
    shape_id: str = ""


class SvgTemplateAsset(FrameModel):
    asset_id: str
    digest: str
    media_type: Literal["image/png", "image/jpeg"]
    data_base64: str
    width: int = Field(gt=0)
    height: int = Field(gt=0)


class SvgTemplateFontAsset(FrameModel):
    asset_id: str
    digest: str
    family: str
    face: str
    weight: int = Field(ge=100, le=900)
    data_base64: str
    collection_index: int = Field(default=0, ge=0, le=255)
    family_aliases: tuple[str, ...] = ()


class SvgTemplateFontManifest(FrameModel):
    schema_version: Literal["svg-template-font-manifest/v1"] = "svg-template-font-manifest/v1"
    assets: tuple[SvgTemplateFontAsset, ...] = ()
    required_families: tuple[str, ...] = ()
    digest: str


class SvgTemplateNativeFixedTextNormalization(FrameModel):
    rule_code: Literal["native_fixed_text_remove_empty_u_fill_tx_v1"]
    removal_count: int = Field(gt=0, le=100)
    legacy_digest: str
    source_tx_body_digest: str
    normalized_tx_body_digest: str


class SvgTemplateNativeFixedText(FrameModel):
    schema_version: Literal["svg-template-native-fixed-text/v1"] = "svg-template-native-fixed-text/v1"
    source_digest: str
    source_xml_digest: str
    source_canvas_digest: str
    svg_text_id: str
    svg_text_digest: str
    text_digest: str
    font_asset_ids: tuple[str, ...]
    font_digests: tuple[str, ...]
    sp_pr_xml: str = Field(max_length=16384)
    tx_body_xml: str = Field(max_length=32768)
    digest: str
    normalization_receipt: SvgTemplateNativeFixedTextNormalization | None = None

    @model_serializer(mode="wrap")
    def serialize_without_absent_normalization(self, handler):
        value = handler(self)
        if self.normalization_receipt is None:
            value.pop("normalization_receipt", None)
        return value


class SvgTemplateFontSubstitution(FrameModel):
    """A source font replaced by a server font the person chose at registration."""
    source_family: str = Field(min_length=1, max_length=128)
    target_family: str = Field(min_length=1, max_length=128)
    target_weight: int = Field(ge=100, le=900)


class SvgTemplateUnavailableFont(FrameModel):
    """A source face the server cannot use, with the substitute review suggests."""
    source_family: str = Field(min_length=1, max_length=128)
    source_weight: int = Field(ge=100, le=900)
    suggested_family: str = Field(min_length=1, max_length=128)
    suggested_weight: int = Field(ge=100, le=900)


class SvgTemplateRasterPreservation(FrameModel):
    """Fixed decoration kept as an image cut from a source render (never text)."""
    schema_version: Literal["svg-template-raster-preservation/v1"] = "svg-template-raster-preservation/v1"
    renderer: str
    renderer_version: str
    scale: float = Field(gt=0)
    approximate: bool
    shape_refs: tuple[str, ...] = Field(min_length=1)
    reasons: tuple[str, ...] = Field(min_length=1)


#: Dynamic text that replaces a page's own header text (title, path) as a whole.
HEADER_TEXT_KEYS = frozenset({"title", "breadcrumb", "breadcrumb_number", "requirement_id", "governing", "subtitle"})
#: Header slots a page may leave empty (the element is then not drawn).
#: The cover belongs to no chapter, so its chapter tab may be empty too.
OPTIONAL_HEADER_KEYS = frozenset({"breadcrumb", "breadcrumb_number", "chapter_number", "chapter_title", "requirement_id", "governing", "subtitle"})


class SvgTemplateHeaderField(FrameModel):
    """Reviewed source text slot; punctuation and labels belong to the template."""
    key: Literal["fixed", "title", "page_number", "section_number", "chapter_number", "chapter_title",
                 "breadcrumb", "breadcrumb_number", "requirement_id", "governing", "subtitle"]
    text_template: str | None = Field(default=None, max_length=500)
    run_templates: tuple[str, ...] | None = Field(default=None, min_length=1, max_length=100)
    hide_when_missing: bool = False
    fit_policy: Literal["shrink-wrap/v1"] | None = None

    @model_validator(mode="before")
    @classmethod
    def optional_missing_policy(cls, value):
        if isinstance(value, dict) and value.get("key") in ("governing", "subtitle") and "hide_when_missing" not in value:
            return {**value, "hide_when_missing": True}
        return value

    @model_serializer(mode="wrap")
    def serialize_missing_policy(self, handler):
        value = handler(self)
        if not self.hide_when_missing:
            value.pop("hide_when_missing", None)
        if self.fit_policy is None:
            value.pop("fit_policy", None)
        if self.run_templates is None:
            value.pop("run_templates", None)
        return value

    @model_validator(mode="after")
    def validate_template(self):
        from string import Formatter
        if self.key in {"governing", "subtitle"}:
            token = "{" + self.key + "}"
            patterns = (self.run_templates if self.run_templates is not None else
                        (self.text_template if self.text_template is not None else token,))
            if (not self.hide_when_missing or self.run_templates is not None and self.text_template is not None
                    or patterns.count(token) != 1 or any(pattern not in {"", token} for pattern in patterns)):
                raise ValueError("svg_template_header_format_invalid")
            return self
        allowed = (HEADER_TEXT_KEYS | OPTIONAL_HEADER_KEYS | {"page_number", "section_number"}) - {"governing", "subtitle"}
        page_number_specs = {"02d", "03d", "04d", "05d", "06d"}
        if self.run_templates is not None:
            if self.key == "fixed" or self.text_template is not None:
                raise ValueError("svg_template_header_format_invalid")
            fields = []
            for pattern in self.run_templates:
                if len(pattern) > 500 or any(char in pattern for char in "\n\r\t"):
                    raise ValueError("svg_template_header_format_invalid")
                try:
                    parts = list(Formatter().parse(pattern))
                except ValueError as error:
                    raise ValueError("svg_template_header_format_invalid") from error
                for _, field, spec, conversion in parts:
                    if field is not None:
                        if field not in allowed or conversion or (spec and not (field == "page_number" and spec in page_number_specs)):
                            raise ValueError("svg_template_header_format_invalid")
                        fields.append(field)
            if not fields:
                raise ValueError("svg_template_header_format_invalid")
        if self.text_template is not None:
            if self.key == "fixed" or "\n" in self.text_template or not self.text_template.strip():
                raise ValueError("svg_template_header_format_invalid")
            try:
                parts = list(Formatter().parse(self.text_template))
            except ValueError as error:
                raise ValueError("svg_template_header_format_invalid") from error
            if not any(field is not None for _, field, _, _ in parts) or any(
                field is not None and (field not in allowed or
                                       (spec and not (field == "page_number" and spec in page_number_specs)) or
                                       conversion)
                for _, field, spec, conversion in parts
            ):
                raise ValueError("svg_template_header_format_invalid")
        return self


class SvgTemplateHeaderParagraph(FrameModel):
    line_spacing: float = Field(gt=0, le=10)
    line_height: float | None = Field(default=None, gt=0, le=2000)
    space_before: float = Field(ge=0, le=2000)
    space_after: float = Field(ge=0, le=2000)
    offset: float = Field(ge=0, le=2000)
    alignment: Literal["l", "ctr", "r"]
    run_count: int = Field(ge=1, le=100)


class SvgTemplateHeaderTypography(FrameModel):
    paragraphs: tuple[SvgTemplateHeaderParagraph, ...] = Field(min_length=1, max_length=32)
    anchor: Literal["t", "ctr", "b"]


class SvgTemplateFrameElement(FrameModel):
    element_id: str
    source_part: str
    source_shape_id: str
    source_xml_digest: str
    kind: Literal["rect", "line", "path", "image", "text"]
    layer: Literal["background", "foreground"] = "foreground"
    bounds: FrameRect
    svg: str
    anchor_x: Literal["left", "right", "center"] = "left"
    anchor_y: Literal["top", "bottom", "center"] = "top"
    size_policy: Literal["physical-fixed", "aspect-locked", "span-between-anchors"] = "physical-fixed"
    dynamic_key: Literal["title", "page_number", "section_number", "chapter_number", "chapter_title",
                          "breadcrumb", "breadcrumb_number", "requirement_id", "governing", "subtitle"] | None = None
    header_field: SvgTemplateHeaderField | None = None
    header_typography: SvgTemplateHeaderTypography | None = None
    font_asset_ids: tuple[str, ...] = ()
    text_region: FrameRect | None = None
    text_align: Literal["l", "ctr", "r"] = "l"
    native_fixed_text: SvgTemplateNativeFixedText | None = None
    raster_preservation: SvgTemplateRasterPreservation | None = None

    @model_serializer(mode="wrap")
    def serialize_native_layout(self, handler):
        value = handler(self)
        # Optional evidence is omitted when absent, so earlier digests hold.
        if self.native_fixed_text is None:
            value.pop("native_fixed_text", None)
        if self.raster_preservation is None:
            value.pop("raster_preservation", None)
        if self.header_field is None:
            value.pop("header_field", None)
        if self.header_typography is None:
            value.pop("header_typography", None)
        return value


class SvgTemplateBodyEvidence(FrameModel):
    source_page: int = Field(ge=0)
    source_part: str
    source_digest: str
    body_shape_ids: tuple[str, ...]
    body_bounds: tuple[FrameRect, ...]
    body_kinds: tuple[str, ...]
    # Geometry is design evidence, never a list of replacement slots.
    usage: Literal["design-evidence-only"] = "design-evidence-only"


_HEX = r"^(none|#[0-9A-F]{6})$"


class SvgTemplateTextStyle(FrameModel):
    """Text of a body component, or one level of the body type-size ladder."""
    size_px: float = Field(gt=0, le=400)
    weight: int = Field(ge=100, le=900)
    colors: tuple[str, ...] = Field(min_length=1, max_length=2)
    #: Share of the measured body characters (ladder levels only).
    share: float | None = Field(default=None, ge=0, le=1)


class SvgTemplateComponent(FrameModel):
    """How one recurring body component of the template looks. Style, never a position."""
    kind: Literal["number_chip", "label", "bar", "step", "card", "panel", "accent_bar", "tile", "divider"]
    shape: Literal["rect", "rounded", "pill", "circle", "chevron", "pentagon", "line"]
    fill: str = Field(pattern=_HEX)
    stroke: str = Field(pattern=_HEX)
    stroke_width_px: float = Field(ge=0, le=100)
    radius_px: float = Field(ge=0, le=1000)
    #: Typical size, given only for components whose size is part of their look (chips, tiles, marks).
    width_px: float | None = Field(default=None, gt=0)
    height_px: float | None = Field(default=None, gt=0)
    text: SvgTemplateTextStyle | None = None
    count: int = Field(ge=1)
    pages: int = Field(ge=1)


class SvgTemplateTableStyle(FrameModel):
    header_fill: str = Field(pattern=_HEX)
    header_text: SvgTemplateTextStyle | None = None
    body_fill: str = Field(pattern=_HEX)
    band_fill: str | None = Field(default=None, pattern=_HEX)
    #: The first column's fill when it differs from the body cells (a row-header column).
    row_header_fill: str | None = Field(default=None, pattern=_HEX)
    rule_color: str | None = Field(default=None, pattern=_HEX)
    body_text: SvgTemplateTextStyle | None = None
    count: int = Field(ge=1)
    pages: int = Field(ge=1)


class SvgTemplateComponentStyle(FrameModel):
    """The template's body component vocabulary (``services/svg_templates/component_style.py``)."""
    schema_version: Literal["svg-template-component-style/v1"] = "svg-template-component-style/v1"
    pages_sampled: int = Field(ge=1)
    type_ladder: tuple[SvgTemplateTextStyle, ...] = Field(default=(), max_length=6)
    components: tuple[SvgTemplateComponent, ...] = Field(default=(), max_length=16)
    tables: tuple[SvgTemplateTableStyle, ...] = Field(default=(), max_length=2)


#: Content kinds of a body page, shared by source pages and outline pages
#: (``services/svg_templates/body_composition.py``).
BODY_CONTENT_KINDS = ("table", "chart", "flow", "hierarchy", "kpi", "cards", "picture", "list")
_ContentKind = Literal["table", "chart", "flow", "hierarchy", "kpi", "cards", "picture", "list"]


class SvgTemplateExemplarText(FrameModel):
    """A text's look and amount; never its characters."""
    size_px: float = Field(gt=0, le=400)
    weight: int = Field(ge=100, le=900)
    color: str = Field(pattern=_HEX)
    #: Paragraphs and characters of the source text (counts only).
    paragraphs: int = Field(ge=1, le=200)
    chars: int = Field(ge=1, le=20000)
    #: The source text is a bare item number ("01", "2.", "A"): drawn as a number, not words.
    numbered: bool = False
    #: The source text starts with an item number followed by words (a heading "01 ...").
    lead_number: bool = False


class SvgTemplateExemplarItem(FrameModel):
    """One element of a source body page: kind, box relative to the body region, paint, text amount."""
    kind: Literal["text", "bar", "label", "chip", "step", "card", "panel", "mark", "tile", "divider",
                  "line", "arrow", "shape", "table", "chart", "picture", "icon"]
    x: int
    y: int
    w: int = Field(ge=0)
    h: int = Field(ge=0)
    fill: str | None = Field(default=None, pattern=_HEX)
    stroke: str | None = Field(default=None, pattern=_HEX)
    text: SvgTemplateExemplarText | None = None
    #: Tables: rows, columns, header fill, the header and body cell text.
    rows: int | None = Field(default=None, ge=1, le=200)
    cols: int | None = Field(default=None, ge=1, le=60)
    header_fill: str | None = Field(default=None, pattern=_HEX)
    header_text: SvgTemplateExemplarText | None = None
    #: Charts: the plot type.
    chart: Literal["bar", "line", "pie", "doughnut", "area", "scatter", "radar", "other"] | None = None

    @model_serializer(mode="wrap")
    def serialize_compact(self, handler):
        # An outline has many items; fields that do not apply are left out.
        return {key: value for key, value in handler(self).items() if value is not None}


_UUID = r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"


class SvgTemplateBodyRenderMask(FrameModel):
    """How a body render was masked and verified (counts and literals only, no text)."""
    version: Literal["svg-template-body-render/v1"] = "svg-template-body-render/v1"
    #: Text objects of the page replaced by bars, and the text characters left afterwards (always 0).
    text_objects: int = Field(ge=0)
    residual_chars: int = Field(ge=0, le=0)
    #: Pictures inside the body that were checked, and how many of them were covered.
    pictures: int = Field(ge=0)
    pictures_covered: int = Field(ge=0)
    #: Pictures removed as a drop shadow or a text effect (bitmaps that may hold a blurred copy of a text).
    text_effects: int = Field(ge=0)
    #: The OCR runtime that checked those pictures; ``unavailable`` covers every one with sharp edges.
    ocr: Literal["tesseract", "liteparse", "unavailable"]
    #: OCR of the whole masked crop (text drawn as paths): ``passed``, or ``unavailable`` without OCR.
    final_check: Literal["passed", "unavailable"]


class SvgTemplateBodyRender(FrameModel):
    """A masked render of one exemplar page's body, stored as an owner-bound artifact.

    Ids, a digest, sizes and the mask receipt only; the picture itself carries no text
    (``services/svg_templates/body_renders.py``).
    """
    artifact_id: str = Field(pattern=_UUID)
    owner_id: str = Field(pattern=_UUID)
    tenant_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$")
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    width: int = Field(gt=0, le=4096)
    height: int = Field(gt=0, le=4096)
    mask: SvgTemplateBodyRenderMask


class SvgTemplateBodyExemplar(FrameModel):
    """A source body page as a structural outline: what it contains and how it fills the body."""
    source_page: int = Field(ge=0)
    region_width: int = Field(gt=0)
    region_height: int = Field(gt=0)
    kinds: tuple[_ContentKind, ...] = Field(min_length=1, max_length=8)
    sections: int = Field(ge=0, le=20)
    text_items: int = Field(ge=0)
    items: tuple[SvgTemplateExemplarItem, ...] = Field(min_length=1, max_length=160)
    #: The body region's top-left on the source canvas (whole px), where a render is cropped.
    region_x: int | None = None
    region_y: int | None = None
    #: The masked render of this page's body, when registration could make and verify one.
    render: SvgTemplateBodyRender | None = None

    @model_serializer(mode="wrap")
    def serialize_without_absent_render(self, handler):
        # Exemplars stored before renders existed keep their bytes, so their package digests hold.
        value = handler(self)
        for key in ("region_x", "region_y", "render"):
            if value.get(key) is None:
                value.pop(key, None)
        return value


class SvgTemplateCompositionGrammar(FrameModel):
    """How the template's body pages are composed, as distributions over its content pages."""
    pages_sampled: int = Field(ge=1)
    #: Share of pages that open the body with a key-message bar across the content width.
    key_message_bar: float = Field(ge=0, le=1)
    #: Share of pages whose sections start with a numbered sub-heading (a chip or "01 ...").
    numbered_headings: float = Field(ge=0, le=1)
    #: (lower quartile, median, upper quartile) per page.
    sections: tuple[int, int, int]
    content_kinds_per_page: tuple[int, int, int]
    text_items: tuple[int, int, int]
    #: Median share of the body area under text, tables, charts, figures and step shapes.
    ink_coverage: float = Field(ge=0, le=1)
    #: Median lowest element bottom, as a share of the body height.
    bottom_reach: float = Field(ge=0, le=1.5)
    #: Share of pages showing each content kind, most common first.
    kind_shares: tuple[tuple[_ContentKind, float], ...] = ()
    #: Character-weighted body text sizes (90th percentile, median, 10th percentile), px.
    text_sizes: tuple[float, float, float]


class SvgTemplateBodyComposition(FrameModel):
    """Page composition grammar and exemplar outlines (``services/svg_templates/body_composition.py``)."""
    schema_version: Literal["svg-template-body-composition/v1"] = "svg-template-body-composition/v1"
    grammar: SvgTemplateCompositionGrammar
    exemplars: tuple[SvgTemplateBodyExemplar, ...] = Field(default=(), max_length=12)


class SvgTemplateCleanupSelection(FrameModel):
    """An explicit source-bound classification, never an empty-band warning."""

    source_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    source_part: str = Field(min_length=1, max_length=256)
    shape_id: str = Field(min_length=1, max_length=128)
    shape_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    role: Literal["redundant_empty_band", "redundant_empty_box"]


class SvgTemplateCleanupCandidate(FrameModel):
    """Eligible for explicit review; eligibility never proves redundancy."""

    source_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    source_part: str = Field(min_length=1, max_length=256)
    shape_id: str = Field(min_length=1, max_length=128)
    shape_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    bounds: FrameRect
    geometry: Literal["rect", "roundRect"]


class SvgTemplateCleanupReceipt(FrameModel):
    """Server-derived omission evidence; source PPTX bytes are never modified."""

    rule_code: Literal["template-object-cleanup/v1"] = "template-object-cleanup/v1"
    source_digest: str
    source_part: str
    shape_id: str
    shape_digest: str
    reason: Literal["proven_nonrendering", "redundant_empty_band", "redundant_empty_box"]
    bounds: FrameRect | None = None


class SvgTemplateFrame(FrameModel):
    schema_version: Literal["svg-template-frame/v1", "svg-template-frame/v2", "svg-template-frame/v3"] = "svg-template-frame/v1"
    frame_id: str
    source_page: int = Field(ge=0)
    source_digest: str
    source_canvas: DocumentCanvasMetadata
    role: Literal["cover", "contents", "section", "body", "ending"] = "body"
    elements: tuple[SvgTemplateFrameElement, ...]
    body_region: FrameRect
    forbidden_regions: tuple[FrameRect, ...] = ()
    dynamic_fields: tuple[str, ...] = ()
    font_manifest: SvgTemplateFontManifest
    issues: tuple[FrameIssue, ...] = ()
    digest: str
    fixed_glyph_preview: SvgTemplateFixedGlyphPreview | None = None
    cleanup_receipts: tuple[SvgTemplateCleanupReceipt, ...] = Field(default=(), max_length=2000)
    cleanup_candidates: tuple[SvgTemplateCleanupCandidate, ...] | None = Field(default=None, max_length=2000)

    @model_serializer(mode="wrap")
    def serialize_glyph_authority(self, handler):
        value = handler(self)
        if self.fixed_glyph_preview is None:
            value.pop("fixed_glyph_preview", None)
        if not self.cleanup_receipts:
            value.pop("cleanup_receipts", None)
        if self.cleanup_candidates is None:
            value.pop("cleanup_candidates", None)
        return value

    @model_validator(mode="after")
    def validate_native_version(self):
        subtitles = [e for e in self.elements if e.dynamic_key == "subtitle"
                     or (e.header_field is not None and e.header_field.key == "subtitle")]
        if subtitles or "subtitle" in self.dynamic_fields:
            if (self.role != "cover" or len(subtitles) != 1 or self.dynamic_fields.count("subtitle") != 1
                    or subtitles[0].kind != "text" or subtitles[0].layer != "foreground"
                    or subtitles[0].dynamic_key != "subtitle" or subtitles[0].header_field is None
                    or subtitles[0].header_field.key != "subtitle"):
                raise ValueError("svg_template_subtitle_selection_required")
        if "governing" in self.dynamic_fields and not any(
                element.header_field is not None and element.header_field.key == "governing"
                for element in self.elements):
            raise ValueError("svg_template_governing_selection_required")
        for element in self.elements:
            reviewed_governing = element.header_field is not None and element.header_field.key == "governing"
            if (element.dynamic_key == "governing") != reviewed_governing:
                raise ValueError("svg_template_governing_selection_required")
            owned = element.native_fixed_text is not None
            if (self.schema_version.endswith("/v1") and owned) or (
                self.schema_version.endswith(("/v2", "/v3")) and owned != (element.kind == "text" and element.dynamic_key is None)
            ):
                raise ValueError("svg_template_native_layout_version_mismatch")
        if (self.schema_version.endswith("/v3")) != (self.fixed_glyph_preview is not None):
            raise ValueError("svg_template_glyph_version_mismatch")
        if self.fixed_glyph_preview is not None and (self.dynamic_fields or any(e.dynamic_key for e in self.elements)):
            raise ValueError("svg_template_glyph_dynamic_text_unsupported")
        return self


class SvgTemplatePackage(FrameModel):
    schema_version: Literal["svg-template-package/v1", "svg-template-package/v2", "svg-template-package/v3"] = "svg-template-package/v1"
    compiler_version: Literal["ooxml-frame/1", "ooxml-frame/2", "ooxml-frame/3"] = "ooxml-frame/1"
    source_digest: str
    source_canvas: DocumentCanvasMetadata
    frames: tuple[SvgTemplateFrame, ...]
    body_evidence: tuple[SvgTemplateBodyEvidence, ...]
    shared_body_frame_id: str | None = None
    assets: tuple[SvgTemplateAsset, ...] = ()
    font_manifest: SvgTemplateFontManifest
    issues: tuple[FrameIssue, ...] = ()
    registration_state: Literal["review-required", "failed"] = "review-required"
    font_substitutions: tuple[SvgTemplateFontSubstitution, ...] = ()
    unavailable_fonts: tuple[SvgTemplateUnavailableFont, ...] = ()
    component_style: SvgTemplateComponentStyle | None = None
    body_composition: SvgTemplateBodyComposition | None = None
    digest: str

    @model_validator(mode="after")
    def validate_native_version(self):
        if self.shared_body_frame_id is not None and not any(
            frame.frame_id == self.shared_body_frame_id and frame.role == "body" for frame in self.frames
        ):
            raise ValueError("svg_template_shared_body_frame_invalid")
        version = self.schema_version.rsplit("/v", 1)[1]
        if self.compiler_version != "ooxml-frame/" + version or any(
            frame.schema_version != "svg-template-frame/v" + version for frame in self.frames
        ):
            raise ValueError("svg_template_native_layout_version_mismatch")
        return self

    @model_validator(mode="before")
    @classmethod
    def hydrate_font_references(cls, value):
        if isinstance(value, dict) and isinstance(value.get("font_manifest"), dict) and "frames" in value:
            from models.svg_template_codec import unpack_package_fonts
            return unpack_package_fonts(value)
        return value

    @model_serializer(mode="wrap")
    def serialize_font_references(self, handler):
        from models.svg_template_codec import pack_package_fonts
        value = handler(self)
        if not self.font_substitutions:
            value.pop("font_substitutions", None)
        if not self.unavailable_fonts:
            value.pop("unavailable_fonts", None)
        if self.component_style is None:
            value.pop("component_style", None)
        if self.body_composition is None:
            value.pop("body_composition", None)
        if self.shared_body_frame_id is None:
            value.pop("shared_body_frame_id", None)
        if "frames" in value and "font_manifest" in value:
            return pack_package_fonts(value)
        return value


class SvgTemplateFrameAdaptation(FrameModel):
    schema_version: Literal["svg-template-frame-adaptation/v1", "svg-template-frame-adaptation/v2", "svg-template-frame-adaptation/v3"] = "svg-template-frame-adaptation/v1"
    adaptation_id: str
    revision: int = 1
    source_frame_digest: str
    target_canvas: DocumentCanvasMetadata
    policy_digest: str
    frame: SvgTemplateFrame
    digest: str

    @model_validator(mode="after")
    def validate_native_version(self):
        version = self.frame.schema_version.rsplit("/v", 1)[1]
        native = version in {"2", "3"}
        if not self.schema_version.endswith("/v" + version) or (native and self.target_canvas != self.frame.source_canvas):
            raise ValueError("svg_template_native_layout_version_mismatch")
        return self
