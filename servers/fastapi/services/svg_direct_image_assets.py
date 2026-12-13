"""Owner-checked, local raster input for direct edits. No client locators."""
from __future__ import annotations

import asyncio
import base64
import io
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

from PIL import Image
from sqlalchemy import select

from models.sql.image_asset import ImageAsset
from models.sql.workspace import WorkspaceAsset, WorkspaceConversation, WorkspaceMessage, WorkspaceMessageAttachment
from services.assets import AssetGateway, AssetGatewayError, AssetKind, DEFAULT_ASSET_POLICY_REGISTRY
from services.svg_direct_edit import CropImage, ReplaceImage, _target
from services.svg_image_derivative import build_model_preview
from services.workspace_service import WorkspaceServiceError
from utils.hashing import sha256_hex
from utils.owner_context import get_current_owner_id, get_current_tenant_id

_RASTER = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp"}
_LIMIT = DEFAULT_ASSET_POLICY_REGISTRY.require(AssetKind.IMAGE).max_bytes
_INVALID = "svg_direct_image_unavailable"


def image_slot(deck, slide, assets, path):
    if (not assets or not get_current_tenant_id() or not get_current_owner_id()
            or get_current_owner_id() != deck.owner_id or slide.owner_id != deck.owner_id
            or slide.presentation != deck.id or assets[0].presentation_id != deck.id):
        raise ValueError(_INVALID)
    from services.svg_document_mutations import rebound_placement

    source, screen, _ = assets
    rebound = rebound_placement(slide.svg_content, source, screen, revision=screen.slide_revision,
                                page_index=slide.content["svgAssetManifest"].get("sourcePageIndex", slide.index))
    if rebound.digest != screen.digest:
        raise ValueError(_INVALID)
    key = _target(ET.fromstring(slide.svg_content), path, "image").get("href")
    slot = next((s for s in source.slots if s.slot_id == key), None)
    placed = [p for p in screen.placements if p.slot_id == key]
    if (not slot or len(placed) != 1 or slot.policy.required or not slot.policy.allow_omit
            or slot.policy.kind not in {"selected_supporting", "selected_decorative"}
            or slot.referenced_by_body or slot.preservation_class == "critical"
            or slot.source_locator.source_format != "image" or slot.extraction_kind != "direct_image"
            or slot.screen_policy.fit != "contain" or slot.export_policy.fit != "contain"
            or placed[0].crop is not None or placed[0].transform != (1, 0, 0, 1, 0, 0)):
        raise ValueError(_INVALID)
    return slot, placed[0]


def _read(path, expected):
    with path.open("rb") as stream:
        payload = stream.read(_LIMIT + 1)
    if not payload or len(payload) > _LIMIT or sha256_hex(payload) != expected:
        raise ValueError(_INVALID)
    return payload


async def _canonical(session, asset_id, digest, conversation=None):
    gateway = AssetGateway()
    args = dict(asset_id=asset_id, kind=AssetKind.IMAGE, conversation_id=conversation)
    binding, path = await gateway.resolve_for_processing(session, **args)
    if (binding.sha256 != digest or binding.media_type not in _RASTER or binding.size_bytes > _LIMIT
            or binding.conversation_id != conversation):
        raise ValueError(_INVALID)
    payload = await asyncio.to_thread(_read, path, digest)
    if len(payload) != binding.size_bytes or await gateway.bind(session, **args) != binding:
        raise ValueError(_INVALID)
    return payload, binding.media_type


def _attachments(deck):
    # Live authorization and the immutable user message must agree.
    a, m, c, w = WorkspaceMessageAttachment, WorkspaceMessage, WorkspaceConversation, WorkspaceAsset
    owner = get_current_owner_id()
    if not owner or deck.owner_id != owner or not get_current_tenant_id():
        raise ValueError(_INVALID)
    return (select(w).select_from(w).join(c, c.id == w.conversation_id)
            .join(m, m.conversation_id == c.id).join(a, a.message_id == m.id)
            .where(c.presentation_id == deck.id, c.owner_id == owner, c.owner_scope == str(owner),
                   m.owner_id == owner, m.role == "user", a.owner_id == owner, w.owner_id == owner,
                   a.asset_id == w.id, a.asset_id_snapshot == w.id, a.asset_sha256 == w.sha256,
                   a.size_bytes == w.size_bytes, a.media_type == w.media_type, a.asset_failure_code.is_(None),
                   w.state == "ready", w.deleted_at.is_(None), w.failure_code.is_(None),
                   w.media_type.in_(tuple(_RASTER)), w.size_bytes.between(1, _LIMIT)))


