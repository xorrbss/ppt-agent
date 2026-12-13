"""Durable server-side version history for a presentation's slides.

The editor autosave (`PATCH /presentation/update`) snapshots the deck's slides
into `presentation_versions`, throttled so rapid 1s autosaves collapse into
time-spaced restore points and capped to the most recent N. Restoring replaces
the live slides with a snapshot, after checkpointing the current state so a
restore is itself undoable. This makes the previously ephemeral client-side undo
buffer durable across reloads.

Kept out of the presentation endpoint (already a god-file) so the storage policy
lives in one place.
"""
from copy import deepcopy
import uuid
from datetime import timezone
from typing import Any, List, Optional

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from constants.user_messages import (
    UserMessage,
    UserMessageKey,
    UserMessageLike,
    message_text,
    user_message,
)
from models.sql.presentation_version import PresentationVersionModel
from models.sql.presentation import PresentationModel
from models.sql.slide import SlideModel
from services.svg_version_snapshot import (
    TEMPLATE_BINDING,
    TEMPLATE_SNAPSHOT,
    freeze_template_snapshot,
    restored_template_metadata,
)
from templates.native_ui.persistence import canonicalize_slide_dump
from utils.datetime_utils import get_current_utc_datetime

# Don't snapshot more often than this — rapid autosaves collapse to one point.
MIN_SNAPSHOT_INTERVAL_SECONDS = 60
# Keep only the most recent N versions per presentation.
MAX_VERSIONS_PER_PRESENTATION = 20
_SNAPSHOT_METADATA = {"_documentCanvas", "_canvasDigest", "_outlines", TEMPLATE_SNAPSHOT, TEMPLATE_BINDING}


async def _scalar_result(session: AsyncSession, statement: Any):
    """Execute a scalar statement with either SQLAlchemy or SQLModel sessions."""
    exec_method = getattr(session, "exec", None)
    if exec_method is not None:
        return await exec_method(statement)
    return await session.scalars(statement)


async def _execute(session: AsyncSession, statement: Any):
    """Execute DML without calling SQLModel's deprecated execute override."""
    exec_method = getattr(session, "exec", None)
    if exec_method is not None:
        return await exec_method(statement)
    return await session.execute(statement)


async def _latest_version(
    session: AsyncSession, presentation_id: uuid.UUID
) -> Optional[PresentationVersionModel]:
    result = await _scalar_result(
        session,
        select(PresentationVersionModel)
        .where(PresentationVersionModel.presentation_id == presentation_id)
        .order_by(PresentationVersionModel.created_at.desc())
        .limit(1)
    )
    return result.first()


def _seconds_since(created) -> float:
    """Age of a stored timestamp in seconds, tolerant of SQLite returning a naive
    datetime for a timezone-aware column."""
    now = get_current_utc_datetime()
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    return (now - created).total_seconds()


async def _prune(session: AsyncSession, presentation_id: uuid.UUID) -> None:
    presentation = await session.get(PresentationModel, presentation_id)
    # The explicit header rollback pointer remains recoverable after ordinary autosaves.
    retained = (((presentation.theme or {}).get("svg") or {}).get("templateHeaderHistory") or {}).get("versionId") if presentation else None
    stale = list(
        await _scalar_result(
            session,
            select(PresentationVersionModel)
            .where(PresentationVersionModel.presentation_id == presentation_id)
            .order_by(PresentationVersionModel.created_at.desc())
            .offset(MAX_VERSIONS_PER_PRESENTATION)
        )
    )
    # Delete through the unit of work.  A bulk DELETE executes immediately, and
    # a chat turn calls this while buffering its mutations across the model
    # call - the statement would hold SQLite's single writer lock for minutes.
    for version in stale:
        if str(version.id) == retained:
            continue
        await session.delete(version)


