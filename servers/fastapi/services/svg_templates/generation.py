"""Owner-admitted template selection and page-local, immutable body contracts."""
from __future__ import annotations

from copy import deepcopy
import json
import math
import re
import xml.etree.ElementTree as ET

from fastapi import HTTPException

from models.svg_template_frame import SvgTemplateFrame, SvgTemplateFrameAdaptation
from models.svg_template_codec import unpack_adaptation_fonts
from services.svg_templates.glyph_fallback import effective_template_font_manifest
from services.svg_templates.generation_guidance import (
    CONTENT_COMPOSITION_GUIDANCE, FREE_BODY_COMPOSITION_GUIDANCE, content_expression_facts,
)
from services.svg_templates.frame_selection import (
    AUTHORING_MARGIN_PX, FRAME_SELECTION_REVISION, capacity_score, is_contents_heading, line_widths,
)
from services.svg_templates.extraction.design_patterns import (
    REVISION as COMPARISON_GUIDANCE, STRUCTURE_REVISION, LAYOUT_REVISION,
    SEMANTIC_REVISION, COMPONENT_REVISIONS, INTEGRATED_REVISIONS, ADAPTIVE_REVISION, author_plan,
)
from services.svg_templates.selection_material import (
    SELECTION_SCHEMA_V1, SELECTION_SCHEMAS, compact_selection, template_adaptations, template_package,
)
from utils.hashing import canonical_json_digest

SELECTION_SCHEMA = SELECTION_SCHEMA_V1
_PREVIOUS_GUIDANCE = "svg-comparison-guidance/v1"
_DESIGN_REVISIONS = (COMPARISON_GUIDANCE, STRUCTURE_REVISION, LAYOUT_REVISION, SEMANTIC_REVISION, *COMPONENT_REVISIONS)


def template_selection(snapshot: dict | None) -> dict | None:
    selection = (snapshot or {}).get("svg_template")
    if selection is None:
        return None
    if (not isinstance(selection, dict) or selection.get("schema_version") not in SELECTION_SCHEMAS
            or selection.get("digest") != canonical_json_digest(
                {key: value for key, value in selection.items() if key != "digest"})):
        raise ValueError("svg_template_execution_snapshot_invalid")
    if selection.get("comparison_guidance") == ADAPTIVE_REVISION and (
            selection.get("mode") != "template-redesign" or not isinstance(selection.get("approved_design"), dict)
            or not selection["approved_design"]):
        raise ValueError("svg_template_design_pin_conflict")
    return selection


async def bind_approved_design(session, selection: dict, *, frozen: dict | None = None) -> None:
    """Attach verified, copy-free design material before sealing a new selection.

    Older jobs have no design pin. Looking up a newly available analysis for
    those jobs would change the author prompt in the middle of a replay.
    """
    if selection["mode"] != "template-redesign" or (
            frozen is not None and "approved_design" not in frozen):
        return
    from services.svg_templates.extraction.admission import admit_design

    # Rebuild the original projection from verified material before comparing the pin.
    pinned = frozen.get("approved_design") if frozen is not None else None
    if frozen is not None and not isinstance(pinned, dict):
        raise HTTPException(409, "svg_template_design_pin_conflict")
    revision = ADAPTIVE_REVISION if frozen is None else frozen.get("comparison_guidance")
    design = await admit_design(session, selection, allow_archived=frozen is not None,
                                local_style=pinned is None or "case_style_revision" in pinned,
                                layout_profile=pinned is None or "layout_profile_revision" in pinned,
                                include_accent=revision in INTEGRATED_REVISIONS,
                                **({"adaptive": True} if revision == ADAPTIVE_REVISION else {}))
    if frozen is not None and (design is None or design != frozen["approved_design"]):
        raise HTTPException(409, "svg_template_design_pin_conflict")
    if design is not None:
        selection["approved_design"] = design
        if frozen is None or "comparison_guidance" in frozen:
            if revision not in (_PREVIOUS_GUIDANCE, *_DESIGN_REVISIONS):
                raise HTTPException(409, "svg_template_design_pin_conflict")
            selection["comparison_guidance"] = revision


async def prepare_template_request(request, session) -> None:
    pin = getattr(request, "svg_template_pin", None)
    if pin is None:
        return
    from services.authored_canvas import request_canvas_metadata
    from services.svg_templates.catalog import normalized_canvas, resolve_template_selection
    from models.document_canvas import DocumentCanvasMetadata

    pin = pin.model_dump(mode="json", by_alias=True) if hasattr(pin, "model_dump") else pin
    canvas = DocumentCanvasMetadata.model_validate(normalized_canvas(request_canvas_metadata(request)))
    frozen = template_selection(getattr(request, "_svg_style_snapshot", None))
    if frozen is None:
        from services.svg_templates.availability import require_new_template_admission
        require_new_template_admission()
    mode = request.svg_template_mode
    if mode == "template-redesign" and getattr(request, "common_header_mode", None) is None:
        request.common_header_mode = "free"
    selection = await resolve_template_selection(
        session, pin=pin, mode=mode, canvas=canvas,
        source_mode=getattr(request, "source_mode", None),
        has_company_master=bool(getattr(request, "master_pin", None)),
        has_common_title_design=(getattr(request, "common_header_mode", None) == "uniform"
                                 or getattr(request, "common_header_design", None) is not None),
        frame_map=getattr(request, "svg_template_frame_map", None),
        allow_archived=frozen is not None,
    )
    frame_map = dict(getattr(request, "svg_template_frame_map", None) or {})
    count = len(request.slides_markdown) if getattr(request, "slides_markdown", None) else getattr(request, "n_slides", None)
    if any(not isinstance(key, str) or not re.fullmatch(r"[1-9][0-9]*", key)
           or (count is not None and int(key) > count) for key in frame_map):
        raise HTTPException(422, "svg_template_frame_map_invalid")
    if mode == "template-redesign" and frozen is None:
        # Admission only: a deck admitted before the lock keeps replaying.
        from services.svg_templates.catalog import require_source_canvas
        require_source_canvas(selection["package"], canvas.model_dump(mode="json", by_alias=True))
    selection.update(schema_version=SELECTION_SCHEMA, frame_map=frame_map,
                     canvas=canvas.model_dump(mode="json", by_alias=True))
    # Freeze the page-context contract for new admissions; existing snapshots
    # retain their historical context bytes and selection digest.
    if frozen is None:
        selection["page_context_revision"] = 3
        if mode == "template-redesign":
            selection["frame_selection_revision"] = FRAME_SELECTION_REVISION
    elif "page_context_revision" in frozen:
        selection["page_context_revision"] = frozen["page_context_revision"]
        if "frame_selection_revision" in frozen:
            selection["frame_selection_revision"] = frozen["frame_selection_revision"]
    if mode == "template-redesign":
        frames = selection["package"].get("frames", [])
        if not frames or any(frame["frame_id"] not in selection["adaptations"] for frame in frames):
            raise HTTPException(409, "svg_template_canvas_preparation_required")
        for frame in frames:
            adapted = SvgTemplateFrameAdaptation.model_validate(unpack_adaptation_fonts(
                selection["adaptations"][frame["frame_id"]], selection["package"]))
            if (adapted.source_frame_digest != frame["digest"]
                    or adapted.target_canvas != canvas):
                raise HTTPException(409, "svg_template_adaptation_conflict")
    await bind_approved_design(session, selection, frozen=frozen)
    selection["digest"] = canonical_json_digest(selection)
    # New admissions store the material by reference (v2); a job frozen with
    # an inline v1 selection keeps replaying against the same v1 form.
    if frozen is None or frozen.get("schema_version") != SELECTION_SCHEMA_V1:
        selection = compact_selection(selection)
    if frozen is not None and frozen != selection:
        raise HTTPException(409, "svg_template_execution_snapshot_conflict")
    request._svg_template_selection = deepcopy(frozen or selection)
    if mode == "template-redesign":
        from services.svg_templates.body_renders import ensure_body_renders, snapshot_body_renders
        from utils.get_env_concurrency import get_svg_template_body_renders_env
        frozen_snapshot = getattr(request, "_svg_style_snapshot", None)
        if (snapshot_body_renders(frozen_snapshot) if frozen is not None
                else get_svg_template_body_renders_env()):
            await ensure_body_renders(session, request._svg_template_selection)


