"""Bounded, operation-bound transport of immutable template font manifests."""
from __future__ import annotations

import hashlib
import json
import re

from services.isolated_worker_contracts import ArtifactRef
from services.svg_templates.frame_fonts import MAX_FONT_BYTES, resolve_font_manifest

# The admitted aggregate font bytes, base64 encoded, plus bounded JSON metadata.
MAX_FONT_MANIFEST_BYTES = ((MAX_FONT_BYTES + 2) // 3) * 4 + 1024 * 1024


def encode_font_manifest(manifest: dict) -> bytes:
    entries = resolve_font_manifest(manifest)
    if sum(len(content) for _, content in entries) > MAX_FONT_BYTES:
        raise ValueError("svg_template_font_manifest_bytes_exceeded")
    payload = json.dumps(manifest, ensure_ascii=False, separators=(",", ":")).encode()
    if len(payload) > MAX_FONT_MANIFEST_BYTES:
        raise ValueError("svg_export_font_manifest_too_large")
    return payload


def font_manifest_reference(value, job) -> ArtifactRef | None:
    if "fontManifestRef" not in value:
        return None
    binding = value["fontManifestRef"]
    if ("fontManifest" in value or not isinstance(binding, dict)
            or set(binding) != {"artifactRef", "manifestDigest"}
            or not isinstance(binding["manifestDigest"], str)
            or re.fullmatch(r"sha256:[0-9a-f]{64}", binding["manifestDigest"]) is None
            or not isinstance(binding["artifactRef"], dict)):
        raise ValueError("svg_export_font_manifest_reference_invalid")
    ref = ArtifactRef.from_wire(binding["artifactRef"])
    if (ref.kind != "checkpoint" or ref.media_type != "application/json"
            or ref.owner_id != job.input_artifact.owner_id
            or ref.tenant_id != job.input_artifact.tenant_id
            or ref.created_by_operation_id != job.operation_id
            or ref.created_by_operation_id != job.input_artifact.created_by_operation_id
            or ref.retention_class != "ephemeral"):
        raise ValueError("svg_export_font_manifest_binding_mismatch")
    if not 0 < ref.size_bytes <= MAX_FONT_MANIFEST_BYTES:
        raise ValueError("svg_export_font_manifest_too_large")
    return ref


def load_font_manifest(value, job, store):
    ref = font_manifest_reference(value, job)
    if ref is None:
        return value.get("fontManifest")
    payload = store.read(ref)
    if len(payload) != ref.size_bytes or hashlib.sha256(payload).hexdigest() != ref.sha256:
        raise ValueError("svg_export_font_manifest_artifact_mismatch")
    manifest = json.loads(payload)
    if not isinstance(manifest, dict) or manifest.get("digest") != value["fontManifestRef"]["manifestDigest"]:
        raise ValueError("svg_export_font_manifest_digest_mismatch")
    entries = resolve_font_manifest(manifest)
    if sum(len(content) for _, content in entries) > MAX_FONT_BYTES:
        raise ValueError("svg_template_font_manifest_bytes_exceeded")
    return manifest
