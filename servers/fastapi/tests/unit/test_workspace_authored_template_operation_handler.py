import asyncio
import uuid

import pytest

import services.workspace_svg_header_design_operation_handler as header_handler
from services.workspace_authored_template_operation_handler import (
    DESIGN_APPLY_OPERATION_KIND,
    TEMPLATE_APPLY_OPERATION_KIND,
    WorkspaceAuthoredTemplateOperationHandler,
)
from services.workspace_operation_handler_registry import (
    NonRetryableWorkspaceOperationError,
    WorkspaceOperationClaim,
    WorkspaceOperationResult,
)


class _Context:
    def __init__(self, *, kind: str, payload: dict):
        self.claim = WorkspaceOperationClaim(
            operation_id=uuid.uuid4(),
            owner_id=None,
            owner_scope="anonymous:test",
            conversation_id=uuid.uuid4(),
            presentation_id=uuid.uuid4(),
            kind=kind,
            request_payload=payload,
            expected_revision=3,
            attempt_number=1,
            attempt_token="attempt-token",
            fencing_token=1,
        )


@pytest.mark.parametrize(
    ("kind", "payload"),
    [
        (TEMPLATE_APPLY_OPERATION_KIND, {"generation_settings": {"authored_style": "signal"}}),
        (DESIGN_APPLY_OPERATION_KIND, {"generation_settings": {"authored_style": "signal"}}),
        (DESIGN_APPLY_OPERATION_KIND, {"context": {"target": "body"}}),
    ],
)
def test_authored_redesign_is_refused_as_removed(kind, payload):
    with pytest.raises(NonRetryableWorkspaceOperationError) as refused:
        asyncio.run(
            WorkspaceAuthoredTemplateOperationHandler().execute(
                _Context(kind=kind, payload=payload)
            )
        )

    assert refused.value.code == "authored_strategy_removed"


def test_common_header_design_goes_to_the_svg_header_handler(monkeypatch):
    seen = []

    class _HeaderHandler:
        async def execute(self, context):
            seen.append(context)
            return WorkspaceOperationResult(payload={"kind": "design.apply"}, result_revision=4)

    monkeypatch.setattr(header_handler, "WorkspaceSvgHeaderDesignOperationHandler", _HeaderHandler)
    context = _Context(kind=DESIGN_APPLY_OPERATION_KIND, payload={"context": {"target": "common_header"}})

    result = asyncio.run(WorkspaceAuthoredTemplateOperationHandler().execute(context))

    assert seen == [context]
    assert result.result_revision == 4


def test_explicit_template_header_routes_without_reviving_authored(monkeypatch):
    import services.workspace_template_header_operation_handler as template_handler
    seen = []

    class Handler:
        async def execute(self, context):
            seen.append(context)
            return WorkspaceOperationResult(result_revision=4)

    monkeypatch.setattr(template_handler, "WorkspaceTemplateHeaderOperationHandler", Handler)
    context = _Context(kind="template.apply", payload={"context": {"target": "template_header"}})
    assert asyncio.run(WorkspaceAuthoredTemplateOperationHandler().execute(context)).result_revision == 4
    assert seen == [context]


def test_template_header_rejects_subset_and_duplicate_scope():
    from types import SimpleNamespace
    from services.svg_templates.presentation_apply import require_whole_deck
    ids = [uuid.uuid4(), uuid.uuid4()]
    slides = [SimpleNamespace(id=value) for value in ids]
    require_whole_deck(slides, list(reversed(ids)))
    for invalid in ([ids[0]], [ids[0], ids[0]]):
        with pytest.raises(ValueError, match="svg_template_header_whole_deck_required"):
            require_whole_deck(slides, invalid)


class _HeaderSession:
    def __init__(self):
        self.committed = False
        self.rolled_back = False
        self.added = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    def add(self, value):
        self.added.append(value)

    async def commit(self):
        self.committed = True

    async def rollback(self):
        self.rolled_back = True