def apply_template_snapshot(snapshot: dict, request) -> None:
    if getattr(request, "svg_template_pin", None) is None:
        return
    selection = getattr(request, "_svg_template_selection", None)
    if not isinstance(selection, dict):
        raise ValueError("svg_template_admission_required")
    snapshot["svg_template"] = deepcopy(selection)
    snapshot["style_id"] = "svg-template:" + selection["template_pin"]["templateId"]
    snapshot["provenance"]["template_pin"] = deepcopy(selection["template_pin"])
    # Catalogue-specific recovery images are not evidence for a different user's template.
    snapshot.pop("validated_recovery_candidates", None)
    snapshot["mapped_guidance"] = ""
    snapshot["common_guidance"] = {}
    snapshot["overrides"] = {}
    if selection["mode"] == "template-redesign":
        # Frozen at admission: parallel authors, retries and later edits inherit
        # appearance without inheriting a source page's body arrangement.
        snapshot["template_body_style_revision"] = TEMPLATE_BODY_STYLE_REVISION
        snapshot["template_content_typography_revision"] = TEMPLATE_CONTENT_TYPOGRAPHY_REVISION
        snapshot["template_header_binding_revision"] = TEMPLATE_HEADER_BINDING_REVISION
        snapshot["template_governing_source_revision"] = TEMPLATE_GOVERNING_SOURCE_REVISION
        if selection.get("comparison_guidance") == ADAPTIVE_REVISION:
            from .extraction.composition_layout import EDITORIAL_REVISION
            snapshot["template_composition_revision"] = EDITORIAL_REVISION
        manifest = template_package(selection)["font_manifest"]
        families = list(dict.fromkeys(asset["family"] for asset in manifest["assets"]))
        if not families:
            raise ValueError("svg_template_fonts_missing")
        profile = selection["style_projection"]
        for role in ("heading", "body"):
            observed = (profile.get("fonts", {}).get(role) or {}).get("family")
            snapshot["tokens"][role + "_font"] = observed if observed in families else families[0]
        snapshot["tokens"]["mono_font"] = snapshot["tokens"]["body_font"]
        snapshot["composition_guidance"] = template_composition_guidance(
            free_body=True, approved_design="approved_design" in selection)
        from utils.get_env_concurrency import get_svg_template_body_renders_env
        if get_svg_template_body_renders_env():
            # Frozen: every page, retry and remake of this deck follows its admission.
            snapshot["template_body_renders"] = True
        from utils.get_env_concurrency import get_svg_template_content_sizing_env
        if get_svg_template_content_sizing_env():
            snapshot["template_content_sizing"] = True
            snapshot["template_content_sizing_revision"] = TEMPLATE_CONTENT_SIZING_REVISION
        from utils.get_env_concurrency import get_svg_template_pictures_env
        if get_svg_template_pictures_env():
            from services.svg_templates.picture_policy import TEMPLATE_PICTURES_REVISION
            snapshot["template_pictures"] = True
            snapshot["template_pictures_revision"] = TEMPLATE_PICTURES_REVISION
            # The pictures the offer draws are required on their page (``icon_use_policy``): left
            # optional, the author omitted every one. Frozen with the knob, like the rest.
            from services.generation_core.drivers.svg.icon_use_policy import (
                PICTURE_USE_KEY, PICTURE_USE_REVISION)
            snapshot[PICTURE_USE_KEY] = PICTURE_USE_REVISION
        if getattr(request, "_svg_source_binding", None) is not None:
            from services.source_content.outline import build_source_template_page_evidence

            snapshot["source_template_page_evidence"] = build_source_template_page_evidence(
                manifest=request._source_content_manifest, outline=request._source_document_outline)
    snapshot["digest"] = canonical_json_digest({key: value for key, value in snapshot.items() if key != "digest"}, allow_nan=True)


#: The frozen composition guidance of a template-redesign snapshot (a digest input: it changes
#: only for decks admitted after the change). ``SVG_TEMPLATE_VISUAL_GUIDANCE`` swaps the fourth
#: line: measured 2026-11-05 on template A, generated pages scored 2.3-2.5 of 5 on the judge's
#: visuals axis with no step shape (0 polygons per deck) and icons left out on 3-4 pages of 10,
#: while the author was told that icons and visual difference are not evidence of improvement.
PLAIN_COMPOSITION_LINE = ("Prefer clear simple compositions. Decorative cards, icons or visual difference are"
                          " not evidence of improvement.")
TEMPLATE_VOCABULARY_LINE = (
    "Use the template's body vocabulary wherever this page's content has that shape: a numbered"
    " sub-heading per section; small body type with many short items; a table for attributes the source compares;"
    " a source-stated sequence as separate gapped step shapes (chevrons, or boxes joined by lines with"
    " arrowheads) in source order; a hierarchy as stacked or tree boxes with connecting lines; each"
    " offered icon beside the label of its own item; a key figure as a compact tile next to its"
    " explanation, not a page-dominating number. Decoration without such content is not an improvement."
)


TEMPLATE_CONTENT_SIZING_REVISION = "svg-template-content-sizing/v1"
TEMPLATE_BODY_STYLE_REVISION = "svg-template-body-style/v1"
TEMPLATE_CONTENT_TYPOGRAPHY_REVISION = "svg-template-content-typography/v1"
TEMPLATE_HEADER_BINDING_REVISION = "svg-template-header-binding/v2"
TEMPLATE_GOVERNING_SOURCE_REVISION = "governing-lead/v2"


def snapshot_has_free_body_style(snapshot: dict) -> bool:
    return snapshot.get("template_body_style_revision") == TEMPLATE_BODY_STYLE_REVISION


def snapshot_has_content_typography(snapshot: dict) -> bool:
    """Only fresh admissions opt into content-sized typography; replay stays unchanged."""
    return (snapshot_has_free_body_style(snapshot)
            and snapshot.get("template_content_typography_revision") == TEMPLATE_CONTENT_TYPOGRAPHY_REVISION)


def snapshot_has_content_sizing(snapshot: dict) -> bool:
    """Read only the admitted policy; missing or unsupported policies stay off."""
    return (snapshot.get("template_content_sizing") is True
            and snapshot.get("template_content_sizing_revision") == TEMPLATE_CONTENT_SIZING_REVISION)


def snapshot_has_visual_guidance(snapshot: dict) -> bool:
    """Whether a frozen snapshot was admitted with ``SVG_TEMPLATE_VISUAL_GUIDANCE`` on. Every later
    reading (the composition grammar's density line on each page authoring, retry or remake) follows
    the frozen guidance, never the environment of the process that authors the page."""
    return TEMPLATE_VOCABULARY_LINE in (snapshot.get("composition_guidance") or ())


def template_composition_guidance(*, free_body: bool = False, approved_design: bool = False) -> list[str]:
    """The composition guidance lines frozen into a template-redesign snapshot."""
    from utils.get_env_concurrency import get_svg_template_visual_guidance_env

    if free_body and approved_design:
        return [
            "The server owns the approved frame. Compose only the permitted body.",
            "Use template_design_case as a relative guide to hierarchy, rhythm and spacing when it fits."
            " Reflow to fit actual text and images. Never copy donor text, slot IDs or absolute coordinates.",
            "The current page's required content, native tables, charts, and editable assets take priority."
            " Use only supported geometry. Avoid repeating a card grid for unrelated relationships.",
            "Use the request's facts, units, labels and relationships exclusively.",
        ]
    if free_body:
        return [
            "The server preserves template fonts, background, header, footer and logos.",
            "Author only the permitted body region. Inherit palette roles, typography, strokes, spacing and component appearance.",
            "Compose the body freely for this page's content. Choose its positions, sizes, counts and arrangement without reusing source body slots or object layouts.",
            "Use tables, charts, icons and other components when this page's information calls for them; preserve readable type and balanced whitespace.",
            "Reference images and examples describe appearance only. Use only this request's facts, labels, figures and relationships.",
            *FREE_BODY_COMPOSITION_GUIDANCE,
        ]
    return [
        "The server preserves original fonts, background, header, footer and logos.",
        "Author only the permitted body region. Reuse successful source hierarchy, comparison and image treatment when they fit this content.",
        "Adjust only what needs improvement; freely redesign the body when content or canvas makes the source composition unsuitable.",
        TEMPLATE_VOCABULARY_LINE if get_svg_template_visual_guidance_env() else PLAIN_COMPOSITION_LINE,
        "Examples contain no factual authority: use only this request's facts, labels, figures and relationships.",
    ]


_HEADER_KEYS = ("title", "chapter_number", "chapter_title")


def _text_of(svg: str) -> str:
    return "".join(re.findall(r">([^<>]+)<", svg or "")).strip()


def source_chapter_ordinal(frame) -> int | None:
    """The chapter a body frame was registered from, read from the frame's own data.

    The chapter tab (``chapter_number``) of a source chapter layout shows that
    chapter's number. Only a frame that fills that tab for a generated page can
    be chosen by chapter, which is what lets a saved page context carry the
    chapter every caller recomputes the frame from. ``None`` when the frame has
    no such tab or its text names no number.
    """
    from services.svg_templates.chapters import chapter_ordinal

    if "chapter_number" not in (frame.get("dynamic_fields") or ()):
        return None
    for element in frame.get("elements") or ():
        if element.get("dynamic_key") == "chapter_number":
            ordinal = chapter_ordinal(_text_of(element.get("svg", "")))
            if ordinal is not None:
                return ordinal
    return None


