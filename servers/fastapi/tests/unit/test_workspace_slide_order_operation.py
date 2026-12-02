"""End-to-end coverage for the slide-order command: the editor's drag reorder
had no backing endpoint at all (PATCH /presentation/update, no FastAPI route).
Exercises the real create_workspace_command -> WorkspaceOperationRunner ->
WorkspaceSlideOrderOperationHandler -> publish_presentation_revision path
against a real (SQLite) database, the same path every other mutation uses.
"""
from __future__ import annotations

from tests.support.existing_authored_rows import add_existing_authored_presentation
import asyncio
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlmodel import SQLModel

import services.database  # noqa: F401 - registers the full model graph
from models.sql.presentation import PresentationModel
from models.sql.slide import SlideModel
from models.sql.user import User
from models.workspace import WorkspaceCommandRequest
from services.workspace_operation_handler_registry import WorkspaceOperationHandlerRegistry
from services.workspace_operation_lease import TERMINAL_OPERATION_STATES
from services.workspace_operation_runner import WorkspaceOperationRunner
from services.workspace_service import WorkspaceServiceError, create_workspace_command
from services.svg_page_publication import set_svg_page
from services.svg_contract import source_digest
from services.workspace_slide_order_operation_handler import (
    OPERATION_KIND,
    register_workspace_slide_order_operation_handler,
)
from utils.owner_context import reset_current_owner_id, set_current_owner_id

OWNER_ID = uuid.UUID("22222222-2222-4222-8222-222222222222")


async def _database(path: Path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{path}")

    @event.listens_for(engine.sync_engine, "connect")
    def _sqlite_safety(connection, _record):
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=5000")

    async with engine.begin() as connection:
        await connection.run_sync(SQLModel.metadata.create_all)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


async def _drain_once(runner: WorkspaceOperationRunner) -> int:
    dispatched = await runner.dispatch_once()
    tasks = tuple(runner._active.values())
    if tasks:
        await asyncio.gather(*tasks)
        await asyncio.sleep(0)
    return dispatched


_STYLE_SNAPSHOT = {"tokens": {"body_font": "Noto Sans KR", "primary": "#2563EB"}}
_CANONICAL_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="720" viewBox="0 0 1280 720">'
    '<text x="10" y="20" font-family="Noto Sans KR" font-size="16" fill="#000000">body</text></svg>'
)


async def _seed_presentation(
    maker, *, n_slides: int, mode: str = "svg", theme: dict | None = None, svg_pages: bool = False,
):
    """Seed a deck. Every deck this fork creates is svg since the authored
    driver was removed (2026-11-10); ``mode="authored"`` writes a pre-existing
    authored row instead, without the ORM write boundary that now refuses it."""
    async with maker() as session, session.begin():
        presentation = PresentationModel(
            content="source", n_slides=n_slides, language="en", title="title",
            mode=mode, version="v1-standard", lifecycle_status="published",
            revision=1, theme=theme or (
                {"mode": "svg", "style": "test", "svg": {"styleSnapshot": _STYLE_SNAPSHOT}}
                if mode == "svg" else {"mode": mode}),
        )
        if mode == "authored":
            await add_existing_authored_presentation(session, presentation)
        else:
            session.add(presentation)
        await session.flush()
        slide_ids = []
        for index in range(n_slides):
            slide = SlideModel(presentation=presentation.id, layout_group="custom",
                               layout="content", index=index, content={"title": f"slide-{index}"})
            if mode == "svg" and (svg_pages or theme is None):
                set_svg_page(slide, svg_content=_CANONICAL_SVG, content=slide.content,
                             quality={"source_digest": source_digest(_CANONICAL_SVG)})
                slide.source_format = "svg"
            session.add(slide)
            await session.flush()
            slide_ids.append(slide.id)
        presentation_id = presentation.id
    return presentation_id, slide_ids


