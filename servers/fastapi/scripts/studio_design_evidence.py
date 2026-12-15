"""Offline Studio evidence inventory. All output leaves are numeric.

Run with --folder DIR [--baseline DIR]. Flags use 1/0, unavailable evidence
uses -1. Differences are review signals, not findings of loss or acceptance.
Sizes are SVG px and PPTX points. Deltas run left to right as named.
Only referenced slide-local media and chart caches are inspected. Inherited
artwork, computed fonts, raster text and Office rendering need separate checks.
"""
import argparse
import base64
import hashlib
import io
import json
import math
import posixpath
import re
import unicodedata
import warnings
import zipfile
from collections import Counter
from pathlib import Path
from urllib.parse import unquote, unquote_to_bytes

from lxml import etree as ET
from PIL import Image


NS = {
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "c": "http://schemas.openxmlformats.org/drawingml/2006/chart",
}
RID = "{" + NS["r"] + "}"
SHAPES = ("sp", "pic", "grpSp", "cxnSp", "graphicFrame", "contentPart")
VECTOR = ("rect", "circle", "ellipse", "path", "line", "polygon", "polyline",
          "image", "text", "g", "use")


def xml(data):
    root = ET.fromstring(data, ET.XMLParser(resolve_entities=False, no_network=True,
                                           remove_comments=True, remove_pis=True))
    if root.getroottree().docinfo.doctype:
        raise ValueError
    return root


def sha(data):
    return hashlib.sha256(data).hexdigest()


def read(folder, name):
    path = folder / (name + ".json")
    return json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else {}


def number(value):
    if type(value) in (int, float) and math.isfinite(value) and value >= 0:
        return value
    return -1


def same(a, b):
    return -1 if a is None or b is None else int(a == b)


