from __future__ import annotations

import asyncio
import base64
from pathlib import Path
from types import SimpleNamespace
import uuid
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from pptx import Presentation
from pptx.chart.data import ChartData
from pptx.enum.chart import XL_CHART_TYPE
from pptx.oxml.xmlchemy import OxmlElement
from pptx.util import Inches

from api.v1.ppt.endpoints.source_content import SOURCE_CONTENT_ROUTER
from models.sql.source_content import (
    SourceContentCoverageReceipt,
    SourceContentGenerationBinding,
    SourceContentManifestAsset,
    SourceContentManifestRecord,
)
from services.source_content import manifest_store
from services.source_content.errors import SECURITY_REJECTED, SourceContentError
from services.source_content.pptx import extract_pptx_source_content


_PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUB"
    "AScY42YAAAAASUVORK5CYII="
)


def _fixture_pptx(path: Path) -> None:
    image_path = path.with_suffix(".png")
    image_path.write_bytes(_PNG_1X1)
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    text = slide.shapes.add_textbox(Inches(0.5), Inches(0.5), Inches(5), Inches(1))
    paragraph = text.text_frame.paragraphs[0]
    paragraph.add_run().text = "원본 문구 2026"
    bullet = text.text_frame.add_paragraph()
    bullet.text = "원본 불릿 문구"
    bullet.level = 1
    bullet_properties = bullet._p.get_or_add_pPr()
    bullet_character = OxmlElement("a:buChar")
    bullet_character.set("char", "•")
    bullet_properties.insert(0, bullet_character)
    table = slide.shapes.add_table(2, 2, Inches(0.5), Inches(2), Inches(5), Inches(2)).table
    table.cell(0, 0).text = "항목"
    table.cell(0, 1).text = "값"
    table.cell(1, 0).text = "매출"
    table.cell(1, 1).text = "100원"
    table.cell(0, 0).merge(table.cell(0, 1))
    slide.shapes.add_picture(str(image_path), Inches(6), Inches(1), Inches(1), Inches(1))
    chart_data = ChartData()
    chart_data.categories = ["A", "B"]
    chart_data.add_series("매출", (10, 20))
    slide.shapes.add_chart(
        XL_CHART_TYPE.COLUMN_CLUSTERED,
        Inches(6),
        Inches(3),
        Inches(3),
        Inches(2),
        chart_data,
    )
    deck.save(path)


def _with_external_relationship(source: Path, target: Path) -> None:
    rel_name = "ppt/slides/_rels/slide1.xml.rels"
    with ZipFile(source, "r") as package, ZipFile(target, "w", ZIP_DEFLATED) as output:
        for info in package.infolist():
            payload = package.read(info.filename)
            if info.filename == rel_name:
                payload = payload.replace(
                    b"</Relationships>",
                    b'<Relationship Id="rIdExternal" '
                    b'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" '
                    b'Target="https://example.invalid/" TargetMode="External"/>'
                    b"</Relationships>",
                )
            output.writestr(info, payload)


