"""Admission-side validation of svg source-preservation receipts for export."""
from __future__ import annotations

from services.public_export_errors import PublicExportOperationError
from services.svg_contract import source_digest as svg_source_digest


def page_svg_digest(receipt, svg):
    """The digest a source export reports for a page.

    A page with a receipt reports the bytes its receipt binds; a failure
    placeholder (``None`` receipt, see :func:`source_preservation_receipts`)
    claims no source and reports its own bytes.
    """
    return receipt["svg_digest"] if receipt is not None else svg_source_digest(svg)


def source_receipts_present(receipts):
    """The receipts of a source deck without its failure placeholders."""
    return [receipt for receipt in receipts or () if receipt is not None]


def _validate_chart_bindings(receipt, snapshot, *, whole_page):
    """Bind admission to the generation chart proof; sealed source replay follows.

    Checking a declaration against its numeric digest does not establish source
    truth on its own. ``sealed_whole_page_manifest`` still replays every chart
    against the owner-bound original, including its drawing and source values.
    """
    bindings = [item for item in receipt["bindings"] if item.get("kind") == "chart"]
    records = receipt.get("source_native_charts", [])
    if not bindings and not records:
        return
    from services.svg_source_charts import (
        chart_semantics, validate_source_chart_contract,
    )
    from services.source_content.digests import digest_json
    from services.generation_core.native_objects.payload import parse_chart_payload

    try:
        contract = validate_source_chart_contract(receipt.get("source_chart_contract"))
        if (not whole_page or contract is None or snapshot.get("source_chart_contract") != contract
                or not isinstance(records, list) or len(records) != len(bindings)):
            raise ValueError("chart_contract_or_coverage_invalid")
        identities = {(item["source_id"], item["element_id"]) for item in bindings}
        if (len(identities) != len(bindings)
                or any(not isinstance(record, dict) for record in records)
                or {(record.get("source_id"), record.get("element_id")) for record in records} != identities):
            raise ValueError("chart_binding_mismatch")
        for record in records:
            declaration = record.get("declaration")
            if (record.get("axis_policy") != contract["axisPolicy"]
                    or not isinstance(declaration, dict) or declaration.get("kind") != "chart"
                    or declaration.get("id") != record["element_id"]
                    or any(not isinstance(record.get(key), str) or not record[key].startswith("sha256:")
                           for key in ("content_digest", "native_source_digest", "numeric_digest", "projection_digest"))):
                raise ValueError("chart_proof_invalid")
            semantics = chart_semantics(parse_chart_payload(chart_semantics(declaration["raw"])))
            if (semantics["chartType"] not in contract["supportedChartTypes"]
                    or digest_json(semantics) != record["numeric_digest"]):
                raise ValueError("chart_numeric_mismatch")
    except (ValueError, TypeError, KeyError) as error:
        raise PublicExportOperationError("svg_source_export_chart_binding_invalid") from error


