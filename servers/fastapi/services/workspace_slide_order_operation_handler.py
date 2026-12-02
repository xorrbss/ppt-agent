"""Durable slide-order persistence: the editor's drag reorder.

The runner is the only writer of presentation state (see
services/workspace_legacy_write_gate.py); this handler is the one place that
sets SlideModel.index for a reorder and publishes it. It reuses
publish_presentation_revision exactly like workspace_page_remake_operation_handler
does, so an SVG/raster-redesign deck's page-number footers stay consistent
(refresh_svg_page_numbers -> services/svg_raster_renumber.py) and the revision/
versions/receipts contract is the same one every other mutation uses.
"""
from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping
from copy import deepcopy

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from models.sql.slide import SlideModel
from services.database import async_session_maker
from services.svg_lifecycle_timing import lifecycle_operation_timing, observe_lifecycle_stage
from services.presentation_publication_service import (
    PresentationPublicationConflict,
    publish_presentation_revision,
)
from services.workspace_operation_handler_registry import (
    NonRetryableWorkspaceOperationError,
    RetryableWorkspaceOperationError,
    WorkspaceOperationClaim,
    WorkspaceOperationExecutionContext,
    WorkspaceOperationHandlerRegistry,
    WorkspaceOperationResult,
    workspace_operation_handler_registry,
)

OPERATION_KIND = "presentation.slides.reorder"

LOGGER = logging.getLogger(__name__)


def requires_slide_lifecycle_approval(kind, payload):
    context = payload.get("context", payload) if isinstance(payload, Mapping) else {}
    return kind == OPERATION_KIND and isinstance(context, Mapping) and context.get("action") == "delete"


