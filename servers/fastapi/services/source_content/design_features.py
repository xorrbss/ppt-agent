"""Payload-free, advisory cues for fitting source blocks into a new layout."""

from __future__ import annotations

import re
from collections.abc import Iterator
from math import isfinite
from statistics import median
from typing import Any

from services.source_content.contracts import SourceContentBlock, SourceSlideSize

_PATTERNS = {
    "time": re.compile(
        r"\b(?:19|20)\d{2}(?!\d)|\b\d{1,2}:\d{2}\b|\bQ[1-4]\b|"
        r"\d\s*(?:년|월|일|시|분|초|주|개월|분기|hours?\b|days?\b|months?\b|years?\b)",
        re.I,
    ),
    "number": re.compile(r"\d"),
    "percent": re.compile(r"[%％‰]|\bpercent(?:age)?\b|퍼센트", re.I),
    "currency": re.compile(
        r"[$€£¥₩￥￦₹]|\b(?:USD|EUR|GBP|JPY|KRW|CNY)\b|\d\s*(?:[천만억조]+\s*)?(?:원|달러|유로|엔)",
        re.I,
    ),
    "step": re.compile(
        r"\b(?:step|phase|stage)\s*[-.:#]?\s*\d+|\d+\s*단계|"
        r"^\s*(?:[①-⑳]|\(\d{1,2}\)|\d{1,2}[.)](?=\s))",
        re.I | re.M,
    ),
    "total": re.compile(r"\b(?:total|subtotal|sum)\b|합계|총계|소계|총액|총\s*\d", re.I),
}
_MARKERS = (*_PATTERNS, "heading")
_MAX_GROUPS = 12
_MAX_MEMBERS = 12


def _values(block: SourceContentBlock) -> Iterator[object]:
    payload = block.payload
    if block.kind in ("text", "source_note"):
        yield payload.get("text")
    elif block.kind == "table":
        for row in _sequence(payload.get("rows")):
            for cell in _sequence(row):
                yield cell.get("text") if isinstance(cell, dict) else cell
    elif block.kind == "chart":
        yield from _sequence(payload.get("categories"))
        for series in _sequence(payload.get("series")):
            if isinstance(series, dict):
                yield series.get("name")
                yield from _sequence(series.get("values"))


def _sequence(value: object) -> list | tuple:
    return value if isinstance(value, (list, tuple)) else ()


def semantic_features(block: SourceContentBlock) -> dict[str, Any]:
    markers = set()
    if block.semantic_role in ("title", "subtitle", "heading", "header", "section_title"):
        markers.add("heading")
    for value in _values(block):
        if type(value) in (int, float):
            markers.add("number")
        elif isinstance(value, str):
            for name, pattern in _PATTERNS.items():
                if name not in markers and pattern.search(value):
                    markers.add(name)
    result: dict[str, Any] = {"markers": [name for name in _MARKERS if name in markers]}
    preset = block.payload.get("preset")
    if isinstance(preset, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9]{0,63}", preset):
        result["shape_preset"] = preset
    return result


_Box = tuple[int, int, int, int]


def _frame(anchors: dict[str, _Box], slide_size: SourceSlideSize | None) -> tuple[str, _Box]:
    if not anchors:
        return "none", (0, 0, 0, 0)
    if slide_size and slide_size.cx > 0 and slide_size.cy > 0:
        return "slide", (0, 0, slide_size.cx, slide_size.cy)
    left, top, right, bottom = zip(*anchors.values())
    return "envelope", (min(left), min(top), max(right), max(bottom))


def _normalized(box: _Box, frame: _Box) -> list[float] | None:
    x, y, right, bottom = frame
    left, top = max(x, box[0]), max(y, box[1])
    width, height = min(right, box[2]) - left, min(bottom, box[3]) - top
    if width <= 0 or height <= 0:
        return None
    w, h = right - x, bottom - y
    # Round edges first so adjacent objects retain their shared boundary.
    x0, y0 = round((left - x) / w, 6), round((top - y) / h, 6)
    dx = round(round((left + width - x) / w, 6) - x0, 6)
    dy = round(round((top + height - y) / h, 6) - y0, 6)
    return [x0, y0, dx, dy] if dx > 0 and dy > 0 else None