def source_preservation_receipts(presentation, slides, canvas):
    theme = presentation.theme if isinstance(presentation.theme, dict) else {}
    svg_theme = theme.get("svg") if isinstance(theme.get("svg"), dict) else {}
    marker = svg_theme.get("sourcePreservation")
    receipts = [
        (slide.content or {}).get("svgReceipt", {}).get("source_preservation")
        if isinstance((slide.content or {}).get("svgReceipt"), dict) else None
        for slide in slides
    ]
    if marker is None and not any(receipt is not None for receipt in receipts):
        return None
    if (not isinstance(marker, dict)
            or set(marker) != {"schemaVersion", "manifestDigest", "pageCount"}
            or marker.get("schemaVersion") != "svg-source-preservation/v1"
            or marker.get("pageCount") != len(slides)):
        raise PublicExportOperationError("svg_source_export_marker_invalid")
    from services.svg_templates.source_restyle import validate_source_template_export
    from services.authored_canvas import presentation_canvas_metadata
    try:
        validate_source_template_export(svg_theme.get("styleSnapshot", {}), marker, receipts,
                                        presentation_canvas_metadata(presentation.theme))
    except ValueError as error:
        raise PublicExportOperationError(str(error)) from error
    from services.svg_page_publication import (
        failure_placeholder_page, quality_failure_flagged, source_visibility_flagged)
    manifest_digest = marker.get("manifestDigest")
    source_digest = None
    for index, (slide, receipt) in enumerate(zip(slides, receipts, strict=True)):
        page_receipt = (slide.content or {}).get("svgReceipt") or {}
        if receipt is None and failure_placeholder_page(page_receipt):
            continue  # not the source page: it claims no receipt and publishes flagged
        if not isinstance(receipt, dict):
            raise PublicExportOperationError("svg_source_export_receipt_required")
        # A measured quality failure and an unverified browser readback are
        # page flags; every receipt still binds these bytes to the source.
        quality_flagged = quality_failure_flagged(page_receipt)
        expected = {
            "contract_version": "svg-source-preservation/v1",
            "manifest_digest": manifest_digest,
            "source_page_index": index,
            "page_count": len(slides),
            "svg_digest": svg_source_digest(slide.svg_content),
            "canvas": {"width": canvas.width_px, "height": canvas.height_px},
        }
        if any(receipt.get(key) != value for key, value in expected.items()):
            raise PublicExportOperationError("svg_source_export_receipt_input_mismatch")
        if receipt.get("rendering_verified") is not True and not source_visibility_flagged(page_receipt):
            raise PublicExportOperationError("svg_source_export_rendering_unverified")
        pinned_template = svg_theme.get("styleSnapshot", {}).get("source_template")
        whole_page = receipt.get("source_authoring_contract") == {"version": "svg-source-whole-page/v1"}
        if pinned_template and not whole_page and receipt.get("layout_schema_version") != "svg-source-layout/v2":
            raise PublicExportOperationError("svg_source_export_template_contract_required")
        if whole_page:
            snapshot = svg_theme.get("styleSnapshot", {})
            from services.source_content.retention import retention_policy
            if (receipt.get("source_content_retention") or {}).get("policy") != retention_policy(snapshot):
                raise PublicExportOperationError("svg_source_retention_pin_mismatch")
            quality = (slide.content or {}).get("svgReceipt", {}).get("quality", {})
            if (snapshot.get("source_authoring_contract") != receipt["source_authoring_contract"]
                    or not isinstance(pinned_template, dict)
                    or pinned_template.get("composition_mode") != "free-svg"
                    or receipt.get("style_digest") != snapshot.get("digest")
                    or receipt.get("layout_schema_version") is not None
                    or quality.get("source_digest") != receipt["svg_digest"]
                    or (quality.get("passed") is not True and not quality_flagged)
                    or quality.get("measurement_complete") is not True):
                raise PublicExportOperationError("svg_source_export_whole_page_evidence_invalid")
        if receipt.get("layout_schema_version") == "svg-source-layout/v2":
            from services.svg_export_quality import TEMPLATE_CHECKS
            snapshot = svg_theme.get("styleSnapshot", {})
            template = snapshot.get("source_template", {})
            application = receipt.get("template_application", {})
            quality = (slide.content or {}).get("svgReceipt", {}).get("quality", {})
            free_composition = template.get("composition_mode") == "free-svg"
            layout_valid = (
                receipt.get("layout_id") == "free-svg" and application.get("composition_mode") == "free-svg"
                if free_composition else
                receipt.get("layout_id") in {layout["id"] for layout in template.get("layouts", [])}
            )
            if (not template.get("digest") or receipt.get("template_digest") != template["digest"]
                    or receipt.get("style_digest") != snapshot.get("digest")
                    or application.get("template_digest") != template["digest"]
                    or application.get("layout_id") != receipt.get("layout_id")
                    or not layout_valid
                    or application.get("passed") is not True
                    or any(application.get("checks", {}).get(c) is not True for c in TEMPLATE_CHECKS)):
                raise PublicExportOperationError("svg_source_export_template_evidence_invalid")
            if (quality.get("source_digest") != receipt["svg_digest"]
                    or (quality.get("passed") is not True and not quality_flagged)
                    or quality.get("measurement_complete") is not True):
                raise PublicExportOperationError("svg_source_export_geometry_evidence_invalid")
        checks = receipt.get("checks")
        if (not whole_page and (not isinstance(checks, dict)
                or any(checks.get(key) is not True for key in (
                    "source_ids_exact", "text_exact", "table_structure_exact", "image_occurrences_exact"
                )))):
            raise PublicExportOperationError("svg_source_export_preservation_failed")
        if not all(isinstance(receipt.get(key), str) and receipt[key] for key in (
            "manifest_digest", "source_digest", "source_page_id", "page_digest", "style_digest"
        ) + (() if whole_page else ("plan_digest",))):
            raise PublicExportOperationError("svg_source_export_receipt_invalid")
        if source_digest is None:
            source_digest = receipt["source_digest"]
        elif receipt["source_digest"] != source_digest:
            raise PublicExportOperationError("svg_source_export_source_digest_mismatch")
        bindings = receipt.get("bindings")
        frame_proof = receipt.get("source_frame_content")
        # Empty body bindings still require a composed, source-bound frame
        # receipt. The sealed manifest verifier replays its visible text proof.
        frame_only = (whole_page and isinstance(frame_proof, dict)
                      and frame_proof.get("version") == "svg-source-frame-content/v1"
                      and frame_proof.get("page_context", {}).get("source_header_bindings")
                      and receipt.get("template_composition", {}).get("body_receipt", {}).get(
                          "source_frame_content") == frame_proof)
        if not isinstance(bindings, list) or not bindings and not frame_only:
            raise PublicExportOperationError("svg_source_export_bindings_invalid")
        element_ids = [binding.get("element_id") for binding in bindings if isinstance(binding, dict)]
        if (len(element_ids) != len(bindings) or any(not value for value in element_ids)
                or len(set(element_ids)) != len(element_ids)):
            raise PublicExportOperationError("svg_source_export_bindings_invalid")
        for binding in bindings:
            kind = binding.get("kind")
            if kind not in {"text", "table_cell", "image", "shape", "chart"} or not binding.get("source_id"):
                raise PublicExportOperationError("svg_source_export_bindings_invalid")
            if kind in {"text", "table_cell"} and not isinstance(binding.get("text"), str):
                raise PublicExportOperationError("svg_source_export_text_binding_invalid")
            if kind == "image" and (not binding.get("slot_id") or not binding.get("asset_digest")):
                raise PublicExportOperationError("svg_source_export_image_binding_invalid")
        _validate_chart_bindings(receipt, svg_theme.get("styleSnapshot", {}), whole_page=whole_page)
    return receipts


