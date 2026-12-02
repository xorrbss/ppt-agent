"""Operation-fenced application and recovery of an immutable template header pin."""
from copy import deepcopy
import hmac

from fastapi import HTTPException

from services.database import async_session_maker
from services.svg_lifecycle_timing import lifecycle_operation_timing, observe_lifecycle_stage
from services.presentation_publication_service import PresentationPublicationConflict, publish_presentation_revision
from services.svg_templates.presentation_apply import (
    HISTORY_KEY, HeaderApplyRequest, HeaderRollbackRequest, body_structure, checkpoint_header,
    load_deck, preview_pages, previous_snapshot, require_whole_deck, target_snapshot,
)
from services.workspace_operation_handler_registry import (
    NonRetryableWorkspaceOperationError, WorkspaceOperationLeaseLost, WorkspaceOperationResult,
)


def template_header_command(kind, context):
    return kind == "template.apply" and isinstance(context, dict) and context.get("target") == "template_header"


def validate_template_header_command(request):
    context = request.context
    if not template_header_command(request.command_type, context):
        raise ValueError("svg_template_header_operation_invalid")
    if set(context) - {"target", "action", "request", "tenant_id"}:
        raise ValueError("svg_template_header_operation_invalid")
    action = context.get("action")
    if action not in {"apply", "rollback"}:
        raise ValueError("svg_template_header_operation_invalid")
    model = HeaderApplyRequest if action == "apply" else HeaderRollbackRequest
    parsed = model.model_validate(context.get("request"))
    if request.expected_revision != parsed.expected_revision:
        raise ValueError("svg_template_header_revision_mismatch")
    return action, parsed


class WorkspaceTemplateHeaderOperationHandler:
    def __init__(self, *, session_factory=async_session_maker):
        self._session_factory = session_factory

    @lifecycle_operation_timing
    async def execute(self, context):
        from types import SimpleNamespace
        from services.svg_template_page_lifecycle import prepare_template_page_rebind, apply_prepared_template_page

        claim = context.claim
        try:
            action, request = validate_template_header_command(SimpleNamespace(command_type=claim.kind,
                context=claim.request_payload.get("context"), expected_revision=claim.expected_revision))
        except ValueError as error:
            raise NonRetryableWorkspaceOperationError("svg_template_header_operation_invalid") from error
        await context.raise_if_cancelled()
        async with self._session_factory() as session:
            try:
                deck, slides, old = await load_deck(session, claim.presentation_id, claim.expected_revision)
                if action == "apply":
                    require_whole_deck(slides, request.slide_ids)
                    target = await target_snapshot(session, old, request.template_revision, request.template_id)
                else:
                    target = await previous_snapshot(session, deck, slides)
                candidates = await preview_pages(session, deck, slides, old, target)
                if action == "apply" and not hmac.compare_digest(candidates["previewDigest"], request.preview_digest):
                    raise ValueError("svg_template_header_preview_stale")
                prepared = []
                # Prepare every page before mutating any ORM row. A failure leaves the old deck intact.
                for index, (slide, candidate) in enumerate(zip(slides, candidates["slides"], strict=True)):
                    await context.raise_if_cancelled()
                    item = await prepare_template_page_rebind(session, deck, slide, target,
                        old_snapshot=old, context=candidate["context"], index=index, count=len(slides),
                        operation_id=claim.operation_id, attempt_token=claim.attempt_token,
                        expected_revision=claim.expected_revision)
                    if body_structure(item["svg_content"]) != body_structure(slide.svg_content):
                        raise ValueError("svg_template_header_body_changed")
                    if item["svg_content"] != candidate["svg"]:
                        raise ValueError("svg_template_header_preview_stale")
                    prepared.append(item)
                await context.raise_if_cancelled()
                history = await checkpoint_header(session, deck, slides, old)
                for slide, item in zip(slides, prepared, strict=True):
                    apply_prepared_template_page(slide, item)
                    session.add(slide)
                metadata = deepcopy(deck.theme["svg"])
                metadata.update(styleSnapshot=target, templatePin=deepcopy(target["svg_template"]["template_pin"]))
                metadata[HISTORY_KEY] = history
                for key in ("advisory", "visualReview", "finalPptxReview", "qualityRecoveryPublication"):
                    metadata.pop(key, None)
                deck.theme = {**deck.theme, "svg": metadata}
                session.add(deck)
                result = {"kind": "template.apply", "target": "template_header", "action": action,
                    "templatePin": target["svg_template"]["template_pin"], "page_count": len(slides),
                    "restoreVersionId": history["versionId"], "previewDigest": candidates["previewDigest"]}
                with observe_lifecycle_stage("publicationWallMillis", phase="publication"):
                    revision = await publish_presentation_revision(session, presentation_id=deck.id,
                        expected_revision=claim.expected_revision, operation_id=claim.operation_id,
                        attempt_token=claim.attempt_token, result=result, operation_kind=claim.kind)
                    await session.commit()
                return WorkspaceOperationResult(payload=result, result_revision=revision)
            except PresentationPublicationConflict as error:
                await session.rollback()
                if str(error) in {"stale_operation_fence", "stale_operation_event_fence"}:
                    raise WorkspaceOperationLeaseLost("operation_lease_lost") from error
                raise NonRetryableWorkspaceOperationError("revision_conflict") from error
            except (ValueError, HTTPException) as error:
                await session.rollback()
                raw = error.detail if isinstance(error, HTTPException) else str(error)
                code = raw if isinstance(raw, str) and raw.replace("_", "").isalnum() else "svg_template_header_apply_rejected"
                raise NonRetryableWorkspaceOperationError(code) from error