def automatic_frame_id(frames, index: int, chapter: dict | None = None, *, shared_body_frame_id=None,
                       role: str | None = None, content: str = "", body_size: float = 18,
                       legacy: bool = False) -> str:
    """Choose an unmapped frame. Unversioned snapshots retain the original ranking."""
    if not frames:
        raise ValueError("svg_template_frame_selection_invalid")
    if role is not None:
        role = template_page_role(role, index, index + 1)
    matches = [frame for frame in frames if frame["role"] == role] if role not in (None, "body") else []
    if index == 0 and role is None:
        cover = next((frame for frame in frames if frame["role"] == "cover"), None)
        if cover is not None:
            return cover["frame_id"]
        chapter = None
    if not matches and shared_body_frame_id is not None:
        if not any(frame["frame_id"] == shared_body_frame_id and frame["role"] == "body" for frame in frames):
            raise ValueError("svg_template_shared_body_frame_invalid")
        return shared_body_frame_id
    bodies = matches or [frame for frame in frames if frame["role"] == "body"]
    if not bodies:
        bodies = list(frames) if legacy else [f for f in frames if f["role"] in {"section", "contents"}]
    if not bodies:
        raise ValueError("svg_template_frame_selection_invalid")

    if len(bodies) == 1:
        return bodies[0]["frame_id"]
    lines = () if legacy else line_widths(content)

    def level(frame) -> tuple:
        fields = set(frame.get("dynamic_fields") or ())
        headers = sum(key in fields for key in _HEADER_KEYS)
        if lines:
            optional = {e.get("dynamic_key") for e in frame.get("elements", ())
                        if (e.get("header_field") or {}).get("hide_when_missing")}
            required = {e.get("dynamic_key") for e in frame.get("elements", ())
                        if not (e.get("header_field") or {}).get("hide_when_missing")}
            return headers, len(fields - (optional - required))
        return headers, len(fields)

    def fit(frame) -> tuple:
        region = frame.get("body_region") or {}
        if lines:
            return level(frame) + capacity_score(frame, lines, body_size) + (len(frame.get("dynamic_fields") or ()),)
        return level(frame) + (float(region.get("width", 0)) * float(region.get("height", 0)),)

    best = max(bodies, key=fit)
    if isinstance(chapter, dict):
        from services.svg_templates.chapters import chapter_ordinal

        wanted = chapter_ordinal(chapter.get("number"))
        if wanted is not None:
            same = [frame for frame in bodies
                    if level(frame) == level(best) and source_chapter_ordinal(frame) == wanted]
            if same:
                best = max(same, key=fit)
    return best["frame_id"]


def template_page_role(role: str | None, index: int, count: int, content: str = "") -> str:
    """Canonical page roles without treating source template facts as an outline."""
    aliases = {"agenda": "contents", "closing": "ending", "content": "body",
               "data": "body", "timeline": "body", "architecture": "body",
               "summary": "body", "appendix": "body"}
    if role in aliases and role != "content":
        return aliases[role]
    if role is not None and role not in aliases:
        if role not in {"cover", "contents", "section", "body", "ending"}:
            raise ValueError("svg_template_page_role_invalid")
        return role
    from utils.outline_utils import explicit_outline_title
    title = (explicit_outline_title(content) or "").strip().casefold()
    if is_contents_heading(title):
        return "contents"
    if index == count - 1 and title in {"감사합니다", "감사합니다.", "thank you", "thank you!", "thanks", "q&a"}:
        return "ending"
    return aliases.get(role, "cover" if index == 0 else "body")


def unmapped_frame_id(selection: dict, index: int, role: str | None, chapter: dict | None,
                      content: str) -> str:
    """Use the selection's frozen policy, including for pages added since a header change."""
    package = template_package(selection)
    frames = package["frames"]
    revision = selection.get("frame_selection_revision")
    if revision not in (None, FRAME_SELECTION_REVISION):
        raise ValueError("svg_template_execution_snapshot_invalid")
    size = 18.0
    if revision:
        adaptations = template_adaptations(selection)
        if any(f["frame_id"] not in adaptations for f in frames):
            raise ValueError("svg_template_canvas_preparation_required")
        frames = [adaptations[f["frame_id"]]["frame"] for f in frames]
        composition = package.get("body_composition")
        if composition:
            size = composition["grammar"]["text_sizes"][1] or size
    return automatic_frame_id(frames, index, chapter, shared_body_frame_id=package.get("shared_body_frame_id"),
                              content=content, body_size=size, legacy=revision is None, role=role)


def page_frame(snapshot: dict, index: int, count: int, role: str | None = None,
               chapter: dict | None = None, *, content: str = "") -> SvgTemplateFrame:
    """The frame of page ``index``: the frame map's, else :func:`automatic_frame_id`
    for the page's ``chapter`` (callers holding only the page context use
    :func:`context_frame`)."""
    selection = template_selection(snapshot)
    if selection is None or selection["mode"] != "template-redesign" or not 0 <= index < count:
        raise ValueError("svg_template_page_context_invalid")
    package, adaptations = template_package(selection), template_adaptations(selection)
    selected_id = selection["frame_map"].get(str(index + 1))
    from services.svg_templates.supplied_authoring import read_policy
    supplied_policy = read_policy(snapshot)
    if supplied_policy is not None:
        if selected_id is not None and selected_id != supplied_policy["frame_id"]:
            raise ValueError("svg_supplied_template_shared_frame_conflict")
        selected_id = supplied_policy["frame_id"]
    if selected_id is None:
        resolved = (template_page_role(role, index, count, content)
                    if selection.get("page_context_revision", 1) >= 3 else None)
        selected_id = unmapped_frame_id(selection, index, resolved, chapter, content)
    if selected_id not in adaptations:
        raise ValueError("svg_template_canvas_preparation_required")
    return SvgTemplateFrameAdaptation.model_validate(unpack_adaptation_fonts(
        adaptations[selected_id], package)).frame


def _resolved_template_page_role(snapshot: dict, selection: dict, index: int, count: int, content: str,
                                 *, role: str | None = None, saved_context: dict | None = None,
                                 include_title_slide: bool | None = None) -> str:
    """Resolve v3 page identity before automatic frame or outline inference."""
    if role is None:
        role = (saved_context or {}).get("role")
    if role is None and str(index + 1) in selection["frame_map"]:
        role = page_frame(snapshot, index, count).role
    if role is None and (source_page := _source_template_page(snapshot, index, count, content)) is not None:
        # include_title_slide controls insertion, not an existing source cover.
        role = source_page["role"] or "content"
        content = "# " + source_page["title"] if source_page["title"] else ""
    if role is None and include_title_slide is not None:
        role = "cover" if index == 0 and include_title_slide else "content"
    return template_page_role(role, index, count, content)


def _source_template_page(snapshot: dict, index: int, count: int, content: str) -> dict | None:
    evidence = snapshot.get("source_template_page_evidence")
    if evidence is None:
        return None  # Saved snapshots retain their original page-context bytes.
    binding = snapshot.get("source_template_binding") or {}
    if (not isinstance(evidence, dict) or evidence.get("schema_version") != "source-template-page-evidence/v1"
            or evidence.get("digest") != canonical_json_digest({key: value for key, value in evidence.items() if key != "digest"})
            or evidence.get("manifest_digest") != binding.get("manifestDigest")
            or len(evidence.get("pages", ())) != count or not 0 <= index < count
            or len(binding.get("pageIds", ())) != count):
        raise ValueError("svg_source_template_page_evidence_mismatch")
    page = evidence["pages"][index]
    if (page.get("source_unit_id") != binding["pageIds"][index]
            or page.get("content_digest") != canonical_json_digest({"content": content})):
        raise ValueError("svg_source_template_page_evidence_mismatch")
    return page


def _source_subtitle(page: dict | None) -> str:
    if page is None:
        return ""
    fields = page["source_fields"]
    if "subtitle" not in fields:
        return ""
    source = fields["subtitle"]
    ids, value = source.get("source_block_ids"), source.get("text")
    if (not isinstance(ids, list) or len(ids) != 1 or not isinstance(ids[0], str) or not ids[0].strip()
            or not isinstance(value, str) or not value.strip() or any(char in value for char in "\n\r\t")
            or any(ids[0] in field["source_block_ids"] for key, field in fields.items() if key != "subtitle")):
        raise ValueError("svg_source_template_page_evidence_mismatch")
    return value


def _source_header_bindings(frame, values, page, rendered_svg) -> list[dict]:
    """Only complete, visible dynamic fields can convey an exact source block.

    These receipts let authoring avoid duplicates without deleting uncertain
    source content. Missing composite inputs never count as rendered evidence.
    """
    from services.svg_templates.header_fields import field_dependencies

    rendered = ET.fromstring(rendered_svg)
    result = []
    for source_key, source in page["source_fields"].items():
        for element in frame.elements:
            dependencies = (field_dependencies(element.header_field) if element.header_field is not None
                            else {element.dynamic_key} if element.dynamic_key else set())
            if not dependencies or any(not str(values.get(key, "")).strip() for key in dependencies):
                continue
            keys = dependencies & ({"chapter_title", "breadcrumb"} if source_key == "section_label" else {source_key})
            if not keys:
                continue
            node_id = ET.fromstring(element.svg).get("id")
            nodes = [node for node in rendered.iter() if node_id and node.get("id") == node_id]
            if len(nodes) != 1 or not any(values.get(key) == source["text"] for key in keys):
                continue
            painted = "".join(nodes[0].itertext())
            if source_key == "subtitle" and painted != _source_subtitle(page):
                raise ValueError("svg_source_frame_text_mismatch")
            if source["text"] in painted:
                result.append({**deepcopy(source), "field_key": element.dynamic_key,
                               "element_id": element.element_id})
                break
    return result


def same_frame_after_move(snapshot: dict, old_index: int, old_count: int, new_index: int, new_count: int,
                          role: str | None = None, chapter: dict | None = None) -> bool:
    """Whether the template chooses the same frame for a page at its new position.

    A v1 page context replays its saved frame wherever the page sits, so a move is
    checked against the template's own choice at both positions (a body page moved
    to the cover position changes frame even though its context does not)."""
    return (page_frame(snapshot, old_index, old_count, role=role, chapter=chapter).frame_id
            == page_frame(snapshot, new_index, new_count, role=role, chapter=chapter).frame_id)