async def _submit_and_run(maker, registry, runner, *, presentation_id, slide_ids, expected_revision, key):
    command = WorkspaceCommandRequest(
        command="Reorder slides", command_type=OPERATION_KIND,
        idempotency_key=key, expected_revision=expected_revision,
        context={"slide_ids": [str(x) for x in slide_ids]},
    )
    async with maker() as session:
        operation, _replayed = await create_workspace_command(
            session, presentation_id=presentation_id, request=command)
        operation_id = operation.id
    # The first dispatch always claims this operation immediately -- nothing
    # else contends for this isolated, single-row database. One dispatch
    # does not, however, guarantee a *terminal* state: WorkspaceOperationRunner
    # requeues (state -> "queued", with a future next_attempt_at) on any
    # unexpected exception during execution, exactly as it would in
    # production (see the generic `except Exception` branch in
    # WorkspaceOperationRunner._execute, services/workspace_operation_runner.py).
    # Drain until the operation reaches a terminal state or a bounded number
    # of attempts is exhausted, mirroring how the real HTTP endpoint
    # (presentation_slide_order.py) polls rather than assuming one dispatch
    # always finishes.
    assert await _drain_once(runner) == 1
    for _ in range(5):
        async with maker() as session:
            row = await session.get(type(operation), operation_id, populate_existing=True)
        if row.state in TERMINAL_OPERATION_STATES:
            return row
        wait_seconds = 0.05
        next_attempt_at = row.next_attempt_at
        if next_attempt_at is not None:
            if next_attempt_at.tzinfo is None:
                next_attempt_at = next_attempt_at.replace(tzinfo=timezone.utc)
            wait_seconds = max(wait_seconds, (next_attempt_at - datetime.now(timezone.utc)).total_seconds() + 0.05)
        await asyncio.sleep(wait_seconds)
        if row.state == "queued":
            await _drain_once(runner)
    async with maker() as session:
        return await session.get(type(operation), operation_id, populate_existing=True)


@pytest.fixture
async def harness(tmp_path, monkeypatch):
    # Publishing an svg deck re-stamps its page numbers and stores page images.
    monkeypatch.setattr("utils.asset_directory_utils.get_app_data_directory_env", lambda: str(tmp_path))
    engine, maker = await _database(tmp_path / "slide-order.db")
    async with maker() as session, session.begin():
        session.add(User(id=OWNER_ID, username="reorder-owner", hashed_password="test-only"))
    registry = WorkspaceOperationHandlerRegistry()
    register_workspace_slide_order_operation_handler(registry=registry, session_factory=maker, replace=True)
    runner = WorkspaceOperationRunner(
        session_factory=maker, registry=registry, max_concurrency=1,
        heartbeat_seconds=60, poll_seconds=0.01,
    )
    owner_token = set_current_owner_id(OWNER_ID)
    try:
        yield maker, registry, runner
    finally:
        reset_current_owner_id(owner_token)
        await engine.dispose()


@pytest.mark.anyio
async def test_reorder_persists_new_indices_and_bumps_revision(harness):
    maker, registry, runner = harness
    presentation_id, slide_ids = await _seed_presentation(maker, n_slides=3)
    new_order = [slide_ids[2], slide_ids[0], slide_ids[1]]

    operation = await _submit_and_run(
        maker, registry, runner, presentation_id=presentation_id, slide_ids=new_order,
        expected_revision=1, key="reorder-1")

    assert operation.state == "succeeded"
    assert operation.result_revision == 2
    async with maker() as session:
        presentation = await session.get(PresentationModel, presentation_id)
        assert presentation.revision == 2
        slides = (await session.scalars(
            select(SlideModel).where(SlideModel.presentation == presentation_id).order_by(SlideModel.index)
        )).all()
        assert [slide.id for slide in slides] == new_order


@pytest.mark.anyio
async def test_reorder_same_order_is_idempotent_and_does_not_bump_revision(harness):
    maker, registry, runner = harness
    presentation_id, slide_ids = await _seed_presentation(maker, n_slides=2)

    operation = await _submit_and_run(
        maker, registry, runner, presentation_id=presentation_id, slide_ids=slide_ids,
        expected_revision=1, key="reorder-noop")

    assert operation.state == "succeeded"
    assert operation.result_revision == 1
    async with maker() as session:
        presentation = await session.get(PresentationModel, presentation_id)
        assert presentation.revision == 1


