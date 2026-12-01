from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
from types import SimpleNamespace
import uuid

import pytest

from services.isolated_worker_contracts import ArtifactRef, IsolatedWorkerJob
from services.trusted_executor.composition import (
    create_trusted_worker_executor_runtime,
)
from services.trusted_executor.isolation_policy import IsolationUnavailableError
from services.trusted_executor.isolation_policy import SandboxFilesystemSpec
from services.trusted_executor.wire_transport import (
    ArtifactObjectStoreWireAdapter,
    SupervisedStdioWireTransport,
    _input_bundle_references,
    _physical_staging_plan,
)
from services.trusted_executor.worker_dispatcher import TrustedWorkerWireError
from workers.public_worker_store import (
    LocalContentAddressedStore,
    PublicWorkerExecutionError,
)


_DOCKER_TEST_IMAGE = (
    "alpine@sha256:28bd5fe8b56d1bd048e5babf5b10710ebe0bae67db86916198a6eec434943f8b"
)


class _FilesystemAuthority:
    def __init__(self, source: Path, published: Path) -> None:
        self.source = source
        self.published = published

    async def stage(self, *, reference: ArtifactRef, destination: Path) -> None:
        destination.parent.mkdir(parents=True, exist_ok=True)
        with self.source.open("rb") as incoming, destination.open("xb") as output:
            while chunk := incoming.read(64 * 1024):
                output.write(chunk)

    async def publish(self, *, reference: ArtifactRef, source: Path) -> None:
        self.published.parent.mkdir(parents=True, exist_ok=True)
        with source.open("rb") as incoming, self.published.open("xb") as output:
            while chunk := incoming.read(64 * 1024):
                output.write(chunk)


def _storage_key(owner_id: uuid.UUID, tenant_id: str, digest: str) -> str:
    tenant = hashlib.sha256(tenant_id.encode("utf-8")).hexdigest()
    return f"v1/tenant/{tenant}/owner/{owner_id}/sha256/{digest[:2]}/{digest}"


def _artifact_reference(
    *,
    owner_id: uuid.UUID,
    operation_id: uuid.UUID,
    tenant_id: str,
    kind: str,
    media_type: str,
    payload: bytes,
    storage_key: str | None = None,
) -> ArtifactRef:
    digest = hashlib.sha256(payload).hexdigest()
    return ArtifactRef(
        artifact_id=uuid.uuid4(),
        owner_id=owner_id,
        tenant_id=tenant_id,
        kind=kind,
        sha256=digest,
        size_bytes=len(payload),
        media_type=media_type,
        storage_key=storage_key or _storage_key(owner_id, tenant_id, digest),
        created_by_operation_id=operation_id,
        retention_class="ephemeral",
    )


def _furniture_receipt(shape: str) -> dict:
    """Receipt shapes as the producers emit them (svg_master_furniture, frame_attestation)."""
    receipt = {
        "version": "svg-system-furniture/v1", "svg_digest": "sha256:" + "a" * 64,
        "digest": "sha256:" + "b" * 64, "canvas": {"width": 1280, "height": 720},
        "element_ids": ["svg-system-master-furniture"], "images": {},
    }
    if shape == "common_header":
        receipt.update(
            master_digest="sha256:" + "c" * 64,
            generated_common_header={
                "origin": "generated-common-header", "contract": {"version": "svg-common-header/v2"},
                "page": 1, "index": 0, "count": 2, "selection": {"mode": "uniform"},
            },
        )
    elif shape == "template_frame":
        receipt.update(
            master_digest=None,
            generated_template_frame={
                "schema_version": "svg-template-furniture/v3", "frame_digest": "sha256:" + "b" * 64,
                "page_context": {"index": 0}, "groups": ["<g/>", "<g/>"], "binding_digest": "sha256:" + "d" * 64,
            },
        )
    return receipt


