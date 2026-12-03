"""Font contracts, including an opt-in offline seam with owner-admitted inputs.

SVG_SOURCE_FONT_SEAM_DIRECTORY points to captured job, source and template
material JSON. No database, provider, renderer process or Office is started.
"""
import asyncio
from copy import deepcopy
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest

from services.svg_templates.frame_fonts import build_font_manifest, bundled_font_assets
from services.svg_templates.selection_material import template_package
from services.svg_templates.source_restyle import bind_registered_source_fonts
from utils.hashing import canonical_json_digest
from utils.svg_template_fonts import FONT_DIGEST, FONT_FAMILY, source_font_profile, trusted_font_marker


def _seal_selection(selection):
    selection["digest"] = canonical_json_digest({k: v for k, v in selection.items() if k != "digest"})


def _source_only():
    return {"source_template": {"fonts": {
        role: {"family": FONT_FAMILY, "digest": FONT_DIGEST, "weight": weight, "size": 24}
        for role, weight in (("heading", 700), ("body", 400), ("table", 400))}}}


def _registered():
    manifest = build_font_manifest(bundled_font_assets()).model_dump(mode="json")
    family = manifest["assets"][0]["family"]
    selection = {"schema_version": "svg-template-selection/v1", "mode": "template-redesign",
                 "template_pin": {"templateId": "fixture", "revision": 1, "digest": "sha256:fixture"},
                 "package": {"font_manifest": manifest}, "adaptations": {}}
    _seal_selection(selection)
    snapshot = _source_only()
    snapshot.update(svg_template=selection, tokens={"heading_font": family, "body_font": family},
                    source_template_binding={"version": "svg-source-registered-template/v1",
                        "templatePin": deepcopy(selection["template_pin"]), "selectionDigest": selection["digest"]})
    bind_registered_source_fonts(snapshot)
    return snapshot


def _boundaries(snapshot):
    original = deepcopy(snapshot)
    profile = source_font_profile(snapshot)
    assert profile == "svg-user-template-fonts/v1|" + template_package(
        snapshot["svg_template"])["font_manifest"]["digest"]
    assert snapshot == original
    negatives = 0
    for role in ("heading", "body", "table"):
        for key, value in (("family", "Unregistered font"), ("weight", 1), ("digest", "sha256:" + "0" * 64)):
            changed = deepcopy(snapshot)
            changed["source_template"]["fonts"][role][key] = value
            with pytest.raises(ValueError, match="svg_template_font_snapshot_invalid"):
                source_font_profile(changed)
            negatives += 1
    for key in ("templatePin", "selectionDigest", "version"):
        changed = deepcopy(snapshot)
        changed["source_template_binding"][key] = "changed"
        with pytest.raises(ValueError, match="svg_source_template_binding_mismatch"):
            source_font_profile(changed)
        negatives += 1
    changed = deepcopy(snapshot)
    changed["svg_template"]["mode"] = "style-only"
    with pytest.raises(ValueError, match="svg_template_execution_snapshot_invalid"):
        source_font_profile(changed)
    negatives += 1
    for key in ("svg_template", "source_template_binding"):
        changed = deepcopy(snapshot)
        changed.pop(key)
        with pytest.raises(ValueError, match="svg_source_template_binding_mismatch"):
            source_font_profile(changed)
        negatives += 1
    plain = _source_only()
    assert source_font_profile(plain) == trusted_font_marker()
    plain["source_template"]["fonts"] = deepcopy(snapshot["source_template"]["fonts"])
    with pytest.raises(ValueError, match="svg_template_font_snapshot_invalid"):
        source_font_profile(plain)
    return negatives + 1


def test_registered_and_source_only_font_identity():
    snapshot = _registered()
    assert _boundaries(snapshot) == 16
    # Re-sealing the manifest and selection cannot authorize changed font bytes.
    changed = deepcopy(snapshot)
    manifest = changed["svg_template"]["package"]["font_manifest"]
    manifest["assets"][0]["data_base64"] = "AAAA"
    from models.svg_template_frame import SvgTemplateFontManifest
    from services.svg_templates.frame_fonts import artifact_digest
    manifest["digest"] = artifact_digest(SvgTemplateFontManifest.model_validate(manifest))
    _seal_selection(changed["svg_template"])
    changed["source_template_binding"]["selectionDigest"] = changed["svg_template"]["digest"]
    with pytest.raises(ValueError, match="svg_template_font_digest_mismatch"):
        source_font_profile(changed)


