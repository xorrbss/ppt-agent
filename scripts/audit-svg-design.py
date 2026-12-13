"""Compare two frozen SVG decks offline. Requires the backend's defusedxml.

Use local paths. Capture stdout outside the input directories. Pages sort by
natural filename order within one folder. No resources are loaded or rendered.
"""

import argparse
from collections import Counter
from contextlib import contextmanager
from io import BytesIO
from itertools import zip_longest
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import stat
import struct
import sys
import unicodedata
from zipfile import ZipFile

from defusedxml.ElementTree import iterparse


MAX_PAGES = 300
PAGE_BYTES = 8 << 20
DECK_BYTES = 128 << 20
SVG = "{http://www.w3.org/2000/svg}"
SKIP = {"defs", "metadata", "title", "desc", "symbol", "clipPath", "mask", "pattern", "style", "script"}
BOXES = {"rect", "image", "circle", "ellipse", "line", "polygon", "polyline"}
NUMBER = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
MARKERS = ("chart", "table")


def require(condition):
    if not condition:
        raise ValueError


def order(name):
    return tuple(int(s) if s.isdecimal() else s for s in re.split(r"(\d+)", name.casefold()))


def local_path(value):
    # Reject URL, UNC and device paths before opening anything.
    require(not value.replace("\\", "/").startswith("//") and "://" not in value)
    path = Path(value)
    require(len(path.drive) <= 2 and not path.is_symlink())
    return path


@contextmanager
def pages(value):
    path = local_path(value)
    entries = {}
    total = 0

    def add(name, size, item):
        nonlocal total
        total += size
        key = order(name)
        require(0 < size <= PAGE_BYTES and total <= DECK_BYTES)
        require(len(entries) < MAX_PAGES and key not in entries)
        entries[key] = item

    if path.is_dir():
        for i, p in enumerate(path.iterdir()):
            require(i < 1024)
            if p.suffix.casefold() == ".svg":
                info = p.lstat()
                require(stat.S_ISREG(info.st_mode))
                add(p.name, info.st_size, p)
        require(entries)
        yield [lambda p=entries[k]: p.open("rb") for k in sorted(entries)]
        return

    require(path.is_file() and path.suffix.casefold() == ".zip")
    with path.open("rb") as stream:
        # Bound the central directory before ZipFile allocates one object per entry.
        require(22 <= stream.seek(0, os.SEEK_END) <= DECK_BYTES)
        stream.seek(-22, os.SEEK_END)
        magic, disk, start, count, n, size, offset, comment = struct.unpack("<4s4H2LH", stream.read(22))
        require(magic == b"PK\x05\x06" and not (disk or start or comment))
        require(count == n <= 1024 and size <= 512 * 1024 and offset + size + 22 == stream.tell())
        with ZipFile(stream) as archive:
            require(len(archive.infolist()) == n)
            folders = set()
            for item in archive.infolist():
                p = PurePosixPath(item.filename)
                require(not p.is_absolute() and ".." not in p.parts and "\\" not in item.filename)
                require(item.orig_filename == item.filename and not stat.S_ISLNK(item.external_attr >> 16))
                if item.is_dir() or p.suffix.casefold() != ".svg":
                    continue
                require(item.compress_type in (0, 8) and not item.flag_bits & 1)
                folders.add(p.parent)
                add(p.name, item.file_size, item)
            require(entries and len(folders) == 1)
            yield [lambda item=entries[k]: archive.open(item) for k in sorted(entries)]


def number(raw):
    require(len(raw) <= 64 and re.fullmatch(NUMBER, raw))
    value = float(raw)
    require(math.isfinite(value) and abs(value) <= 1e9)
    return value


def numbers(raw):
    require(len(raw) <= 65536)
    require(not re.search(r"^\s*,|,\s*,|,\s*$", raw))
    return [number(s) for s in raw.replace(",", " ").split()]


def length(node, name, default="0"):
    raw = node.get(name, default).strip()
    if not re.fullmatch(NUMBER + r"(?:px)?", raw):
        raise NotImplementedError
    return number(raw.removesuffix("px"))


def canvas(root):
    if "viewBox" in root.attrib:
        x, y, w, h = numbers(root.get("viewBox"))
    else:
        x = y = 0
        w, h = length(root, "width"), length(root, "height")
    require(w > 0 and h > 0)
    return x, y, x + w, y + h


def bounds(node, tag):
    def get(name):
        return length(node, name)

    if tag in ("rect", "image"):
        if not {"width", "height"} <= node.attrib.keys():
            raise NotImplementedError
        x, y, w, h = map(get, ("x", "y", "width", "height"))
        require(w >= 0 and h >= 0)
        return x, y, x + w, y + h
    if tag in ("circle", "ellipse"):
        x, y = get("cx"), get("cy")
        a, b = (get("r"),) * 2 if tag == "circle" else (get("rx"), get("ry"))
        require(a >= 0 and b >= 0)
        return x - a, y - b, x + a, y + b
    if tag == "line":
        coords = list(map(get, ("x1", "y1", "x2", "y2")))
    else:
        coords = numbers(node.get("points", ""))
        require(len(coords) >= 4 and len(coords) % 2 == 0)
    xs, ys = coords[::2], coords[1::2]
    return min(xs), min(ys), max(xs), max(ys)