@pytest.mark.anyio
async def test_reorder_rejects_id_set_mismatch(harness):
    maker, registry, runner = harness
    presentation_id, slide_ids = await _seed_presentation(maker, n_slides=2)
    bogus_order = [slide_ids[0], uuid.uuid4()]

    operation = await _submit_and_run(
        maker, registry, runner, presentation_id=presentation_id, slide_ids=bogus_order,
        expected_revision=1, key="reorder-mismatch")

    assert operation.state == "failed"
    assert operation.error_code == "slide_order_id_set_mismatch"
    async with maker() as session:
        presentation = await session.get(PresentationModel, presentation_id)
        assert presentation.revision == 1


@pytest.mark.anyio
async def test_reorder_rejects_stale_expected_revision(harness):
    """create_workspace_command's own admission fence (services/workspace_service.py)
    catches a stale expected_revision before an operation is even created --
    the same 409 envelope (WorkspaceServiceError -> WorkspaceAPIException) the
    HTTP endpoint surfaces to the caller."""
    maker, registry, runner = harness
    presentation_id, slide_ids = await _seed_presentation(maker, n_slides=2)
    command = WorkspaceCommandRequest(
        command="Reorder slides", command_type=OPERATION_KIND,
        idempotency_key="reorder-stale", expected_revision=0,
        context={"slide_ids": [str(x) for x in reversed(slide_ids)]},
    )
    async with maker() as session:
        with pytest.raises(WorkspaceServiceError) as excinfo:
            await create_workspace_command(session, presentation_id=presentation_id, request=command)
    assert excinfo.value.code == "revision_conflict"
    assert excinfo.value.status_code == 409


@pytest.mark.anyio
async def test_reorder_of_an_svg_deck_renumbers_page_footers(harness, monkeypatch, tmp_path):
    """Confirms the endpoint's integration point (publish_presentation_revision)
    still triggers refresh_svg_page_numbers for svg-mode decks -- the same path
    B's raster-redesign renumbering (services/svg_raster_renumber.py) hangs off
    of. A full raster fixture is covered separately in
    tests/unit/test_svg_raster_redesign_publication.py; this checks the
    generic (non-raster) svg page-number stamp updates through this endpoint's
    own call path."""
    maker, registry, runner = harness
    monkeypatch.setattr("utils.asset_directory_utils.get_app_data_directory_env", lambda: str(tmp_path))
    style_snapshot = {"tokens": {"body_font": "Noto Sans KR", "primary": "#2563EB"}}
    presentation_id, slide_ids = await _seed_presentation(
        maker, n_slides=2, mode="svg",
        theme={"mode": "svg", "style": "test", "svg": {"styleSnapshot": style_snapshot}},
    )
    canonical = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="720" viewBox="0 0 1280 720">'
        '<text x="10" y="20" font-family="Noto Sans KR" font-size="16" fill="#000000">body</text></svg>'
    )
    async with maker() as session, session.begin():
        slides = (await session.scalars(
            select(SlideModel).where(SlideModel.presentation == presentation_id).order_by(SlideModel.index)
        )).all()
        for slide in slides:
            set_svg_page(slide, svg_content=canonical, content=slide.content,
                         quality={"source_digest": source_digest(canonical)})
            slide.source_format = "svg"
            session.add(slide)

    operation = await _submit_and_run(
        maker, registry, runner, presentation_id=presentation_id, slide_ids=list(reversed(slide_ids)),
        expected_revision=1, key="reorder-svg")

    assert operation.state == "succeeded"
    async with maker() as session:
        slides = (await session.scalars(
            select(SlideModel).where(SlideModel.presentation == presentation_id).order_by(SlideModel.index)
        )).all()
        # finalize_svg stamps a 1-based, zero-padded page number per slide.index.
        assert '>01<' in slides[0].svg_content
        assert '>02<' in slides[1].svg_content


