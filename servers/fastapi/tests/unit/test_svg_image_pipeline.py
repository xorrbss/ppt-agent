from __future__ import annotations

from io import BytesIO
import hashlib
import uuid

from PIL import Image
import pytest

from services.svg_asset_manifest import SourceManifest
from services.svg_asset_resolver import materialize_svg
from services.svg_contract import validate_svg
from services.svg_image_derivative import build_model_preview


def _large_png() -> bytes:
    noise = Image.effect_noise((2400, 1800), 96).convert("RGB")
    output = BytesIO()
    noise.save(output, format="PNG")
    return output.getvalue()


def test_large_source_uses_bounded_preview_and_slot_materialization() -> None:
    source = _large_png()
    assert len(source) > 1536 * 1024
    preview = build_model_preview(
        source,
        semantic_kind="unknown",
        max_bytes=1536 * 1024,
        max_edge=2048,
    )
    assert len(preview.payload) <= 1536 * 1024
    assert preview.source_sha256 == hashlib.sha256(source).hexdigest()

    source_asset_id = uuid.uuid4()
    occurrence_id = uuid.uuid4()
    artifact_id = uuid.uuid4()
    presentation_id = uuid.uuid4()
    manifest_data = {
        "schemaVersion": "svg-asset-manifest/v1",
        "profileVersion": "svg-image-derivative/v1",
        "presentationId": str(presentation_id),
        "sourceRevision": 0,
        "slots": [{
            "slotId": "source-slot-one",
            "sourceAssetId": str(source_asset_id),
            "sourceSha256": preview.source_sha256,
            "sourceWidth": 2400,
            "sourceHeight": 1800,
            "semanticDescription": "source chart",
            "occurrenceId": str(occurrence_id),
            "sourceLocator": {
                "sourceFormat": "image",
                "pageIndex": None,
                "coordinateSpace": "intrinsic",
            },
            "extractionKind": "direct_image",
            "sourceAppearanceSha256": preview.source_appearance_sha256,
            "preservationClass": "supporting",
            "importanceUncertain": False,
            "policy": {
                "kind": "mandatory",
                "required": True,
                "allowOmit": False,
                "allowExcludeOnFailure": False,
            },
            "selectionReason": "explicit source image",
            "modelDerivative": {
                "ref": str(artifact_id),
                "sha256": preview.sha256,
                "width": preview.width,
                "height": preview.height,
                "mediaType": preview.media_type,
                "byteSize": len(preview.payload),
                "recipeDigest": preview.recipe_digest,
            },
        }],
        "offeredPages": [{"pageIndex": 0, "slotIds": ["source-slot-one"]}],
        "extractionDiagnostics": [],
    }
    manifest = SourceManifest.seal(manifest_data)
    canonical = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="720" viewBox="0 0 1280 720">'
        '<text x="40" y="60" font-family="Arial" font-size="28" fill="#111111">Chart</text>'
        '<image x="40" y="100" width="800" height="500" href="source-slot-one" '
        'preserveAspectRatio="xMidYMid meet"/></svg>'
    )
    contract_manifest = {
        "source-slot-one": {"required": True, "allowOmit": False}
    }
    validate_svg(canonical, source_manifest=contract_manifest)
    materialized = materialize_svg(
        canonical,
        manifest=manifest,
        derivatives={"source-slot-one": manifest.slots[0].model_derivative},
        payloads={"source-slot-one": preview.payload},
        width=1280,
        height=720,
    )
    validate_svg(materialized)


