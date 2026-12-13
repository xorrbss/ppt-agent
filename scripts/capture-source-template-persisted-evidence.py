"""Capture owner-scoped persisted slides for an independent source-template audit.

Database access is read-only. Document bodies and receipts are written to the
specified evidence directory; stdout contains counts and hashes only.
"""

import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import uuid


def json_object(value):
    if isinstance(value, str):
        value = json.loads(value)
    return value if isinstance(value, dict) else {}


def save_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


async def capture(args):
    import asyncpg

    job = json.loads(args.job_snapshot.read_text(encoding="utf-8-sig"))
    request = json_object(job["request_payload"])
    binding = json_object(request["_internal_svg_source_binding"])
    owner = binding["ownerId"]
    presentation_id = uuid.UUID(job["presentation_id"])
    connection = await asyncpg.connect(
        os.environ["DATABASE_URL"].replace("postgresql+asyncpg://", "postgresql://")
    )
    try:
        async with connection.transaction(readonly=True):
            await connection.execute(
                "SELECT set_config('presenton.owner_id',$1,true),"
                "set_config('presenton.tenant_id',$2,true),"
                "set_config('presenton.request_scope','on',true)",
                owner, os.environ.get("PPT_SERVICE_TENANT_ID", "default"),
            )
            rows = await connection.fetch(
                'SELECT id,"index",svg_content,content FROM slides '
                'WHERE presentation=$1 ORDER BY "index"', presentation_id,
            )
    finally:
        await connection.close()

    args.output_directory.mkdir(parents=True, exist_ok=True)
    slide_directory = args.output_directory / "saved-svg"
    slide_directory.mkdir(exist_ok=True)
    metadata, receipts, svg_receipts = [], [], []
    for row in rows:
        content = json_object(row["content"])
        svg_receipt = json_object(content.get("svgReceipt"))
        receipt = svg_receipt.get("source_preservation")
        svg = row["svg_content"] or ""
        page = int(row["index"]) + 1
        svg_bytes = svg.encode("utf-8")
        (slide_directory / f"page-{page:03d}.svg").write_bytes(svg_bytes)
        receipts.append(receipt)
        svg_receipts.append(svg_receipt)
        metadata.append({
            "page": page, "index": row["index"], "slide_id": str(row["id"]),
            "svg_utf8_sha256": hashlib.sha256(svg_bytes).hexdigest(),
            "svg_bytes": len(svg_bytes), "source_receipt_present": isinstance(receipt, dict),
        })

    expected = int(job["total_slides"])
    indices = [item["index"] for item in metadata]
    summary = {
        "presentation_id": str(presentation_id), "generation_job_id": job["id"],
        "readonly": True, "expected_pages": expected, "persisted_pages": len(metadata),
        "contiguous_source_order": indices == list(range(expected)),
        "source_receipts": sum(item["source_receipt_present"] for item in metadata),
        "slides": metadata,
        "limitations": ["Receipt presence does not prove validity, visibility or Office fidelity."],
    }
    save_json(args.output_directory / "ordered-source-retention-receipts.json", receipts)
    save_json(args.output_directory / "ordered-svg-receipts.json", svg_receipts)
    save_json(args.output_directory / "persisted-slide-evidence.json", summary)
    print(json.dumps({key: value for key, value in summary.items() if key != "slides"}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--job-snapshot", required=True, type=Path)
    parser.add_argument("--output-directory", required=True, type=Path)
    asyncio.run(capture(parser.parse_args()))
