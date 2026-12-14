"""Plan mixed pages from geometry. Source IDs survive grouping and reflow."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from math import isfinite
from statistics import median


class LayoutError(ValueError):
    """The source cannot be represented by this layout without losing data."""


@dataclass(frozen=True)
class Grid:
    ids: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]
    widths: tuple[float, ...]
    x: float
    y: float
    w: float
    h: float
    heights: tuple[float, ...] = ()
    merges: tuple[tuple[int, int, int, int], ...] = ()

    def __post_init__(self):
        if not self.rows or not self.rows[0] or any(len(r) != len(self.rows[0]) for r in self.rows):
            raise LayoutError("Non-rectangular source table")
        for tracks, count in ((self.widths, len(self.rows[0])), (self.heights, len(self.rows))):
            if tracks and (len(tracks) != count or any(
                    type(v) not in (float, int) or not isfinite(v) or v <= 0 for v in tracks)):
                raise LayoutError("Invalid table dimensions")
        occupied = set()
        for span in self.merges:
            if len(span) != 4 or any(type(i) is not int for i in span):
                raise LayoutError("Invalid table span")
            r, c, nr, nc = span
            if (min(r, c) < 0 or min(nr, nc) < 1 or nr * nc == 1
                    or r + nr > len(self.rows) or c + nc > len(self.rows[0])):
                raise LayoutError("Invalid table span")
            if not self.rows[r][c].strip():
                raise LayoutError("Merged table cell has no origin text")
            for i in range(r, r + nr):
                for j in range(c, c + nc):
                    if (i, j) in occupied or ((i, j) != (r, c) and self.rows[i][j].strip()):
                        raise LayoutError("Conflicting table span")
                    occupied.add((i, j))


@dataclass(frozen=True)
class Composition:
    number: int
    width: int
    height: int
    elements: tuple[dict, ...]
    grids: tuple[Grid, ...]
    heading: tuple[dict, ...]
    lead: dict | None


def _right(item):
    return item["x"] + item["w"]


def _bottom(item):
    return item["y"] + item["h"]


def _bands(items, tolerance):
    bands = []
    for item in sorted(items, key=lambda s: (s["y"], s["x"])):
        if not bands or item["y"] - bands[-1][0]["y"] > tolerance:
            bands.append([])
        bands[-1].append(item)
    return [sorted(row, key=lambda s: s["x"]) for row in bands]


def _drawn_grids(items, width, height):
    """Accept a grid only when repeated right edges prove its cell structure.

    The first column may span several rows. A covered slot is empty, never a
    duplicate of the label. Ambiguous rows are left out of the grid candidate.
    """
    tolerance = max(1, width / 500)
    bands = _bands([s for s in items if s["kind"] == "text"], tolerance)
    consumed = set()
    for start, band in enumerate(bands):
        if len(band) < 3 or any(s["id"] in consumed for s in band):
            continue
        line_height = median(s["h"] for s in band)
        if not 0 < line_height <= height * .05:
            continue
        if any(abs(_right(a) - b["x"]) > tolerance for a, b in zip(band, band[1:])):
            continue
        rows = [band]
        edges = [_right(cell) for cell in band]
        top = min(s["y"] for s in band)
        bottom = top + line_height
        for candidates in bands[start + 1:]:
            if candidates[0]["y"] - bottom > tolerance:
                break
            candidates = [s for s in candidates if s["x"] >= band[0]["x"] - tolerance
                          and _right(s) <= edges[-1] + tolerance]
            if not candidates:
                continue
            row = [None] * len(edges)
            for cell in candidates:
                hits = [i for i, edge in enumerate(edges) if abs(_right(cell) - edge) <= tolerance]
                if len(hits) != 1:
                    continue
                col = hits[0]
                left = edges[col - 1] if col else band[0]["x"]
                if row[col] or abs(cell["x"] - left) > max(tolerance, (edges[col] - left) * .08):
                    break
                row[col] = cell
            else:
                if any(c is None for c in row[1:]):
                    break
                if not row[0] and not any(r[0] and _bottom(r[0]) >= _bottom(row[-1]) - tolerance for r in rows):
                    break
                if any(abs(s["y"] - bottom) > tolerance for s in row if s):
                    break
                bottom = median(_bottom(s) for s in row[1:])
                rows.append(row)
                continue
            break
        if len(rows) < 4 or any(_bottom(c) > bottom + tolerance for r in rows for c in r if c):
            continue
        ids = tuple(c["id"] for r in rows for c in r if c)
        if consumed.intersection(ids):
            continue
        # A missing first cell is a continuation only if its actual origin
        # reaches the bottom of the final covered row.
        boundaries = [top] + [median(_bottom(s) for s in row[1:]) for row in rows]
        heights = tuple(b - a for a, b in zip(boundaries, boundaries[1:]))
        origins = [i for i, row in enumerate(rows) if row[0]] + [len(rows)]
        if min(heights) <= 0 or any(abs(_bottom(rows[i][0]) - boundaries[end]) > tolerance
                                    for i, end in zip(origins, origins[1:]) if end > i + 1):
            continue
        merges = tuple((i, 0, end - i, 1) for i, end in zip(origins, origins[1:]) if end > i + 1)
        consumed.update(ids)
        yield Grid(ids, tuple(tuple(s["text"] if s else "" for s in r) for r in rows),
                   tuple(s["w"] for s in band), band[0]["x"], top,
                   edges[-1] - band[0]["x"], bottom - top, heights, merges)


def compose(page: dict) -> Composition:
    width, height = page["width"], page["height"]
    items = page["items"]
    if width <= 0 or height <= 0 or len({s["id"] for s in items}) != len(items):
        raise LayoutError("Invalid canvas or duplicate source ID")
    for s in items:
        if not all(isfinite(s[k]) for k in ("x", "y", "w", "h")) or s["w"] < 0 or s["h"] < 0:
            raise LayoutError("Invalid element geometry")
        if s["kind"] not in {"chart", "table", "image", "text", "shape", "line"}:
            raise LayoutError("Unknown source element")
    grids = list(_drawn_grids(items, width, height))
    for s in items:
        if s["kind"] != "table":
            continue
        rows = tuple(tuple(r) for r in s["rows"])
        try:
            widths = tuple(s.get("widths", ()))
            heights = tuple(s.get("heights", ()))
            merges = tuple(tuple(span) for span in s.get("merges", ()))
        except TypeError as exc:
            raise LayoutError("Invalid table geometry") from exc
        if ("widths" in s and not widths) or ("heights" in s and not heights):
            raise LayoutError("Missing table dimensions")
        if not widths and rows and rows[0]:
            widths = (s["w"] / len(rows[0]),) * len(rows[0])
        grids.append(Grid((s["id"],), rows, widths, s["x"], s["y"], s["w"], s["h"],
                          heights, merges))
    grouped = {key for grid in grids for key in grid.ids}
    texts = [s for s in items if s["id"] not in grouped and s["kind"] == "text"]
    # A full-width statement followed by the body is a useful reflow boundary.
    lead = min((s for s in texts if s["w"] >= width * .73 and .12 * height <= s["y"] <= .33 * height
                and s["h"] >= .055 * height), key=lambda s: s["y"], default=None)
    heading = ()
    if lead:
        heading = tuple(sorted((s for s in texts if _bottom(s) <= lead["y"] + 1),
                               key=lambda s: (round(s["y"] / 4), s["x"])))
        if not heading or any(s["y"] < _bottom(lead) - 1 for s in items
                              if s["kind"] in {"image", "chart", "table"}):
            lead, heading = None, ()
    # Some layouts supply the governing strip as decoration only. Identify a
    # separate title band by the whitespace before the first body objects.
    if not lead:
        titles = [s for s in texts if s["w"] >= width * .6 and _bottom(s) < height * .25]
        if titles:
            edge = max(_bottom(s) for s in titles)
            above = tuple(sorted((s for s in texts if _bottom(s) <= edge),
                                 key=lambda s: (round(s["y"] / 4), s["x"])))
            below = [s["y"] for s in items if s["kind"] in {"text", "chart", "table", "image"}
                     and s not in above and s.get("role") != "footer"]
            if below and min(below) - edge >= height * .04:
                heading = above
    grouped.update(s["id"] for s in heading)
    if lead:
        grouped.add(lead["id"])
    elements = tuple(s for s in items if s["id"] not in grouped)
    assignment = Counter(s["id"] for s in elements + heading)
    assignment.update(key for grid in grids for key in grid.ids)
    if lead:
        assignment.update([lead["id"]])
    if assignment != Counter(s["id"] for s in items):
        raise LayoutError("Source assignments must be one to one")
    return Composition(page["number"], width, height, elements, tuple(grids), heading, lead)
