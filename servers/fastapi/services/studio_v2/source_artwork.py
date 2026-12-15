"""Paint inherited images independently from foreground placement and native groups."""
from __future__ import annotations

from hashlib import sha256
from io import BytesIO
from math import isfinite

from PIL import Image

from services.source_content.pptx_image_crop import bake_crop, has_crop
from .composition import LayoutError
from .inherited_fills import apply_fills
from .composite_objects import _picture


def _placement(item, width, height):
    x, y, w, h = (item[k] for k in ("x", "y", "w", "h"))
    if not all(map(isfinite, (x, y, w, h))) or min(w, h) <= 0:
        raise LayoutError("Invalid background extent")
    left, top = max(0, round(x)), max(0, round(y))
    right, bottom = min(width, round(x+w)), min(height, round(y+h))
    if right <= left or bottom <= top:
        return None
    crop = dict(item.get("crop") or {})
    for lo, hi, start, span, limit in (
        ("left", "right", x, w, width), ("top", "bottom", y, h, height)
    ):
        visible = 1 - crop.get(lo, 0) - crop.get(hi, 0)
        if visible <= 0:
            raise LayoutError("Empty source rectangle")
        if start < 0:
            crop[lo] = crop.get(lo, 0) + visible * -start / span
        if start + span > limit:
            crop[hi] = crop.get(hi, 0) + visible * (start + span - limit) / span
    return (left, top, right-left, bottom-top), crop


def _encode(item, crop, bounds):
    original = item["blob"]
    opacity = item.get("opacity", 1.0)
    if not 0 <= opacity <= 1:
        raise LayoutError("Invalid background opacity")
    cropped = has_crop(crop)
    data = bake_crop(original, crop) if cropped else original
    if not data:
        raise LayoutError("Invalid background crop")
    with Image.open(BytesIO(data)) as source:
        if source.is_animated or source.width * source.height > 40_000_000:
            raise LayoutError("Unsupported background dimensions")
        image = source.convert("RGBA")
    w, h = bounds[2:]
    if abs(image.width * h / image.height - w) > 1:
        # OOXML fills stretch to their rectangle. Materialize that aspect for
        # both SVG and native PowerPoint pictures, even after clipping.
        scale = min(2, max(image.width / w, image.height / h))
        image = image.resize((max(1, round(w * scale)), max(1, round(h * scale))),
                             Image.Resampling.LANCZOS)
    if opacity < 1:
        image.putalpha(image.getchannel("A").point(lambda a: round(a * opacity)))
    fills = item.get("overlays", ())
    apply_fills(image, bounds, fills)
    sample = image.copy()
    sample.thumbnail((48, 48))
    paint = Image.new("RGB", sample.size, "white")
    paint.paste(sample, mask=sample.getchannel("A"))
    light_ink = paint.convert("L").resize((1, 1)).getpixel((0, 0)) < 138
    buf = BytesIO()
    if opacity < 1 and image.getchannel("A").getextrema()[0] == image.getchannel("A").getextrema()[1]:
        # Low-contrast watermarks use a compact indexed PNG. Preserve real alpha
        # in the pixels, never apply a second opacity at conversion time.
        alpha = image.getpixel((0, 0))[3]
        pal = image.convert("RGB").quantize(64, dither=Image.Dither.NONE)
        pal.save(buf, format="PNG", transparency=bytes([alpha])*64)
    elif image.getchannel("A").getextrema()[0] == 255 and len(data) > 1_180_000:
        image.convert("RGB").save(buf, format="JPEG", quality=96, subsampling=0, optimize=True)
        return buf.getvalue(), "image/jpeg", light_ink
    elif (not fills and not cropped and opacity == 1 and image.size == source.size
          and item["mime"] in {"image/jpeg", "image/png"}):
        return data, item["mime"], light_ink
    else:
        image.save(buf, format="PNG")
    return buf.getvalue(), "image/png", light_ink


def paint_backdrops(canvas, layers, *, region=None):
    placements = []
    light_ink = False if region is None else None
    left, top, right, bottom = region or (0, 0, canvas.width, canvas.height)
    for item in layers:
        placement = _placement(item, canvas.width, canvas.height)
        if placement is None or item.get("opacity") == 0:
            continue
        bounds, crop = placement
        data, mime, dark = _encode(item, crop, bounds)
        x, y, w, h = bounds
        covered = max(0, min(x+w, right)-max(x, left)) * max(0, min(y+h, bottom)-max(y, top))
        if covered >= .5 * (right-left) * (bottom-top):
            light_ink = dark
        _picture(canvas, {"blob": data, "mime": mime}, bounds)
        placements.append({
            "id": item["id"], "image_index": len(placements),
            "source_sha256": sha256(item["blob"]).hexdigest(),
            "rendered_sha256": sha256(data).hexdigest(), "bounds": list(bounds),
            "crop": crop, "opacity": item.get("opacity", 1.0),
            "overlays": [f["id"] for f in item.get("overlays", ())],
        })
    return placements, light_ink