async def _prepare_template_structure(session, presentation, slides, context, claim):
    """Keep page identity, saved frames and outlines together through publication."""
    from constants.presentation import MAX_NUMBER_OF_SLIDES
    from services.svg_template_page_lifecycle import (
        apply_prepared_template_page, prepare_blank_template_page, prepare_template_page_rebind,
        saved_template_page_chapter,
    )
    from services.svg_templates.generation import template_page_context, template_selection
    from services.svg_templates.selection_material import ensure_snapshot_material
    from utils.hashing import canonical_json_digest

    old_snapshot = deepcopy((presentation.theme.get("svg") or {}).get("styleSnapshot") or {})
    selection = template_selection(old_snapshot)
    if not selection or selection.get("mode") != "template-redesign":
        raise ValueError("svg_template_page_lifecycle_requires_template")
    if (presentation.theme.get("svg") or {}).get("sourcePreservation") is not None:
        raise ValueError("svg_source_publication_binding_invalid")
    if any((slide.content or {}).get("svgReceipt", {}).get(key) is not None
           for slide in slides for key in ("source_preservation", "rasterApprovalPin")):
        raise ValueError("svg_source_publication_binding_invalid")
    await ensure_snapshot_material(session, old_snapshot)
    action = context.get("action", "reorder")
    by_id = {str(slide.id): slide for slide in slides}
    target = by_id.get(str(context.get("slide_id")))
    if action in {"delete", "duplicate"} and target is None:
        raise ValueError("slide_order_id_set_mismatch")
    ordered = list(slides)
    new_slide = None
    if action == "reorder":
        requested = _requested_slide_ids({"context": context})
        if len(set(requested)) != len(requested):
            raise ValueError("slide_order_duplicate_id")
        if set(requested) != {slide.id for slide in slides}:
            raise ValueError("slide_order_id_set_mismatch")
        ordered = [by_id[str(slide_id)] for slide_id in requested]
    elif action == "delete":
        if len(slides) <= 1:
            raise ValueError("svg_document_requires_slide")
        ordered.remove(target)
    elif action in {"add", "duplicate"}:
        if len(slides) >= MAX_NUMBER_OF_SLIDES:
            raise ValueError("svg_template_page_limit_exceeded")
        after = by_id.get(str(context.get("after_slide_id")))
        if context.get("after_slide_id") is not None and after is None:
            raise ValueError("slide_order_id_set_mismatch")
        if action == "duplicate":
            after = after or target
            values = target.model_dump(exclude={"id", "owner_id", "index"})
            new_slide = SlideModel(**deepcopy(values), index=0, owner_id=presentation.owner_id)
        else:
            title = context.get("title", "새 페이지")
            if not isinstance(title, str) or not title.strip() or len(title) > 160 or any(c in title for c in "\r\n#"):
                raise ValueError("slide_order_request_invalid")
            new_slide = SlideModel(presentation=presentation.id, layout_group="svg", layout="svg",
                index=0, owner_id=presentation.owner_id,
                content={"source": "# " + title.strip() + "\n내용을 입력하세요.", "role": "content"})
        insertion = ordered.index(after) + 1 if after is not None else len(ordered)
        ordered.insert(insertion, new_slide)
    else:
        raise ValueError("slide_order_request_invalid")
    if action == "reorder" and [slide.id for slide in ordered] == [slide.id for slide in slides]:
        return ordered, {"order": [str(slide.id) for slide in ordered], "changed": False, "action": action}

    snapshot = deepcopy(old_snapshot)
    mapped = {}
    for index, slide in enumerate(ordered):
        if slide is new_slide and action == "add":
            continue
        page = ((slide.content or {}).get("svgReceipt") or {}).get("svg_template_page")
        if not isinstance(page, dict) or not isinstance(page.get("frame_id"), str):
            raise ValueError("svg_template_page_change_requires_new_generation")
        mapped[str(index + 1)] = page["frame_id"]
    # An explicit positional choice becomes a stable page choice during this
    # structural command. Immutable material/template pin/revision stay intact.
    snapshot["svg_template"]["frame_map"] = mapped
    snapshot["svg_template"]["digest"] = canonical_json_digest({
        key: value for key, value in snapshot["svg_template"].items() if key != "digest"})
    if new_slide is not None and action == "add":
        index = ordered.index(new_slide)
        neighbor = ordered[index - 1] if index > 0 else next((item for item in ordered if item is not new_slide), None)
        added_chapter = saved_template_page_chapter(presentation, neighbor,
            ((neighbor.content or {}).get("svgReceipt") or {}).get("svg_template_page")) if neighbor else None
        page = template_page_context(snapshot, index, len(ordered), new_slide.content["source"], role="body", chapter=added_chapter)
        mapped[str(index + 1)] = page["frame_id"]
        snapshot["svg_template"]["frame_map"] = mapped
        snapshot["svg_template"]["digest"] = canonical_json_digest({
            key: value for key, value in snapshot["svg_template"].items() if key != "digest"})

    if "digest" in snapshot:
        snapshot["digest"] = canonical_json_digest({key: value for key, value in snapshot.items() if key != "digest"}, allow_nan=True)

    prepared = []
    for index, slide in enumerate(ordered):
        if slide is new_slide and action == "add":
            page = template_page_context(snapshot, index, len(ordered), slide.content["source"], role="body", chapter=added_chapter)
            prepared.append(await prepare_blank_template_page(session, presentation, slide, snapshot,
                index=index, count=len(ordered), context=page, operation_id=claim.operation_id,
                attempt_token=claim.attempt_token, expected_revision=claim.expected_revision, chapter=added_chapter))
        else:
            prepared.append(await prepare_template_page_rebind(session, presentation, slide, snapshot,
                old_snapshot=old_snapshot, index=index, count=len(ordered),
                operation_id=claim.operation_id, attempt_token=claim.attempt_token,
                expected_revision=claim.expected_revision))
    stored_outline = presentation.outlines
    old_pages = stored_outline.get("slides") if isinstance(stored_outline, dict) else None
    if old_pages is not None and (not isinstance(old_pages, list) or len(old_pages) != len(slides)):
        raise ValueError("svg_template_page_outline_mismatch")
    outline_by_id = {slide.id: deepcopy(old_pages[index]) for index, slide in enumerate(slides)} if old_pages else {}
    new_pages = []
    for slide, page in zip(ordered, prepared, strict=True):
        apply_prepared_template_page(slide, page)
        session.add(slide)
        entry = deepcopy(outline_by_id.get(target.id if slide is new_slide and action == "duplicate" else slide.id) or {})
        entry["content"] = slide.content["source"]
        role = slide.content["svgReceipt"]["svg_template_page"].get("role")
        if role is not None:
            entry["page_role"] = role
        if slide is new_slide and action == "add" and added_chapter is not None:
            entry["chapter"] = deepcopy(added_chapter)
        new_pages.append(entry)
    if action == "delete":
        await session.delete(target)
    presentation.outlines = {**deepcopy(stored_outline or {}), "slides": new_pages}
    presentation.theme = {**presentation.theme, "svg": {**presentation.theme["svg"], "styleSnapshot": snapshot}}
    presentation.n_slides = len(ordered)
    session.add(presentation)
    return ordered, {"order": [str(slide.id) for slide in ordered], "changed": True, "action": action,
        **({"slide_id": str(new_slide.id)} if new_slide is not None else {}),
        **({"deleted_slide_id": str(target.id)} if action == "delete" else {})}