def _with_standard_presentation_metadata(source: Path, target: Path) -> None:
    rel_name = "ppt/_rels/presentation.xml.rels"
    content_types_name = "[Content_Types].xml"
    with ZipFile(source, "r") as package, ZipFile(target, "w", ZIP_DEFLATED) as output:
        for info in package.infolist():
            payload = package.read(info.filename)
            if info.filename == rel_name:
                payload = payload.replace(
                    b"</Relationships>",
                    b'<Relationship Id="rIdHandoutMetadata" '
                    b'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/handoutMaster" '
                    b'Target="handoutMasters/handoutMaster1.xml"/>'
                    b'<Relationship Id="rIdRevisionMetadata" '
                    b'Type="http://schemas.microsoft.com/office/2011/relationships/revisionInfo" '
                    b'Target="revisionInfo.xml"/>'
                    b'<Relationship Id="rId37" '
                    b'Type="http://schemas.microsoft.com/office/2016/11/relationships/changesInfo" '
                    b'Target="changesInfos/changesInfo1.xml"/>'
                    b"</Relationships>",
                )
            elif info.filename == content_types_name:
                payload = payload.replace(
                    b"</Types>",
                    b'<Override PartName="/ppt/handoutMasters/handoutMaster1.xml" '
                    b'ContentType="application/vnd.openxmlformats-officedocument.presentationml.handoutMaster+xml"/>'
                    b'<Override PartName="/ppt/revisionInfo.xml" '
                    b'ContentType="application/vnd.ms-powerpoint.revisioninfo+xml"/>'
                    b'<Override PartName="/ppt/changesInfos/changesInfo1.xml" '
                    b'ContentType="application/vnd.ms-powerpoint.changesinfo+xml"/>'
                    b"</Types>",
                )
            output.writestr(info, payload)
        output.writestr(
            "ppt/handoutMasters/handoutMaster1.xml",
            b'<p:handoutMaster xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"/>',
        )
        output.writestr(
            "ppt/revisionInfo.xml",
            b'<p1912:revisionInfo xmlns:p1912="http://schemas.microsoft.com/office/powerpoint/2011/main"/>',
        )
        output.writestr(
            "ppt/changesInfos/changesInfo1.xml",
            b'<p16:chgInfo xmlns:p16="http://schemas.microsoft.com/office/powerpoint/2016/11/main"/>',
        )


def test_pptx_manifest_is_deterministic_and_external_relationship_fails_closed(
    tmp_path: Path,
) -> None:
    assert {route.path for route in SOURCE_CONTENT_ROUTER.routes} == {
        "/source-content/v1/analyze",
        "/source-content/v1/manifests/{manifest_id}/status",
    }
    assert SourceContentManifestRecord.__tablename__ == "source_content_manifests"
    assert SourceContentGenerationBinding.__tablename__ == "source_content_generation_bindings"
    assert SourceContentCoverageReceipt.__tablename__ == "source_content_coverage_receipts"
    source = tmp_path / "source.pptx"
    _fixture_pptx(source)

    first = extract_pptx_source_content(
        source,
        owner_id="owner-a",
        reference_snapshot_id="11111111-1111-1111-1111-111111111111",
    )
    second = extract_pptx_source_content(
        source,
        owner_id="owner-a",
        reference_snapshot_id="11111111-1111-1111-1111-111111111111",
    )

    assert first.manifest.manifest_digest == second.manifest.manifest_digest
    assert first.manifest.object_inventory.unclassified_object_ids == ()
    assert (
        first.manifest.object_inventory.discovered_object_count
        == first.manifest.object_inventory.classified_object_count
    )
    assert first.manifest.counts.table_cells == 4
    assert first.manifest.counts.image_occurrences == 1
    text_block = next(
        block
        for unit in first.manifest.units
        for block in unit.blocks
        if block.kind == "text"
    )
    assert "".join(text_block.payload["runs"]) == text_block.payload["text"]
    paragraph = text_block.payload["paragraphs"][1]
    assert {key: paragraph[key] for key in (
        "runs", "text", "bullet", "bulletKind", "level"
    )} == {
        "runs": ["원본 불릿 문구"],
        "text": "원본 불릿 문구",
        "bullet": True,
        "bulletKind": "character",
        "level": 1,
    }
    # Additional resolved typography must not invalidate the source-content contract.
    assert len(paragraph["runStyles"]) == len(paragraph["runs"])
    assert [
        {key: style[key] for key in ("sizePt", "bold", "italic", "color")}
        for style in paragraph["runStyles"]
    ] == [{"sizePt": 18.0, "bold": False, "italic": False, "color": None}]
    table = next(
        block
        for unit in first.manifest.units
        for block in unit.blocks
        if block.kind == "table"
    )
    assert table.payload["cells"][1] == ["매출", "100원"]
    assert table.payload["mergedCells"] == [
        {"row": 0, "column": 0, "rowSpan": 1, "columnSpan": 2}
    ]
    chart = next(
        block
        for unit in first.manifest.units
        for block in unit.blocks
        if block.kind == "chart"
    )
    assert chart.payload["chartType"] == "column"
    assert chart.payload["categories"] == ["A", "B"]
    assert chart.payload["series"] == [{"name": "매출", "values": [10, 20]}]
    assert first.assets[0].content_digest == second.assets[0].content_digest

    external = tmp_path / "external.pptx"
    _with_external_relationship(source, external)
    with pytest.raises(SourceContentError) as rejected:
        extract_pptx_source_content(
            external,
            owner_id="owner-a",
            reference_snapshot_id="11111111-1111-1111-1111-111111111111",
        )
    assert rejected.value.code == SECURITY_REJECTED
    assert rejected.value.detail["reason"] == "external_relationship"