@pytest.mark.anyio
async def test_reorder_of_a_pre_existing_authored_deck_is_refused_at_admission(harness):
    """The authored driver was removed on 2026-11-10: an existing authored deck
    can only be listed and deleted, so a reorder is refused before any
    operation row exists, with the same code its read answers."""
    maker, _registry, _runner = harness
    presentation_id, slide_ids = await _seed_presentation(maker, n_slides=2, mode="authored")
    command = WorkspaceCommandRequest(
        command="Reorder slides", command_type=OPERATION_KIND,
        idempotency_key="reorder-authored", expected_revision=1,
        context={"slide_ids": [str(x) for x in reversed(slide_ids)]},
    )
    async with maker() as session:
        with pytest.raises(WorkspaceServiceError) as excinfo:
            await create_workspace_command(session, presentation_id=presentation_id, request=command)
    assert excinfo.value.code == "unsupported_presentation_driver"
    assert excinfo.value.status_code == 422
    async with maker() as session:
        presentation = await session.get(PresentationModel, presentation_id)
        assert presentation.revision == 1


@pytest.fixture
def template_lifecycle_pages(tmp_path, monkeypatch):
    """Real frame/context/furniture contracts, with deterministic renderer input."""
    from copy import deepcopy
    from types import SimpleNamespace
    import xml.etree.ElementTree as ET
    from services.svg_templates.frame import extract_template_package
    from services.svg_templates.frame_composition import adapt_frame
    from services.svg_templates.generation import (
        apply_template_body_quality, compose_template_page, template_page_context,
    )
    from services.svg_master_furniture import master_furniture_receipt
    from services.svg_template_page_lifecycle import _body_structure
    from tests.unit.test_svg_template_header_slots import _deck
    from utils.hashing import canonical_json_digest, sha256_hex

    package = extract_template_package(_deck(tmp_path / "lifecycle-template.pptx"))
    adaptations = {frame.frame_id: adapt_frame(frame, frame.source_canvas).model_dump(mode="json")
                   for frame in package.frames}
    selection = dict(schema_version="svg-template-selection/v1", mode="template-redesign",
        page_context_revision=3, package=package.model_dump(mode="json"), adaptations=adaptations,
        frame_map={"1": "frame-2", "2": "frame-3", "3": "frame-2"})
    selection["digest"] = canonical_json_digest(selection)
    snapshot = {"svg_template": selection, "template_header_binding_revision": "svg-template-header-binding/v2"}
    snapshot["digest"] = canonical_json_digest(snapshot)
    chapter = {"number": "1", "title": "Plan"}

    def capture(svg, **kwargs):
        root = ET.fromstring(svg)
        metrics = []
        for index, node in enumerate(root.iter()):
            metrics.append(dict(qid=f"svg-{index}", css_visible=True, effective_opacity=1,
                has_owned_text=False, bbox=dict(x=float(node.get("x", 300)),
                    y=float(node.get("y", 300)), width=float(node.get("width", 150)),
                    height=float(node.get("height", 30)))))
        return SimpleNamespace(png=b"measured-test-png", quality=dict(passed=True, measurement_complete=True,
            source_digest=source_digest(svg), browser_metrics={"elements": metrics}, failures=[]))

    async def render(svg, **kwargs):
        return capture(svg, **kwargs)
    monkeypatch.setattr("services.svg_template_page_lifecycle.render_svg_with_metrics", render)
    monkeypatch.setattr("services.svg_template_page_lifecycle._save_slide_pngs", lambda *_: ["/test/page.png"])
    monkeypatch.setattr("services.svg_presentation_checkpoint._write_png",
        lambda png: {"png_sha256": sha256_hex(png), "png_path": "test/page.png"})
    slides = []
    for index in range(3):
        source = f"# Plan {chr(65 + index)}\nVisible body {index}\nRFP ID: REQ-{index}"
        page = template_page_context(snapshot, index, 3, source, chapter=chapter, role="body")
        face = page["font_faces"][0]
        body = ('<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="720" viewBox="0 0 1280 720">'
                '<rect id="body-shape" x="300" y="300" width="150" height="30" fill="#2457D6"/>'
                f'<text id="body-text" x="300" y="350" font-family="{face["family"]}" '
                f'font-weight="{face["weight"]}" font-size="24" fill="#202020">Visible body {index}</text></svg>')
        svg = compose_template_page(snapshot, body, page)
        rendered = capture(svg)
        apply_template_body_quality(rendered.quality, svg, snapshot, page)
        assert rendered.quality["passed"] is True
        furniture = master_furniture_receipt(svg, snapshot, index=index, n=3,
            width=1280, height=720, template_page_context=page)
        slide = SlideModel(presentation=uuid.uuid4(), owner_id=OWNER_ID, layout_group="svg", layout="svg",
            index=index, content={"source": source, "svgReceipt": {"svg_template_page": page,
                "system_furniture": furniture}})
        set_svg_page(slide, svg_content=svg, content=slide.content, quality=rendered.quality)
        slides.append(slide)
    return snapshot, slides, deepcopy([_body_structure(slide.svg_content) for slide in slides])