def _requested_slide_ids(payload: Mapping[str, object]) -> tuple[uuid.UUID, ...]:
    context = payload.get("context")
    raw = context.get("slide_ids") if isinstance(context, Mapping) else None
    if not isinstance(raw, list) or not raw:
        raise NonRetryableWorkspaceOperationError("slide_order_request_invalid")
    try:
        return tuple(uuid.UUID(str(item)) for item in raw)
    except (TypeError, ValueError) as error:
        raise NonRetryableWorkspaceOperationError("slide_order_request_invalid") from error


class WorkspaceSlideOrderOperationHandler:
    def __init__(
        self, *, session_factory: async_sessionmaker[AsyncSession] = async_session_maker,
    ) -> None:
        self._session_factory = session_factory

    @lifecycle_operation_timing
    async def execute(
        self, context: WorkspaceOperationExecutionContext,
    ) -> WorkspaceOperationResult:
        claim = context.claim
        if claim.expected_revision is None:
            raise NonRetryableWorkspaceOperationError("workspace_expected_revision_required")
        payload = claim.request_payload.get("context") or {}
        if not isinstance(payload, Mapping) or payload.get("action", "reorder") not in {"reorder", "add", "delete", "duplicate"}:
            raise NonRetryableWorkspaceOperationError("slide_order_request_invalid")
        requested_order = _requested_slide_ids(claim.request_payload) if payload.get("action", "reorder") == "reorder" else ()
        if len(set(requested_order)) != len(requested_order):
            raise NonRetryableWorkspaceOperationError("slide_order_duplicate_id")
        await context.raise_if_cancelled()
        # The runner runs this as the submitting principal (owner and tenant,
        # services/workspace_operation_principal.py); without a tenant, the
        # raster footer renumbering fails with its own explicit code.
        return await self._reorder_and_publish(claim, requested_order)

    async def _reorder_and_publish(
        self, claim: WorkspaceOperationClaim, requested_order: tuple[uuid.UUID, ...],
    ) -> WorkspaceOperationResult:
        async with self._session_factory() as session:
            try:
                from services.presentation_access_service import require_live_presentation
                presentation = await require_live_presentation(session, claim.presentation_id)
                if presentation.owner_id != claim.owner_id or presentation.revision != claim.expected_revision:
                    raise PresentationPublicationConflict("stale_presentation_revision")
                if requires_slide_lifecycle_approval(claim.kind, claim.request_payload):
                    from models.sql.workspace import WorkspaceActionReceipt
                    approval = await session.scalar(select(WorkspaceActionReceipt.id).where(
                        WorkspaceActionReceipt.operation_id == claim.operation_id,
                        WorkspaceActionReceipt.result_operation_id == claim.operation_id,
                        WorkspaceActionReceipt.owner_id == claim.owner_id,
                        WorkspaceActionReceipt.owner_scope == claim.owner_scope,
                        WorkspaceActionReceipt.action_type == "approve",
                        WorkspaceActionReceipt.status == "applied",
                        WorkspaceActionReceipt.source_revision == claim.expected_revision,
                        WorkspaceActionReceipt.result_revision == claim.expected_revision))
                    if approval is None:
                        raise NonRetryableWorkspaceOperationError("slide_order_request_invalid")
                slides = list((await session.scalars(
                    select(SlideModel)
                    .where(SlideModel.presentation == claim.presentation_id)
                    .order_by(SlideModel.index, SlideModel.id)
                )).all())
                if not slides:
                    raise NonRetryableWorkspaceOperationError("slide_order_requires_slide")
                payload = claim.request_payload.get("context") or {}
                snapshot = (presentation.theme.get("svg") or {}).get("styleSnapshot") or {}
                if (snapshot.get("svg_template") or {}).get("mode") == "template-redesign":
                    slides, result = await _prepare_template_structure(session, presentation, slides, payload, claim)
                    changed = result["changed"]
                else:
                    if payload.get("action", "reorder") != "reorder":
                        raise NonRetryableWorkspaceOperationError("slide_order_request_invalid")
                    current_ids = {slide.id for slide in slides}
                    if set(requested_order) != current_ids:
                        raise NonRetryableWorkspaceOperationError("slide_order_id_set_mismatch")
                    position_by_id = {slide_id: index for index, slide_id in enumerate(requested_order)}
                    changed = False
                    for slide in slides:
                        new_index = position_by_id[slide.id]
                        if slide.index != new_index:
                            slide.index = new_index
                            session.add(slide)
                            changed = True
                    result = {"order": [str(slide_id) for slide_id in requested_order], "changed": changed}
                with observe_lifecycle_stage("publicationWallMillis", phase="publication"):
                    published_revision = await publish_presentation_revision(
                        session,
                        presentation_id=claim.presentation_id,
                        expected_revision=claim.expected_revision,
                        operation_id=claim.operation_id,
                        attempt_token=claim.attempt_token,
                        result=result,
                        operation_kind=OPERATION_KIND,
                        # Idempotent for the same order: a no-op reorder still
                        # advances the operation's own fence (so a retried submit
                        # of the same command resolves), but never bumps the deck
                        # revision when nothing actually moved.
                        advance_revision=changed,
                    )
                    await session.commit()
            except PresentationPublicationConflict as error:
                await session.rollback()
                if str(error) in {"stale_operation_fence", "stale_operation_event_fence"}:
                    from services.workspace_operation_handler_registry import WorkspaceOperationLeaseLost
                    raise WorkspaceOperationLeaseLost("operation_lease_lost") from error
                raise NonRetryableWorkspaceOperationError("stale_presentation_revision") from error
            except NonRetryableWorkspaceOperationError:
                await session.rollback()
                raise
            except (ValueError, KeyError, TypeError, StopIteration) as error:
                await session.rollback()
                # Deterministic integrity/unsupported paths do not spend more
                # render attempts and never expose exception text to clients.
                code = str(error) if isinstance(error, ValueError) and str(error).startswith(("svg_", "slide_order_")) else "slide_order_request_invalid"
                raise NonRetryableWorkspaceOperationError(code) from error
            except Exception as error:
                await session.rollback()
                # Without this the real traceback never reached any log -- the
                # operation row only recorded the generic
                # "slide_order_publish_failed" code (same class of gap as
                # WorkspaceOperationRunner._execute's catch-all).
                LOGGER.exception(
                    "slide_order_publish_failed kind=%s operation_id=%s",
                    claim.kind,
                    claim.operation_id,
                )
                raise RetryableWorkspaceOperationError("slide_order_publish_failed") from error
        return WorkspaceOperationResult(payload=result, result_revision=published_revision)


def register_workspace_slide_order_operation_handler(
    *,
    registry: WorkspaceOperationHandlerRegistry = workspace_operation_handler_registry,
    session_factory: async_sessionmaker[AsyncSession] = async_session_maker,
    replace: bool = False,
) -> WorkspaceSlideOrderOperationHandler:
    handler = WorkspaceSlideOrderOperationHandler(session_factory=session_factory)
    registry.register(OPERATION_KIND, handler, replace=replace, recovery_policy="automatic")
    return handler
