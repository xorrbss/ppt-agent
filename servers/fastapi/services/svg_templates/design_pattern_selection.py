"""Choose source-backed page structures without inspecting source copy or asset IDs."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from statistics import median

SEQUENCE_EDGES = {"next", "precedes", "sequence", "flow"}
_ARROWS = ("chevron", "homePlate", "rightArrow", "leftArrow", "downArrow", "upArrow")


def _metadata(block: dict) -> dict:
    value = block.get("metadata")
    return value if isinstance(value, dict) else {}


def _markers(block: dict) -> set[str]:
    values = _metadata(block).get("markers")
    return {v for v in values if isinstance(v, str)} if isinstance(values, list) else set()


def _large_table(block: dict) -> bool:
    metadata = _metadata(block)
    rows, columns = metadata.get("row_count"), metadata.get("column_count")
    return (type(rows) is int and type(columns) is int and min(rows, columns) >= 2
            and (rows >= 6 or columns >= 6 or rows * columns >= 20))


def _topology(edges: set[tuple[str, str]]) -> str | None:
    """Require a connected directed tree. A path alone does not imply hierarchy."""
    if len(edges) < 2:
        return None
    children = defaultdict(set)
    targets = set()
    for source, target in edges:
        if target in targets:
            return None
        targets.add(target)
        children[source].add(target)
    roots = children.keys() - targets
    if len(roots) != 1:
        return None
    pending = list(roots)
    seen = set()
    while pending:
        node = pending.pop()
        seen.add(node)
        pending.extend(children.get(node, ()))
    if not targets <= seen:
        return None
    return "hierarchy" if any(len(v) > 1 for v in children.values()) else "process_flow"


def _linked_pattern(blocks: list[dict], relations: list[dict]) -> str | None:
    ids = {b["id"] for b in blocks}
    parents = set()
    connectors = defaultdict(dict)
    for edge in relations:
        kind, source, target = edge["kind"], edge["source_id"], edge["target_id"]
        if source not in ids or target not in ids:
            continue
        if kind == "parent_of" and edge.get("provenance") != "inference":
            parents.add((source, target))
        if kind in ("connector_start", "connector_end"):
            if kind in connectors[source]:
                return None
            connectors[source][kind] = target
    # A shared backdrop or slide title is not a reporting relationship.
    if parents:
        return "hierarchy" if _topology(parents) else None
    if not connectors or any(len(pair) != 2 for pair in connectors.values()):
        return None
    links = {(p["connector_start"], p["connector_end"]) for p in connectors.values()}
    return _topology(links)


@dataclass(frozen=True)
class _Box:
    x: float
    y: float
    w: float
    h: float

    @classmethod
    def read(cls, block: dict) -> _Box | None:
        bounds = _metadata(block).get("bounds")
        if not isinstance(bounds, list) or len(bounds) != 4:
            return None
        if not all(type(v) in (float, int) and -2 <= v <= 2 for v in bounds):
            return None
        x, y, w, h = bounds
        if min(w, h) <= 0:
            return None
        return cls(x + w / 2, y + h / 2, w, h)

    def transpose(self) -> _Box:
        return _Box(self.y, self.x, self.h, self.w)


def _rows(boxes: list[_Box]) -> list[list[_Box]]:
    """Align centers relative to cell height, ignoring overlapping duplicates."""
    bands: list[list[_Box]] = []
    for box in sorted(boxes, key=lambda b: b.y):
        if not bands or box.y - bands[-1][0].y > .35 * min(box.h, bands[-1][0].h):
            bands.append([])
        bands[-1].append(box)
    result = []
    for band in bands:
        row = []
        for box in sorted(band, key=lambda b: b.x):
            if not row or box.x - row[-1].x >= .4 * (box.w + row[-1].w):
                row.append(box)
        if len(row) >= 2:
            result.append(row)
    return result


def _aligned(boxes: list[_Box], minimum: int) -> bool:
    return any(len(row) >= minimum for axis in (boxes, [b.transpose() for b in boxes])
               for row in _rows(axis))


def _common_columns(a: list[_Box], b: list[_Box]) -> int:
    left = right = matches = 0
    while left < len(a) and right < len(b):
        u, v = a[left], b[right]
        if abs(u.x - v.x) <= .12 * min(u.w, v.w) and min(u.w, v.w) >= .7 * max(u.w, v.w):
            matches += 1
            left += 1
            right += 1
        elif u.x < v.x:
            left += 1
        else:
            right += 1
    return matches


def _grid(rows: list[list[_Box]], *, tabular: bool) -> tuple[bool, bool]:
    """Distinguish a contiguous cell grid from spaced, repeating lanes."""
    repeated = False
    run = 0
    for a, b in zip(rows, rows[1:]):
        matches = _common_columns(a, b)
        height = median(c.h for c in a + b)
        gap = median(c.y for c in b) - median(c.y for c in a)
        if matches >= 2 and matches * 2 >= min(len(a), len(b)) and gap >= .65 * height:
            repeated = True
        if (matches >= (2 if tabular else 3) and matches * 2 >= max(len(a), len(b))
                and .7 * height <= gap <= 1.65 * height):
            run += 1
            if run >= (5 if matches == 2 else 3):
                return True, True
        else:
            run = 0
    return False, repeated


def _branching(rows: list[list[_Box]], boxes: list[_Box], lines: int) -> bool:
    # Flattened diagrams can have separate rail, stem and branch strokes with
    # no connector IDs. Require a centered parent above a uniform sibling row.
    if lines < 4:
        return False
    for row in rows:
        # A separate panel can have text on the same baseline as the children.
        siblings = []
        for box in row:
            if siblings and (abs(box.w - siblings[0].w) > .2 * siblings[0].w
                             or box.x - siblings[-1].x > 1.7 * box.w):
                siblings = []
            siblings.append(box)
            if not 3 <= len(siblings) < lines:
                continue
            center = (siblings[0].x + box.x) / 2
            if any(abs(p.x - center) < .2 * box.w and .6 * box.w <= p.w <= 1.6 * box.w
                   and box.h <= box.y - p.y <= 3 * box.h for p in boxes):
                return True
    return False


def select_pattern(main: list[dict], relations: list[dict]) -> str | None:
    """Return a specific layout only when the main evidence supports it."""
    blocks = [b for b in main if _metadata(b).get("layer") not in ("master", "layout", "notes")]
    text = [b for b in blocks if b["kind"] == "text"]
    timed = [b for b in text if "time" in _markers(b)]
    sequence = {(e["source_id"], e["target_id"]) for e in relations if e["kind"] in SEQUENCE_EDGES}
    if sequence:
        path = {(a["id"], b["id"]) for a, b in zip(main, main[1:])}
        if path != sequence or any(b["kind"] not in ("text", "shape") for b in main):
            return None
        if len(timed) >= 2:
            return "timeline"
        return "process_flow" if len(main) > 4 else "decision_steps"

    tables = [b for b in blocks if b["kind"] == "table"]
    if tables:
        if not any(b["kind"] == "chart" for b in blocks) and any(map(_large_table, tables)):
            return "complex_native_table"
        return None
    linked = _linked_pattern(blocks, relations)
    if linked:
        return linked

    cells = [box for b in text if (box := _Box.read(b))]
    rows = _rows(cells)
    lines = sum(_metadata(b).get("shape_preset") == "line" for b in blocks)
    if _branching(rows, cells, lines):
        return "hierarchy"
    measures = sum(bool(_markers(b) & {"number", "percent", "currency", "total"}) for b in text)
    dense, repeated = _grid(rows, tabular=measures >= 3)
    if dense:
        return "complex_text_table"

    # Dates down one column of a dense table are observations, not milestones.
    dates = [box for b in timed if (box := _Box.read(b))]
    if _aligned(dates, 3):
        return "timeline"
    steps = [box for b in blocks if ("step" in _markers(b)
             or _metadata(b).get("shape_preset") in _ARROWS) and (box := _Box.read(b))]
    if text and _aligned(steps, 3):
        return "process_flow"
    if not any(b["kind"] == "chart" for b in blocks):
        if repeated:
            return "comparison_lanes"
        panels = [box for b in blocks if _metadata(b).get("shape_preset") in ("roundRect", "rect")
                  and (box := _Box.read(b)) and box.w >= .1 and box.h >= .06]
        if len(cells) >= 4 and _grid(_rows(panels), tabular=False)[1]:
            return "comparison_lanes"
    return None