def test_rebound_placement_scopes_required_images_to_the_offered_page():
    """Real furniture attestation must not consume another page's mandatory slot."""
    from services.svg_asset_manifest import PlacementManifest
    from services.svg_contract import source_digest
    from services.svg_document_mutations import rebound_placement
    from services.svg_master_furniture import master_furniture_receipt, stamp_master_furniture

    slots = []
    for name in ("first", "second"):
        slots.append(dict(slotId=f"source-slot-{name}", sourceAssetId=uuid.uuid4(),
            sourceSha256="a" * 64, sourceWidth=100, sourceHeight=100,
            semanticDescription="owned image", occurrenceId=uuid.uuid4(),
            sourceLocator=dict(sourceFormat="image", coordinateSpace="intrinsic"),
            extractionKind="direct_image", sourceAppearanceSha256="b" * 64,
            preservationClass="supporting", importanceUncertain=False,
            policy=dict(kind="mandatory", required=True, allowOmit=False, allowExcludeOnFailure=False),
            selectionReason="explicit image", modelDerivative=dict(ref=uuid.uuid4(), sha256="c" * 64,
                width=100, height=100, mediaType="image/png", byteSize=100, recipeDigest="sha256:" + "d" * 64)))
    source = SourceManifest.seal(dict(presentationId=uuid.uuid4(), sourceRevision=7, slots=slots,
        offeredPages=[dict(pageIndex=5, slotIds=["source-slot-first"]),
                      dict(pageIndex=9, slotIds=["source-slot-second"])]))
    snapshot = {"system_furniture": {"digest": "sha256:" + "e" * 64, "elements": [
        dict(id="svg-system-master-band", kind="rect", x=0, y=0, width=1280, height=20, fill="#2457D6")]}}
    body = ('<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="720" viewBox="0 0 1280 720">'
            '<text x="40" y="60" font-family="Arial" font-size="28" fill="#111111">Owned page</text>'
            '<image x="80" y="100" width="100" height="100" href="source-slot-first" '
            'preserveAspectRatio="xMidYMid meet"/></svg>')
    svg = stamp_master_furniture(body, snapshot, 0, 2)
    receipt = master_furniture_receipt(svg, snapshot, width=1280, height=720, index=0, n=2,
        source_manifest={"source-slot-first": {"required": True, "allowOmit": False}})
    first = source.slots[0]
    previous = PlacementManifest.seal(dict(canonicalSvgDigest=source_digest(svg), sourceManifestDigest=source.digest,
        slideRevision=7, purpose="screen", rendererVersion="svg-browser/v1", placements=[dict(
            slotId=first.slot_id, occurrenceId=first.occurrence_id, x=40, y=100, width=100, height=100,
            fit=first.screen_policy.model_dump(mode="json"), derivative=first.model_derivative.model_dump(mode="json"))]))
    previous.validate_source(source, page_index=5)
    rebound = rebound_placement(svg, source, previous, revision=8,
        system_furniture=receipt, width=1280, height=720, page_index=5)
    assert rebound.source_manifest_digest == source.digest and rebound.slide_revision == 8
    assert rebound.placements[0].x == 80
    assert rebound.placements[0].derivative == previous.placements[0].derivative
    rebound.validate_source(source, page_index=5)
    for kwargs, reason in (({}, "page_required"), ({"page_index": 100}, "page_not_offered"),
                           ({"page_index": True}, "page_not_offered")):
        with pytest.raises(ValueError, match=reason):
            rebound_placement(svg, source, previous, revision=8,
                system_furniture=receipt, width=1280, height=720, **kwargs)
    # A real image from another page cannot acquire authority through an old
    # placement record, and a required image on this page still cannot vanish.
    with pytest.raises(ValueError):
        rebound_placement(svg, source, previous, revision=8,
            system_furniture=receipt, width=1280, height=720, page_index=9)
    no_image = stamp_master_furniture(body[:body.index('<image')] + '</svg>', snapshot, 0, 2)
    empty_receipt = master_furniture_receipt(no_image, snapshot, width=1280, height=720, index=0, n=2)
    with pytest.raises(ValueError, match="svg_required_source_image_missing"):
        rebound_placement(no_image, source, previous, revision=8,
            system_furniture=empty_receipt, width=1280, height=720, page_index=5)
    # Publication reseals the verified old page into a new destination scope;
    # the old immutable derivative remains byte-for-byte the same authority.
    destination = SourceManifest.seal(dict(presentationId=source.presentation_id, sourceRevision=8,
        slots=[first.model_dump(mode="json", by_alias=True)],
        offeredPages=[dict(pageIndex=2, slotIds=[first.slot_id])]))
    published = rebound_placement(svg, destination, previous, revision=8,
        system_furniture=receipt, width=1280, height=720, page_index=2)
    published.validate_source(destination, page_index=2)
    assert published.placements[0].derivative == previous.placements[0].derivative
    assert rebound_placement(svg, destination, previous, revision=8,
        system_furniture=receipt, width=1280, height=720) == published
