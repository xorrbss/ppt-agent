"""Read existing author, composition, export and PPTX evidence without rendering.

No service, database, Office or provider access. Report text as digests/counts;
differences are observations, never aesthetic scores or acceptance gates.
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
}


def digest(value):
    return hashlib.sha256(value.encode() if isinstance(value, str) else value).hexdigest()


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def normal(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFC", value))


def text_counts(values):
    return Counter(digest(normal(value)) for value in values if normal(value))


def svg_evidence(value):
    # Raw model output is inspected literally; no production normalization is implied.
    match = re.search(r"<(?:\w+:)?svg\b.*?</(?:\w+:)?svg\s*>", value, re.S)
    if not match:
        return {"available": False, "reason": "no_literal_svg", "response_sha256": digest(value)}
    try:
        root = ET.fromstring(match.group())
    except ET.ParseError:
        return {"available": False, "reason": "raw_svg_parse_error", "response_sha256": digest(value)}
    elements = list(root.iter())
    local = lambda node: node.tag.rsplit("}", 1)[-1]
    texts = ["".join(node.itertext()) for node in elements if local(node) == "text"]
    fonts, sizes, spacing, transforms, images = [], [], [], [], []
    for node in elements:
        attrs = dict(node.attrib)
        for rule in attrs.get("style", "").split(";"):
            if ":" in rule:
                key, val = rule.split(":", 1)
                attrs.setdefault(key.strip(), val.strip())
        if "font-family" in attrs:
            fonts.append(attrs["font-family"])
        if "font-size" in attrs:
            sizes.append(attrs["font-size"])
        spacing.extend(f"{key}={attrs[key]}" for key in
                       ("letter-spacing", "word-spacing", "textLength", "lengthAdjust", "dx", "dy") if key in attrs)
        if "transform" in attrs:
            transforms.append(attrs["transform"])
        if local(node) == "image":
            href = attrs.get("href", attrs.get("{http://www.w3.org/1999/xlink}href", ""))
            images.append({"reference_sha256": digest(href), "preserveAspectRatio": attrs.get("preserveAspectRatio"),
                           "rect": {k: attrs.get(k) for k in ("x", "y", "width", "height")}})
    return {"available": True, "sha256": digest(value), "viewBox": root.get("viewBox"),
            "text_nodes": len(texts), "text_sequence_sha256": digest("\n".join(map(normal, texts))),
            "text_geometry_sha256": digest(json.dumps([{k: node.get(k) for k in
                ("x", "y", "dx", "dy", "text-anchor", "font-size", "transform")}
                for node in elements if local(node) in {"text", "tspan"}], sort_keys=True)),
            "text_multiset": dict(text_counts(texts)), "font_families": dict(Counter(fonts)),
            "font_sizes": dict(Counter(sizes)), "spacing": dict(Counter(spacing)),
            "transforms": dict(Counter(transforms)), "images": images,
            "elements": dict(Counter(map(local, elements)))}


def compare(before, after):
    if not before.get("available") or not after.get("available"):
        return {"comparable": False}
    first, second = Counter(before["text_multiset"]), Counter(after["text_multiset"])
    return {"comparable": True, "bytes_equal": before["sha256"] == after["sha256"],
            "text_runs_added": sum((second-first).values()), "text_runs_removed": sum((first-second).values()),
            "changed_fields": [key for key in ("viewBox", "text_geometry_sha256", "font_families", "font_sizes", "spacing", "transforms", "images")
                               if before[key] != after[key]]}


def relations(package, part):
    directory, filename = posixpath.split(part)
    relpart = posixpath.join(directory, "_rels", filename + ".rels")
    if relpart not in package.namelist():
        return {}
    return {node.get("Id"): {"part": posixpath.normpath(posixpath.join(directory, node.get("Target", ""))).lstrip("/"),
                             "external": node.get("TargetMode") == "External"}
            for node in ET.fromstring(package.read(relpart))}


def pptx_evidence(package, part):
    root = ET.fromstring(package.read(part))
    rels = relations(package, part)
    paragraphs = ["".join(t.text or "" for t in p.findall(".//a:t", NS)) for p in root.findall(".//a:p", NS)]
    result = {"available": True, "text_multiset": dict(text_counts(paragraphs)),
              "text_paragraphs": len(paragraphs), "pictures": len(root.findall(".//p:pic", NS)),
              "tables": len(root.findall(".//a:tbl", NS)),
              "font_families": dict(Counter(n.get("typeface") for n in root.findall(".//a:latin", NS))),
              "font_sizes_hundredth_pt": dict(Counter(n.get("sz") for n in root.findall(".//a:rPr", NS) if n.get("sz"))),
              "charts": []}
    for chart in root.findall(".//c:chart", NS):
        rel = rels[chart.get(f"{{{NS['r']}}}id")]
        if rel["external"]:
            raise ValueError("external_chart_not_supported")
        xml = ET.fromstring(package.read(rel["part"]))
        series = xml.findall(".//c:ser", NS)
        labels = xml.findall(".//c:dLbls", NS)
        result["charts"].append({"part": rel["part"], "series": len(series),
            "numeric_values_sha256": digest(json.dumps([n.text for n in xml.findall(".//c:numCache/c:pt/c:v", NS)])),
            "label_groups": len(labels), "label_positions": [n.get("val") for n in xml.findall(".//c:dLblPos", NS)],
            "label_settings": [{n.tag.rsplit("}", 1)[-1]: n.get("val") for n in group if n.get("val") is not None} for group in labels],
            "series_level_doughnut_label_positions": len(xml.findall(".//c:doughnutChart/c:ser/c:dLbls/c:dLblPos", NS)),
            "label_font_sizes_hundredth_pt": [n.get("sz") for group in labels for n in group.findall(".//a:defRPr", NS) if n.get("sz")]})
    return result


def artifact(root, ref):
    path = (root / ref["storageKey"]).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError("artifact_path_outside_root")
    data = path.read_bytes()
    if digest(data) != ref["sha256"] or len(data) != ref["sizeBytes"]:
        raise ValueError("artifact_integrity_mismatch")
    return data


def trace(args):
    checkpoints = {int(row["slide_index"]) + 1: row["svg_checkpoint"] for row in load(args.checkpoints)}
    receipts = load(args.receipts)
    bundle = load(args.export_bundle)
    slides = {int(row["slideIndex"]) + 1: row for row in bundle["slides"]}
    results = []
    with ZipFile(args.pptx) as package:
        presentation = ET.fromstring(package.read("ppt/presentation.xml"))
        rels = relations(package, "ppt/presentation.xml")
        parts = [rels[n.get(f"{{{NS['r']}}}id")]["part"] for n in presentation.findall("p:sldIdLst/p:sldId", NS)]
        for page in args.pages:
            checkpoint = checkpoints[page]
            envelope = (receipts[page-1] or {}).get("template_composition", {})
            saved = (args.saved_svg / f"page-{page:03d}.svg").read_text(encoding="utf-8-sig")
            exported = artifact(args.artifact_root, slides[page]["artifactRef"]).decode("utf-8")
            stages = {"bound_body": svg_evidence(envelope.get("body_svg", "")),
                      "checkpoint": svg_evidence(checkpoint.get("svg_content", "")),
                      "stored": svg_evidence(saved), "export_input": svg_evidence(exported)}
            attempts = [svg_evidence(attempt.get("raw_response", "")) for attempt in checkpoint.get("attempts", [])]
            office = pptx_evidence(package, parts[page-1])
            frame = envelope.get("frame", {})
            native = bundle.get("nativeObjects", [])
            native = (native[page-1] or {}) if len(native) >= page else {}
            native_charts = []
            for obj in (native.get("sidecar") or {}).get("objects", []):
                if obj.get("kind") == "chart":
                    payload = obj.get("payload") or {}
                    native_charts.append({"id_sha256": digest(obj.get("id", "")), "anchor": obj.get("anchor"),
                        "chart_type": payload.get("chartType", payload.get("chart_type", payload.get("type"))),
                        "data_labels": payload.get("dataLabels", payload.get("data_labels")),
                        "payload_sha256": digest(json.dumps(payload, sort_keys=True)),
                        "svg_appearance_sha256": digest(json.dumps(obj.get("svgAppearance"), sort_keys=True))})
            results.append({"page": page, "raw_attempts": attempts, "stages": stages,
                "transitions": {"last_raw_to_bound_body": compare(attempts[-1] if attempts else {}, stages["bound_body"]),
                                "bound_body_to_stored": compare(stages["bound_body"], stages["stored"]),
                                "checkpoint_to_stored": compare(stages["checkpoint"], stages["stored"]),
                                "stored_to_export_input": compare(stages["stored"], stages["export_input"])},
                "frame": {"digest": frame.get("digest"), "body_region": frame.get("body_region"),
                          "source_canvas": frame.get("source_canvas"), "role": frame.get("role"),
                          "elements": len(frame.get("elements", [])), "dynamic_fields": len(frame.get("dynamic_fields", []))},
                "export_native_charts": native_charts, "pptx": office})
        count = len(parts)
    return {"schema": "svg-export-stage-trace/v1", "readonly_inputs": True,
            "pptx_sha256": digest(args.pptx.read_bytes()), "pptx_pages": count,
            "bundle_sha256": digest(args.export_bundle.read_bytes()), "bundle_pages": len(slides),
            "bundle_source_revision": bundle.get("sourceRevision"), "canvas": bundle.get("canvas"),
            "pages": results, "limitations": [
                "Literal raw SVG inspection does not reproduce production response normalization.",
                "Historical snapshots may precede later edits; hash drift is reported without inferring a cause.",
                "OOXML fonts and chart settings do not establish Office appearance or rendering equivalence.",
                "Text node segmentation differs across SVG and OOXML; counts alone do not prove content loss.",
                "This diagnostic adds no aesthetic score, approval gate or download restriction."]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("checkpoints", "receipts", "saved-svg", "export-bundle", "artifact-root", "pptx", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--pages", type=int, nargs="+", required=True)
    args = parser.parse_args()
    report = trace(args)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"traced_pages": len(report["pages"]), "pptx_pages": report["pptx_pages"],
                      "export_inputs_identical_to_stored": sum(p["transitions"]["stored_to_export_input"].get("bytes_equal", False) for p in report["pages"]),
                      "output": str(args.output)}, ensure_ascii=False))