def _header_operation_fixture(monkeypatch, *, action="apply", stale=False, fail_second=False, conflict=False):
    from copy import deepcopy
    from types import SimpleNamespace, ModuleType
    from unittest.mock import AsyncMock
    import sys
    import services.workspace_template_header_operation_handler as handler
    from services.presentation_publication_service import PresentationPublicationConflict

    old = {"svg_template": {"template_pin": {"templateId": str(uuid.uuid4()), "revision": 1}}, "frozen": "original"}
    target = {"svg_template": {"template_pin": {"templateId": str(uuid.uuid4()), "revision": 2}}, "frozen": "target"}
    deck = SimpleNamespace(id=uuid.uuid4(), theme={"svg": {"styleSnapshot": deepcopy(old)}}, revision=3)
    svg = '<svg xmlns="http://www.w3.org/2000/svg"><g id="svg-system-template-body"><text id="body-text">unchanged</text></g></svg>'
    slides = [SimpleNamespace(id=uuid.uuid4(), svg_content=svg, content={"source": "unchanged"}, index=i,
                              properties={"image": "old.png"}) for i in range(2)]
    candidates = {"previewDigest": "b" * 64 if stale else "a" * 64,
        "slides": [{"svg": svg, "context": {"index": i}} for i in range(2)]}
    monkeypatch.setattr(handler, "load_deck", AsyncMock(return_value=(deck, slides, old)))
    monkeypatch.setattr(handler, "target_snapshot", AsyncMock(return_value=target))
    monkeypatch.setattr(handler, "previous_snapshot", AsyncMock(return_value=target))
    monkeypatch.setattr(handler, "preview_pages", AsyncMock(return_value=candidates))
    checkpoint = AsyncMock(return_value={"versionId": str(uuid.uuid4()), "snapshotDigest": "old"})
    monkeypatch.setattr(handler, "checkpoint_header", checkpoint)
    publish = AsyncMock(side_effect=PresentationPublicationConflict("stale_operation_fence") if conflict else None,
                        return_value=4)
    monkeypatch.setattr(handler, "publish_presentation_revision", publish)
    helper = ModuleType("services.svg_template_page_lifecycle")
    prepared_calls = []

    async def prepare(_session, _deck, slide, snapshot, **kwargs):
        prepared_calls.append(kwargs)
        assert snapshot == target and kwargs["old_snapshot"] == old
        if fail_second and slide.index == 1:
            raise ValueError("svg_template_header_body_frame_incompatible")
        return {"svg_content": svg, "content": {**slide.content, "receipt": "new"},
                "properties": {"image": "new.png"}, "index": slide.index}

    def apply(slide, prepared):
        for key, value in prepared.items():
            setattr(slide, key, value)

    helper.prepare_template_page_rebind = prepare
    helper.apply_prepared_template_page = apply
    monkeypatch.setitem(sys.modules, "services.svg_template_page_lifecycle", helper)
    request = {"expectedRevision": 3, "idempotencyKey": "stable-request"}
    if action == "apply":
        request.update(templateId=target["svg_template"]["template_pin"]["templateId"],
                       templateRevision=2, previewDigest="a" * 64)
    context = _Context(kind="template.apply", payload={"context": {
        "target": "template_header", "action": action, "request": request}})
    context.raise_if_cancelled = AsyncMock()
    session = _HeaderSession()
    return handler.WorkspaceTemplateHeaderOperationHandler(session_factory=lambda: session), context, session, deck, slides, old, checkpoint, publish, prepared_calls


def test_template_header_stale_preview_never_prepares_or_writes(monkeypatch):
    handler, context, session, deck, slides, old, checkpoint, publish, prepared = _header_operation_fixture(monkeypatch, stale=True)
    with pytest.raises(NonRetryableWorkspaceOperationError, match="svg_template_header_preview_stale"):
        asyncio.run(handler.execute(context))
    assert not prepared and not session.added and not session.committed
    assert session.rolled_back and deck.theme["svg"]["styleSnapshot"] == old
    checkpoint.assert_not_awaited()
    publish.assert_not_awaited()


def test_template_header_one_incompatible_page_leaves_whole_deck_unchanged(monkeypatch):
    handler, context, session, deck, slides, old, checkpoint, publish, prepared = _header_operation_fixture(monkeypatch, fail_second=True)
    with pytest.raises(NonRetryableWorkspaceOperationError, match="svg_template_header_body_frame_incompatible"):
        asyncio.run(handler.execute(context))
    assert len(prepared) == 2 and session.rolled_back and not session.committed
    assert all(slide.content == {"source": "unchanged"} for slide in slides)
    assert deck.theme["svg"]["styleSnapshot"] == old and not session.added
    checkpoint.assert_not_awaited()
    publish.assert_not_awaited()


