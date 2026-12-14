"""Owner-scoped Studio preview of selected PPTX pages."""
from __future__ import annotations

import asyncio
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from fastapi import UploadFile
from pydantic import BaseModel, ConfigDict, Field, field_validator

from templates.pptx_safety.package_reader import PptxPackageReader
from utils.upload_limits import get_single_upload_limit_bytes, stream_upload_to_file

from .preview import remember


class SourceSelection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    pages: list[int] = Field(min_length=1, max_length=10)
    mode: Literal["auto", "engine"] = "auto"
    brand: str = Field(default="", max_length=48)

    @field_validator("pages")
    @classmethod
    def ordered_pages(cls, numbers):
        if min(numbers) < 1 or len(set(numbers)) != len(numbers):
            raise ValueError("studio_source_pages")
        return numbers

    @field_validator("brand")
    @classmethod
    def plain_brand(cls, value):
        if not value.isprintable():
            raise ValueError("studio_source_brand")
        return value


def _read_upload(path: Path, pages: list[int]):
    from .source_reader import read_pages

    package = PptxPackageReader(path)
    package.preflight()
    # The in-process reader follows OOXML relationships, so check XML parts
    # before opening the deck. No source is extracted onto the filesystem.
    for name in package.member_names:
        if name.lower().endswith((".xml", ".rels")):
            package.read_xml(name)
    inputs = read_pages(path, pages)
    if sum(len(item.get("blob", b"")) for page in inputs for item in page["items"]) > 3_000_000:
        raise ValueError("studio_size")
    return inputs


def _render(inputs, plans, brand, theme=None):
    from .composite import prepare_composite, source_canvas
    from .composite_objects import Palette

    canvas = source_canvas(inputs)
    records, views = [], []
    palette = theme.palette if theme else Palette()
    for raw, plan in zip(inputs, plans, strict=True):
        if theme:
            plan = {**plan, "light_header": theme.light_header, "title_size": theme.title_size}
        page, payload, _ = prepare_composite(raw, canvas, brand=brand, design=plan, palette=palette)
        title = plan.get("headline") or (max(page.heading, key=lambda el: el["w"])["text"]
                                         if page.heading else f"{page.number}쪽")
        svg = payload["svg_content"]
        route = plan["route"]
        records.append({"page": {"id": f"source-{page.number}", "title": title},
                        "svg": svg, "selected": route, "bound": payload})
        views.append({"number": page.number, "svg": svg, "width": page.width,
                      "height": page.height, "route": route, "headline": plan.get("headline")})
    return records, views, canvas.model_dump(mode="json", by_alias=True)


async def preview_source(upload: UploadFile, selection: SourceSelection, scope, *, pin=None):
    from .director import direct_pages

    start = time.monotonic()
    if not (upload.filename or "").lower().endswith(".pptx"):
        raise ValueError("studio_source_file")
    try:
        with TemporaryDirectory(prefix="studio-source-") as scratch:
            path = Path(scratch) / "source.pptx"
            await stream_upload_to_file(upload, path, limit_bytes=get_single_upload_limit_bytes(), label="PPTX")
            inputs = await asyncio.to_thread(_read_upload, path, selection.pages)
    finally:
        await upload.close()
    from .source_theme import registered_theme
    theme = await registered_theme(pin) if pin is not None else None
    plans, usage = await direct_pages(inputs, selection.mode, user_id=str(scope[0]))
    records, views, canvas = await asyncio.to_thread(_render, inputs, plans, selection.brand, theme)
    ticket = remember(scope, records, canvas=canvas)
    return {"slides": views, "ticket": ticket, "template_pin": pin,
            "usage": {**usage, "elapsed_ms": round((time.monotonic() - start) * 1000)}}