async def attachment(session, deck, asset_id, digest, *, lock=False):
    query = _attachments(deck).where(WorkspaceAsset.id == asset_id, WorkspaceAsset.sha256 == digest)
    if lock:
        query = query.with_for_update()
    asset = await session.scalar(query.execution_options(populate_existing=True))
    if asset is None:
        raise ValueError(_INVALID)
    return await _canonical(session, asset.id, digest, asset.conversation_id)


async def original_bytes(session, deck, slot, *, lock=False):
    """Read without invoking legacy canonicalization, which commits its own transaction."""
    from services.assets.compatibility import _resolve_image_source, _resolve_registered_source_image
    from services.source_images.registry import source_image_storage_directory
    from services.workspace_asset_service import inspect_workspace_document_asset
    from utils.asset_directory_utils import get_images_directory

    query = select(ImageAsset).where(ImageAsset.id == slot.source_asset_id, ImageAsset.owner_id == deck.owner_id)
    if lock:
        query = query.with_for_update()
    row = await session.scalar(query.execution_options(populate_existing=True))
    extras = row.extras if row and isinstance(row.extras, dict) else {}
    if (deck.owner_id != get_current_owner_id() or not deck.owner_id or not get_current_tenant_id()
            or extras.get("presentation_id") != str(deck.id) or extras.get("digest") != slot.source_sha256
            or extras.get("mime_type") not in _RASTER):
        raise ValueError(_INVALID)
    locator = extras.get("source_locator") or {}
    if locator.get("workspaceAssetId") is not None:
        await attachment(session, deck, uuid.UUID(locator["workspaceAssetId"]), slot.source_sha256, lock=lock)
    if row.canonical_asset_id:
        if lock:
            await session.scalar(select(WorkspaceAsset).where(WorkspaceAsset.id == row.canonical_asset_id,
                WorkspaceAsset.owner_id == deck.owner_id).with_for_update().execution_options(populate_existing=True))
        payload, mime = await _canonical(session, row.canonical_asset_id, slot.source_sha256)
    else:
        if row.canonicalization_error_code:
            raise ValueError(_INVALID)
        if row.is_uploaded:
            path, digest = await _resolve_registered_source_image(
                session, row=row, source_image_root=source_image_storage_directory())
        elif extras.get("asset_offer_kind"):
            root = Path(get_images_directory())
            expected = root / "svg-asset-offer" / (slot.source_sha256 + _RASTER[extras["mime_type"]])
            if Path(row.path) != expected:
                raise ValueError(_INVALID)
            _, path = await asyncio.to_thread(_resolve_image_source, root, row.path)
            digest = slot.source_sha256
        else:
            raise ValueError(_INVALID)
        _, mime, size, actual, _ = await inspect_workspace_document_asset(source_path=str(path), original_name=path.name)
        if size > _LIMIT or actual != digest or digest != slot.source_sha256:
            raise ValueError(_INVALID)
        payload = await asyncio.to_thread(_read, path, digest)
    if mime != extras["mime_type"]:
        raise ValueError(_INVALID)
    return payload, mime


def _thumbnail(payload, mime, asset_id, digest):
    preview = build_model_preview(payload, expected_media_type=mime, max_edge=256, min_edge=128,
                                  max_bytes=320 * 1024, max_source_pixels=16_777_216)
    if preview.source_sha256 != digest or preview.media_type != "image/png":
        raise ValueError(_INVALID)
    return {"id": str(asset_id), "sha256": digest, "png": base64.b64encode(preview.payload).decode("ascii")}


async def image_options(session, deck, slide, assets, path):
    slot, placed = image_slot(deck, slide, assets, path)
    payload, mime = await original_bytes(session, deck, slot)
    await asyncio.to_thread(verify_screen, slot, placed, payload, mime)
    current = await asyncio.to_thread(_thumbnail, payload, mime, slot.source_asset_id, slot.source_sha256)
    approved = _attachments(deck).with_only_columns(WorkspaceAsset.id)
    query = (select(WorkspaceAsset).where(WorkspaceAsset.id.in_(approved), WorkspaceAsset.sha256 != slot.source_sha256)
             .order_by(WorkspaceAsset.created_at.desc(), WorkspaceAsset.id).limit(12))
    choices = []
    for asset in (await session.scalars(query)).all():
        try:
            data, mime = await _canonical(session, asset.id, asset.sha256, asset.conversation_id)
            choices.append(await asyncio.to_thread(_thumbnail, data, mime, asset.id, asset.sha256))
        except (AssetGatewayError, WorkspaceServiceError, ValueError, OSError):
            continue
    return {"original": current, "choices": choices}


