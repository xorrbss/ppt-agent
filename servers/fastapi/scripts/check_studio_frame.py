"""Read-only structural comparison of explicitly mapped PPTX header regions."""

import argparse
from collections import Counter
from dataclasses import dataclass, field
import json
import re

from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE as Shape


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError("invalid arguments")


@dataclass
class Frame:
    plates: Counter = field(default_factory=Counter)
    fonts: Counter = field(default_factory=Counter)
    unknown: set[str] = field(default_factory=set)


def font_signature(element):
    """Keep script identity and box multiplicity, ignoring wording and run splits."""
    signatures = set()
    if element.xpath(".//a:fld"):
        return None
    for run in element.xpath(".//a:r"):
        if not any((t.text or "").strip() for t in run.xpath("./a:t")):
            continue
        families = []
        for script in ("latin", "ea"):
            nodes = run.xpath(f"./a:rPr/a:{script}")
            if not nodes:
                families.append("")
                continue
            name = nodes[0].get("typeface", "").strip().casefold()
            if len(nodes) != 1 or not name or name.startswith("+"):
                return None
            families.append(name)
        if not any(families):
            return None
        signatures.add(tuple(families))
    return next(iter(signatures)) if len(signatures) == 1 else None


def extract(deck, page, bottom):
    frame = Frame()
    width, height = deck.slide_width, deck.slide_height
    # Presentation.slides follows p:sldIdLst and resolves its relationship IDs.
    for shape in deck.slides[page - 1].shapes:
        if shape.shape_type == Shape.LINE:
            continue
        if shape.top is None:
            frame.unknown.add("position")
            continue
        if shape.top >= height * bottom or shape.top + shape.height <= 0:
            continue
        if shape.shape_type not in (Shape.TEXT_BOX, Shape.AUTO_SHAPE, Shape.FREEFORM):
            frame.unknown.add("unsupported_object")
            continue
        element = shape.element
        if element.xpath("./p:nvSpPr/p:cNvPr[@hidden='1' or @hidden='true']"):
            continue
        if shape.text.strip():
            signature = font_signature(element)
            if signature:
                frame.fonts[signature] += 1
            else:
                frame.unknown.add("font")
        if shape.shape_type == Shape.TEXT_BOX:
            continue
        if element.xpath("./p:spPr/a:noFill"):
            continue
        colors = element.xpath("./p:spPr/a:solidFill/a:srgbClr")
        if len(colors) != 1 or len(colors[0]) or not re.fullmatch(
            "[0-9a-fA-F]{6}", colors[0].get("val", "")
        ):
            frame.unknown.add("fill")
            continue
        if shape.text.strip():
            frame.unknown.add("mixed_text_and_fill")
            continue
        kind = element.xpath("./p:spPr/a:prstGeom/@prst")
        if element.xpath("./p:spPr/a:custGeom"):
            kind.append("custom")
        if len(kind) != 1 or shape.width <= 0 or shape.height <= 0:
            frame.unknown.add("geometry")
            continue
        box = tuple(round(n / d, 5) for n, d in (
            (shape.left, width), (shape.top, height),
            (shape.width, width), (shape.height, height),
        ))
        geometry = (kind[0], box, shape.rotation)
        frame.plates[geometry, colors[0].get("val").upper()] += 1
    return frame


def compare(reference, candidate, pair, bottom):
    left, right = pair
    report = {"pair": f"{left}:{right}", "status": "unverified"}
    if left > len(reference.slides) or right > len(candidate.slides):
        return dict(report, reasons=["page_out_of_range"])
    a, b = extract(reference, left, bottom), extract(candidate, right, bottom)
    report["plates"] = [a.plates.total(), b.plates.total()]
    report["font_boxes"] = [a.fonts.total(), b.fonts.total()]
    unknown = {f"reference_{key}" for key in a.unknown}
    unknown.update(f"candidate_{key}" for key in b.unknown)
    if not a.plates:
        unknown.add("no_reference_plates")
    if not a.fonts:
        unknown.add("no_reference_fonts")

    def geometry(frame):
        return Counter(g for g, _ in frame.plates.elements())

    def colors(frame):
        return Counter(c for _, c in frame.plates.elements())

    ga, gb = geometry(a), geometry(b)
    if any(n > 1 for counts in (ga, gb) for n in counts.values()):
        unknown.add("ambiguous_geometry")
    differences = []
    if ga != gb:
        differences.append("geometry")
    if colors(a) != colors(b) or (ga == gb and a.plates != b.plates):
        differences.append("fill")
    if a.fonts != b.fonts:
        differences.append("font")
    if not unknown:
        report["status"] = "mismatch" if differences else "match"
    return dict(report, reasons=sorted(unknown) + differences)


def mapping(value):
    if not re.fullmatch(r"[1-9][0-9]*:[1-9][0-9]*", value):
        raise ValueError
    return tuple(map(int, value.split(":")))


def main():
    parser = Parser(description=__doc__)
    parser.add_argument("reference")
    parser.add_argument("candidate")
    parser.add_argument("--pair", action="append", type=mapping, required=True,
                        metavar="REF:CAND")
    parser.add_argument("--control", type=mapping, metavar="REF:REF",
                        help="compare two reference pages as a positive control")
    parser.add_argument("--header-bottom", type=float, default=0.19)
    result = {"scope": "pptx_header_structure", "visual_verified": False}
    try:
        args = parser.parse_args()
        if not 0 < args.header_bottom <= 1 or len({b for _, b in args.pair}) != len(args.pair):
            raise ValueError
    except ValueError:
        result.update(status="unverified", reasons=["invalid_arguments"])
    else:
        try:
            ref, cand = Presentation(args.reference), Presentation(args.candidate)
            results = [compare(ref, cand, pair, args.header_bottom) for pair in args.pair]
            result["pairs"] = results
            statuses = {r["status"] for r in results}
            if args.control:
                control = compare(ref, ref, args.control, args.header_bottom)
                result["control"] = control
                statuses.add(control["status"])
            result["status"] = next(s for s in ("unverified", "mismatch", "match") if s in statuses)
        except Exception:
            # Never echo a path, XML fragment, or exception containing deck text.
            result.update(status="unverified", reasons=["unreadable_presentation"])
    print(json.dumps(result, separators=(",", ":")))
    return {"match": 0, "mismatch": 1, "unverified": 2}[result["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
