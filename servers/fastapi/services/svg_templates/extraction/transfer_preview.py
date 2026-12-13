"""Owner-local SVG preview of a new proposal, outside the registration workflow.

Run from the backend with
python -m services.svg_templates.extraction.transfer_preview SOURCE.pptx ROLES.json PROPOSAL.json OUTPUT.zip
and one --image KEY=FILE per referenced PNG or JPEG. Each output SVG carries its
own font subset. No model, network call, database or file in app_data is needed.
"""
from __future__ import annotations

import argparse
from base64 import b64encode
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

from .assets import MAX_IMAGE_BYTES
from .comparison import _load_plans
from .preview_fonts import preview_fonts
from .transfer import compile_transfer, render_transfer


def _with_fonts(svg):
    pack = preview_fonts([svg])
    if pack["unresolved"] or any(face["missingGlyphs"] for face in pack["faces"]):
        raise ValueError("svg_transfer_font_incomplete")
    css = "".join(
        "@font-face{font-family:'%s';font-weight:%d;src:url(data:font/woff;base64,%s) format('woff')}"
        % (face["family"], face["weight"], face["data"]) for face in pack["faces"]
    )
    start, sep, body = svg.partition(">")
    if not sep or not start.startswith("<svg "):
        raise ValueError("svg_transfer_preview_root")
    return f"{start}><style>{css}</style>{body}"


def preview_archive(compiled, document, *, images=None):
    """Generate a complete local preview in memory before creating any output file."""
    rows = render_transfer(compiled, document, images=images)
    if any(row["proof"]["warnings"] for row in rows):
        raise ValueError("svg_transfer_review_required")
    stream = BytesIO()
    with ZipFile(stream, "w", compression=ZIP_DEFLATED) as archive:
        for row in rows:
            archive.writestr(f"slide-{row['n']:03d}.svg", _with_fonts(row["svg"]))
    return stream.getvalue()


def main():
    from ..frame import extract_template_package

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("rules", type=Path)
    parser.add_argument("proposal", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--image", action="append", default=[])
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Choose a new archive path.")
    images = {}
    for entry in args.image:
        key, sep, filename = entry.partition("=")
        path = Path(filename)
        if not key or not sep or key in images or not path.is_file() or path.stat().st_size > MAX_IMAGE_BYTES:
            parser.error("Expected unique KEY=FILE entries for local image assets.")
        content = path.read_bytes()
        mime = "png" if content.startswith(b"\x89PNG\r\n\x1a\n") else "jpeg"
        images[key] = "data:image/" + mime + ";base64," + b64encode(content).decode("ascii")
    pages = []
    extract_template_package(args.source, analyze_all_pages=True, extraction_pages=pages)
    compiled = compile_transfer(pages, _load_plans(args.rules))
    data = preview_archive(compiled, _load_plans(args.proposal), images=images)
    with args.output.open("xb") as output:
        output.write(data)


if __name__ == "__main__":
    main()
