"""Offline regression coverage for registered body typography and support ink."""
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest
from defusedxml import ElementTree

from services.studio_v2.composite_flow import _support_ink
from services.studio_v2.registered_body import BodyCanvas
from services.studio_v2.source_theme import _luminance
from services.svg_templates.frame_fonts import build_font_manifest, font_asset_from_bytes


@pytest.fixture(scope="module")
def regular_face():
    fonts = Path(__file__).resolve().parents[3] / "nextjs/public/fonts/pretendard"
    return font_asset_from_bytes((fonts / "Pretendard-Regular.ttf").read_bytes())


def render_lines(regular_face, layout, text):
    page = SimpleNamespace(width=960, height=540)
    binding = SimpleNamespace(
        body_font=regular_face.family,
        frame=SimpleNamespace(font_manifest=build_font_manifest((regular_face,))),
        origin=SimpleNamespace(body_layout=layout),
    )
    before = deepcopy((page, binding))
    canvas = BodyCanvas(page, binding, (0, 0, page.width, page.height))
    size = 20
    width = canvas.advance("설계 검토 결과 ", size, False) + 0.1
    actual = canvas.text(text, 0, 0, width, 60, size, "#172433",
                         bold=False, lines=2, minimum=size)
    assert actual == size
    assert (page, binding) == before
    root = ElementTree.fromstring("".join(canvas.parts) + "</svg>")
    lines = [node.text for node in root.findall("{http://www.w3.org/2000/svg}text")]
    assert len(lines) == 2
    assert "".join(lines) == text.replace("\n", "")
    lengths = [canvas.advance(line, size, False) for line in lines]
    assert max(lengths) <= width
    return lines, abs(lengths[0] - lengths[1])


def test_measured_soft_tail_balances_only_in_v2(regular_face):
    text = "설계 검토 결과 공유"
    old, old_gap = render_lines(regular_face, "adaptive-v1", text)
    new, new_gap = render_lines(regular_face, "adaptive-v2", text)
    assert old == ["설계 검토 결과 ", "공유"]
    assert new == ["설계 검토 ", "결과 공유"]
    assert new_gap < old_gap
    assert render_lines(regular_face, "source-v1", text)[0] == old


def test_short_tail_after_explicit_break_stays_put(regular_face):
    text = "설계 검토 결과\n공유"
    lines, _ = render_lines(regular_face, "adaptive-v2", text)
    assert lines == text.split("\n")


def test_support_ink_corrects_low_contrast_and_keeps_legible_ink():
    background = "#F2F5FA"
    adjusted = _support_ink("#C4CCD5", background)
    assert (_luminance(background) + 0.05) / (_luminance(adjusted) + 0.05) >= 5
    assert _support_ink("#172433", background) == "#172433"
