"""Private Studio records backed by the existing owner-scoped artifact store."""

import asyncio
import base64
from copy import deepcopy
import re
from pathlib import Path
from uuid import UUID, uuid5

from models.sql.public_artifact import ArtifactRef
from services.artifact_store import ArtifactStoreError, configured_public_artifact_service
from utils.hashing import canonical_json_sha256, sha256_hex


_SOURCE = ("presentation-pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation")
_JSON = ("source-manifest", "application/json")
_NO_TENANT = "studio-v2:no-tenant"
_SCOPE_ERROR = "studio_v2_asset_scope_invalid"
_INVALID = "studio_v2_asset_invalid"
_IMAGE = re.compile(
    r"data:image/[\w.+-]+;base64,(?P<body>[A-Za-z0-9+/]+=*)(?=[\"')])",
    re.ASCII | re.IGNORECASE,
)
_IMAGE_START = re.compile(r"data:image/", re.ASCII | re.IGNORECASE)


def _principal(scope):
    owner, tenant = scope
    if not isinstance(owner, UUID):
        raise ValueError(_SCOPE_ERROR)
    if tenant is None:
        return owner, _NO_TENANT
    if (not isinstance(tenant, str) or not 1 <= len(tenant) <= 128
            or tenant != tenant.strip() or tenant == _NO_TENANT):
        raise ValueError(_SCOPE_ERROR)
    return owner, tenant


async def _save(session, scope, operation_id, payload, format_pair):
    owner, tenant = _principal(scope)
    # ArtifactRef requires a creator UUID even for edits outside an operation.
    creator = operation_id if operation_id is not None else uuid5(owner, f"studio-v2:editor:{tenant}")
    kind, media_type = format_pair
    ref = await configured_public_artifact_service().persist_bytes(
        session, owner_id=owner, tenant_id=tenant, kind=kind, media_type=media_type,
        payload=payload, created_by_operation_id=creator, retention_class="published",
    )
    return ref.model_dump(mode="json", by_alias=True)


async def _resolve(session, scope, raw, formats):
    owner, tenant = _principal(scope)
    try:
        ref = ArtifactRef.model_validate(raw)
    except ValueError:
        raise ValueError(_INVALID) from None
    if (ref.owner_id, ref.tenant_id) != (owner, tenant):
        raise ValueError(_SCOPE_ERROR)
    if ((ref.kind, ref.media_type) not in formats or ref.retention_class != "published"
            or canonical_json_sha256(raw) != canonical_json_sha256(ref.model_dump(mode="json", by_alias=True))):
        raise ValueError(_INVALID)
    service = configured_public_artifact_service()
    try:
        current = await service.resolve_ref(
            session, artifact_id=ref.artifact_id, owner_id=owner, tenant_id=tenant,
            expected_digest=ref.sha256, check_object=False,
        )
        if current != ref:
            raise ValueError(_INVALID)
        return service, current
    except ArtifactStoreError:
        raise ValueError("studio_v2_asset_unavailable") from None


async def _load(session, scope, raw, formats):
    service, current = await _resolve(session, scope, raw, formats)
    try:
        payload, _ = await service.read_verified_ref_bytes(current, max_bytes=max(1, current.size_bytes))
    except ArtifactStoreError:
        raise ValueError("studio_v2_asset_unavailable") from None
    return payload


async def save_source(session, scope, operation_id, path: Path) -> dict:
    _principal(scope)
    return await _save(session, scope, operation_id, await asyncio.to_thread(path.read_bytes), _SOURCE)


async def read_source(session, scope, ref: dict) -> bytes:
    return await _load(session, scope, ref, {_SOURCE})


async def saved_source_digest(session, scope, ref: dict) -> str:
    """Resolve the immutable source identity without downloading the deck again."""
    _, source = await _resolve(session, scope, ref, {_SOURCE})
    return source.sha256


def _decode(encoded):
    try:
        data = base64.b64decode(encoded, validate=True)
    except ValueError:
        raise ValueError(_INVALID) from None
    if not data or base64.b64encode(data) != encoded:
        raise ValueError(_INVALID)
    return data


_PNG = ("image-derivative", "image/png")
_JPEG = ("image-derivative", "image/jpeg")


def _image_format(data):
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return _PNG
    if data.startswith(b"\xff\xd8\xff"):
        return _JPEG
    # The store only accepts PNG/JPEG derivatives. Preserve other formats
    # losslessly as a JSON string containing just the canonical base64.
    return _JSON


