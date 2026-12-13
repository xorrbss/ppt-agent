"""Check font-family presentation attributes on model-authored SVG."""

from xml.etree.ElementTree import Element

from tinycss2 import parse_component_value_list

_NUMERIC_TOKEN_TYPES = {"number", "dimension"}


def validate_design_skill_font_families(root: Element) -> None:
    """Check a parsed author response before font normalization or frame merge."""
    for position, node in enumerate(root.iter(), start=1):
        value = node.get("font-family")
        if value is None:
            continue

        family_position = 1
        for token in parse_component_value_list(value, skip_comments=True):
            if token.type in _NUMERIC_TOKEN_TYPES:
                element = node.tag.rsplit("}", 1)[-1]
                raise ValueError(
                    "svg_design_skill_invalid_font_family: "
                    f"font-family entry {family_position} on <{element}> "
                    f"(SVG element {position} in document order) contains an unquoted "
                    "numeric token. Enclose the entire intended family name in single "
                    "quotes and keep fallback families comma-separated."
                )
            if token.type == "literal" and token.value == ",":
                family_position += 1
