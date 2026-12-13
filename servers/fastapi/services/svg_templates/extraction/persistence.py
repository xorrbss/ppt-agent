"""Bind extraction material to the registration that owns its original and its review."""
from __future__ import annotations

import asyncio
import json

from models.sql.public_artifact import ArtifactRef
from services.artifact_store import ArtifactStoreError, configured_public_artifact_service
from services.svg_templates.catalog import principal
from services.svg_templates.frame_fonts import artifact_digest
from utils.hashing import canonical_json_bytes

from .bundle import MAX_BYTES, SCHEMA, build_bundle, summary


def _serialize(bundle):
    body = canonical_json_bytes(bundle)
    if len(body) > MAX_BYTES:
        raise ValueError("svg_template_extraction_size_limit")
    return body


async def store_analysis(session, bundle, operation_id) -> dict:
    owner, tenant = principal()
    payload = await asyncio.to_thread(_serialize, bundle)
    ref = await configured_public_artifact_service().persist_bytes(
        session, owner_id=owner, tenant_id=tenant, kind="source-manifest",
        media_type="application/json", payload=payload, created_by_operation_id=operation_id,
        retention_class="published",
    )
    return {"artifact": ref.model_dump(mode="json", by_alias=True), "summary": summary(bundle),
            "source_digest": bundle["source_digest"], "package_digest": bundle["package_digest"]}


def _read_material(payload: bytes, record: dict, package) -> dict:
    data = json.loads(payload)
    if (not isinstance(data, dict) or data.get("schema_version") != SCHEMA
            or record.get("source_digest") != package.source_digest
            or record.get("package_digest") != package.digest
            or data.get("source_digest") != package.source_digest
            or data.get("package_digest") != package.digest
            or [p["source_page"] for p in data["pages"]] != [f.source_page for f in package.frames]
            or summary(data) != record.get("summary")):
        raise ValueError("svg_template_extraction_material_mismatch")
    return data


async def load_analysis(session, record: dict, package, *, operation_id=None) -> dict:
    owner, tenant = principal()
    ref = ArtifactRef.model_validate(record.get("artifact"))
    if ref.owner_id != owner or ref.tenant_id != tenant or ref.kind != "source-manifest":
        raise ValueError("svg_template_extraction_scope_mismatch")
    if operation_id is not None and str(ref.created_by_operation_id) != str(operation_id):
        raise ValueError("svg_template_extraction_operation_mismatch")
    store = configured_public_artifact_service()
    try:
        current = await store.resolve_ref(session, artifact_id=ref.artifact_id, owner_id=owner,
                                          tenant_id=tenant, expected_digest=ref.sha256, check_object=False)
        if (current.artifact_id != ref.artifact_id or current.sha256 != ref.sha256
                or current.owner_id != owner or current.tenant_id != tenant or current.kind != "source-manifest"
                or current.created_by_operation_id != ref.created_by_operation_id):
            raise ValueError("svg_template_extraction_operation_mismatch")
        payload, proof = await store.read_verified_ref_bytes(current, max_bytes=MAX_BYTES)
        if not proof.covers(current):
            raise ValueError("svg_template_extraction_material_mismatch")
    except ArtifactStoreError as error:
        raise ValueError("svg_template_extraction_unavailable") from error
    return await asyncio.to_thread(_read_material, payload, record, package)


def _retain_auto_selection(source: dict, case: dict) -> None:
    """Reuse verified page-local evidence only when refitting left every input intact."""
    review = source["checks"].get("quality_selection")
    if not review or "source_replay" not in source["checks"]:
        return
    # The original values are intentionally absent from the published artifact.
    # A changed slot, relation, asset, or probe invalidates the previous choice.
    def inputs(page):
        return canonical_json_bytes({
            **{k: v for k, v in page.items() if k not in {"design", "checks"}},
            "checks": {k: page["checks"][k] for k in ("structure", "replacement")},
        })

    if inputs(source) != inputs(case):
        return
    case["design"] = source["design"]
    case["checks"]["quality_selection"] = review


async def select_analysis(session, record: dict, original, selected, operation_id) -> dict:
    """Never publish excluded case assets or inferred relations fitted to excluded pages."""
    bundle = await load_analysis(session, record, original, operation_id=operation_id)
    if selected.digest == original.digest:
        return record
    lookup = {p["source_page"]: p for p in bundle["pages"]}
    fresh = []
    for frame in selected.frames:
        source = lookup[frame.source_page]
        page = {k: source[k] for k in ("source_page", "width", "height", "objects", "issues")}
        if "background" in source:
            page["background"] = source["background"]
        fresh.append({**page, "role": frame.role})
    filtered = await asyncio.to_thread(build_bundle, fresh, selected, design_level=bundle.get("design_level"))
    for case in filtered["pages"]:
        source = lookup[case["source_page"]]
        if filtered.get("design_level") == "auto":
            await asyncio.to_thread(_retain_auto_selection, source, case)
        for check in ("source_replay", "design_replay"):
            result = source["checks"].get(check)
            if result and (check == "source_replay" or source.get("design") == case.get("design")):
                case["checks"][check] = result
    if [p["source_page"] for p in fresh] == [p["source_page"] for p in bundle["pages"]]:
        filtered["visual_analysis"] = bundle["visual_analysis"]
    return await store_analysis(session, filtered, operation_id)


def attach_record(evidence: dict, record: dict) -> None:
    if evidence.get("digest") != artifact_digest({k: v for k, v in evidence.items() if k != "digest"}):
        raise ValueError("svg_template_review_evidence_mismatch")
    if any(evidence.get(key) != record.get(key) for key in ("source_digest", "package_digest")):
        raise ValueError("svg_template_extraction_material_mismatch")
    evidence["design_extraction"] = record
    evidence["digest"] = artifact_digest({k: v for k, v in evidence.items() if k != "digest"})