@pytest.mark.anyio
@pytest.mark.parametrize("action", ["reorder", "duplicate", "add", "delete"])
async def test_template_lifecycle_preserves_body_and_rebinds_frames(action, template_lifecycle_pages, caplog):
    import json
    import logging
    from copy import deepcopy
    from types import SimpleNamespace
    from services.workspace_slide_order_operation_handler import _prepare_template_structure
    from services.svg_template_page_lifecycle import _body_structure
    from services.svg_document_mutations import validate_saved_template_pages
    from services.svg_document_mutations import _refresh_template_pages
    from services.svg_lifecycle_timing import lifecycle_clock, lifecycle_timing_scope, observe_lifecycle_stage
    from utils.hashing import canonical_json_digest

    snapshot, slides, bodies = template_lifecycle_pages
    original = deepcopy(snapshot)
    presentation = SimpleNamespace(id=uuid.uuid4(), owner_id=OWNER_ID, instructions=None,
        theme={"mode": "svg", "svg": {"styleSnapshot": snapshot}}, n_slides=3,
        outlines={"slides": [{"content": slide.content["source"], "chapter": {"number": "1", "title": "Plan"}}
                              for slide in slides]})
    class Session:
        def add(self, _value):
            pass
        async def delete(self, _value):
            pass
    claim = SimpleNamespace(operation_id=uuid.uuid4(), attempt_token="attempt", attempt_number=1, expected_revision=1)
    context = {"action": action}
    if action == "reorder":
        context["slide_ids"] = [str(slide.id) for slide in reversed(slides)]
    if action in {"delete", "duplicate"}:
        context["slide_id"] = str(slides[1].id)
    caplog.set_level(logging.INFO, logger="services.svg_lifecycle_timing")
    with lifecycle_timing_scope(claim):
        ordered, result = await _prepare_template_structure(Session(), presentation, slides, context, claim)
        with observe_lifecycle_stage("publicationWallMillis", phase="publication"):
            await _refresh_template_pages(Session(), presentation, ordered,
                presentation.theme["svg"]["styleSnapshot"], operation_id=claim.operation_id,
                attempt_token=claim.attempt_token, expected_revision=claim.expected_revision)
    assert lifecycle_clock() is None
    timings = [json.loads(record.args[0]) for record in caplog.records
               if record.name == "services.svg_lifecycle_timing"]
    assert timings and all(item["operationId"] == str(claim.operation_id) for item in timings)
    assert all(item["completed"] == 1 and item["inclusive"] == 1 and item["wallMillis"] >= 0 for item in timings)
    prepared = [item for item in timings if item["stage"] == "pagePrepareWallMillis"]
    assert len(prepared) == len(ordered) * 2
    refreshed = [item for item in prepared if item["phase"] == "publication"]
    assert len(refreshed) == len(ordered) and all(item["reused"] == 1 for item in refreshed)
    renders = [item for item in timings if item["stage"] == "renderValidationWallMillis"]
    assert renders and all(item["phase"] == "prepare" for item in renders)
    parents = {item["span"]: item for item in timings}
    assert all(parents[item["parentSpan"]]["stage"] == "pagePrepareWallMillis" for item in renders)
    assert all(parents[item["parentSpan"]]["stage"] == "publicationWallMillis" for item in refreshed)
    assert result["changed"] is True and result["action"] == action
    assert snapshot == original  # the old stored snapshot is never edited in place
    new_snapshot = presentation.theme["svg"]["styleSnapshot"]
    assert new_snapshot["digest"] == canonical_json_digest({k: v for k, v in new_snapshot.items() if k != "digest"}, allow_nan=True)
    validate_saved_template_pages(new_snapshot, ordered, presentation.outlines)
    for index, slide in enumerate(ordered):
        page = slide.content["svgReceipt"]["svg_template_page"]
        assert page["page_index"] == index and page["page_count"] == len(ordered)
        assert page["dynamic_values"]["page_number"] == str(index + 1)
        if slide.id in {item.id for item in slides}:
            old_index = next(i for i, item in enumerate(slides) if item.id == slide.id)
            assert _body_structure(slide.svg_content) == bodies[old_index]
        assert presentation.outlines["slides"][index]["content"] == slide.content["source"]


