"""Measure a single page before publishing its immutable, server-produced SVG."""
from hashlib import sha256

from fastapi import HTTPException
from sqlalchemy import func, select

from models.sql.presentation import PresentationModel
from models.sql.slide import SlideModel
from services.document_canvas import parse_canvas_metadata
from services.generation_core.drivers.svg.native_publish import canvas_point_per_px
from services.generation_core.drivers.svg.publish import svg_slide_content
from services.svg_page_publication import set_svg_page
from services.svg_renderer import render_svg_with_metrics

from .assets import unpack_record
from .documents import get_page


async def measured_content(record, canvas_json):
    svg = record["svg"]
    canvas = parse_canvas_metadata(canvas_json) if canvas_json else None
    bound = record.get("bound", {"svg_content": svg})
    if bound["svg_content"] != svg:
        raise ValueError("studio_content_changed")
    binding = record.get("registered_binding")
    options = {"physical_canvas": canvas} if canvas else {}
    if binding is not None:
        from .registered_publication import measured_binding, measurement_manifest

        options["inline_template"] = (binding.frame, binding.dynamic_values)
        options["font_manifest"] = measurement_manifest(binding)
        if binding.origin.body_font_manifest is not None:
            options["inline_body_font_digest"] = options["font_manifest"].digest
    measured = await render_svg_with_metrics(
        svg, width=canvas.width_px if canvas else 1280, height=canvas.height_px if canvas else 720,
        **options)
    if not measured.quality.get("passed"):
        raise ValueError("studio_layout_rejected")
    if binding is not None:
        proof = measured_binding(record, canvas, measured.quality, options["font_manifest"].digest)
        bound = {**bound, "studio_frame": proof}
    content = svg_slide_content(
        {**bound, "quality": measured.quality, "png_sha256": sha256(measured.png).hexdigest()},
        role="content", source=record["page"]["title"],
        pt_per_px=canvas_point_per_px(canvas) if canvas else .75)
    if canvas:
        receipt = content["svgReceipt"].get("nativeObjects", {})
        if receipt.get("accepted", 0) != bound["expected_objects"] or receipt.get("dropped"):
            raise ValueError("studio_native_rejected")
        content["svgReceipt"]["requiredNativeObjects"] = bound["expected_objects"]
    fields = {}
    set_svg_page(fields, svg_content=svg, content=content, quality=measured.quality, png=measured.png)
    if binding is not None:
        # The browser cannot be assumed to have the revision's approved fonts.
        # Reuse this measured paint, keeping the canonical SVG for editing/export.
        record["_preview_png"] = measured.png
    # Never pack the hydrated frame and its font bytes into the Studio record.
    record.pop("registered_binding", None)
    return fields["content"]


async def publish_for_export(session, doc, scope):
    """Materialize the existing canonical slide format only for the first export."""
    deck = await session.scalar(select(PresentationModel).where(
        PresentationModel.id == doc.id, PresentationModel.owner_id == scope[0]).with_for_update())
    if deck is None or deck.revision != 0 or deck.lifecycle_status not in {"staging", "published"}:
        raise HTTPException(409, "저장된 버전이 변경됐습니다. 최신 시안을 다시 확인하세요.")
    theme = doc.settings.get("theme") if doc.kind == "source" else None
    if isinstance(theme, dict) and (
            theme.get("frame_policy") == "registered" or theme.get("schema_version") == "studio-source-design/v2"):
        from services.svg_templates.frame_fonts import font_validation_scope
        from .registered_export import registered_export

        try:
            with font_validation_scope():
                registered = await registered_export(session, doc, deck, scope)
                await _publish_pages(session, doc, deck, scope, registered)
        except (KeyError, ValueError, TypeError, AttributeError, IndexError) as exc:
            raise HTTPException(409, "등록 템플릿 검증에 실패했습니다. 새 시안을 생성해 주세요.") from exc
    elif deck.lifecycle_status != "published":
        await _publish_pages(session, doc, deck, scope)


async def _publish_pages(session, doc, deck, scope, registered=None):
    published = deck.lifecycle_status == "published"
    if registered is not None:
        from .registered_export import registered_content

        count = await session.scalar(select(func.count()).select_from(SlideModel).where(
            SlideModel.presentation == deck.id))
        if count != (deck.n_slides if published else 0):
            raise HTTPException(409, "저장된 페이지 수가 일치하지 않습니다.")
    for index in range(deck.n_slides):
        page = await get_page(session, doc, index)
        if page is None or page.state != "ready" or not page.record:
            raise HTTPException(409, "모든 페이지가 완료된 후 내보낼 수 있습니다.")
        record = await unpack_record(session, scope, page.record)
        if doc.kind == "editor":
            try:
                content = await measured_content(record, None)
            except ValueError as exc:
                raise HTTPException(422, f"{index + 1}쪽의 배치를 확인해 주세요.") from exc
        else:
            content = record["content"]
        if content.get("svgReceipt", {}).get("source_digest") != sha256(record["svg"].encode()).hexdigest():
            raise HTTPException(409, "저장된 페이지 원본이 일치하지 않습니다.")
        if registered is not None:
            content = registered_content(registered, record, page, index)
            if published:
                slide = await session.scalar(select(SlideModel).where(
                    SlideModel.presentation == doc.id, SlideModel.owner_id == scope[0],
                    SlideModel.index == index))
                if (slide is None or slide.source_format != "svg" or slide.svg_content != record["svg"]
                        or slide.content != content):
                    raise HTTPException(409, "게시된 템플릿 페이지가 변경됐습니다.")
                continue
        elif "studio_frame" in content["svgReceipt"]:
            raise HTTPException(409, "등록 템플릿 정보가 없습니다. 새 시안을 생성해 주세요.")
        session.add(SlideModel(presentation=doc.id, owner_id=scope[0], layout_group="svg",
            layout="svg:content", index=index, source_format="svg",
            svg_content=record["svg"], content=content))
        # Bound the identity map and pending INSERT bytes regardless of deck length.
        await session.flush()
    if published:
        return
    if registered is not None:
        deck.theme = {**deck.theme, "svg": {**deck.theme["svg"], "styleSnapshot": registered.snapshot}}
    deck.lifecycle_status = "published"
    await session.flush()
