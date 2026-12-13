"""DrawingML image colors, resolved without a renderer or system theme guesses."""

from __future__ import annotations

import colorsys
import math
import re
from collections.abc import Mapping

from lxml import etree
from PIL import ImageColor

from services.source_content.errors import SourceContentError, UNSUPPORTED_OBJECT
from services.source_content.pptx_extraction_constants import A_NS


def unsupported_color(reason: str) -> SourceContentError:
    return SourceContentError(
        UNSUPPORTED_OBJECT,
        detail={"reason": "unsupported_image_color_transform", "detail": reason},
    )


def percentage(node: etree._Element, attribute: str = "val", *,
               minimum: float = 0.0, maximum: float | None = 1.0) -> float:
    raw = (node.get(attribute) or "").strip()
    try:
        value = float(raw[:-1]) / 100 if raw.endswith("%") else int(raw) / 100_000
    except ValueError as exc:
        raise unsupported_color(f"{attribute}_value_invalid") from exc
    if not math.isfinite(value) or value < minimum or (maximum is not None and value > maximum):
        raise unsupported_color(f"{attribute}_value_out_of_range")
    return value


def _clamp(value: float) -> float:
    return min(1.0, max(0.0, value))


def _linear(value: float) -> float:
    return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4


def _srgb(value: float) -> float:
    value = _clamp(value)
    return 12.92 * value if value <= 0.0031308 else 1.055 * value ** (1 / 2.4) - 0.055


def resolve_image_color(
    node: etree._Element, *, scheme: Mapping[str, etree._Element] | None = None,
    color_map: Mapping[str, str] | None = None, resolving: tuple[str, ...] = (),
) -> tuple[str, float]:
    """Resolve endpoint RGB and opacity; unsupported semantics fail closed.

    Tint/shade operate in linear scRGB; saturation/luminance operate in HSL.
    Transform order matters, including alpha set/modulation/offset operations.
    """
    name = etree.QName(node).localname
    if etree.QName(node).namespace != A_NS:
        raise unsupported_color("color_namespace_unsupported")
    alpha = 1.0
    if name == "schemeClr":
        token = node.get("val", "")
        token = (color_map or {}).get(token, token)
        target = (scheme or {}).get(token)
        if target is None or token in resolving:
            raise unsupported_color("scheme_color_unresolved")
        raw, alpha = resolve_image_color(
            target, scheme=scheme, color_map=color_map, resolving=(*resolving, token),
        )
        rgb = [int(raw[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    elif name in {"srgbClr", "sysClr"}:
        raw = node.get("lastClr" if name == "sysClr" else "val", "")
        if not re.fullmatch(r"[0-9A-Fa-f]{6}", raw):
            raise unsupported_color("srgb_value_invalid")
        rgb = [int(raw[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    elif name == "prstClr":
        raw = node.get("val", "")
        # DrawingML uses dk/lt/med where CSS color names use full words.
        raw = re.sub(r"^(dk|lt|med)(?=[A-Z])", lambda m: {
            "dk": "dark", "lt": "light", "med": "medium",
        }[m[1]], raw).lower()
        if raw not in ImageColor.colormap:
            raise unsupported_color("preset_color_unresolved")
        rgb = [value / 255 for value in ImageColor.getrgb(raw)]
    elif name == "scrgbClr":
        rgb = [_srgb(percentage(node, channel)) for channel in ("r", "g", "b")]
    elif name == "hslClr":
        try:
            hue = int(node.get("hue", "")) / 21_600_000
        except ValueError as exc:
            raise unsupported_color("hue_value_invalid") from exc
        if not 0 <= hue < 1:
            raise unsupported_color("hue_value_out_of_range")
        rgb = list(colorsys.hls_to_rgb(hue, percentage(node, "lum"), percentage(node, "sat")))
    else:
        raise unsupported_color("color_model_unsupported")

    for operation in node:
        name = etree.QName(operation).localname
        if etree.QName(operation).namespace != A_NS or len(operation):
            raise unsupported_color("nested_color_transform_unsupported")
        if name in {"alpha", "alphaMod", "alphaOff"}:
            value = percentage(operation, minimum=-1 if name == "alphaOff" else 0,
                               maximum=None if name == "alphaMod" else 1)
            alpha = _clamp(alpha * value if name == "alphaMod" else
                           alpha + value if name == "alphaOff" else value)
        elif name in {"tint", "shade"}:
            value = percentage(operation)
            rgb = [_srgb(_linear(c) * value + (1 - value if name == "tint" else 0)) for c in rgb]
        elif name in {"sat", "satMod", "satOff", "lum", "lumMod", "lumOff"}:
            value = percentage(operation, minimum=-1 if name.endswith("Off") else 0,
                               maximum=None if name.endswith("Mod") else 1)
            hue, light, saturation = colorsys.rgb_to_hls(*rgb)
            original = saturation if name.startswith("sat") else light
            updated = _clamp(original * value if name.endswith("Mod") else
                             original + value if name.endswith("Off") else value)
            rgb = list(colorsys.hls_to_rgb(hue, light if name.startswith("sat") else updated,
                                          updated if name.startswith("sat") else saturation))
        else:
            raise unsupported_color("nested_color_transform_unsupported")
    return "#" + "".join(f"{round(_clamp(c) * 255):02X}" for c in rgb), alpha
