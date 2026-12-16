"""Compare ordered source PPTX pages to local presentation GET responses.

--pages labels the selected deck in presentation order. Coordinates are
percentages of each canvas. Image matches are geometric, not brand proof.
"""
import argparse
import http.client
import json
import math
import posixpath
import re
import sys
import uuid
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from urllib.parse import urlsplit


def read_deck(value, base):
    if Path(value).is_file():
        return json.loads(Path(value).read_bytes())
    url = urlsplit(base)
    if (url.scheme != "http" or url.hostname not in ("localhost", "127.0.0.1", "::1")
            or url.path.strip("/") or url.username or url.query or url.fragment):
        raise ValueError
    key = uuid.UUID(value)
    conn = http.client.HTTPConnection("::1" if url.hostname == "::1" else "127.0.0.1",
                                      url.port or 80, timeout=30)
    try:
        conn.request("GET", f"/api/v1/ppt/presentation/{key}",
                     headers={"X-Document-Canvas-Contracts": "document-canvas/v1"})
        response = conn.getresponse()
        if response.status != 200:
            raise SystemExit(f"Local GET failed (HTTP {response.status})")
        data = json.load(response)
        if uuid.UUID(data["id"]) != key:
            raise ValueError
        return data
    finally:
        conn.close()


def relations(z, part):
    folder, name = posixpath.split(part)
    root = ET.fromstring(z.read(f"{folder}/_rels/{name}.rels"))
    return {r.attrib["Id"]: posixpath.normpath(posixpath.join(folder, r.attrib["Target"])).lstrip("/")
            for r in root if r.get("TargetMode") != "External"}


def box(values, size):
    result = [round(float(v) * 100 / size[i % 2], 2) for i, v in enumerate(values)]
    if not all(map(math.isfinite, result)) or min(result[2:]) <= 0:
        raise ValueError
    return result


def edge_picture(b):
    x, y, w, h = b
    return w <= 30 and h <= 15 and (y + h / 2 < 20 or y + h / 2 > 85)


def source_slots(path):
    with zipfile.ZipFile(path) as z:
        part = "ppt/presentation.xml"
        root = ET.fromstring(z.read(part))
        size = [int(root.find("{*}sldSz").attrib[k]) for k in ("cx", "cy")]
        links = relations(z, part)
        for item in root.find("{*}sldIdLst"):
            slide = links[item.attrib["{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"]]
            layout, = [v for v in relations(z, slide).values() if "/slideLayouts/" in v]
            tree = ET.fromstring(z.read(layout)).find(".//{*}spTree")
            if tree.find(".//{*}grpSp//{*}pic") is not None:
                raise ValueError
            slots = []
            for pic in tree.findall("{*}pic"):
                xf = pic.find("{*}spPr/{*}xfrm")
                off, ext = xf.find("{*}off"), xf.find("{*}ext")
                b = box([off.get("x"), off.get("y"), ext.get("cx"), ext.get("cy")], size)
                if edge_picture(b):
                    slots.append(b)
            yield slots


def positions(node, dx=0, dy=0):
    tag = node.tag.split("}")[-1]
    if tag in ("defs", "clipPath", "mask", "pattern", "symbol"):
        return
    transform = node.get("transform", "").strip()
    if transform:
        match = re.fullmatch(r"translate\(([^()]+)\)", transform)
        if not match:
            if any(t.tag.endswith(("}image", "}text")) for t in node.iter()):
                raise ValueError
            return
        offsets = list(map(float, match[1].replace(",", " ").split()))
        dx += offsets[0]
        dy += offsets[1] if len(offsets) > 1 else 0
    if tag in ("image", "text"):
        yield tag, node, dx + float(node.get("x", 0)), dy + float(node.get("y", 0))
    for child in node:
        yield from positions(child, dx, dy)


def inspect(slide, slots):
    root = ET.fromstring(slide["svg_content"])
    ox, oy, w, h = map(float, root.attrib["viewBox"].split())
    receipt = slide["content"]["svgReceipt"]
    context = receipt["svg_template_page"]
    frame = receipt["source_preservation"]["source_frame_content"]["frame"]
    anchors, baselines = [], []
    for tag, node, x, y in positions(root, -ox, -oy):
        if tag == "image":
            b = box([x, y, node.attrib["width"], node.attrib["height"]], (w, h))
            if edge_picture(b):
                anchors.append(b)
        elif "".join(node.itertext()).strip():
            baselines.append(y / h)
    matches = []
    for slot in slots:
        matches.append([i for i, b in enumerate(anchors)
                        if max(abs(a - c) for a, c in zip(slot, b)) <= 2])
    status = (context.get("governing_source") or {}).get("status")
    region = context["body_region"]
    bottom = (region["y"] + region["height"]) / h
    bands = [e["bounds"] for e in frame["elements"] if e.get("dynamic_key") == "governing"]
    height = frame["source_canvas"]["logical_size"]["height"]
    occupied = any(b["y"] / height <= y <= (b["y"] + b["height"]) / height
                   for b in bands for y in baselines)
    return {"edgeImageAnchorsPct": anchors, "slotAnchorIndices": matches,
            "unmatchedSlots": matches.count([]),
            "governing": status if status in ("bound", "absent", "ambiguous") else "unknown",
            "governingBandText": occupied, "bodyBottomPct": round(bottom * 100, 2),
            "emptyBandRisk": any(b["y"] / height >= bottom - .01 for b in bands) and not occupied}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-pptx", required=True)
    parser.add_argument("--pages", required=True)
    parser.add_argument("--base-url", default="http://localhost:5000")
    parser.add_argument("--before", required=True)
    parser.add_argument("--after")
    args = parser.parse_args()
    labels = list(map(int, args.pages.split(",")))
    slots = list(source_slots(args.source_pptx))
    if len(set(labels)) != len(slots) or len(labels) != len(slots) or min(labels) < 1:
        raise SystemExit("Supply one unique positive page label per source slide")
    rows = [{"page": n, "layoutLogoSlotsPct": s} for n, s in zip(labels, slots)]
    for name, value in (("before", args.before), ("after", args.after)):
        if not value:
            continue
        slides = sorted(read_deck(value, args.base_url)["slides"], key=lambda s: s["index"])
        if [s["index"] for s in slides] != list(range(len(rows))):
            raise SystemExit("Slide count or order mismatch")
        for row, slide in zip(rows, slides):
            row[name] = inspect(slide, row["layoutLogoSlotsPct"])
    print(json.dumps(rows, allow_nan=False))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"Unsupported input or local read failure ({type(error).__name__})", file=sys.stderr)
        sys.exit(1)