@pytest.mark.parametrize("action", ["apply", "rollback"])
def test_template_header_application_and_rollback_publish_new_revision_and_keep_body(monkeypatch, action):
    handler, context, session, deck, slides, old, checkpoint, publish, prepared = _header_operation_fixture(monkeypatch, action=action)
    ids = [slide.id for slide in slides]
    result = asyncio.run(handler.execute(context))
    assert result.result_revision == 4 and session.committed
    assert [slide.id for slide in slides] == ids
    assert all(slide.content["source"] == "unchanged" for slide in slides)
    assert old["svg_template"]["template_pin"]["revision"] == 1
    assert checkpoint.await_args.args[-1] == old
    assert publish.await_args.kwargs["expected_revision"] == 3
    assert publish.await_args.kwargs["attempt_token"] == "attempt-token"
    assert deck.theme["svg"]["templateHeaderHistory"]["versionId"]
    assert result.payload["templatePin"] == deck.theme["svg"]["templatePin"]
    assert deck.theme["svg"]["templatePin"]["templateId"] != old["svg_template"]["template_pin"]["templateId"]
    if action == "apply":
        import services.workspace_template_header_operation_handler as operation_handler
        assert operation_handler.target_snapshot.await_args.args[-1] == uuid.UUID(result.payload["templatePin"]["templateId"])


def test_template_header_lost_fence_cannot_commit(monkeypatch):
    from services.workspace_operation_handler_registry import WorkspaceOperationLeaseLost
    handler, context, session, *_ = _header_operation_fixture(monkeypatch, conflict=True)
    with pytest.raises(WorkspaceOperationLeaseLost):
        asyncio.run(handler.execute(context))
    assert session.rolled_back and not session.committed


@pytest.mark.parametrize("replacement", [False, True])
@pytest.mark.parametrize("font_changed", [False, True])
def test_template_header_resolves_exact_owned_target_and_keeps_body_fonts(monkeypatch, replacement, font_changed):
    from copy import deepcopy
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    import services.svg_templates.presentation_apply as apply
    from utils.owner_context import set_current_owner_id, set_current_tenant_id, reset_current_owner_id, reset_current_tenant_id

    old_id = uuid.uuid4()
    new_id = uuid.uuid4() if replacement else old_id
    font = {"family": "Body", "weight": 400, "face": "Regular", "digest": "a" * 64}
    selection = apply._sealed({"schema_version": "svg-template-selection/v1", "mode": "template-redesign",
        "template_pin": {"templateId": str(old_id), "revision": 1, "digest": "old"},
        "canvas": {"locked": True}, "frame_map": {"1": "old-cover"},
        "package": {"font_manifest": {"assets": [font]}}, "adaptations": {}})
    current = apply._sealed({"svg_template": selection, "tokens": {"body_font": "Body"}, "bodyContract": "frozen"})
    original = deepcopy(current)
    target_font = {**font, "digest": "b" * 64} if font_changed else deepcopy(font)
    resolved = {"template_pin": {"templateId": str(new_id), "revision": 4, "digest": "new"},
        "package": {"font_manifest": {"assets": [target_font]}}, "adaptations": {}, "version_id": "target"}
    resolve = AsyncMock(return_value=resolved)
    monkeypatch.setattr(apply, "resolve_template_selection", resolve)
    session = SimpleNamespace(scalar=AsyncMock(side_effect=[SimpleNamespace(id=new_id),
        SimpleNamespace(revision=4, digest="new")]))
    owner = uuid.uuid4()
    owner_token, tenant_token = set_current_owner_id(owner), set_current_tenant_id("tenant-target")
    try:
        request = apply.HeaderPreviewRequest(expectedRevision=3, templateRevision=4,
            **({"templateId": str(new_id)} if replacement else {}))
        if font_changed:
            with pytest.raises(ValueError, match="svg_template_header_body_font_incompatible"):
                asyncio.run(apply.target_snapshot(session, current, request.template_revision, request.template_id))
        else:
            result = asyncio.run(apply.target_snapshot(session, current, request.template_revision, request.template_id))
            assert result["svg_template"]["template_pin"] == resolved["template_pin"]
            assert result["tokens"] == current["tokens"] and result["bodyContract"] == "frozen"
            assert result["svg_template"]["frame_map"] == ({} if replacement else {"1": "old-cover"})
        for call in session.scalar.await_args_list:
            values = call.args[0].compile().params.values()
            assert owner in values and "tenant-target" in values
        resolve.assert_awaited_once()
        assert resolve.await_args.kwargs["pin"] == resolved["template_pin"]
        assert current == original
    finally:
        reset_current_tenant_id(tenant_token)
        reset_current_owner_id(owner_token)