@pytest.mark.anyio
async def test_template_lifecycle_failed_measurement_changes_no_page(template_lifecycle_pages, monkeypatch):
    from copy import deepcopy
    from types import SimpleNamespace
    from services.workspace_slide_order_operation_handler import _prepare_template_structure
    from services.svg_lifecycle_timing import lifecycle_clock, lifecycle_timing_scope
    snapshot, slides, _ = template_lifecycle_pages
    before = [deepcopy(slide.model_dump()) for slide in slides]
    presentation = SimpleNamespace(id=uuid.uuid4(), owner_id=OWNER_ID, instructions=None,
        theme={"mode": "svg", "svg": {"styleSnapshot": deepcopy(snapshot)}}, n_slides=3,
        outlines={"slides": [{"content": slide.content["source"], "chapter": {"number": "1", "title": "Plan"}}
                              for slide in slides]})
    async def reject(*_, **__):
        raise ValueError("svg_template_preservation_unverified")
    def diagnostic_failure(*_, **__):
        raise RuntimeError("diagnostic failure must not replace the quality rejection")
    monkeypatch.setattr("services.svg_template_page_lifecycle.render_svg_with_metrics", reject)
    monkeypatch.setattr("services.svg_lifecycle_timing.LOGGER.info", diagnostic_failure)
    claim = SimpleNamespace(operation_id=uuid.uuid4(), attempt_token="attempt", attempt_number=1, expected_revision=1)
    with pytest.raises(ValueError, match="svg_template_preservation_unverified"), lifecycle_timing_scope(claim):
        await _prepare_template_structure(None, presentation, slides,
            {"action": "reorder", "slide_ids": [str(item.id) for item in reversed(slides)]}, claim)
    assert lifecycle_clock() is None
    assert before == [slide.model_dump() for slide in slides]
    assert presentation.theme["svg"]["styleSnapshot"] == snapshot


def test_template_lifecycle_native_wire_survives_only_exact_body():
    from services.svg_template_page_lifecycle import rebind_preserved_native_body
    from services.generation_core.native_objects import NativeObject, NativeObjects
    item = NativeObject.build(id="body-native-table", kind="table",
        anchor={"x": 300, "y": 300, "width": 150, "height": 60},
        payload={"rows": [[{"text": "Header"}], [{"text": "Cell"}]], "headerRows": 1})
    svg = ('<svg xmlns="http://www.w3.org/2000/svg"><g id="svg-system-template-background"><text>1</text></g>'
           '<g id="svg-system-template-body"><g id="body-native-table"><rect x="300" y="300" '
           'width="150" height="60" fill="#FFFFFF"/></g></g><g id="svg-system-template-foreground"/></svg>')
    content = {"nativeObjects": NativeObjects((item,)).to_wire()}
    assert rebind_preserved_native_body(content, svg, svg.replace(">1<", ">2<"), width=1280, height=720) == content
    with pytest.raises(ValueError, match="svg_template_page_body_changed"):
        rebind_preserved_native_body(content, svg, svg.replace('width="150"', 'width="151"'), width=1280, height=720)
