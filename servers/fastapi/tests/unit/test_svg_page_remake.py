"""SVG publication validates canonical measurement without weakening the CAS."""
import asyncio
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
import uuid

import pytest
from sqlalchemy.dialects import sqlite

from models.sql.slide import SlideModel
from services import svg_page_remake as remake
from services.page_remake_core import (
    AuthoredPageRemakeError, PREVIEW_KIND, _canonical_digest, authored_page_source_digest,
)
from services.svg_contract import source_digest
from utils.hashing import sha256_hex


def _body_edit_harness(monkeypatch, *, empty_assets=False, ordinary_assets=False):
    from models.sql.presentation_version import PresentationVersionModel
    from services import svg_chat_body_edit as edit
    from services.svg_contract import finalize_svg
    from services.workspace_operation_principal import PRINCIPAL_TENANT_PAYLOAD_KEY
    owner, presentation_id, operation_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    snapshot = {"tokens": {"primary": "#2563EB"}}
    contract = {"source-slot-photo": {"required": True, "allowOmit": False}} if ordinary_assets else None
    source = "# Frozen title\nOld fact\nRetained fact"
    def body(lines):
        from xml.sax.saxutils import escape
        return ('<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="720" viewBox="0 0 1280 720">'
                + ''.join(f'<text x="60" y="{100 + i * 70}" font-size="32" font-family="Pretendard" fill="#111111">{escape(line)}</text>'
                          for i, line in enumerate(lines))
                + ('<image href="source-slot-photo" x="800" y="180" width="240" height="160" '
                   'preserveAspectRatio="xMidYMid meet"/>' if ordinary_assets else '') + '</svg>')
    svg = finalize_svg(body(["Frozen title", "Old fact", "Retained fact"]), index=0, n=1,
                       style_snapshot=snapshot, source_manifest=contract)
    target = SlideModel(presentation=presentation_id, owner_id=owner, index=0,
        layout_group="svg", layout="svg:content", source_format="svg", svg_content=svg,
        content={"source": source, "svgReceipt": {}}, properties={"image": "old.png"})
    if empty_assets or ordinary_assets:
        target.content["svgAssetManifest"] = {"sourcePageIndex": 0, "old": True}
    deck = SimpleNamespace(id=presentation_id, owner_id=owner, revision=3,
        theme={"svg": {"styleSnapshot": snapshot}}, outlines={"slides": [{"content": source}]},
        instructions=None, is_svg=lambda: True)
    operation = SimpleNamespace(id=operation_id, presentation_id=presentation_id, owner_id=owner, kind="slide.edit",
        state="running", expected_revision=3, attempt_token="attempt", fencing_token=7,
        request_payload={PRINCIPAL_TENANT_PAYLOAD_KEY: "tenant", "context": {
            "scope": "current", "slide_indices": [0], "slide_id": str(target.id),
            "current_slide_id": str(target.id), "current_slide": 0, "slide_index": 0}})
    versions = []
    async def scalars(statement):
        if statement.column_descriptions[0]["entity"] is PresentationVersionModel:
            return []  # No expired versions in this turn.
        return [target]
    session = SimpleNamespace(info={}, scalar=AsyncMock(return_value=operation),
        get=AsyncMock(return_value=deck), scalars=scalars, add=versions.append, versions=versions,
        refresh=AsyncMock(), add_all=lambda _rows: None)
    monkeypatch.setattr("utils.owner_context.get_current_owner_id", lambda: owner)
    monkeypatch.setattr("utils.owner_context.get_current_tenant_id", lambda: "tenant")
    monkeypatch.setattr("services.compatibility_migration.runtime.require_svg_mutation_evidence", AsyncMock())
    assets = (SimpleNamespace(slots=()), SimpleNamespace(placements=()), svg) if empty_assets else None
    if ordinary_assets:
        target.content["svgAssetManifest"]["sourcePageIndex"] = 5
        # Pointers and descriptions stay in the owned manifest, outside the tool projection.
        slot = SimpleNamespace(slot_id="source-slot-photo", source_asset_id="PRIVATE_POINTER",
            semantic_description="PRIVATE_SOURCE", policy=SimpleNamespace(
                kind="mandatory", required=True, allow_omit=False))
        other = SimpleNamespace(slot_id="source-slot-other-page", policy=slot.policy)
        assets = (SimpleNamespace(slots=(slot, other), offered_pages=(
            SimpleNamespace(page_index=5, slot_ids=(slot.slot_id,)),
            SimpleNamespace(page_index=1, slot_ids=(other.slot_id,)))),
            SimpleNamespace(placements=(SimpleNamespace(slot_id=slot.slot_id),)), svg)
    monkeypatch.setattr("services.svg_document_mutations.read_svg_slide_assets", AsyncMock(return_value=assets))
    monkeypatch.setattr("services.svg_document_mutations.rebound_placement", Mock(
        return_value=assets[1] if assets else None))
    materialize = AsyncMock(side_effect=lambda _s, _p, svg, *args, **kwargs:
        svg.replace('href="source-slot-photo"', 'href="data:image/png;base64,OWNED"') if ordinary_assets else svg)
    monkeypatch.setattr("services.svg_document_mutations.materialize_rebound_svg", materialize)
    rebind = AsyncMock(return_value=({"rebound": True}, svg))
    monkeypatch.setattr("services.svg_document_mutations.rebind_svg_assets", rebind)
    import xml.etree.ElementTree as ET
    async def measured(svg, **kwargs):
        visible = "".join("".join(ET.fromstring(svg).itertext()).split())
        missing = [literal for literal in kwargs["required_text"] if "".join(literal.split()) not in visible]
        return SimpleNamespace(png=b"measured", quality={"source_digest": source_digest(svg),
            "passed": not missing, "measurement_complete": True,
            "failures": [{"kind": "required_text_missing"}] if missing else []})
    capture = AsyncMock(side_effect=measured)
    monkeypatch.setattr(remake, "render_svg_with_metrics", capture)
    monkeypatch.setattr("services.slide_image_sets._save_slide_pngs", lambda *_args: ["new.png"])
    monkeypatch.setattr("services.svg_presentation_checkpoint._write_png", lambda png: {
        "png_sha256": sha256_hex(png), "png_path": "measured.png"})
    kwargs = dict(presentation_id=presentation_id, index=0, operation_id=operation_id, expected_revision=3)
    return edit, session, deck, target, operation, body, kwargs, capture, rebind