def _template_rollback_fixture(monkeypatch):
    from copy import deepcopy
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from models.svg_template_frame import FrameRect, SvgTemplateFrame
    from services.document_canvas import document_canvas_for_orientation
    from services.svg_templates.frame_composition import adapt_frame
    from services.svg_templates.frame_fonts import artifact_digest, build_font_manifest
    import services.svg_templates.presentation_apply as apply
    from utils.hashing import canonical_json_digest

    canvas = document_canvas_for_orientation("landscape")
    fonts = build_font_manifest(())
    frames = []
    for index, role in enumerate(("section", "body")):
        frame = SvgTemplateFrame(frame_id=f"frame-{role}", source_page=index, source_digest="source",
            source_canvas=canvas, role=role, elements=(), body_region=FrameRect(x=60, y=60, width=1068, height=720),
            font_manifest=fonts, digest="")
        frames.append(frame.model_copy(update={"digest": artifact_digest(frame)}))
    old_id = str(uuid.uuid4())
    snapshot = apply._sealed({"svg_template": apply._sealed({"schema_version": "svg-template-selection/v1",
        "mode": "template-redesign", "template_pin": {"templateId": old_id, "revision": 5, "digest": "old"},
        "page_context_revision": 3, "frame_map": {str(i + 1): frame.frame_id for i, frame in enumerate(frames)},
        "package": {"frames": [frame.model_dump(mode="json") for frame in frames], "body_evidence": [],
                    "font_manifest": fonts.model_dump(mode="json")},
        "adaptations": {frame.frame_id: adapt_frame(frame, canvas).model_dump(mode="json") for frame in frames}})})
    slides = []
    for index, frame in enumerate(frames):
        source = f"# {frame.role} page\nCurrent body"
        context = apply.template_page_context(snapshot, index, len(frames), source, role=frame.role)
        slides.append(SimpleNamespace(id=uuid.uuid4(), index=index, svg_content=f"unchanged-{frame.role}",
            content={"source": source, "svgReceipt": {"svg_template_page": context}}))
    historical = [{"id": str(slide.id), "index": slide.index, "content": deepcopy(slide.content)} for slide in slides]
    historical[0][apply.SNAPSHOT_KEY] = deepcopy(snapshot)
    current = deepcopy(snapshot)
    current["svg_template"]["template_pin"]["revision"] = 6
    current["svg_template"] = apply._sealed(current["svg_template"])
    current = apply._sealed(current)
    deck = SimpleNamespace(id=uuid.uuid4(), theme={"svg": {apply.HISTORY_KEY: {
        "versionId": str(uuid.uuid4()), "snapshotDigest": canonical_json_digest(snapshot)}, "styleSnapshot": current}},
        outlines={"slides": [{"content": slide.content["source"]} for slide in slides]})
    session = SimpleNamespace(scalar=AsyncMock(return_value=SimpleNamespace(slides=historical)))
    get_template = AsyncMock()
    monkeypatch.setattr(apply, "get_template", get_template)
    monkeypatch.setattr(apply, "ensure_snapshot_material", AsyncMock())
    return apply, session, deck, slides, historical, snapshot, get_template


def test_template_header_rollback_restores_prior_template_identity(monkeypatch):
    apply, session, deck, slides, _historical, snapshot, get_template = _template_rollback_fixture(monkeypatch)
    restored = asyncio.run(apply.previous_snapshot(session, deck, slides))
    assert restored == snapshot and restored is not snapshot
    get_template.assert_awaited_once_with(session, snapshot["svg_template"]["template_pin"]["templateId"])


@pytest.mark.parametrize("action", ["reorder", "add", "duplicate", "delete"])
def test_template_header_rollback_rebinds_checkpoint_frames_by_stable_page_identity(monkeypatch, action):
    from copy import deepcopy
    from types import SimpleNamespace

    apply, session, deck, slides, historical, snapshot, _lookup = _template_rollback_fixture(monkeypatch)
    expected = {slide.id: slide.content["svgReceipt"]["svg_template_page"]["frame_id"] for slide in slides}
    if action == "reorder":
        slides.reverse()
    elif action == "delete":
        slides.pop(0)
    else:
        added = deepcopy(slides[1]) if action == "duplicate" else SimpleNamespace(
            svg_content="new body", content={"source": "# Added body", "svgReceipt": {
                "svg_template_page": {"role": "body", "frame_id": "frame-body"}}})
        added.id = uuid.uuid4()
        slides.insert(0, added)
        expected[added.id] = "frame-body"
    # The apply has checkpointed v5; lifecycle operations update only the live
    # v6 positional map and page contexts, preserving the immutable checkpoint.
    current = deck.theme["svg"]["styleSnapshot"]
    current["svg_template"]["frame_map"] = {
        str(i + 1): slide.content["svgReceipt"]["svg_template_page"]["frame_id"] for i, slide in enumerate(slides)}
    current["svg_template"] = apply._sealed(current["svg_template"])
    deck.theme["svg"]["styleSnapshot"] = current = apply._sealed(current)
    for index, slide in enumerate(slides):
        slide.index = index
        slide.content["svgReceipt"]["svg_template_page"] = apply.template_page_context(
            current, index, len(slides), slide.content["source"],
            role=slide.content["svgReceipt"]["svg_template_page"]["role"])
    deck.outlines = {"slides": [{"content": slide.content["source"]} for slide in slides]}
    before = deepcopy((historical, deck.theme, [vars(slide) for slide in slides]))
    restored = asyncio.run(apply.previous_snapshot(session, deck, slides))
    assert restored["svg_template"]["template_pin"] == snapshot["svg_template"]["template_pin"]
    assert restored["svg_template"]["frame_map"] == {str(i + 1): expected[slide.id] for i, slide in enumerate(slides)}
    for index, slide in enumerate(slides):
        page = apply.template_page_context(restored, index, len(slides), slide.content["source"],
            role=slide.content["svgReceipt"]["svg_template_page"]["role"])
        assert page["frame_id"] == expected[slide.id]
    assert (historical, deck.theme, [vars(slide) for slide in slides]) == before


