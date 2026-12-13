"""Bounded CAS transport of repeated inline assets in immutable source proofs.

Only transport copies change. Receipts are reconstructed before their existing
font, template, source and canonical export identity checks run.
"""
from __future__ import annotations

import base64
import hashlib
import json

from services.isolated_worker_contracts import ArtifactRef

KEY = "sourceProofTransport"
VERSION = "svg-source-proof-blobs/v3"
LEGACY_VERSION = "svg-source-proof-blobs/v2"
MAX_BLOBS = 256
MAX_BLOB_BYTES = 32 * 1024 * 1024
MAX_POOL_BYTES = 32 * 1024 * 1024
# Bound restored structures plus the shared immutable asset pool. Repeated
# references retain one string object, not one asset allocation per receipt.
# Legacy v2 keeps its logical-size accounting. Wire and pool limits are unchanged.
MAX_EXPANDED_BYTES = 512 * 1024 * 1024
MAX_NODES = 1_000_000
MAX_DEPTH = 64
MARKER = "$sourceProofBlob"


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(value):
    digest = hashlib.sha256()
    for chunk in json.JSONEncoder(ensure_ascii=False, sort_keys=True, separators=(",", ":")).iterencode(value):
        digest.update(chunk.encode())
    return digest.hexdigest()


def _shared_size(digest, size, seen):
    if digest not in seen:
        seen.add(digest)
        return size
    # Conservatively charge each repeated reference rather than zero bytes.
    return len(_json({MARKER: digest}).encode())


def _walk(value, inline, *, budget, depth=0):
    budget[0] += 1
    if budget[0] > MAX_NODES or depth > MAX_DEPTH:
        raise ValueError("svg_source_proof_structure_limit")
    if isinstance(value, dict):
        result, size = {}, 2 + max(0, len(value) - 1)
        for key, item in value.items():
            if not isinstance(key, str) or key == MARKER:
                raise ValueError("svg_source_proof_marker_invalid")
            child, length = (inline(item) if key == "data_base64" else
                             _walk(item, inline, budget=budget, depth=depth + 1))
            result[key] = child
            size += len(_json(key).encode()) + 1 + length
    elif isinstance(value, list):
        result, size = [], 2 + max(0, len(value) - 1)
        for item in value:
            child, length = _walk(item, inline, budget=budget, depth=depth + 1)
            result.append(child)
            size += length
    else:
        result, size = value, len(_json(value).encode())
    if size > MAX_EXPANDED_BYTES:
        raise ValueError("svg_source_proof_expansion_limit")
    return result, size


def pack_source_proofs(bundle):
    """Return a new wire tree and canonical JSON checkpoints, without changing proofs."""
    if KEY in bundle:
        raise ValueError("svg_source_proof_transport_duplicate")
    blobs, cached, total, seen = {}, {}, 0, set()

    def pack(item):
        nonlocal total
        if not isinstance(item, str) or len(item) + 2 > MAX_BLOB_BYTES:
            raise ValueError("svg_source_proof_blob_invalid")
        if item not in cached:
            binary = base64.b64decode(item, validate=True)
            if not binary or base64.b64encode(binary).decode("ascii") != item:
                raise ValueError("svg_source_proof_blob_invalid")
            payload = _json(item).encode("ascii")
            digest = hashlib.sha256(payload).hexdigest()
            if digest not in blobs:
                total += len(payload)
                if len(blobs) >= MAX_BLOBS or total > MAX_POOL_BYTES:
                    raise ValueError("svg_source_proof_blob_limit")
                blobs[digest] = payload
            cached[item] = digest
        digest = cached[item]
        return {MARKER: digest}, _shared_size(digest, len(item) + 2, seen)

    slides, digests, expanded, budget = [], [], 0, [0]
    for slide in bundle["slides"]:
        receipt = slide.get("sourcePreservation")
        packed, length = _walk(receipt, pack, budget=budget)
        expanded += length
        if expanded > MAX_EXPANDED_BYTES:
            raise ValueError("svg_source_proof_expansion_limit")
        slides.append({**slide, **({"sourcePreservation": packed} if "sourcePreservation" in slide else {})})
        digests.append(_digest(receipt))
    if not blobs:
        return bundle, {}
    return {**bundle, "slides": slides, KEY: {"schemaVersion": VERSION,
        "receiptDigests": digests, "sharedBytes": expanded, "blobs": {}}}, blobs