@pytest.mark.parametrize("facts", [
    ["Old fact", "Retained fact", "Explicit assumption: within one minute"],
    ["Revised fact", "Retained fact"], ["Retained fact"],
])
@pytest.mark.parametrize("asset_kind", ["empty", "ordinary", "ordinary_retry"])
def test_chat_svg_body_edit_prepares_generic_source_and_finalizes_once(monkeypatch, facts, asset_kind):
    edit, session, deck, target, op, body, args, capture, rebind = _body_edit_harness(monkeypatch,
        empty_assets=asset_kind == "empty", ordinary_assets=asset_kind != "empty")
    # A pinned snapshot is never replaced by a current catalogue/default after a rejected attempt.
    deck.theme["svg"]["styleSnapshot"]["template_pin"] = {"version_id": "frozen-version"}
    snapshot_before = deepcopy(deck.theme)
    original = deepcopy(target.content)
    read = asyncio.run(edit.read_svg_body_edit(session, **args))
    proposed = "# Frozen title\n" + "\n".join(facts)
    if asset_kind == "ordinary_retry":
        with pytest.raises(edit.SvgBodyEditValidationError):
            asyncio.run(edit.prepare_svg_body_edit(session, **args,
                expected_source_digest=read["source_digest"], proposed_source=proposed,
                candidate_svg=body(["Frozen title", "Invalid replacement"])))
        assert not session.info.get(edit._PENDING)
    result = asyncio.run(edit.prepare_svg_body_edit(session, **args,
        expected_source_digest=read["source_digest"], proposed_source=proposed,
        candidate_svg=body(["Frozen title", *facts]).replace('x="800"', 'x="820"')))
    assert result["saved"] is True and result["pending"] is True
    assert target.content == original and deck.outlines["slides"][0]["content"] == original["source"]
    assert not session.versions
    rebind.assert_not_awaited()
    assert capture.await_args.kwargs["required_text"] == ["Frozen title", *facts]
    assert read["image_assets"] == ({"source-slot-photo": {"required": True, "allowOmit": False}}
                                    if asset_kind != "empty" else {})
    assert "PRIVATE" not in str(read) and "source-slot-other-page" not in str(read)
    if asset_kind != "empty":
        from services import svg_document_mutations as mutations
        assert mutations.rebound_placement.call_args.kwargs["page_index"] == 5
        assert mutations.materialize_rebound_svg.await_args.args[5] == 5
        assert 'href="data:image/png;base64,OWNED"' in capture.await_args.kwargs["materialized_svg"]
        assert 'x="820"' in capture.await_args.kwargs["materialized_svg"]
    asyncio.run(edit.finalize_svg_body_edits(session, operation_id=op.id, attempt_token=op.attempt_token, expected_revision=3))
    assert target.content["source"] == deck.outlines["slides"][0]["content"] == proposed
    assert target.content["svgReceipt"]["quality"]["source_digest"] == source_digest(target.svg_content)
    assert target.content["svgReceipt"]["bodyEdit"]["baseline_digest"] == read["source_digest"]
    assert target.content["svgAssetManifest"] == {"rebound": True}
    assert rebind.await_count == 1
    assert deck.theme == snapshot_before
    assert rebind.await_args.kwargs["expected_revision"] == 3
    assert rebind.await_args.kwargs["attempt_token"] == op.attempt_token
    assert rebind.await_args.kwargs["page_index"] == 0
    assert asyncio.run(edit.finalize_svg_body_edits(session, operation_id=op.id, attempt_token=op.attempt_token, expected_revision=3)) == []
    assert len(session.versions) == 1
    version = session.versions[0]
    assert version.presentation_id == deck.id and len(version.slides) == 1
    assert version.slides[0]["id"] == str(target.id)
    assert version.slides[0]["content"] == original
    assert version.slides[0]["_outlines"]["slides"][0]["content"] == original["source"]


@pytest.mark.parametrize("refusal", ["tamper", "stale", "fence", "visibility", "header", "scope", "pin",
    "image_url", "image_slot", "image_drop", "source_preservation", "common_header"])
def test_chat_svg_body_edit_refuses_invalid_candidate_without_publication(monkeypatch, refusal):
    edit, session, deck, target, op, body, args, capture, rebind = _body_edit_harness(monkeypatch,
        ordinary_assets=refusal.startswith("image_"))
    original_svg, original_source = target.svg_content, target.content["source"]
    proposed = "# Frozen title\nRevised fact\nRetained fact"
    candidate = body(["Frozen title", "Revised fact", "Retained fact"])
    if refusal == "visibility":
        candidate = body(["Frozen title", "Retained fact"])
    if refusal == "header":
        proposed = proposed.replace("Frozen title", "Changed title")
    if refusal == "scope":
        op.request_payload["context"]["slide_indices"] = [1]
    if refusal == "source_preservation":
        deck.theme["svg"]["sourcePreservation"] = {}
    if refusal == "common_header":
        deck.theme["svg"]["styleSnapshot"]["common_header"] = {}
    if refusal == "image_url":
        candidate = candidate.replace("source-slot-photo", "https://example.invalid/foreign.png")
    if refusal == "image_slot":
        candidate = candidate.replace("source-slot-photo", "source-slot-other-page")
    if refusal == "image_drop":
        candidate = candidate[:candidate.index("<image")] + "</svg>"
    async def run():
        await edit.prepare_svg_body_edit(session, **args, expected_source_digest=authored_page_source_digest(target),
            proposed_source=proposed, candidate_svg=candidate)
        pending = next(iter(session.info[edit._PENDING].values()))
        if refusal == "tamper":
            pending.content["source"] = "tampered"
        elif refusal == "stale":
            target.properties = {"image": "concurrent.png"}
        elif refusal == "fence":
            op.attempt_token = "takeover"
        elif refusal == "pin":
            deck.theme["svg"]["styleSnapshot"]["template_pin"] = {"version_id": "different-version"}
        await edit.finalize_svg_body_edits(session, operation_id=op.id, attempt_token="attempt", expected_revision=3)
    with pytest.raises(ValueError, match="svg_body_edit_|svg_local_edit_source_preservation_unsupported|"
                                         "svg_source_image_unknown_slot|svg_required_source_image_missing"):
        asyncio.run(run())
    assert target.svg_content == original_svg and target.content["source"] == original_source
    assert deck.outlines["slides"][0]["content"] == original_source
    rebind.assert_not_awaited()


@pytest.mark.parametrize("numbered_heading_delimiter,paint_delimiter", [
    (None, False), (".", False), (")", False), (".", True), (")", True)])
def test_exact_svg_text_tool_prepares_and_finalizes_without_provider_call(
        monkeypatch, numbered_heading_delimiter, paint_delimiter):
    from services.chat.tools import ChatTools
    edit, session, deck, target, op, _body, args, capture, rebind = _body_edit_harness(
        monkeypatch, ordinary_assets=True)
    def unexpected_provider_call(*_args, **_kwargs):
        pytest.fail("Exact text replacement must not invoke a provider client")
    monkeypatch.setattr("utils.llm_config.get_client", unexpected_provider_call)
    required_headings = []
    if numbered_heading_delimiter is not None:
        from services.svg_contract import finalize_svg

        heading_titles = ["Revenue: version v2.5!", "Margin 3.14%.", "Delivery (Q4)."]
        numbered_headings = [f"## {index}{numbered_heading_delimiter} {title}"
                             for index, title in enumerate(heading_titles, 1)]
        literal_headings = ["3.14 units", "v2.5 Release"]
        target.content["source"] += "\n" + "\n".join(
            [*numbered_headings, *(f"## {title}" for title in literal_headings)])
        deck.outlines["slides"][0]["content"] = target.content["source"]
        visible_headings = [text for index, title in enumerate(heading_titles, 1)
                            for text in (f"{index}{numbered_heading_delimiter}" if paint_delimiter else str(index), title)]
        target.svg_content = finalize_svg(
            _body(["Frozen title", "Old fact", "Retained fact", *visible_headings, *literal_headings]),
            index=0, n=1, style_snapshot=deck.theme["svg"]["styleSnapshot"],
            source_manifest={"source-slot-photo": {"required": True, "allowOmit": False}})
        required_headings = [text for index, title in enumerate(heading_titles, 1)
                             for text in (str(index), title)] + literal_headings
    target.content["svgReceipt"]["nativeObjects"] = {"declared": 0, "accepted": 0, "dropped": []}
    original_svg, original_source = target.svg_content, target.content["source"]
    registry = ChatTools(SimpleNamespace(sql_session=session, presentation_id=deck.id),
        driver_id="svg-v1", run_context=SimpleNamespace(run_id=op.id, expected_revision=3))
    read = asyncio.run(registry._get_svg_slide_body({"index": 0}))
    result = asyncio.run(registry._replace_svg_slide_text({"index": 0,
        "expectedSourceDigest": read["source_digest"], "oldText": "Old fact", "newText": "Revised fact"}))
    assert result["saved"] is True and result["pending"] is True
    assert target.svg_content == original_svg and target.content["source"] == original_source
    capture.assert_awaited_once()
    assert capture.await_args.kwargs["required_text"] == [
        "Frozen title", "Revised fact", "Retained fact", *required_headings]
    rebind.assert_not_awaited()
    asyncio.run(edit.finalize_svg_body_edits(session, operation_id=op.id,
        attempt_token=op.attempt_token, expected_revision=3))
    assert target.content["source"] == deck.outlines["slides"][0]["content"] == original_source.replace("Old fact", "Revised fact")
    assert target.content["svgReceipt"]["bodyEdit"]["baseline_digest"] == read["source_digest"]
    assert target.content["svgAssetManifest"] == {"rebound": True}
    rebind.assert_awaited_once()