def inspect_page(data):
    depth = 0
    in_text = False
    for i, (event, node) in enumerate(iterparse(BytesIO(data), events=("start", "end"), forbid_dtd=True)):
        depth += 1 if event == "start" else -1
        if node.tag in ("text", SVG + "text"):
            require(not in_text or event == "end")
            in_text = event == "start"
        require(i < 60000 and depth <= 64 and len(node.attrib) <= 128)
    root = node
    require(root.tag in ("svg", SVG + "svg"))
    left, top, right, bottom = canvas(root)
    counts = Counter(dict.fromkeys((
        "textBlocks", "images", "geometryChecked", "geometryOutside", "geometrySkipped",
        "textAnchorsChecked", "textAnchorsOutside", "textAnchorsSkipped",
        "chartMarkers", "tableMarkers",
    ), 0))
    blocks = []

    def visit(element, skip=False):
        tag = element.tag.removeprefix(SVG)
        if tag in SKIP:
            return
        skip = skip or "transform" in element.attrib or (tag == "svg" and element is not root)
        for kind in MARKERS:
            if any(k.startswith("data-" + kind) or k.startswith("data-source-" + kind)
                   or (k in ("id", "class", "role", "data-role", "data-kind", "data-type")
                       and re.search(rf"(?<![a-z]){kind}(?![a-z])", v, re.I))
                   for k, v in element.items()):
                counts[kind + "Markers"] += 1
        if tag == "image":
            counts["images"] += 1
        if tag == "text":
            # Match source-template-content-audit.py normal() without importing its PPTX path.
            text = re.sub(r"\s+", "", unicodedata.normalize("NFC", "".join(element.itertext())))
            if text:
                blocks.append(text)
        anchor = tag in ("text", "tspan")
        if anchor or tag in BOXES or tag in ("path", "use"):
            key = "textAnchors" if anchor else "geometry"
            try:
                if skip or tag in ("path", "use"):
                    raise NotImplementedError
                if anchor:
                    if not {"x", "y"} <= element.attrib.keys():
                        raise NotImplementedError
                    x = x2 = length(element, "x") + length(element, "dx")
                    y = y2 = length(element, "y") + length(element, "dy")
                else:
                    x, y, x2, y2 = bounds(element, tag)
                counts[key + "Checked"] += 1
                if x < left or y < top or x2 > right or y2 > bottom:
                    counts[key + "Outside"] += 1
            except NotImplementedError:
                counts[key + "Skipped"] += 1
        for child in element:
            visit(child, skip)

    visit(root)
    counts["textBlocks"] = len(blocks)
    counts["normalizedCharacters"] = sum(map(len, blocks))
    return counts, blocks


def audit(path):
    remaining = DECK_BYTES
    with pages(path) as sources:
        for open_page in sources:
            with open_page() as stream:
                data = stream.read(PAGE_BYTES + 1)
            remaining -= len(data)
            require(remaining >= 0 and len(data) <= PAGE_BYTES)
            yield inspect_page(data)


def compare(before, after, same_content):
    totals = [Counter(), Counter()]
    rows = []
    for i, pair in enumerate(zip_longest(audit(before), audit(after)), 1):
        row = {"page": i}
        for key, entry, total in zip(("before", "after"), pair, totals):
            row[key] = entry[0] if entry else None
            if entry:
                total.update(entry[0])
                total["pages"] += 1
        if all(pair):
            row["markerDelta"] = {k: pair[1][0][k] - pair[0][0][k] for k in ("chartMarkers", "tableMarkers")}
            if same_content:
                a, b = pair[0][1], pair[1][1]
                row["differentBlockPositions"] = sum(u != v for u, v in zip_longest(a, b))
                row["orderedTextChanged"] = "".join(a) != "".join(b)
        rows.append(row)
    return {
        "before": totals[0], "after": totals[1], "pages": rows,
        "unpairedPages": abs(totals[0]["pages"] - totals[1]["pages"]),
        "changedMarkerPages": sum(any(r.get("markerDelta", {}).values()) for r in rows),
        "changedTextPages": sum(r.get("orderedTextChanged", False) for r in rows) if same_content else None,
        "limits": [
            "Natural filename order, paired by position only. Unpaired pages excluded from changes.",
            "Markers count tagged elements, not native objects. Zero can mean missing metadata.",
            "Outside means basic geometry or explicit text baseline anchor outside viewBox. No glyph extents, CSS, clipping, stroke, visibility or overlap checks. Transforms and paths skipped.",
            "Text compares XML text element order with NFC and whitespace removed. Block splits can change positions without changing concatenated text.",
        ],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(prog="audit-svg-design", description=__doc__, allow_abbrev=False)
    parser.add_argument("before")
    parser.add_argument("after")
    parser.add_argument("--same-content", action="store_true", help="Compare normalized text by page position")
    try:
        args, unknown = parser.parse_known_args()
        require(not unknown)
        print(json.dumps(compare(args.before, args.after, args.same_content), allow_nan=False))
    except Exception:
        print('{"error":"invalid, unsupported, oversized or unreadable SVG deck"}', file=sys.stderr)
        sys.exit(2)
