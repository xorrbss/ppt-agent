from xml.etree import ElementTree as ET

import pytest

from services.generation_core.authoring.skill_render import (
    validate_design_skill_font_families,
)
from utils.svg_validation import validate_svg


def _svg_with_font_family(value: str) -> ET.Element:
    root = ET.Element("{http://www.w3.org/2000/svg}svg")
    text = ET.SubElement(root, "{http://www.w3.org/2000/svg}text")
    text.set("font-family", "sans-serif")
    tspan = ET.SubElement(text, "{http://www.w3.org/2000/svg}tspan")
    tspan.set("font-family", value)
    tspan.text = "2026"
    return root


@pytest.mark.parametrize(
    "value",
    [
        "Example Sans 2, sans-serif",
        "Example 2nd",
        "2 Example",
    ],
)
def test_reports_unquoted_numeric_components_without_mutating_svg(value: str):
    root = _svg_with_font_family(value)
    original = ET.tostring(root)

    with pytest.raises(ValueError) as error:
        validate_design_skill_font_families(root)

    assert str(error.value).startswith("svg_design_skill_invalid_font_family: ")
    assert "entry 1 on <tspan> (SVG element 3 in document order)" in str(error.value)
    assert "Enclose the entire intended family name in single quotes" in str(error.value)
    assert ET.tostring(root) == original


def test_locates_family_after_a_quoted_name_containing_a_comma():
    root = _svg_with_font_family('"Example, 2", Other Family 3, sans-serif')

    with pytest.raises(ValueError, match=r"entry 2 on <tspan>"):
        validate_design_skill_font_families(root)


@pytest.mark.parametrize(
    "value",
    [
        '"Example Sans 2", sans-serif',
        "'Example, 2', sans-serif",
        "Example2 Sans, sans-serif",
        r"Example Sans \32, sans-serif",
        "Example Sans, serif",
        "inherit",
    ],
)
def test_accepts_strings_identifiers_and_keywords(value: str):
    root = _svg_with_font_family(value)
    original = ET.tostring(root)

    validate_design_skill_font_families(root)

    assert ET.tostring(root) == original


def test_closes_family_syntax_gap_in_existing_svg_contract():
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="720" '
        'viewBox="0 0 1280 720">'
        '<text x="20" y="40" fill="#111111" font-size="24" '
        'font-family="Example Sans 2, sans-serif">Example</text></svg>'
    )

    assert validate_svg(svg, width=1280, height=720)["syntax_valid"]
    with pytest.raises(ValueError, match="svg_design_skill_invalid_font_family"):
        validate_design_skill_font_families(ET.fromstring(svg))

    corrected = svg.replace("Example Sans 2,", "'Example Sans 2',")
    assert validate_svg(corrected, width=1280, height=720)["syntax_valid"]
    validate_design_skill_font_families(ET.fromstring(corrected))