def test_chat_svg_body_edit_context_freezes_header_and_only_rebinds_requirement(monkeypatch):
    from services import svg_chat_body_edit as edit
    from services.svg_templates import generation
    old = {"digest": "old", "content_digest": "old-source", "frame_id": "frame-1",
        "dynamic_values": {"title": "Title", "chapter_number": "2", "requirement_id": "REQ-01"},
        "source_body_evidence": [{"text": "private reference text"}]}
    new = {**deepcopy(old), "digest": "new", "content_digest": "new-source"}
    new["dynamic_values"]["requirement_id"] = "REQ-02"
    monkeypatch.setattr(generation, "template_page_context", lambda *args, **kwargs: deepcopy(new))
    assert edit._proposed_context({}, old, "new source", 1, 3) == new
    new["dynamic_values"]["chapter_number"] = "3"
    with pytest.raises(ValueError, match="svg_body_edit_frozen_header_changed"):
        edit._proposed_context({}, old, "new source", 1, 3)
    target = SimpleNamespace(id=uuid.uuid4(), index=1, html_content=None, svg_content="<svg/>",
        is_svg=lambda: True, content={"source": "current"}, properties={})
    monkeypatch.setattr(edit, "_load", AsyncMock(return_value=(None, None, None, target, {}, old, None)))
    read = asyncio.run(edit.read_svg_body_edit(None, presentation_id=None, index=1, operation_id=None, expected_revision=1))
    assert "source_body_evidence" not in read["template_context"]
    assert "private reference text" not in str(read)


def test_chat_svg_body_edit_real_source_quality_failure_has_closed_feedback(monkeypatch):
    """Exercise the real guard's return contract with proposed, not stored, source."""
    edit, session, deck, target, op, body, args, capture, rebind = _body_edit_harness(monkeypatch)
    proposed = "# Frozen title\nRevised fact\nRequired visible addition"
    actual_guard = remake._source_candidate_quality
    calls = []
    def recorded_guard(quality, svg, source):
        calls.append(source)
        quality["failures"].append({"kind": "private arbitrary failure text", "count": 10000,
                                    "missing_literals": ["PRIVATE SOURCE CONTENT"]})
        result = actual_guard(quality, svg, source)
        assert result == "svg_source_quality_failed"
        return result
    monkeypatch.setattr(remake, "_v7_source_profile", lambda _snapshot: True)
    monkeypatch.setattr(remake, "_source_candidate_quality", recorded_guard)
    with pytest.raises(edit.SvgBodyEditValidationError) as caught:
        asyncio.run(edit.prepare_svg_body_edit(session, **args,
            expected_source_digest=authored_page_source_digest(target), proposed_source=proposed,
            candidate_svg=body(["Frozen title", "Revised fact"])))
    error = caught.value
    assert calls == [proposed] and calls[0] != target.content["source"]
    assert str(error) == error.code == "svg_source_quality_failed"
    assert error.feedback["stage"] == "source_quality"
    assert error.feedback["reason_counts"] == {"other_quality_failure": 999, "required_text_missing": 1}
    assert set(error.feedback) == {"stage", "reason_counts", "repair_hint"}
    assert "PRIVATE" not in str(error.feedback) and "private arbitrary" not in str(error.feedback)
    assert not session.info.get(edit._PENDING)
    rebind.assert_not_awaited()


@pytest.mark.parametrize("stale", [False, True])
def test_chat_svg_body_edit_reader_only_returns_current_measured_body_words(stale):
    from services import svg_chat_body_edit as edit
    svg = ('<svg xmlns="http://www.w3.org/2000/svg"><text>Frozen header</text>'
           '<g id="svg-system-template-body"><text>Visible body</text><text>Hidden body</text>'
           '<text>Unmeasured body</text></g></svg>')
    def metric(qid, text, visible=True):
        return {"qid": qid, "has_owned_text": True, "css_visible": visible,
            "effective_opacity": 1, "font_loaded": True, "owned_text": text}
    metrics = {"fonts_ready": True, "source_digest": "wrapper",
        "elements": [metric("svg-1", "Frozen header"), metric("svg-3", "Visible body"),
                     metric("svg-4", "Hidden body", False)],
        "ordered_owned_text": [{"qid": "svg-1", "text": "Frozen header"},
            {"qid": "svg-3", "text": "Visible body"}, {"qid": "svg-4", "text": "Hidden body"},
            {"qid": "svg-5", "text": "Unmeasured body"}]}
    quality = {"passed": True, "measurement_complete": True, "wrapper_digest": "wrapper",
        "source_digest": source_digest("stale" if stale else svg), "browser_metrics": metrics}
    target = SimpleNamespace(svg_content=svg, content={"source": "Unrendered outline paraphrase",
        "svgReceipt": {"quality": quality}})
    result = edit._visible_body_wording(target)
    assert result == ({"visible_body_text": None, "visible_body_status": "measurement_unavailable"} if stale else
        {"visible_body_text": "Visible body", "visible_body_status": "measured_current_svg"})


