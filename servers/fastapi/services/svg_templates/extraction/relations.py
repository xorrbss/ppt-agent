"""Infer editable layout suggestions from selected page descriptors only."""

from __future__ import annotations

from collections import Counter, defaultdict
from hashlib import sha256
from itertools import product
from json import dumps
from math import floor, hypot


_MAX_GROUPS = 64
_MAX_RELATIONS = 128
_MAX_MEMBERS = 48
_MAX_PAIRWISE = 512

# Default content policy, size policy and proposed action on a content change.
_POLICIES = {
    "text": ("replaceable", "fit_text", "reflow_text"),
    "image": ("replaceable", "preserve_aspect", "replace_image"),
    "table": ("replaceable", "fit_cells", "update_cells"),
    "chart": ("replaceable", "preserve_aspect", "update_series"),
    "shape": ("review", "prefer_original", "adapt_shape"),
    "line": ("structural", "follow_endpoints", "reconnect"),
    "group": ("structural", "follow_members", "adapt_members"),
    "other": ("review", "prefer_original", "review"),
}


def _id(prefix: str, page: int, *parts) -> str:
    key = dumps([page, *parts], separators=(",", ":")).encode()
    return f"{prefix}-{sha256(key).hexdigest()[:16]}"


def _has_text(obj: dict) -> bool:
    return obj["kind"] == "text" or (
        obj["kind"] == "shape" and (bool(obj.get("text_hash")) or obj.get("chars", 0) > 0)
    )


def _repetition(pages: list[dict]) -> dict:
    """Compare normalized anchors, never counting siblings as other slides."""
    cells = defaultdict(list)
    if len(pages) < 2:
        return {}
    for page in pages:
        for obj in page["objects"]:
            x, y, *_ = obj["box"]
            text = _has_text(obj)
            kind = "text" if text else obj["kind"]
            digest = obj.get("text_hash" if text else "asset_hash", "")
            # Overlap neighboring bins to tolerate small shifts at a bin edge.
            col = floor(400 * x / page["width"])
            row = floor(400 * y / page["height"])
            for i, j in product((col, col + 1), (row, row + 1)):
                cells[kind, i, j].append((page["source_page"], obj["id"], digest))

    evidence = defaultdict(set)
    for (kind, _, _), entries in cells.items():
        if len(entries) < 2:
            continue
        counts = Counter(p for p, _, _ in entries)
        if len(counts) < 2:
            continue
        # Coincident objects have no unambiguous cross-page counterpart.
        matches = [(p, oid, d) for p, oid, d in entries if counts[p] == 1]
        if len(matches) < 2:
            continue
        hashes = Counter(d for _, _, d in matches if d)
        for p, oid, digest in matches:
            facts = evidence[p, oid]
            facts.add("repeated_position")
            if digest and kind in ("text", "image"):
                if len(hashes) > 1:
                    facts.add(f"different_{kind}")
                if hashes[digest] > 1:
                    facts.add(f"same_{kind}")
    return evidence


def _slot(page: int, obj: dict, facts: set[str], grouped: bool) -> dict:
    kind = obj["kind"]
    policy = "text" if _has_text(obj) else kind
    content, size, action = _POLICIES[policy]
    confidence = 0.75 if content != "review" else 0.4
    evidence = [f"kind:{kind}", f"layer:{obj['layer']}", *sorted(facts)]
    if grouped:
        evidence.append("group_member")
    if policy == "table" and obj.get("merged"):
        evidence.append("merged_cells")
        action = "update_cells_preserve_merges"
    if "different_text" in facts or "different_image" in facts:
        content, confidence = "replaceable", 0.97
    elif "same_text" in facts or "same_image" in facts:
        content, confidence = "fixed_candidate", 0.7
    elif policy == "image" and obj["layer"] in ("brand", "background", "decoration"):
        content, confidence = "review", 0.55

    position = "relative" if grouped else "flexible"
    if "repeated_position" in facts or obj["layer"] == "background":
        position = "prefer_original"
    return {
        "id": _id("slot", page, obj["id"]),
        "object_id": obj["id"],
        "kind": kind,
        "origin": "inferred",
        "confidence": confidence,
        "evidence": evidence,
        "constraints": {
            "content": content,
            "position": position,
            "size": size,
            "style": "inherit" if kind == "group" else "prefer_original",
        },
        "action": action,
    }


