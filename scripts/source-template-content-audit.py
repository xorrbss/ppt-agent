"""Read-only, full-document OOXML evidence for source/template generation.

The JSON contains source material and must remain local. Console output contains
only counts and evidence paths. This is a content audit, not a visual pass.
"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import posixpath
import re
import sys
import unicodedata
import xml.etree.ElementTree as ET
from zipfile import ZipFile

NS = {
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "c": "http://schemas.openxmlformats.org/drawingml/2006/chart",
    "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
}


def normal(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFC", text))


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def paragraph_text(node: ET.Element) -> list[str]:
    return [
        "".join(child.text or "" for child in p.iter() if child.tag == f"{{{NS['a']}}}t")
        for p in node.findall(".//a:p", NS)
    ]


def table_cell_text(cell: ET.Element) -> str:
    # A soft break and a paragraph boundary both separate rendered lines.
    return "\n".join(
        "".join("\n" if child.tag == f"{{{NS['a']}}}br" else child.text or ""
                for child in paragraph.iter()
                if child.tag in (f"{{{NS['a']}}}t", f"{{{NS['a']}}}br"))
        for paragraph in cell.findall(".//a:p", NS)
    )


def table_structure(table: ET.Element) -> dict:
    cells = [[(
        cell.get("gridSpan", "1"), cell.get("rowSpan", "1"),
        cell.get("hMerge", "0"), cell.get("vMerge", "0"),
        explicit_bullets(cell),
        [(i, marker.attrib) for i, p in enumerate(cell.findall(".//a:p", NS))
         for marker in p.findall("a:pPr/a:buAutoNum", NS)],
    ) for cell in row.findall("a:tc", NS)] for row in table.findall("a:tr", NS)]
    return {"columns": len(table.findall("a:tblGrid/a:gridCol", NS)), "cells": cells}


def cell_preserved(before: str, after: str) -> bool:
    # Only permit wrapping at an isolated ordinary space. Never collapse
    # whitespace, remove an existing break, or join/split a word.
    return len(before) == len(after) and all(
        left == right or (
            left == " " and right == "\n" and 0 < i < len(before) - 1
            and not before[i - 1].isspace() and not before[i + 1].isspace()
        )
        for i, (left, right) in enumerate(zip(before, after))
    )


def missing_tables(source: dict, output: dict) -> int:
    def records(page):
        structures = page.get("table_structures", [None] * len(page["tables"]))
        return list(zip(structures, page["tables"], strict=True))

    remaining = records(output)
    unmatched = []
    for record in records(source):
        if record in remaining:
            remaining.remove(record)
        else:
            unmatched.append(record)
    missing = 0
    for structure, rows in unmatched:
        for index, (other_structure, other_rows) in enumerate(remaining):
            if (structure is not None and structure == other_structure
                    and len(rows) == len(other_rows)
                    and all(len(row) == len(other) and all(
                        cell_preserved(x, y) for x, y in zip(row, other)
                    ) for row, other in zip(rows, other_rows))):
                remaining.pop(index)
                break
        else:
            missing += 1
    return missing


def explicit_bullets(node: ET.Element) -> list[dict]:
    """Record native markers separately. They are not literal source text."""
    result = []
    for index, paragraph in enumerate(node.findall(".//a:p", NS)):
        marker = paragraph.find("a:pPr/a:buChar", NS)
        if marker is not None and marker.get("char"):
            result.append({"paragraph": index, "char": marker.get("char")})
    return result


def chart_label_settings(chart: ET.Element) -> list[dict]:
    """Read explicit chart, series and point overrides without inferring Office defaults."""
    settings = []
    groups = [(None, group) for group in chart.findall(".//c:plotArea/*/c:dLbls", NS)]
    groups.extend((i, series.find("c:dLbls", NS)) for i, series in enumerate(chart.findall(".//c:ser", NS)))
    for series_index, defaults in groups:
        if defaults is None:
            continue
        for label in [defaults, *defaults.findall("c:dLbl", NS)]:
            index = label.find("c:idx", NS)
            item = {"series": series_index, "point": index.get("val") if index is not None else None}
            for key in ("numFmt", "showVal", "showPercent", "showCatName", "showSerName", "delete"):
                value = label.find(f"c:{key}", NS)
                if value is not None:
                    item[key] = value.get("formatCode") if key == "numFmt" else value.get("val", "1")
            if len(item) > 2:
                settings.append(item)
    return settings


def relationships(package: ZipFile, part: str) -> dict[str, dict]:
    parent, name = posixpath.split(part)
    relpath = posixpath.join(parent, "_rels", name + ".rels")
    if relpath not in package.namelist():
        return {}
    result = {}
    for relation in ET.fromstring(package.read(relpath)):
        target = relation.get("Target", "")
        external = relation.get("TargetMode") == "External"
        resolved = target if external else posixpath.normpath(
            posixpath.join(parent, target)
        ).lstrip("/")
        result[relation.get("Id", "")] = {
            "part": resolved, "external": external,
            "type": relation.get("Type", "").rsplit("/", 1)[-1],
        }
    return result


def rect(node: ET.Element) -> dict | None:
    transform = node.find("./p:spPr/a:xfrm", NS)
    if transform is None:
        transform = node.find("./p:xfrm", NS)
    if transform is None:
        return None
    offset, size = transform.find("a:off", NS), transform.find("a:ext", NS)
    if offset is None or size is None:
        return None
    return dict(zip(("x", "y", "width", "height"), (
        int(offset.get("x", "0")), int(offset.get("y", "0")),
        int(size.get("cx", "0")), int(size.get("cy", "0")),
    )))


def image_inventory(package: ZipFile, slide_part: str, slide: ET.Element) -> tuple[list, list, list]:
    """Inventory referenced layers without inferring meaning from repetition."""
    def truth(value: str) -> bool:
        return value.lower() in {"1", "true", "on"}

    def ancestor(part: str, kind: str) -> tuple[str, ET.Element] | None:
        targets = [r for r in relationships(package, part).values() if r["type"] == kind]
        if not targets:
            return None
        if len(targets) != 1 or targets[0]["external"] or targets[0]["part"] not in package.namelist():
            raise ValueError("source_image_ancestor_relationship_unresolved")
        target = targets[0]["part"]
        return target, ET.fromstring(package.read(target))

    hidden_ancestors = not truth(slide.get("showMasterSp", "true"))
    layers = []
    layout = ancestor(slide_part, "slideLayout")
    if layout is not None:
        layout_part, layout_root = layout
        master = ancestor(layout_part, "slideMaster")
        if master is not None:
            suppressed = ("slide_show_master_shapes_false" if hidden_ancestors else
                          "layout_show_master_shapes_false"
                          if not truth(layout_root.get("showMasterSp", "true")) else None)
            layers.append(("master", *master, suppressed, (layout_root, slide)))
        layers.append(("layout", layout_part, layout_root,
                       "slide_show_master_shapes_false" if hidden_ancestors else None, (slide,)))
    layers.append(("slide", slide_part, slide, None, ()))
    background_part = next((part for _, part, root, _, _ in reversed(layers)
                            if root.find("./p:cSld/p:bg", NS) is not None), None)
    images, issues, references = [], [], []
    for kind, part, root, suppression, descendants in layers:
        rels = relationships(package, part)
        parents = {child: parent for parent in root.iter() for child in parent}
        for blip in root.findall(".//a:blip", NS):
            chain, node = [], blip
            while node in parents:
                node = parents[node]
                chain.append(node)
            picture = next((n for n in chain if n.tag == f"{{{NS['p']}}}pic"), None)
            background = any(n.tag == f"{{{NS['p']}}}bg" for n in chain)
            reason = ("overridden_background" if part != background_part else None) if background else suppression
            for node in chain:
                prop = node.find("./*/p:cNvPr", NS)
                if prop is not None and truth(prop.get("hidden", "false")):
                    reason = "hidden_shape"
            prop = picture.find("./p:nvPicPr/p:cNvPr", NS) if picture is not None else None
            placeholder = picture.find("./p:nvPicPr/p:nvPr/p:ph", NS) if picture is not None else None
            if placeholder is not None and kind != "slide":
                key, default = ("type", "obj") if kind == "master" else ("idx", "0")
                if any(placeholder.get(key, default) == other.get(key, default)
                       for descendant in descendants
                       for other in descendant.findall(".//p:nvPr/p:ph", NS)):
                    reason = "overridden_picture_placeholder"
            relation_id = blip.get(f"{{{NS['r']}}}embed") or blip.get(f"{{{NS['r']}}}link")
            relation = rels.get(relation_id, {})
            target = relation.get("part")
            entry = {"source_part": part, "source_layer": kind,
                     "relationship": relation_id, "shape_id": prop.get("id") if prop is not None else None,
                     "reference_kind": "background" if background else "picture" if picture is not None else "fill_or_other",
                     "suppression": reason, "visual_meaning": "unclassified",
                     "occlusion": "not_evaluated", "included": False}
            if not target or relation.get("external") or target not in package.namelist():
                entry["issue"] = "unresolved_or_external"
                if reason is None:
                    issues.append(entry.copy())
            else:
                blob = package.read(target)
                entry.update(part=target, sha256=digest(blob), bytes=len(blob))
                # Ancestor backgrounds/fills remain explicit unassessed evidence.
                entry["included"] = reason is None and (kind == "slide" or picture is not None)
                if entry["included"]:
                    images.append(entry.copy())
                elif reason is None:
                    issues.append({**entry, "issue": "inherited_nonpicture_reference_unassessed"})
            references.append(entry)
    return images, issues, references


def inspect(path: Path) -> dict:
    with ZipFile(path) as package:
        presentation = ET.fromstring(package.read("ppt/presentation.xml"))
        rels = relationships(package, "ppt/presentation.xml")
        size = presentation.find("p:sldSz", NS)
        dimensions = {"width": int(size.get("cx")), "height": int(size.get("cy"))}
        pages = []
        for index, entry in enumerate(presentation.findall("p:sldIdLst/p:sldId", NS), 1):
            part = rels[entry.get(f"{{{NS['r']}}}id")]["part"]
            slide = ET.fromstring(package.read(part))
            slide_rels = relationships(package, part)
            paragraphs = paragraph_text(slide)
            tables = []
            table_structures = []
            for table in slide.findall(".//a:tbl", NS):
                table_structures.append(table_structure(table))
                tables.append([
                    [table_cell_text(cell) for cell in row.findall("a:tc", NS)]
                    for row in table.findall("a:tr", NS)
                ])
            images, image_issues, image_references = image_inventory(package, part, slide)
            charts = []
            for chart in slide.findall(".//c:chart", NS):
                relation = slide_rels.get(chart.get(f"{{{NS['r']}}}id"), {})
                target = relation.get("part")
                if not target or relation.get("external") or target not in package.namelist():
                    charts.append({"unresolved": True})
                    continue
                root = ET.fromstring(package.read(target))
                series = []
                for item in root.findall(".//c:ser", NS):
                    fields = {}
                    for field in ("tx", "cat", "val", "xVal", "yVal", "bubbleSize"):
                        group = item.find(f"c:{field}", NS)
                        if group is not None:
                            fields[field] = [value.text or "" for value in group.findall(".//c:v", NS)]
                    series.append(fields)
                charts.append({"part": target, "series": series, "label_settings": chart_label_settings(root)})
            shapes = []
            for shape in slide.findall(".//p:spTree/*", NS):
                kind = shape.tag.rsplit("}", 1)[-1]
                if kind in {"nvGrpSpPr", "grpSpPr"}:
                    continue
                geometry = rect(shape)
                outside = bool(geometry and (
                    geometry["x"] < 0 or geometry["y"] < 0
                    or geometry["x"] + geometry["width"] > dimensions["width"]
                    or geometry["y"] + geometry["height"] > dimensions["height"]
                ))
                fonts = [int(run.get("sz")) / 100 for run in shape.findall(".//a:rPr", NS) if run.get("sz")]
                shapes.append({"kind": kind, "rect": geometry, "outside_slide": outside,
                               "explicit_font_sizes_pt": fonts,
                               "nested_group_geometry_unmeasured": kind == "grpSp"})
            pages.append({
                "page": index, "part": part, "slide_id": entry.get("id"),
                "paragraphs": paragraphs, "normalized_text": normal("".join(paragraphs)),
                "explicit_bullets": explicit_bullets(slide),
                "images": images, "image_issues": image_issues, "image_references": image_references,
                "tables": tables,
                "table_structures": table_structures,
                "charts": charts, "shapes": shapes,
            })
    return {
        "schema": "source-template-content-audit-v2", "file": str(path.resolve()),
        "file_bytes": path.stat().st_size, "sha256": digest(path.read_bytes()),
        "dimensions_emu": dimensions, "page_count": len(pages), "pages": pages,
        "summary": {
            "paragraphs": sum(len(p["paragraphs"]) for p in pages),
            "characters": sum(len(p["normalized_text"]) for p in pages),
            "image_instances": sum(len(p["images"]) for p in pages),
            "slide_image_instances": sum(i["source_layer"] == "slide" for p in pages for i in p["images"]),
            "inherited_image_instances": sum(i["source_layer"] != "slide" for p in pages for i in p["images"]),
            "suppressed_image_references": sum(i["suppression"] is not None for p in pages for i in p["image_references"]),
            "tables": sum(len(p["tables"]) for p in pages),
            "charts": sum(len(p["charts"]) for p in pages),
            "out_of_bounds_shapes": sum(s["outside_slide"] for p in pages for s in p["shapes"]),
        },
        "limitations": [
            "Text/table/chart evidence covers slide XML; inherited text and SmartArt are not resolved.",
            "Image inventory includes visible master/layout pictures, preserves suppressed references and flags unassessed inherited fills; occlusion and visual meaning require review.",
            "Image hashes require identical embedded bytes; re-encoding requires visual review.",
            "Chart comparison covers cached series/category/value fields; embedded workbook formulas require review.",
            "No render, overlap, OCR, text clipping, font substitution or visual fidelity verdict.",
            "Top-level bounds and explicit font sizes are diagnostic only; groups, rotation and inherited transforms are not measured.",
        ],
    }


def signature(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def chart_signature(series: list[dict]) -> str:
    """Compare numeric chart caches by exact finite IEEE value, retaining raw evidence."""
    from math import isfinite

    normalized = []
    for fields in series:
        copied = dict(fields)
        for key in ("val", "xVal", "yVal", "bubbleSize"):
            if key not in fields:
                continue
            values = []
            for raw in fields[key]:
                try:
                    value = float(raw)
                except (TypeError, ValueError, OverflowError):
                    values.append(raw)
                else:
                    values.append({"finiteIeeeValue": value.hex()} if isfinite(value) else raw)
            copied[key] = values
        normalized.append(copied)
    return signature(normalized)


def normalized_source_images(source: dict, manifest: dict) -> list[Counter]:
    unsigned = {key: value for key, value in manifest.items() if key != "manifestDigest"}
    sealed = "sha256:" + digest(signature(unsigned).encode("utf-8"))
    if manifest.get("manifestDigest") != sealed or manifest.get("sourceDigest") != "sha256:" + source["sha256"]:
        raise ValueError("source_manifest_digest_or_document_mismatch")
    units = manifest.get("units", [])
    if len(units) != source["page_count"]:
        raise ValueError("source_manifest_page_count_mismatch")
    expected = []
    for index, unit in enumerate(units):
        if unit.get("sourceIndex") != index:
            raise ValueError("source_manifest_page_order_mismatch")
        originals, normalized, inherited = Counter(), Counter(), Counter()
        for block in unit.get("blocks", []):
            if block.get("kind") != "image":
                continue
            payload = block["payload"]
            original = (payload.get("colorTransformedFrom") or payload.get("croppedFrom") or payload)["contentDigest"]
            originals[original.removeprefix("sha256:")] += 1
            normalized[payload["contentDigest"].removeprefix("sha256:")] += 1
            if payload.get("inherited") or payload.get("sourceLayer") in {"layout", "master"}:
                inherited[(payload.get("sourceLayer"), payload.get("sourcePart"),
                           payload.get("sourceMediaPart"), payload.get("sourceRelationshipId"),
                           block.get("sourceBlockId", "").rsplit(":", 1)[-1],
                           original.removeprefix("sha256:"))] += 1
        if originals != Counter(image["sha256"] for image in source["pages"][index]["images"]):
            raise ValueError(f"source_manifest_image_occurrences_mismatch:page={index + 1}")
        expected_inherited = Counter(
            (image["source_layer"], image["source_part"], image["part"],
             image["relationship"], image["shape_id"], image["sha256"])
            for image in source["pages"][index]["images"]
            if image.get("source_layer", "slide") != "slide"
        )
        if inherited != expected_inherited:
            raise ValueError(f"source_manifest_inherited_image_provenance_mismatch:page={index + 1}")
        expected.append(normalized)
    return expected


def retained_image_obligations(manifest: dict, receipts: list, backend_root: Path | None = None) -> tuple[list[Counter], list[dict]]:
    """Revalidate every optional obligation with the production contract.

    Receipts are source_preservation objects in source page order. This checks
    their source identity and retention policy, not the export's artifact chain
    or the author's visual judgement; those require separate final review.
    """
    backend_root = backend_root or Path(__file__).resolve().parents[1] / "servers" / "fastapi"
    sys.path.insert(0, str(backend_root.resolve()))
    from services.source_content.contracts import SourceContentManifest
    from services.source_content.retention import POLICY, project_retained_page

    # Public manifests deliberately omit this nonserialized ownership field.
    # The audit never authorizes a request or claims an owner-scope check.
    parsed = SourceContentManifest.model_validate({"ownerId": "offline-content-audit", **manifest})
    if not isinstance(receipts, list) or len(receipts) != len(parsed.units):
        raise ValueError("source_retention_receipt_page_count_mismatch")
    expected, reviewed = [], []
    for index, receipt in enumerate(receipts):
        if (not isinstance(receipt, dict)
                or receipt.get("contract_version") != "svg-source-preservation/v1"
                or receipt.get("manifest_digest") != parsed.manifest_digest
                or receipt.get("source_digest") != parsed.source_digest
                or receipt.get("source_page_index") != index
                or receipt.get("page_count") != len(parsed.units)):
            raise ValueError(f"source_retention_receipt_identity_mismatch:page={index + 1}")
        retention = receipt.get("source_content_retention")
        if not isinstance(retention, dict) or retention.get("policy") != POLICY:
            raise ValueError(f"source_retention_receipt_policy_required:page={index + 1}")
        page = project_retained_page(parsed, index, retention)
        expected.append(Counter(block.payload["contentDigest"].removeprefix("sha256:")
                                for block in page.blocks if block.kind == "image"))
        reviewed.append({"page": index + 1, "receipt_digest": retention["digest"],
                         "required_blocks": len(retention["required_block_ids"]),
                         "excluded_blocks": retention["excluded_blocks"]})
    return expected, reviewed


def bound_image_obligations(output, manifest, receipts, retained, evidence, *, full_source=False):
    """Reconcile trusted local operation evidence with the downloaded file, per slot.

    This checks consistency, not the origin of the supplied evidence or visual fidelity.
    """
    result = evidence["result"]
    quality = result["quality_receipt"]
    readback = result["public_export_worker_evidence"]["structuralReadback"]["sourcePreservation"]
    if (evidence["state"] != "succeeded" or result["format"] != "pptx"
            or evidence["operation_id"] != quality["operationId"]
            or evidence["presentation_id"] != quality["presentationId"]
            or not evidence["operation_id"] or not evidence["presentation_id"]
            or evidence["revision"] != quality["sourceRevision"]
            or evidence["revision"] != result["source_revision"]
            or quality["artifactDigest"] != "sha256:" + output["sha256"]
            or result["artifact_sha256"] != output["sha256"]
            or readback["schemaVersion"] != "svg-source-preservation-export-readback/v1"
            or readback["passed"] is not True
            or readback["sourceDigest"] != manifest["sourceDigest"]
            or readback["manifestDigest"] != manifest["manifestDigest"]):
        raise ValueError("source_image_export_identity_mismatch")
    derivatives = set(evidence["derivative_sha256"])
    expected = []
    for i, (unit, receipt, original, page) in enumerate(zip(
            manifest["units"], receipts, retained, readback["pages"], strict=True)):
        if (page["sourcePageIndex"] != i or page["sourcePageId"] != unit["sourceUnitId"]
                or receipt["source_page_id"] != page["sourcePageId"]
                or receipt["svg_digest"] != page["svgDigest"]):
            raise ValueError(f"source_image_export_page_mismatch:page={i + 1}")
        if full_source:
            # Unframed restyles without a retention policy owe every occurrence.
            # Never treat an invalid or mixed policy as an all-source document.
            if ("source_content_retention" in receipt
                    or receipt.get("contract_version") != "svg-source-preservation/v1"
                    or receipt.get("manifest_digest") != manifest["manifestDigest"]
                    or receipt.get("source_digest") != manifest["sourceDigest"]
                    or receipt.get("source_page_index") != i or receipt.get("page_count") != len(receipts)):
                raise ValueError(f"source_full_receipt_identity_mismatch:page={i + 1}")
            required = {b["sourceBlockId"] for b in unit["blocks"]}
        else:
            required = set(receipt["source_content_retention"]["required_block_ids"])
        sources = {b["sourceBlockId"]: b["payload"]["contentDigest"] for b in unit["blocks"]
                   if b["kind"] == "image" and b["sourceBlockId"] in required}
        bindings = [b for b in receipt["bindings"] if b["kind"] == "image"]
        images = page["images"]
        occurrences = images["expectedOccurrences"]
        if (Counter(v.removeprefix("sha256:") for v in sources.values()) != original
                or images["matchedOccurrenceCount"] != len(sources)
                or len(bindings) != len(sources) or len(occurrences) != len(sources)
                or {b["source_id"]: b["asset_digest"] for b in bindings} != sources
                or len({b["slot_id"] for b in bindings}) != len(bindings)
                or {(b["source_id"], b["slot_id"], b["asset_digest"]) for b in bindings}
                != {(o["sourceId"], o["slotId"], o["sourceAssetDigest"]) for o in occurrences}):
            raise ValueError(f"source_image_export_binding_mismatch:page={i + 1}")
        digests = Counter()
        for item in occurrences:
            digest = item["exportAssetDigest"]
            if (not re.fullmatch(r"sha256:[0-9a-f]{64}", digest)
                    or (digest != item["sourceAssetDigest"] and digest[7:] not in derivatives)):
                raise ValueError(f"source_image_export_derivative_mismatch:page={i + 1}")
            digests[digest[7:]] += 1
        expected.append(digests)
    return expected


def compare(source: dict, output: dict, manifest: dict | None = None,
            retention_receipts: list | None = None, backend_root: Path | None = None,
            *, export_evidence: dict | None = None, full_source_receipts: list | None = None) -> dict:
    normalized_images = normalized_source_images(source, manifest) if manifest else None
    retention_review = None
    if retention_receipts is not None:
        if manifest is None:
            raise ValueError("source_retention_requires_sealed_manifest")
        normalized_images, retention_review = retained_image_obligations(manifest, retention_receipts, backend_root)
    delivered_images = None
    if full_source_receipts is not None:
        if (retention_receipts is not None or not isinstance(full_source_receipts, list)
                or export_evidence is None or normalized_images is None):
            raise ValueError("source_full_requires_exclusive_receipts_manifest_and_export")
        delivered_images = bound_image_obligations(
            output, manifest, full_source_receipts, normalized_images, export_evidence, full_source=True)
    elif export_evidence is not None:
        if retention_receipts is None:
            raise ValueError("source_image_export_requires_retention_receipts")
        delivered_images = bound_image_obligations(
            output, manifest, retention_receipts, normalized_images, export_evidence)
    checks = []
    for index, src in enumerate(source["pages"]):
        if index >= output["page_count"]:
            checks.append({"page": index + 1, "missing_page": True, "content_pass": False})
            continue
        out = output["pages"][index]
        # Paragraph boundaries/body reading order may change; require each source
        # paragraph occurrence plus all source characters on its original page.
        needed = Counter(normal(p) for p in src["paragraphs"] if normal(p))
        found = Counter(normal(p) for p in out["paragraphs"] if normal(p))
        output_text = out["normalized_text"]
        paragraph_deficits = {text: count for text, count in (needed - found).items()
                              if output_text.count(text) < needed[text]}
        source_chars = Counter(src["normalized_text"])
        missing_chars = source_chars - Counter(output_text)
        src_bullets = Counter(b["char"] for b in src.get("explicit_bullets", []))
        out_bullets = Counter(b["char"] for b in out.get("explicit_bullets", []))
        embedded_image_deficits = Counter(i["sha256"] for i in src["images"]) - Counter(i["sha256"] for i in out["images"])
        expected_images = normalized_images[index] if normalized_images is not None else Counter(i["sha256"] for i in src["images"])
        output_images = Counter(i["sha256"] for i in out["images"])
        image_deficits = (delivered_images[index] if delivered_images is not None else expected_images) - output_images
        table_deficits = missing_tables(src, out)
        source_charts = [c.get("series") for c in src["charts"]]
        output_charts = [c.get("series") for c in out["charts"]]
        chart_deficits = (Counter(chart_signature(c) for c in source_charts if c is not None)
                          - Counter(chart_signature(c) for c in output_charts if c is not None))
        # Equal caches do not imply equal displayed labels. Report potential
        # differences without overriding any source or image deficit.
        def chart_displays(page):
            return Counter(signature(chart["label_settings"]) for chart in page["charts"] if "label_settings" in chart)

        unresolved = bool(src["image_issues"] or out["image_issues"] or None in source_charts or None in output_charts)
        checks.append({"page": index + 1,
            "missing_paragraphs": paragraph_deficits,
            "missing_character_count": sum(missing_chars.values()),
            "possible_native_marker_substitutions": sum((missing_chars & (out_bullets - src_bullets)).values()),
            "missing_explicit_bullets": sum((src_bullets - out_bullets).values()),
            "chart_label_settings_changed": chart_displays(src) != chart_displays(out),
            "missing_image_instances": dict(image_deficits),
            "normalized_image_byte_deficits": dict(expected_images - output_images),
            "original_embedded_image_byte_deficits": dict(embedded_image_deficits),
            "missing_tables": table_deficits,
            "missing_charts": sum(chart_deficits.values()),
            "unresolved_content": unresolved,
            "content_pass": not any((paragraph_deficits, missing_chars, image_deficits,
                                     table_deficits, chart_deficits, unresolved)),
        })
    return {
        "schema": "source-template-content-comparison-v2",
        "source_sha256": source["sha256"], "output_sha256": output["sha256"],
        "source_pages": source["page_count"], "output_pages": output["page_count"],
        "equal_page_count": source["page_count"] == output["page_count"],
        "image_comparison": ("export_bound_all_occurrences" if full_source_receipts is not None
                             else "export_bound_retained_occurrences" if delivered_images is not None
                             else "production_validated_retention_obligations" if retention_review is not None
                             else "sealed_source_manifest_normalized_bytes" if manifest else "original_embedded_bytes"),
        "source_manifest_digest": manifest.get("manifestDigest") if manifest else None,
        "retention_review": retention_review,
        "retention_visual_semantics_verified": None,
        "retention_receipts_export_artifact_binding_verified": None,
        "source_image_inventory": {
            "slide_occurrences": sum(i.get("source_layer", "slide") == "slide" for p in source["pages"] for i in p["images"]),
            "inherited_occurrences": sum(i.get("source_layer", "slide") != "slide" for p in source["pages"] for i in p["images"]),
            "inherited_provenance_verified": True if manifest else None,
            "meaning_classification": "unclassified_requires_content_review",
            "suppressed_references_retained": sum(i.get("suppression") is not None for p in source["pages"] for i in p.get("image_references", [])),
        },
        "pages": checks, "pages_with_deficits": [p["page"] for p in checks if not p["content_pass"]],
        "content_pass": source["page_count"] == output["page_count"] and all(p["content_pass"] for p in checks),
        "visual_pass": None, "limitations": source["limitations"],
    }


def coverage(document: dict) -> dict:
    pages = document["pages"]
    categories = {
        "first": [1] if pages else [], "last": [len(pages)] if pages else [],
        "table": [p["page"] for p in pages if p["tables"]],
        "chart": [p["page"] for p in pages if p["charts"]],
        "image": [p["page"] for p in pages if p["images"]],
        "grouped": [p["page"] for p in pages if any(s["kind"] == "grpSp" for s in p["shapes"])],
        "dense_text": [p["page"] for p in sorted(pages, key=lambda p: len(p["normalized_text"]), reverse=True)[:5]],
        "shape_heavy": [p["page"] for p in sorted(pages, key=lambda p: len(p["shapes"]), reverse=True)[:5]],
    }
    return {"all_pages_required": list(range(1, len(pages) + 1)), "representative_categories": categories,
            "representatives_do_not_replace_full_document_review": True}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--output", type=Path, help="Optional generated PPTX to compare page by page")
    parser.add_argument("--source-manifest", type=Path, help="Optional sealed admitted manifest for cropped/effect-normalized image bytes; does not establish visual equivalence")
    parser.add_argument("--retention-receipts", type=Path, help="Optional ordered source_preservation receipt list, revalidated by the production retention contract; requires --source-manifest")
    parser.add_argument("--full-source-receipts", type=Path, help="Ordered source preservation receipts without exclusions. Requires --export-evidence")
    parser.add_argument("--export-evidence", type=Path, help="Trusted local operation envelope and owned derivative SHA-256 list for this PPTX. Supply one receipt list")
    parser.add_argument("--backend-root", type=Path, help="Backend directory containing the production retention contract; defaults to this checkout's servers/fastapi")
    parser.add_argument("--evidence-dir", required=True, type=Path)
    args = parser.parse_args()
    if args.full_source_receipts and (args.retention_receipts or not args.export_evidence):
        parser.error("--full-source-receipts requires --export-evidence and excludes --retention-receipts")
    if args.export_evidence and not (args.output and (args.retention_receipts or args.full_source_receipts) and args.source_manifest):
        parser.error("--export-evidence requires --output, --source-manifest and a receipt list")
    args.evidence_dir.mkdir(parents=True, exist_ok=True)
    source = inspect(args.source)
    artifacts = {"source-baseline.json": source, "layout-coverage.json": coverage(source)}
    if args.output:
        generated = inspect(args.output)
        artifacts["output-baseline.json"] = generated
        manifest = json.loads(args.source_manifest.read_text(encoding="utf-8-sig")) if args.source_manifest else None
        receipts = json.loads(args.retention_receipts.read_text(encoding="utf-8-sig")) if args.retention_receipts else None
        evidence = json.loads(args.export_evidence.read_text(encoding="utf-8-sig")) if args.export_evidence else None
        artifacts["content-comparison.json"] = compare(
            source, generated, manifest, receipts, args.backend_root, export_evidence=evidence,
            full_source_receipts=json.loads(args.full_source_receipts.read_text(encoding="utf-8-sig"))
            if args.full_source_receipts else None)
    for name, evidence in artifacts.items():
        (args.evidence_dir / name).write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    summary = {"source_pages": source["page_count"], "source_counts": source["summary"],
               "evidence_dir": str(args.evidence_dir.resolve()), "visual_verdict": "not_performed"}
    if args.output:
        result = artifacts["content-comparison.json"]
        summary.update({"content_pass": result["content_pass"], "pages_with_deficits": result["pages_with_deficits"]})
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