async def snapshot_slides(
    session: AsyncSession,
    presentation_id: uuid.UUID,
    slides_dumps: List[dict],
    *,
    label: UserMessageLike = None,
    force: bool = False,
) -> Optional[PresentationVersionModel]:
    """Append a version snapshot if one is due (or forced). Returns the created
    version, or None when skipped (empty slides, or throttled)."""
    if not slides_dumps:
        return None

    canonical_slides = [canonicalize_slide_dump({key: value for key, value in dump.items()
                                                 if key not in _SNAPSHOT_METADATA})
                        for dump in slides_dumps]
    presentation = await session.get(PresentationModel, presentation_id)
    if presentation is not None and isinstance(presentation.theme, dict) and "documentCanvas" in presentation.theme:
        from services.authored_canvas import presentation_canvas_metadata
        from services.document_canvas import canvas_digest

        frozen_canvas = presentation_canvas_metadata(presentation.theme)
        # Reserved snapshot-only metadata on the first slide keeps the existing
        # JSON-list storage/count contract without adding a database column.
        canonical_slides[0]["_documentCanvas"] = frozen_canvas
        canonical_slides[0]["_canvasDigest"] = canvas_digest(frozen_canvas)

    if not force:
        latest = await _latest_version(session, presentation_id)
        if latest is not None and _seconds_since(latest.created_at) < (
            MIN_SNAPSHOT_INTERVAL_SECONDS
        ):
            return None

    if presentation is not None and presentation.is_svg():
        canonical_slides[0]["_outlines"] = deepcopy(presentation.outlines)
        await freeze_template_snapshot(session, presentation, canonical_slides)

    version = PresentationVersionModel(
        presentation_id=presentation_id,
        slides=canonical_slides,
        label=message_text(label),
        label_key=str(label.key) if isinstance(label, UserMessage) else None,
        label_params=(dict(label.params) or None) if isinstance(label, UserMessage) else None,
    )
    session.add(version)
    # The prune SELECT sees the row just added only when autoflush is on.  A
    # buffered chat turn disables it, so pruning there retains one extra
    # version until the next snapshot - a storage detail, not a correctness one.
    await _prune(session, presentation_id)
    return version


async def list_versions(
    session: AsyncSession, presentation_id: uuid.UUID
) -> List[PresentationVersionModel]:
    result = await _scalar_result(
        session,
        select(PresentationVersionModel)
        .where(PresentationVersionModel.presentation_id == presentation_id)
        .order_by(PresentationVersionModel.created_at.desc())
    )
    return list(result)


def _slide_from_dump(presentation_id: uuid.UUID, dump: dict, *, svg_deck: bool = False) -> SlideModel:
    canonical = canonicalize_slide_dump({key: value for key, value in dump.items()
                                         if key not in _SNAPSHOT_METADATA})
    # SVG receipts, direct edits and pinned chat targets refer to this exact row.
    if svg_deck and (str(canonical.get("presentation")) != str(presentation_id) or not canonical.get("id")):
        raise ValueError("svg_version_slide_identity_missing")
    return SlideModel(
        id=uuid.UUID(str(canonical["id"])) if svg_deck else uuid.uuid4(),
        presentation=presentation_id,
        layout_group=canonical.get("layout_group"),
        layout=canonical.get("layout"),
        index=canonical.get("index"),
        content=deepcopy(canonical.get("content") or {}),
        html_content=canonical.get("html_content"),
        svg_content=canonical.get("svg_content"),
        source_format=canonical.get("source_format"),
        ui=deepcopy(canonical.get("ui")),
        speaker_note=canonical.get("speaker_note"),
        properties=deepcopy(canonical.get("properties")),
    )


def _restored_svg_outlines(first_slide, presentation, current, restored):
    if not restored or len({slide.id for slide in restored}) != len(restored):
        raise ValueError("svg_version_slide_identity_invalid")
    if any(not slide.is_svg() or type(slide.index) is not int or slide.index != index
           for index, slide in enumerate(restored)):
        raise ValueError("svg_version_slide_order_invalid")
    legacy = "_outlines" not in first_slide
    if legacy and [slide.id for slide in current] != [slide.id for slide in restored]:
        raise ValueError("svg_version_outlines_missing")
    # Older checkpoints only hold the source on each slide. In that case reuse
    # outline metadata only when the same pages are still in the same order.
    outlines = deepcopy(presentation.outlines if legacy else first_slide["_outlines"])
    if outlines is None and not any("source" in slide.content for slide in restored):
        return None
    pages = outlines.get("slides") if isinstance(outlines, dict) else None
    if not isinstance(pages, list) or len(pages) != len(restored):
        raise ValueError("svg_version_outlines_invalid")
    for page, slide in zip(pages, restored):
        if not isinstance(page, dict):
            raise ValueError("svg_version_outlines_invalid")
        if "source" in slide.content:
            source = slide.content["source"]
            if legacy:
                if page.get("content") != current[slide.index].content.get("source"):
                    raise ValueError("svg_version_outline_source_mismatch")
                page["content"] = deepcopy(source)
            elif page.get("content") != source:
                raise ValueError("svg_version_outline_source_mismatch")
    return outlines


