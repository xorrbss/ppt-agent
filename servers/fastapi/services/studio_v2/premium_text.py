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