def _contains(outer: list, inner: list, tol: float) -> bool:
    x, y, w, h = outer
    a, b, u, v = inner
    return (
        w * h > 1.05 * u * v
        and x <= a + tol
        and y <= b + tol
        and x + w + tol >= a + u
        and y + h + tol >= b + v
    )


def _label_distance(icon: dict, label: dict, unit: float) -> float:
    """Prefer a close edge and aligned centers in either reading direction."""
    x, y, w, h = icon["box"]
    a, b, u, v = label["box"]
    dx, dy = abs(x + w / 2 - a - u / 2), abs(y + h / 2 - b - v / 2)
    best = float("inf")
    for gap, offset in ((dx - (w + u) / 2, dy), (dy - (h + v) / 2, dx)):
        if -0.002 * unit <= gap <= 0.04 * unit and offset <= 0.02 * unit:
            best = min(best, abs(gap) + offset)
    return best


def _endpoint(x: float, y: float, targets: list[dict], tol: float) -> str | None:
    """Resolve only an unambiguous nearest boundary, including from inside."""
    best, target = tol, None
    for obj in targets:
        a, b, w, h = obj["box"]
        dx, dy = max(a - x, x - a - w), max(b - y, y - b - h)
        distance = -max(dx, dy) if max(dx, dy) < 0 else hypot(max(dx, 0), max(dy, 0))
        if distance < best:
            best, target = distance, obj["id"]
        elif distance == best:
            target = None
    return target


def _connections(line: dict, targets: list[dict], unit: float) -> list[str]:
    x, y, w, h = line["box"]
    if hypot(w, h) < 0.02 * unit:
        return []
    # A bounding box alone doesn't encode which diagonal a line follows.
    pairs = set()
    for start, end in ((y, y + h), (y + h, y)):
        a = _endpoint(x, start, targets, 0.012 * unit)
        b = _endpoint(x + w, end, targets, 0.012 * unit)
        if a and b and a != b:
            pairs.add(tuple(sorted((a, b))))
    if len(pairs) != 1:
        return []
    a, b = pairs.pop()
    return [a, line["id"], b]


def _aligned_batches(objects: list[dict], axis: int, fraction: float, tol: float):
    def anchor(obj):
        box = obj["box"]
        return box[axis] + fraction * box[axis + 2]

    batch = []
    for obj in sorted(objects, key=anchor):
        if batch and anchor(obj) - anchor(batch[0]) > tol:
            yield batch
            batch = []
        batch.append(obj)
    if batch:
        yield batch