def test_pptx_manifest_accepts_standard_non_slide_metadata(tmp_path: Path) -> None:
    source = tmp_path / "source.pptx"
    _fixture_pptx(source)
    metadata = tmp_path / "metadata.pptx"
    _with_standard_presentation_metadata(source, metadata)

    extracted = extract_pptx_source_content(
        metadata,
        owner_id="owner-a",
        reference_snapshot_id="11111111-1111-1111-1111-111111111111",
    )

    inventory = extracted.manifest.object_inventory
    assert inventory.unclassified_object_ids == ()
    assert inventory.discovered_object_count == inventory.classified_object_count
    classifications = {
        item.object_id: item.classification
        for item in extracted.manifest.inventory_objects
    }
    assert classifications["part:ppt/handoutMasters/handoutMaster1.xml"] == "package_metadata"
    assert classifications["part:ppt/revisionInfo.xml"] == "package_metadata"
    assert classifications["part:ppt/changesInfos/changesInfo1.xml"] == "package_metadata"
    assert classifications["rel:ppt/_rels/presentation.xml.rels:rId37"] == "supported_relationship"
    assert all(
        not item.content_bearing
        for item in extracted.manifest.inventory_objects
        if item.object_id in {
            "part:ppt/changesInfos/changesInfo1.xml",
            "rel:ppt/_rels/presentation.xml.rels:rId37",
        }
    )
    assert (
        classifications[
            "rel:ppt/_rels/presentation.xml.rels:rIdHandoutMetadata"
        ]
        == "supported_relationship"
    )
    assert (
        classifications[
            "rel:ppt/_rels/presentation.xml.rels:rIdRevisionMetadata"
        ]
        == "supported_relationship"
    )


def test_manifest_parent_is_flushed_before_assets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "source.pptx"
    _fixture_pptx(source)
    snapshot_id = uuid.uuid4()
    owner_id = uuid.uuid4()
    binding = SimpleNamespace(
        asset_id=uuid.uuid4(),
        sha256="sha256:source",
        version=1,
    )
    snapshot = SimpleNamespace(
        provider_id="uploaded_document",
        asset_bindings=(binding,),
        snapshot_id=snapshot_id,
        source_revision="1",
    )
    asset = SimpleNamespace(
        sha256=binding.sha256,
        version=binding.version,
        original_name="source.pptx",
    )

    async def admit_snapshot(_session, *, snapshot_id):
        assert snapshot_id == snapshot.snapshot_id
        return snapshot

    async def resolve_asset(_session, *, asset_id):
        assert asset_id == binding.asset_id
        return asset, source

    monkeypatch.setattr(manifest_store, "admit_reference_snapshot", admit_snapshot)
    monkeypatch.setattr(
        manifest_store,
        "resolve_workspace_asset_download",
        resolve_asset,
    )

    class RecordingSession:
        def __init__(self) -> None:
            self.events: list[tuple[str, type | None]] = []

        async def scalar(self, _query):
            return None

        def add(self, value) -> None:
            self.events.append(("add", type(value)))

        async def flush(self) -> None:
            self.events.append(("flush", None))

        async def commit(self) -> None:
            self.events.append(("commit", None))

    session = RecordingSession()
    asyncio.run(
        manifest_store.analyze_reference_snapshot(
            session,
            reference_snapshot_id=snapshot_id,
            owner_id=owner_id,
        )
    )

    parent_add = session.events.index(("add", SourceContentManifestRecord))
    parent_flush = session.events.index(("flush", None))
    asset_add = session.events.index(("add", SourceContentManifestAsset))
    commit = session.events.index(("commit", None))
    assert parent_add < parent_flush < asset_add < commit
