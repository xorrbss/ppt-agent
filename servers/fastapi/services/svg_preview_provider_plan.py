"""Provider bounds for the declared work of one saved-SVG preview."""
from __future__ import annotations

from dataclasses import dataclass

from services.public_operation_admission_models import ProviderRequestPlan
from services.generation_core.quality.advisory_record import content_digest
from services.generation_core.runtime.profile import resolve_svg_runtime_profile
from services.svg_contract import source_digest
from services.svg_remake_vector_offer import remake_vector_requirement, remake_picture_policy
from utils.structured_call_budget import PUBLIC_STRUCTURED_MAX_PHYSICAL_CALLS

SCHEMA = "svg-preview-provider-plan/v1"


@dataclass(frozen=True)
class SvgPreviewRequestPlan(ProviderRequestPlan):
    initial_limit: int = 1
    retry_limit: int = 0

    @property
    def initial_request_limit(self):
        return self.initial_limit

    @property
    def retry_request_limit(self):
        return self.retry_limit


def _plan(initial, retry):
    return SvgPreviewRequestPlan(slide_count=1, image_budget=0, repair_budget=0, vqa_budget=0,
        initial_limit=initial, retry_limit=retry)


def _binding(presentation, slide, mode):
    snapshot = (presentation.theme.get("svg") or {}).get("styleSnapshot") or {}
    return dict(presentationId=str(presentation.id), slideId=str(slide.id), revision=presentation.revision,
        mode=mode, svgDigest=source_digest(slide.svg_content),
        sourceDigest=source_digest((slide.content or {}).get("source") or ""),
        requirementDigest=content_digest(remake_vector_requirement(slide)), snapshotDigest=content_digest(snapshot))


def _stages(drawing_limit):
    # Each planner/selector invokes one structured logical call with the shared physical cap.
    initial = dict(author=1, infographicPlan=1, iconSelection=1, vectorDrawings=drawing_limit)
    retry = dict(infographicPlan=PUBLIC_STRUCTURED_MAX_PHYSICAL_CALLS - 1,
        iconSelection=PUBLIC_STRUCTURED_MAX_PHYSICAL_CALLS - 1,
        vectorDrawings=max(0, drawing_limit - 1))
    return initial, retry


def plan_svg_preview_requests(presentation, slide, mode):
    if mode != "author" or remake_vector_requirement(slide) is None:
        return _plan(1 if mode == "author" else 0, 0), None
    snapshot = (presentation.theme.get("svg") or {}).get("styleSnapshot") or {}
    policy = remake_picture_policy(snapshot)
    profile = resolve_svg_runtime_profile(source_reflow=False)
    drawing_limit = min(policy["max_calls"], max(0, profile.illustration_budget)) if policy is not None else 0
    initial, retry = _stages(drawing_limit)
    value = dict(schemaVersion=SCHEMA, binding=_binding(presentation, slide, mode),
        vectorBuild=dict(drawingCallLimit=drawing_limit, timeoutSeconds=profile.illustration_timeout_seconds),
        initialRequests=initial, retryRequests=retry)
    return _plan(sum(initial.values()), sum(retry.values())), {**value, "digest": content_digest(value)}


def validate_svg_preview_requests(value, presentation, slide, mode):
    refresh = mode == "author" and remake_vector_requirement(slide) is not None
    if not refresh:
        if value is not None:
            raise ValueError("svg_preview_provider_plan_mismatch")
        return _plan(1 if mode == "author" else 0, 0)
    if not isinstance(value, dict) or value.get("schemaVersion") != SCHEMA:
        raise ValueError("svg_preview_provider_plan_missing")
    unsigned = {key: item for key, item in value.items() if key != "digest"}
    build = value.get("vectorBuild")
    if value.get("digest") != content_digest(unsigned) or value.get("binding") != _binding(presentation, slide, mode) or not isinstance(build, dict):
        raise ValueError("svg_preview_provider_plan_mismatch")
    limit, timeout = build.get("drawingCallLimit"), build.get("timeoutSeconds")
    policy = remake_picture_policy((presentation.theme.get("svg") or {}).get("styleSnapshot") or {})
    if type(limit) is not int or limit < 0 or limit > (policy["max_calls"] if policy is not None else 0) or type(timeout) is not int or timeout <= 0:
        raise ValueError("svg_preview_provider_plan_mismatch")
    initial, retry = _stages(limit)
    if value.get("initialRequests") != initial or value.get("retryRequests") != retry:
        raise ValueError("svg_preview_provider_plan_mismatch")
    return _plan(sum(initial.values()), sum(retry.values()))
