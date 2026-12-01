"""Operation-bound transport of approved template glyphs for vector PDF export."""
from __future__ import annotations

import hashlib
import json
import re

from models.svg_template_glyph import SvgTemplateFixedGlyphPreview
from services.isolated_worker_contracts import ArtifactRef
from utils.hashing import canonical_json_digest

MAX_PDF_GLYPH_PREVIEWS_BYTES = 32 * 1024 * 1024
PDF_GLYPH_PREVIEWS_SCHEMA = "svg-pdf-fixed-glyph-previews/v1"
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


def validate_pdf_glyph_previews(value, *, slide_count=None):
    if (not isinstance(value, dict) or set(value) != {"schemaVersion", "pages", "authorities"}
            or value["schemaVersion"] != PDF_GLYPH_PREVIEWS_SCHEMA
            or not isinstance(value["pages"], list) or not 1 <= len(value["pages"]) <= 100
            or (slide_count is not None and len(value["pages"]) != slide_count)
            or not isinstance(value["authorities"], dict) or not 1 <= len(value["authorities"]) <= 100):
        raise ValueError("svg_pdf_glyph_previews_invalid")
    referenced = set()
    for page in value["pages"]:
        if page is None:
            continue
        if (not isinstance(page, dict)
                or set(page) != {"authorityDigest", "canonicalSvgDigest", "sourceDisplayDigest"}
                or any(not isinstance(v, str) or _DIGEST.fullmatch(v) is None for v in page.values())):
            raise ValueError("svg_pdf_glyph_previews_invalid")
        referenced.add(page["authorityDigest"])
    if referenced != set(value["authorities"]):
        raise ValueError("svg_pdf_glyph_authority_set_mismatch")
    for digest, authority in value["authorities"].items():
        if SvgTemplateFixedGlyphPreview.model_validate(authority).authority_digest != digest:
            raise ValueError("svg_pdf_glyph_authority_digest_mismatch")
    return value


def build_pdf_glyph_previews(snapshot, slides):
    """Read only validated, saved v3 frame authorities; never synthesize a capture."""
    from services.svg_templates.chapters import chapter_from_context
    from services.svg_templates.frame_glyphs import validate_frame_glyph_authority
    from services.svg_templates.generation import context_frame, validate_template_publication_page

    pages, authorities = [], {}
    for index, slide in enumerate(slides):
        content = slide.content or {}
        receipt = content.get("svgReceipt") or {}
        page_context = receipt.get("svg_template_page")
        frame = context_frame(snapshot, page_context)
        if frame.schema_version != "svg-template-frame/v3":
            pages.append(None)
            continue
        payload = {**receipt, "svg_content": slide.svg_content,
                   **({"svgAssetManifest": content["svgAssetManifest"]} if "svgAssetManifest" in content else {})}
        validate_template_publication_page(snapshot, payload, index=index, count=len(slides),
            content=content.get("source"), chapter=chapter_from_context(page_context))
        authority = validate_frame_glyph_authority(frame)
        marker = receipt["fixedGlyphPreview"]
        authorities[authority.authority_digest] = authority.model_dump(mode="json")
        pages.append({"authorityDigest": authority.authority_digest,
                      "canonicalSvgDigest": marker["canonicalSvgDigest"],
                      "sourceDisplayDigest": marker["screenDisplaySvgDigest"]})
    if not authorities:
        return None
    return validate_pdf_glyph_previews({"schemaVersion": PDF_GLYPH_PREVIEWS_SCHEMA,
                                       "pages": pages, "authorities": authorities})


def encode_pdf_glyph_previews(value):
    validate_pdf_glyph_previews(value)
    payload = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
    if len(payload) > MAX_PDF_GLYPH_PREVIEWS_BYTES:
        raise ValueError("svg_pdf_glyph_previews_too_large")
    return payload


def pdf_glyph_previews_reference(value, job):
    if "pdfFixedGlyphPreviewsRef" not in value:
        return None
    binding = value["pdfFixedGlyphPreviewsRef"]
    if (value.get("exportFormat") != "pdf" or not isinstance(binding, dict)
            or set(binding) != {"artifactRef", "previewsDigest"}
            or not isinstance(binding["previewsDigest"], str)
            or _DIGEST.fullmatch(binding["previewsDigest"]) is None
            or not isinstance(binding["artifactRef"], dict)):
        raise ValueError("svg_pdf_glyph_previews_reference_invalid")
    ref = ArtifactRef.from_wire(binding["artifactRef"])
    if (ref.kind != "checkpoint" or ref.media_type != "application/json"
            or ref.owner_id != job.input_artifact.owner_id or ref.tenant_id != job.input_artifact.tenant_id
            or ref.created_by_operation_id != job.operation_id
            or ref.created_by_operation_id != job.input_artifact.created_by_operation_id
            or ref.retention_class != "ephemeral"):
        raise ValueError("svg_pdf_glyph_previews_binding_mismatch")
    if not 0 < ref.size_bytes <= MAX_PDF_GLYPH_PREVIEWS_BYTES:
        raise ValueError("svg_pdf_glyph_previews_too_large")
    return ref


def load_pdf_glyph_previews(value, job, store):
    ref = pdf_glyph_previews_reference(value, job)
    if ref is None:
        return None
    payload = store.read(ref)
    if len(payload) != ref.size_bytes or hashlib.sha256(payload).hexdigest() != ref.sha256:
        raise ValueError("svg_pdf_glyph_previews_artifact_mismatch")
    previews = validate_pdf_glyph_previews(json.loads(payload), slide_count=len(value["slides"]))
    if canonical_json_digest(previews) != value["pdfFixedGlyphPreviewsRef"]["previewsDigest"]:
        raise ValueError("svg_pdf_glyph_previews_digest_mismatch")
    return previews


def validate_pdf_glyph_bindings(previews, slides, sources, font_manifest):
    """Join each transported authority to the existing attested template furniture."""
    from models.svg_template_frame import SvgTemplateFontManifest, SvgTemplateNativeFixedText
    from services.svg_contract import source_digest

    pages = previews["pages"] if previews is not None else [None] * len(slides)
    for entry, source, page in zip(slides, sources, pages, strict=True):
        binding = (entry.get("systemFurniture") or {}).get("generated_template_frame") or {}
        v3 = binding.get("schema_version") == "svg-template-furniture/v3"
        if (page is not None) != v3:
            raise ValueError("svg_pdf_glyph_previews_required" if v3 else "svg_pdf_glyph_version_mismatch")
        if page is None:
            continue
        authority = SvgTemplateFixedGlyphPreview.model_validate(previews["authorities"][page["authorityDigest"]])
        manifest = SvgTemplateFontManifest.model_validate(font_manifest)
        records = binding.get("native_fixed_text") or {}
        if (page["canonicalSvgDigest"] != source_digest(source)
                or authority.authority_digest != binding.get("fixed_glyph_preview_digest")
                or authority.frame_id != (binding.get("page_context") or {}).get("frame_id")
                or authority.approved_font_digest not in {asset.digest for asset in manifest.assets}
                or {obj.svg_text_id for obj in authority.text_objects} != set(records)):
            raise ValueError("svg_pdf_glyph_previews_binding_mismatch")
        for obj in authority.text_objects:
            record = SvgTemplateNativeFixedText.model_validate(records[obj.svg_text_id])
            if (record.svg_text_digest != obj.svg_text_digest or record.text_digest != obj.text_digest
                    or record.source_digest != authority.source_pptx_digest
                    or record.font_digests != (authority.approved_font_digest,)):
                raise ValueError("svg_pdf_glyph_previews_binding_mismatch")
