"""Owner-scoped Studio preview of selected PPTX pages."""
from __future__ import annotations

import asyncio
import json
import re
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from fastapi import UploadFile
from pydantic import BaseModel, ConfigDict, Field, field_validator

from templates.pptx_safety.package_reader import PptxPackageReader
from utils.upload_limits import get_single_upload_limit_bytes, stream_upload_to_file

from services.document_canvas import document_canvas_from_source_slide_size

from .art_direction import Variant


class SourceSelection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    pages: list[int] = Field(min_length=1)
    mode: Literal["auto", "engine"] = "auto"
    brand: str = Field(default="", max_length=48)
    variant: Variant = "editorial"

    @field_validator("pages")
    @classmethod
    def ordered_pages(cls, numbers):
        if min(numbers) < 1 or len(set(numbers)) != len(numbers):
            raise ValueError("studio_source_pages")
        return numbers

    @field_validator("brand")
    @classmethod
    def plain_brand(cls, value):
        if value and not value.isprintable():
            raise ValueError("studio_source_brand")
        return value


def selected_numbers(selection: str, total: int) -> list[int]:
    """Validate before expanding ranges. The input deck bounds the work."""
    text = selection.strip()
    if not text or text == "전체":
        return list(range(1, total + 1))
    if text.startswith("["):
        numbers = json.loads(text)
        if not isinstance(numbers, list) or any(
                type(n) is not int or not 1 <= n <= total for n in numbers):
            raise ValueError("studio_source_pages")
        return numbers
    result, seen = [], set()
    for part in text.split(","):
        match = re.fullmatch(r"([0-9]+)(?:\s*-\s*([0-9]+))?", part.strip())
        if not match:
            raise ValueError("studio_source_pages")
        start, end = int(match[1]), int(match[2] or match[1])
        if not 1 <= start <= end <= total:
            raise ValueError("studio_source_pages")
        for number in range(start, end + 1):
            if number in seen:
                raise ValueError("studio_source_pages")
            seen.add(number)
            result.append(number)
    return result


def _inspect_upload(path: Path):
    package = PptxPackageReader(path)
    package.preflight()
    for name in package.member_names:
        if name.lower().endswith((".xml", ".rels")):
            package.read_xml(name)
    root = package.read_xml("ppt/presentation.xml")
    total = len(root.findall("./{*}sldIdLst/{*}sldId"))
    size = root.find("./{*}sldSz")
    if not total or size is None:
        raise ValueError("studio_source_file")
    canvas = document_canvas_from_source_slide_size(
        width_emu=int(size.get("cx", "0")), height_emu=int(size.get("cy", "0")))
    return total, canvas.model_dump(mode="json", by_alias=True)


def _render(inputs, plans, brand, theme=None):
    from .composite import prepare_composite, source_canvas
    from .composite_objects import Palette

    canvas = source_canvas(inputs)
    records, views = [], []
    palette = theme.palette if theme else Palette()
    for raw, plan in zip(inputs, plans, strict=True):
        if theme:
            plan = {**plan, "light_header": theme.light_header, "title_size": theme.title_size,
                    "table_style": theme.table}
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


async def submit_source(upload: UploadFile, pages: str, mode: str, brand: str, scope, *, pin=None, variant: Variant = "editorial"):
    from .jobs import create_source
    from .source_theme import registered_theme

    try:
        if not (upload.filename or "").lower().endswith(".pptx"):
            raise ValueError("studio_source_file")
        with TemporaryDirectory(prefix="studio-source-") as scratch:
            path = Path(scratch) / "source.pptx"
            await stream_upload_to_file(upload, path, limit_bytes=get_single_upload_limit_bytes(), label="PPTX")
            total, canvas = await asyncio.to_thread(_inspect_upload, path)
            choice = SourceSelection(pages=selected_numbers(pages, total), mode=mode, brand=brand, variant=variant)
            theme = await registered_theme(pin) if pin is not None else None
            settings = {"mode": choice.mode, "variant": choice.variant, "brand": choice.brand, "template_pin": pin,
                        "theme": asdict(theme) if theme else None}
            title = Path(upload.filename.replace("\\", "/")).stem.strip()[:160] or "Studio V2"
            return await create_source(scope, path, title, canvas, settings, choice.pages)
    finally:
        await upload.close()