async def persist_source_proofs(bundle, *, service, session, claim, tenant_id):
    """Use the same admitted immutable JSON checkpoint contract as other proofs."""
    from services.public_export_operation import _worker_ref

    packed, blobs = pack_source_proofs(bundle)
    references = []
    for digest, payload in blobs.items():
        reference = await service.persist_bytes(
            session, owner_id=claim.owner_id, tenant_id=tenant_id, kind="checkpoint",
            payload=payload, media_type="application/json",
            created_by_operation_id=claim.operation_id, retention_class="ephemeral")
        references.append(reference)
        packed[KEY]["blobs"][digest] = _worker_ref(reference).to_wire()
    return packed, references


def source_proof_references(bundle, job):
    """Validate every CAS authority and expansion budget before any blob read."""
    if KEY not in bundle:
        return ()
    metadata = bundle[KEY]
    version = metadata.get("schemaVersion") if isinstance(metadata, dict) else None
    size_key = "sharedBytes" if version == VERSION else "expandedBytes"
    if (not isinstance(metadata, dict)
            or set(metadata) != {"schemaVersion", "receiptDigests", size_key, "blobs"}
            or version not in {VERSION, LEGACY_VERSION}
            or not isinstance(metadata["blobs"], dict) or not 1 <= len(metadata["blobs"]) <= MAX_BLOBS
            or not isinstance(metadata["receiptDigests"], list)
            or len(metadata["receiptDigests"]) != len(bundle["slides"])
            or type(metadata[size_key]) is not int
            or not 0 < metadata[size_key] <= MAX_EXPANDED_BYTES):
        raise ValueError("svg_source_proof_transport_invalid")
    refs, total = {}, 0
    for digest, wire in metadata["blobs"].items():
        ref = ArtifactRef.from_wire(wire)
        if (digest != ref.sha256 or ref.kind != "checkpoint" or ref.media_type != "application/json"
                or ref.owner_id != job.input_artifact.owner_id or ref.tenant_id != job.input_artifact.tenant_id
                or ref.created_by_operation_id != job.operation_id
                or ref.created_by_operation_id != job.input_artifact.created_by_operation_id
                or ref.retention_class != "ephemeral" or not 0 < ref.size_bytes <= MAX_BLOB_BYTES):
            raise ValueError("svg_source_proof_blob_binding_mismatch")
        refs[digest] = ref
        total += ref.size_bytes
    if total > MAX_POOL_BYTES:
        raise ValueError("svg_source_proof_blob_limit")
    used = set()

    def measure(item):
        if not isinstance(item, dict) or set(item) != {MARKER} or not isinstance(item[MARKER], str):
            raise ValueError("svg_source_proof_marker_invalid")
        digest = item[MARKER]
        if digest not in refs:
            raise ValueError("svg_source_proof_blob_missing")
        size = (_shared_size(digest, refs[digest].size_bytes, used)
                if version == VERSION else refs[digest].size_bytes)
        used.add(digest)
        return item, size

    budget, expanded = [0], 0
    for slide in bundle["slides"]:
        _, length = _walk(slide.get("sourcePreservation"), measure, budget=budget)
        expanded += length
        if expanded > MAX_EXPANDED_BYTES:
            raise ValueError("svg_source_proof_expansion_limit")
    if used != set(refs) or expanded != metadata[size_key]:
        raise ValueError("svg_source_proof_transport_size_mismatch")
    return tuple(refs.values())


def restore_source_proofs(bundle, job, store):
    refs = source_proof_references(bundle, job)
    if not refs:
        return bundle
    pool = {}
    for ref in refs:
        payload = store.read(ref)
        if len(payload) != ref.size_bytes or hashlib.sha256(payload).hexdigest() != ref.sha256:
            raise ValueError("svg_source_proof_blob_digest_mismatch")
        value = json.loads(payload)
        if not isinstance(value, str) or _json(value).encode("utf-8") != payload:
            raise ValueError("svg_source_proof_blob_encoding_invalid")
        binary = base64.b64decode(value, validate=True)
        if not binary or base64.b64encode(binary).decode("ascii") != value:
            raise ValueError("svg_source_proof_blob_encoding_invalid")
        pool[ref.sha256] = value

    seen = set()

    def restore(item):
        digest = item[MARKER]
        value = pool[digest]
        size = (_shared_size(digest, len(value) + 2, seen)
                if bundle[KEY]["schemaVersion"] == VERSION else len(value) + 2)
        return value, size

    slides, budget = [], [0]
    for slide, digest in zip(bundle["slides"], bundle[KEY]["receiptDigests"], strict=True):
        receipt, _ = _walk(slide.get("sourcePreservation"), restore, budget=budget)
        if _digest(receipt) != digest:
            raise ValueError("svg_source_proof_receipt_digest_mismatch")
        slides.append({**slide, **({"sourcePreservation": receipt} if "sourcePreservation" in slide else {})})
    return {**{key: value for key, value in bundle.items() if key != KEY}, "slides": slides}
