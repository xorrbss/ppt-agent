"""A bounded Studio V2 preview. Clients never submit XML for publication."""
from __future__ import annotations

import asyncio
import secrets
import time
from collections import OrderedDict
from decimal import Decimal
from dataclasses import dataclass, field
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from services.studio_v2.author import author_pages
from services.studio_v2.design import render_page
from utils.svg_validation import validate_svg

Short = Annotated[str, Field(max_length=200)]
Number = Annotated[float, Field(allow_inf_nan=False, ge=-1e12, le=1e12)]
Ticket = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{43}$")]


class Page(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    title: str = Field(min_length=1, max_length=160)
    message: str = Field(max_length=400)
    message_binding: Literal["last_vs_target"] | None = None
    kind: Literal["trend", "table", "steps"]
    labels: list[Short] = Field(max_length=24)
    values: list[Number] = Field(max_length=24)
    unit: str = Field(max_length=12)
    target: Number | None
    columns: list[Short] = Field(max_length=12)
    emphasis_column: int | None = Field(default=None, ge=0, le=11)
    rows: list[Annotated[list[Short], Field(max_length=12)]] = Field(max_length=16)
    steps: list[Short] = Field(max_length=12)
    layout: str | None = Field(max_length=64)
    locked: bool

    @model_validator(mode="after")
    def check_shape(self):
        if self.locked and not self.layout:
            raise ValueError("studio_lock_needs_layout")
        if self.kind == "trend":
            if len(self.labels) < 2 or len(self.labels) != len(self.values) or not all(self.labels):
                raise ValueError("studio_trend_shape")
        elif self.kind == "table":
            if not self.columns or not self.rows or any(len(r) != len(self.columns) for r in self.rows):
                raise ValueError("studio_table_shape")
        elif not self.steps or not all(self.steps):
            raise ValueError("studio_steps_shape")
        if self.emphasis_column is not None and (
            self.kind != "table" or self.emphasis_column >= len(self.columns)
        ):
            raise ValueError("studio_unknown_column")
        if self.message_binding:
            if self.kind != "trend" or self.target is None:
                raise ValueError("studio_target_required")
            value = Decimal(str(self.values[-1]))
            delta = value - Decimal(str(self.target))
            unit = "%p" if self.unit == "%" else self.unit
            amount = format(abs(delta), "f").removesuffix(".0")
            diff = f"목표 대비 {'+' if delta > 0 else '-'}{amount}{unit}" if delta else "목표 달성"
            actual = format(value, "f").removesuffix(".0")
            self.message = f"{self.labels[-1]} 실적 {actual}{self.unit} · {diff}"
        return self


class PreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["engine", "hybrid", "creative"]
    slides: list[Page] = Field(min_length=1, max_length=10)
    previous_ticket: Ticket | None = None

    @model_validator(mode="after")
    def unique_pages(self):
        if len({s.id for s in self.slides}) != len(self.slides):
            raise ValueError("studio_duplicate_page")
        return self


class ExportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ticket: Ticket


@dataclass
class Preview:
    scope: tuple[UUID, str | None]
    slides: list[dict]
    size: int
    canvas: dict | None = None
    id: UUID = field(default_factory=uuid4)
    operation_id: UUID | None = None
    expires: float = field(default_factory=lambda: time.monotonic() + 1800)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


# Local single-API pilot. Restart/eviction expires the ticket instead of
# reconstructing an untrusted SVG from the browser. Published exports are durable.
_previews: OrderedDict[str, Preview] = OrderedDict()


def lookup(ticket, scope):
    item = _previews.get(ticket)
    if not item or item.scope != scope or item.expires <= time.monotonic():
        return None
    _previews.move_to_end(ticket)
    return item


def remember(scope, slides, *, canvas=None):
    saved = [{"page": s["page"], "svg": s["svg"], "selected": s["selected"]} for s in slides]
    if canvas is not None:
        # Native declarations never travel through a client-provided ticket payload.
        for record, slide in zip(saved, slides, strict=True):
            record["bound"] = slide["bound"]
    size = sum(len(s["svg"].encode()) for s in saved)
    if size > 4_000_000:
        raise ValueError("studio_size")
    now = time.monotonic()
    for key, item in list(_previews.items()):
        if item.expires <= now and not item.lock.locked():
            del _previews[key]
    owned = [k for k, v in _previews.items() if v.scope == scope and not v.lock.locked()]
    for key in owned[:-23]:
        del _previews[key]
    used = sum(v.size for v in _previews.values())
    for key, item in list(_previews.items()):
        if len(_previews) < 256 and used + size <= 64_000_000:
            break
        if not item.lock.locked():
            del _previews[key]
            used -= item.size
    if used + size > 64_000_000:
        raise ValueError("studio_size")
    key = secrets.token_urlsafe(32)
    _previews[key] = Preview(scope, saved, size, canvas=canvas)
    return key


def _compose(pages, artwork):
    results = []
    for n, page in enumerate(pages):
        slide = render_page(page, index=n, total=len(pages), creative_svg=artwork.get(page["id"]))
        for candidate in slide["candidates"]:
            validate_svg(candidate["svg"], width=1280, height=720)
        results.append(slide)
    return results


async def preview(request: PreviewRequest, scope):
    started = time.monotonic()
    pages = [p.model_dump() for p in request.slides]
    previous = lookup(request.previous_ticket, scope)
    prior = {s["page"]["id"]: s for s in previous.slides} if previous and previous.canvas is None else {}
    artwork = {}
    for p in pages:
        if p["layout"] != "creative":
            continue
        original = prior.get(p["id"])
        if not original or original["selected"] != "creative" or any(
            original["page"][field] != p[field] for field in p if field not in ("layout", "locked")
        ):
            raise ValueError("studio_creative_expired")
        artwork[p["id"]] = original["svg"]

    usage = {"calls": 0, "input_tokens": 0, "output_tokens": 0, "model": None}
    # Measure feasible layouts before any billable request.
    results = await asyncio.to_thread(_compose, pages, artwork)
    work = [p for p in pages if not p["locked"] and p["layout"] is None]
    if request.mode != "engine" and work:
        options = {s["page"]["id"]: [
            {k: c[k] for k in ("id", "score", "reason")} for c in s["candidates"]
        ] for s in results}
        reply = await author_pages(work, request.mode, user_id=str(scope[0]), layout_options=options)
        updated = {p["id"]: p for p in reply["pages"]}
        pages = [updated.get(p["id"], p) for p in pages]
        usage = reply["usage"]
        artwork.update(reply["creative_svgs"])
        results = await asyncio.to_thread(_compose, pages, artwork)
    token = remember(scope, results)
    usage["elapsed_ms"] = round((time.monotonic() - started) * 1000)
    return {"slides": results, "ticket": token, "usage": usage}
