"""Measure a single page before publishing its immutable, server-produced SVG."""
from hashlib import sha256

from fastapi import HTTPException
from sqlalchemy import select

from models.sql.presentation import PresentationModel
from models.sql.slide import SlideModel
from services.document_canvas import parse_canvas_metadata
from services.generation_core.drivers.svg.native_publish import canvas_point_per_px
from services.generation_core.drivers.svg.publish import svg_slide_content
from services.svg_page_publication import set_svg_page
from services.svg_renderer import render_svg_with_metrics

from .assets import unpack_record
from .documents import StudioPage, get_page


async def measured_content(record, canvas_json):
    svg = record["svg"]
    canvas = parse_canvas_metadata(canvas_json) if canvas_json else None
    bound = record.get("bound", {"svg_content": svg})
    if bound["svg_content"] != svg:
        raise ValueError("studio_content_changed")
    binding = record.get("registered_binding")
    options = {"physical_canvas": canvas} if canvas else {}
    if binding is not None:
        from services.source_content.security import secure_xml
        from .registered_publication import measured_frame

        options["inline_template"] = (binding.frame, binding.dynamic_values)
        options["font_manifest"] = binding.frame.font_manifest
    measured = await render_svg_with_metrics(
        svg, width=canvas.width_px if canvas else 1280, height=canvas.height_px if canvas else 720,
        **options)
    if not measured.quality.get("passed"):
        raise ValueError("studio_layout_rejected")
    if binding is not None:
        root = secure_xml(svg.encode(), part_name="studio.svg")
        bound = {**bound, "studio_frame": measured_frame(root, binding.frame, measured.quality)}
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
    # Never pack the hydrated frame and its font bytes into the Studio record.
    record.pop("registered_binding", None)
    return fields["content"]


async def publish_for_export(session, doc, scope):
    """Materialize the existing canonical slide format only for the first export."""
    deck = await session.scalar(select(PresentationModel).where(
        PresentationModel.id == doc.id, PresentationModel.owner_id == scope[0]).with_for_update())
    if deck is None or deck.revision != 0 or deck.lifecycle_status not in {"staging", "published"}:
        raise HTTPException(409, "저장된 버전이 변경됐습니다. 최신 시안을 다시 확인하세요.")
    if deck.lifecycle_status == "published":
        return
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
        session.add(SlideModel(presentation=doc.id, owner_id=scope[0], layout_group="svg",
            layout="svg:content", index=index, source_format="svg",
            svg_content=record["svg"], content=content))
        # Bound the identity map and pending INSERT bytes regardless of deck length.
        await session.flush()
    deck.lifecycle_status = "published"
    await session.flush()