def context_frame(snapshot: dict, context: dict) -> SvgTemplateFrame:
    """The frame a saved page context was built with.

    A frame map entry for the page always wins. Otherwise a context names its
    frame (``frame_id``), so a page keeps the frame it was published with even
    when the automatic choice has changed since (decks made before chapter
    frames were chosen per chapter); a context without one is recomputed from
    the chapter its dynamic values carry.
    """
    from services.svg_templates.chapters import chapter_from_context

    saved = context.get("frame_id")
    selection = template_selection(snapshot)
    mapped = selection is not None and str(context["page_index"] + 1) in (selection.get("frame_map") or {})
    if saved and not mapped:
        if selection is None or selection["mode"] != "template-redesign":
            raise ValueError("svg_template_page_context_invalid")
        package, adaptations = template_package(selection), template_adaptations(selection)
        if saved not in adaptations:
            raise ValueError("svg_template_canvas_preparation_required")
        return SvgTemplateFrameAdaptation.model_validate(unpack_adaptation_fonts(
            adaptations[saved], package)).frame
    return page_frame(snapshot, context["page_index"], context["page_count"],
                      role=context.get("role"), chapter=chapter_from_context(context))


def _inset(box, margin: float) -> dict:
    return {"x": box.x + margin, "y": box.y + margin,
            "width": max(0.0, box.width - 2 * margin), "height": max(0.0, box.height - 2 * margin)}


def _structured_governing(content, narrative, field, revision):
    """Check the plain paragraph policy, then bind its proof to the original JSON member."""
    from services.svg_templates.header_fields import governing_source

    value = narrative[field]
    # structured_fields has already validated the complete object and unique keys.
    # Decode top-level tokens so repeated strings and escaped keys retain the right span.
    decoder = json.JSONDecoder()
    skip = re.compile(r"\s*").match
    pos = content.index("{") + 1
    while True:
        key, end = decoder.raw_decode(content, skip(content, pos).end())
        colon = skip(content, end).end()
        start = skip(content, colon + 1).end()
        member, end = decoder.raw_decode(content, start)
        if key == field and member == value:
            break
        separator = skip(content, end).end()
        if content[separator] != ",":
            raise ValueError("svg_template_governing_source_ambiguous")
        pos = separator + 1

    # Use the frozen parser for both historical lead policies. Its synthetic
    # markdown offsets must never escape into the page receipt.
    checked, proof = governing_source(f"## {narrative['title']}\n{value}\n### {field}", revision=revision)
    if proof["status"] != "bound" or checked != value:
        raise ValueError("svg_template_governing_source_ambiguous")
    proof.update(content_digest=canonical_json_digest({"content": content}), source_field=field,
                 source_span={"start": start + 1, "end": end - 1})
    if content[start + 1:end - 1] != value:
        proof["source_encoding"] = "json-string"
    return value, proof


def template_page_context(snapshot: dict, index: int, count: int, content: str,
                          role: str | None = None, chapter: dict | None = None,
                          saved_context: dict | None = None) -> dict | None:
    """The page's template contract. ``chapter`` (``{"number", "title"}``, from the
    outline page or a saved page's context) fills a frame's chapter tab."""
    selection = template_selection(snapshot)
    if selection is None or selection["mode"] != "template-redesign":
        return None
    from utils.outline_utils import explicit_outline_title
    from services.svg_templates.frame_composition import body_background, render_frame_svg

    revision = selection.get("page_context_revision", 1)
    if revision not in {1, 2, 3}:
        raise ValueError("svg_template_page_context_invalid")
    schema = f"svg-template-page/v{revision}"
    if saved_context is not None and saved_context.get("schema_version") != schema:
        raise ValueError("svg_template_page_context_invalid")
    source_page = _source_template_page(snapshot, index, count, content)
    if source_page is not None:
        chapter = source_page["chapter"]
    if revision >= 3:
        role = _resolved_template_page_role(snapshot, selection, index, count, content,
                                            role=role, saved_context=saved_context)
    frame = (context_frame(snapshot, {**saved_context, "page_index": index, "page_count": count})
             if saved_context is not None and revision == 1
             else page_frame(snapshot, index, count, role, chapter=chapter, content=content))
    from services.svg_templates.header_fields import bind_header_fields, governing_source
    governing = None
    governing_proof = None
    guidance = selection.get("comparison_guidance")
    adaptive = guidance == ADAPTIVE_REVISION
    integrated = (guidance in INTEGRATED_REVISIONS and source_page is None
                  and not snapshot.get("source_template_binding")
                  and not (adaptive and snapshot.get("source_authoring_contract")))
    narrative = None
    if integrated:
        from .extraction.composition_narrative import structured_fields
        narrative = structured_fields(content, adaptive=True) if adaptive else structured_fields(content)
    governing_slots = [element for element in frame.elements
                       if element.header_field is not None and element.header_field.key == "governing"]
    if "governing" in frame.dynamic_fields and not governing_slots:
        raise ValueError("svg_template_governing_selection_required")
    governing_revision = snapshot.get("template_governing_source_revision", "governing-lead/v1")
    if governing_slots:
        if source_page is not None and source_page.get("footer_revision") == "source-callout/v1":
            # Never parse a flattened collection of PPTX objects as a Markdown
            # lead. The exact source ID is accounted for by _source_header_bindings.
            footer = source_page["source_fields"].get("governing")
            bottom = frame.body_region.y + frame.body_region.height
            if footer and len(governing_slots) == 1 and governing_slots[0].bounds.y >= bottom:
                governing = footer["text"]
            else:
                governing = ""
            governing_proof = {
                "revision": source_page["footer_revision"],
                "status": "bound" if governing else "absent",
                "reason": "exact_source_callout" if governing else "missing_lead",
                "content_digest": source_page["content_digest"], "source_span": None,
            }
            if governing:
                governing_proof.update(source_block_ids=footer["source_block_ids"],
                                       value_digest=canonical_json_digest({"value": governing}))
        elif adaptive and narrative:
            governing, governing_proof = _structured_governing(content, narrative, "lead", governing_revision)
        else:
            governing, governing_proof = governing_source(content, revision=governing_revision)
        if governing_proof["status"] != "bound":
            ambiguous = governing_proof["reason"] in {"ambiguous_title", "multiple_lead_lines", "not_plain_paragraph"}
            absent = governing_proof["reason"] in {"missing_title", "missing_lead"} or (
                governing_proof["reason"] == "missing_section_boundary"
                and len([line for line in content.splitlines() if line.strip()]) == 1)
            if not (absent and all(slot.header_field.hide_when_missing for slot in governing_slots)):
                raise ValueError("svg_template_governing_source_" + ("ambiguous" if ambiguous else "missing"))
    title = source_page["title"] if source_page is not None else explicit_outline_title(content)
    if narrative:
        title = narrative["title"]
    from services.svg_templates.header_fields import field_dependencies
    source_restyle = isinstance(snapshot.get("source_template_binding"), dict)
    title_elements = [element for element in frame.elements
                      if ("title" in field_dependencies(element.header_field) if element.header_field is not None
                          else element.dynamic_key == "title")]
    optional_source_title = source_restyle and title_elements and all(
        element.header_field is not None and element.header_field.hide_when_missing for element in title_elements)
    requires_title = bool(title_elements) if source_restyle else "title" in frame.dynamic_fields
    if requires_title and not title and not optional_source_title:
        raise ValueError("svg_template_title_required")
    section = re.match(r"^\s*(\d+(?:\.\d+)*)[.)\s]", title or "")
    values = {"title": title or "", "page_number": str(index + 1),
              "section_number": section.group(1) if section else ""}
    from services.svg_templates.chapters import chapter_values, header_values
    from services.svg_templates.header_fields import reviewed_chapter_values
    values.update(reviewed_chapter_values(frame, chapter, cover=index == 0) if revision >= 3
                  else chapter_values(frame, chapter, cover=index == 0))
    values.update(header_values(frame, title or "", chapter))
    values.update(bind_header_fields(
        frame, content=content, title=title or "", chapter=chapter,
        explicit_requirements=snapshot.get("template_header_binding_revision") == TEMPLATE_HEADER_BINDING_REVISION,
        governing=governing))
    if "subtitle" in frame.dynamic_fields:
        # No Markdown or template copy fallback. Only the frozen source page
        # can supply a canonical, ID-bound subtitle for this cover.
        values["subtitle"] = _source_subtitle(source_page)
    if source_page is not None:
        values["section_number"] = source_page["section_number"]
        # Source hierarchy does not authorize repeating the page title in the
        # path or inventing an intermediate section to complete a composite.
        section_label = source_page["source_fields"].get("section_label")
        values["breadcrumb"] = section_label["text"] if section_label else ""
        values["breadcrumb_number"] = ""
    if source_restyle:
        # Source restyles cannot fabricate missing chapter/requirement/header
        # facts. Respect reviewed optional slots, but reject every unresolved
        # mandatory dependency before dispatching any body authoring.
        for element in frame.elements:
            field = element.header_field
            if field is not None and not field.hide_when_missing:
                missing = sorted(key for key in field_dependencies(field) if not str(values.get(key, "")).strip())
                if missing:
                    raise ValueError("svg_template_dynamic_value_missing:" + missing[0])
    # Validate the frozen fitting policy before body authoring. Reviewed text
    # keeps every character and fails closed if its reserved region cannot fit.
    rendered_frame = None
    visible = None
    if narrative:
        from .extraction.composition_narrative import visible_fields
    if (adaptive and narrative and len(governing_slots) == 1
            and governing_slots[0].bounds.y >= frame.body_region.y + frame.body_region.height
            and narrative["takeaway"] != narrative["lead"]):
        try:
            footer, footer_proof = _structured_governing(content, narrative, "takeaway", governing_revision)
            proposed = {**values, "governing": footer}
            rendered = render_frame_svg(frame, dynamic_values=proposed)
            observed = visible_fields(frame, proposed, rendered, narrative, include_takeaway=True)
            if "takeaway" in observed:
                visible = observed
                values, governing_proof, rendered_frame = proposed, footer_proof, rendered
        except ValueError as error:
            if str(error) not in ("svg_template_governing_source_ambiguous", "svg_template_governing_overflow"):
                raise
    from .frame_composition import effective_body_region
    if (source_page is not None and snapshot.get("source_frame_policy") == "source-frame/v2"
            and governing_proof and governing_proof["status"] == "absent"):
        values["_frame_policy"] = snapshot["source_frame_policy"]
    grouped = []
    if (source_page is not None and snapshot.get("source_heading_policy") == "numbered-title-v1"
            and rendered_frame is None and not narrative and values.get("title") == source_page["title"]):
        from services.source_content.template_composition import numbered_title_candidate, numbered_title_bindings

        candidate = numbered_title_candidate(frame, source_page)
        if candidate:
            proposed = {**values, "title": candidate[1]}
            try:
                rendered = render_frame_svg(frame, dynamic_values=proposed)
            except ValueError as error:
                if str(error) != "svg_template_dynamic_text_overflow":
                    raise
            else:
                grouped = numbered_title_bindings(frame, source_page, proposed, ET.fromstring(rendered), candidate)
                if grouped:
                    values, rendered_frame = proposed, rendered
    if rendered_frame is None:
        rendered_frame = render_frame_svg(frame, dynamic_values=values)
    adaptation = template_adaptations(selection)[frame.frame_id]
    result = {
        "schema_version": schema, "page_index": index, "page_count": count,
        "frame_id": frame.frame_id, "frame_digest": frame.digest,
        "adaptation_id": adaptation["adaptation_id"], "adaptation_digest": adaptation["digest"],
        "dynamic_values": values, "dynamic_fields": list(frame.dynamic_fields),
        "content_digest": canonical_json_digest({"content": content}),
        # The author gets the frame's regions with a safety margin; pages are
        # still validated against the frame's own. Drafts drew stroked cards
        # exactly on the region edge and painted half the stroke outside it.
        "body_region": _inset(effective_body_region(frame, values), AUTHORING_MARGIN_PX),
        "forbidden_regions": [_inset(box, -AUTHORING_MARGIN_PX) for box in frame.forbidden_regions],
        "font_families": list(dict.fromkeys(asset.family for asset in frame.font_manifest.assets)),
        "font_faces": [{"family": asset.family, "weight": asset.weight, "face": asset.face}
                       for asset in frame.font_manifest.assets],
        "source_body_evidence": [item for item in template_package(selection).get("body_evidence", [])
                                 if item["source_page"] == frame.source_page],
        "body_background": body_background(frame),
    }
    if adaptive and integrated:
        # The sealed selection covers the approved style, guidance revision and frame material.
        result["selection_digest"] = selection["digest"]
    if narrative:
        if visible is None:
            visible = (visible_fields(frame, values, rendered_frame, narrative, include_takeaway=True)
                       if adaptive else visible_fields(frame, values, rendered_frame, narrative))
        result["rendered_narrative"] = visible
    elif adaptive and integrated:
        # rendered_narrative opts into complete band layout. A Markdown frame
        # witness must leave all unbound body lines with the original author.
        from .extraction.composition_narrative import markdown_frame_fields, visible_fields
        fields = markdown_frame_fields(content, title, governing, governing_proof)
        if fields:
            observed = visible_fields(frame, values, rendered_frame, fields)
            if observed:
                result["rendered_frame_fields"] = observed
    if source_page is not None:
        result["source_header_bindings"] = _source_header_bindings(frame, values, source_page, rendered_frame)
        if grouped:
            result["source_heading_policy"] = snapshot["source_heading_policy"]
            result["source_header_bindings"].extend(grouped)
        result["source_page_evidence_digest"] = canonical_json_digest(source_page)
    if governing_proof is not None:
        result["governing_source"] = governing_proof
    if revision >= 3:
        result["role"] = role
    if revision == 1 and saved_context is not None:
        # v1 had three historical encodings: original regions without background
        # guidance, original regions with it, then inset regions with it. Choose
        # only that encoding; every field/digest is still recomputed and callers
        # compare the complete context before accepting existing page evidence.
        if "body_background" not in saved_context:
            result.pop("body_background")
            result["body_region"] = frame.body_region.model_dump(mode="json")
            result["forbidden_regions"] = [box.model_dump(mode="json") for box in frame.forbidden_regions]
        elif saved_context.get("body_region") == frame.body_region.model_dump(mode="json"):
            result["body_region"] = frame.body_region.model_dump(mode="json")
            result["forbidden_regions"] = [box.model_dump(mode="json") for box in frame.forbidden_regions]
    result["digest"] = canonical_json_digest(result)
    return result


