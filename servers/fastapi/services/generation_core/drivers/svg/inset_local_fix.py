"""Provider-free correction of text set a few pixels inside its box's minimum inset.

``text_layout_integrity`` fails a page whose text glyphs come closer than
``MIN_CONTAINER_INSET_PX`` (6px) to the edge of the painted box they sit in
(``text_container_inset_tight``). Measured on the 2026-11-07..21 checkpoints, that
one kind bought 110 provider repairs (7,737 s, about 70 s each, 36 still failing
afterwards), and on 2026-11-21 it failed 60 of 108 template pages. The text was
short of the minimum by a median 1px (p90 3px, max 6px), 939 of 945 times on the
top or bottom edge, and 146 of 188 failing attempts had no other failure. No local
path answered it: the readability repair accepts three other kinds only, and both
it and the clip repair skip every page with native objects.

:func:`text_inset_repair` proposes one deterministic candidate from the check's
own measurement. Every text that starts in a failing box is one block. On each
axis the block is moved away from a tight edge by the missing pixels when the
opposite edge keeps its own minimum after the move; otherwise (or when both edges
are tight) the box is enlarged outward by the missing pixels at each tight edge.
Nothing is shrunk, rewrapped or deleted. A text or box inside a declared native
table or chart is never edited, and a candidate that would newly touch any other
measured text or painted element is refused, so those pages keep the provider
repair. The caller (``render._local_text_inset_repair``) renders and measures the
candidate with the established renderer and keeps it only when every check
passes; otherwise the page continues exactly as it would have without it.

A deck freezes this step at admission (``SNAPSHOT_KEY``, knob
``SVG_INSET_LOCAL_FIX``); a deck admitted without the pin never runs it.
"""
from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping
from xml.etree import ElementTree as ET

from services.generation_core.drivers.svg.local_page_repair import (
    compose_affine, translate_scale_affine,
)
from services.generation_core.drivers.svg.text_layout_integrity import (
    CONTAINER_INSET_KIND, MIN_CONTAINER_INSET_PX, V1_MEMBERSHIP, NativeMembership, _container, _measured_items,
)
from services.svg_text_overlap import comparison_fragments

SNAPSHOT_KEY = "inset_local_fix"
REVISION = "svg-inset-local-fix/v1"
#: The attempt key recording this step's receipt; one try per author attempt.
ATTEMPT_KEY = "local_inset_repair"

#: Failure kinds a page may still carry for this step to run: the tight inset
#: itself and the kinds the existing local path answers in the remeasurement
#: (``local_page_repair.text_clip_repair`` and
#: ``document_canvas_generation.minimal_svg_readability_repair``). Any other kind
#: needs recomposition, so the page goes to the provider repair unchanged.
LOCALLY_REPAIRABLE_KINDS = frozenset({
    CONTAINER_INSET_KIND, "text_clipped", "small_body_text", "physical_font_too_small", "text_off_canvas",
})

#: Two boxes touch when they share more than this on both axes (the overlap
#: threshold of ``svg_text_overlap`` and the existing local repairs).
OVERLAP_PX = 0.5

_AXES = (("top", "bottom"), ("left", "right"))
_SHAPE_TAGS = frozenset({"rect", "circle", "ellipse", "line", "polyline", "polygon", "path", "image", "use"})
_SYSTEM_PREFIX = "svg-system-"
_TEMPLATE_BODY_ID = "svg-system-template-body"
_NATIVE_PREFIXES = ("native-table", "native-chart")
_NUMBER = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")


def inset_fix_policy(snapshot: object) -> bool:
    """Whether a deck was admitted with this step (frozen at admission)."""
    return isinstance(snapshot, Mapping) and snapshot.get(SNAPSHOT_KEY) == REVISION