@pytest.mark.parametrize("damage", [
    None, "inline", "owner", "tenant", "operation", "kind", "media", "retention",
    "oversize", "size", "hash", "digest", "semantic", "missing",
])
def test_svg_font_manifest_reference_transport(tmp_path, damage):
    from services.svg_export_font_manifest import (
        MAX_FONT_MANIFEST_BYTES, encode_font_manifest, load_font_manifest,
    )
    from services.svg_templates.frame_fonts import build_font_manifest

    owner, operation = uuid.uuid4(), uuid.uuid4()
    manifest = build_font_manifest(()).model_dump(mode="json")
    encoded = encode_font_manifest(manifest)
    font_ref = _artifact_reference(owner_id=owner, operation_id=operation, tenant_id="fonts",
        kind="checkpoint", media_type="application/json", payload=encoded)
    slide = _artifact_reference(owner_id=owner, operation_id=operation, tenant_id="fonts",
        kind="slide-svg", media_type="image/svg+xml", payload=b"<svg/>")
    binding = {"artifactRef": font_ref.to_wire(), "manifestDigest": manifest["digest"]}
    bundle = {"schemaVersion": "public-svg-export-bundle/v1",
              "slides": [{"artifactRef": slide.to_wire()}], "fontManifestRef": binding}
    wire = binding["artifactRef"]
    mutations = {"owner": ("ownerId", str(uuid.uuid4())), "tenant": ("tenantId", "other"),
                 "operation": ("createdByOperationId", str(uuid.uuid4())),
                 "kind": ("kind", "source-manifest"), "media": ("mediaType", "text/plain"),
                 "retention": ("retentionClass", "published"),
                 "oversize": ("sizeBytes", MAX_FONT_MANIFEST_BYTES + 1),
                 "size": ("sizeBytes", len(encoded) + 1), "hash": ("sha256", "a" * 64)}
    if damage in mutations:
        key, invalid = mutations[damage]
        wire[key] = invalid
    elif damage == "inline":
        bundle["fontManifest"] = manifest
    elif damage == "digest":
        binding["manifestDigest"] = "sha256:" + "a" * 64
    elif damage == "semantic":
        encoded = json.dumps({**manifest, "required_families": ["missing"]}).encode()
        wire.update(sizeBytes=len(encoded), sha256=hashlib.sha256(encoded).hexdigest())
    payload = json.dumps(bundle).encode()
    ref = _artifact_reference(owner_id=owner, operation_id=operation, tenant_id="fonts",
        kind="export-bundle", media_type="application/json", payload=payload)
    path = tmp_path / "bundle.json"
    path.write_bytes(payload)
    job = IsolatedWorkerJob(role="export", operation_id=operation, attempt_token="font-reference",
        fencing_token=1, input_digest=ref.sha256, input_artifact=ref, capability="test.capability",
        deadline_epoch_seconds=int(time.time()) + 30)
    rejected_at_staging = {"inline", "owner", "tenant", "operation", "kind", "media", "retention", "oversize"}
    if damage in rejected_at_staging:
        with pytest.raises(TrustedWorkerWireError, match="trusted_worker_font_manifest_invalid"):
            _input_bundle_references(job, path)
        return
    references = _input_bundle_references(job, path)
    assert len(references) == 2 and references[1].artifact_id == font_ref.artifact_id

    def read(reference):
        assert reference.artifact_id == font_ref.artifact_id
        if damage == "missing":
            raise FileNotFoundError("missing staged font manifest")
        return encoded

    store = SimpleNamespace(read=read)
    if damage:
        with pytest.raises((ValueError, FileNotFoundError)):
            load_font_manifest(bundle, job, store)
    else:
        assert load_font_manifest(bundle, job, store) == manifest
        assert load_font_manifest({"fontManifest": manifest}, job, store) == manifest
        assert load_font_manifest({}, job, store) is None