def verify_screen(slot, placed, payload, mime):
    # Recreate the sealed screen recipe, including for a subsequently resized box.
    screen = placed.derivative
    edge = max(screen.width, screen.height)
    proof = build_model_preview(payload, expected_media_type=mime, max_bytes=_LIMIT, max_edge=edge, min_edge=edge)
    if (proof.source_sha256 != slot.source_sha256 or proof.source_appearance_sha256 != slot.source_appearance_sha256
            or proof.sha256 != screen.sha256 or proof.recipe_digest != screen.recipe_digest):
        raise ValueError(_INVALID)


def crop_png(payload, mime, change: CropImage):
    # Full-resolution, oriented sRGB pixels. Neither the browser thumbnail nor
    # the placed screen derivative is a source for a crop.
    decoded = build_model_preview(payload, expected_media_type=mime, max_bytes=_LIMIT,
        max_edge=16384, min_edge=16384, max_source_pixels=16_777_216)
    if decoded.source_sha256 != change.original_sha256:
        raise ValueError(_INVALID)
    with Image.open(io.BytesIO(decoded.payload)) as image:
        w, h = image.size
        box = (round(w * change.left / 100), round(h * change.top / 100),
               round(w * (100-change.right) / 100), round(h * (100-change.bottom) / 100))
        if box == (0, 0, w, h) or box[0] >= box[2] or box[1] >= box[3]:
            raise ValueError(_INVALID)
        output = io.BytesIO()
        image.crop(box).save(output, "PNG")
        return output.getvalue()


async def resolve_change(session, deck, slide, assets, change, *, lock=False):
    slot, placed = image_slot(deck, slide, assets, change.path)
    if (change.original_id != slot.source_asset_id or change.original_sha256 != slot.source_sha256):
        raise ValueError("svg_direct_stale")
    payload, mime = await original_bytes(session, deck, slot, lock=lock)
    await asyncio.to_thread(verify_screen, slot, placed, payload, mime)
    if isinstance(change, ReplaceImage):
        if change.attachment_sha256 == slot.source_sha256:
            raise ValueError(_INVALID)
        payload, mime = await attachment(session, deck, change.attachment_id, change.attachment_sha256, lock=lock)
    elif isinstance(change, CropImage):
        payload, mime = await asyncio.to_thread(crop_png, payload, mime, change), "image/png"
    else:
        raise ValueError(_INVALID)
    return slot, placed, payload, mime


async def store_image(session, deck, change, payload, mime, cleanup):
    """Own a separate durable copy. Deleting it cannot delete a user's attachment."""
    from services.workspace_asset_service import import_workspace_document_asset
    from utils.asset_directory_utils import get_images_directory

    digest = sha256_hex(payload)
    if len(payload) > _LIMIT:
        raise ValueError(_INVALID)
    image_id = uuid.uuid4()
    path = Path(get_images_directory()) / (image_id.hex + _RASTER[mime])
    with path.open("xb") as stream:
        cleanup.callback(path.unlink, missing_ok=True)
        stream.write(payload)
    canonical, private = await import_workspace_document_asset(session, source_path=str(path), original_name=path.name)
    cleanup.callback(private.unlink, missing_ok=True)
    if (canonical.sha256 != digest or canonical.media_type != mime or canonical.owner_id != deck.owner_id
            or canonical.state != "ready" or canonical.size_bytes != len(payload)):
        raise ValueError(_INVALID)
    canonical.expires_at = None
    with Image.open(io.BytesIO(payload)) as image:
        width, height = image.size
    locator = {"sourceFormat": "image", "sourceDocumentSha256": digest}
    if isinstance(change, ReplaceImage):
        locator["workspaceAssetId"] = str(change.attachment_id)
    else:
        locator.update(cropSourceId=str(change.original_id), cropSourceSha256=change.original_sha256,
                       cropMargins=[change.left, change.top, change.right, change.bottom])
    row = ImageAsset(id=image_id, owner_id=deck.owner_id, path=str(path), canonical_asset_id=canonical.id,
        is_uploaded=isinstance(change, ReplaceImage), extras={"presentation_id": str(deck.id),
        "digest": digest, "width": width, "height": height, "mime_type": mime, "source_locator": locator})
    session.add_all([canonical, row])
    await session.flush()
    return row
