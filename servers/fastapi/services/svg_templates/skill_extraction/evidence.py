"""Project local template registration results into design-only evidence."""
from __future__ import annotations

from collections import Counter, defaultdict
from math import isfinite
import re
from uuid import UUID

from models.svg_template_frame import FrameRect, SvgTemplateBodyEvidence, SvgTemplateFrame, SvgTemplatePackage
from services.svg_templates.frame_fonts import artifact_digest
from services.svg_templates.frame_review import (
    frame_region_review_digest,
    review_image_pair_digest,
    validate_pdf_review_provenance,
)
from services.svg_trusted_fonts import bundled_svg_font_family, declared_weights
from utils.hashing import canonical_json_digest, is_sha256_hex

_INVALID = "svg_template_design_evidence_invalid"
_FRAME_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
_COLOR = re.compile(r"#[0-9A-Fa-f]{6}")
_TEXT_ROLE = re.compile(r"title|subtitle|body(?:-level-[1-8])?")
_BODY_KINDS = frozenset({"sp", "pic", "graphicFrame", "grpSp", "cxnSp", "contentPart", "AlternateContent"})


def _require(condition: bool) -> None:
    if not condition:
        raise ValueError(_INVALID)


def _unsigned(record: dict) -> dict:
    return {key: value for key, value in record.items() if key != "digest"}


def _digest(value: object) -> bool:
    return isinstance(value, str) and value.startswith("sha256:") and is_sha256_hex(value[7:])


def _positive(value: object) -> bool:
    return type(value) in (int, float) and isfinite(value) and value > 0


def _rect(rect: FrameRect) -> dict:
    values = rect.model_dump()
    _require(all(isfinite(value) for value in values.values()))
    return values


def _design_signals(profile: dict, package: SvgTemplatePackage) -> dict:
    _require(profile["version"] == "svg-uploaded-design-reference/v1"
             and profile["digest"] == canonical_json_digest(_unsigned(profile))
             and profile["provenance"]["source_digest"] == package.source_digest
             and profile["provenance"]["source_format"] == "pptx"
             and profile["canvas"] == {"width": package.source_canvas.width_px,
                                       "height": package.source_canvas.height_px})
    tokens = profile["tokens"]
    palette = tokens["palette"]
    colors = {role: tokens[role] for role in ("background", "foreground", "accent")}
    _require(isinstance(palette, list) and all(_COLOR.fullmatch(color) for color in [*palette, *colors.values()]))

    fonts = {}
    for role in ("heading", "body"):
        font = profile["fonts"][role]
        family, weight = font["family"], font["weight"]
        _require(family == bundled_svg_font_family(family) and type(weight) is int
                 and weight in (declared_weights(family) or (400, 700, 800)))
        projected = {"family": family, "weight": weight}
        if "relative_to_body" in font:
            relative = font["relative_to_body"]
            _require(_positive(relative))
            projected["relative_to_body"] = relative
        fonts[role] = projected

    hierarchy = []
    for item in profile["identity"]["text_hierarchy"]:
        role, size, count = item["role"], item["size_pt"], item["count"]
        _require(bool(_TEXT_ROLE.fullmatch(role)) and _positive(size) and type(count) is int and count > 0)
        hierarchy.append({"role": role, "size_pt": size, "count": count})
    return {"colors": colors, "palette": list(palette), "fonts": fonts, "text_hierarchy": hierarchy}


def _frame_structure(frame: SvgTemplateFrame) -> dict:
    elements = []
    for element in frame.elements:
        record = {"kind": element.kind, "layer": element.layer, "bounds": _rect(element.bounds)}
        if element.dynamic_key is not None:
            record["field"] = element.dynamic_key
        if element.header_typography is not None:
            record["header_typography"] = element.header_typography.model_dump(mode="json")
        elements.append(record)
    return {"frame_id": frame.frame_id, "role": frame.role, "body_region": _rect(frame.body_region),
            "forbidden_regions": [_rect(rect) for rect in frame.forbidden_regions], "elements": elements}


def _body_structure(entries: list[SvgTemplateBodyEvidence]) -> dict:
    # Bounds may be absent for individual shapes in registration. Keep them
    # separate so a missing bound cannot shift the kind attributed to a box.
    shapes, bounds = {}, {}
    source_parts = {(entry.source_part, entry.source_digest) for entry in entries}
    _require(len(source_parts) == 1 and _digest(entries[0].source_digest))
    for entry in entries:
        _require(len(entry.body_shape_ids) == len(entry.body_kinds))
        for shape_id, kind in zip(entry.body_shape_ids, entry.body_kinds, strict=True):
            _require(kind in _BODY_KINDS and shapes.setdefault(shape_id, kind) == kind)
        for rect in entry.body_bounds:
            value = _rect(rect)
            bounds[tuple(value.values())] = value
    return {"kind_counts": dict(sorted(Counter(shapes.values()).items())),
            "bounds": [bounds[key] for key in sorted(bounds)]}