def test_furniture_metadata_accepts_producer_shapes_and_rejects_malformed() -> None:
    from services.trusted_executor.wire_bundle_references import _furniture_metadata_valid as valid

    for shape in ("core", "common_header", "template_frame"):
        assert valid(_furniture_receipt(shape)), shape
    both = _furniture_receipt("common_header") | {"generated_template_frame": {"schema_version": "x"}}
    assert not valid(both)
    assert not valid(_furniture_receipt("core") | {"unexpected": 1})
    assert not valid(_furniture_receipt("common_header") | {"generated_common_header": "text"})
    assert not valid(_furniture_receipt("common_header") | {"master_digest": ""})
    huge = _furniture_receipt("template_frame")
    huge["generated_template_frame"]["groups"] = ["x" * (1024 * 1024)]
    assert not valid(huge)
    missing = _furniture_receipt("core")
    del missing["digest"]
    assert not valid(missing)


@pytest.mark.parametrize("schema_version", [
    "public-svg-export-bundle/v2",
    "public-svg-export-bundle/v3",
])
@pytest.mark.parametrize("system_furniture", [None, "core", "common_header", "template_frame"])
@pytest.mark.parametrize("source_lineage", [False, True])
def test_svg_bundle_shared_assets_have_one_physical_staging_entry(
    tmp_path: Path,
    schema_version: str,
    system_furniture: str | None,
    source_lineage: bool,
) -> None:
    owner_id = uuid.uuid4()
    operation_id = uuid.uuid4()
    tenant_id = "tenant-svg-shared-assets"
    slides = tuple(
        _artifact_reference(
            owner_id=owner_id,
            operation_id=operation_id,
            tenant_id=tenant_id,
            kind="slide-svg",
            media_type="image/svg+xml",
            payload=f"<svg>{index}</svg>".encode(),
        )
        for index in range(2)
    )
    source_manifest = _artifact_reference(
        owner_id=owner_id,
        operation_id=operation_id,
        tenant_id=tenant_id,
        kind="source-manifest",
        media_type="application/json",
        payload=b'{"source":"shared"}',
    )
    placement_manifests = tuple(
        _artifact_reference(
            owner_id=owner_id,
            operation_id=operation_id,
            tenant_id=tenant_id,
            kind="placement-manifest",
            media_type="application/json",
            payload=f'{{"page":{index}}}'.encode(),
        )
        for index in range(2)
    )
    derivative = _artifact_reference(
        owner_id=owner_id,
        operation_id=operation_id,
        tenant_id=tenant_id,
        kind="image-derivative",
        media_type="image/png",
        payload=b"shared-png",
    )
    lineage = _artifact_reference(
        owner_id=owner_id, operation_id=operation_id, tenant_id=tenant_id,
        kind="svg-export-source-lineage", media_type="application/json", payload=b'{"lineage":"shared"}',
    )
    bundle = {
        "schemaVersion": schema_version,
        "slides": [
            {
                "artifactRef": slide.to_wire(),
                "assets": {
                    "sourceManifestRef": source_manifest.to_wire(),
                    "placementManifestRef": placement.to_wire(),
                    "sourceManifestDigest": source_manifest.sha256,
                    "placementManifestDigest": placement.sha256,
                    "pageIndex": index,
                    "slideRevision": f"revision-{index}",
                    "derivatives": {"shared": derivative.to_wire()},
                },
            }
            for index, (slide, placement) in enumerate(
                zip(slides, placement_manifests, strict=True)
            )
        ],
    }
    if system_furniture:
        for entry in bundle["slides"]:
            entry["assets"]["systemFurniture"] = _furniture_receipt(system_furniture)
    if source_lineage:
        for entry in bundle["slides"]:
            entry["assets"].update(sourceLineageRef=lineage.to_wire(), sourceLineageDigest=lineage.sha256)
    bundle_payload = json.dumps(bundle, separators=(",", ":")).encode()
    bundle_reference = _artifact_reference(
        owner_id=owner_id,
        operation_id=operation_id,
        tenant_id=tenant_id,
        kind="export-bundle",
        media_type="application/json",
        payload=bundle_payload,
    )
    bundle_path = tmp_path / "bundle.json"
    bundle_path.write_bytes(bundle_payload)
    job = IsolatedWorkerJob(
        role="export",
        operation_id=operation_id,
        attempt_token="svg-shared-assets",
        fencing_token=1,
        input_digest=bundle_reference.sha256,
        input_artifact=bundle_reference,
        capability="test.capability",
        deadline_epoch_seconds=int(time.time()) + 30,
    )

    logical_references = _input_bundle_references(job, bundle_path)
    plan = _physical_staging_plan(
        object_root=(tmp_path / "input").resolve(),
        references=(bundle_reference, *logical_references),
    )

    assert len(logical_references) == 8 + 2 * source_lineage
    assert sum(reference == source_manifest for reference in logical_references) == 2
    assert sum(reference == derivative for reference in logical_references) == 2
    assert len(plan) == 7 + source_lineage
    assert len({item.destination for item in plan}) == len(plan)
    assert sum(item.reference.size_bytes for item in plan) == sum(
        reference.size_bytes
        for reference in (
            bundle_reference,
            *slides,
            source_manifest,
            *placement_manifests,
            derivative,
            *([lineage] if source_lineage else []),
        )
    )
    if source_lineage:
        from dataclasses import replace
        foreign_refs = (
            replace(lineage, owner_id=uuid.uuid4()),
            replace(lineage, tenant_id="foreign-tenant"),
            replace(lineage, created_by_operation_id=uuid.uuid4()),
            replace(lineage, kind="source-manifest"),
            replace(lineage, media_type="image/png"),
        )
        valid_assets = dict(bundle["slides"][0]["assets"])
        invalid_assets = [dict(valid_assets, sourceLineageRef=ref.to_wire()) for ref in foreign_refs]
        invalid_assets.extend(dict(valid_assets, sourceLineageDigest=digest) for digest in ("c" * 64, [], None))
        invalid_assets.extend({key: value for key, value in valid_assets.items() if key != removed}
                              for removed in ("sourceLineageRef", "sourceLineageDigest"))
        invalid_assets.append(dict(valid_assets, unknownLineage=True))
        for assets in invalid_assets:
            bundle["slides"][0]["assets"] = assets
            bundle_path.write_text(json.dumps(bundle), encoding="utf-8")
            with pytest.raises(TrustedWorkerWireError):
                _input_bundle_references(job, bundle_path)


