from __future__ import annotations

import asyncio
from io import BytesIO
from pathlib import Path

import pytest
from fastapi import HTTPException, UploadFile

from api.v1.ppt.endpoints import fonts


def _font_upload(payload: bytes) -> UploadFile:
    return UploadFile(
        filename="BrandFont.ttf",
        file=BytesIO(payload),
        headers={"content-type": "font/ttf"},
    )


def test_upload_font_streams_normal_file_within_limit(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(fonts, "get_fonts_directory", lambda: str(tmp_path))
    monkeypatch.setattr(fonts, "get_single_upload_limit_bytes", lambda: 4)
    monkeypatch.setattr(fonts.uuid, "uuid4", lambda: "12345678-0000-0000-0000-000000000000")
    monkeypatch.setattr(
        fonts,
        "validate_and_extract_font_name",
        lambda _path: "Brand Font",
    )

    response = asyncio.run(fonts.upload_font(_font_upload(b"font")))

    assert response.success is True
    assert response.font_name == "Brand Font"
    assert "font_path" not in response.model_dump()
    assert (tmp_path / "BrandFont_12345678.ttf").read_bytes() == b"font"


def test_upload_font_rejects_stream_over_limit_and_removes_partial_file(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(fonts, "get_fonts_directory", lambda: str(tmp_path))
    monkeypatch.setattr(fonts, "get_single_upload_limit_bytes", lambda: 4)
    monkeypatch.setattr(fonts.uuid, "uuid4", lambda: "12345678-0000-0000-0000-000000000000")
    monkeypatch.setattr("utils.upload_limits.UPLOAD_CHUNK_BYTES", 2)

    with pytest.raises(HTTPException) as error:
        asyncio.run(fonts.upload_font(_font_upload(b"abcde")))

    assert error.value.status_code == 413
    assert "4 bytes" in str(error.value.detail)
    assert list(tmp_path.iterdir()) == []


def test_upload_font_rejects_traversal_filename(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    upload = _font_upload(b"font")
    upload.filename = "../BrandFont.ttf"
    monkeypatch.setattr(fonts, "get_fonts_directory", lambda: str(tmp_path))

    with pytest.raises(HTTPException) as error:
        asyncio.run(fonts.upload_font(upload))

    assert error.value.status_code == 400
    assert list(tmp_path.iterdir()) == []


def test_upload_font_removes_bytes_when_parser_rejects_them(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(fonts, "get_fonts_directory", lambda: str(tmp_path))
    monkeypatch.setattr(fonts, "get_single_upload_limit_bytes", lambda: 8)
    monkeypatch.setattr(fonts.uuid, "uuid4", lambda: "12345678-0000-0000-0000-000000000000")

    def reject(_path: str) -> str:
        raise HTTPException(status_code=422, detail="Invalid font file")

    monkeypatch.setattr(fonts, "validate_and_extract_font_name", reject)

    with pytest.raises(HTTPException) as error:
        asyncio.run(fonts.upload_font(_font_upload(b"badfont")))

    assert error.value.status_code == 422
    assert list(tmp_path.iterdir()) == []


def test_delete_font_rejects_traversal(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    fonts_dir = tmp_path / "fonts"
    fonts_dir.mkdir()
    outside = tmp_path / "outside.ttf"
    outside.write_bytes(b"keep")
    monkeypatch.setattr(fonts, "get_fonts_directory", lambda: str(fonts_dir))

    with pytest.raises(HTTPException) as error:
        asyncio.run(fonts.delete_font("../outside.ttf"))

    assert error.value.status_code == 400
    assert outside.read_bytes() == b"keep"


@pytest.fixture
def template_font_delivery(monkeypatch, tmp_path):
    import hashlib
    import json
    import uuid
    from types import SimpleNamespace
    from services.svg_templates import catalog, storage
    from services.svg_templates.frame_fonts import build_font_manifest, bytes_digest
    from services.authored_vnext.semantic.typography import NativeFontByteRegistry
    from models.svg_template_frame import SvgTemplateFontAsset
    from models.sql.public_artifact import ArtifactRef, artifact_storage_key
    from services.artifact_store import DurableArtifactService, LocalDevelopmentArtifactObjectStore
    import base64

    owner, template_id = uuid.uuid4(), uuid.uuid4()
    monkeypatch.setattr(catalog, "get_current_owner_id", lambda: owner)
    monkeypatch.setattr(catalog, "get_current_tenant_id", lambda: "font-test")
    assets = []
    font_root = Path(__file__).resolve().parents[3] / "nextjs/public/fonts/pretendard"
    for weight, name in ((400, "Regular"), (700, "Bold")):
        content = (font_root / f"Pretendard-{name}.ttf").read_bytes()
        receipt = NativeFontByteRegistry().register(content)
        assets.append(SvgTemplateFontAsset(asset_id=name, digest=bytes_digest(content),
            family=receipt.family, face=receipt.face, weight=weight,
            data_base64=base64.b64encode(content).decode(), family_aliases=(receipt.family,)))
    manifest = build_font_manifest(tuple(assets)).model_dump(mode="json")
    raw = json.dumps({"schema_version": "svg-template-material/v1",
        "package": {"font_manifest": manifest}, "style_projection": {}}).encode()
    sha = hashlib.sha256(raw).hexdigest()
    ref = ArtifactRef(artifact_id=uuid.uuid4(), owner_id=owner, tenant_id="font-test",
        kind="source-manifest", sha256=sha, size_bytes=len(raw), media_type="application/json",
        storage_key=artifact_storage_key(owner_id=owner, tenant_id="font-test", digest=sha),
        created_by_operation_id=uuid.uuid4(), retention_class="published")
    store = LocalDevelopmentArtifactObjectStore(tmp_path / "objects", observe_authority_metrics=False)
    asyncio.run(store.put_bytes(ref, raw))
    service = DurableArtifactService(store)
    state = SimpleNamespace(ref=ref, reads=0, template_id=template_id, digest="sha256:" + "a" * 64,
                            manifest=manifest, owner=owner)
    async def resolve_ref(_session, **kwargs):
        assert kwargs["owner_id"] == owner and kwargs["tenant_id"] == "font-test"
        assert kwargs["expected_digest"] == state.ref.sha256
        state.reads += 1
        return state.ref
    monkeypatch.setattr(service, "resolve_ref", resolve_ref)
    monkeypatch.setattr(storage, "configured_public_artifact_service", lambda: service)
    version = SimpleNamespace(digest=state.digest, package={"schema_version": "svg-template-material-ref/v1",
        "artifact_ref": ref.model_dump(mode="json", by_alias=True)})
    class Session:
        async def scalar(self, query):
            params = list(query.compile().params.values())
            # Verify both real queries carry owner and tenant predicates.
            if owner not in params or "font-test" not in params:
                return None
            if query.column_descriptions[0]["entity"].__name__ == "SvgTemplate":
                return SimpleNamespace(id=template_id) if template_id in params else None
            return version if 1 in params else None
    state.session, state.version, state.store = Session(), version, store
    return state


def test_template_fonts_deliver_selected_collection_faces(template_font_delivery):
    import base64
    import hashlib
    import json
    from io import BytesIO
    from fontTools.ttLib import TTCollection, TTFont
    from models.sql.public_artifact import artifact_storage_key
    from services.svg_templates.frame_fonts import build_font_manifest, font_asset_from_bytes, bytes_digest

    state = template_font_delivery
    collection = TTCollection()
    collection.fonts = [TTFont(BytesIO(base64.b64decode(asset["data_base64"])))
                        for asset in state.manifest["assets"]]
    output = BytesIO()
    collection.save(output)
    content = output.getvalue()
    manifest = build_font_manifest(tuple(font_asset_from_bytes(content, collection_index=index)
                                         for index in range(2))).model_dump(mode="json")
    raw = json.dumps({"schema_version": "svg-template-material/v1",
        "package": {"font_manifest": manifest}, "style_projection": {}}).encode()
    sha = hashlib.sha256(raw).hexdigest()
    state.ref = state.ref.model_copy(update={"sha256": sha, "size_bytes": len(raw),
        "storage_key": artifact_storage_key(owner_id=state.owner, tenant_id="font-test", digest=sha)})
    state.version.package["artifact_ref"] = state.ref.model_dump(mode="json", by_alias=True)
    asyncio.run(state.store.put_bytes(state.ref, raw))

    response = asyncio.run(fonts.get_template_fonts(state.template_id, 1, state.digest, state.session))
    faces = json.loads(response.body)["fonts"]
    assert [face["weight"] for face in faces] == [400, 700]
    for face in faces:
        delivered = base64.b64decode(face["data_url"].split(",", 1)[1])
        assert delivered[:4] == b"\x00\x01\x00\x00"
        assert face["format"] == "truetype"
        assert face["digest"] == bytes_digest(content)
        with TTFont(BytesIO(delivered)) as font:
            assert font["OS/2"].usWeightClass == face["weight"]


def test_template_fonts_deliver_verified_intrinsic_faces_without_paths(template_font_delivery):
    import json
    state = template_font_delivery
    response = asyncio.run(fonts.get_template_fonts(state.template_id, 1, state.digest, state.session))
    body = json.loads(response.body)
    assert response.headers["cache-control"] == "private, no-store"
    assert [face["weight"] for face in body["fonts"]] == [400, 700]
    for face in body["fonts"]:
        assert face["style"] == "normal" and face["format"] == "truetype"
        assert face["data_url"].startswith("data:font/ttf;base64,")
        assert set(face) == {"family", "family_aliases", "weight", "style", "format", "digest", "data_url"}
    assert state.reads == 1


@pytest.mark.parametrize("revision,digest", [(2, "sha256:" + "a" * 64), (1, "sha256:" + "b" * 64)])
def test_template_fonts_reject_wrong_pin_before_read(template_font_delivery, revision, digest):
    state = template_font_delivery
    with pytest.raises(HTTPException) as error:
        asyncio.run(fonts.get_template_fonts(state.template_id, revision, digest, state.session))
    assert error.value.status_code == 409 and state.reads == 0


def test_template_fonts_reject_other_owner_before_read(template_font_delivery, monkeypatch):
    from services.svg_templates import catalog
    state = template_font_delivery
    monkeypatch.setattr(catalog, "get_current_owner_id", lambda: fonts.uuid.uuid4())
    with pytest.raises(HTTPException) as error:
        asyncio.run(fonts.get_template_fonts(state.template_id, 1, state.digest, state.session))
    assert error.value.status_code == 404 and state.reads == 0


@pytest.mark.parametrize("failure", ["owner", "path", "bytes", "font_digest"])
def test_template_fonts_reject_invalid_artifact_or_font(template_font_delivery, failure):
    import json
    from services.svg_templates.frame_fonts import artifact_digest
    state = template_font_delivery
    if failure == "owner":
        state.version.package["artifact_ref"]["ownerId"] = str(fonts.uuid.uuid4())
    elif failure == "path":
        state.ref = state.ref.model_copy(update={"storage_key": "../../outside.ttf"})
    elif failure == "bytes":
        state.store._path(state.ref).write_bytes(b"corrupt")
    else:
        # A valid outer artifact still cannot authorize corrupt inner font bytes.
        material = {"schema_version": "svg-template-material/v1", "package": {"font_manifest": state.manifest}, "style_projection": {}}
        state.manifest["assets"][0]["data_base64"] = "Y29ycnVwdA=="
        from models.svg_template_frame import SvgTemplateFontManifest
        state.manifest["digest"] = artifact_digest(SvgTemplateFontManifest.model_validate(state.manifest))
        import hashlib
        raw = json.dumps(material).encode()
        sha = hashlib.sha256(raw).hexdigest()
        from models.sql.public_artifact import artifact_storage_key
        state.ref = state.ref.model_copy(update={"sha256": sha, "size_bytes": len(raw),
            "storage_key": artifact_storage_key(owner_id=state.owner, tenant_id="font-test", digest=sha)})
        state.version.package["artifact_ref"] = state.ref.model_dump(mode="json", by_alias=True)
        asyncio.run(state.store.put_bytes(state.ref, raw))
    with pytest.raises(HTTPException) as error:
        asyncio.run(fonts.get_template_fonts(state.template_id, 1, state.digest, state.session))
    assert error.value.status_code == 409