@pytest.mark.parametrize("ordinary_assets", [False, True])
def test_chat_svg_body_edit_verified_template_body_protocol_and_header_paint_refusal(monkeypatch, tmp_path, ordinary_assets):
    """Use the real frame composer/publication proof, including its body paint gate."""
    import xml.etree.ElementTree as ET
    from services import svg_chat_body_edit as edit
    from services.svg_templates.frame import extract_template_package
    from services.svg_templates.frame_composition import adapt_frame
    from services.svg_templates.generation import (
        template_page_context, compose_template_page, apply_template_body_quality,
    )
    from services.svg_master_furniture import master_furniture_receipt
    from tests.unit.test_svg_template_header_slots import _deck
    from utils.hashing import canonical_json_digest

    package = extract_template_package(_deck(tmp_path / "body-edit-template.pptx"))
    frame = package.frames[0]
    adaptation = adapt_frame(frame, frame.source_canvas)
    selection = {"schema_version": "svg-template-selection/v1", "mode": "template-redesign",
        "package": package.model_dump(mode="json"), "frame_map": {"1": frame.frame_id},
        "adaptations": {frame.frame_id: adaptation.model_dump(mode="json")}}
    selection["digest"] = canonical_json_digest(selection)
    snapshot, source = {"svg_template": selection}, "# Frozen title"
    context = template_page_context(snapshot, 0, 1, source)
    box = frame.body_region
    x, y = box.x + 20, box.y + 20
    source_manifest = {"source-slot-photo": {"required": True, "allowOmit": False}} if ordinary_assets else None
    face = frame.font_manifest.assets[0]
    body = (f'<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="720" viewBox="0 0 1280 720">'
            f'<rect id="body-mark" x="{x}" y="{y}" width="180" height="50" fill="#334455"/>'
            f'<text id="body-label" x="{x + 5}" y="{y + 35}" font-family="{face.family}" '
            f'font-weight="{face.weight}" font-size="24" fill="#FFFFFF">Body wording</text>'
            + (f'<image id="body-photo" href="source-slot-photo" x="{x + 200}" y="{y + 80}" '
               'width="100" height="80" preserveAspectRatio="xMidYMid meet"/>' if ordinary_assets else '') + '</svg>')
    svg = compose_template_page(snapshot, body, context, source_manifest=source_manifest)

    def measured(svg, top):
        qids = {node.get("id"): f"svg-{i}" for i, node in enumerate(ET.fromstring(svg).iter())}
        result = {"passed": True, "measurement_complete": True, "source_digest": source_digest(svg),
            "browser_metrics": {"elements": [{"qid": qids["body-mark"], "tag": "rect", "css_visible": True,
                "effective_opacity": 1, "bbox": {"x": x, "y": top, "width": 180, "height": 50}},
                {"qid": qids["body-label"], "tag": "text", "css_visible": True, "effective_opacity": 1,
                 "has_owned_text": True, "owned_text": "Body wording",
                 "bbox": {"x": x + 5, "y": y + 10, "width": 150, "height": 25},
                 "text_fragments": [{"x": x + 5, "y": y + 10, "width": 150, "height": 25}]}]}}
        if ordinary_assets:
            result["browser_metrics"]["elements"].append({"qid": qids["body-photo"], "tag": "image",
                "css_visible": True, "effective_opacity": 1,
                "bbox": {"x": x + 200, "y": y + 80, "width": 100, "height": 80}})
        return result

    quality = measured(svg, y)
    apply_template_body_quality(quality, svg, snapshot, context)
    receipt = {"svg_template_page": context, "quality": quality,
        "system_furniture": master_furniture_receipt(svg, snapshot, index=0, n=1,
            width=1280, height=720, template_page_context=context, source_manifest=source_manifest)}
    target = SimpleNamespace(id=uuid.uuid4(), index=0, svg_content=svg, html_content=None,
        is_svg=lambda: True, properties={}, content={"source": source, "svgReceipt": receipt})
    stripped = edit._verified_template_body(snapshot, context, target, index=0, count=1,
                                            source_manifest=source_manifest)
    assert "svg-system-template-" not in stripped and "body-mark" in stripped
    assert "data:image" not in stripped
    assert compose_template_page(snapshot, stripped, context, source_manifest=source_manifest) == svg
    assets = None
    if ordinary_assets:
        target.content["svgAssetManifest"] = {"sourcePageIndex": 0}
        slot = SimpleNamespace(slot_id="source-slot-photo", policy=SimpleNamespace(
            kind="mandatory", required=True, allow_omit=False))
        assets = (SimpleNamespace(slots=(slot,), offered_pages=(
            SimpleNamespace(page_index=0, slot_ids=(slot.slot_id,)),)),
            SimpleNamespace(placements=(SimpleNamespace(slot_id=slot.slot_id),)), svg)
    monkeypatch.setattr(edit, "_load", AsyncMock(return_value=(None, None, [target], target, snapshot, context, assets)))
    read = asyncio.run(edit.read_svg_body_edit(None, presentation_id=None, index=0, operation_id=None, expected_revision=1))
    assert read["svg_scope"] == "template_body" and read["svg_content"] == stripped
    assert read["source_digest"] == authored_page_source_digest(target)
    assert read["image_assets"] == (source_manifest or {})

    # A model cannot submit the composed page/system frame as an editable body.
    with pytest.raises(ValueError):
        compose_template_page(snapshot, svg, context, source_manifest=source_manifest)
    receipt["quality"]["template_preservation"]["page_context_digest"] = "tampered"
    with pytest.raises(ValueError, match="svg_template_preservation_unverified"):
        edit._verified_template_body(snapshot, context, target, index=0, count=1, source_manifest=source_manifest)
    receipt["quality"]["template_preservation"]["page_context_digest"] = context["digest"]
    target.svg_content = svg.replace("svg-system-template-foreground", "body-forged-header")
    with pytest.raises(ValueError):
        edit._verified_template_body(snapshot, context, target, index=0, count=1, source_manifest=source_manifest)

    # Correct body syntax still cannot draw into the fixed header's territory.
    bad = compose_template_page(snapshot, body.replace(f'y="{y}"', 'y="1"'), context, source_manifest=source_manifest)
    bad_quality = measured(bad, 1)
    apply_template_body_quality(bad_quality, bad, snapshot, context)
    assert bad_quality["passed"] is False
    assert "svg_template_body_outside_allowed_region" in {f["kind"] for f in bad_quality["failures"]}


def _harness(monkeypatch, *, rowcount=1, wrong_digest=False, assets=False, readability=False):
    owner, presentation_id = uuid.uuid4(), uuid.uuid4()
    target = SlideModel(presentation=presentation_id, owner_id=owner, index=0,
        layout_group="svg", layout="svg:content", source_format="svg", svg_content="<svg>old</svg>",
        content={"source": "keep", "svgReceipt": {"quality": {"source_digest": source_digest("<svg>old</svg>")},
            "png_sha256": "old", "png_path": "old.png", "raw_response_sha256": "old-model",
            "model_attempt_count": 9, "initial_quality": {"passed": False}}},
        properties={"image": "old.png"})
    presentation = SimpleNamespace(id=presentation_id, owner_id=owner, revision=3,
        theme={"svg": {"quality": [{}]}})
    from services.authored_canvas import presentation_canvas_metadata
    from services.document_canvas_generation import svg_readability_policy
    policy = svg_readability_policy(presentation_canvas_metadata(presentation.theme)) if readability else None
    if policy is not None:
        target.content["svgReceipt"]["readability_policy"] = policy
    svg, png = "<svg>new</svg>", b"new capture"
    image = f"capture-{sha256_hex(png)}.png"
    task = SimpleNamespace(id=uuid.uuid4(), owner_id=owner, status="completed", data={
        "kind": PREVIEW_KIND, "phase": "preview_ready", "source_format": "svg",
        "presentation_id": str(presentation_id), "slide_id": str(target.id), "slide_index": 0,
        "source_revision": 3, "source_digest": authored_page_source_digest(target),
        "candidate_svg": svg, "candidate_image": image,
        "candidate_digest": _canonical_digest({"svg": svg, "image": image}),
        "raw_response": "new provider raw response", "provider_receipt": {"attempt": 1},
    })
    monkeypatch.setattr("services.svg_document_mutations.read_svg_slide_assets",
                        AsyncMock(return_value=("assets",) if assets else None))
    monkeypatch.setattr("services.svg_document_mutations.rebind_svg_assets",
                        AsyncMock(return_value=({"rebound": True}, "<svg>materialized</svg>")))
    quality = {"source_digest": source_digest("wrong" if wrong_digest else svg), "passed": True,
               "verified": False, "measurement_complete": True, "semantic_review": "required"}
    if policy is not None:
        quality["physical_readability"] = {"policy": policy, "policy_digest": policy["digest"],
            "measurement_complete": True, "passed": True, "minimum_font_pt": policy["quality_target_font_pt"]}
    monkeypatch.setattr("services.svg_presentation_checkpoint._write_png", lambda payload: {
        "png_sha256": sha256_hex(payload), "png_path": f"svg/{sha256_hex(payload)}.png"})
    capture = AsyncMock(return_value=SimpleNamespace(png=png, quality=quality))
    monkeypatch.setattr(remake, "render_svg_with_metrics", capture)
    session = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(rowcount=rowcount)),
        refresh=AsyncMock(), add_all=lambda _rows: None,
        get_bind=lambda: SimpleNamespace(dialect=sqlite.dialect()))
    return session, presentation, target, task, capture


