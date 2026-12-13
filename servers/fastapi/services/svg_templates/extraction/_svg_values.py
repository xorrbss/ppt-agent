"""Shared SVG attribute values for template extraction."""

import re


FONT_FAMILY = re.compile(r"(?!.*(?:url|var|expression)\s*\()[\w @()+.-]{1,100}", re.I)


def format_svg_number_4dp(value: float) -> str:
    return f"{value:.4f}".rstrip("0").rstrip(".")