@pytest.mark.parametrize("style_id, accepted", [("soft-editorial", True), ("unknown-svg-style-acceptance", False)])
def test_svg_source_alias_admission_preserves_unknown_rejection(monkeypatch, style_id, accepted):
    import asyncio
    from unittest.mock import AsyncMock
    from fastapi import HTTPException
    from models.generate_presentation_request import GeneratePresentationRequest
    from services import presentation_generation_pipeline as pipeline

    request = GeneratePresentationRequest.model_construct(
        content="Source", template="authored", strategy="svg",
        source_mode="source_content_restyle", authored_style=style_id,
    )
    admit = AsyncMock()
    monkeypatch.setattr(pipeline, "admit_source_content_request", admit)
    if accepted:
        asyncio.run(pipeline._admit_source_content_generation(request, None))
        assert request.authored_style == "minimal-vellum"
        assert request._authored_style_snapshot.id == "minimal-vellum"
        admit.assert_awaited_once()
    else:
        with pytest.raises(HTTPException) as error:
            asyncio.run(pipeline._admit_source_content_generation(request, None))
        assert error.value.status_code == 422
        assert "source_content_template_required" in str(error.value.detail)
        admit.assert_not_awaited()


def test_pptx_manifest_accepts_hdphoto_effect_relationship(tmp_path: Path) -> None:
    source = tmp_path / "source.pptx"
    _fixture_pptx(source)
    effect = tmp_path / "effect.pptx"
    rel_name = "ppt/slides/_rels/slide1.xml.rels"
    with ZipFile(source, "r") as package, ZipFile(effect, "w", ZIP_DEFLATED) as output:
        for info in package.infolist():
            payload = package.read(info.filename)
            if info.filename == rel_name:
                payload = payload.replace(
                    b"</Relationships>",
                    b'<Relationship Id="rIdHd" '
                    b'Type="http://schemas.microsoft.com/office/2007/relationships/hdphoto" '
                    b'Target="../media/hdphoto1.wdp"/></Relationships>',
                )
            output.writestr(info, payload)
        output.writestr("ppt/media/hdphoto1.wdp", b"wdp")

    extracted = extract_pptx_source_content(
        effect,
        owner_id="owner-a",
        reference_snapshot_id="11111111-1111-1111-1111-111111111111",
    )

    assert extracted.manifest.object_inventory.unclassified_object_ids == ()
    rel = {
        item.object_id: item
        for item in extracted.manifest.inventory_objects
    }["rel:ppt/slides/_rels/slide1.xml.rels:rIdHd"]
    assert rel.classification == "supported_relationship"
    assert not rel.content_bearing


def test_pptx_manifest_accepts_embedded_font_parts(tmp_path: Path) -> None:
    source = tmp_path / "source.pptx"
    _fixture_pptx(source)
    fonts = tmp_path / "fonts.pptx"
    rel_name = "ppt/_rels/presentation.xml.rels"
    font_rel = (
        '<Relationship Id="rIdFont{n}" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/font" '
        'Target="fonts/font{n}.fntdata"/>'
    )
    with ZipFile(source, "r") as package, ZipFile(fonts, "w", ZIP_DEFLATED) as output:
        for info in package.infolist():
            payload = package.read(info.filename)
            if info.filename == rel_name:
                payload = payload.replace(
                    b"</Relationships>",
                    ("".join(font_rel.format(n=n) for n in (1, 2)) + "</Relationships>").encode(),
                )
            output.writestr(info, payload)
        output.writestr("ppt/fonts/font1.fntdata", b"font-one")
        output.writestr("ppt/fonts/font2.fntdata", b"font-two")

    extracted = extract_pptx_source_content(
        fonts,
        owner_id="owner-a",
        reference_snapshot_id="11111111-1111-1111-1111-111111111111",
    )

    inventory = extracted.manifest.object_inventory
    assert inventory.unclassified_object_ids == ()
    classified = {item.object_id: item for item in extracted.manifest.inventory_objects}
    part = classified["part:ppt/fonts/font1.fntdata"]
    assert part.classification == "source_decorative"
    assert not part.content_bearing
    assert classified["rel:ppt/_rels/presentation.xml.rels:rIdFont2"].supported


