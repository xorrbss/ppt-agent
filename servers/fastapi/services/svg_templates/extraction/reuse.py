"""Reuse verified, value-free extraction computations across isolated registrations.

The durable operation only indexes material already retained by the template.
The admitted PPTX, frame package, review and AI request remain live inputs.
"""
from __future__ import annotations

import asyncio
from uuid import UUID

from sqlalchemy import select

from models.sql.svg_template import SvgTemplate, SvgTemplateVersion
from models.sql.workspace import WorkspaceOperation
from services.references import ReferenceProviderError, admit_reference_snapshot
from services.svg_templates.catalog import analysis_scope, principal, scoped
from services.svg_templates.frame_fonts import artifact_digest
from utils.get_env import env_bool
from utils.hashing import canonical_json_digest

from .bundle import SCHEMA, _validate_pages, build_bundle
from .font_metrics import measurement_fonts, pinned_measurements
from .persistence import load_analysis

# Bump when a calculation, measurement or selection rule changes without a wire change.
CALCULATION_REVISION = "svg-template-computation/v1"
_RECENT_LIMIT = 64
_MISMATCH = "svg_template_extraction_material_mismatch"


def _key(pages, package, values, payload, owner, tenant, hashes):
    from services.svg_templates.skill_extraction.request import EXTRACTION_EFFORT, EXTRACTION_MODEL

    _validate_pages(pages, package)
    try:
        fonts = measurement_fonts(pages, hashes)
    except OSError:
        # A missing or unreadable measurement dependency cannot prove equivalence.
        return None
    # Asset and snapshot IDs change on every upload. All analysis options,
    # including future options, default to participating in the key.
    options = {k: v for k, v in payload.items()
               if k not in {"template_id", "source_snapshot_id", "expected_head_revision"}}
    return canonical_json_digest({
        "revision": CALCULATION_REVISION, "schema": SCHEMA, "compiler": package.compiler_version,
        "owner": str(owner), "tenant": tenant, "source": package.source_digest, "package": package.digest,
        "font_manifest": package.font_manifest.digest, "fonts": fonts,
        "pages": pages, "options": options, "model": EXTRACTION_MODEL, "effort": EXTRACTION_EFFORT,
        # SourceValues already verifies text, cell and media hashes against these
        # page objects. Bind availability too, including any omitted images.
        "captured": [[number, sorted(entries)] for number, entries in sorted(values.pages.items())],
    })


async def _candidate(session, key, operation_id):
    # Bound the search before examining JSON checkpoints. Never fetch a historical
    # package, font bytes, preview images or conversation just to look for a hit.
    op = WorkspaceOperation
    recent = (select(op.id, op.created_at, op.request_payload, op.result)
              .where(*analysis_scope(*principal()), op.state == "succeeded", op.id != operation_id)
              .order_by(op.created_at.desc(), op.id.desc()).limit(_RECENT_LIMIT).subquery())
    fields = recent.c
    request = fields.request_payload["generation_settings", "svg_template_registration"]
    row = (await session.execute(select(
        fields.id, request["template_id"].as_string(), request["expected_head_revision"].as_integer(),
        request["source_snapshot_id"].as_string(), fields.result["source_snapshot_id"].as_string(),
        fields.result["review_evidence"],
    ).where(fields.result["extraction_computation", "key"].as_string() == key)
        .order_by(fields.created_at.desc(), fields.id.desc()).limit(1))).first()
    if row is None:
        return None
    origin, template_id, revision, snapshot_id, saved_snapshot, evidence = row
    if (type(revision) is not int or not isinstance(template_id, str) or not isinstance(snapshot_id, str)
            or snapshot_id != saved_snapshot or not isinstance(evidence, dict)):
        raise ValueError(_MISMATCH)
    template = await session.scalar(select(SvgTemplate).where(
        SvgTemplate.id == UUID(template_id), *scoped(SvgTemplate), SvgTemplate.archived.is_(False)))
    if template is None:
        return None
    record = evidence.get("design_extraction")
    if (not isinstance(record, dict) or evidence.get("digest") != artifact_digest(
            {k: v for k, v in evidence.items() if k != "digest"})):
        raise ValueError(_MISMATCH)
    if template.head_revision == revision:
        # The same template's next draft replaces its predecessor at admission.
        if template.draft_operation_id not in (origin, operation_id):
            return None
    elif template.head_revision == revision + 1:
        version = await session.scalar(select(SvgTemplateVersion.review_evidence).where(
            SvgTemplateVersion.template_id == template.id, *scoped(SvgTemplateVersion),
            SvgTemplateVersion.revision == template.head_revision,
            SvgTemplateVersion.source_snapshot_id == UUID(snapshot_id)))
        if not version or version.get("design_extraction") != record:
            return None  # The approved frame set differs from the draft.
    else:
        return None
    return origin, UUID(snapshot_id), record


async def _reuse(session, candidate, package, level):
    origin, snapshot_id, record = candidate
    try:
        snapshot = await admit_reference_snapshot(session, snapshot_id=snapshot_id)
    except ReferenceProviderError as error:
        raise ValueError("svg_template_extraction_unavailable") from error
    if (snapshot.provider_id != "uploaded_document" or len(snapshot.asset_bindings) != 1
            or snapshot.asset_bindings[0].sha256.removeprefix("sha256:")
            != package.source_digest.removeprefix("sha256:")):
        raise ValueError(_MISMATCH)
    bundle = await load_analysis(session, record, package, operation_id=origin)
    if bundle.get("design_level") != level:
        raise ValueError(_MISMATCH)
    # Select only deterministic outputs. The current operation builds its own
    # review, visual evidence and retained artifact even on a hit.
    return {"schema_version": SCHEMA, "source_digest": package.source_digest,
            "package_digest": package.digest, "pages": bundle["pages"], "library": bundle["library"],
            "holdout": bundle["holdout"], "design_level": level, "visual_analysis": None}


async def registration_bundle(session, *, operation_id, package, pages, values, payload):
    level = payload.get("extraction_design_level")
    key = None
    hashes = {}
    if (env_bool("SVG_TEMPLATE_EXTRACTION_CACHE", True)
            and "ai_improve" not in payload and "improvement_source" not in payload):
        key = await asyncio.to_thread(_key, pages, package, values, payload, *principal(), hashes)
    if key:
        candidate = await _candidate(session, key, operation_id)
        if candidate is not None:
            return await _reuse(session, candidate, package, level), {"key": key, "reused": True}
    with pinned_measurements(hashes if key else None):
        bundle = await asyncio.to_thread(build_bundle, pages, package, source_values=values, design_level=level)
    return bundle, ({"key": key, "reused": False} if key and hashes else None)