def native_group_ids(payload: Mapping) -> frozenset[str]:
    """Ids of the page's declared native tables and charts (``nativeDeclarations``)."""
    from services.generation_core.drivers.svg.native_declarations import PAYLOAD_KEY

    record = payload.get(PAYLOAD_KEY) if isinstance(payload, Mapping) else None
    objects = record.get("objects") if isinstance(record, Mapping) else None
    return frozenset(str(item["id"]) for item in objects or ()
                     if isinstance(item, Mapping) and isinstance(item.get("id"), str) and item["id"])


def _tag(node) -> str:
    return node.tag.rsplit("}", 1)[-1]


def _format(value: float) -> str:
    return f"{value:.6f}".rstrip("0").rstrip(".")


def _need(inset: float | None) -> int:
    """Whole pixels missing from ``inset``: whole-pixel moves keep the glyphs' pixel phase."""
    if inset is None or inset >= MIN_CONTAINER_INSET_PX:
        return 0
    return max(1, math.ceil(round(MIN_CONTAINER_INSET_PX - inset, 3)))


def _overlaps(a, b) -> bool:
    return (min(a[2], b[2]) - max(a[0], b[0]) > OVERLAP_PX
            and min(a[3], b[3]) - max(a[1], b[1]) > OVERLAP_PX)


def _contains(outer, inner) -> bool:
    return outer[0] <= inner[0] and outer[1] <= inner[1] and outer[2] >= inner[2] and outer[3] >= inner[3]


def _shift(box, dx: float, dy: float):
    return box[0] + dx, box[1] + dy, box[2] + dx, box[3] + dy


def _union(boxes):
    return (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))


def _rect(value) -> tuple[float, float, float, float] | None:
    if not isinstance(value, Mapping):
        return None
    try:
        x, y = float(value.get("x", value.get("left"))), float(value.get("y", value.get("top")))
        width, height = float(value["width"]), float(value["height"])
    except (TypeError, KeyError, ValueError):
        return None
    if not all(math.isfinite(item) for item in (x, y, width, height)) or width < 0 or height < 0:
        return None
    # A hairline (a rule or connector) still occupies one pixel for contact.
    grow_x, grow_y = max(0.0, 1.0 - width) / 2, max(0.0, 1.0 - height) / 2
    return x - grow_x, y - grow_y, x + width + grow_x, y + height + grow_y


def _single(node, name: str) -> float | None:
    values = _NUMBER.findall(node.get(name, "0"))
    if len(values) != 1 or not _NUMBER.fullmatch(node.get(name, "0").strip()):
        return None
    value = float(values[0])
    return value if math.isfinite(value) else None


