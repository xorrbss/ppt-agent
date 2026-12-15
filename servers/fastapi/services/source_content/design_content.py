"""Read-only semantic index over a frozen source unit, never a replacement for it.

Block IDs resolve against the input unit. No text, media, cell values, chart
data or layout coordinates are copied. Relations describe the source only.
In particular, connector endpoints identify attachments, not flow direction.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator
from typing import Any, NoReturn

from services.source_content.contracts import (
    SourceContentBlock,
    SourceContentUnit,
    SourceSlideSize,
)
from services.source_content.design_features import add_layout_features, semantic_features
from services.source_content.errors import MANIFEST_INVALID, SourceContentError

_Box = tuple[int, int, int, int]


def _invalid(reason: str) -> NoReturn:
    raise SourceContentError(MANIFEST_INVALID, detail={"reason": reason})


def _identity(value: object) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        _invalid("invalid_design_content_identity")
    return value


def _shape_id(value: object) -> str:
    return str(value) if type(value) is int else _identity(value)


def _layer(block: SourceContentBlock) -> str:
    # Notes are extracted independently and appended to the slide. Both
    # their shape identifiers and order numbers can start over.
    default = "notes" if block.kind == "source_note" else "slide"
    return _identity(block.payload.get("sourceLayer", default))


def _shape_path(block: SourceContentBlock) -> tuple[int, ...]:
    z_order = block.payload.get("sourceZOrder")
    if not isinstance(z_order, dict) or "shapePath" not in z_order:
        return ()
    path = z_order["shapePath"]
    if not isinstance(path, (list, tuple)) or not path or any(
        type(index) is not int or index < 0 for index in path
    ):
        _invalid("invalid_design_content_shape_path")
    return tuple(path)


def _metadata(block: SourceContentBlock) -> dict[str, Any]:
    payload = block.payload
    result: dict[str, Any] = {"layer": _layer(block)}
    result.update(semantic_features(block))
    if "shapeId" in payload:
        result["shape_id"] = _shape_id(payload["shapeId"])
    if block.kind in ("text", "source_note"):
        text = payload.get("text")
        if isinstance(text, str):
            result["character_count"] = len(text)
            result["line_count"] = max(1, len(text.splitlines()))
        paragraphs = payload.get("paragraphs")
        if isinstance(paragraphs, (list, tuple)):
            result["paragraph_count"] = len(paragraphs)
            # Keep changes of outline level within a block. Paragraphs are
            # not separate source blocks and must never become edge IDs.
            levels: list[list[int]] = []
            for index, paragraph in enumerate(paragraphs):
                level = paragraph.get("level") if isinstance(paragraph, dict) else None
                if type(level) is int and (not levels or levels[-1][1] != level):
                    levels.append([index, level])
            if levels:
                result["paragraph_levels"] = levels
    elif block.kind == "table":
        rows = payload.get("rows")
        if isinstance(rows, (list, tuple)):
            result["row_count"] = len(rows)
            result["column_count"] = max(
                (len(row) for row in rows if isinstance(row, (list, tuple))), default=0
            )
    elif block.kind == "chart":
        if isinstance(payload.get("chartType"), str):
            result["chart_type"] = payload["chartType"]
        if isinstance(payload.get("series"), (list, tuple)):
            result["series_count"] = len(payload["series"])
    elif block.kind == "image" and isinstance(payload.get("assetId"), str):
        result["asset_id"] = payload["assetId"]
    return result


def _bounds(block: SourceContentBlock) -> _Box | None:
    geometry = block.payload.get("geometry")
    if not isinstance(geometry, dict) or geometry.get("rotationDegrees"):
        return None
    x, y, width, height = (geometry.get(key) for key in ("x", "y", "cx", "cy"))
    if not all(type(v) is int for v in (x, y, width, height)) or width <= 0 or height <= 0:
        return None
    return x, y, x + width, y + height


def _area(box: _Box) -> int:
    return (box[2] - box[0]) * (box[3] - box[1])


def _contains(outer: _Box, inner: _Box) -> bool:
    return (
        outer != inner
        and outer[0] <= inner[0] and outer[1] <= inner[1]
        and outer[2] >= inner[2] and outer[3] >= inner[3]
    )


def _inferred_parents(
    blocks: list[SourceContentBlock],
) -> Iterator[tuple[str, str, str]]:
    """Use only a unique nested container or an unambiguous title role."""
    titles = [b for b in blocks if b.kind == "text" and b.semantic_role == "title"]
    containers: list[tuple[str, _Box]] = []
    for block in blocks:
        box = _bounds(block)
        if box and block.semantic_role != "connector":
            candidates = [(key, bounds) for key, bounds in containers if _contains(bounds, box)]
            # Overlapping or coincident backgrounds do not establish a parent.
            if candidates:
                key, smallest = min(candidates, key=lambda pair: _area(pair[1]))
                if all(other == key or _contains(bounds, smallest) for other, bounds in candidates):
                    yield key, block.source_block_id, "source_geometry_containment"
            visibility = block.payload.get("retentionEvidence")
            if (
                block.kind == "shape"
                and block.payload.get("preset") in ("rect", "roundRect")
                and not (isinstance(visibility, dict) and visibility.get("visibility") == "no_paint")
            ):
                containers.append((block.source_block_id, box))
        if len(titles) == 1 and block.kind == "text" and block.semantic_role in ("subtitle", "body"):
            yield titles[0].source_block_id, block.source_block_id, "title_role"


def project_content(
    unit: SourceContentUnit, *, slide_size: SourceSlideSize | None = None
) -> dict[str, Any]:
    """Return a JSON-safe design-content/v1 index with block-only endpoints.

    A same_group edge joins the first member to each sibling at a given
    group depth. This avoids synthetic group IDs and quadratic cliques.
    A parent_of edge is a hypothesis, never a required layout constraint.
    """
    unit_id = _identity(unit.source_unit_id)
    ordered = sorted(unit.blocks, key=lambda b: (_layer(b) == "notes", b.order))
    blocks: list[dict[str, Any]] = []
    relations: list[dict[str, Any]] = []
    seen: set[str] = set()
    shapes: dict[tuple[str, str], str] = {}
    paths: set[tuple[str, tuple[int, ...]]] = set()
    groups: dict[tuple[str, tuple[int, ...]], str] = {}
    layers: dict[str, list[SourceContentBlock]] = defaultdict(list)

    for block in ordered:
        key = _identity(block.source_block_id)
        if key in seen:
            _invalid("duplicate_design_content_block_id")
        seen.add(key)
        geometry = block.payload.get("geometry")
        if isinstance(geometry, dict) and geometry.get("sourceBlockId", key) != key:
            _invalid("mismatched_design_content_geometry_owner")
        metadata = _metadata(block)
        layer = metadata["layer"]
        layers[layer].append(block)
        if "shape_id" in metadata:
            shape = (layer, metadata["shape_id"])
            if shape in shapes:
                _invalid("ambiguous_design_content_shape_id")
            shapes[shape] = key
        path = _shape_path(block)
        if path:
            if (layer, path) in paths or (layer, path) in groups:
                _invalid("ambiguous_design_content_shape_path")
            paths.add((layer, path))
            metadata["shape_path"] = list(path)
            for depth in range(1, len(path)):
                group = (layer, path[:depth])
                if group in paths:
                    _invalid("ambiguous_design_content_shape_path")
                first = groups.setdefault(group, key)
                if first != key:
                    relations.append({
                        "kind": "same_group", "source_id": first, "target_id": key,
                        "provenance": "evidence", "basis": "sourceZOrder.shapePath", "depth": depth,
                    })
        blocks.append({
            "id": key, "kind": block.kind, "role": block.semantic_role,
            "order": block.order, "content_digest": block.content_digest, "metadata": metadata,
        })

    # Resolve only after indexing every shape, including forward references.
    for layer, members in layers.items():
        for block in members:
            for field, kind in (("stCxn", "connector_start"), ("endCxn", "connector_end")):
                if field not in block.payload:
                    continue
                attachment = block.payload[field]
                if not isinstance(attachment, dict) or "id" not in attachment:
                    _invalid("invalid_design_content_attachment")
                target = shapes.get((layer, _shape_id(attachment["id"])))
                if target is None or target == block.source_block_id:
                    _invalid("unresolved_design_content_attachment")
                relations.append({
                    "kind": kind, "source_id": block.source_block_id, "target_id": target,
                    "provenance": "evidence", "basis": field,
                })
        for parent, child, basis in _inferred_parents(members):
            relations.append({
                "kind": "parent_of", "source_id": parent, "target_id": child,
                "provenance": "inference", "basis": basis,
            })

    anchors = {
        block.source_block_id: box
        for block in layers.get("slide", ())
        if block.kind != "source_note" and (box := _bounds(block)) is not None
    }
    structure = add_layout_features(blocks, anchors, slide_size, ordered)
    return {
        "schema": "design-content/v1",
        "unit_id": unit_id,
        "blocks": blocks,
        "relations": relations,
        "structure": structure,
    }
