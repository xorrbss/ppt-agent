"""A review that cannot compare a frame names the cause; a template preview falls back to its frame render."""
import asyncio
import base64
import uuid
from io import BytesIO
from types import SimpleNamespace as NS

import pytest
from PIL import Image

from services.svg_templates import source_review, storage


def test_registration_preserves_only_blocked_source_review_diagnostics():
    from services.svg_templates.registration import _blocked_review_reason

    frame = NS(frame_id="frame", digest="binding", font_manifest=NS(digest="fonts"))
    package = NS(frames=[frame])
    entry = {"frame_id": frame.frame_id, "frame_digest": frame.digest,
             "font_manifest_digest": frame.font_manifest.digest, "status": "blocked",
             "reason": "svg_template_powerpoint_busy"}
    blocked = {"status": "blocked", "reason": "svg_template_review_render_unavailable", "frames": [entry]}
    assert _blocked_review_reason(blocked, package, {}) == entry["reason"]
    for invalid in ({"frames": [entry]}, {**blocked, "digest": "tampered"},
                    {**blocked, "frames": [{**entry, "frame_digest": "changed"}]},
                    {**blocked, "frames": [{**entry, "status": "approved"}]}):
        with pytest.raises(ValueError, match="svg_template_review_evidence_mismatch"):
            _blocked_review_reason(invalid, package, {})

    package.frames.append(NS(frame_id="other"))
    conflict = {"status": "blocked", "reason": "svg_template_review_environment_changed", "frames": []}
    assert _blocked_review_reason(conflict, package, {}) == conflict["reason"]


def _png(color=(10, 20, 30)):
    buffer = BytesIO()
    Image.new("RGB", (16, 9), color).save(buffer, format="PNG")
    return buffer.getvalue()


def _element(kind, layer):
    rect = NS(x=0, y=0, width=8, height=4, model_dump=lambda mode="json": {"x": 0, "y": 0, "width": 8, "height": 4})
    return NS(element_id=f"{kind}-{layer}", kind=kind, layer=layer, bounds=rect)


def test_frame_with_only_background_shapes_cannot_be_compared():
    frame = NS(elements=[_element("rect", "background")])
    with pytest.raises(ValueError, match="svg_template_review_no_fixed_region"):
        source_review._compare_fixed_regions(_png(), _png(), frame)


def test_background_picture_alone_is_compared():
    frame = NS(elements=[_element("rect", "background"), _element("image", "background")])
    result = source_review._compare_fixed_regions(_png(), _png(), frame)
    assert [r["element_id"] for r in result["regions"]] == ["image-background"]


def test_blocking_cause_is_named_instead_of_the_comparison_failure():
    blocked = NS(reason_code="svg_template_font_unavailable", severity="blocked")
    review = NS(reason_code="source_render_review_required", severity="review-required")
    frame = NS(issues=[review, blocked])
    for code in ("svg_template_review_no_fixed_region", "svg_template_review_render_unavailable",
                 "svg_template_font_unavailable"):
        assert source_review._blocking_cause(frame, code) == "svg_template_font_unavailable"
    # A specific, unrelated failure keeps its own code; so does a frame without a blocked issue.
    assert source_review._blocking_cause(frame, "svg_template_libreoffice_render_failed") == "svg_template_libreoffice_render_failed"
    assert source_review._blocking_cause(NS(issues=[review]), "svg_template_review_no_fixed_region") == "svg_template_review_no_fixed_region"


class _Service:
    def __init__(self, payload, kind="image-derivative", media_type="image/png"):
        self.payload, self.kind, self.media_type = payload, kind, media_type
        self.resolved = []

    async def resolve_ref(self, session, **kwargs):
        self.resolved.append(kwargs)
        return NS(kind=self.kind, media_type=self.media_type)

    async def read_verified_ref_bytes(self, ref, max_bytes):
        return self.payload, None


def _version(frame_ids):
    return NS(review_evidence={"frames": [{"frame_id": fid, "frame_image_ref":
        {"artifact_id": str(uuid.uuid4()), "sha256": "a" * 64}} for fid in frame_ids]})