@pytest.mark.parametrize("mode", ["remeasure_source", "local_svg"])
def test_remeasure_source_preview_never_authors_or_changes_source(monkeypatch, mode):
    from models.presentation_from_template import AuthoredPageRemakePreviewRequest
    session,presentation,target,task,capture=_harness(monkeypatch)
    presentation.instructions=None
    presentation.theme["svg"]["styleSnapshot"]={}
    candidate = None
    if mode == "local_svg":
        canvas = remake.presentation_canvas_contract(presentation.theme)
        target.svg_content = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{canvas.width_px}" '
            f'height="{canvas.height_px}" viewBox="0 0 {canvas.width_px} {canvas.height_px}">'
            '<text x="90" y="90" font-family="Noto Sans KR" font-size="20" fill="#000000">keep</text></svg>')
        candidate = target.svg_content.replace('x="90"', 'x="100"')
        capture.side_effect = lambda svg, **kwargs: SimpleNamespace(png=capture.return_value.png,
            quality={**capture.return_value.quality, "source_digest": source_digest(svg)})
    capture.return_value.quality["source_digest"]=source_digest(target.svg_content)
    author=AsyncMock()
    monkeypatch.setattr(remake,"author_slide_svg",author)
    monkeypatch.setattr(remake,"_save_slide_pngs",lambda *args:[task.data["candidate_image"]])
    saved=AsyncMock()
    monkeypatch.setattr("services.page_remake_core._set_task",saved)
    request=AuthoredPageRemakePreviewRequest(mode=mode,source_digest=source_digest(target.svg_content),svg_content=candidate)
    baseline=deepcopy((target.svg_content,target.content,target.properties))
    asyncio.run(remake.preview_svg(presentation,[target],0,request,task,session))
    author.assert_not_awaited()
    final=saved.await_args.kwargs["data"]
    assert final["mode"]==mode
    assert (final["candidate_svg"]==target.svg_content) is (mode == "remeasure_source")
    assert "provider_receipt" not in final and "raw_response" not in final
    assert (target.svg_content,target.content,target.properties)==baseline
    with pytest.raises(ValueError,match="source_changed"):
        asyncio.run(remake.preview_svg(presentation,[target],0,
            request.model_copy(update={"source_digest":"sha256:"+"0"*64}),task,session))
    assert capture.await_count==1
    task.owner_id = uuid.uuid4()
    with pytest.raises(ValueError, match="source_changed"):
        asyncio.run(remake.preview_svg(presentation,[target],0,request,task,session))
    task.owner_id = presentation.owner_id
    if mode == "local_svg":
        for bad_svg in (candidate.replace("keep", "lost"), candidate.replace("<text ", '<text onclick="bad" ')):
            with pytest.raises(AuthoredPageRemakeError):
                asyncio.run(remake.preview_svg(presentation,[target],0,request.model_copy(update={"svg_content":bad_svg}),task,session))
        assert capture.await_count == 1
        task.data = final
        asyncio.run(remake.publish_svg_candidate(session,presentation,[target],0,task,snapshot=False))
        params = session.execute.await_args.args[0].compile(dialect=sqlite.dialect()).params
        assert params["svg_content"] == final["candidate_svg"]
        receipt = params["content"]["svgReceipt"]
        assert receipt["quality"]["verified"] is True and receipt["quality"]["classification"] == "passed"
        assert receipt["png_sha256"] == sha256_hex(capture.return_value.png)
        assert receipt["remake"]["mode"] == "local_svg" and receipt["remake"]["provider_calls"] == 0
        assert "provider_receipt" not in receipt["remake"]
        author.assert_not_awaited()


def test_remeasure_source_publish_preserves_native_sidecars_and_old_author_receipt(monkeypatch):
    from services.generation_core.native_objects import SLIDE_CONTENT_KEY
    session,presentation,target,task,capture=_harness(monkeypatch)
    original_native={"schemaVersion":"existing","objects":[{"id":"original-table"}]}
    target.content[SLIDE_CONTENT_KEY]=deepcopy(original_native)
    target.content["svgReceipt"]["nativeObjects"]={"tableCount":1}
    task.data.update(mode="remeasure_source",candidate_svg=target.svg_content,
        remeasure_source_digest=source_digest(target.svg_content),
        source_digest=authored_page_source_digest(target))
    task.data["candidate_digest"]=remake._candidate_digest(target.svg_content,task.data["candidate_image"],
        mode="remeasure_source",source_binding=source_digest(target.svg_content))
    capture.return_value.quality["source_digest"]=source_digest(target.svg_content)
    asyncio.run(remake.publish_svg_candidate(session,presentation,[target],0,task,snapshot=False))
    params=session.execute.await_args.args[0].compile(dialect=sqlite.dialect()).params
    assert params["svg_content"]==target.svg_content
    assert params["content"][SLIDE_CONTENT_KEY]==original_native
    receipt=params["content"]["svgReceipt"]
    assert receipt["nativeObjects"]=={"tableCount":1}
    assert receipt["raw_response_sha256"]=="old-model" and receipt["model_attempt_count"]==9
    assert receipt["remake"]["mode"]=="remeasure_source"
    assert "provider_receipt" not in receipt["remake"]