@pytest.mark.parametrize("extension", ["png", "jpeg"])
@pytest.mark.parametrize("offsets", [(0.25, 0, 0.25, 0), (-0.1, 0, 0.25, 0),
                                    (0.25, -0.1, -0.1, -0.2)])
def test_pptx_cropped_picture_is_baked_into_its_own_asset(tmp_path: Path, extension, offsets) -> None:
    from io import BytesIO

    from PIL import Image

    from services.source_content.pptx_image_crop import bake_crop

    from services.source_content.digests import digest_bytes
    from services.svg_source_layout import source_pages

    wide = tmp_path / f"wide.{extension}"
    Image.new("RGBA" if extension == "png" else "RGB", (40, 20),
              (200, 30, 30, 128) if extension == "png" else (200, 30, 30)).save(wide)
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    text = slide.shapes.add_textbox(Inches(0.5), Inches(0.5), Inches(5), Inches(1))
    text.text_frame.text = "본문"
    picture = slide.shapes.add_picture(str(wide), Inches(1), Inches(2), Inches(4), Inches(2))
    picture.crop_left, picture.crop_top, picture.crop_right, picture.crop_bottom = offsets
    source = tmp_path / "cropped.pptx"
    deck.save(source)

    extracted = extract_pptx_source_content(
        source,
        owner_id="owner-a",
        reference_snapshot_id="11111111-1111-1111-1111-111111111111",
    )
    image = next(
        block
        for unit in extracted.manifest.units
        for block in unit.blocks
        if block.kind == "image"
    )
    assert not any(image.payload["crop"].values())
    assert tuple(image.payload["croppedFrom"]["crop"][side]
                 for side in ("left", "top", "right", "bottom")) == offsets
    asset = next(a for a in extracted.assets if a.asset_id == image.payload["assetId"])
    assert asset.content_digest == image.payload["contentDigest"]
    assert asset.content_digest != image.payload["croppedFrom"]["contentDigest"]
    assert source_pages(extracted.manifest) == extracted.manifest.units
    left, top, right, bottom = offsets
    expected_box = (round(40 * left), round(20 * top), 40 - round(40 * right), 20 - round(20 * bottom))
    with Image.open(BytesIO(asset.payload)) as normalized:
        assert normalized.size == (expected_box[2] - expected_box[0], expected_box[3] - expected_box[1])
        if any(value < 0 for value in offsets):
            assert normalized.format == "PNG" and normalized.mode == "RGBA"
            assert asset.media_type == "image/png"
            with Image.open(wide) as original_image:
                expected = Image.new("RGBA", normalized.size)
                intersection = (max(0, expected_box[0]), max(0, expected_box[1]),
                                min(40, expected_box[2]), min(20, expected_box[3]))
                expected.paste(original_image.convert("RGBA").crop(intersection),
                    (intersection[0] - expected_box[0], intersection[1] - expected_box[1]))
                assert normalized.tobytes() == expected.tobytes()
            assert normalized.getchannel("A").getextrema() == (0, 128 if extension == "png" else 255)

    original = wide.read_bytes()
    assert image.payload["croppedFrom"]["contentDigest"] == digest_bytes(original)
    assert bake_crop(original, {"left": -1e308, "top": 0, "right": 0, "bottom": 0}) is None
    assert bake_crop(original, {"left": -100000, "top": 0, "right": 0, "bottom": 0}) is None
    assert bake_crop(original, {"left": float("nan"), "top": 0, "right": 0, "bottom": 0}) is None
    assert bake_crop(original, {"left": 0.6, "top": 0, "right": 0.6, "bottom": 0}) is None
    assert bake_crop(b"not an image", {"left": 0.1, "top": 0, "right": 0, "bottom": 0}) is None
