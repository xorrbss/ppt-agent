"""Deterministic capacity estimates for newly admitted template selections."""
from __future__ import annotations

import math
import unicodedata

FRAME_SELECTION_REVISION = "svg-template-frame-selection/v1"
AUTHORING_MARGIN_PX = 4.0


def is_contents_heading(title: str) -> bool:
    """Only an explicit agenda heading identifies a contents page."""
    return title.strip().casefold() in {"목차", "차례", "contents", "table of contents", "agenda"}


def line_widths(content: str) -> tuple[float, ...]:
    """Approximate nonempty source lines in em, including full-width scripts."""
    return tuple(sum(1.0 if unicodedata.east_asian_width(c) in "WF" else .55
                     for c in line if not unicodedata.combining(c))
                 for line in content.splitlines() if line.strip())


def capacity_score(frame: dict, lines: tuple[float, ...], size: float) -> tuple:
    """Prefer the smallest adequate body, or the most room when all overflow.

    Count writable spans at the template's usual line height. Merge overlapping
    obstacles on each row, clipping to the adapted authoring region. This is a
    ranking estimate only. Rendering and preservation checks remain mandatory.
    """
    box = frame["body_region"]
    margin = AUTHORING_MARGIN_PX
    left = box.get("x", 0) + margin
    top = box.get("y", 0) + margin
    width = box["width"] - 2 * margin
    height = box["height"] - 2 * margin
    size = max(1.0, size)
    pitch = 1.4 * size
    rows = max(0, math.floor(height / pitch))
    right = left + width
    blocks = sorted((b["x"] - margin, b["x"] + b["width"] + margin,
                     b["y"] - margin, b["y"] + b["height"] + margin)
                    for b in frame.get("forbidden_regions", ()))
    capacity = 0
    usable_rows = 0
    for row in range(rows):
        y = top + row * pitch
        cursor = left
        before = capacity
        for x0, x1, y0, y1 in blocks:
            if y1 <= y or y0 >= y + pitch or x1 <= cursor:
                continue
            capacity += max(0, math.floor((min(x0, right) - cursor) / size))
            cursor = max(cursor, x1)
            if cursor >= right:
                break
        capacity += max(0, math.floor((right - cursor) / size))
        usable_rows += capacity > before
    # Reserve a partial line per paragraph for wrapping and separation.
    demand = sum(max(line, width / size * .5) for line in lines)
    fits = capacity >= demand and usable_rows >= len(lines)
    # Prefer clear spans over obstructed ones within the same footprint.
    return fits, -width * height if fits else capacity, capacity