def test_physical_staging_plan_rejects_conflicting_bytes_for_one_destination(
    tmp_path: Path,
) -> None:
    owner_id = uuid.uuid4()
    operation_id = uuid.uuid4()
    tenant_id = "tenant-staging-collision"
    first = _artifact_reference(
        owner_id=owner_id,
        operation_id=operation_id,
        tenant_id=tenant_id,
        kind="image-derivative",
        media_type="image/png",
        payload=b"first",
    )
    conflicting = _artifact_reference(
        owner_id=owner_id,
        operation_id=operation_id,
        tenant_id=tenant_id,
        kind="image-derivative",
        media_type="image/png",
        payload=b"different",
        storage_key=first.storage_key,
    )

    with pytest.raises(
        TrustedWorkerWireError,
        match="trusted_worker_stage_destination_collision",
    ):
        _physical_staging_plan(
            object_root=(tmp_path / "input").resolve(),
            references=(first, conflicting),
        )


def test_object_store_wire_adapter_stages_in_one_bounded_verified_pass(
    tmp_path: Path,
) -> None:
    payload = (b"trusted-worker-input" * 131_072) + b"end"
    owner_id = uuid.uuid4()
    digest = hashlib.sha256(payload).hexdigest()
    reference = ArtifactRef(
        artifact_id=uuid.uuid4(),
        owner_id=owner_id,
        tenant_id="tenant-wire-stream",
        kind="slide-html",
        sha256=digest,
        size_bytes=len(payload),
        media_type="text/html",
        storage_key=_storage_key(owner_id, "tenant-wire-stream", digest),
        created_by_operation_id=uuid.uuid4(),
        retention_class="ephemeral",
    )

    class _Probe:
        def __init__(self) -> None:
            import io

            self._stream = io.BytesIO(payload)
            self.read_sizes: list[int] = []

        def read(self, size: int = -1) -> bytes:
            self.read_sizes.append(size)
            if size < 0:
                raise AssertionError("wire staging attempted a whole-file read")
            return self._stream.read(size)

        def close(self) -> None:
            self._stream.close()

    class _Store:
        def __init__(self) -> None:
            self.probe = _Probe()

        async def open_read_stream(self, artifact: object) -> object:
            from services.artifact_store import ArtifactReadStream

            return ArtifactReadStream(
                body=self.probe,
                content_length=len(payload),
                media_type="text/html",
                etag=None,
            )

        async def put_stream(self, artifact: object, source: object) -> None:
            raise AssertionError("stage must not publish")

        async def head(self, artifact: object) -> object:
            return None

    async def scenario() -> None:
        store = _Store()
        destination = (tmp_path / "sandbox" / "input.html").resolve()
        await ArtifactObjectStoreWireAdapter(store).stage(
            reference=reference,
            destination=destination,
        )
        assert destination.read_bytes() == payload
        assert store.probe.read_sizes
        assert max(store.probe.read_sizes) <= 1024 * 1024

    asyncio.run(scenario())


