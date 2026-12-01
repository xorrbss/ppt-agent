"""Approved v3 glyphs reach vector PDF through the authenticated export wire."""
from __future__ import annotations

import asyncio
from copy import deepcopy
from dataclasses import replace
import json
import time
from types import SimpleNamespace
import uuid

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c
import pytest

from test_svg_template_glyph_frame_fallback import (  # noqa: F401 - shared approved-v3 fixtures
    CONTENTS, _Stores, _authored_page, _ctx, browser, snapshot,
)
from test_svg_vector_pdf_export import MemoryStore, _page_texts, requires_chrome
from services.isolated_worker_contracts import ArtifactRef
from services.authored_canvas import canvas_metadata_for_aspect_ratio
from services.svg_export_bundle import build_svg_export_bundle
from services.svg_pdf_glyph_export import (
    MAX_PDF_GLYPH_PREVIEWS_BYTES, build_pdf_glyph_previews, encode_pdf_glyph_previews,
    load_pdf_glyph_previews, pdf_glyph_previews_reference, validate_pdf_glyph_bindings,
)
from services.svg_templates.frame_fonts import font_validation_scope
from services.trusted_executor.wire_bundle_references import _input_bundle_references
from services.trusted_executor.worker_dispatcher import TrustedWorkerWireError
from utils.hashing import canonical_json_digest
from workers.public_svg_export_worker import execute_svg_export


def _prepared(snapshot, tmp_path):
    ctx, stores = _ctx(snapshot), _Stores()
    payloads = [_authored_page(ctx, stores, index)[0] for index in range(len(CONTENTS))]
    slides = [SimpleNamespace(index=index, svg_content=payload["svg_content"], content={
        "source": CONTENTS[index], "svgReceipt": {k: v for k, v in payload.items() if k != "svg_content"},
        "svgAssetManifest": payload["svgAssetManifest"]}) for index, payload in enumerate(payloads)]
    previews = build_pdf_glyph_previews(snapshot, slides)
    assert len(previews["authorities"]) == 1 and len(previews["pages"]) == len(CONTENTS)
    store, operation = MemoryStore(tmp_path), uuid.uuid4()
    refs = [store.put(slide.svg_content.encode(), operation_id=operation, kind="slide-svg", media_type="image/svg+xml")
            for slide in slides]
    manifest = snapshot["svg_template"]["package"]["font_manifest"]
    furniture = [slide.content["svgReceipt"]["system_furniture"] for slide in slides]
    bundle = build_svg_export_bundle(claim=SimpleNamespace(expected_revision=1),
        slide_refs=[ref.to_wire() for ref in refs], source_digests=[ref.sha256 for ref in refs],
        notes=[""] * len(slides), canvas=canvas_metadata_for_aspect_ratio("16:9").model_dump(mode="json", by_alias=True),
        export_format="pdf", font_embedding=False, assets=[None] * len(slides),
        font_manifest=manifest, system_furniture=furniture, pdf_fixed_glyph_previews=previews)
    payload = encode_pdf_glyph_previews(bundle.pop("pdfFixedGlyphPreviews"))
    glyph_ref = store.put(payload, operation_id=operation, kind="checkpoint", media_type="application/json")
    glyph_ref = replace(glyph_ref, retention_class="ephemeral")
    bundle["pdfFixedGlyphPreviewsRef"] = {"artifactRef": glyph_ref.to_wire(),
                                          "previewsDigest": canonical_json_digest(previews)}
    encoded = json.dumps(bundle).encode()
    ref = store.put(encoded, operation_id=operation, kind="export-bundle", media_type="application/json")
    path = tmp_path / "bundle.json"
    path.write_bytes(encoded)
    job = SimpleNamespace(role="export", operation_id=operation, input_artifact=ref,
                          deadline_epoch_seconds=time.time() + 120)
    return job, store, bundle, previews, path


