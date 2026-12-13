"""Bake supported occurrence-local image effects into a lossless sealed PNG.

Original media and effects remain provenance in the manifest. Unsupported chains
are never partially applied; the existing appearance guard keeps rejecting them.
"""

from __future__ import annotations

import io
from typing import Any

from PIL import Image, ImageChops, ImageColor

_MAX_PIXELS = 64_000_000
_BAKED_EFFECTS = frozenset({"duotone", "biLevel", "colorChange", "alphaModFix"})


def image_alpha_visibility(payload: bytes) -> dict[str, Any]:
    """Describe sealed raster alpha, without treating transparency as deletion.

    This does not resolve occlusion, clipping or slide geometry. Unsupported
    media remains explicitly unknown rather than being assumed transparent.
    """
    try:
        with Image.open(io.BytesIO(payload)) as source:
            if (getattr(source, "n_frames", 1) != 1
                    or source.width * source.height > _MAX_PIXELS):
                return {"state": "not_evaluated"}
            minimum, maximum = source.convert("RGBA").getchannel("A").getextrema()
            return {"state": "fully_transparent" if maximum == 0 else
                             "opaque" if minimum == 255 else "partially_transparent",
                    "minimum": minimum, "maximum": maximum}
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return {"state": "not_evaluated"}


def bake_image_effects(payload: bytes, effects: list[dict[str, Any]]) -> bytes | None:
    """Return PNG bytes, or None without changing any part of an unsupported chain."""
    if not effects or any(effect.get("kind") not in _BAKED_EFFECTS for effect in effects):
        return None
    try:
        with Image.open(io.BytesIO(payload)) as source:
            if (source.format not in {"PNG", "JPEG", "GIF", "BMP", "TIFF", "WEBP"}
                    or source.mode not in {"1", "L", "LA", "P", "RGB", "RGBA", "CMYK"}
                    or getattr(source, "n_frames", 1) != 1
                    or source.width * source.height > _MAX_PIXELS):
                return None
            image = source.convert("RGBA")
        for effect in effects:
            kind = effect["kind"]
            if kind == "alphaModFix":
                amount = effect["amount"]
                image.putalpha(image.getchannel("A").point([
                    round(min(255, value * amount)) for value in range(256)
                ]))
            elif kind == "duotone":
                # Interpolate between the two sRGB endpoints by pixel luminance.
                # Alpha is independent: endpoint opacity modulates source opacity.
                gray = image.convert("RGB").convert("L")
                first, second = (ImageColor.getrgb(c) for c in effect["colors"])
                channels = [gray.point([round(a + (b - a) * i / 255) for i in range(256)])
                            for a, b in zip(first, second)]
                a, b = effect["alphas"]
                opacity = gray.point([round(255 * a + (b - a) * i) for i in range(256)])
                alpha = ImageChops.multiply(image.getchannel("A"), opacity)
                image = Image.merge("RGBA", (*channels, alpha))
            elif kind == "biLevel":
                # Equal to the threshold is white, below it is black.
                gray = image.convert("RGB").convert("L")
                bw = gray.point([0 if i / 255 < effect["threshold"] else 255 for i in range(256)])
                image = Image.merge("RGBA", (bw, bw, bw, image.getchannel("A")))
            else:
                first = ImageColor.getrgb(effect["fromColor"])
                second = ImageColor.getrgb(effect["toColor"])
                channels = image.split()
                difference = Image.new("L", image.size, 0)
                match = (*first, round(effect["fromAlpha"] * 255)) if effect["useAlpha"] else first
                for channel, value in zip(channels, match):
                    difference = ImageChops.lighter(
                        difference, ImageChops.difference(channel, Image.new("L", image.size, value)),
                    )
                mask = difference.point([255, *([0] * 255)])
                replacement = Image.new("RGBA", image.size, (*second, round(effect["toAlpha"] * 255)))
                if not effect["useAlpha"]:
                    replacement.putalpha(image.getchannel("A"))
                image.paste(replacement, (0, 0), mask)
        output = io.BytesIO()
        image.save(output, format="PNG")
        return output.getvalue()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return None