def body_author_rules(rules: str, snapshot: dict, *, body_floor: float | None = None) -> str:
    selection = template_selection(snapshot)
    if not selection or selection["mode"] != "template-redesign":
        return rules
    from utils.get_env_concurrency import get_svg_template_body_exemplars_env, get_svg_template_component_style_env
    free_body_style = snapshot_has_free_body_style(snapshot)
    source_body = snapshot.get("source_authoring_contract") == {"version": "svg-source-whole-page/v1"}
    component_rules = ""
    if free_body_style or get_svg_template_component_style_env():
        from services.svg_templates.component_style import component_style_rules
        component_rules = component_style_rules(template_package(selection).get("component_style"),
                                                body_floor=body_floor, free_layout=free_body_style,
                                                content_typography=snapshot_has_content_typography(snapshot))
    composition = get_svg_template_body_exemplars_env()
    if not free_body_style and composition != "off":
        from services.svg_templates.body_composition import composition_rules
        component_rules += composition_rules(template_package(selection).get("body_composition"),
                                             body_floor=body_floor, exemplars=composition == "on",
                                             visual_guidance=snapshot_has_visual_guidance(snapshot),
                                             content_sizing=snapshot_has_content_sizing(snapshot))
        from services.svg_templates.body_renders import BODY_RENDER_RULE, snapshot_body_renders
        if composition == "on" and snapshot_body_renders(snapshot):
            component_rules += BODY_RENDER_RULE
    rules = rules.replace(
        "Never create a page number or use id svg-system-page-number. Reserve the bottom-right 64x36 area for the system footer.",
        "Do not author any system page number, header, footer or logo. The template owns their exact regions.",
    )
    rules = rules.replace("tokens.background for the canvas background", "tokens.background for body accents when appropriate")
    rules = rules.replace(
        "If tokens.wordmark is a non-empty string and is not supplied as system furniture, render it exactly once as small (<=14px), unobtrusive text "
        "near the bottom-left corner; never inside the reserved bottom-right footer area.",
        "The server owns all template wordmarks; do not add another wordmark.",
    )
    if free_body_style and "approved_design" in selection:
        component_rules += (
            "\nFollow the selected case's visual hierarchy within template_body_edges."
            " Its proportions are suggestions. Keep the template font faces and readable sizes."
            " Recompose when needed for legibility. Never add donor facts or invent values.\n"
        )
        if selection.get("comparison_guidance") in INTEGRATED_REVISIONS and not source_body:
            component_rules += (
                " Keep the frame, brand and visible section fields. Retain unbound headings and"
                " the conclusion once. Use a single uniform header fill across table columns;"
                " emphasize evidenced data rows or marks only, never an entire column.\n"
            )
        if selection["approved_design"].get("case_style_revision") == 1:
            component_rules += (
                "Use template_design_case.local_style when present for body type hierarchy and"
                " accents alongside brand. Preserve legibility and contrast. Treat fidelity as a"
                " record of the selected style and replay status only.\n"
            )
    elif free_body_style:
        component_rules += (
            "\nTEMPLATE BODY STYLE: template_style_examples describes appearance only: colours,"
            " typography and table treatments. Use this visual language for components the page's own"
            " content needs. Choose positions, sizes, counts, grouping and reading order freely from"
            " that content; never reuse source body slots, object arrangements or factual text."
            " Size each component to readable content and appropriate padding; do not stretch it to"
            " match source density or fill the page. Preserve the template header regions.\n"
        )
        from services.svg_templates.body_renders import STYLE_BODY_RENDER_RULE, snapshot_body_renders
        if snapshot_body_renders(snapshot):
            component_rules += STYLE_BODY_RENDER_RULE
        if snapshot_has_content_typography(snapshot):
            component_rules += CONTENT_TYPOGRAPHY_RULES
    else:
        rules = rules.replace("do not copy their arrangement or substitute their content.",
                              "reuse successful source arrangements when appropriate, but never substitute their content.")
    rules = rules.replace("Choose the title's position and visual weight from this page's message and evidence.",
                          "When template_page.dynamic_fields contains title, do not repeat that page title in the body. Otherwise compose a title inside the body.")
    # The native table/chart rules name their group native-*-SLUG, which composition rejects
    # here (svg_template_body_namespace_required: every body id starts with body-).
    for kind in ("table", "chart"):
        rules = rules.replace(f'id="native-{kind}-SLUG"', f'id="body-native-{kind}-SLUG"')
    if snapshot.get("template_pictures") is True:
        from services.svg_templates.picture_policy import (
            TEMPLATE_PICTURES_REVISION, template_picture_guidance)
        if snapshot.get("template_pictures_revision") == TEMPLATE_PICTURES_REVISION:
            picture_guidance = template_picture_guidance(snapshot)
            if picture_guidance:
                component_rules += "\n" + picture_guidance
    if source_body:
        rules = rules.replace(
            "When template_page.dynamic_fields contains title, do not repeat that page title in the body. Otherwise compose a title inside the body.",
            "Retain every canonical source title and footer fact in the body; the template header is separate server furniture.",
        )
    return rules + "\n" + "\n".join(snapshot["composition_guidance"]) + (
        "\nThe template_page input is authoritative. Return one full-canvas SVG coordinate system,"
        " with all body paint strictly inside body_region and outside forbidden_regions."
        " Paint includes strokes: a stroke extends half its stroke-width beyond the shape's geometry,"
        " so keep every shape, line and card at least half its stroke-width plus 2px inside body_region;"
        " never align a stroked edge exactly on a body_region edge."
        " template_page.body_background is the template paint under the body (a dark photo on a cover or"
        " divider): text drawn directly on it uses body_background.text_color or another colour with at"
        " least 4.5:1 contrast to body_background.mean_color; a card behind text may set its own contrast."
        " Use transparent space outside the body; do not add a full-canvas background."
        + (" Preserve exact source element_id values. Never use svg-system- IDs."
           if source_body else " All authored element IDs must start with body-. Never use svg-system- IDs.") +
        " Preserve every required fact and number. Treat every explicit local heading, subtitle and label"
        " in current source_content as required content; preserve each and its association with its content."
        " The rule against duplicating the system page title does not authorize omitting these local"
        " headings, subtitles or labels. Choose their placement, grouping and visual hierarchy freely."
        " template_page.font_faces is authoritative for this page;"
        " choose only its exact families and weights, even when global font tokens suggest a different face."
        + BODY_LIMIT_RULES +
        " This body boundary also applies to correction, quality recovery and free composition instructions."
    ) + component_rules


