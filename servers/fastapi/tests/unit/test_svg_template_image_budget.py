"""Frame images are re-encoded to fit the furniture attestation budget."""
import os
from io import BytesIO

from PIL import Image

from services.svg_templates.frame_ooxml import EMBEDDED_IMAGE_BUDGET_BYTES, fit_raster_budget


def _noise_png(size, mode="RGB"):
    image = Image.frombytes(mode, size, os.urandom(size[0] * size[1] * len(mode)))
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def test_a_small_image_is_returned_unchanged():
    content = _noise_png((40, 30))
    assert fit_raster_budget(content, "image/png") == (content, "image/png")


def test_an_opaque_png_over_budget_becomes_a_jpeg_within_budget_with_its_aspect():
    content = _noise_png((1200, 600))
    assert len(content) > EMBEDDED_IMAGE_BUDGET_BYTES
    fitted, media_type = fit_raster_budget(content, "image/png")
    assert media_type == "image/jpeg" and len(fitted) <= EMBEDDED_IMAGE_BUDGET_BYTES
    with Image.open(BytesIO(fitted)) as image:
        assert abs(image.width / image.height - 2) < .01


def test_a_png_with_alpha_keeps_its_format():
    content = _noise_png((900, 500), "RGBA")
    assert len(content) > EMBEDDED_IMAGE_BUDGET_BYTES
    fitted, media_type = fit_raster_budget(content, "image/png")
    assert media_type == "image/png" and len(fitted) <= EMBEDDED_IMAGE_BUDGET_BYTES


def test_re_encoding_is_deterministic():
    content = _noise_png((1200, 600))
    assert fit_raster_budget(content, "image/png") == fit_raster_budget(content, "image/png")