def _aligned(bounds: dict[str, list[float]], axis: int) -> list[list[str]]:
    """Cluster matching centers or edges and keep one alignment per block per axis."""
    across = 1 - axis
    candidates: list[list[str]] = []
    for fraction in (0.5, 0.0, 1.0):
        positions = sorted((b[axis] + fraction * b[axis + 2], key) for key, b in bounds.items())
        start = 0
        while start < len(positions):
            end = start + 1
            while end < len(positions) and positions[end][0] - positions[start][0] <= 0.012:
                end += 1
            if end - start >= 2:
                strip = sorted((k for _, k in positions[start:end]), key=lambda k: bounds[k][across])
                group: list[str] = []
                for key in strip:
                    b = bounds[key]
                    if group:
                        prev = bounds[group[-1]]
                        overlap = prev[across] + prev[across + 2] - b[across]
                        if overlap > 0.15 * min(prev[across + 2], b[across + 2]):
                            continue
                    group.append(key)
                if len(group) >= 2:
                    candidates.append(group)
            start = end

    used: set[str] = set()
    groups = []
    for group in sorted(candidates, key=len, reverse=True):
        members = [key for key in group if key not in used]
        if len(members) >= 2:
            groups.append(members[:_MAX_MEMBERS])
            used.update(members)
            if len(groups) == _MAX_GROUPS:
                break
    return sorted(groups, key=lambda g: min(bounds[k][axis] for k in g))


def _grid_cells(rows: list[list[str]], cols: list[list[str]], text: set[str]) -> set[str]:
    # An isolated 2x2 alignment in a larger composition is weak table evidence.
    columns = {key: i for i, col in enumerate(cols) for key in col if key in text}
    matrix = [{columns[k]: k for k in row if k in columns} for row in rows]
    cells: set[str] = set()
    for i, row in enumerate(matrix):
        for other in matrix[:i]:
            common = row.keys() & other.keys()
            if len(common) < 2:
                continue
            matching = [r for r in matrix if common <= r.keys()]
            if len(common) >= 3 or len(matching) >= 3 or len(text) == 4:
                cells.update(r[c] for r in matching for c in common)
    return cells


def _infer_heading(
    source: list[SourceContentBlock], labels: dict[str, dict[str, Any]]
) -> None:
    """Allow a prominent top label in decks without title placeholders."""
    if any("heading" in meta["markers"] for meta in labels.values()):
        return
    sizes = {}
    for block in source:
        size = block.payload.get("dominantSizePt")
        if block.source_block_id not in labels:
            continue
        if type(size) in (int, float) and 0 < size and isfinite(size):
            sizes[block.source_block_id] = size
    if len(sizes) < 3:
        return
    typical = median(sizes.values())
    candidates = [
        key
        for key, size in sizes.items()
        if size >= 1.3 * typical
        and labels[key]["bounds"][1] <= 0.2
        and labels[key].get("line_count", 0) in (1, 2)
    ]
    if candidates:
        largest = max(sizes[k] for k in candidates)
        leaders = [k for k in candidates if sizes[k] == largest]
        if len(leaders) == 1:
            labels[leaders[0]]["markers"].append("heading")


def add_layout_features(
    blocks: list[dict[str, Any]],
    anchors: dict[str, _Box],
    slide_size: SourceSlideSize | None,
    source: list[SourceContentBlock],
) -> dict[str, Any]:
    """Annotate projected metadata only. Never promote alignments to graph edges."""
    basis, frame = _frame(anchors, slide_size)
    visible: dict[str, list[float]] = {}
    shapes: dict[str, list[float]] = {}
    labels: dict[str, dict[str, Any]] = {}
    native_table = False
    for block in blocks:
        key, metadata = block["id"], block["metadata"]
        if metadata["layer"] == "slide" and block["kind"] == "table":
            native_table = True
        if key not in anchors:
            continue
        bounds = _normalized(anchors[key], frame)
        if bounds is None:
            continue
        metadata["bounds"] = bounds
        # Container shapes under text would otherwise compete with their own labels.
        if block["kind"] == "shape" and block["role"] != "connector":
            shapes[key] = bounds
        elif block["kind"] in ("text", "image", "table", "chart") and block["role"] != "source_note":
            visible[key] = bounds
            if block["kind"] == "text":
                labels[key] = metadata
    _infer_heading(source, labels)
    text = {key for key, meta in labels.items() if "heading" not in meta["markers"]}
    items = visible if len(visible) >= 2 else shapes
    rows, cols = _aligned(items, 1), _aligned(items, 0)
    grid = _grid_cells(rows, cols, text)
    # An independent list may sit beside a table on the same slide.
    list_text = text - grid
    return {
        "basis": basis,
        "rows": rows,
        "cols": cols,
        "list_like": any(len(list_text.intersection(col)) >= 3 for col in cols),
        "table_like": native_table or bool(grid),
    }
