"""Local pilot for trusted PPTX sources. No server, Office automation or model calls."""
from __future__ import annotations

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from services.document_canvas import document_canvas_from_source_slide_size
from services.generation_core.drivers.svg.export_native_wire import PageNativeObjects
from services.generation_core.drivers.svg.native_publish import canvas_point_per_px, page_native_objects
from services.generation_core.native_objects import NativeObjects
from workers.public_svg_pptx_convert import convert_pptx

from .composition import LayoutError, compose
from .art_direction import finish_plan, page_role
from .composite_objects import Palette
from .composite_render import render_composition
from .source_reader import read_pages


def source_canvas(inputs):
    first = inputs[0]
    return document_canvas_from_source_slide_size(
        width_emu=first["width_emu"], height_emu=first["height_emu"]
    )


def prepare_composite(raw, canvas, *, palette=Palette(), brand="", design=None,
                      frames=None, index=0, total=1, on_body_text=None):
    """One layout, SVG and native admission path for both Studio and the local CLI."""
    page = compose(raw)
    design = design or {}
    projection = finish_plan(design, raw.get("role") or page_role(raw, page),
                             design.get("variant", "editorial"))
    if frames is not None:
        from .registered_frame import bind_frame, compose_registered_svg
        binding = bind_frame(frames, canvas, raw, page, brand=brand, index=index, total=total)
        page = binding.body_page(page)
        projection["registered_binding"] = binding
        projection["inherited_text"] = raw.get("inherited_text", ())
    slide = render_composition(page, brand=brand, palette=palette, design=projection,
                               backdrops=raw.get("backdrops", ()), on_body_text=on_body_text)
    if frames is not None:
        from services.generation_core.drivers.svg.native_declarations import bind_native_declarations

        if "premium_layer" in design:
            from .premium_request import apply_layer
            slide["svg_content"] = apply_layer(slide["svg_content"], binding, palette, design["premium_layer"],
                                               page=page, edits=raw.get("premium_text_edits"))
        slide["svg_content"] = compose_registered_svg(binding, slide["svg_content"])
        bind_native_declarations(slide, slide["svg_content"], slide.pop("native_declarations"))
    wire, summary = page_native_objects(slide, pt_per_px=canvas_point_per_px(canvas))
    count = slide["expected_objects"]
    if ((summary or {}).get("accepted", 0) != count or (summary or {}).get("dropped")
            or bool(wire) != bool(count)):
        reasons = [d["reason"] for d in (summary or {}).get("dropped", [])]
        raise LayoutError(f"Page {page.number}: native object mismatch {reasons}")
    if frames is not None:
        slide["registered_binding"] = binding
    return page, slide, wire


def export_composite(source: Path, pages: list[int], destination: Path, *,
                     brand: str = "", palette: Palette = Palette()) -> list[dict]:
    """Publish SVG previews and the matching editable deck into a new directory."""
    if not pages:
        raise ValueError("Select at least one page")
    if destination.exists():
        raise FileExistsError(destination)
    inputs = read_pages(source, pages)
    canvas = source_canvas(inputs)
    destination.parent.mkdir(parents=True, exist_ok=True)
    paths, objects, evidence = [], [], []
    with TemporaryDirectory(dir=destination.parent) as scratch:
        stage = Path(scratch) / "review"
        stage.mkdir()
        for position, raw in enumerate(inputs, 1):
            page, slide, wire = prepare_composite(raw, canvas, palette=palette, brand=brand)
            count = slide["expected_objects"]
            objects.append(PageNativeObjects(sidecar=NativeObjects.from_wire(wire) if wire else None))
            svg = stage / f"slide-{position:02d}.svg"
            svg.write_text(slide["svg_content"], encoding="utf-8")
            paths.append(svg)
            evidence.append({"source_page": page.number, "min_font_px": slide["minimum_px"],
                             "tables": [(len(g.rows), len(g.rows[0])) for g in page.grids],
                             "charts": count - len(page.grids)})
        # The existing converter performs native-object readback before returning.
        readback = convert_pptx(paths, stage / "composite.pptx", [""] * len(inputs), canvas,
                                native_objects=objects)
        receipt = readback["nativeObjects"]
        expected = sum(len(row["tables"]) + row["charts"] for row in evidence)
        if receipt["offered"] != expected or receipt["native"] != expected or receipt["fellBack"]:
            reasons = [item["reason"] for item in receipt["reasons"]]
            raise LayoutError(f"Native conversion incomplete: {reasons}")
        stage.rename(destination)
    return evidence


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--pages", type=int, nargs="+", required=True)
    parser.add_argument("--brand", default="")
    args = parser.parse_args()
    for entry in export_composite(args.source, args.pages, args.destination, brand=args.brand):
        print(entry)
