"""Vector PDF delivery for the isolated SVG export worker.

Each slide's admitted wrapper is printed by Chromium (``Page.printToPDF``) to a
single-page PDF, so SVG ``<text>`` stays selectable text with its fonts
embedded; the pages are then merged in order with pdfium. The raster
compositor in ``workers.public_export_worker._build_pdf`` is not used here.
"""

from __future__ import annotations

from pathlib import Path

from services.document_canvas import canvas_physical_size
from workers.public_worker_runtime import PublicWorkerExecutionError

EMU_PER_INCH = 914_400
EMU_PER_POINT = 12_700
# pdfium reports sizes in points; Chromium rounds the paper to device units.
_PAGE_SIZE_TOLERANCE_PT = 1.0
PDF_FONT_READBACK_SCHEMA = "svg-pdf-font-readback/v1"


def admit_slide_wrapper_html(html: str):
    """Admit one slide wrapper page through the renderer policy.

    The wrapper is tried as authored HTML first and as static output HTML
    second; trusted SVG fonts are then materialized into the admitted page.
    """
    from utils.renderer_isolation import (
        RendererPolicyError,
        admit_authored_html,
        admit_static_output_html,
    )

    try:
        admitted = admit_authored_html(html)
    except RendererPolicyError:
        try:
            admitted = admit_static_output_html(html)
        except RendererPolicyError as static_error:
            raise PublicWorkerExecutionError(
                "public_render_policy_rejected"
            ) from static_error
    try:
        from services.svg_renderer import materialize_trusted_svg_fonts
        return materialize_trusted_svg_fonts(html, admitted)
    except ValueError as error:
        raise PublicWorkerExecutionError("public_render_trusted_font_invalid") from error


def _slide_wrappers(sources, admitted_assets, canvas, *, font_manifest=None, canonical_sources=None,
                    fixed_glyph_previews=None, glyph_readback=None):
    from services.svg_renderer import svg_preview_html

    # Asset SVGs already passed canonical admission and an authenticated
    # manifest/decoder check. Never feed expanded base64 through the
    # legacy canonical-source size limit a second time.
    wrappers = []
    for index, (source, admitted) in enumerate(zip(sources, admitted_assets, strict=True)):
        if admitted is None:
            wrapper = svg_preview_html(source, width=canvas.width_px, height=canvas.height_px,
                                       font_manifest=font_manifest)
            admitted = admit_slide_wrapper_html(wrapper)
        if font_manifest is not None:
            from services.svg_renderer import materialize_template_manifest_admitted
            canonical = canonical_sources[index] if canonical_sources is not None else source
            admitted = materialize_template_manifest_admitted(admitted, font_manifest, canonical)
        page = fixed_glyph_previews["pages"][index] if fixed_glyph_previews is not None else None
        if page is not None:
            from dataclasses import replace
            from services.svg_renderer import _svg_fragment, template_manifest_font_css
            from utils.svg_template_glyph_materialization import materialize_fixed_glyph_svg
            if font_manifest is None or canonical_sources is None:
                raise PublicWorkerExecutionError("svg_pdf_glyph_previews_context_missing")
            match = _svg_fragment(admitted.html)
            if match is None:
                raise PublicWorkerExecutionError("svg_pdf_glyph_wrapper_invalid")
            authority = fixed_glyph_previews["authorities"][page["authorityDigest"]]
            try:
                result = materialize_fixed_glyph_svg(canonical_sources[index], match.group(1), authority,
                    trusted_font_css=template_manifest_font_css(font_manifest, canonical_sources[index]))
            except (ValueError, TypeError, KeyError) as error:
                raise PublicWorkerExecutionError("svg_pdf_glyph_materialization_invalid") from error
            admitted = replace(admitted, html=admitted.html[:match.start(1)] + result.svg + admitted.html[match.end(1):],
                asset_digests=tuple(dict.fromkeys((*admitted.asset_digests, result.authority_digest,
                                                 result.materializer_code_digest))))
            if glyph_readback is not None:
                glyph_readback.append({"pageIndex": index, "authorityDigest": result.authority_digest,
                    "materializerCodeDigest": result.materializer_code_digest,
                    "canonicalSvgDigest": result.canonical_digest,
                    "sourceDisplaySvgDigest": page["sourceDisplayDigest"],
                    "exportDisplaySvgDigest": result.display_digest,
                    "fixedTextRendering": "vector-paths"})
        wrappers.append(admitted)
    return wrappers


