"""Bake a PPTX picture's ``a:srcRect`` crop into the pixels of its media.

The SVG slide contract has no clip element, so a cropped picture cannot be drawn
from the whole image. The manifest therefore carries the visible region as its own
sealed asset: every downstream digest check (registry, slot, export) then sees one
consistent image. The original digest and the crop stay in the block payload.
"""

from __future__ import annotations

import io
from typing import Mapping

from PIL import Image

_SIDES = ("left", "top", "right", "bottom")
_FORMATS = {"JPEG": ("JPEG", {"quality": 95, "subsampling": 0}), "PNG": ("PNG", {})}
_MAX_PIXELS = 64_000_000


def has_crop(crop: Mapping[str, float]) -> bool:
    return any(crop.get(side) for side in _SIDES)


def bake_crop(payload: bytes, crop: Mapping[str, float]) -> bytes | None:
    """Return the cropped image bytes, or ``None`` when the crop cannot be baked.

    ``None`` leaves the picture untouched so admission keeps rejecting it: negative
    (padding) or empty crops, formats other than PNG and JPEG, and unreadable or
    oversized images are never guessed at.
    """
    values = [crop.get(side, 0.0) for side in _SIDES]
    if any(not 0.0 <= value < 1.0 for value in values):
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
            box = (
                round(width * left),
                round(height * top),
                width - round(width * right),
                height - round(height * bottom),
            )
            if box[2] <= box[0] or box[3] <= box[1]:
                return None
            cropped = image.crop(box)
            if fmt == "JPEG":
                cropped = cropped.convert("RGB")
            name, options = _FORMATS[fmt]
            output = io.BytesIO()
            cropped.save(output, format=name, **options)
            return output.getvalue()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return None