@pytest.mark.parametrize("assets", [False, True])
@pytest.mark.parametrize("refreshed_use", [None, "used", "missing"])
def test_publication_keeps_all_cas_predicates_and_canonical_measurement(monkeypatch, assets, refreshed_use):
    session, presentation, target, task, capture = _harness(monkeypatch, assets=assets, readability=True)
    if refreshed_use is not None:
        from services import svg_remake_vector_offer as refresh
        from services.generation_core.assets.offer import AssetOffer
        snapshot = {"asset_projection_revision": "svg-asset-projection/v2",
            "template_pictures": True, "template_picture_use": "svg-template-picture-use/v2"}
        from utils.hashing import canonical_json_digest
        snapshot["digest"] = canonical_json_digest(snapshot, allow_nan=True)
        presentation.instructions = None
        presentation.theme["svg"]["styleSnapshot"] = snapshot
        previous = {"slots": {}, "vectorIcons": {"offered": ["source-slot-old"],
            "requiredOneOf": {"figure": "kpi", "slots": {},
                "pictures": {"source-slot-old": "old generated picture"}}}}
        target.content["svgReceipt"]["assetOffer"] = deepcopy(previous)
        projected = SimpleNamespace(vector=[{"source-slot-new": {
            "kind": "spot", "vector": object(), "description": "fresh generated picture"}}],
            slots=[{"source-slot-new": {"kind": "spot", "mode": "drawing", "origin": "pictograph"}}],
            receipt={"figureArchetypes": {"0": "kpi"}})
        build = AsyncMock(return_value=AssetOffer(receipt={"status": "resolved"}))
        project = AsyncMock(return_value=projected)
        monkeypatch.setattr(refresh, "build_asset_offer", build)
        monkeypatch.setattr(refresh, "project_offer", project)
        monkeypatch.setattr(refresh, "resolve_svg_runtime_profile", lambda **_: SimpleNamespace(
            illustration_budget=2, illustration_timeout_seconds=3))
        target.content["svgReceipt"]["assetOffer"]["vectorIcons"].pop("requiredOneOf")
        assert asyncio.run(refresh.refresh_remake_vectors(
            session, presentation, target, snapshot, target.content["source"])) is None
        build.assert_not_awaited()
        target.content["svgReceipt"]["assetOffer"] = deepcopy(previous)
        fresh = asyncio.run(refresh.refresh_remake_vectors(
            session, presentation, target, snapshot, target.content["source"]))
        assert build.await_args.kwargs["outline"].slides[0].content == target.content["source"]
        assert project.await_args.kwargs["presentation_id"] == presentation.id
        assert fresh["requirement"]["pictures"] == {"source-slot-new": "fresh generated picture"}
        used = ["source-slot-new"] if refreshed_use == "used" else []
        offer_receipt = refresh.remake_offer_receipt(fresh, {"vector_icons_used": used})
        task.data["generated_asset_offer"] = offer_receipt
        task.data["candidate_digest"] = remake._candidate_digest(
            task.data["candidate_svg"], task.data["candidate_image"], None, generated_offer=offer_receipt)
        tampered = deepcopy(offer_receipt)
        tampered["vectorIcons"]["requiredOneOf"]["pictures"] = {}
        assert task.data["candidate_digest"] != remake._candidate_digest(
            task.data["candidate_svg"], task.data["candidate_image"], None, generated_offer=tampered)
        task.data["source_digest"] = authored_page_source_digest(target)
        if refreshed_use == "missing":
            unchanged = deepcopy(target.content)
            with pytest.raises(AuthoredPageRemakeError, match="svg_source_quality_failed"):
                asyncio.run(remake.publish_svg_candidate(session, presentation, [target], 0, task, snapshot=False))
            session.execute.assert_not_awaited()
            assert target.content == unchanged
            return
    baseline = deepcopy((target.svg_content, target.content, target.properties))
    from services.generation_core.quality.advisory_record import advisory_record
    from services.svg_export_visual_review import svg_visual_review
    prior_advisory = advisory_record({"slides": [], "model": "fixture", "promptVersion": "fixture"},
                                    [sha256_hex(target.svg_content.encode())])
    presentation.theme["svg"]["advisory"] = prior_advisory
    result = asyncio.run(remake.publish_svg_candidate(session, presentation, [target], 0, task, snapshot=False))
    assert result["status"] == "published"
    statement = session.execute.await_args.args[0]
    params = statement.compile(dialect=sqlite.dialect()).params
    assert params["svg_content"] == task.data["candidate_svg"]
    assert params["content"]["svgReceipt"]["quality"]["source_digest"] == source_digest(params["svg_content"])
    receipt = params["content"]["svgReceipt"]
    if refreshed_use is not None:
        assert receipt["assetOffer"] == task.data["generated_asset_offer"]
        assert receipt["assetOffer"] != previous
        assert receipt["quality"]["assetOffer"]["used"] == ["source-slot-new"]
        assert params["content"]["source"] == baseline[1]["source"]
    assert receipt["png_sha256"] == sha256_hex(capture.return_value.png)
    assert receipt["png_path"].endswith(f"{receipt['png_sha256']}.png")
    assert receipt["raw_response_sha256"] == sha256_hex(task.data["raw_response"].encode())
    assert receipt["remake"]["provider_receipt"] == task.data["provider_receipt"]
    assert "model_attempt_count" not in receipt and "initial_quality" not in receipt
    assert receipt["quality"]["verified"] is True and receipt["quality"]["classification"] == "passed"
    assert receipt["quality"]["semantic_review"] == "required"
    assert result["quality_status"] == "passed"
    assert presentation.theme["svg"]["qualityStatus"] == "passed"
    assert presentation.theme["svg"]["advisory"] is prior_advisory
    visual = svg_visual_review(slides=[SimpleNamespace(svg_content=params["svg_content"], content=params["content"])],
                               advisory=presentation.theme["svg"]["advisory"])
    assert visual["status"] == "failed" and visual["reasonCode"] == "svg_visual_advisory_stale"
    assert params["svg_content_1"] == baseline[0]
    assert params["content_1"] == baseline[1]
    assert params["properties_1"] == baseline[2]
    assert params["id_1"] == target.id and params["presentation_1"] == presentation.id
    assert params["owner_id_1"] == presentation.owner_id
    assert statement.get_execution_options()["synchronize_session"] is False
    assert capture.await_args.args[0] == params["svg_content"]
    assert capture.await_args.kwargs["materialized_svg"] == ("<svg>materialized</svg>" if assets else None)
    assert capture.await_args.kwargs["readability_policy"] == baseline[1]["svgReceipt"]["readability_policy"]
    session.refresh.assert_awaited_once_with(target)


def test_failed_cas_leaves_in_memory_page_and_task_unchanged(monkeypatch):
    session, presentation, target, task, _ = _harness(monkeypatch, rowcount=0)
    baseline = deepcopy((target.svg_content, target.content, target.properties, task.data))
    with pytest.raises(AuthoredPageRemakeError, match="svg_page_remake_source_changed"):
        asyncio.run(remake.publish_svg_candidate(session, presentation, [target], 0, task, snapshot=False))
    assert (target.svg_content, target.content, target.properties, task.data) == baseline
    session.refresh.assert_not_awaited()


