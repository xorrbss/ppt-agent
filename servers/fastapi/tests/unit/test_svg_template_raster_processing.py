"""Cropped pictures and picture backgrounds are pre-processed into plain images.

The template SVG contract has no clip, transform or filter, so a ``a:srcRect``
crop and an ``a:lum`` adjustment are applied to the raster when the frame is
extracted.
"""

import base64
import re
from io import BytesIO

import pytest
from lxml import etree
from PIL import Image
from pptx import Presentation
from pptx.util import Emu

from services.svg_templates.frame import extract_template_package
from services.svg_templates.frame_ooxml import process_raster

_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_P = "http://schemas.openxmlformats.org/presentationml/2006/main"
_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_WIDTH, _HEIGHT = 12192000, 6858000


def _quadrants(path, size=(160, 90), fmt="PNG"):
    """Red / green on top, blue / white below: a crop shows which side it kept."""
    image = Image.new("RGB", size)
    half_w, half_h = size[0] // 2, size[1] // 2
    for box, colour in (((0, 0, half_w, half_h), (255, 0, 0)), ((half_w, 0, size[0], half_h), (0, 255, 0)),
                        ((0, half_h, half_w, size[1]), (0, 0, 255)), ((half_w, half_h, size[0], size[1]), (255, 255, 255))):
        image.paste(colour, box)
    image.save(path, format=fmt)
    return path


def _deck(path, build):
    deck = Presentation()
    deck.slide_width, deck.slide_height = Emu(_WIDTH), Emu(_HEIGHT)
    layout = deck.slide_layouts[6]
    slide = deck.slides.add_slide(layout)
    for placeholder in list(slide.placeholders):
        placeholder._element.getparent().remove(placeholder._element)
    build(slide, layout, deck)
    deck.save(path)
    return path


def _picture_on_layout(image, crop=None, width=1828800, height=1028700):
    def build(slide, layout, deck):
        picture = slide.shapes.add_picture(str(image), Emu(914400), Emu(914400), Emu(width), Emu(height))
        element = picture._element
        element.getparent().remove(element)
        layout.shapes._spTree.append(element)
        _, rid = layout.part.get_or_add_image_part(str(image))
        element.find(f".//{{{_A}}}blip").set(f"{{{_R}}}embed", rid)
        if crop is not None:
            fill = element.find(f"{{{_P}}}blipFill")
            rect = fill.find(f"{{{_A}}}srcRect")
            if rect is None:
                rect = etree.SubElement(fill, f"{{{_A}}}srcRect")
                fill.insert(1, rect)
            for side, value in zip("ltrb", crop, strict=True):
                rect.set(side, str(value))
    return build


def _background_on_layout(image, *, lum=None, crop=None, stretch=True):
    def build(slide, layout, deck):
        _, rid = layout.part.get_or_add_image_part(str(image))
        lum_xml = f'<a:lum bright="{lum[0]}" contrast="{lum[1]}"/>' if lum else ""
        crop_xml = "<a:srcRect " + " ".join(f'{k}="{v}"' for k, v in zip("ltrb", crop, strict=True)) + "/>" if crop else ""
        stretch_xml = "<a:stretch><a:fillRect/></a:stretch>" if stretch else ""
        bg = etree.fromstring(
            f'<p:bg xmlns:p="{_P}" xmlns:a="{_A}" xmlns:r="{_R}"><p:bgPr><a:blipFill dpi="0" rotWithShape="1">'
            f'<a:blip r:embed="{rid}">{lum_xml}</a:blip>{crop_xml}{stretch_xml}</a:blipFill>'
            f'<a:effectLst/></p:bgPr></p:bg>')
        c_sld = layout._element.find(f"{{{_P}}}cSld")
        c_sld.insert(0, bg)
    return build


def _decoded(svg):
    match = re.search(r'href="data:image/(png|jpeg);base64,([^"]+)"', svg)
    return Image.open(BytesIO(base64.b64decode(match.group(2)))), base64.b64decode(match.group(2))


def _blocked(package):
    return {issue.reason_code for frame in package.frames for issue in frame.issues if issue.severity == "blocked"}


def _image(package):
    return next(element for element in package.frames[0].elements if element.kind == "image")