def _checksum(scope, packed):
    owner, tenant = _principal(scope)
    return canonical_json_sha256([str(owner), tenant, packed])


async def pack_record(session, scope, operation_id, record: dict) -> dict:
    _principal(scope)
    packed = deepcopy(record)
    svg = packed.pop("svg", None)
    if not isinstance(svg, str) or "_assets" in packed or "_checksum" in packed:
        raise ValueError(_INVALID)
    preview = packed.pop("_preview_png", None)
    if "_preview_ref" in packed:
        raise ValueError(_INVALID)
    if preview is not None:
        receipt = packed["content"]["svgReceipt"]
        if (_image_format(preview) != _PNG or sha256_hex(preview) != receipt.get("png_sha256")
                or "studio_frame" not in receipt):
            raise ValueError(_INVALID)
        packed["_preview_ref"] = await _save(session, scope, operation_id, preview, _PNG)
    bound = packed.get("bound")
    if bound is not None and (not isinstance(bound, dict) or bound.pop("svg_content", None) != svg):
        raise ValueError(_INVALID)

    # Alternate literal spans and content digests. Never parse/reserialize XML
    # or substitute a token that could also occur in authored text.
    parts, images = [], {}
    cursor = 0
    for start in _IMAGE_START.finditer(svg):
        match = _IMAGE.match(svg, start.start())
        if not match:
            raise ValueError(_INVALID)
        encoded = match["body"].encode("ascii")
        data = _decode(encoded)
        digest = sha256_hex(data)
        if digest not in images:
            fmt = _image_format(data)
            payload = b'"' + encoded + b'"' if fmt == _JSON else data
            images[digest] = await _save(session, scope, operation_id, payload, fmt)
        parts.extend((svg[cursor:match.start("body")], digest))
        cursor = match.end("body")
    parts.append(svg[cursor:])
    packed["_assets"] = {"parts": parts, "images": images, "svg_sha256": sha256_hex(svg.encode())}
    packed["_checksum"] = _checksum(scope, packed)
    return packed


def _verified_record(scope, packed):
    record = deepcopy(packed)
    checksum = record.pop("_checksum", None)
    if checksum != _checksum(scope, record) or "svg" in record:
        raise ValueError(_INVALID)
    return record


async def preview_png(session, scope, packed: dict) -> bytes | None:
    record = _verified_record(scope, packed)
    if "_preview_ref" not in record:
        return None
    data = await _load(session, scope, record["_preview_ref"], {_PNG})
    if sha256_hex(data) != record["content"]["svgReceipt"].get("png_sha256"):
        raise ValueError(_INVALID)
    return data


async def unpack_record(session, scope, packed: dict) -> dict:
    record = _verified_record(scope, packed)
    record.pop("_preview_ref", None)
    assets = record.pop("_assets", None)
    if not isinstance(assets, dict) or set(assets) != {"parts", "images", "svg_sha256"}:
        raise ValueError(_INVALID)
    parts, images = assets["parts"], assets["images"]
    if (not isinstance(parts, list) or len(parts) % 2 != 1
            or not all(isinstance(part, str) for part in parts)
            or not isinstance(images, dict) or set(parts[1::2]) != set(images)):
        raise ValueError(_INVALID)

    encoded = {}
    for digest, ref in images.items():
        payload = await _load(session, scope, ref, {_PNG, _JPEG, _JSON})
        fmt = ref["kind"], ref["mediaType"]
        if fmt == _JSON:
            if not payload.startswith(b'"') or not payload.endswith(b'"'):
                raise ValueError(_INVALID)
            payload = _decode(payload[1:-1])
        if _image_format(payload) != fmt or sha256_hex(payload) != digest:
            raise ValueError(_INVALID)
        encoded[digest] = base64.b64encode(payload).decode("ascii")
    svg = "".join(encoded[part] if index % 2 else part for index, part in enumerate(parts))
    if sha256_hex(svg.encode()) != assets["svg_sha256"]:
        raise ValueError(_INVALID)
    bound = record.get("bound")
    if bound is not None:
        if not isinstance(bound, dict) or "svg_content" in bound:
            raise ValueError(_INVALID)
        bound["svg_content"] = svg
    record["svg"] = svg
    return record