def key(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def normalize(text):
    # Retain signs, decimal separators, case, punctuation and compatibility glyphs.
    return "".join(unicodedata.normalize("NFC", text).split())


def paragraph(node):
    return normalize("".join(t.text or "" for t in node.iterfind(".//a:t", NS)))


def delta(left, right):
    a, b = Counter(left), Counter(right)
    return {"left_only": sum((a - b).values()), "right_only": sum((b - a).values())}


class Inventory:
    def __init__(self):
        self.text = []
        self.images = []
        self.pixels = []
        self.shapes = Counter()
        self.fonts = []
        self.sizes = []
        self.tables = []
        self.cells = []
        self.cell_paragraphs = []
        self.series = []
        self.values = []
        self.stats = Counter(charts=0, png=0, unresolved_images=0, undecoded_images=0,
                             unresolved_charts=0, empty_series=0, cache_count_mismatch=0)

    def image(self, data):
        if not data:
            self.stats["unresolved_images"] += 1
            return
        self.images.append(sha(data))
        self.stats["png"] += int(data.startswith(b"\x89PNG\r\n\x1a\n"))
        try:
            with Image.open(io.BytesIO(data)) as image:
                rgba = image.convert("RGBA")
                self.pixels.append((rgba.size, sha(rgba.tobytes())))
        except (OSError, ValueError, Image.DecompressionBombError,
                Image.DecompressionBombWarning):
            self.stats["undecoded_images"] += 1

    def chart(self, root):
        self.stats["charts"] += 1
        for series in root.iterfind(".//c:ser", NS):
            entries = []
            for field in series:
                kind = ET.QName(field).localname
                if kind not in ("tx", "cat", "val", "xVal", "yVal", "bubbleSize"):
                    continue
                for group in field.iter():
                    points = group.findall("c:pt", NS)
                    size = group.find("c:ptCount", NS)
                    if size is not None:
                        self.stats["cache_count_mismatch"] += int(
                            size.get("val") != str(len(points)))
                    if points:
                        values = sorted((int(pt.get("idx")), normalize(
                            pt.findtext("c:v", "", NS))) for pt in points)
                        entries.append((kind, values))
                        self.values.extend((kind, v) for _, v in values)
                literal = field.findtext("c:v", None, NS)
                if literal is not None:
                    entries.append((kind, normalize(literal)))
                    self.values.append((kind, normalize(literal)))
            self.stats["empty_series"] += int(not any(
                kind in ("val", "yVal") for kind, _ in entries))
            self.series.append(key(entries))

    def summary(self):
        result = {name: len(getattr(self, name)) for name in
                  ("text", "images", "pixels", "fonts", "tables", "cells", "series", "values")}
        return {**result, **self.stats, "shapes": dict(self.shapes),
                "font_families": len(set(self.fonts)),
                "min_explicit_size": min(self.sizes, default=-1),
                "max_explicit_size": max(self.sizes, default=-1),
                "unique_images": len(set(self.images)), "characters": sum(map(len, self.text))}


def svg(path):
    result = Inventory()
    root = xml(path.read_bytes())
    for element in root.iter():
        tag = ET.QName(element).localname
        if tag in VECTOR:
            result.shapes[tag] += 1
        if tag == "text":
            result.text.append(normalize("".join(element.itertext())))
        if element.get("font-family"):
            result.fonts.append(element.get("font-family").strip().casefold())
        size = element.get("font-size", "").removesuffix("px")
        if re.fullmatch(r"\d+(?:\.\d+)?", size):
            result.sizes.append(float(size))
        if tag == "image":
            href = element.get("href") or element.get("{http://www.w3.org/1999/xlink}href", "")
            head, sep, body = href.partition(",")
            data = None
            if sep and head.lower().startswith("data:image/"):
                data = unquote_to_bytes(body)
                if ";base64" in head.lower():
                    data = base64.b64decode(b"".join(data.split()), validate=True)
            result.image(data)
    return result


def relationships(z, part):
    folder, filename = posixpath.split(part)
    rel = posixpath.join(folder, "_rels", filename + ".rels")
    if rel not in z.namelist():
        return {}
    return {r.get("Id"): posixpath.normpath(posixpath.join(
        folder, unquote(r.get("Target")))).lstrip("/")
        for r in xml(z.read(rel)) if r.get("TargetMode") != "External"}


def slide(z, part):
    result = Inventory()
    root = xml(z.read(part))
    rel = relationships(z, part)
    result.text = [paragraph(p) for p in root.iterfind(".//a:p", NS)]
    for tag in SHAPES:
        result.shapes[tag] = len(root.findall(".//p:" + tag, NS))
    result.fonts = [v.strip().casefold() for v in root.xpath(
        ".//a:latin/@typeface | .//a:ea/@typeface | .//a:cs/@typeface", namespaces=NS)]
    result.sizes = [int(v) / 100 for v in root.xpath(
        ".//a:rPr/@sz | .//a:defRPr/@sz", namespaces=NS) if v.isdigit()]
    for node in root.xpath(".//a:blip | .//*[local-name()='svgBlip']", namespaces=NS):
        target = rel.get(node.get(RID + "embed"))
        result.image(z.read(target) if target in z.NameToInfo else None)
    for tbl in root.iterfind(".//a:tbl", NS):
        rows = []
        for row in tbl.findall("a:tr", NS):
            cells = []
            for cell in row.findall("a:tc", NS):
                content = paragraph(cell)
                result.cells.append(content)
                # Run boundaries may differ with font fallback. Paragraphs,
                # explicit breaks and literal spaces still carry information.
                result.cell_paragraphs.append(tuple(
                    "".join("\n" if node.tag == ET.QName(NS["a"], "br") else node.text or ""
                            for node in para.iter() if node.tag in {
                                ET.QName(NS["a"], "br"), ET.QName(NS["a"], "t")})
                    for para in cell.iterfind("./a:txBody/a:p", NS)))
                cells.append((content, *(cell.get(k, "1" if k.endswith("Span") else "0")
                                         for k in ("gridSpan", "rowSpan", "hMerge", "vMerge"))))
            rows.append(cells)
        result.tables.append(key(rows))
    for node in root.iterfind(".//c:chart", NS):
        target = rel.get(node.get(RID + "id"))
        if target not in z.NameToInfo:
            result.stats["unresolved_charts"] += 1
            continue
        chart = xml(z.read(target))
        result.chart(chart)
        result.fonts.extend(v.strip().casefold() for v in chart.xpath(
            ".//a:latin/@typeface | .//a:ea/@typeface", namespaces=NS))
    return result


def deck(path):
    with zipfile.ZipFile(path) as z:
        part = "ppt/presentation.xml"
        rel = relationships(z, part)
        order = xml(z.read(part)).findall("p:sldIdLst/p:sldId", NS)
        return [slide(z, rel[node.get(RID + "id")]) for node in order]


def compare(a, b, cross=False):
    if a is None or b is None:
        return {"available": 0}
    x, y = "".join(a.text), "".join(b.text)
    numeric = re.compile(r"[+−-]?\d+(?:[.,]\d+)*%?")
    # Character bags alone cannot detect permutations. Keep order and segment signals.
    result = {"available": 1, "ordered_text_equal": int(x == y),
              "characters": delta(x, y), "segments": delta(filter(bool, a.text),
                                                            filter(bool, b.text)),
              "numeric_fragments": delta(numeric.findall(" ".join(a.text)),
                                         numeric.findall(" ".join(b.text))),
              "image_bytes": delta(a.images, b.images), "rgba": delta(a.pixels, b.pixels),
              "font_families": delta(set(a.fonts), set(b.fonts))}
    if not cross:
        for name in ("shapes", "tables", "cells", "series", "values"):
            result[name] = delta(getattr(a, name), getattr(b, name))
        result["series_order_equal"] = int(a.series == b.series)
        result["table_order_equal"] = int(a.tables == b.tables)
        if a.cell_paragraphs or b.cell_paragraphs:
            result["literal_cell_changes"] = (
                sum(x != y for x, y in zip(a.cell_paragraphs, b.cell_paragraphs))
                + abs(len(a.cell_paragraphs) - len(b.cell_paragraphs)))
    return result


def parsed(value):
    return json.loads(value) if isinstance(value, str) and value.strip() else value


def digest(value):
    if isinstance(value, str) and re.fullmatch("[a-fA-F0-9]{64}", value):
        return value.lower()
    return None


def at(items, index):
    return items[index] if index < len(items) else None


def inspect(folder):
    started, current, download = (read(folder, n) for n in ("started", "current", "download"))
    request = started.get("request") or {}
    pages = parsed(request.get("pages")) or []
    reported = [s["number"] for s in current.get("slides", [])]
    if not all(isinstance(p, list) and all(type(i) is int and i > 0 for i in p)
               for p in (pages, reported)):
        raise ValueError
    pin = parsed(request.get("template_pin")) or None
    usage = current.get("usage") or {}
    path = folder / "AX-Studio-V2.pptx"
    exists = path.is_file()
    actual = sha(path.read_bytes()) if exists else None
    ppt = deck(path) if exists else []
    vectors = {}
    for file in folder.glob("AX-*.svg"):
        match = re.fullmatch(r"AX-(\d+)\.svg", file.name)
        if match:
            page = int(match[1])
            if page in vectors:
                raise ValueError
            vectors[page] = svg(file)
    unique = bool(reported) and len(set(reported)) == len(reported)
    rows = []
    for i in range(max(len(reported), len(ppt))):
        page = at(reported, i)
        a, b = vectors.get(page), at(ppt, i)
        matches = [n for n, v in vectors.items() if b and any(b.text)
                   and Counter(filter(bool, v.text)) == Counter(filter(bool, b.text))]
        rows.append({"number": page or -1, "position": i + 1,
                     "svg": a.summary() if a else {}, "pptx": b.summary() if b else {},
                     "svg_to_pptx": compare(a, b, True),
                     "text_candidate_count": len(matches),
                     "unique_position_match": int(matches[0] == page) if len(matches) == 1 else -1})
    summary = {
        "ready": int(current.get("state") == "ready"),
        "source_digest_present": int(digest(started.get("src")) is not None),
        "requested_pages": pages, "reported_pages": reported,
        "order_equal": same(pages or None, reported or None),
        "reported_unique": int(unique), "requested_unique": int(bool(pages) and
                                                            len(set(pages)) == len(pages)),
        "svg_count": len(vectors), "svg_pages": delta(reported, vectors.keys()),
        "slide_count": len(ppt) if exists else -1,
        "slide_count_equal": same(len(reported) if reported else None, len(ppt) if exists else None),
        "pin_present": int(bool(pin)), "pin_equal": same(pin, current.get("template_pin")),
        "variant_equal": same(request.get("variant"), current.get("variant")),
        "layout_equal": same(request.get("body_layout"), current.get("body_layout")),
        "frame_policy_equal": same(request.get("frame_policy"), current.get("frame_policy")),
        "ready_pages": sum(s.get("state") == "ready" for s in current.get("slides", [])),
        "operation_present": int(bool(download.get("operation"))),
        "artifact_present": int(bool(download.get("artifact"))),
        "sha_equal": same(digest(download.get("sha")), actual),
        "bytes_equal": same(download.get("bytes"), path.stat().st_size if exists else None),
        "start_present": int(number(started.get("start")) >= 0),
        "download_seconds": number(download.get("seconds")),
        "model_present": int(bool(usage.get("model"))),
        **{k: number(usage.get(k)) for k in ("elapsed_ms", "calls", "input_tokens", "output_tokens")},
        "slides": rows,
    }
    identity = {"source": digest(started.get("src")), "pages": pages or None,
                "mode": request.get("mode"), "brand": request.get("brand"),
                "frame_policy": request.get("frame_policy"), "body_layout": request.get("body_layout"),
                "variant": request.get("variant"), "pin": pin, "model": usage.get("model"),
                "operation": download.get("operation") or None,
                "artifact": download.get("artifact") or None, "sha": actual}
    # Match by reported source page only when the position mapping is unambiguous.
    linked = dict(zip(reported, ppt)) if unique and len(ppt) == len(reported) else {}
    return summary, identity, vectors, linked


def resource_comparison(old, new, equal):
    """Compare like-for-like requests, allowing a change of body algorithm.

    These ratios describe a single pair. Server elapsed time excludes client
    wait, and subscription charges cannot be reconstructed from token usage.
    """
    matched = all(equal[k] == 1 for k in ("source", "pages", "mode", "brand",
                                          "variant", "frame_policy", "pin"))
    fields = ("order_equal", "reported_unique", "pin_equal", "variant_equal",
              "layout_equal", "frame_policy_equal", "ready")
    complete = all(all(s[k] == 1 for k in fields)
                   and s["ready_pages"] == len(s["requested_pages"])
                   and not any(s["svg_pages"].values()) for s in (old, new))
    result = {"same_inputs": int(matched), "complete_pair": int(complete),
              "server_time_ratio_pct": -1, "token_ratio_pct": -1,
              "zero_calls_preserved": -1}
    if not matched or not complete:
        return result
    if old["elapsed_ms"] > 0 and new["elapsed_ms"] >= 0:
        result["server_time_ratio_pct"] = round(100 * new["elapsed_ms"] / old["elapsed_ms"], 2)
    if old["calls"] == 0 and new["calls"] >= 0:
        result["zero_calls_preserved"] = int(new["calls"] == 0)
    counts = ("input_tokens", "output_tokens")
    if equal["model"] == 1 and all(s[k] >= 0 for k in counts for s in (old, new)):
        before, after = (sum(s[k] for k in counts) for s in (old, new))
        if before:
            result["token_ratio_pct"] = round(100 * after / before, 2)
    return result


def report(folder, baseline):
    summary, identity, vectors, ppt = inspect(folder)
    result = {"candidate": summary}
    if baseline:
        old, prior, old_vectors, old_ppt = inspect(baseline)
        result["baseline"] = old
        result["equal"] = {k: same(prior[k], v) for k, v in identity.items()}
        result["resources"] = resource_comparison(old, summary, result["equal"])
        result["baseline_to_candidate"] = [
            {"number": n, "svg": compare(old_vectors.get(n), vectors.get(n)),
             "pptx": compare(old_ppt.get(n), ppt.get(n))}
            for n in sorted(set(old_vectors) | set(vectors) | set(old_ppt) | set(ppt))]
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", type=Path, required=True)
    parser.add_argument("--baseline", type=Path)
    args = parser.parse_args()
    warnings.simplefilter("error", Image.DecompressionBombWarning)
    try:
        print(json.dumps(report(args.folder, args.baseline), allow_nan=False, separators=(",", ":")))
    except Exception:
        # Do not emit exception strings, XML data, filesystem paths or identifiers.
        print('{"inventory_error":1}')
        raise SystemExit(1) from None
