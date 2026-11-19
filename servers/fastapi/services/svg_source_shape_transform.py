"""Quarter-turn rotation and flips for text-free source shapes.

The SVG slide contract only admits ``translate`` transforms, so a rotated or
flipped source shape is drawn with its geometry already transformed about the
centre of its placed box. Only multiples of 90 degrees are supported; any other
angle stays rejected rather than approximated.
"""

from __future__ import annotations

import re
from typing import Mapping

_SEGMENT = re.compile(r"([MLZ])([^MLZ]*)")
_NUMBER = re.compile(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?")


def shape_quarter_turns(geometry: Mapping) -> tuple[int, bool, bool] | None:
    """``(clockwise quarter turns, flipH, flipV)``, or ``None`` for other angles."""
    try:
        turns = float(geometry.get("rotationDegrees") or 0.0) / 90.0
    except (TypeError, ValueError):
        return None
    if abs(turns - round(turns)) > 1e-6:
        return None
    return int(round(turns)) % 4, bool(geometry.get("flipH")), bool(geometry.get("flipV"))


def is_identity(spec: tuple[int, bool, bool]) -> bool:
    turns, flip_h, flip_v = spec
    # Both flips together are a half turn; a single flip is a reflection.
    return flip_h == flip_v and (turns + (2 if flip_h else 0)) % 4 == 0


def transform_point(point, center, spec) -> tuple[float, float]:
    turns, flip_h, flip_v = spec
    dx, dy = point[0] - center[0], point[1] - center[1]
    if flip_h:
        dx = -dx
    if flip_v:
        dy = -dy
    for _ in range(turns % 4):
        dx, dy = -dy, dx
    return center[0] + dx, center[1] + dy


def transform_points(points, center, spec) -> list[tuple[float, float]]:
    return [transform_point(point, center, spec) for point in points]


def _format(value: float) -> str:
    return f"{value:.4f}".rstrip("0").rstrip(".") or "0"


def transform_path(d: str, center, spec) -> str:
    """Transform an absolute ``M``/``L``/``Z`` path; anything else is rejected."""
    if "".join(match.group(0) for match in _SEGMENT.finditer(d)) != d.strip():
        raise ValueError("svg_source_shape_transform_path_unsupported")
    out = []
    for command, raw in (match.groups() for match in _SEGMENT.finditer(d)):
        if command == "Z":
            if raw.strip():
                raise ValueError("svg_source_shape_transform_path_unsupported")
            out.append("Z")
            continue
        values = [float(v) for v in _NUMBER.findall(raw)]
        if not values or len(values) % 2 or _NUMBER.sub("", raw).strip(" ,"):
            raise ValueError("svg_source_shape_transform_path_unsupported")
        pairs = transform_points(list(zip(values[0::2], values[1::2], strict=True)), center, spec)
        out.append(command + " ".join(f"{_format(x)} {_format(y)}" for x, y in pairs))
    return "".join(out)
