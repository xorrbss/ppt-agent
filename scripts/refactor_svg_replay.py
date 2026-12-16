"""Read-only comparison of archived *-output.json cases and their sibling SVGs.

Supply explicit response paths. Only local archive files are read. No archive
code, asset paths in JSON, provider clients or application startup are used.
"""
from __future__ import annotations

import argparse
import base64
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re
import sys
from xml.etree import ElementTree as ET

from defusedxml.ElementTree import fromstring

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "servers" / "fastapi"))
from services.generation_core.authoring.skill_render import validate_design_skill_font_families
from services.svg_author_output_view import parse_author_response
from services.svg_contract import SVG_NS, validate_svg


def read(path):
    return path.read_text(encoding="utf-8-sig")


def nodes(root, tag):
    return root.iter(f"{{{SVG_NS}}}{tag}")


def compact(text):
    return "".join(text.split())


def image_digest(node):
    href = node.get("href", "")
    if not href.startswith("data:image/") or ";base64," not in href:
        raise ValueError("missing_embedded_image")
    return sha256(base64.b64decode(href.split(",", 1)[1], validate=True)).hexdigest()


def check(function, *args, **kwargs):
    try:
        function(*args, **kwargs)
    except ValueError as exc:
        code = str(exc).partition(":")[0]
        return code if re.fullmatch(r"svg_[a-z_]+", code) else "rejected"
    return "ok"


def compare(path):
    match = re.fullmatch(r"(\d+)-output\.json", path.name)
    if not match:
        raise ValueError("unexpected_filename")
    key = match[1]
    variant = path.parent
    archive = variant.parent
    raw = json.loads(read(path))["text"]
    if re.search(r"<!DOCTYPE|<!ENTITY", raw, re.I):
        raise ValueError("unsafe_xml")
    root, _ = parse_author_response(raw, view=None, source_facts=None)
    binding = json.loads(read(archive / f"bind{key}.json"))
    source = json.loads(read(archive / "baseline" / f"source-{key}.json"))
    body = read(variant / f"{key}.svg")
    full = read(archive / "full" / variant.name / f"{key}.svg")
    bound = fromstring(body)
    composed = fromstring(full)
    canvas = {k: int(composed.get(k)) for k in ("width", "height")}

    def static(svg):
        return check(validate_svg, svg, **canvas, allow_system_page_number=False)

    # Expose the next rejection without altering the original or removing marks.
    probe = ET.fromstring(ET.tostring(root))
    for name, value in canvas.items():
        probe.attrib.setdefault(name, str(value))
    labels = binding["labels"]
    images = binding["images"]
    assets = {a["asset_id"]: a["sha256"].split(":")[-1] for a in source["assets"]}
    expected_images = Counter(assets[item["asset_id"]] for item in images.values())
    expected_text = Counter(compact(item[0]) for item in labels.values())
    body_text = Counter(compact("".join(node.itertext())) for node in nodes(bound, "text"))
    all_text = Counter(compact("".join(node.itertext())) for node in nodes(composed, "text"))
    required = Counter(compact(item["text"]) for item in source["text_records"]
                       if item["required"] and item["source_role"] == "body_content")
    return {
        "parse": "ok",
        "font_syntax": check(validate_design_skill_font_families, root),
        "response_static": static(ET.tostring(root, encoding="unicode")),
        "dimensions_only": static(ET.tostring(probe, encoding="unicode")),
        "body_static": static(body),
        "full_static": static(full),
        "label_tokens": Counter("".join(e.itertext()).strip() for e in nodes(root, "text"))
                        == Counter(labels.keys()),
        "image_tokens": Counter(e.get("href", "").removeprefix("#") for e in nodes(root, "image"))
                        == Counter(images.keys()),
        "body_text_compact": body_text == expected_text,
        "body_image_bytes": Counter(map(image_digest, nodes(bound, "image"))) == expected_images,
        "body_records_absent_from_labels": sum((required - expected_text).values()),
        "body_records_absent_from_full": sum((required - all_text).values()),
        "labels_beyond_body_records": sum((expected_text - required).values()),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("responses", nargs="+", type=Path)
    failed = False
    for index, path in enumerate(parser.parse_args().responses, 1):
        try:
            result = compare(path)
        except (OSError, TypeError, KeyError, ValueError, ET.ParseError) as exc:
            failed = True
            result = {"incomplete": type(exc).__name__}
        print(json.dumps({"case": index, **result}))
    # Contract rejections are measurements. Nonzero means incomplete evidence.
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