def test_a_cropped_picture_embeds_the_cropped_pixels(tmp_path):
    source = _quadrants(tmp_path / "q.png")
    # Keep the left half: 80x90 pixels, drawn in a box of the same 8:9 shape.
    path = _deck(tmp_path / "d.pptx", _picture_on_layout(source, crop=(0, 0, 50000, 0), width=914400, height=1028700))
    package = extract_template_package(path)
    assert not _blocked(package)
    element = _image(package)
    image, _ = _decoded(element.svg)
    assert image.size == (80, 90)
    assert image.getpixel((10, 10)) == (255, 0, 0) and image.getpixel((10, 80)) == (0, 0, 255)
    assert "clip" not in element.svg and "transform" not in element.svg


def test_a_crop_that_changes_the_aspect_is_still_a_stretch(tmp_path):
    source = _quadrants(tmp_path / "q.png")
    path = _deck(tmp_path / "d.pptx", _picture_on_layout(source, crop=(0, 0, 50000, 0)))
    assert "svg_template_image_stretch_unsupported" in _blocked(extract_template_package(path))


def test_a_negative_crop_is_rejected(tmp_path):
    source = _quadrants(tmp_path / "q.png")
    path = _deck(tmp_path / "d.pptx", _picture_on_layout(source, crop=(-10000, 0, 0, 0)))
    assert "svg_template_image_crop_unsupported" in _blocked(extract_template_package(path))


def test_an_all_zero_crop_keeps_the_stored_bytes(tmp_path):
    source = _quadrants(tmp_path / "q.png")
    package = extract_template_package(_deck(tmp_path / "d.pptx", _picture_on_layout(source, crop=(0, 0, 0, 0))))
    _, content = _decoded(_image(package).svg)
    assert content == source.read_bytes()


def test_processed_bytes_are_deterministic_and_keep_the_format(tmp_path):
    for fmt in ("PNG", "JPEG"):
        source = _quadrants(tmp_path / f"q.{fmt}", fmt=fmt).read_bytes()
        first = process_raster(source, crop=(10000, 0, 0, 20000), luminance=(10000, -20000))
        assert first == process_raster(source, crop=(10000, 0, 0, 20000), luminance=(10000, -20000))
        assert Image.open(BytesIO(first)).format == fmt


def test_a_picture_background_with_lum_and_crop_becomes_the_first_full_canvas_image(tmp_path):
    source = _quadrants(tmp_path / "q.png", size=(320, 180))
    # Cropping one quarter off the right and bottom of a 16:9 source keeps the aspect.
    path = _deck(tmp_path / "d.pptx", _background_on_layout(
        source, lum=(20000, 0), crop=(0, 0, 25000, 25000), stretch=True))
    package = extract_template_package(path)
    assert not _blocked(package)
    first = package.frames[0].elements[0]
    assert first.kind == "image" and first.layer == "background"
    assert (first.bounds.x, first.bounds.y) == (0, 0)
    assert 'x="0"' in first.svg and 'y="0"' in first.svg
    image, _ = _decoded(first.svg)
    assert image.size == (240, 135)
    # Brightness +20% lifts pure red's zero channels, leaves 255 clamped.
    assert image.getpixel((5, 5)) == (255, 51, 51)
    assert "filter" not in first.svg and "clip" not in first.svg


def test_background_contrast_moves_values_away_from_mid_grey():
    assert process_raster_pixel((100, 100, 100), (0, 50000)) < 100
    assert process_raster_pixel((200, 200, 200), (0, 50000)) > 200


def process_raster_pixel(rgb, luminance):
    buffer = BytesIO()
    Image.new("RGB", (2, 2), rgb).save(buffer, format="PNG")
    return Image.open(BytesIO(process_raster(buffer.getvalue(), luminance=luminance))).getpixel((0, 0))[0]


def test_background_without_a_lum_or_crop_keeps_the_stored_bytes(tmp_path):
    source = _quadrants(tmp_path / "q.png")
    package = extract_template_package(_deck(tmp_path / "d.pptx", _background_on_layout(source)))
    assert not _blocked(package)
    _, content = _decoded(package.frames[0].elements[0].svg)
    assert content == source.read_bytes()


@pytest.mark.parametrize("effect", [
    f'<a:alphaModFix xmlns:a="{_A}" amt="50000"/>',
    f'<a:lum xmlns:a="{_A}" bright="1"><a:x/></a:lum>',
])
def test_other_blip_effects_in_a_background_stay_unsupported(tmp_path, effect):
    source = _quadrants(tmp_path / "q.png")
    build = _background_on_layout(source)

    def with_effect(slide, layout, deck):
        build(slide, layout, deck)
        layout._element.find(f".//{{{_A}}}blip").append(etree.fromstring(effect))

    package = extract_template_package(_deck(tmp_path / "d.pptx", with_effect))
    assert "svg_template_image_effect_unsupported" in _blocked(package)
