"""V5 chart paint probe revisions: v2 adds a one-LSB original-contribution tolerance.

Probe v1 stays exact for every manifest without a probe field (every deck
admitted before v2); fresh V5 admissions pin v2 in their style snapshot, and
the pin travels through the published witness source into the manifest.
"""
from __future__ import annotations

from copy import deepcopy

import pytest
from PIL import Image, ImageChops

from services.generation_core.drivers.svg.chart_paint_verification import (
    WITNESS_SOURCE_KEY, verification_manifest, witness_source,
)
from services.generation_core.drivers.svg.native_chart_evidence import (
    PAINT_PROBE_CURRENT, PAINT_PROBE_SNAPSHOT_KEY, build_chart_witness_manifest, chart_witness_render_kwargs,
    paint_probe,
)
from services.generation_core.drivers.svg.native_requirements import REQUIREMENTS_VERSION_V5 as V5
from utils.slide_capture_chart_paint import (
    CONTRIBUTION_TOLERANCE, PROBE_VERSION, PROBE_VERSION_V2, manifest_probe_version, validate_manifest,
)
from utils.slide_capture_chart_support import _rgb_nonzero, rgb_contribution

V1 = "svg-chart-native-alpha-dual-paint/v1"
V2 = "svg-chart-native-alpha-dual-paint/v2"


def _difference(*pixels, size=(4, 1)):
    image = Image.new("RGB", size)
    for index, pixel in enumerate(pixels):
        image.putpixel((index, 0), pixel)
    return image


def _pixels(mask):
    return [mask.getpixel((x, 0)) for x in range(mask.size[0])]


# --- published revision identities -------------------------------------------

def test_published_probe_revisions_and_tolerances_are_fixed():
    assert (PROBE_VERSION, PROBE_VERSION_V2) == (V1, V2)
    assert CONTRIBUTION_TOLERANCE == {V1: 0, V2: 1}
    assert PAINT_PROBE_CURRENT == V2
    assert PAINT_PROBE_SNAPSHOT_KEY == "native_chart_paint_probe"


# --- the contribution measurement --------------------------------------------

def test_v1_contribution_stays_exact_nonzero():
    # The measured Linux noise: one LSB in R and B only.
    difference = _difference((1, 0, 1), (0, 1, 0), (2, 0, 0), (0, 0, 0))
    assert _pixels(rgb_contribution(difference, CONTRIBUTION_TOLERANCE[V1])) == [255, 255, 255, 0]


def test_v2_ignores_one_lsb_but_keeps_two_or_more_in_any_channel():
    difference = _difference((1, 0, 1), (1, 1, 1), (0, 2, 0), (0, 0, 255))
    assert _pixels(rgb_contribution(difference, CONTRIBUTION_TOLERANCE[V2])) == [0, 0, 255, 255]


def test_tolerance_zero_is_byte_identical_to_the_v1_rule():
    import random
    generator = random.Random(5)
    image = Image.new("RGB", (64, 64))
    image.putdata([tuple(generator.choice((0, 0, 1, 2, 255)) for _ in range(3)) for _ in range(64 * 64)])
    assert rgb_contribution(image, 0).tobytes() == _rgb_nonzero(image).tobytes()
    # v2 is a subset of v1 on every image.
    assert not ImageChops.subtract(rgb_contribution(image, 1), rgb_contribution(image, 0)).getbbox()


@pytest.mark.parametrize("tolerance", [-1, 1.0, True, "1"])
def test_invalid_tolerance_is_rejected(tolerance):
    with pytest.raises(ValueError):
        rgb_contribution(_difference((1, 1, 1)), tolerance)


# --- manifest selection --------------------------------------------------------

def test_manifest_probe_selection_has_one_spelling_per_revision():
    assert manifest_probe_version({}) == V1
    assert manifest_probe_version({"paintProbe": V2}) == V2
    for value in (V1, "svg-chart-native-alpha-dual-paint/v3", None, 2):
        with pytest.raises(ValueError, match="chart_witness_manifest_probe_invalid"):
            manifest_probe_version({"paintProbe": value})


def _page():
    from tests.unit.test_svg_native_chart_retention_v5 import _page as page
    return page()


def test_manifest_without_pin_is_byte_identical_and_pin_adds_only_the_probe():
    page = _page()
    v1 = build_chart_witness_manifest(page, page["svg_content"], revision=V5)
    assert v1 is not None and "paintProbe" not in v1
    assert build_chart_witness_manifest(page, page["svg_content"], revision=V5, paint_probe=None) == v1
    v2 = build_chart_witness_manifest(page, page["svg_content"], revision=V5, paint_probe=V2)
    assert v2["paintProbe"] == V2
    assert {key: value for key, value in v2.items() if key not in {"paintProbe", "manifestDigest"}} == {
        key: value for key, value in v1.items() if key != "manifestDigest"}
    assert v2["manifestDigest"] != v1["manifestDigest"]
    validate_manifest(v1)
    validate_manifest(v2)
    assert chart_witness_render_kwargs(page, page["svg_content"], revision=V5, paint_probe=V1) == {}