async def sealed_whole_page_manifest(session, *, claim, presentation, slides, receipts):
    """Resolve the original owner-bound source record before authorizing export."""
    # A failure placeholder is None in ``receipts`` (see
    # ``source_preservation_receipts``): it claims no source page.
    present = source_receipts_present(receipts)
    if receipts is None or not any(
            r.get("source_authoring_contract") == {"version": "svg-source-whole-page/v1"}
            for r in present):
        return None
    if (presentation.owner_id != claim.owner_id
            or any(r.get("source_authoring_contract") != {"version": "svg-source-whole-page/v1"}
                   for r in present)
            or len({r.get("manifest_digest") for r in present}) != 1
            or len({r.get("source_digest") for r in present}) != 1):
        raise PublicExportOperationError("svg_source_export_whole_page_binding_invalid")
    from sqlalchemy import select
    from models.sql.source_content import SourceContentManifestRecord
    from services.source_content.errors import SourceContentError
    from services.source_content.manifest_store import _manifest_from_record
    from services.svg_source_layout import ValidatedSourcePages

    owner_predicate = (SourceContentManifestRecord.owner_id == claim.owner_id
                       if claim.owner_id is not None else SourceContentManifestRecord.owner_id.is_(None))
    rows = (await session.scalars(select(SourceContentManifestRecord).where(
        SourceContentManifestRecord.owner_scope == claim.owner_scope,
        owner_predicate,
        SourceContentManifestRecord.manifest_digest == present[0]["manifest_digest"],
        SourceContentManifestRecord.source_digest == present[0]["source_digest"]))).all()
    if len(rows) != 1:
        raise PublicExportOperationError("svg_source_export_manifest_binding_invalid")
    try:
        manifest = _manifest_from_record(rows[0], owner_id=claim.owner_id)
        # ORM attributes are read here, on the loop; the pure per-page proof then runs
        # off the event loop. Whole-manifest validation runs once per chart contract for
        # this call; each page's own receipt and bindings are still verified.
        svgs = [slide.svg_content for slide in slides]

        def verify_pages():
            verifier = ValidatedSourcePages(manifest)
            for index, (svg, receipt) in enumerate(zip(svgs, receipts, strict=True)):
                if receipt is not None:
                    verifier.verify_receipt(svg, receipt, index)

        import asyncio
        await asyncio.to_thread(verify_pages)
    except (ValueError, TypeError, KeyError, SourceContentError) as error:
        raise PublicExportOperationError("svg_source_export_manifest_proof_invalid") from error
    return {"ownerScope": claim.owner_scope,
            "manifestDigest": manifest.manifest_digest,
            "sourceDigest": manifest.source_digest,
            "manifest": manifest.model_dump(mode="json", by_alias=True)}
