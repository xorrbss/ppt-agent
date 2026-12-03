"""Bake a PPTX picture's ``a:srcRect`` crop into the pixels of its media.

The SVG slide contract has no clip element, so a cropped picture cannot be drawn
from the whole image. The manifest therefore carries the visible region as its own
sealed asset: every downstream digest check (registry, slot, export) then sees one
consistent image. The original digest and the crop stay in the block payload.
"""

from __future__ import annotations

import io
import math
from typing import Mapping

from PIL import Image

_SIDES = ("left", "top", "right", "bottom")
_FORMATS = {"JPEG": ("JPEG", {"quality": 95, "subsampling": 0}), "PNG": ("PNG", {})}
_MAX_PIXELS = 64_000_000


def has_crop(crop: Mapping[str, float]) -> bool:
    return any(crop.get(side) for side in _SIDES)


def bake_crop(payload: bytes, crop: Mapping[str, float]) -> bytes | None:
    """Return the cropped image bytes, or ``None`` when the crop cannot be baked.

    Negative offsets extend the source rectangle with transparent padding, sealed
    as PNG. Empty or oversized rectangles, unsupported formats and unreadable
    images remain unchanged so admission keeps rejecting them.
    """
    values = [crop.get(side, 0.0) for side in _SIDES]
    if any(not math.isfinite(value) or value >= 1.0 for value in values):
        return None
    left, top, right, bottom = values
    if left + right >= 1.0 or top + bottom >= 1.0:
        return None
    try:
        with Image.open(io.BytesIO(payload)) as image:
            fmt = image.format
            if fmt not in _FORMATS or getattr(image, "n_frames", 1) != 1:
                return None
            width, height = image.size
            if width * height > _MAX_PIXELS:
                return None
            image.load()
            offsets = (width * left, height * top, width * right, height * bottom)
            if any(not math.isfinite(value) for value in offsets):
                return None
            x0, y0, x1, y1 = (round(value) for value in offsets)
            box = (x0, y0, width - x1, height - y1)
            output_width, output_height = box[2] - box[0], box[3] - box[1]
            if (output_width <= 0 or output_height <= 0
                    or output_width * output_height > _MAX_PIXELS):
                return None
            if any(value < 0 for value in values):
                # Convert before cropping: out-of-image pixels have alpha zero,
                # including for JPEG/paletted sources, rather than opaque black.
                cropped = image.convert("RGBA").crop(box)
                name, options = "PNG", {}
            else:
                cropped = image.crop(box)
                if fmt == "JPEG":
                    cropped = cropped.convert("RGB")
                name, options = _FORMATS[fmt]
            output = io.BytesIO()
            cropped.save(output, format=name, **options)
            return output.getvalue()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return None
