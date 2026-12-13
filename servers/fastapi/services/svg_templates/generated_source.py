"""Immutable, server-authored style sources for templates without an upload."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unicodedata
from uuid import UUID

from sqlalchemy import select

from models.canvas_defaults import canvas_or_default
from models.sql.reference_snapshot import ReferenceSnapshot
from models.sql.svg_template import SvgTemplate, SvgTemplateAssetBinding, SvgTemplateVersion
from services.assets import AssetGateway, AssetKind
from services.references import admit_reference_snapshot
from services.references.contracts import NormalizedReference
from services.references.service import _snapshot_content, _source_fingerprint
from services.svg_templates.catalog import principal, scoped
from services.svg_templates.design_instructions import freeze_design_instructions
from services.svg_trusted_fonts import DEFAULT_FONT_FAMILY, FONT_FAMILY
from services.workspace_asset_service import import_workspace_document_asset
from utils.hashing import canonical_json_bytes, canonical_json_digest, sha256_prefixed
from utils.svg_color_identity import _contrast


SOURCE_VERSION = "svg-template-generated-source/v1"
_MAX_BYTES = 64 * 1024
_ROLES = ("background", "foreground", "accent")
_FIELDS = {*_ROLES, "palette", "heading_font", "body_font", "design_instructions"}
_INVALID = "svg_template_generated_design_invalid"
_STALE = "svg_template_generated_source_mismatch"


def _color(value: str) -> str:
    if type(value) is not str or not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
        raise ValueError(_INVALID)
    return value.upper()


def _family(value: str) -> str:
    if type(value) is str:
        for family in (FONT_FAMILY, DEFAULT_FONT_FAMILY):
            if value.strip().casefold() == family.casefold():
                return family
    raise ValueError(_INVALID)


def _instructions(value: str) -> str:
    if type(value) is not str or len(value) > 12000:
        raise ValueError(_INVALID)
    text = unicodedata.normalize("NFC", value.replace("\r\n", "\n"))
    if any(c != "\n" and unicodedata.category(c).startswith("C") for c in text):
        raise ValueError(_INVALID)
    text = text.strip()
    if (len(text) < 4 or not any(c.isalpha() for c in text)
            or re.search(r"[<>`{}]|://|\b(?:www\.|(?:data|file|javascript|mailto):|url\s*\()",
                         unicodedata.normalize("NFKC", text), re.IGNORECASE)):
        raise ValueError(_INVALID)
    return text


def normalize_generated_design(design: dict) -> dict:
    """Accept only visual decisions. The caller cannot supply source or identity fields."""
    if type(design) is not dict or design.keys() != _FIELDS:
        raise ValueError(_INVALID)
    colors = design["palette"]
    if type(colors) is not list or not 3 <= len(colors) <= 16:
        raise ValueError(_INVALID)
    palette = [_color(color) for color in colors]
    roles = {role: _color(design[role]) for role in _ROLES}
    if (len(set(palette)) != len(palette) or len(set(roles.values())) != len(_ROLES)
            or not set(roles.values()).issubset(palette)
            or _contrast(roles["background"], roles["foreground"]) < 4.5
            or _contrast(roles["background"], roles["accent"]) < 1.5):
        raise ValueError(_INVALID)
    return {**roles, "palette": palette, "heading_font": _family(design["heading_font"]),
            "body_font": _family(design["body_font"]),
            "design_instructions": _instructions(design["design_instructions"])}


def _source_bytes(design: dict) -> bytes:
    # A scoped clone may retain the same bytes. The template id lives on each
    # retention row, while the original owner and tenant are fixed in the asset.
    owner, tenant = principal()
    scope = canonical_json_digest({"owner": str(owner), "tenant": tenant})
    return canonical_json_bytes({"version": SOURCE_VERSION, "scope": scope, "design": design})


def _reference(binding, design: dict) -> NormalizedReference:
    return NormalizedReference(
        provider_id="template", source_revision="sha256:" + binding.sha256,
        normalized_payload={"version": SOURCE_VERSION, "assetId": str(binding.asset_id),
                            "designDigest": canonical_json_digest(design)},
        asset_bindings=(binding,),
    )


async def _require_style(session, template_id: UUID) -> None:
    found = await session.scalar(select(SvgTemplate.id).where(
        SvgTemplate.id == template_id, *scoped(SvgTemplate), SvgTemplate.kind == "style"))
    if found is None:
        raise ValueError(_STALE)


async def persist_generated_source(session, *, template_id: UUID, design: dict) -> tuple[UUID, Path]:
    """Stage a real source in the registration transaction.

    Only server generation calls this function. On success the caller owns
    commit or rollback and cleanup of the returned private path on rollback.
    """
    owner, tenant = principal()
    design = normalize_generated_design(design)
    await _require_style(session, template_id)
    raw = _source_bytes(design)
    if len(raw) > _MAX_BYTES:
        raise ValueError(_INVALID)
    copied_path = None
    try:
        with TemporaryDirectory() as directory:
            source = Path(directory) / "generated-design.txt"
            source.write_bytes(raw)
            asset, copied_path = await import_workspace_document_asset(
                session, source_path=str(source), original_name=source.name)
        binding = await AssetGateway().bind(session, asset_id=asset.id, kind=AssetKind.FILE)
        reference = _reference(binding, design)
        if (reference.source_revision != sha256_prefixed(raw) or binding.media_type != "text/plain"
                or binding.conversation_id is not None):
            raise ValueError(_STALE)
        _, digest, bindings = _snapshot_content(reference)
        snapshot = ReferenceSnapshot(
            owner_id=owner, provider_id=reference.provider_id, source_revision=reference.source_revision,
            source_fingerprint=_source_fingerprint(reference), normalized_payload=reference.normalized_payload,
            asset_bindings=bindings, content_sha256=digest, expires_at=None)
        session.add(snapshot)
        await session.flush()
        session.add(SvgTemplateAssetBinding(
            owner_id=owner, tenant_id=tenant, template_id=template_id, snapshot_id=snapshot.id,
            asset_id=asset.id, binding=binding.as_json()))
        asset.expires_at = None
        await session.flush()
        return snapshot.id, copied_path
    except BaseException:
        if copied_path is not None:
            copied_path.unlink(missing_ok=True)
        raise


def _read_design(path: Path, revision: str) -> dict:
    with path.open("rb") as stream:
        raw = stream.read(_MAX_BYTES + 1)
    if len(raw) > _MAX_BYTES or sha256_prefixed(raw) != revision:
        raise ValueError(_STALE)
    try:
        design = normalize_generated_design(json.loads(raw)["design"])
    except (KeyError, TypeError, ValueError, RecursionError) as error:
        raise ValueError(_STALE) from error
    if raw != _source_bytes(design):
        raise ValueError(_STALE)
    return design


async def load_generated_profile(session, *, template_id: UUID, snapshot_id: UUID,
                                 version_id: UUID | None = None) -> dict:
    """Rebuild the original projection from retained bytes, never from operation input."""
    await _require_style(session, template_id)
    if version_id is not None:
        version = await session.scalar(select(SvgTemplateVersion.id).where(
            SvgTemplateVersion.id == version_id, SvgTemplateVersion.template_id == template_id,
            SvgTemplateVersion.source_snapshot_id == snapshot_id, SvgTemplateVersion.kind == "style",
            *scoped(SvgTemplateVersion)))
        if version is None:
            raise ValueError(_STALE)
    rows = (await session.scalars(select(SvgTemplateAssetBinding).where(
        SvgTemplateAssetBinding.template_id == template_id, *scoped(SvgTemplateAssetBinding),
        SvgTemplateAssetBinding.snapshot_id == snapshot_id,
        SvgTemplateAssetBinding.version_id == version_id).limit(2))).all()
    if len(rows) != 1 or rows[0].asset_id is None or rows[0].artifact_id is not None:
        raise ValueError(_STALE)
    admitted = await admit_reference_snapshot(session, snapshot_id=snapshot_id)
    if (admitted.provider_id != "template" or admitted.conversation_id is not None
            or admitted.expires_at is not None or len(admitted.asset_bindings) != 1):
        raise ValueError(_STALE)
    binding = admitted.asset_bindings[0]
    if (binding.kind != AssetKind.FILE or binding.media_type != "text/plain"
            or binding.conversation_id is not None or binding.size_bytes > _MAX_BYTES
            or binding.asset_id != rows[0].asset_id
            or canonical_json_bytes(binding.as_json()) != canonical_json_bytes(rows[0].binding)):
        raise ValueError(_STALE)
    gateway = AssetGateway()
    current, path = await gateway.resolve_for_processing(
        session, asset_id=binding.asset_id, kind=binding.kind)
    if current != binding:
        raise ValueError(_STALE)
    design = await asyncio.to_thread(_read_design, path, admitted.source_revision)
    if await gateway.bind(session, asset_id=binding.asset_id, kind=binding.kind) != binding:
        raise ValueError(_STALE)
    reference = _reference(binding, design)
    if (reference.source_revision != admitted.source_revision
            or _source_fingerprint(reference) != admitted.source_fingerprint
            or _snapshot_content(reference)[1] != admitted.content_sha256):
        raise ValueError(_STALE)
    return _profile(design, admitted)


def _profile(design: dict, admitted) -> dict:
    # project_style consumes this shared identity format for both uploads
    # and template pins. Provenance and style_id identify the real origin.
    width, height = canvas_or_default(None)
    roles = {role: design[role] for role in _ROLES}
    fonts = {"heading": {"family": design["heading_font"], "weight": 700},
             "body": {"family": design["body_font"], "weight": 400}}
    profile = {
        "version": "svg-uploaded-design-reference/v1", "style_id": "generated:" + str(admitted.snapshot_id),
        "composition_mode": "free-svg", "reference_semantics": "design-identity",
        "canvas": {"width": width, "height": height},
        "tokens": {**roles, "palette": design["palette"]}, "fonts": fonts,
        "identity": {"colors": design["palette"], "color_roles": {**roles, "basis": "generated"},
                     "typography": {**fonts, "basis": "generated"}, "observed_fonts": [], "text_hierarchy": []},
        "references": {}, "reference_examples": [], "composition_guidance": [],
        "provenance": {"snapshot_id": str(admitted.snapshot_id),
                       "snapshot_content_sha256": admitted.content_sha256,
                       "source_format": "generated", "source_version": SOURCE_VERSION,
                       "source_digest": admitted.source_revision, "design_digest": canonical_json_digest(design)},
    }
    return freeze_design_instructions(profile, {"text": design["design_instructions"], "source": "generated"})