class _Layout:
    def __init__(self, page: dict):
        self.page = page["source_page"]
        self.unit = min(page["width"], page["height"])
        self.groups = []
        self.relations = []
        self.grouped = set()
        self._seen = set()

    def add(
        self, kind: str, ids: list[str], evidence: str, confidence: float,
        *, group: str = "", **properties,
    ) -> None:
        if len(self.relations) >= _MAX_RELATIONS or not 2 <= len(ids) <= _MAX_MEMBERS:
            return
        key = (kind, *ids)
        if key in self._seen:
            return
        self._seen.add(key)
        origin = "observed" if kind in ("parent", "layer") else "inferred"
        record = {
            "object_ids": ids, "origin": origin, "confidence": confidence,
            "evidence": [evidence],
        }
        self.relations.append(
            {"id": _id("rel", self.page, *key), "kind": kind, **record, **properties}
        )
        if group and len(self.groups) < _MAX_GROUPS:
            self.grouped.update(ids)
            self.groups.append(
                {"id": _id("group", self.page, group, *ids), "kind": group, **record}
            )

    def geometry(self, siblings: list[dict]) -> None:
        targets = [o for o in siblings if o["kind"] != "line" and min(o["box"][2:]) > 0]
        if len(siblings) > _MAX_PAIRWISE:
            self.align(targets)
            return

        # Choose only the smallest enclosing shape behind each child.
        containers = []
        scopes = defaultdict(list)
        for obj in targets:
            box = obj["box"]
            parents = [
                (p["box"][2] * p["box"][3], p["id"]) for p in containers
                if _contains(p["box"], box, 0.003 * self.unit)
            ]
            scopes[min(parents)[1] if parents else None].append(obj)
            if obj["kind"] in ("shape", "group") and not _has_text(obj):
                containers.append(obj)

        for parent, children in scopes.items():
            if parent is not None:
                self.add(
                    "containment", [parent, *(o["id"] for o in children)],
                    "inside_backing_shape", 0.85, group="container",
                )
            self.icons(children)
        for line in siblings:
            if line["kind"] == "line":
                self.add(
                    "connector", _connections(line, targets, self.unit),
                    "endpoints_near_edges", 0.8,
                )
        for children in scopes.values():
            self.align(children)

    def icons(self, objects: list[dict]) -> None:
        labels = [o for o in objects if _has_text(o)]
        pairs = []
        for icon in objects:
            if icon["kind"] not in ("shape", "image", "group") or _has_text(icon):
                continue
            w, h = icon["box"][2:]
            if max(w, h) > 0.16 * self.unit or not 0.45 <= w / h <= 2.2:
                continue
            for label in labels:
                distance = _label_distance(icon, label, self.unit)
                if distance < float("inf"):
                    pairs.append((distance, icon["id"], label["id"]))
        used = set()
        for _, icon, label in sorted(pairs):
            if icon not in used and label not in used:
                self.add("icon_label", [icon, label], "near_aligned_text", 0.8, group="icon_label")
                used.update((icon, label))

    def align(self, objects: list[dict]) -> None:
        tol = 0.005 * self.unit
        for axis, direction in enumerate(("row", "column")):
            cross = 1 - axis
            for edge, fraction in (("center", 0.5), ("start", 0), ("end", 1)):
                for batch in _aligned_batches(objects, cross, fraction, tol):
                    run = []
                    for obj in sorted(batch, key=lambda o: o["box"][axis]):
                        if run:
                            prev = run[-1]["box"]
                            if obj["box"][axis] < prev[axis] + prev[axis + 2] - tol:
                                self.aligned_run(run, axis, direction, edge, tol)
                                run = []
                        run.append(obj)
                    self.aligned_run(run, axis, direction, edge, tol)

    def aligned_run(
        self, run: list[dict], axis: int, direction: str, edge: str, tol: float,
    ) -> None:
        if len(run) < 2:
            return
        ids = [o["id"] for o in run]
        self.add(
            "alignment", ids, "shared_axis", 0.8,
            group=direction if len(ids) >= 3 else "", direction=direction, edge=edge,
        )
        gaps = []
        for left, right in zip(run, run[1:]):
            box = left["box"]
            gaps.append(right["box"][axis] - box[axis] - box[axis + 2])
        start = 0
        for end in range(1, len(gaps) + 1):
            if end < len(gaps) and abs(gaps[end] - gaps[start]) <= tol:
                continue
            if end - start >= 2 and min(gaps[start:end]) >= 0:
                gap = sum(gaps[start:end]) / (end - start)
                self.add(
                    "equal_gap", ids[start:end + 1], "repeated_spacing", 0.9,
                    direction=direction, gap=round(gap, 3),
                )
            start = end


def infer_relations(pages: list[dict]) -> dict[int, dict]:
    """Return page-local references and recommendations, never editing locks."""
    if any(page["width"] <= 0 or page["height"] <= 0 for page in pages):
        raise ValueError("invalid_frame_dimensions")
    repeated = _repetition(pages)
    result = {}
    for page in pages:
        layout = _Layout(page)
        objects = page["objects"]
        ids = {o["id"] for o in objects}
        siblings, layers = defaultdict(list), defaultdict(list)
        for obj in objects:
            parent = obj.get("parent_id") or None
            siblings[parent if parent != obj["id"] else None].append(obj)
            layers[obj["layer"]].append(obj["id"])
        for parent, children in siblings.items():
            if parent:
                members = [parent] if parent in ids else []
                members.extend(o["id"] for o in children)
                layout.add("parent", members, "source_parent", 1.0, group="source_group")
        for layer, members in layers.items():
            layout.add("layer", members, "source_z_order", 1.0, layer=layer)
        for children in siblings.values():
            layout.geometry([o for o in children if o["layer"] != "background"])
        slots = [
            _slot(
                layout.page, o, repeated.get((layout.page, o["id"]), set()),
                o["id"] in layout.grouped,
            )
            for o in objects
        ]
        result[layout.page] = {
            "groups": layout.groups, "slots": slots, "relations": layout.relations,
        }
    return result