CONTENT_TYPOGRAPHY_RULES = (
    "\nCONTENT-SIZED TYPOGRAPHY: The physical minimum is a safety floor, not the normal body target."
    " Template text styles describe font treatment and relative emphasis, not fixed output sizes."
    " Choose a main body size for full sentences, required labels and table data; table body cells"
    " use that same reading size, and table headers are no smaller. Only genuinely supplementary"
    " captions or axis labels may be smaller, still above the physical minimum."
    " Set the main body size before allocating decorative padding. Use template_text_metrics to"
    " measure the longest required line or cell, wrap it naturally, and budget complete glyphs and"
    " line spacing inside each component's inner width and height. When that measured space allows"
    " larger text, increase the whole reading role together instead of leaving roomy cells around"
    " minimum-sized text. Preserve the template's relative heading emphasis, weights and colours;"
    " do not enlarge isolated figures merely to fill space. If a role cannot fit, reflow its content"
    " or redistribute component space before reducing type, without removing facts."
    " Only space inside body_region and outside forbidden_regions is available; protected blank"
    " space above the body is not spare layout room.\n"
)

#: Measured 2026-11-04 on 250 template pages: 10 first drafts wrote regular text on a cover whose only
#: face is bold (``svg_template_font_unavailable``), and 9 put a footnote line or the last card a few
#: pixels below the body (``svg_template_body_outside_allowed_region``: text baselines at 860-868 and
#: card bottoms at 850-857 under a bottom edge of 844, given only as y 187.0049 and height 656.9951).
BODY_LIMIT_RULES = (
    " A text without font-weight is weight 400, so on a page whose font_faces have no weight 400 give"
    " every text one of the listed weights."
    " template_body_edges gives body_region's edges in whole canvas pixels (left, top, right, bottom):"
    " every shape ends at or above bottom (its y plus its height), and so does every text line, whose"
    " glyphs reach about a quarter of its font-size below its baseline y; nothing passes right."
    " Plan the body's rows from top to bottom before drawing; when they do not fit, tighten spacing"
    " or recompose rather than letting the last row or a closing note run past bottom."
    " required_literals, when given, are the figures the page is checked for character by character:"
    " show each exactly as written there, never in another format (a date or unit rewritten in a"
    " shorter notation counts as missing, and so does a chart value or table cell that drops the"
    " unit written in required_literals and leaves it to an axis or column caption)."
) + (
    " template_text_metrics, when given, holds each face's advance widths in em (multiply by"
    " font-size): a text is about font-size x the sum of its characters' advances wide, plus"
    " letter-spacing per character. Work this width out before placing a text and keep it at"
    " least 8px clear of the edge of the card, cell or column that holds it, of the next text on"
    " the same line and of right; with text-anchor middle half the width lies left of x, with end"
    " all of it. Large figures and long labels in narrow columns are where drafts ran over. Glyph"
    " ink reaches ink_above_baseline_em x font-size above a baseline and ink_below_baseline_em x"
    " font-size below it: the next line's baseline lies at least the upper line's ink below plus"
    " the lower line's ink above plus 4px below the previous baseline."
)


def template_prompt_facts(context: dict | None, content: str, *, quality_policy: dict | None = None,
                          source_preserved: bool = False, snapshot: dict | None = None,
                          visual_intent: dict | None = None) -> dict:
    """What the author prompt shows of a template page: its context, the body edges, the
    figures the page's required-text check looks for (``render.py``), so a draft does not
    reformat them, and (with ``snapshot``) the advance widths and ink extents of the page's
    faces. Measured 2026-11-04: two template covers wrote a source date in a shorter notation
    and failed ``required_text_missing``; on 24 later decks 6 of the 12 first drafts that failed
    ``text_overlap`` or ``svg_template_body_outside_allowed_region`` drew a text wider than the
    author had allowed (large figures, long labels in a narrow column, labels centred near the
    right edge) and one stacked two lines 1.7 px too close. Prompt only: none of it is a digest
    input."""
    facts, _ = template_authoring_inputs(
        context, content, quality_policy=quality_policy, source_preserved=source_preserved,
        snapshot=snapshot, visual_intent=visual_intent, allow_component=False,
    )
    return facts


def template_authoring_inputs(
    context: dict | None,
    content: str,
    *,
    quality_policy: dict | None = None,
    source_preserved: bool = False,
    snapshot: dict | None = None,
    visual_intent: dict | None = None,
    allow_component: bool = False,
):
    """Keep a single decision for the author prompt and SVG expansion."""
    if not context:
        return {}, None
    choice = None
    prompt_context = ({key: value for key, value in context.items() if key != "source_body_evidence"}
                      if snapshot is not None and snapshot_has_free_body_style(snapshot) else context)
    facts = {"template_page": prompt_context, "template_body_edges": template_body_edges(context)}
    if snapshot is not None:
        selection = template_selection(snapshot)
        if selection is not None and "approved_design" in selection:
            from services.svg_templates.extraction.admission import design_guidance
            frame = context_frame(snapshot, context)
            revision = selection.get("comparison_guidance")
            adaptive_source = revision == ADAPTIVE_REVISION and (
                snapshot.get("source_template_binding") or snapshot.get("source_authoring_contract"))
            if (source_preserved or adaptive_source) and revision in COMPONENT_REVISIONS:
                # Source receipts, native bindings and exact transforms keep their original contract.
                revision = SEMANTIC_REVISION
            case_args = dict(role=context.get("role") or frame.role, content=content,
                             index=context["page_index"], count=context["page_count"], source_page=frame.source_page)
            if revision == ADAPTIVE_REVISION:
                if (context.get("selection_digest") != selection["digest"]
                        or context.get("frame_digest") != frame.digest
                        or context.get("content_digest") != canonical_json_digest({"content": content})):
                    raise ValueError("svg_template_page_context_invalid")
                case = design_guidance(selection["approved_design"], adaptive=True, **case_args)
            else:
                case = design_guidance(selection["approved_design"], **case_args)
            facts["template_design_case"] = case
            if revision in _DESIGN_REVISIONS:
                hint, choice = author_plan(content, visual_intent, context["page_index"],
                                           case_args["role"], revision=revision)
                if revision == ADAPTIVE_REVISION and case.get("registration"):
                    from .extraction.composition_palette import registered_colors
                    registered_colors(case, template_package(selection).get("component_style"),
                                      table=bool(choice and choice.page.get("type") == "table"))
                if hint:
                    case["composition"] = hint
            elif revision == _PREVIOUS_GUIDANCE:
                from services.svg_templates.extraction.admission import comparison_guidance
                hints = comparison_guidance(content)
                if hints:
                    facts["template_design_case"]["comparison_guidance"] = hints
            elif "comparison_guidance" in selection:
                raise ValueError("svg_template_design_pin_conflict")
        elif selection is not None and "comparison_guidance" in selection:
            raise ValueError("svg_template_design_pin_conflict")
        facts["template_text_metrics"] = template_text_metrics(snapshot, context)
    if not source_preserved:
        from services.svg_presentation_checkpoint import _required_numeric_claims
        literals = _required_numeric_claims(content, quality_policy=quality_policy)
        if literals:
            facts["required_literals"] = literals
    component = None
    if allow_component and choice is not None and choice.paintable and not source_preserved:
        from .extraction.composition_slot import prepare_component

        component = prepare_component(content, visual_intent, facts, snapshot, choice=choice)
        if component is not None:
            facts["template_design_case"]["component"] = component.brief()
    return facts, component


