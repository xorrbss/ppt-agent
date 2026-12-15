"""Fork an immutable document, replaying only the user-edited page."""
from __future__ import annotations

import asyncio
from base64 import urlsafe_b64encode
from hashlib import sha256
from io import BytesIO

from fastapi import HTTPException
from pptx import Presentation
from sqlalchemy import select

from services.database import async_session_maker
from utils.hashing import canonical_json_sha256

from .assets import read_source
from .documents import StudioPage, get_document
from .jobs import _enqueue, _source, new_document
from .premium_edit import editable_targets
from .source_edits import SourceEditBatch, apply_edits, editable_items, source_revision
from .source_theme import PACKAGED_LAYOUTS
from .source_reader import read_deck_pages


def replay(raw, overlays, revision):
    """Always compare to the unchanged source. No edit chain grows on subsequent saves."""
    batch = overlays.get(str(raw["number"]))
    if batch is None:
        return raw
    return apply_edits(raw, batch, revision=revision)


def _materialize(data, number, overlays, revision, change):
    raw = read_deck_pages(Presentation(BytesIO(data)), [number])[0]
    current = replay(raw, overlays, revision)
    if change is None:
        return [i.model_dump() for i in editable_items(current)]
    updated = apply_edits(current, change, revision=revision)
    original = {i.item_id: i for i in editable_items(raw)}
    edits = [dict(item_id=s["id"], text=s["text"], expected_digest=original[s["id"]].digest)
             for s in updated["items"] if s["id"] in original and original[s["id"]].text != s["text"]]
    merged = dict(overlays)
    if edits:
        merged[str(number)] = SourceEditBatch.model_validate(dict(
            page=number, revision=revision, edits=edits)).model_dump(mode="json")
    else:
        merged.pop(str(number), None)
    return merged


async def source_boxes(scope, ticket, number, change: SourceEditBatch | None = None, *,
                       premium=False, free_layout=False, rebalance=False):
    async with async_session_maker() as session:
        parent = await _source(session, scope, ticket)
        pages = (await session.execute(select(StudioPage.number, StudioPage.state)
                 .where(StudioPage.document_id == parent.id).order_by(StudioPage.position))).all()
        if number not in [p.number for p in pages]:
            raise HTTPException(404, "해당 원본 페이지가 없습니다.")
        if parent.state != "ready" or any(p.state != "ready" for p in pages):
            raise HTTPException(409, "모든 페이지 생성이 끝나면 수정할 수 있습니다.")
        data = await read_source(session, scope, parent.source_ref)
        revision = source_revision(parent.id, sha256(data).hexdigest(), [p.number for p in pages])
        overlays = parent.settings.get("source_edits", {})
        protected = parent.settings.get("premium_pages", [])
        targets = None
        if number in protected:
            pinned_plan = await session.scalar(select(StudioPage.plan).where(
                StudioPage.document_id == parent.id, StudioPage.number == number))
            targets = editable_targets(pinned_plan)
            if premium or not targets:
                raise HTTPException(409, "이 페이지의 구성은 고정되어 있습니다. 이전 버전에서 수정하세요.")
            if change and (change.page != number or any(e.item_id not in targets for e in change.edits)):
                raise HTTPException(409, "재배치된 독립 문구만 수정할 수 있습니다.")
    if rebalance:
        from .premium_layout import rebalance_saved
        from .source_theme import restore_theme

        if targets is None or premium or change is not None:
            raise HTTPException(409, "이미 구성된 독립 문구만 정리할 수 있습니다.")
        try:
            updated = await asyncio.to_thread(rebalance_saved, pinned_plan["premium_layer"],
                                              restore_theme(parent.settings).palette)
        except (ValueError, KeyError, IndexError, AttributeError, TypeError):
            raise HTTPException(409, "저장된 배치를 확인할 수 없습니다. 이전 버전을 유지합니다.") from None
        if updated is None:
            raise HTTPException(409, "기존 배치를 유지하는 편이 안전합니다. 새 버전을 만들지 않았습니다.")
        result = overlays
        key = canonical_json_sha256(["studio-balance/v1", ticket, number, updated["layer"]["digest"]])
    elif premium:
        if (parent.settings.get("theme") or {}).get("body_layout") not in PACKAGED_LAYOUTS:
            raise HTTPException(409, "등록 프레임의 최신 본문 배치에서만 프리미엄 디자인을 요청할 수 있습니다.")
        result = overlays
        schema = "studio-premium-layout/v1" if free_layout else "studio-premium/v1"
        key = canonical_json_sha256([schema, ticket, number])
    else:
        try:
            result = await asyncio.to_thread(_materialize, data, number, overlays, revision, change)
        except ValueError:
            raise HTTPException(409, "이전 문안과 일치하지 않습니다. 원문을 다시 열어 주세요.") from None
        if change is None:
            if targets is not None:
                result = [{**item, "line_count": targets[item["item_id"]]} for item in result
                          if item["item_id"] in targets]
            return dict(revision=revision, page=number, items=result)
        key = canonical_json_sha256(["studio-edit/v1", ticket, change.model_dump(mode="json")])
    # Serialize saves on the immutable parent and replay the same ticket on retries.
    child_ticket = urlsafe_b64encode(bytes.fromhex(key)).decode("ascii").rstrip("=")
    async with async_session_maker.begin() as session:
        doc = await _source(session, scope, ticket, lock=True)
        if (parent.id != doc.id or doc.state != "ready" or parent.source_ref != doc.source_ref
                or overlays != doc.settings.get("source_edits", {})):
            raise HTTPException(409, "원본 버전이 달라졌습니다. 다시 열어 주세요.")
        existing = await get_document(session, scope, ticket=child_ticket)
        if existing:
            return existing.ticket
        settings = {
            **doc.settings, "source_edits": result, "parent_ticket": doc.ticket,
            "premium_pages": [*protected, number] if premium else protected,
            "premium_page": number if premium else None,
            "premium_strategy": ("reflow" if free_layout else "vectors") if premium else None,
            "parent_revision": revision, "edited_page": None if premium else number,
        }
        child = await new_document(session, scope, doc.title, len(pages), "source",
                                   canvas=doc.canvas, settings=settings)
        child.ticket, child.source_ref = child_ticket, doc.source_ref
        bound = source_revision(child.id, sha256(data).hexdigest(), [p.number for p in pages])
        child.settings = {**child.settings, "reviews": {}, "source_edits":
                          {k: {**v, "revision": bound} for k, v in result.items()}}
        await _enqueue(session, child)
        # Only copy references to immutable, scope-checked records. Rerender the edit without AI.
        rows = await session.scalars(select(StudioPage).where(StudioPage.document_id == doc.id)
                                     .order_by(StudioPage.position))
        for old in rows:
            target = old.number == number
            plan = old.plan
            if target and premium:
                plan = {**(plan or {}), "premium_state": "requested", "free_layout": free_layout}
            elif target and targets is not None:
                if plan != pinned_plan:
                    raise HTTPException(409, "프리미엄 버전이 변경됐습니다. 다시 열어 주세요.")
                if rebalance:
                    plan = {**plan, "premium_layer": updated}
                else:
                    plan = {**plan, "premium_edit_base": plan.get("premium_edit_base", overlays.get(str(number)))}
            elif target:
                plan = {**(plan or {}), "headline": None, "route": "engine"}
            session.add(StudioPage(document_id=child.id, number=old.number, position=old.position,
                                   state="pending" if target else old.state, plan=plan,
                                   record=None if target and not premium else old.record))
        return child_ticket