def test_digest_mismatch_never_reaches_cas(monkeypatch):
    from services import svg_document_mutations as mutations
    real_read_assets, real_rebind_assets = mutations.read_svg_slide_assets, mutations.rebind_svg_assets
    session, presentation, target, task, _ = _harness(monkeypatch, wrong_digest=True)
    with pytest.raises(ValueError, match="svg_page_measurement_digest_mismatch"):
        asyncio.run(remake.publish_svg_candidate(session, presentation, [target], 0, task, snapshot=False))
    session.execute.assert_not_awaited()

    # The existing revision route also rejects a V7 class-label omission on
    # both preview and remeasurement, before publishing any page mutation.
    from utils.hashing import canonical_json_digest
    snapshot = {"authoring_profile": {"id": "art-direction-v1", "version": 7}}
    snapshot["digest"] = canonical_json_digest(snapshot)
    session, presentation, target, task, capture = _harness(monkeypatch, readability=True)
    presentation.theme["svg"]["styleSnapshot"] = snapshot
    presentation.instructions = None
    target.content["source"] = "A → B: 연결\n외부 연계·저장소: A, B"
    task.data["source_digest"] = authored_page_source_digest(target)
    baseline = deepcopy((target.svg_content, target.content, target.properties, task.data))
    with pytest.raises(AuthoredPageRemakeError, match="svg_source_classification_missing"):
        asyncio.run(remake.publish_svg_candidate(session, presentation, [target], 0, task, snapshot=False))
    assert capture.await_args.kwargs["timeline_ink_probe"] is True
    assert (target.svg_content, target.content, target.properties, task.data) == baseline
    session.execute.assert_not_awaited()

    author = AsyncMock(return_value=SimpleNamespace(svg_content=task.data["candidate_svg"],
        receipt={}, native_declarations=None, raw_response="provider response"))
    monkeypatch.setattr(remake, "author_slide_svg", author)
    monkeypatch.setattr(remake, "finalize_svg", lambda svg, **kwargs: svg)
    monkeypatch.setattr(remake,"_save_slide_pngs",lambda *args:[task.data["candidate_image"]])
    monkeypatch.setattr("services.page_remake_core._set_task", AsyncMock())
    with pytest.raises(AuthoredPageRemakeError, match="svg_source_classification_missing") as failure:
        asyncio.run(remake.preview_svg(presentation, [target], 0,
            SimpleNamespace(instruction=None), task, session))
    assert failure.value.retryable is False
    assert failure.value.preview_evidence["candidate_svg"]==task.data["candidate_svg"]
    assert failure.value.preview_evidence["phase"]!="preview_ready"
    author.assert_awaited_once()
    assert "readability_policy" not in author.await_args.kwargs
    assert capture.await_args.kwargs["readability_policy"] == target.content["svgReceipt"]["readability_policy"]
    assert capture.await_args.args[0] == task.data["candidate_svg"]
    assert capture.await_args.kwargs["timeline_ink_probe"] is True
    assert (target.svg_content, target.content, target.properties, task.data) == baseline
    session.execute.assert_not_awaited()

    # A dispatched provider failure keeps its typed reason and cannot trigger
    # a second purchase or invent returned candidate bytes.
    from utils.provider_overload import ProviderOutcomeError
    author.reset_mock()
    author.side_effect=ProviderOutcomeError("public_provider_call_timeout",recovery_allowed=True)
    with pytest.raises(AuthoredPageRemakeError,match="public_provider_call_timeout") as provider_failure:
        asyncio.run(remake.preview_svg(presentation,[target],0,
            SimpleNamespace(instruction=None),task,session))
    assert provider_failure.value.stage=="generation" and provider_failure.value.retryable is False
    assert provider_failure.value.preview_evidence["provider_result_returned"] is False
    assert "candidate_svg" not in provider_failure.value.preview_evidence
    author.assert_awaited_once()
    author.reset_mock()
    author.side_effect=None
    author.return_value.receipt={"validation_error":"svg_source_classification_missing"}
    with pytest.raises(AuthoredPageRemakeError,match="svg_source_classification_missing") as invalid_response:
        asyncio.run(remake.preview_svg(presentation,[target],0,
            SimpleNamespace(instruction=None),task,session))
    assert invalid_response.value.stage=="author_validation" and invalid_response.value.retryable is False
    assert invalid_response.value.preview_evidence["raw_response"]=="provider response"
    assert invalid_response.value.preview_evidence["candidate_svg"]==task.data["candidate_svg"]
    author.assert_awaited_once()

    # The real frozen v2 binding follows preview through canonicalization,
    # furniture attestation, measured header quality and publication.
    from models.presentation_outline_model import PresentationOutlineModel, SlideOutlineModel
    from services.authored_canvas import presentation_canvas_metadata
    from services.svg_common_header_v2 import prepare_common_header_v2
    from services.svg_contract import finalize_svg as canonical_finalize
    from services.generation_core.drivers.svg import render as render_driver
    session, presentation, target, task, capture = _harness(monkeypatch)
    presentation.instructions = None
    outline = PresentationOutlineModel(slides=[SlideOutlineModel(
        page_id='stable-preview-page', content='keep', title='Frozen title')])
    import base64
    import io
    from PIL import Image
    from services.svg_asset_manifest import SourceManifest, PlacementManifest
    from services.svg_master_furniture import master_furniture_receipt
    from utils.hashing import sha256_prefixed
    logo_buffer = io.BytesIO()
    Image.new('RGB', (2, 2), 'blue').save(logo_buffer, format='PNG')
    logo = dict(data_url='data:image/png;base64,' + base64.b64encode(logo_buffer.getvalue()).decode(),
        asset_digest=sha256_prefixed(logo_buffer.getvalue()), source_ref='admitted-header-logo')
    candidate = dict(candidate_id='frozen-preview-header', revision=1, assets={'logo': logo},
        svg='<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="720" viewBox="0 0 1280 720"><text id="heading" fill="#111111"/><image id="logo" x="10" y="10" width="20" height="20" preserveAspectRatio="xMidYMid meet"/></svg>',
        body_box=dict(x=64, y=150, width=1152, height=520),
        fields=[dict(node_id='heading', role='title', value_ref='title',
            box=dict(x=64, y=25, width=1152, height=70), font_family='Noto Sans KR',
            font_weight=700, font_size_px=32, line_height_px=45, baseline_offset_px=38,
            max_lines=2, alignment='left', optional=False)])
    contract, bindings = prepare_common_header_v2(candidate, outline,
        presentation_canvas_metadata(presentation.theme), snapshot={"admitted_logo": logo})
    outline.slides[0].common_header = bindings[0]
    presentation.outlines = outline.model_dump(mode='json')
    presentation.theme['svg']['styleSnapshot'] = {'common_header': contract}
    body = ('<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="720" viewBox="0 0 1280 720">'
            '<text x="80" y="200" font-family="Noto Sans KR" font-size="20" fill="#111111">keep</text></svg>')
    target.svg_content = canonical_finalize(body, index=0, n=1,
        style_snapshot=presentation.theme['svg']['styleSnapshot'], header_page=bindings[0])
    source_manifest = SourceManifest.seal(dict(presentationId=presentation.id, sourceRevision=3,
        slots=[], offeredPages=[dict(pageIndex=0, slotIds=[])]))
    placement = PlacementManifest.seal(dict(canonicalSvgDigest=source_digest(target.svg_content),
        sourceManifestDigest=source_manifest.digest, slideRevision=3, purpose='screen',
        placements=[], rendererVersion='fixture'))
    target.content['svgAssetManifest'] = dict(schemaVersion='svg-slide-assets/v1',
        canonicalVersion='svg-static/v2', sourceManifest={'ref': 'source'},
        screenPlacement={'ref': 'screen'}, sourcePageIndex=0, slideRevision=3)
    target.content['svgReceipt']['system_furniture'] = master_furniture_receipt(target.svg_content,
        presentation.theme['svg']['styleSnapshot'], index=0, n=1, width=1280, height=720,
        source_manifest={}, header_page=bindings[0])
    monkeypatch.setattr(mutations, 'read_svg_slide_assets', real_read_assets)
    monkeypatch.setattr(mutations, 'rebind_svg_assets', real_rebind_assets)
    monkeypatch.setattr('utils.owner_context.get_current_owner_id', lambda: presentation.owner_id)
    monkeypatch.setattr('utils.owner_context.get_current_tenant_id', lambda: 'fixture-tenant')
    service = SimpleNamespace(persist_bytes=AsyncMock(return_value=SimpleNamespace(
        artifact_id=uuid.uuid4(), sha256='sha256:' + 'a' * 64)))
    monkeypatch.setattr('services.artifact_store.configured_public_artifact_service', lambda: service)
    monkeypatch.setattr('services.svg_asset_persistence.load_source_manifest_pointer',
        AsyncMock(return_value=source_manifest))
    monkeypatch.setattr('services.svg_asset_persistence.load_placement_manifest_pointer',
        AsyncMock(return_value=placement))
    # The real source reader and rebound resolver must preserve an attested logo,
    # while an ordinary inline image or a changed receipt is still refused.
    original_receipt = deepcopy(target.content['svgReceipt']['system_furniture'])
    for damaged_receipt in (None, {**original_receipt, 'svg_digest': 'sha256:' + '0' * 64},
            {**original_receipt, 'images': {key: 'sha256:' + '0' * 64
                for key in original_receipt['images']}}):
        target.content['svgReceipt']['system_furniture'] = damaged_receipt
        with pytest.raises(ValueError, match='svg_source_image_unknown_slot|svg_source_furniture_receipt_mismatch|svg_master_furniture_image_digest_mismatch'):
            asyncio.run(real_read_assets(session, presentation, target))
        with pytest.raises(ValueError, match='svg_source_image_unknown_slot|svg_source_furniture_receipt_mismatch|svg_master_furniture_image_digest_mismatch'):
            asyncio.run(mutations.materialize_rebound_svg(session, presentation, target.svg_content,
                source_manifest, placement, 0, system_furniture=damaged_receipt))
    target.content['svgReceipt']['system_furniture'] = original_receipt
    import xml.etree.ElementTree as ET
    resolved = ET.fromstring(asyncio.run(real_read_assets(session, presentation, target))[2])
    assert [node.get('href') for node in resolved.iter() if node.tag.endswith('}image')] == [logo['data_url']]
    session.scalar = AsyncMock(return_value=SimpleNamespace())
    publish_fence = dict(operation_id=uuid.uuid4(), attempt_token=uuid.uuid4(), expected_revision=3)
    frozen_inputs = deepcopy((presentation.theme['svg']['styleSnapshot'], presentation.outlines))
    author = AsyncMock(return_value=SimpleNamespace(svg_content=body, receipt={},
        native_declarations=None, raw_response='body-only provider response'))
    monkeypatch.setattr(remake, 'author_slide_svg', author)
    monkeypatch.setattr(remake, 'finalize_svg', canonical_finalize)
    png = capture.return_value.png
    capture.side_effect = lambda svg, **kwargs: SimpleNamespace(png=png, quality=dict(
        passed=True, verified=False, measurement_complete=True, source_digest=source_digest(svg), failures=[]))
    header_checks, header_failure = [], [False]
    def apply_header(quality, svg, frozen_contract, binding, furniture):
        assert frozen_contract == contract and binding == bindings[0]
        assert furniture['generated_common_header']['page'] == bindings[0]
        assert furniture['svg_digest'] == source_digest(svg)
        header_checks.append(svg)
        quality['common_header'] = dict(passed=not header_failure[0], header_digest=contract['digest'],
            page_digest=binding['digest'], title_digest=binding['title_digest'])
        if header_failure[0]:
            quality['passed'] = False
    monkeypatch.setattr(render_driver, '_apply_common_header_quality', apply_header)
    saved = AsyncMock()
    monkeypatch.setattr('services.page_remake_core._set_task', saved)
    image = task.data['candidate_image']
    monkeypatch.setattr(remake, '_save_slide_pngs', lambda *args: [image])
    asyncio.run(remake.preview_svg(presentation, [target], 0, SimpleNamespace(instruction=None), task, session))
    assert author.await_args.kwargs['header_page'] == bindings[0]
    assert author.await_args.args[0] == presentation.outlines['slides'][0]['content']
    assert author.await_args.args[3:5] == (0, 1)
    assert capture.await_args.kwargs['system_furniture']['generated_common_header']['page'] == bindings[0]
    task.data = deepcopy(saved.await_args.kwargs['data'])
    ready = deepcopy(task.data)
    asyncio.run(remake.publish_svg_candidate(session, presentation, [target], 0, task, snapshot=False, **publish_fence))
    params = session.execute.await_args.args[0].compile(dialect=sqlite.dialect()).params
    receipt = params['content']['svgReceipt']
    assert receipt['quality']['common_header']['passed'] is True
    assert receipt['quality']['common_header']['page_digest'] == bindings[0]['digest']
    assert receipt['system_furniture']['generated_common_header']['page'] == bindings[0]
    assert len(header_checks) == 2
    assert (presentation.theme['svg']['styleSnapshot'], presentation.outlines) == frozen_inputs
    task.data = ready
    session.execute.reset_mock()
    header_failure[0] = True
    with pytest.raises(AuthoredPageRemakeError, match='svg_common_header_quality_failed'):
        asyncio.run(remake.publish_svg_candidate(session, presentation, [target], 0, task, snapshot=False, **publish_fence))
    session.execute.assert_not_awaited()
    author.reset_mock()
    target.content['source'] = 'changed source'
    with pytest.raises(ValueError, match='svg_common_header_source_mismatch'):
        asyncio.run(remake.preview_svg(presentation, [target], 0, SimpleNamespace(instruction=None), task, session))
    target.content['source'] = 'keep'
    presentation.outlines['slides'][0]['common_header']['header_digest'] = 'altered'
    with pytest.raises(ValueError, match='svg_common_header_digest_mismatch'):
        asyncio.run(remake.preview_svg(presentation, [target], 0, SimpleNamespace(instruction=None), task, session))
    author.assert_not_awaited()