def test_preview_falls_back_to_the_cover_frame_render(monkeypatch):
    monkeypatch.setattr(storage, "configured_public_artifact_service", lambda: _Service(b"cover-bytes"))
    monkeypatch.setattr("services.svg_templates.catalog.principal", lambda: ("o", "t"))
    material = {"package": {"frames": [{"frame_id": "f6", "role": "body"}, {"frame_id": "f1", "role": "cover"}]}}
    assert asyncio.run(storage.template_frame_preview(None, _version(["f6", "f1"]), material)) == b"cover-bytes"


@pytest.mark.parametrize("representative", ["f6", None])
def test_preview_uses_immutable_representative_and_keeps_legacy_cover_choice(monkeypatch, representative):
    service = _Service(_png())
    monkeypatch.setattr(storage, "configured_public_artifact_service", lambda: service)
    monkeypatch.setattr("services.svg_templates.catalog.principal", lambda: ("o", "t"))
    version = _version(["f6", "f1"])
    if representative is not None:
        version.review_evidence["representative_frame_id"] = representative
    material = {"package": {"frames": [{"frame_id": "f6", "role": "body"}, {"frame_id": "f1", "role": "cover"}]}}
    assert asyncio.run(storage.template_frame_preview(None, version, material)) == service.payload
    chosen = representative or "f1"
    expected = next(item["frame_image_ref"] for item in version.review_evidence["frames"] if item["frame_id"] == chosen)
    assert len(service.resolved) == 1
    assert str(service.resolved[0]["artifact_id"]) == expected["artifact_id"]
    assert service.resolved[0]["expected_digest"] == expected["sha256"]


def test_preview_is_unavailable_without_a_retained_frame_render(monkeypatch):
    monkeypatch.setattr(storage, "configured_public_artifact_service", lambda: _Service(b"x", kind="source-manifest"))
    monkeypatch.setattr("services.svg_templates.catalog.principal", lambda: ("o", "t"))
    material = {"package": {"frames": [{"frame_id": "f1", "role": "cover"}]}}
    assert asyncio.run(storage.template_frame_preview(None, _version(["f1"]), material)) is None
    assert asyncio.run(storage.template_frame_preview(None, NS(review_evidence=None), material)) is None


@pytest.mark.parametrize("has_frame,has_reference", [(True, True), (False, True), (False, False)])
def test_catalogue_preview_prefers_approved_frame_over_style_reference(monkeypatch, has_frame, has_reference):
    from fastapi import HTTPException
    from api.v1.ppt.endpoints import svg_templates

    template_id = uuid.uuid4()
    version = _version(["cover"] if has_frame else [])
    approved = _png()
    reference = _png((255, 255, 255))
    material = {
        "package": {"frames": [{"frame_id": "cover", "role": "cover"}]},
        "style_projection": {"references": {"content": [
            {"data_url": "data:image/png;base64," + base64.b64encode(reference).decode("ascii")}
        ] if has_reference else []}},
    }

    async def get_template(*args):
        return NS(id=template_id)

    async def scalar(*args):
        return version

    async def load_material(*args):
        return material

    monkeypatch.setattr(svg_templates, "get_template", get_template)
    monkeypatch.setattr(svg_templates, "scoped", lambda model: [])
    monkeypatch.setattr(storage, "load_material", load_material)
    monkeypatch.setattr(storage, "configured_public_artifact_service", lambda: _Service(approved))
    monkeypatch.setattr("services.svg_templates.catalog.principal", lambda: ("o", "t"))
    if not has_frame and not has_reference:
        with pytest.raises(HTTPException) as caught:
            asyncio.run(svg_templates.preview(template_id, 1, session=NS(scalar=scalar)))
        assert caught.value.status_code == 404
        assert caught.value.detail == "svg_template_preview_unavailable"
        return
    response = asyncio.run(svg_templates.preview(template_id, 1, session=NS(scalar=scalar)))
    assert response.body == (approved if has_frame else reference)
    assert response.media_type == "image/png"
    assert response.headers["cache-control"] == "private, max-age=300"
