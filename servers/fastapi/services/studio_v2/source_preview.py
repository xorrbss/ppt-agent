"""Owner-scoped Studio preview of selected PPTX pages."""
from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from fastapi import UploadFile
from pydantic import BaseModel, ConfigDict, Field, field_validator

from templates.pptx_safety.package_reader import PptxPackageReader
from utils.upload_limits import get_single_upload_limit_bytes, stream_upload_to_file

from services.document_canvas import document_canvas_from_source_slide_size

from .art_direction import Variant
from .source_theme import PACKAGED_LAYOUTS, SourceTheme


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


def _inspect_upload(path: Path, pages: str, *, collect_fonts=False):
    package = PptxPackageReader(path)
    package.preflight()
    root = package.read_xml("ppt/presentation.xml")
    total = len(root.findall("./{*}sldIdLst/{*}sldId"))
    size = root.find("./{*}sldSz")
    if not total or size is None:
        raise ValueError("studio_source_file")
    numbers = selected_numbers(pages, total)
    parts, characters = set(), set()
    if collect_fonts:
        from .source_fonts import font_parts
        parts = font_parts(package, root, numbers)
    for name in package.member_names:
        if name.lower().endswith((".xml", ".rels")):
            element = package.read_xml(name)
            if name in parts:
                for node in element.iter():
                    if node.text and node.tag.rsplit("}", 1)[-1] in {"t", "v"}:
                        characters.update(node.text)
    canvas = document_canvas_from_source_slide_size(
        width_emu=int(size.get("cx", "0")), height_emu=int(size.get("cy", "0")))
    return numbers, canvas.model_dump(mode="json", by_alias=True), characters


def _render(inputs, plans, brand, theme: SourceTheme | None = None, *,
            frames=None, start_index=0, total=None, on_body_text=None):
    from .composite import prepare_composite, source_canvas
    from .composite_objects import Palette

    canvas = source_canvas(inputs) if frames is None else frames.adaptations[0].target_canvas
    records, views = [], []
    palette = theme.palette if theme else Palette()
    for index, (raw, plan) in enumerate(zip(inputs, plans, strict=True), start_index):
        if theme is not None:
            plan = theme.apply(plan)
        page, payload, _ = prepare_composite(
            raw, canvas, brand=brand, design=plan, palette=palette,
            frames=frames, index=index, total=total if total is not None else len(inputs),
            on_body_text=on_body_text,
        )
        title = plan.get("headline") or (max(page.heading, key=lambda el: el["w"])["text"]
                                         if page.heading else f"{page.number}쪽")
        if "registered_binding" in payload:
            title = payload["registered_binding"].source_title or title
        svg = payload["svg_content"]
        route = plan["route"]
        record = {"page": {"id": f"source-{page.number}", "title": title},
                  "svg": svg, "selected": route, "bound": payload}
        if "registered_binding" in payload:
            record["registered_binding"] = payload.pop("registered_binding")
        records.append(record)
        views.append({"number": page.number, "svg": svg, "width": page.width,
                      "height": page.height, "route": route, "headline": plan.get("headline")})
    return records, views, canvas.model_dump(mode="json", by_alias=True)


async def submit_source(upload: UploadFile, pages: str, mode: str, brand: str, scope, *,
                        pin=None, variant: Variant = "editorial", frame_policy: str = "theme",
                        body_layout: str | None = None):
    from .jobs import create_source
    from .source_theme import registered_frame_theme, registered_theme

    try:
        if not (upload.filename or "").lower().endswith(".pptx"):
            raise ValueError("studio_source_file")
        with TemporaryDirectory(prefix="studio-source-") as scratch:
            path = Path(scratch) / "source.pptx"
            await stream_upload_to_file(upload, path, limit_bytes=get_single_upload_limit_bytes(), label="PPTX")
            numbers, canvas, characters = await asyncio.to_thread(
                _inspect_upload, path, pages,
                collect_fonts=frame_policy == "registered" and body_layout in PACKAGED_LAYOUTS)
            choice = SourceSelection(pages=numbers, mode=mode, brand=brand, variant=variant)
            font_binding = None
            if frame_policy not in ("registered", "theme") or (
                    frame_policy == "registered" and (pin is None or choice.variant != "template")):
                raise ValueError("studio_frame_selection_required")
            if body_layout is not None and (frame_policy != "registered" or
                                            body_layout not in {"source-v1", "adaptive-v1", *PACKAGED_LAYOUTS}):
                raise ValueError("studio_body_layout_invalid")
            if frame_policy == "registered":
                theme, canvas, font_binding = await registered_frame_theme(
                    pin, choice.pages, canvas, choice.brand, body_layout=body_layout or "adaptive-v1",
                    characters=characters)
            else:
                theme = await registered_theme(pin) if pin is not None else None
            settings = {"mode": choice.mode, "variant": choice.variant, "brand": choice.brand, "template_pin": pin,
                        "theme": theme.model_dump(mode="json") if theme is not None else None}
            title = Path(upload.filename.replace("\\", "/")).stem.strip()[:160] or "Studio V2"
            return await create_source(scope, path, title, canvas, settings, choice.pages,
                                       font_binding=font_binding)
    finally:
        await upload.close()
