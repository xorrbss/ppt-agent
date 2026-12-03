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
            for table in slide.findall(".//a:tbl", NS):
                tables.append([
                    ["\n".join(paragraph_text(cell)) for cell in row.findall("a:tc", NS)]
                    for row in table.findall("a:tr", NS)
                ])
            images, image_issues = [], []
            for blip in slide.findall(".//a:blip", NS):
                relation_id = blip.get(f"{{{NS['r']}}}embed") or blip.get(f"{{{NS['r']}}}link")
                relation = slide_rels.get(relation_id, {})
                target = relation.get("part")
                if not target or relation.get("external") or target not in package.namelist():
                    image_issues.append({"relationship": relation_id, "reason": "unresolved_or_external"})
                    continue
                blob = package.read(target)
                images.append({"part": target, "sha256": digest(blob), "bytes": len(blob)})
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
                charts.append({"part": target, "series": series})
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
                "images": images, "image_issues": image_issues, "tables": tables,
                "charts": charts, "shapes": shapes,
            })
    return {
        "schema": "source-template-content-audit-v1", "file": str(path.resolve()),
        "file_bytes": path.stat().st_size, "sha256": digest(path.read_bytes()),
        "dimensions_emu": dimensions, "page_count": len(pages), "pages": pages,
        "summary": {
            "paragraphs": sum(len(p["paragraphs"]) for p in pages),
            "characters": sum(len(p["normalized_text"]) for p in pages),
            "image_instances": sum(len(p["images"]) for p in pages),
            "tables": sum(len(p["tables"]) for p in pages),
            "charts": sum(len(p["charts"]) for p in pages),
            "out_of_bounds_shapes": sum(s["outside_slide"] for p in pages for s in p["shapes"]),
        },
        "limitations": [
            "PPTX visible slide XML only; inherited master/layout text/images and SmartArt not resolved.",
            "Image hashes require identical embedded bytes; re-encoding requires visual review.",
            "Chart comparison covers cached series/category/value fields; embedded workbook formulas require review.",
            "No render, overlap, OCR, text clipping, font substitution or visual fidelity verdict.",
            "Top-level bounds and explicit font sizes are diagnostic only; groups, rotation and inherited transforms are not measured.",
        ],
    }


def signature(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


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
        originals, normalized = Counter(), Counter()
        for block in unit.get("blocks", []):
            if block.get("kind") != "image":
                continue
            payload = block["payload"]
            original = (payload.get("colorTransformedFrom") or payload.get("croppedFrom") or payload)["contentDigest"]
            originals[original.removeprefix("sha256:")] += 1
            normalized[payload["contentDigest"].removeprefix("sha256:")] += 1
        if originals != Counter(image["sha256"] for image in source["pages"][index]["images"]):
            raise ValueError(f"source_manifest_image_occurrences_mismatch:page={index + 1}")
        expected.append(normalized)
    return expected


def compare(source: dict, output: dict, manifest: dict | None = None) -> dict:
    normalized_images = normalized_source_images(source, manifest) if manifest else None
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
        embedded_image_deficits = Counter(i["sha256"] for i in src["images"]) - Counter(i["sha256"] for i in out["images"])
        expected_images = normalized_images[index] if normalized_images is not None else Counter(i["sha256"] for i in src["images"])
        image_deficits = expected_images - Counter(i["sha256"] for i in out["images"])
        table_deficits = Counter(signature(t) for t in src["tables"]) - Counter(signature(t) for t in out["tables"])
        source_charts = [c.get("series") for c in src["charts"]]
        output_charts = [c.get("series") for c in out["charts"]]
        chart_deficits = Counter(signature(c) for c in source_charts) - Counter(signature(c) for c in output_charts)
        unresolved = bool(src["image_issues"] or out["image_issues"] or None in source_charts or None in output_charts)
        checks.append({"page": index + 1,
            "missing_paragraphs": paragraph_deficits,
            "missing_character_count": sum(missing_chars.values()),
            "missing_image_instances": dict(image_deficits),
            "original_embedded_image_byte_deficits": dict(embedded_image_deficits),
            "missing_tables": sum(table_deficits.values()),
            "missing_charts": sum(chart_deficits.values()),
            "unresolved_content": unresolved,
            "content_pass": not any((paragraph_deficits, missing_chars, image_deficits,
                                     table_deficits, chart_deficits, unresolved)),
        })
    return {
        "schema": "source-template-content-comparison-v1",
        "source_sha256": source["sha256"], "output_sha256": output["sha256"],
        "source_pages": source["page_count"], "output_pages": output["page_count"],
        "equal_page_count": source["page_count"] == output["page_count"],
        "image_comparison": "sealed_source_manifest_normalized_bytes" if manifest else "original_embedded_bytes",
        "source_manifest_digest": manifest.get("manifestDigest") if manifest else None,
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
    parser.add_argument("--evidence-dir", required=True, type=Path)
    args = parser.parse_args()
    args.evidence_dir.mkdir(parents=True, exist_ok=True)
    source = inspect(args.source)
    artifacts = {"source-baseline.json": source, "layout-coverage.json": coverage(source)}
    if args.output:
        generated = inspect(args.output)
        artifacts["output-baseline.json"] = generated
        manifest = json.loads(args.source_manifest.read_text(encoding="utf-8-sig")) if args.source_manifest else None
        artifacts["content-comparison.json"] = compare(source, generated, manifest)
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
