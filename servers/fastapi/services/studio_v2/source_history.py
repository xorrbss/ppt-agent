"""Read-only links to existing source-preserving decks, never copies of their SVGs."""
from fastapi import HTTPException
from sqlalchemy import cast, func, select
from sqlalchemy.dialects.postgresql import JSONB, array

from models.presentation_profiles import PresentationProfileError, resolve_presentation_driver
from models.sql.presentation import PRESENTATION_LIFECYCLE_PUBLISHED, PresentationModel as Deck
from models.sql.source_content import SourceContentManifestRecord
from models.sql.svg_template import SvgTemplate, SvgTemplateVersion as Version
from models.svg_template_pin import TemplatePin
from .assets import saved_source_digest
from .documents import StudioDocument, get_document


async def _candidate_ids(session, owner, digest):
    # Full themes may contain tens of MB of assets. Finish the lightweight
    # snapshot match first so the query planner cannot deserialize every deck.
    snapshots = [str(key) for key in await session.scalars(
        select(SourceContentManifestRecord.reference_snapshot_id).distinct().where(
            SourceContentManifestRecord.owner_id == owner,
            SourceContentManifestRecord.source_digest == digest,
        )
    )]
    if not snapshots:
        return []
    if session.get_bind().dialect.name == "postgresql":
        matches = cast(Deck.reference_snapshot_ids, JSONB).has_any(array(snapshots))
    else:
        refs = func.json_each(Deck.reference_snapshot_ids).table_valued("value")
        matches = select(refs.c.value).where(refs.c.value.in_(snapshots)).exists()
    return list(await session.scalars(
        select(Deck.id).where(
            Deck.owner_id == owner, Deck.lifecycle_status == PRESENTATION_LIFECYCLE_PUBLISHED,
            Deck.deleted_at.is_(None), Deck.mode == "svg", matches,
            ~select(StudioDocument.id).where(StudioDocument.id == Deck.id).exists(),
        ).order_by(Deck.updated_at.desc(), Deck.id.desc()).limit(20)
    ))


async def prior_presentations(session, scope, ticket):
    doc = await get_document(session, scope, ticket=ticket)
    if not doc or doc.kind != "source":
        raise HTTPException(404, "문서를 찾을 수 없습니다.")
    owner, tenant = scope
    if not owner or not tenant:
        return []
    try:
        digest = "sha256:" + await saved_source_digest(session, scope, doc.source_ref)
    except ValueError as exc:
        raise HTTPException(409, "저장한 원본 파일을 확인할 수 없습니다.") from exc

    candidates = await _candidate_ids(session, owner, digest)
    if not candidates:
        return []

    # The old editor is owner scoped. Require its frozen template version to
    # also belong to this tenant. Neither a title nor a template name is a key.
    binding = ("svg", "styleSnapshot", "source_template_binding")
    query = (
        select(
            Deck.id, Deck.title, Deck.n_slides, Deck.updated_at,
            Deck.mode, Deck.version, Deck.generation_mode,
            Deck.profile_driver_id, Deck.profile_schema_version,
            Deck.theme["mode"].as_string().label("theme_mode"),
            Deck.theme["svgTemplatePin"].label("pin"),
            Deck.theme[binding].label("binding"),
            Version.template_id, Version.revision, Version.digest, SvgTemplate.name,
        ).select_from(Deck)
        .join(Version, Version.digest == Deck.theme[("svgTemplatePin", "digest")].as_string())
        .join(SvgTemplate, SvgTemplate.id == Version.template_id)
        .where(
            Deck.owner_id == owner, Deck.lifecycle_status == PRESENTATION_LIFECYCLE_PUBLISHED,
            Deck.deleted_at.is_(None), Deck.mode == "svg", Deck.id.in_(candidates),
            Version.owner_id == owner, Version.tenant_id == tenant,
            SvgTemplate.owner_id == owner, SvgTemplate.tenant_id == tenant,
        ).order_by(Deck.updated_at.desc(), Deck.id.desc())
    )
    items = []
    for row in (await session.execute(query)).mappings():
        pin = {"templateId": str(row.template_id), "revision": row.revision, "digest": row.digest}
        if (not isinstance(row.binding, dict) or row.binding.get("sourceDigest") != digest
                or pin != row.pin or pin != row.binding.get("templatePin")):
            continue
        try:
            TemplatePin.model_validate(pin, strict=True)
            profile, _, _ = resolve_presentation_driver({**row, "theme": {"mode": row.theme_mode}})
        except (PresentationProfileError, ValueError):
            continue
        if profile.driver_id == "svg-v1":
            items.append(dict(id=row.id, title=row.title, count=row.n_slides, updated_at=row.updated_at,
                              driver=profile.driver_id, template_name=row.name, pin=pin))
    return items