def _image_ref(entry: dict, role: str, hashes_by_artifact: dict[str, str]) -> dict:
    ref, digest = entry[f"{role}_image_ref"], entry[f"{role}_image_digest"]
    artifact_id, sha256 = ref["artifact_id"], ref["sha256"]
    _require(str(UUID(artifact_id)) == artifact_id and is_sha256_hex(sha256) and digest == "sha256:" + sha256
             and hashes_by_artifact.setdefault(artifact_id, sha256) == sha256)
    return {"artifact_id": artifact_id, "sha256": sha256}


def _build(package: dict, review: dict, profile: dict) -> dict:
    _require(all(type(item["source_page"]) is int for key in ("frames", "body_evidence") for item in package[key]))
    package_model = SvgTemplatePackage.model_validate(package)
    source_digest = package_model.source_digest
    v3 = package_model.schema_version == "svg-template-package/v3"
    _require(bool(package_model.frames) and _digest(source_digest)
             and artifact_digest(package_model) == package_model.digest
             and review["source_digest"] == source_digest and review["package_digest"] == package_model.digest
             and review["schema_version"] == ("svg-template-review/v3" if v3 else "svg-template-review/v1")
             and review["digest"] == artifact_digest(_unsigned(review)))
    renderer = review["renderer"]
    _require(renderer["kind"] in ({"powerpoint-pdf"} if v3 else {"powerpoint", "libreoffice"})
             and isinstance(renderer["version"], str) and bool(renderer["version"])
             and _digest(renderer["environment_digest"])
             and renderer["font_manifest_digest"] == package_model.font_manifest.digest)

    reviews = {entry["frame_id"]: entry for entry in review["frames"]}
    frames = {frame.frame_id: frame for frame in package_model.frames}
    _require(len(reviews) == len(review["frames"]) and len(frames) == len(package_model.frames)
             and reviews.keys() == frames.keys())

    body_by_page = defaultdict(list)
    for entry in package_model.body_evidence:
        body_by_page[entry.source_page].append(entry)
    _require(body_by_page.keys() == {frame.source_page for frame in frames.values()})

    records_by_page = defaultdict(list)
    hashes_by_artifact = {}
    for frame_id, frame in sorted(frames.items()):
        entry = reviews[frame_id]
        _require(bool(_FRAME_ID.fullmatch(frame_id)) and frame.source_digest == source_digest
                 and frame.source_canvas == package_model.source_canvas and frame.digest == artifact_digest(frame)
                 and entry.get("status") != "blocked" and entry["frame_digest"] == frame.digest
                 and entry["font_manifest_digest"] == frame.font_manifest.digest
                 and _digest(entry["source_environment_digest"]))
        if "source_page" in entry:
            _require(type(entry["source_page"]) is int and entry["source_page"] == frame.source_page)
        if v3:
            validate_pdf_review_provenance(review, entry, frame)
        source_ref = _image_ref(entry, "source", hashes_by_artifact)
        _image_ref(entry, "frame", hashes_by_artifact)
        _require(entry["region_review_digest"] == frame_region_review_digest(frame,
                     source_image_digest=entry["source_image_digest"], frame_image_digest=entry["frame_image_digest"])
                 and entry["review"]["reviewed_image_pair_digest"] == review_image_pair_digest(review, entry))
        records_by_page[frame.source_page].append((frame, source_ref))

    design = _design_signals(profile, package_model)
    canvas = {"width": package_model.source_canvas.width_px, "height": package_model.source_canvas.height_px}
    pages = []
    for page, records in sorted(records_by_page.items()):
        representative, image_ref = records[0]
        _require(all(ref["sha256"] == image_ref["sha256"] for _, ref in records))
        pages.append({"source_page": page, "frame_id": representative.frame_id, "image_ref": image_ref,
                      "structure": {"canvas": canvas, "frames": [_frame_structure(frame) for frame, _ in records],
                                    "body": _body_structure(body_by_page[page]), "design": design}})
    return {"source_digest": source_digest, "pages": pages}


def build_design_evidence(*, package: dict, review_evidence: dict, style_projection: dict) -> dict:
    """Project the three framed registration fields without opening artifacts.

    Page order follows the source deck. A page with matching renders chooses
    the first frame by ID and keeps every frame's geometry in its structure.
    Consumers resolve image references against the local artifact store.
    """
    try:
        return _build(package, review_evidence, style_projection)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError, OverflowError):
        raise ValueError(_INVALID) from None