class _Refused(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _chain_affine(node, parents, native_ids: frozenset[str]):
    """The node's page affine ``(sx, sy, tx, ty)``; refuses furniture, native members and rotations."""
    chain, ancestor = [], node
    while ancestor is not None:
        identifier = ancestor.get("id") or ""
        if identifier.startswith(_SYSTEM_PREFIX) and identifier != _TEMPLATE_BODY_ID:
            raise _Refused("server_furniture_protected")
        if identifier in native_ids or identifier.startswith(_NATIVE_PREFIXES):
            raise _Refused("native_object_member")
        chain.append(ancestor)
        ancestor = parents.get(ancestor)
    affine = (1.0, 1.0, 0.0, 0.0)
    for element in reversed(chain):
        item = translate_scale_affine(element.get("transform"))
        if item is None:
            raise _Refused("transformed_element_unsupported")
        affine = compose_affine(affine, item)
    return affine


def _plan_axis(lo: str, hi: str, insets: Mapping[str, float | None]):
    """``(move, grow)`` for one axis: a signed page move of the block and the outward growth per edge."""
    need_lo, need_hi = _need(insets.get(lo)), _need(insets.get(hi))
    if need_lo and need_hi:
        return 0, {lo: need_lo, hi: need_hi}
    if need_lo:
        if insets[hi] - need_lo >= MIN_CONTAINER_INSET_PX:
            return need_lo, {}
        return 0, {lo: need_lo}
    if need_hi:
        if insets[lo] - need_hi >= MIN_CONTAINER_INSET_PX:
            return -need_hi, {}
        return 0, {hi: need_hi}
    return 0, {}


def text_inset_repair(svg: str, quality: Mapping, *, width: float, height: float,
                      metrics: Mapping | None = None, native_ids: Iterable[str] = (),
                      membership: NativeMembership = V1_MEMBERSHIP) -> dict:
    """One deterministic candidate for every tight-inset box on the page, or why there is none.

    ``quality`` is the page's measurement of ``svg`` (``metrics`` its browser
    metrics, ``quality["browser_metrics"]`` when omitted) and ``native_ids`` the
    ids of its declared native groups. The candidate is returned under ``svg``;
    the caller must render and measure it.
    """
    from services.svg_contract import source_digest

    refused = {"status": "not_repairable", "provider_calls": 0}
    failures = [item for item in quality.get("failures") or [] if isinstance(item, Mapping)]
    tight = [item for item in failures if item.get("kind") == CONTAINER_INSET_KIND]
    if not tight:
        return {**refused, "reason": "no_inset_failure"}
    if any(item.get("kind") not in LOCALLY_REPAIRABLE_KINDS for item in failures):
        return {**refused, "reason": "other_failures_require_recomposition"}
    metrics = metrics if metrics is not None else quality.get("browser_metrics")
    if (quality.get("source_digest") != source_digest(svg) or quality.get("measurement_complete") is not True
            or not isinstance(metrics, Mapping)):
        return {**refused, "reason": "measurement_binding_unavailable"}
    try:
        return _repair(svg, failures=tight, metrics=metrics, width=width, height=height,
                       native_ids=frozenset(native_ids), membership=membership)
    except _Refused as refusal:
        return {**refused, "reason": refusal.reason}
    except ET.ParseError:
        return {**refused, "reason": "measurement_binding_unavailable"}


def _repair(svg, *, failures, metrics, width, height, native_ids, membership):
    from services.svg_contract import source_digest

    texts, containers = _measured_items(svg, metrics, membership)
    by_container = {container["qid"]: container for container in containers}
    blocks: dict[str, list[dict]] = {}
    for text in texts:
        if text["native_table"]:
            continue
        container = _container(text, containers, width * height)
        if container is not None:
            blocks.setdefault(container["qid"], []).append(text)
    failing = list(dict.fromkeys(item.get("container_qid") for item in failures))
    if any(qid not in by_container or qid not in blocks for qid in failing):
        raise _Refused("container_geometry_unavailable")

    root = ET.fromstring(svg)
    nodes = list(root.iter())
    parents = {child: parent for parent in nodes for child in parent}
    qid_of = {node: f"svg-{index}" for index, node in enumerate(nodes)}

    def text_root(order):
        node = nodes[order]
        while _tag(node) == "tspan" and node in parents:
            node = parents[node]
        if _tag(node) != "text":
            raise _Refused("tight_element_not_text")
        return node

    moves: dict[ET.Element, tuple[float, float]] = {}   # text root -> page (dx, dy)
    grows: dict[str, dict[str, int]] = {}             # container qid -> outward px per side
    changes = []
    for container_qid in failing:
        x0, y0, x1, y1 = by_container[container_qid]["box"]
        block = blocks[container_qid]
        insets = {"left": min(text["ink"][0] - x0 for text in block),
                  "right": min(x1 - text["ink"][2] for text in block)}
        vertical = [text for text in block if text["vertical_ink"]]
        insets["top"] = min((text["ink"][1] - y0 for text in vertical), default=None)
        insets["bottom"] = min((y1 - text["ink"][3] for text in vertical), default=None)
        (move_y, grow_y), (move_x, grow_x) = (_plan_axis(*axis, insets) for axis in _AXES)
        if move_x or move_y:
            for text in block:
                node = text_root(text["order"])
                if moves.setdefault(node, (move_x, move_y)) != (move_x, move_y):
                    raise _Refused("text_shared_by_two_boxes")
        grow = {**grow_y, **grow_x}
        if grow:
            grows[container_qid] = grow
        changes.append({"container_qid": container_qid,
                        "text_qids": sorted({text["qid"] for text in block}, key=lambda q: int(q[4:])),
                        "insets_px_before": {side: (None if value is None else round(value, 2))
                                             for side, value in insets.items()},
                        "translate_x": move_x, "translate_y": move_y, "enlarge_px": grow})
    if not moves and not grows:
        raise _Refused("no_correction_needed")

    # Every edited node must be the author's own, outside any native group, and
    # positioned by plain coordinates under translate/scale ancestors only.
    text_plans = {}
    for node, (dx, dy) in moves.items():
        sx, sy, _tx, _ty = _chain_affine(node, parents, native_ids)
        subtree = list(node.iter())
        if any(_tag(child) == "tspan" and child.get("transform") for child in subtree):
            raise _Refused("transformed_element_unsupported")
        positions = {}
        for child in subtree:
            for name, delta in (("x", dx), ("y", dy)):
                if delta and (child is node or child.get(name) is not None):
                    value = _single(child, name)
                    if value is None:
                        raise _Refused("glyph_positioned_text_unsupported")
                    positions[(child, name)] = value + delta / (sx if name == "x" else sy)
        text_plans[node] = positions
    rect_plans = {}
    for container_qid, grow in grows.items():
        node = nodes[int(container_qid[4:])]
        sx, sy, _tx, _ty = _chain_affine(node, parents, native_ids)
        values = {}
        for name in ("x", "y", "width", "height"):
            value = _single(node, name)
            if value is None or (name in ("width", "height") and node.get(name) is None):
                raise _Refused("container_geometry_unavailable")
            values[name] = value
        if "left" in grow:
            values["x"] -= grow["left"] / sx
        if "top" in grow:
            values["y"] -= grow["top"] / sy
        values["width"] += (grow.get("left", 0) + grow.get("right", 0)) / sx
        values["height"] += (grow.get("top", 0) + grow.get("bottom", 0)) / sy
        rect_plans[node] = values

    _check_clearance(metrics, moves=moves, grows=grows, by_container=by_container, blocks=blocks,
                     nodes=nodes, qid_of=qid_of, width=width, height=height)

    for positions in text_plans.values():
        for (child, name), value in positions.items():
            child.set(name, _format(value))
    for node, values in rect_plans.items():
        for name, value in values.items():
            if node.get(name) is not None or value:
                node.set(name, _format(value))
    candidate = ET.tostring(root, encoding="unicode")
    return {"status": "candidate_requires_remeasurement", "svg": candidate, "changes": changes,
            "minimum_inset_px": MIN_CONTAINER_INSET_PX, "source_digest_before": source_digest(svg),
            "source_digest_after": source_digest(candidate), "provider_calls": 0}


def _check_clearance(metrics, *, moves, grows, by_container, blocks, nodes, qid_of, width, height):
    """Refuse a plan whose moved text or enlarged box newly touches anything else on the page."""
    moved_qids = {}
    for node, delta in moves.items():
        for child in node.iter():
            moved_qids[qid_of[child]] = delta
    planned_boxes = {}
    for container_qid, grow in grows.items():
        x0, y0, x1, y1 = by_container[container_qid]["box"]
        box = (x0 - grow.get("left", 0), y0 - grow.get("top", 0), x1 + grow.get("right", 0), y1 + grow.get("bottom", 0))
        if box[0] < 0 or box[1] < 0 or box[2] > width or box[3] > height:
            raise _Refused("available_region_insufficient")
        planned_boxes[container_qid] = box
    edited = set(moved_qids) | set(planned_boxes)

    text_items, shapes = [], []
    for item in metrics.get("elements") or []:
        qid = item.get("qid") if isinstance(item, Mapping) else None
        if not isinstance(qid, str) or not qid.startswith("svg-") or not qid[4:].isdigit():
            continue
        if item.get("css_visible") is False or item.get("effective_opacity", 1) in (0, 0.0):
            continue
        if item.get("has_owned_text"):
            boxes = [_rect(rect) for rect, _basis in comparison_fragments(item)]
            boxes = [box for box in boxes if box is not None]
            if boxes:
                text_items.append((qid, boxes))
        elif item.get("tag") in _SHAPE_TAGS:
            box = _rect(item.get("bbox"))
            if box is not None:
                shapes.append((qid, box))

    def after(qid, box):
        if qid in moved_qids:
            dx, dy = moved_qids[qid]
            return _shift(box, dx, dy)
        return planned_boxes.get(qid, box)

    # A moved text against every other text and painted element.
    for qid, boxes in text_items:
        if qid not in moved_qids:
            continue
        moved = [after(qid, box) for box in boxes]
        union = _union(moved)
        for other, other_boxes in text_items:
            if other in moved_qids:
                continue
            for box in moved:
                for other_box in other_boxes:
                    if _overlaps(box, other_box) and not any(_overlaps(b, other_box) for b in boxes):
                        raise _Refused("available_region_insufficient")
        for other, shape in shapes:
            if other in edited:
                if other in planned_boxes:
                    shape_after = planned_boxes[other]
                    if not _contains(shape_after, union) and _overlaps(union, shape_after):
                        raise _Refused("available_region_insufficient")
                continue
            if _contains(shape, union):
                continue  # a box or background the text sits in
            if any(_overlaps(box, shape) for box in moved) and not any(_overlaps(box, shape) for box in boxes):
                raise _Refused("available_region_insufficient")
    # An enlarged box against everything that is not its own text or decoration.
    for container_qid, grown in planned_boxes.items():
        before = by_container[container_qid]["box"]
        own = {text["qid"] for text in blocks[container_qid]}
        for qid, boxes in text_items:
            if qid in own:
                continue
            for box in boxes:
                if _overlaps(grown, after(qid, box)) and not _overlaps(before, box):
                    raise _Refused("available_region_insufficient")
        for qid, shape in shapes:
            if qid == container_qid:
                continue
            shape_after = after(qid, shape)
            if _contains(shape_after, grown) or _contains(before, shape):
                continue  # a panel it sits on, or its own decoration
            if _overlaps(grown, shape_after) and not _overlaps(before, shape):
                raise _Refused("available_region_insufficient")


def follow_geometry_edit(payload: dict, before_svg: str, after_svg: str) -> bool | None:
    """Carry the page's native declarations over an edit that left every declared group as it was.

    Returns ``None`` when there is no current record to carry (nothing to keep),
    ``True`` when the record now binds ``after_svg``, and ``False`` when a declared
    group changed or cannot be found (the edit would drop the page's native objects).
    """
    from services.generation_core.drivers.svg.native_declarations import (
        PAYLOAD_KEY, bound_declarations, native_binding_digest,
    )

    record, current = bound_declarations(payload, before_svg)
    if record is None or not current:
        return None
    try:
        before, after = ET.fromstring(before_svg), ET.fromstring(after_svg)
    except ET.ParseError:
        return False
    before_ids = {node.get("id"): node for node in before.iter() if node.get("id")}
    after_ids = {node.get("id"): node for node in after.iter() if node.get("id")}
    for identifier in native_group_ids(payload):
        old, new = before_ids.get(identifier), after_ids.get(identifier)
        if old is None or new is None or ET.tostring(old) != ET.tostring(new):
            return False
    digest = native_binding_digest(after_svg)
    if digest is None:
        return False
    payload[PAYLOAD_KEY] = {**record, "svgDigest": digest}
    return True


__all__ = [
    "ATTEMPT_KEY", "LOCALLY_REPAIRABLE_KINDS", "REVISION", "SNAPSHOT_KEY", "follow_geometry_edit",
    "inset_fix_policy", "native_group_ids", "text_inset_repair",
]