def template_exemplar_facts(snapshot: dict, context: dict | None, content: str, *,
                            body_floor: float | None = None, source_preserved: bool = False) -> dict:
    """``template_exemplars`` for a body page when ``SVG_TEMPLATE_BODY_EXEMPLARS`` is ``on``: one or
    two outlines of the template's own body pages matching the page's content kinds
    (``services/svg_templates/body_composition.py``). They carry no source characters. Prompt only:
    not a digest input. Empty for a cover or section frame and for a source-preserving page.
    Newly admitted free-body snapshots also receive request-derived expression candidates, even
    when an older template package has no body-composition evidence."""
    from utils.get_env_concurrency import get_svg_template_body_exemplars_env
    free_body_style = snapshot_has_free_body_style(snapshot)
    source_body = (free_body_style and
                   snapshot.get("source_authoring_contract") == {"version": "svg-source-whole-page/v1"})
    if (not context or (source_preserved and not source_body)
            or (not free_body_style and get_svg_template_body_exemplars_env() != "on")):
        return {}
    selection = template_selection(snapshot) or {}
    frame = (context_frame(snapshot, context) if selection.get("page_context_revision", 1) >= 3
             else page_frame(snapshot, context["page_index"], context["page_count"]))
    if frame.role != "body":
        return {}
    from services.svg_templates.body_composition import page_exemplars, page_style_exemplars
    render = page_style_exemplars if free_body_style else page_exemplars
    typography_options = ({"content_typography": True}
                          if free_body_style and snapshot_has_content_typography(snapshot) else {})
    exemplars = render(template_package(template_selection(snapshot)).get("body_composition"), content,
                       floor=float(body_floor or 0), **typography_options)
    key = "template_style_examples" if free_body_style else "template_exemplars"
    facts = {key: exemplars} if exemplars else {}
    if not source_preserved and free_body_style and CONTENT_COMPOSITION_GUIDANCE in (snapshot.get("composition_guidance") or ()):
        facts["template_content_composition"] = content_expression_facts(content)
    return facts


def template_text_metrics(snapshot: dict, context: dict) -> list[dict]:
    """:func:`face_text_metrics` of every face the page's frame offers (prompt only)."""
    from services.svg_templates.frame_fonts import face_text_metrics

    selection = template_selection(snapshot) or {}
    frame = (context_frame(snapshot, context) if selection.get("page_context_revision", 1) >= 3
             else page_frame(snapshot, context["page_index"], context["page_count"]))
    return [face_text_metrics(asset) for asset in frame.font_manifest.assets]


def template_body_edges(context: dict) -> dict:
    """``body_region`` as whole-pixel edges inside it, for the author prompt (not a digest input)."""
    region = context["body_region"]
    return {"left": math.ceil(region["x"] - 1e-6), "top": math.ceil(region["y"] - 1e-6),
            "right": math.floor(region["x"] + region["width"] + 1e-6),
            "bottom": math.floor(region["y"] + region["height"] + 1e-6)}


def compose_template_page(snapshot: dict, svg: str, context: dict, *, allow_existing=False,
                          source_manifest: dict | None = None, source_body_proof=None) -> str:
    from services.svg_templates.frame_composition import compose_frame_svg

    frame = context_frame(snapshot, context)
    body = svg
    if allow_existing:
        root = ET.fromstring(svg)
        groups = [node for node in root if node.get("id") == "svg-system-template-body"]
        if groups:
            if len(groups) != 1:
                raise ValueError("svg_template_composed_body_invalid")
            clean = ET.Element(root.tag, dict(root.attrib))
            clean.extend(deepcopy(list(groups[0])))
            body = ET.tostring(clean, encoding="unicode")
            if source_body_proof is not None:
                from services.svg_source_layout import verify_source_receipt
                manifest, page_index, receipt = source_body_proof
                verify_source_receipt(svg, receipt, manifest, page_index)
                envelope = receipt["template_composition"]
                # Use the canonical body bytes, rather than a namespace-altered
                # serialization of the already composed body's children.
                body = envelope["body_svg"]
                source_body_proof = (manifest, page_index, envelope["body_receipt"])
    result = compose_frame_svg(frame, body, dynamic_values=context["dynamic_values"], source_manifest=source_manifest,
        body_font_manifest=(effective_template_font_manifest(snapshot) if snapshot.get("template_glyph_fallback") else None),
        preserve_source_body=snapshot.get("source_authoring_contract") == {"version": "svg-source-whole-page/v1"},
        **({"source_body_proof": source_body_proof} if source_body_proof is not None else {}))
    if allow_existing and body != svg:
        def structure(node):
            return node.tag, sorted(node.attrib.items()), node.text or "", node.tail or "", tuple(structure(child) for child in node)
        if structure(ET.fromstring(svg)) != structure(ET.fromstring(result)):
            raise ValueError("svg_template_frame_changed")
    return result


def apply_template_body_quality(quality: dict, svg: str, snapshot: dict, context: dict) -> None:
    from models.svg_template_frame import FrameRect
    from services.svg_templates.frame_composition import validate_body_paint
    from services.svg_text_overlap import _ink_rect, comparison_fragments

    root = ET.fromstring(svg)
    body = next((node for node in root if node.get("id") == "svg-system-template-body"), None)
    if body is None:
        raise ValueError("svg_template_composed_body_missing")
    qids = {node: f"svg-{i}" for i, node in enumerate(root.iter())}
    parents = {child: parent for parent in root.iter() for child in parent}
    def inherited(node, name, default):
        while node is not None:
            if name in node.attrib:
                return node.get(name)
            node = parents.get(node)
        return default

    def geometry_box(value):
        if not isinstance(value, dict):
            return None
        try:
            result = {key: float(value[key]) for key in ("x", "y", "width", "height")}
        except (KeyError, TypeError, ValueError):
            return None
        return result if all(math.isfinite(number) for number in result.values()) and result["width"] >= 0 and result["height"] >= 0 else None
    measurements = {item.get("qid"): item for item in (quality.get("browser_metrics") or {}).get("elements", [])}
    bounds, failures, owners = [], [], []
    for node in body.iter():
        tag = node.tag.rsplit("}", 1)[-1]
        if tag in {"svg", "g"}:
            continue
        if tag in {"text", "tspan"} and not "".join(node.itertext()).strip():
            # Whitespace draws no glyph (the contract admits no text decoration), and the browser
            # measures such a text as an empty box at the canvas origin, outside every body
            # region. Measured 2026-11-04 (250 template pages): 4 first drafts were outside the
            # region only by such a text (font-size 1 spacers), 3 of them with no other failure.
            continue
        item = measurements.get(qids[node])
        if item is None:
            failures.append({"kind": "svg_template_body_measurement_missing", "qid": qids[node]})
            continue
        if not item.get("css_visible", False) or item.get("effective_opacity", 0) <= 0:
            continue
        boxes = ([_ink_rect(box) for box, _ in comparison_fragments(item)]
                 if item.get("has_owned_text") else [geometry_box(item.get("bbox"))])
        if tag == "tspan" and not item.get("has_owned_text"):
            continue
        if not boxes:
            failures.append({"kind": "svg_template_body_measurement_missing", "qid": qids[node]})
        for box in boxes:
            if box is None:
                failures.append({"kind": "svg_template_body_measurement_missing", "qid": qids[node]})
                continue
            stroke = inherited(node, "stroke", "none")
            try:
                margin = float(inherited(node, "stroke-width", "1")) / 2 if stroke != "none" else 0
                if margin and tag in {"path", "polyline", "polygon"} and inherited(node, "stroke-linejoin", "miter") == "miter":
                    margin *= float(inherited(node, "stroke-miterlimit", "4"))
                if not math.isfinite(margin) or margin < 0:
                    raise ValueError("invalid stroke")
            except (ValueError, TypeError):
                failures.append({"kind": "svg_template_body_stroke_unmeasured", "qid": qids[node]})
                continue
            bounds.append(FrameRect(x=box["x"] - margin, y=box["y"] - margin,
                                    width=box["width"] + 2 * margin, height=box["height"] + 2 * margin))
            owners.append(node)
    frame = context_frame(snapshot, context)
    if snapshot.get("source_footer_policy"):
        from .source_brand import partition_footer_paint
        bounds, owners = partition_footer_paint(snapshot, context, frame, bounds, owners, failures)
    try:
        validate_body_paint(frame, tuple(bounds), dynamic_values=context.get("dynamic_values"))
    except ValueError as error:
        failure = {"kind": str(error)}
        if str(error) == "svg_template_body_outside_allowed_region":
            # Name what left the region, so a repair can move exactly that.
            from .frame_composition import effective_body_region
            region = effective_body_region(frame, context.get("dynamic_values"))
            outside = [(owner, box) for owner, box in zip(owners, bounds, strict=True)
                       if box.x < region.x - .5 or box.y < region.y - .5
                       or box.x + box.width > region.x + region.width + .5
                       or box.y + box.height > region.y + region.height + .5]
            def past(box):
                # How far the painted box runs past each edge it crosses, so a repair knows the
                # distance (measured 2026-11-04: a 38px figure ran 59px past right, labels
                # centred near the right edge 1-2px, a closing text 7px).
                amounts = {"left": region.x - box.x, "top": region.y - box.y,
                           "right": box.x + box.width - region.x - region.width,
                           "bottom": box.y + box.height - region.y - region.height}
                return {edge: round(value, 1) for edge, value in amounts.items() if value > .5}

            def text_of(owner):
                value = " ".join("".join(owner.itertext()).split())
                return {"text": value[:80]} if value else {}
            failure.update(body_region=region.model_dump(mode="json"), elements=[
                {"qid": qids[owner], "id": owner.get("id"), "tag": owner.tag.rsplit("}", 1)[-1], **text_of(owner),
                 "box": {key: round(getattr(box, key), 1) for key in ("x", "y", "width", "height")},
                 "past_edge_px": past(box)}
                for owner, box in outside[:8]])
        failures.append(failure)
    quality.setdefault("failures", []).extend(failures)
    quality["template_preservation"] = {
        "schema_version": "svg-template-preservation/v1", "page_context_digest": context["digest"],
        "frame_digest": context["frame_digest"], "adaptation_digest": context["adaptation_digest"],
        "svg_digest": canonical_json_digest({"svg": svg}), "body_paint_measured": not failures,
    }
    if failures:
        quality["passed"] = False
        quality["geometry_passed"] = False


