"""Bind wrapped body text to the source that actually painted it.

The trace is local to one synchronous render. No marker is written to the SVG.
"""
from collections import Counter

from lxml import etree

from services.source_content.security import secure_xml
from services.source_content.source_text_shape import normalize_source_text

from .composite_objects import _plain


def _signature(node):
    if etree.QName(node).localname != "text" or len(node):
        return None
    return (node.get("x"), node.get("y"), node.get("font-size"),
            node.get("text-anchor"), node.text)


class BodyTextTrace:
    def __init__(self):
        self.draws = Counter()
        self.lines = {}

    def capture(self, source_id, parts):
        self.draws[source_id] += 1
        if len(parts) > 1:
            self.lines[source_id] = [
                _signature(secure_xml(part.encode(), part_name="body-text.svg")) for part in parts
            ]

    def match(self, items, body):
        """Locate complete draws only, never join adjacent labels by similarity."""
        fragments = {s for signatures in self.lines.values() for s in signatures if s}
        protected = set()
        positions = {}
        for i, node in enumerate(body):
            key = _signature(node)
            if key in fragments:
                protected.add(i)
                positions[key] = i if key not in positions else None
        counts = Counter(item["id"] for item in items)
        groups = {}
        for item in items:
            key = item["id"]
            signatures = self.lines.get(key)
            if (not signatures or item.get("kind") != "text" or counts[key] != 1
                    or self.draws[key] != 1 or any(not s or not s[-1] for s in signatures)):
                continue
            indices = [positions.get(s) for s in signatures]
            if None in indices or indices != list(range(indices[0], indices[0] + len(indices))):
                continue
            # Wrapping keeps the original whitespace except for explicit line breaks.
            # Preserve all characters including bullets, punctuation and split words.
            original = _plain(item["text"]).replace("\n", "")
            painted = "".join(s[-1] for s in signatures)
            if normalize_source_text(original) == normalize_source_text(painted):
                groups[key] = indices
        return groups, protected


def bind_lines(groups, visible, boxes):
    """Seal every line to one source. A partial or hidden run has no binding."""
    result = []
    for source_id, nodes in groups.items():
        if not all(i in visible for i in nodes):
            continue
        indices = [visible[i] for i in nodes]
        if any(boxes[i]["kind"] != "text" or "source_id" in boxes[i] for i in indices):
            continue
        for i in indices:
            boxes[i]["source_id"] = source_id
        result.append(indices)
    return result


def envelope(rects):
    x = min(r["x"] for r in rects)
    y = min(r["y"] for r in rects)
    return dict(x=x, y=y, w=max(r["x"] + r["w"] for r in rects) - x,
                h=max(r["y"] + r["h"] for r in rects) - y)


def _isolated(rect, other):
    return (rect["x"] + rect["w"] + 1 <= other["x"] or other["x"] + other["w"] + 1 <= rect["x"]
            or rect["y"] + rect["h"] + 1 <= other["y"] or other["y"] + other["h"] + 1 <= rect["y"])


def collect_paragraphs(boxes, groups, body, sources, independent):
    """Make one move target per isolated source, preserving its complete ink envelope."""
    if not groups or len(boxes) > 512:
        return groups
    targets, tails = {}, set()
    styles = ("font-size", "font-family", "font-weight", "fill", "text-anchor")
    for indices in groups:
        lines = [boxes[i] for i in indices]
        first = lines[0]
        source = sources.get(first["source_id"])
        if not source:
            continue
        start = first["node_index"]
        if any(b["node_index"] != start + i for i, b in enumerate(lines)):
            continue
        nodes = [body[b["node_index"]] for b in lines]
        if not all(independent(n, source) for n in nodes):
            continue
        if any(n.get(k) != nodes[0].get(k) for n in nodes[1:] for k in styles):
            continue
        if any(a["y"] + a["h"] >= b["y"] for a, b in zip(lines, lines[1:])):
            continue
        rect = envelope(lines)
        members = set(indices)
        # A plate, crossing connector or any other measured ink locks the entire group.
        if any(not _isolated(rect, b) for j, b in enumerate(boxes) if j not in members):
            continue
        targets[indices[0]] = {**first, **rect, "line_count": len(lines),
                               "movable": True, "px": float(nodes[0].get("font-size"))}
        tails.update(indices[1:])
    if not targets:
        return groups
    remap = {old: new for new, old in enumerate(i for i in range(len(boxes)) if i not in tails)}
    boxes[:] = [targets.get(i, boxes[i]) for i in remap]
    return [[remap[i] for i in group] for group in groups if group[0] not in targets]