async def restore_version(
    session: AsyncSession, presentation_id: uuid.UUID, version_id: uuid.UUID
) -> Optional[List[SlideModel]]:
    """Replace the deck's live slides with a snapshot. Returns the restored slides,
    or None if the version does not belong to this presentation. The caller commits."""
    result = await _scalar_result(
        session,
        select(PresentationVersionModel).where(
            PresentationVersionModel.id == version_id
        ),
    )
    version = result.first()
    if version is None or version.presentation_id != presentation_id:
        return None

    presentation = await session.get(PresentationModel, presentation_id)
    first_slide = (version.slides or [{}])[0]
    frozen_canvas = first_slide.get("_documentCanvas")
    if frozen_canvas is not None:
        from services.document_canvas import DocumentCanvasMetadata, canvas_digest

        DocumentCanvasMetadata.model_validate(frozen_canvas)
        if first_slide.get("_canvasDigest") != canvas_digest(frozen_canvas):
            raise ValueError("document_canvas_digest_mismatch")
        if presentation is None:
            raise ValueError("document_canvas_presentation_missing")
    elif presentation is not None and isinstance(presentation.theme, dict) and "documentCanvas" in presentation.theme:
        # An old snapshot has no physical contract; never assume it is A4.
        raise ValueError("document_canvas_version_contract_missing")

    # Validate the complete target before checkpointing or deleting live state.
    svg_deck = presentation is not None and presentation.is_svg()
    if not svg_deck and (TEMPLATE_SNAPSHOT in first_slide or TEMPLATE_BINDING in first_slide):
        raise ValueError("svg_version_template_presentation_missing")
    restored = [
        _slide_from_dump(presentation_id, dump, svg_deck=svg_deck) for dump in (version.slides or [])
    ]

    # Checkpoint the current slides first, so the restore is itself undoable.
    current = list(
        await _scalar_result(
            session,
            select(SlideModel)
            .where(SlideModel.presentation == presentation_id)
            .order_by(SlideModel.index)
        )
    )
    if svg_deck:
        outlines = _restored_svg_outlines(first_slide, presentation, current, restored)
        template_metadata = await restored_template_metadata(
            session, presentation, version.slides, current, restored, outlines
        )
        missing = {slide.id for slide in restored} - {slide.id for slide in current}
        if missing and (await _scalar_result(
            session, select(SlideModel.id).where(SlideModel.id.in_(missing)).limit(1)
        )).first() is not None:
            raise ValueError("svg_version_slide_identity_conflict")
        for slide in restored:
            slide.owner_id = presentation.owner_id
    if current:
        await snapshot_slides(
            session,
            presentation_id,
            [slide.model_dump(mode="json") for slide in current],
            label=user_message(UserMessageKey.VERSION_LABEL_BEFORE_RESTORE),
            force=True,
        )

    await _execute(
        session,
        delete(SlideModel).where(SlideModel.presentation == presentation_id)
    )
    session.add_all(restored)
    if svg_deck:
        presentation.outlines = outlines
        presentation.n_slides = len(restored)
        if template_metadata is not None:
            presentation.theme = {**presentation.theme, "svg": template_metadata}
        session.add(presentation)
    if frozen_canvas is not None:
        restored_theme = dict(presentation.theme or {})
        projection = dict(restored_theme.get("authored_vnext") or {})
        projection.pop("canvas", None)
        if projection:
            restored_theme["authored_vnext"] = projection
        else:
            restored_theme.pop("authored_vnext", None)
        restored_theme["documentCanvas"] = deepcopy(frozen_canvas)
        presentation.theme = restored_theme
        session.add(presentation)
    return restored