def test_validate_manifest_rejects_an_unknown_probe():
    page = _page()
    manifest = build_chart_witness_manifest(page, page["svg_content"], revision=V5, paint_probe=V2)
    tampered = dict(manifest, paintProbe="svg-chart-native-alpha-dual-paint/v9")
    from utils.slide_capture_chart_paint import _digest
    tampered["manifestDigest"] = _digest({key: value for key, value in tampered.items() if key != "manifestDigest"})
    with pytest.raises(ValueError, match="chart_witness_manifest_probe_invalid"):
        validate_manifest(tampered)


# --- the admission pin and the published witness source ------------------------

def test_snapshot_pin_reads_only_the_published_v2_value():
    assert paint_probe(None) is None
    assert paint_probe({}) is None
    assert paint_probe({PAINT_PROBE_SNAPSHOT_KEY: V2}) == V2
    with pytest.raises(ValueError):
        paint_probe({PAINT_PROBE_SNAPSHOT_KEY: V1})


def test_witness_source_carries_the_pin_into_the_rebuilt_manifest():
    page = _page()
    svg = page["svg_content"]
    unpinned = witness_source(page, svg, revision=V5)
    assert set(unpinned) == {"schema", "requirementsRevision", "declarations"}
    assert witness_source(page, svg, revision=V5, paint_probe=None) == unpinned
    assert "paintProbe" not in verification_manifest({WITNESS_SOURCE_KEY: unpinned}, svg)
    pinned = witness_source(page, svg, revision=V5, paint_probe=V2)
    assert pinned == {**unpinned, "paintProbe": V2}
    assert verification_manifest({WITNESS_SOURCE_KEY: pinned}, svg) == build_chart_witness_manifest(
        page, svg, revision=V5, paint_probe=V2)
    for value in (V1, "svg-chart-native-alpha-dual-paint/v9"):
        assert verification_manifest({WITNESS_SOURCE_KEY: {**pinned, "paintProbe": value}}, svg) is None
    assert verification_manifest({WITNESS_SOURCE_KEY: {**unpinned, "other": 1}}, svg) is None


def test_publication_pins_the_witness_source_only_for_a_pinned_snapshot():
    from services.generation_core.drivers.svg.publish import svg_slide_content
    from tests.unit.test_svg_native_chart_retention_v5 import SOURCE
    page = _page()
    plain = svg_slide_content(deepcopy(page), role="content", source=SOURCE, pt_per_px=.75, revision=V5)
    pinned = svg_slide_content(deepcopy(page), role="content", source=SOURCE, pt_per_px=.75, revision=V5,
                               paint_probe=V2)
    assert "paintProbe" not in plain[WITNESS_SOURCE_KEY]
    assert pinned[WITNESS_SOURCE_KEY] == {**plain[WITNESS_SOURCE_KEY], "paintProbe": V2}


@pytest.mark.parametrize("v5", [False, True])
def test_fresh_admission_pins_probe_v2_only_with_v5(monkeypatch, v5):
    from models.generate_presentation_request import GeneratePresentationRequest
    from services.svg_generation_admission import pin_svg_style
    if v5:
        monkeypatch.setenv("SVG_NATIVE_CHART_INTEGRITY_V5", "on")
    else:
        monkeypatch.delenv("SVG_NATIVE_CHART_INTEGRITY_V5", raising=False)
    snapshot = pin_svg_style(GeneratePresentationRequest(content="deck", strategy="svg"))
    if v5:
        assert snapshot["native_requirements_revision"] == V5
        assert snapshot[PAINT_PROBE_SNAPSHOT_KEY] == V2
    else:
        assert PAINT_PROBE_SNAPSHOT_KEY not in snapshot


# --- the pure validator binds the proof to the selected revision ---------------

def _validated(manifest_probe, proof_probe):
    from tests.unit.test_svg_chart_content_paint import (
        _fixture, _proof, _seal, _with_direct_graph, validate_chart_content_paint,
    )
    manifest, quality = _with_direct_graph(*_fixture())
    if manifest_probe is not None:
        manifest["paintProbe"] = manifest_probe
    _proof(quality)["probeVersion"] = proof_probe
    _seal(manifest, quality)
    return validate_chart_content_paint(manifest, quality)


@pytest.mark.parametrize("manifest_probe,proof_probe,reason", [
    (None, V1, None), (V2, V2, None),
    (None, V2, "chart_content_paint_proof_schema_invalid"),
    (V2, V1, "chart_content_paint_proof_schema_invalid"),
    (V1, V1, "chart_content_paint_manifest_probe_invalid"),
])
def test_validator_requires_the_proof_of_the_selected_revision(manifest_probe, proof_probe, reason):
    result = _validated(manifest_probe, proof_probe)
    assert result["passed"] is (reason is None), result
    if reason is not None:
        assert result["reason"] == reason