def test_job_owned_store_keeps_old_inputs_and_all_outputs_active_until_capacity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PUBLIC_WORKER_ARTIFACT_CACHE_TTL_SECONDS", "1")
    monkeypatch.setenv("PUBLIC_WORKER_ARTIFACT_CACHE_MAX_BYTES", "16")
    monkeypatch.setenv("PPT_WORKER_OUTPUT_LIMIT_BYTES", "16")
    input_root = (tmp_path / "input").resolve()
    output_root = (tmp_path / "output").resolve()
    input_root.mkdir()
    active_deadline = time.time() + 30
    store = LocalContentAddressedStore(
        input_root, output_root,
        active_deadline_epoch_seconds=active_deadline,
    )
    owner_id = uuid.uuid4()
    operation_id = uuid.uuid4()
    payload = b"old-input"
    digest = hashlib.sha256(payload).hexdigest()
    source = ArtifactRef(
        artifact_id=uuid.uuid4(), owner_id=owner_id, tenant_id="tenant-active",
        kind="slide-html", sha256=digest, size_bytes=len(payload),
        media_type="text/html", storage_key=_storage_key(owner_id, "tenant-active", digest),
        created_by_operation_id=operation_id, retention_class="ephemeral",
    )
    input_path = input_root.joinpath(*source.storage_key.split("/"))
    input_path.parent.mkdir(parents=True)
    input_path.write_bytes(payload)
    old = time.time() - 3600
    os.utime(input_path, (old, old))

    assert store.verified_path(source) == input_path
    first_path = tmp_path / "first.bin"
    second_path = tmp_path / "second.bin"
    overflow_path = tmp_path / "overflow.bin"
    first_path.write_bytes(b"a" * 8)
    second_path.write_bytes(b"b" * 8)
    overflow_path.write_bytes(b"c")
    first = store.put_path(
        first_path, source=source, operation_id=operation_id,
        kind="slide-png", media_type="image/png",
    )
    second = store.put_path(
        second_path, source=source, operation_id=operation_id,
        kind="slide-png", media_type="image/png",
    )
    with pytest.raises(PublicWorkerExecutionError, match="cache_budget_exceeded"):
        store.put_path(
            overflow_path, source=source, operation_id=operation_id,
            kind="slide-png", media_type="image/png",
        )
    assert store.verified_path(first).is_file()
    assert store.verified_path(second).is_file()

    expired_store = LocalContentAddressedStore(
        input_root, output_root,
        active_deadline_epoch_seconds=time.time() - 1,
    )
    with pytest.raises(PublicWorkerExecutionError, match="artifact_expired"):
        expired_store.verified_path(source)
    with pytest.raises(PublicWorkerExecutionError, match="artifact_expired"):
        expired_store.put_path(
            overflow_path, source=source, operation_id=operation_id,
            kind="slide-png", media_type="image/png",
        )