@requires_chrome
def test_approved_glyph_authority_reaches_measured_vector_pdf(snapshot, browser, tmp_path):
    with font_validation_scope():
        job, store, bundle, previews, path = _prepared(snapshot, tmp_path)
        assert _input_bundle_references(job, path)[-1].artifact_id == pdf_glyph_previews_reference(bundle, job).artifact_id
        assert load_pdf_glyph_previews(bundle, job, store) == previews
        output = asyncio.run(execute_svg_export(job, store))
    readback = output.evidence["structuralReadback"]
    assert readback["slideCount"] == 3 and readback["vectorText"] is True
    assert readback["fontReadback"]["allFontsEmbedded"] is True
    assert output.evidence["pdfTextLayer"] == "vector"
    glyphs = readback["fixedGlyphPreviews"]["pages"]
    assert [page["pageIndex"] for page in glyphs] == [0, 1, 2]
    assert all(page["fixedTextRendering"] == "vector-paths" for page in glyphs)
    assert all(page["sourceDisplaySvgDigest"] == page["exportDisplaySvgDigest"] for page in glyphs)
    with pdfium.PdfDocument(store.read(output.artifact)) as document:
        text = _page_texts(document)
        for index, content in enumerate(CONTENTS):
            assert content.splitlines()[0][2:] in text[index]
            assert "Fixed header" not in text[index] and "Fixed footer" not in text[index]
            page = document[index]
            try:
                assert len(list(page.get_objects(filter=(pdfium_c.FPDF_PAGEOBJ_PATH,)))) > 10
            finally:
                page.close()


def test_pdf_glyph_transport_and_authority_fail_closed(snapshot, browser, tmp_path):
    with font_validation_scope():
        job, store, bundle, previews, path = _prepared(snapshot, tmp_path)
        for field, value in (("ownerId", str(uuid.uuid4())), ("tenantId", "other"),
                             ("createdByOperationId", str(uuid.uuid4())), ("kind", "slide-svg"),
                             ("mediaType", "text/plain"), ("retentionClass", "checkpoint"),
                             ("sizeBytes", MAX_PDF_GLYPH_PREVIEWS_BYTES + 1)):
            damaged = deepcopy(bundle)
            damaged["pdfFixedGlyphPreviewsRef"]["artifactRef"][field] = value
            path.write_text(json.dumps(damaged), encoding="utf-8")
            with pytest.raises(TrustedWorkerWireError, match="trusted_worker_pdf_glyph_previews_invalid"):
                _input_bundle_references(job, path)
        damaged = deepcopy(bundle)
        damaged["pdfFixedGlyphPreviewsRef"]["previewsDigest"] = "sha256:" + "0" * 64
        with pytest.raises(ValueError, match="svg_pdf_glyph_previews_digest_mismatch"):
            load_pdf_glyph_previews(damaged, job, store)
        ref = pdf_glyph_previews_reference(bundle, job)
        damaged_store = SimpleNamespace(read=lambda _reference: store.blobs[ref.artifact_id] + b" ")
        with pytest.raises(ValueError, match="svg_pdf_glyph_previews_artifact_mismatch"):
            load_pdf_glyph_previews(bundle, job, damaged_store)
        sources = [store.read(ArtifactRef.from_wire(slide["artifactRef"])).decode() for slide in bundle["slides"]]
        validate_pdf_glyph_bindings(previews, bundle["slides"], sources, bundle["fontManifest"])
        for changed in ("source", "authority", "missing"):
            bad = deepcopy(previews)
            if changed == "source":
                bad["pages"][0]["canonicalSvgDigest"] = "sha256:" + "0" * 64
            elif changed == "authority":
                bad["authorities"][bad["pages"][0]["authorityDigest"]]["frame_id"] = "unbound"
            else:
                bad["pages"][0] = None
            with pytest.raises(ValueError):
                validate_pdf_glyph_bindings(bad, bundle["slides"], sources, bundle["fontManifest"])