def preflight_template_outline(snapshot: dict, outline, *, include_title_slide: bool = True) -> None:
    selection = template_selection(snapshot)
    if not selection or selection["mode"] != "template-redesign":
        return
    count = len(outline.slides)
    if any(int(key) > count for key in selection["frame_map"]):
        raise ValueError("svg_template_frame_map_invalid")
    for index, slide in enumerate(outline.slides):
        if (source_page := _source_template_page(snapshot, index, count, slide.content)) is not None:
            slide.chapter = deepcopy(source_page["chapter"])
        if selection.get("page_context_revision", 1) >= 3 and getattr(slide, "page_role", None) is None:
            slide.page_role = _resolved_template_page_role(
                snapshot, selection, index, count, slide.content, include_title_slide=include_title_slide)
        template_page_context(snapshot, index, count, slide.content, role=getattr(slide, "page_role", None),
                              chapter=getattr(slide, "chapter", None))


def _template_render_evidence(snapshot: dict, payload: dict) -> dict:
    """Project only the measured provider attempt before publication strips attempts.

    The pin records selection, not execution. A repair, a local rescue or a page
    without an offered slot must not inherit an earlier component outcome.
    """
    proof = payload["quality"]["template_preservation"]
    evidence = {"comparison_guidance": snapshot["svg_template"]["comparison_guidance"],
                "page_context_digest": proof["page_context_digest"], "svg_digest": proof["svg_digest"]}
    attempts = payload.get("attempts")
    last = attempts[-1] if isinstance(attempts, list) and attempts else None
    if not isinstance(last, dict) or last.get("kind") != "provider" or last.get("validation_error"):
        return evidence
    receipt, measured = last.get("receipt"), last.get("quality")
    if (not isinstance(receipt, dict) or receipt.get("validation_error")
            or not snapshot.get("digest") or receipt.get("style_digest") != snapshot["digest"]
            or not isinstance(measured, dict) or measured.get("template_preservation") != proof):
        return evidence
    component = receipt.get("template_component")
    if not isinstance(component, dict):
        return evidence
    from .extraction.composition import ADVICE
    pattern, outcome = component.get("pattern"), component.get("outcome")
    if isinstance(pattern, str) and pattern in ADVICE and outcome in ("expanded", "author_fallback"):
        evidence["template_component"] = {"pattern": pattern, "outcome": outcome}
    return evidence


def validate_template_publication(snapshot: dict, pages, outline) -> None:
    selection = template_selection(snapshot)
    if not selection or selection["mode"] != "template-redesign":
        return
    if not pages:
        raise ValueError("svg_template_page_context_invalid")
    for index, (payload, _png) in enumerate(pages):
        validate_template_publication_page(snapshot, payload, index=index, count=len(pages),
                                           content=outline.slides[index].content,
                                           role=getattr(outline.slides[index], "page_role", None),
                                           chapter=getattr(outline.slides[index], "chapter", None))
        if context_frame(snapshot, payload["svg_template_page"]).schema_version == "svg-template-frame/v3":
            from services.svg_presentation_checkpoint import _read_png
            from services.svg_templates.frame_fonts import bytes_digest
            png = _png if _png is not None else _read_png(payload)
            if not isinstance(png, bytes) or bytes_digest(png) != payload["fixedGlyphPreview"]["pngDigest"]:
                raise ValueError("svg_template_glyph_publication_png_mismatch")
    if (selection.get("comparison_guidance") in INTEGRATED_REVISIONS and selection.get("approved_design")
            and not snapshot.get("source_template_binding") and not snapshot.get("source_authoring_contract")):
        for payload, _png in pages:
            if "attempts" in payload and not payload.get("source_preservation"):
                payload["template_render"] = _template_render_evidence(snapshot, payload)


def validate_template_publication_page(snapshot: dict, payload: dict, *, index: int, count: int,
                                       content: str, chapter: dict | None = None, role: str | None = None) -> None:
    """Share the intact page proof between terminal keep and deck publication."""
    from services.svg_master_furniture import master_furniture_receipt
    expected = template_page_context(snapshot, index, count, content, role=role, chapter=chapter,
                                     saved_context=payload.get("svg_template_page"))
    if expected != payload.get("svg_template_page"):
        raise ValueError("svg_template_publication_context_mismatch")
    frame = context_frame(snapshot, expected)
    canvas = frame.source_canvas
    svg = payload["svg_content"]
    source_manifest = {node.get("href"): {"required": True} for node in ET.fromstring(svg).iter()
                       if node.tag.rsplit("}", 1)[-1] == "image" and node.get("href", "").startswith("source-slot-")}
    receipt = master_furniture_receipt(svg, snapshot, index=index, n=count,
        width=canvas.width_px, height=canvas.height_px, template_page_context=expected,
        source_manifest=source_manifest or None)
    proof = (payload.get("quality") or {}).get("template_preservation") or {}
    if (payload.get("system_furniture") != receipt
            or proof.get("page_context_digest") != expected["digest"]
            or proof.get("frame_digest") != expected["frame_digest"]
            or proof.get("adaptation_digest") != expected["adaptation_digest"]
            or proof.get("svg_digest") != canonical_json_digest({"svg": svg})
            or proof.get("body_paint_measured") is not True
            or (payload.get("quality") or {}).get("measurement_complete") is not True):
        raise ValueError("svg_template_preservation_unverified")
    marker = payload.get("fixedGlyphPreview")
    quality = payload.get("quality") or {}
    glyph_quality = quality.get("fixed_glyph_preview")
    if frame.schema_version == "svg-template-frame/v3":
        from services.svg_contract import source_digest
        from services.svg_templates.frame_glyphs import validate_frame_glyph_authority
        authority = validate_frame_glyph_authority(frame)
        selection = template_selection(snapshot)
        pin = selection.get("template_pin")
        envelope = payload.get("svgAssetManifest") or {}
        placement = envelope.get("screenPlacement") or {}
        required = {"version", "authorityDigest", "materializerCodeDigest", "canonicalSvgDigest",
                    "screenDisplaySvgDigest", "screenRenderSvgDigest", "qidProjectionDigest", "trustedFontCssDigest",
                    "pngDigest", "fontManifestDigest", "screenPlacementDigest",
                    "slideRevision", "templatePin", "frameId", "frameDigest", "adaptationDigest"}
        shared = {"version", "authorityDigest", "materializerCodeDigest", "canonicalSvgDigest",
                  "screenDisplaySvgDigest", "screenRenderSvgDigest", "qidProjectionDigest", "trustedFontCssDigest", "pngDigest"}
        if (not isinstance(marker, dict) or set(marker) != required or not isinstance(glyph_quality, dict)
                or {k: marker[k] for k in shared} != glyph_quality
                or marker["version"] != "svg-fixed-glyph-preview/v1"
                or marker["authorityDigest"] != authority.authority_digest
                or marker["materializerCodeDigest"] != authority.materializer_code_digest
                or marker["canonicalSvgDigest"] != source_digest(svg)
                or quality.get("source_digest") != marker["canonicalSvgDigest"]
                or not isinstance(pin, dict) or set(pin) != {"templateId", "revision", "digest"}
                or not isinstance(pin.get("templateId"), str) or not pin["templateId"]
                or type(pin.get("revision")) is not int or pin["revision"] < 1
                or not isinstance(pin.get("digest"), str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", pin["digest"])
                or marker["templatePin"] != pin
                or marker["frameId"] != frame.frame_id or marker["frameDigest"] != frame.digest
                or marker["adaptationDigest"] != expected["adaptation_digest"]
                or marker["fontManifestDigest"] != effective_template_font_manifest(snapshot)["digest"]
                or (quality.get("trusted_font_materialization") or {}).get("manifest_digest") != effective_template_font_manifest(snapshot)["digest"]
                or not isinstance(marker["screenDisplaySvgDigest"], str)
                or not re.fullmatch(r"sha256:[0-9a-f]{64}", marker["screenDisplaySvgDigest"])
                or any(not isinstance(marker[k], str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", marker[k])
                       for k in ("screenRenderSvgDigest", "qidProjectionDigest", "trustedFontCssDigest"))
                or not isinstance(placement.get("sha256"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", placement["sha256"])
                or marker["screenPlacementDigest"] != placement["sha256"]
                or envelope.get("slideRevision") is None or marker["slideRevision"] != envelope["slideRevision"]
                or not isinstance(payload.get("png_sha256"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", payload["png_sha256"])
                or marker["pngDigest"] != "sha256:" + payload["png_sha256"]
                or quality.get("png_digest") != marker["pngDigest"]):
            raise ValueError("svg_template_glyph_publication_identity_mismatch")
    elif marker is not None or glyph_quality is not None:
        raise ValueError("svg_template_glyph_version_mismatch")