def test_transport_cancel_releases_staging_reservation_and_removes_attempt_tree(
    tmp_path: Path,
) -> None:
    payload = b"0123456789"
    owner_id = uuid.uuid4()
    operation_id = uuid.uuid4()
    digest = hashlib.sha256(payload).hexdigest()
    reference = ArtifactRef(
        artifact_id=uuid.uuid4(), owner_id=owner_id, tenant_id="tenant-capacity",
        kind="slide-html", sha256=digest, size_bytes=len(payload),
        media_type="text/html", storage_key=_storage_key(owner_id, "tenant-capacity", digest),
        created_by_operation_id=operation_id, retention_class="ephemeral",
    )
    job = IsolatedWorkerJob(
        role="export", operation_id=operation_id, attempt_token="capacity-attempt",
        fencing_token=1, input_digest=digest, input_artifact=reference,
        capability="test.capability", deadline_epoch_seconds=int(time.time()) + 30,
    )

    class _CancellingAuthority:
        def __init__(self) -> None:
            self.calls = 0

        async def stage(self, *, reference: ArtifactRef, destination: Path) -> None:
            self.calls += 1
            await asyncio.to_thread(destination.parent.mkdir, parents=True, exist_ok=True)
            await asyncio.to_thread(destination.write_bytes, payload)
            raise asyncio.CancelledError

        async def publish(self, *, reference: ArtifactRef, source: Path) -> None:
            raise AssertionError("cancelled staging must not publish")

    authority = _CancellingAuthority()
    transport = SupervisedStdioWireTransport(
        artifact_authority=authority,
        isolation_report=SimpleNamespace(),
        staging_capacity_bytes=100,
    )

    async def scenario() -> None:
        for index in range(2):
            sandbox = (tmp_path / f"attempt-{index}").resolve()
            filesystem = SandboxFilesystemSpec(
                sandbox_root=sandbox,
                input_root=sandbox / "input",
                temporary_root=sandbox / "tmp",
                staged_inputs=(sandbox / "input" / Path(reference.storage_key),),
            )
            work_item = SimpleNamespace(
                launch_spec=SimpleNamespace(
                    filesystem=filesystem,
                    limits=SimpleNamespace(temporary_bytes=0),
                )
            )
            with pytest.raises(asyncio.CancelledError):
                await transport.execute(
                    work_item=work_item, job=job, payload=b"{}",
                    environment={
                        "PPT_WORKER_OUTPUT_LIMIT_BYTES": "90",
                        "PUBLIC_WORKER_ARTIFACT_CACHE_MAX_BYTES": "90",
                    },
                )
            assert not sandbox.exists()
        assert authority.calls == 2

    asyncio.run(scenario())


def test_runtime_factory_fails_closed_without_complete_platform_isolation(
    tmp_path: Path,
) -> None:
    authority = _FilesystemAuthority(tmp_path / "input", tmp_path / "published")
    with pytest.raises(IsolationUnavailableError, match="SANDBOX_BACKEND must be container, windows-local or linux-local"):
        create_trusted_worker_executor_runtime(
            staging_root=tmp_path / "staging",
            node_id="node-test",
            artifact_authority=authority,
        )