@pytest.mark.parametrize("stale_binding", [False, True])
def test_remake_projects_current_native_table_before_cas(monkeypatch, stale_binding):
    from tests.unit.test_svg_native_publish import _page, _table_group, ROWS
    from services.generation_core.native_objects import SLIDE_CONTENT_KEY

    session, presentation, target, task, capture = _harness(monkeypatch)
    payload, svg = _page(_table_group())
    native = remake._native_candidate(svg, svg, payload["nativeDeclarations"])
    if stale_binding:
        native["nativeBindingDigest"] = "stale"
    task.data.update(candidate_svg=svg, candidate_native=native,
                     candidate_digest=remake._candidate_digest(svg, task.data["candidate_image"], native))
    capture.return_value.quality["source_digest"] = source_digest(svg)
    if stale_binding:
        with pytest.raises(ValueError, match="svg_page_remake_native_binding_invalid"):
            asyncio.run(remake.publish_svg_candidate(session, presentation, [target], 0, task, snapshot=False))
        session.execute.assert_not_awaited()
        return
    asyncio.run(remake.publish_svg_candidate(session, presentation, [target], 0, task, snapshot=False))
    content = session.execute.await_args.args[0].compile(dialect=sqlite.dialect()).params["content"]
    table = content[SLIDE_CONTENT_KEY]["objects"][0]
    assert table["kind"] == "table"
    assert [[cell["text"] for cell in row] for row in table["payload"]["rows"]] == ROWS
    assert content["svgReceipt"]["nativeObjects"] == {"declared": 1, "accepted": 1, "dropped": []}
    assert "nativeDeclarations" not in content["svgReceipt"]


def test_remake_preserves_measured_failure_and_other_page_review(monkeypatch):
    session, presentation, target, task, capture = _harness(monkeypatch)
    capture.return_value.quality.update(passed=False, failures=[{"kind": "small_body_text"}])
    other_quality = {"passed": True, "verified": True, "source_digest": "other-page"}
    presentation.theme["svg"]["quality"].append(other_quality)
    # The deck's status fields are rebuilt from every published page's receipt.
    other = SimpleNamespace(id=uuid.uuid4(), svg_content="<svg>other</svg>",
                            content={"svgReceipt": {"quality": other_quality}})
    result = asyncio.run(remake.publish_svg_candidate(session, presentation, [target, other], 0, task,
                                                      snapshot=False))
    content = session.execute.await_args.args[0].compile(dialect=sqlite.dialect()).params["content"]
    assert content["svgReceipt"]["quality"]["verified"] is False
    assert content["svgReceipt"]["quality"]["classification"] == "review_required"
    assert content["svgReceipt"]["quality"]["failures"] == [{"kind": "small_body_text"}]
    assert result["quality_status"] == "review_required"
    assert presentation.theme["svg"]["reviewPages"] == [0]
    assert presentation.theme["svg"]["quality"][1] == other_quality


@pytest.mark.parametrize("change", [None, "svg", "image", "owner", "index", "native", "revision", "claim"])
def test_published_current_candidate_metadata_refresh_requires_exact_proofs(monkeypatch, change):
    session, presentation, target, task, capture = _harness(monkeypatch)
    native = remake._native_candidate(task.data["candidate_svg"], task.data["candidate_svg"], None)
    task.data.update(candidate_native=native, phase="published", publish={"status": "published"})
    task.data["candidate_digest"] = remake._candidate_digest(task.data["candidate_svg"], task.data["candidate_image"], native)
    target.svg_content = task.data["candidate_svg"]
    target.properties["image"] = task.data["candidate_image"]
    old_source, old_properties = target.svg_content, deepcopy(target.properties)
    args = {"operation_id": uuid.uuid4(), "attempt_token": "claim", "expected_revision": presentation.revision}
    if change == "svg":
        target.svg_content = "<svg>changed</svg>"
    elif change == "image":
        target.properties["image"] = "changed.png"
    elif change == "owner":
        task.owner_id = uuid.uuid4()
    elif change == "index":
        task.data["slide_index"] = 1
    elif change == "native":
        native["svgDigest"] = "sha256:" + "0" * 64
        task.data["candidate_digest"] = remake._candidate_digest(task.data["candidate_svg"], task.data["candidate_image"], native)
    elif change == "revision":
        args["expected_revision"] -= 1
    elif change == "claim":
        args["operation_id"] = None
    if change is not None:
        with pytest.raises((AuthoredPageRemakeError, ValueError)):
            asyncio.run(remake.publish_svg_candidate(session, presentation, [target], 0, task, snapshot=False, **args))
        session.execute.assert_not_awaited()
        return
    result = asyncio.run(remake.publish_svg_candidate(session, presentation, [target], 0, task, snapshot=False, **args))
    statement = session.execute.await_args.args[0]
    params = statement.compile(dialect=sqlite.dialect()).params
    assert params["svg_content"] == old_source and params["properties"] == old_properties
    assert params["content"]["svgReceipt"]["png_sha256"] == sha256_hex(capture.return_value.png)
    assert params["content"]["svgReceipt"]["quality"]["semantic_review"] == "required"
    assert params["content"]["source"] == target.content["source"]
    assert params["revision_1"] == presentation.revision
    assert result["quality_status"] == "passed"
    assert "presentation" in str(statement) and "revision" in str(statement)