def test_actual_registered_source_prepare(monkeypatch):
    directory = os.getenv("SVG_SOURCE_FONT_SEAM_DIRECTORY")
    if not directory:
        pytest.skip("Owner-admitted actual inputs were not supplied")
    directory = Path(directory)
    def read(name):
        return json.loads((directory / name).read_text(encoding="utf-8-sig"))

    from models.document_canvas import DocumentCanvasMetadata
    from models.generate_presentation_request import SvgTemplatePinInput
    from models.presentation_outline_model import PresentationOutlineModel, SlideOutlineModel
    from services.source_content.contracts import SourceContentManifest, SourceContentManifestPin
    from services.source_content.outline import SourceDocumentOutlineBuilder
    from services.source_content.pipeline import prepare_source_content_svg_reflow
    from services import svg_presentation_prepare as prepare, svg_presentation_service as facade
    from services.svg_templates.selection_material import _remember, material_key

    captured = read("ax-actual-job-snapshot.json")
    payload = captured["request_payload"]
    source = read("ax-admitted-source-manifest.json")
    snapshot = deepcopy(payload["_internal_svg_style_snapshot"])
    source_before, snapshot_before = canonical_json_digest(source), deepcopy(snapshot)
    manifest = SourceContentManifest.model_validate({
        **source, "ownerId": payload["_internal_svg_source_binding"]["ownerId"]})
    locked = SourceDocumentOutlineBuilder().build(manifest=manifest,
        manifest_pin=SourceContentManifestPin(manifest_id=manifest.manifest_id, digest=manifest.manifest_digest),
        include_tables=True)
    request = SimpleNamespace(**payload)
    request.svg_template_pin = SvgTemplatePinInput.model_validate(payload["svg_template_pin"])
    request.content_policy = SimpleNamespace(**payload["content_policy"])
    request._source_content_manifest = manifest
    request._source_document_outline = locked
    request._svg_source_binding = payload["_internal_svg_source_binding"]
    request._svg_style_snapshot = snapshot
    request._svg_template_selection = snapshot["svg_template"]
    request._document_canvas = DocumentCanvasMetadata.model_validate(payload["_internal_authored_canvas"])
    request._source_content_authored_reflow = False
    request.aspect_ratio = "16:9"
    prepare_source_content_svg_reflow(request)
    outline = PresentationOutlineModel(slides=[
        SlideOutlineModel(content=content) for content in request.slides_markdown])
    selection = snapshot["svg_template"]
    package = read("cj-template-version.json")["package"]
    adaptations = read("cj-resolved-selection-material.json")["adaptations"]
    if isinstance(adaptations, list):
        adaptations = {row["frame_id"]: row.get("payload", row.get("adaptation")) for row in adaptations}
    assert material_key({**selection, "package": package, "adaptations": adaptations}) == selection["material_key"]
    _remember(selection["material_key"], package, adaptations)
    negatives = _boundaries(snapshot)
    job = SimpleNamespace(id=UUID(captured["id"]), presentation_id=UUID(payload["presentation_id"]),
        workspace_operation_id=uuid4(), attempt_token="offline-seam", attempt_number=1,
        request_payload=payload, svg_style_snapshot=snapshot, authored_outline=captured["authored_outline"])
    saved = {}

    class Session:
        async def __aenter__(self): return self
        async def __aexit__(self, *_): pass
        async def scalar(self, *_): return None
        async def scalars(self, *_): return []
        async def commit(self): pass
        def add(self, *_): pass

    async def checkpoint(_job, index, *, payload=None):
        if payload is not None:
            saved[index] = deepcopy(payload)
        return deepcopy(saved.get(index, {}))

    async def runtime_profile(_session, _job, profile):
        return profile, None

    monkeypatch.setattr(facade, "async_session_maker", Session)
    monkeypatch.setattr(facade, "owned_job", AsyncMock(return_value=job))
    initialized = AsyncMock()
    monkeypatch.setattr(facade, "initialize_checkpoints", initialized)
    monkeypatch.setattr(facade, "_checkpoint", checkpoint)
    # Only external image/artifact storage and runtime sampling are substituted.
    # Admission, style pin, template preflight, source pages, font validation,
    # input serialization, visual intents and checkpoint font binding stay real.
    monkeypatch.setattr("services.authored_source_images.collect_source_image_candidates", AsyncMock(return_value=[]))
    monkeypatch.setattr("services.artifact_store.configured_public_artifact_service", lambda: object())
    monkeypatch.setattr("services.svg_generation_assets.publication_context",
                        AsyncMock(return_value=(object(), 1)))
    monkeypatch.setattr("services.svg_generation_assets.prepare_source_manifest", AsyncMock(
        return_value=(SimpleNamespace(slots=[], offered_pages=[], digest="sha256:offline-assets"),
                      {"ref": "offline-artifact-storage"})))
    monkeypatch.setattr("services.svg_timeout_repurchase.sample_completion_runtime_profile", runtime_profile)
    ctx = asyncio.run(prepare._prepare_generation(request, job.presentation_id, outline, Session(), job))
    expected_count = len(manifest.units)
    assert ctx.count == len(ctx.source_units) == len(ctx.roles) == len(ctx.manifests) == expected_count
    assert initialized.await_args.kwargs["roles"] == ctx.roles
    assert saved[0]["source_font_profile"] == ctx.source_font_profile == source_font_profile(snapshot)
    assert len(saved[0]["deck_visual_intents"]) == expected_count
    assert snapshot == snapshot_before and canonical_json_digest(source) == source_before

    # Offline consumers of the exact font manifest; no Chromium process.
    from services.svg_renderer import svg_preview_html, template_manifest_font_css
    roles = snapshot["source_template"]["fonts"]
    text = "".join(f'<text x="10" y="{30 + index * 30}" font-family="{spec["family"]}" '
                   f'font-weight="{spec["weight"]}" font-size="20" fill="#000000">Source text</text>'
                   for index, spec in enumerate(roles.values()))
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="896" viewBox="0 0 1280 896">{text}</svg>'
    wrapper = svg_preview_html(svg, width=1280, height=896, font_manifest=package["font_manifest"])
    assert ctx.source_font_profile in wrapper
    assert "@font-face" in template_manifest_font_css(package["font_manifest"], svg)
    with pytest.raises(ValueError, match="svg_template_font_profile_conflict"):
        svg_preview_html(svg, font_manifest=package["font_manifest"], source_font_profile=ctx.source_font_profile)

    from services.generation_core.drivers.svg import terminal
    async def render_placeholder(svg, **kwargs):
        assert kwargs["source_font_profile"] == trusted_font_marker()
        svg_preview_html(svg, width=kwargs["width"], height=kwargs["height"],
                         source_font_profile=kwargs["source_font_profile"])
        return object()
    monkeypatch.setattr("services.svg_renderer.render_svg_with_metrics", render_placeholder)
    monkeypatch.setattr(terminal, "_publish_substitute", AsyncMock(return_value="offline-placeholder"))
    assert asyncio.run(terminal._placeholder(ctx=ctx, request=request, index=0, content="Title",
        payload={}, error=SimpleNamespace(code="offline"), job=job, checkpoint=checkpoint,
        write_png=lambda _: None)) == "offline-placeholder"

    # A retry cannot overwrite a previously frozen, different font identity.
    saved[0] = {"source_font_profile": trusted_font_marker()}
    with pytest.raises(ValueError, match="svg_source_font_binding_mismatch"):
        asyncio.run(prepare._prepare_generation(request, job.presentation_id, outline, Session(), job))
    result = {"status": "passed", "source_units": expected_count, "prepare_returned": True,
        "frozen_snapshot_unchanged": True, "source_manifest_unchanged": True,
        "negative_font_binding_cases": negatives + 2, "registered_manifest_preview": True,
        "source_only_placeholder_preview": True, "checkpoint_font_binding": True,
        "external_dependencies_stubbed": ["database", "image_artifact_storage", "runtime_sampling",
                                         "placeholder_render_and_publication"],
        "runtime_server_browser_office_jobs": False}
    (directory / "registered-source-font-prepare-check.json").write_text(
        json.dumps(result, indent=2), encoding="utf-8")