@pytest.mark.skip(reason="Docker transport is retired from current development validation")
def test_docker_transport_stages_runs_drains_publishes_and_removes_container(
    tmp_path: Path,
) -> None:
    docker = shutil.which("docker")
    if not docker:
        pytest.skip("docker CLI unavailable")
    owner_id = uuid.uuid4()
    operation_id = uuid.uuid4()
    presentation_id = uuid.uuid4()
    tenant_id = "tenant-wire-test"
    # An export bundle whose schema stages no further inputs.
    input_payload = b'{"schemaVersion":"docker-wire-test/v1","slides":[]}'
    input_digest = hashlib.sha256(input_payload).hexdigest()
    input_path = tmp_path / "authority-input.json"
    input_path.write_bytes(input_payload)
    input_reference = ArtifactRef(
        artifact_id=uuid.uuid4(),
        owner_id=owner_id,
        tenant_id=tenant_id,
        kind="export-bundle",
        sha256=input_digest,
        size_bytes=len(input_payload),
        media_type="application/vnd.presenton.export-bundle+json",
        storage_key=_storage_key(owner_id, tenant_id, input_digest),
        created_by_operation_id=operation_id,
        retention_class="ephemeral",
    )
    output_payload = b"trusted-docker-output"
    output_digest = hashlib.sha256(output_payload).hexdigest()
    output_reference = ArtifactRef(
        artifact_id=uuid.uuid4(),
        owner_id=owner_id,
        tenant_id=tenant_id,
        kind="slide-png",
        sha256=output_digest,
        size_bytes=len(output_payload),
        media_type="image/png",
        storage_key=_storage_key(owner_id, tenant_id, output_digest),
        created_by_operation_id=operation_id,
        retention_class="ephemeral",
    )
    attempt_token = "attempt-wire-test"
    job = IsolatedWorkerJob(
        role="export",
        operation_id=operation_id,
        attempt_token=attempt_token,
        fencing_token=7,
        input_digest=input_digest,
        input_artifact=input_reference,
        capability="test.capability",
        deadline_epoch_seconds=int(time.time()) + 30,
    )
    result = {
        "schemaVersion": "ppt-isolated-worker-result/v1",
        "role": job.role,
        "operationId": str(job.operation_id),
        "attemptTokenSha256": hashlib.sha256(attempt_token.encode()).hexdigest(),
        "fencingToken": job.fencing_token,
        "inputDigest": job.input_digest,
        "ok": True,
        "errorCode": None,
        "outputArtifact": output_reference.to_wire(),
    }
    worker_code = (
        "cat >/tmp/job.json; key=\"$1\"; data=\"$2\"; result=\"$3\"; "
        "mkdir -p \"/workspace/output/$(dirname \"$key\")\"; "
        "printf %s \"$data\" > \"/workspace/output/$key\"; "
        "dd if=/dev/zero bs=1024 count=128 1>&2 2>/dev/null; "
        "printf %s \"$result\""
    )
    capability_key = tmp_path / "capability.key"
    capability_key.write_bytes(b"k" * 32)
    published = tmp_path / "published" / "output.png"
    authority = _FilesystemAuthority(input_path, published)
    runtime = create_trusted_worker_executor_runtime(
        staging_root=tmp_path / "staging",
        node_id="node-test",
        artifact_authority=authority,
        environment={
            "PUBLIC_TRUSTED_WORKER_SANDBOX_BACKEND": "docker",
            "PUBLIC_TRUSTED_WORKER_DOCKER_IMAGE": _DOCKER_TEST_IMAGE,
            "PUBLIC_TRUSTED_WORKER_DOCKER_EXECUTABLE": docker,
        },
    )

    async def run() -> bytes:
        try:
            return await runtime.dispatcher.execute(
                job=job,
                presentation_id=presentation_id,
                payload=json.dumps(job.to_wire(), separators=(",", ":")).encode(),
                command=(
                    "/bin/sh",
                    "-c",
                    worker_code,
                    "trusted-worker",
                    output_reference.storage_key,
                    output_payload.decode("ascii"),
                    json.dumps(result, separators=(",", ":")),
                ),
                environment={
                    "PATH": os.environ.get("PATH", ""),
                    "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
                    "PUBLIC_WORKER_CAPABILITY_KEY_FILE": str(capability_key),
                    "PUBLIC_WORKER_ROLE": "export",
                    "PUBLIC_WORKER_OS_ISOLATION": "nonroot-readonly-tmpfs-network-none",
                    "PUBLIC_WORKER_SESSIONLESS": "1",
                },
            )
        finally:
            await runtime.close()

    stdout = asyncio.run(run())
    assert json.loads(stdout)["outputArtifact"] == output_reference.to_wire()
    assert published.read_bytes() == output_payload


