"""Fit oversized embedded PNGs to their rendered slots without cropping."""
from __future__ import annotations

import base64
import hashlib
from io import BytesIO
from xml.etree import ElementTree as ET

from PIL import Image

from utils.renderer_css_admission import MAX_HTML_BYTES
from utils.svg_validation import validate_raster_data_url
from .composition import LayoutError


_SVG_BYTES = 2 * 1024 * 1024
_PNG = "data:image/png;base64,"


def _over_budget(tree, svg):
    # The browser adds measurement IDs to every node. Budget the actual preview
    # envelope too, otherwise a valid SVG can still fail at publication.
    size = len(svg.encode("utf-8"))
    if size > _SVG_BYTES:
        return size - _SVG_BYTES
    from services.svg_renderer import svg_preview_html
    html = svg_preview_html(svg, width=int(tree.get("width")), height=int(tree.get("height")))
    return len(html.encode("utf-8")) - MAX_HTML_BYTES


def encode_slide(tree):
    """Keep original bytes wherever possible and bind each derivative by paint order."""
    svg = ET.tostring(tree, encoding="unicode")
    excess = _over_budget(tree, svg)
    if excess <= 0:
        return svg, []

    originals = {}
    for index, node in enumerate(tree.iter("image")):
        href = node.get("href", "")
        if href.startswith(_PNG):
            validate_raster_data_url(href)
            originals[index] = (node, base64.b64decode(href[len(_PNG):], validate=True))

    receipts = {}
    # Always resample from the original. At least two source pixels per
    # displayed pixel on the limiting axis, with the same contain fit as SVG.
    for density in (3, 2):
        for index in sorted(originals, key=lambda i: -len(originals[i][1])):
            node, blob = originals[index]
            box = tuple(int(node.get(k)) * density for k in ("width", "height"))
            with Image.open(BytesIO(blob)) as image:
                if (image.mode not in {"RGB", "RGBA"} or image.is_animated
                        or (image.width <= box[0] and image.height <= box[1])):
                    continue
                original_size = image.size
                image.thumbnail(box, Image.Resampling.LANCZOS)
                buffer = BytesIO()
                image.save(buffer, format="PNG")
                rendered = buffer.getvalue()
                rendered_size = image.size
            href = _PNG + base64.b64encode(rendered).decode("ascii")
            saved = len(node.get("href")) - len(href)
            if saved <= 0:
                continue
            node.set("href", href)
            receipts[index] = {
                "image_index": index,
                "source_sha256": hashlib.sha256(blob).hexdigest(),
                "rendered_sha256": hashlib.sha256(rendered).hexdigest(),
                "source_size": original_size,
                "rendered_size": rendered_size,
            }
            excess -= saved
            if excess <= 0:
                candidate = ET.tostring(tree, encoding="unicode")
                excess = _over_budget(tree, candidate)
                if excess <= 0:
                    return candidate, list(receipts.values())
    raise LayoutError("SVG or preview exceeds the byte limit at the minimum image resolution")