def merge_single_page_pdfs(pdfs, target: Path, *, page_size_pt) -> None:
    """Merge one-page PDFs in order into ``target``; fail closed on shape."""
    import pypdfium2 as pdfium

    expected_width, expected_height = page_size_pt
    merged = pdfium.PdfDocument.new()
    try:
        for payload in pdfs:
            single = pdfium.PdfDocument(payload)
            try:
                if len(single) != 1:
                    raise PublicWorkerExecutionError("svg_export_pdf_page_count_mismatch")
                page = single[0]
                try:
                    width, height = page.get_size()
                finally:
                    page.close()
                if (abs(width - expected_width) > _PAGE_SIZE_TOLERANCE_PT
                        or abs(height - expected_height) > _PAGE_SIZE_TOLERANCE_PT):
                    raise PublicWorkerExecutionError("svg_export_pdf_page_size_mismatch")
                merged.import_pages(single)
            finally:
                single.close()
        if len(merged) != len(pdfs):
            raise PublicWorkerExecutionError("svg_export_pdf_page_count_mismatch")
        merged.save(target)
    finally:
        merged.close()


def pdf_structural_readback(source: Path | bytes) -> dict:
    """Measure text objects and their reported font identities in the final PDF.

    BaseFont names describe PDF resources; they do not prove source-font parity.
    Font counts deduplicate the reported name and embedding state across pages.
    """
    import ctypes
    import pypdfium2 as pdfium
    import pypdfium2.raw as pdfium_c

    pages = []
    all_fonts = set()
    with pdfium.PdfDocument(source) as document:
        for index in range(len(document)):
            page = document[index]
            page_fonts = set()
            text_count = 0
            try:
                for obj in page.get_objects(filter=(pdfium_c.FPDF_PAGEOBJ_TEXT,), max_depth=15):
                    text_count += 1
                    font = pdfium_c.FPDFTextObj_GetFont(obj.raw)
                    if not font:
                        raise PublicWorkerExecutionError("svg_export_pdf_font_readback_invalid")
                    size = pdfium_c.FPDFFont_GetBaseFontName(font, None, 0)
                    buffer = ctypes.create_string_buffer(max(1, size))
                    if size:
                        pdfium_c.FPDFFont_GetBaseFontName(font, buffer, size)
                    name = buffer.value.decode("utf-8", "replace")
                    embedded = pdfium_c.FPDFFont_GetIsEmbedded(font)
                    if embedded not in (0, 1):
                        raise PublicWorkerExecutionError("svg_export_pdf_font_readback_invalid")
                    page_fonts.add((name, embedded == 1))
            finally:
                page.close()
            all_fonts.update(page_fonts)
            pages.append({"pageIndex": index, "textObjectCount": text_count,
                          "fonts": [{"baseFont": name, "embedded": embedded}
                                    for name, embedded in sorted(page_fonts)]})
    return {"slideCount": len(pages), "rasterized": False,
            "vectorText": any(page["textObjectCount"] for page in pages),
            "fontReadback": {"schemaVersion": PDF_FONT_READBACK_SCHEMA, "pages": pages,
                             "fontCount": len(all_fonts),
                             "allFontsEmbedded": all(embedded for _name, embedded in all_fonts)
                             if all_fonts else None}}


def export_svg_pdf(sources, admitted_assets, canvas, target: Path, *, timeout: int,
                   font_manifest=None, canonical_sources=None, fixed_glyph_previews=None) -> dict:
    """Print every slide to vector PDF and write the merged deck to ``target``."""
    from utils.authored_renderer_session import print_admitted_htmls_to_pdf_over_pipe

    glyph_readback = []
    wrappers = _slide_wrappers(sources, admitted_assets, canvas, font_manifest=font_manifest,
                               canonical_sources=canonical_sources, fixed_glyph_previews=fixed_glyph_previews,
                               glyph_readback=glyph_readback)
    width_emu, height_emu = canvas_physical_size(canvas)
    pdfs = print_admitted_htmls_to_pdf_over_pipe(
        wrappers, timeout, width_px=canvas.width_px, height_px=canvas.height_px,
        paper_width_in=width_emu / EMU_PER_INCH, paper_height_in=height_emu / EMU_PER_INCH,
    )
    if len(pdfs) != len(sources):
        raise PublicWorkerExecutionError("svg_export_render_slide_count_mismatch")
    merge_single_page_pdfs(
        pdfs, target, page_size_pt=(width_emu / EMU_PER_POINT, height_emu / EMU_PER_POINT),
    )
    readback = pdf_structural_readback(target)
    if glyph_readback:
        readback["fixedGlyphPreviews"] = {"schemaVersion": "svg-pdf-fixed-glyph-readback/v1", "pages": glyph_readback}
    return readback