@pytest.mark.parametrize("termination", ["deadline", "cancel"])
@pytest.mark.skip(reason="Docker transport is retired from current development validation")
def test_docker_transport_termination_removes_container(
    tmp_path: Path,
    termination: str,
) -> None:
    docker = shutil.which("docker")
    if not docker:
        pytest.skip("docker CLI unavailable")
    owner_id = uuid.uuid4()
    operation_id = uuid.uuid4()
    tenant_id = "tenant-docker-termination"
    payload = b'{"schemaVersion":"docker-termination-test/v1","slides":[]}'
    digest = hashlib.sha256(payload).hexdigest()
    source = tmp_path / "input.json"
    source.write_bytes(payload)
    reference = ArtifactRef(
        artifact_id=uuid.uuid4(),
        owner_id=owner_id,
        tenant_id=tenant_id,
        kind="export-bundle",
        sha256=digest,
        size_bytes=len(payload),
        media_type="application/vnd.presenton.export-bundle+json",
        storage_key=_storage_key(owner_id, tenant_id, digest),
        created_by_operation_id=operation_id,
        retention_class="ephemeral",
    )
    job = IsolatedWorkerJob(
        role="export",
        operation_id=operation_id,
        attempt_token="termination-attempt",
        fencing_token=3,
        input_digest=digest,
        input_artifact=reference,
        capability="test.capability",
        deadline_epoch_seconds=int(time.time()) + (2 if termination == "deadline" else 30),
    )
    key = tmp_path / "capability.key"
    key.write_bytes(b"k" * 32)
    runtime = create_trusted_worker_executor_runtime(
        staging_root=tmp_path / "staging",
        node_id="node-termination",
        artifact_authority=_FilesystemAuthority(source, tmp_path / "unused"),
        environment={
            "PUBLIC_TRUSTED_WORKER_SANDBOX_BACKEND": "docker",
            "PUBLIC_TRUSTED_WORKER_DOCKER_IMAGE": _DOCKER_TEST_IMAGE,
            "PUBLIC_TRUSTED_WORKER_DOCKER_EXECUTABLE": docker,
        },
    )
    prefix = f"presenton-worker-{str(operation_id)[:12]}"

    async def run() -> None:
        task = asyncio.create_task(
            runtime.dispatcher.execute(
                job=job,
                presentation_id=uuid.uuid4(),
                payload=json.dumps(job.to_wire(), separators=(",", ":")).encode(),
                command=("/bin/sh", "-c", "cat >/tmp/job.json; sleep 60"),
                environment={
                    "PUBLIC_WORKER_CAPABILITY_KEY_FILE": str(key),
                    "PUBLIC_WORKER_ROLE": "export",
                    "PUBLIC_WORKER_OS_ISOLATION": "nonroot-readonly-tmpfs-network-none",
                    "PUBLIC_WORKER_SESSIONLESS": "1",
                },
            )
        )
        try:
            if termination == "cancel":
                expires = time.monotonic() + 5
                while time.monotonic() < expires:
                    visible = await asyncio.to_thread(
                        subprocess.run,
                        [docker, "ps", "-a", "--filter", f"name={prefix}", "--format", "{{.Names}}"],
                        capture_output=True,
                        text=True,
                    )
                    if visible.stdout.strip():
                        break
                    await asyncio.sleep(0.05)
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            else:
                with pytest.raises(TrustedWorkerWireError, match="deadline_exceeded"):
                    await task
        finally:
            await runtime.close()

    asyncio.run(run())
    remaining = subprocess.run(
        [docker, "ps", "-a", "--filter", f"name={prefix}", "--format", "{{.Names}}"],
        check=True,
        capture_output=True,
        text=True,
    )
    assert remaining.stdout.strip() == ""