@pytest.mark.parametrize("role", [None, "ending"])
def test_template_header_rollback_rejects_a_new_page_without_a_valid_target_role_frame(monkeypatch, role):
    from copy import deepcopy

    apply, session, deck, slides, _historical, _snapshot, _lookup = _template_rollback_fixture(monkeypatch)
    added = deepcopy(slides[-1])
    added.id = uuid.uuid4()
    added.content["svgReceipt"]["svg_template_page"]["role"] = role
    added.content["svgReceipt"]["svg_template_page"] = apply._sealed(added.content["svgReceipt"]["svg_template_page"])
    with pytest.raises(ValueError, match="svg_template_header_rollback_unavailable"):
        asyncio.run(apply.previous_snapshot(session, deck, [*slides, added]))


def test_template_header_preview_keeps_breadcrumb_only_outline_chapter(monkeypatch):
    from copy import deepcopy
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock
    import services.svg_templates.presentation_apply as apply
    import services.svg_templates.generation as generation
    import services.svg_templates.frame_composition as composition
    import services.svg_document_mutations as mutations
    import services.authored_canvas as canvas
    import services.svg_presentation_checkpoint as checkpoint
    from services.svg_contract import source_digest

    source = "# Exact source\n\nPreserved body."
    chapter = {"number": "2", "title": "Saved chapter"}
    old = {"page_index": 0, "page_count": 1, "role": "body",
           "dynamic_values": {"breadcrumb": "2 Saved chapter"}}
    svg = '<svg xmlns="http://www.w3.org/2000/svg"><g id="svg-system-template-body"><text>Preserved body.</text></g></svg>'
    slide = SimpleNamespace(id=uuid.uuid4(), index=0, svg_content=svg, properties={}, content={
        "source": source, "svgReceipt": {"svg_template_page": old,
        "quality": {"source_digest": source_digest(svg), "measurement_complete": True}}})
    deck = SimpleNamespace(id=uuid.uuid4(), revision=3, theme={},
        outlines={"slides": [{"content": source, "chapter": chapter}]})
    original = deepcopy((deck.outlines, slide.content, slide.svg_content))
    snapshot = {"svg_template": apply._sealed({"schema_version": "svg-template-selection/v1",
        "template_pin": {"templateId": str(uuid.uuid4()), "revision": 2}})}
    validate = Mock()
    context = Mock(return_value={"dynamic_values": {"breadcrumb": "2 Saved chapter"}})
    monkeypatch.setattr(generation, "validate_template_publication_page", validate)
    monkeypatch.setattr(apply, "template_page_context", context)
    monkeypatch.setattr(apply, "compose_template_page", Mock(return_value=svg))
    monkeypatch.setattr(apply, "apply_template_body_quality", Mock())
    monkeypatch.setattr(composition, "strip_template_furniture", Mock(return_value=svg))
    monkeypatch.setattr(mutations, "read_svg_slide_assets", AsyncMock(return_value=None))
    monkeypatch.setattr(canvas, "presentation_canvas_contract", Mock(return_value=SimpleNamespace()))
    monkeypatch.setattr(checkpoint, "quality_browser_metrics", Mock(return_value={}))

    result = asyncio.run(apply.preview_pages(SimpleNamespace(), deck, [slide], snapshot, snapshot))
    assert validate.call_args.kwargs["chapter"] == chapter
    assert context.call_args.kwargs["chapter"] == chapter
    assert context.call_args.args[3] == source
    assert result["slides"][0]["svg"] == svg
    assert (deck.outlines, slide.content, slide.svg_content) == original
