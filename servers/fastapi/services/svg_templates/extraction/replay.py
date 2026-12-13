"""Ephemeral source inputs and content readback for a design case. Never serialize inputs."""
from __future__ import annotations

from base64 import b64encode
from collections import Counter
from hashlib import sha256

from defusedxml.ElementTree import fromstring

from services.svg_templates.frame_ooxml import MAX_IMAGE_BYTES, SVG_NS
from .assets import materialize_page
from .chart_source import chart_value, matches_chart
from .objects import NS, R_NS, _TABLE, _paragraph_text, _target

_SVG = f"{{{SVG_NS}}}"
_MEDIA_BUDGET = 32 * 1024 * 1024


def _hash(text):
    return sha256(text.encode("utf-8")).hexdigest() if text else ""


class SourceValues:
    """Bind source values at the OOXML read seam, before shape or slide IDs can be ambiguous."""
    def __init__(self):
        self.pages = {}
        self._images = {}
        self._remaining = _MEDIA_BUDGET

    def capture(self, context, relationships, page, shape, obj):
        values = self.pages.setdefault(page, {})
        key, kind = obj["id"], obj["kind"]
        if kind == "text":
            value = _paragraph_text(shape.find("p:txBody", NS))
            if _hash(value) != obj["text_hash"]:
                raise ValueError("svg_template_source_text_mismatch")
            values[key] = value
        elif kind == "chart":
            value = chart_value(context, relationships, shape, obj)
            if value is not None:
                from .chart_preview import supported_digest
                digest = supported_digest(value, obj)
                if digest is not None:
                    obj["chart_digest"] = digest
                    values[key] = value
        elif kind == "table" and obj.get("grid", {}).get("valid"):
            cells = shape.find(_TABLE, NS).findall("a:tr/a:tc", NS)
            content = {}
            for node, entry in zip(cells, obj["grid"]["cells"], strict=True):
                body = node.find("a:txBody", NS)
                value = _paragraph_text(body) if body is not None else ""
                if _hash(value) != entry["text_hash"]:
                    raise ValueError("svg_template_source_cell_mismatch")
                if value and not entry["covered_by"]:
                    content[entry["id"]] = value
            values[key] = content
        elif kind == "image" and obj["asset_hash"]:
            digest = obj["asset_hash"]
            if digest not in self._images:
                blip = shape.find("p:blipFill/a:blip", NS)
                rid = blip.get(f"{{{R_NS}}}embed") if blip is not None else None
                path = _target(context, relationships, rid, "image")
                if not path or context.package.getinfo(path).file_size > min(MAX_IMAGE_BYTES, self._remaining):
                    return
                data = context.package.read(path)
                if sha256(data).hexdigest() != digest:
                    raise ValueError("svg_template_source_image_mismatch")
                self._remaining -= len(data)
                if data.startswith(b"\x89PNG\r\n\x1a\n"):
                    mime = "png"
                elif data.startswith(b"\xff\xd8\xff"):
                    mime = "jpeg"
                else:
                    return
                self._images[digest] = f"data:image/{mime};base64," + b64encode(data).decode("ascii")
            values[key] = self._images[digest]


def replay_case(page: dict, values: dict, *, structure=None) -> tuple[str, dict]:
    """Read rendered values by binding, including every populated merged-cell anchor."""
    asset = page["asset"]
    svg = materialize_page(page, values)
    root = fromstring(svg, forbid_dtd=True)
    nodes = {}
    counts = Counter()
    for node in root.iter():
        key = node.get("id")
        if key:
            if key in nodes:
                raise ValueError("svg_template_replay_duplicate")
            nodes[key] = node
        if node.tag == _SVG + "text":
            counts[node.get("data-fit", "unverified")] += 1
    for binding in asset["bindings"]:
        key, slot, kind = binding["object_id"], binding["slot_id"], binding["kind"]
        if key not in values:
            counts["missing"] += 1
            if kind in {"chart", "table"}:
                counts[f"missing_{kind}"] += 1
            continue
        value, node = values[key], nodes[slot]
        if kind == "chart":
            from .chart_preview import verify_chart

            obj = next((o for o in page["objects"] if o["id"] == key), None)
            if obj is None or not matches_chart(value, obj) or verify_chart(root, node, value, obj) is not True:
                raise ValueError("svg_template_replay_chart_loss")
            counts["points"] += len(value["categories"])
        elif kind == "table":
            for cell, expected in value.items():
                if "".join(nodes[slot + "-" + cell].itertext()) != expected:
                    raise ValueError("svg_template_replay_cell_loss")
                counts["cells"] += 1
        elif kind == "text":
            if "".join(node.itertext()) != value.replace("\r\n", "\n").replace("\r", "\n"):
                raise ValueError("svg_template_replay_text_loss")
        elif node.get("href") != value:
            raise ValueError("svg_template_replay_image_loss")
        counts[kind] += 1
    # Only the bound replay has access to original workbook values. A plain
    # slot or geometry inspection alone must never clear the chart warning.
    if (structure is not None and counts["chart"] and not structure["failed"]
            and counts["chart"] == sum(o["kind"] == "chart" for o in page["objects"])
            and "chart_data" in structure["unverified"]):
        structure["unverified"].remove("chart_data")
        structure["counts"]["verified_charts"] = counts["chart"]
        structure["counts"]["verified_points"] = counts["points"]
        if not set(structure["unverified"]) - {"glyph_fit", "office_rendering", "visual_fidelity"}:
            structure["status"] = "passed"
    needs_review = any(counts[k] for k in ("overflow", "missing", "unverified"))
    return svg, {"counts": dict(counts), "status": "partial" if needs_review else "passed"}
