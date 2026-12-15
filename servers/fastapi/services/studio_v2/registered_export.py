"""Publish Studio's measured inline frames through the registered template export path."""
from dataclasses import dataclass

from sqlalchemy import select

from models.document_canvas import DocumentCanvasMetadata
from services.authored_canvas import presentation_canvas_metadata
from services.svg_templates.catalog import (
    admitted_template_version, principal, require_source_canvas, resolve_template_selection,
)
from services.svg_templates.frame_attestation import template_furniture_receipt
from services.svg_templates.frame_composition import verified_fixed_text
from services.svg_templates.frame_review import validate_frame_review
from services.svg_templates.generation import context_frame
from services.svg_templates.selection_material import compact_selection, template_adaptations
from utils.hashing import canonical_json_digest

from .documents import StudioPage
from .registered_publication import frame_evidence
from .registered_roles import NATIVE_ROLES
from .source_theme import (
    PACKAGED_LAYOUTS, SHARED_SECTION_LAYOUTS, FramedTheme, restore_theme, selection_digest,
)


@dataclass(frozen=True)
class RegisteredExport:
    snapshot: dict
    canvas: DocumentCanvasMetadata
    numbers: tuple[int, ...]
    role_frames: tuple[tuple[str, str] | None, ...] = ()
    body_font_manifest_digest: str | None = None
    body_layout: str | None = None


def _role_frames(roles, full, evidence, *, body_layout=None):
    """Bind each requested role to its sole approved frame, never by position."""
    section = "section" in roles
    if "ending" in roles or (section and body_layout not in SHARED_SECTION_LAYOUTS):
        raise ValueError("studio_frame_role_unsupported")
    if not section and not any(role in NATIVE_ROLES for role in roles):
        return ()
    approved = full["package"]["frames"]
    validate_frame_review(full["package"], evidence,
                          selected_frame_ids=tuple(item["frame_id"] for item in approved))
    by_role = {}
    if section:
        from .registered_roles import shared_section_id

        # Keep the requested role for plan verification. Only the attested
        # frame projects to body, using the reviewed package's explicit ID.
        shared = shared_section_id(approved, full["package"].get("shared_body_frame_id"))
        by_role["section"] = ("section", shared)
    for role in set(roles) & NATIVE_ROLES:
        candidates = [item["frame_id"] for item in approved if item["role"] == role]
        if not candidates:
            raise ValueError("studio_frame_role_unavailable")
        if len(candidates) != 1:
            raise ValueError("studio_frame_role_ambiguous")
        by_role[role] = (role, candidates[0])
    return tuple(by_role.get(role) for role in roles)


async def registered_export(session, doc, deck, scope) -> RegisteredExport:
    """Resolve the exact approved material once. Never upgrade a legacy Studio record."""
    from .source_fonts import attach_export_fonts

    theme = restore_theme(doc.settings)
    if (not isinstance(theme, FramedTheme) or doc.settings["variant"] != "template"
            or (doc.owner_id, doc.tenant_id) != scope or principal() != scope
            or deck.id != doc.id or deck.owner_id != scope[0] or deck.mode != "svg"
            or not deck.theme.get("documentCanvas") or presentation_canvas_metadata(deck.theme) != doc.canvas):
        raise ValueError("studio_registered_deck_mismatch")
    canvas = DocumentCanvasMetadata.model_validate(doc.canvas)
    rows = (await session.execute(
        select(StudioPage.position, StudioPage.number, StudioPage.plan["role"].as_string())
        .where(StudioPage.document_id == doc.id).order_by(StudioPage.position)
    )).all()
    numbers = tuple(number for _, number, _ in rows)
    roles = tuple(role for _, _, role in rows)
    if (not numbers or len(rows) != deck.n_slides or len(set(numbers)) != len(rows)
            or any(position != i or type(number) is not int or number < 1
                   for i, (position, number, _) in enumerate(rows))
            or selection_digest(numbers, doc.canvas, doc.settings["brand"]) != theme.selection_sha256):
        raise ValueError("studio_frame_selection_changed")

    pin = doc.settings["template_pin"]
    version = await admitted_template_version(session, pin, allow_archived=True)
    if version.package["artifact_ref"]["sha256"] != theme.material_sha256:
        raise ValueError("studio_frame_material_changed")
    full = await resolve_template_selection(
        session, pin=pin, mode="template-redesign", canvas=canvas, allow_archived=True,
    )
    require_source_canvas(full["package"], doc.canvas)
    if (full["version_id"] != str(version.id) or full["template_pin"] != pin
            or not full["adaptations"] or not full["package"]["font_manifest"]["digest"]):
        raise ValueError("studio_frame_selection_changed")
    role_frames = ()
    body_layout = getattr(theme, "body_layout", None)
    if body_layout in PACKAGED_LAYOUTS:
        role_frames = _role_frames(roles, full, version.review_evidence, body_layout=body_layout)
    # The measured context names each selected frame. There is no authoring
    # outline, synthetic source-content binding, or mutable frame override.
    selection = compact_selection({**full, "canvas": doc.canvas, "frame_map": {}})
    snapshot = {
        "svg_template": selection,
        "studio_registered_export": {
            "schema_version": "studio-registered-export/v1",
            "deck_digest": canonical_json_digest([str(doc.id), str(doc.owner_id), doc.tenant_id]),
            "theme_binding_sha256": theme.binding_sha256,
            "material_sha256": theme.material_sha256,
            "selection_digest": selection["digest"],
        },
    }
    if body_layout in SHARED_SECTION_LAYOUTS:
        snapshot["studio_registered_export"]["assignment_digest"] = canonical_json_digest(
            [[number, role, role_frames[i] if role_frames else None]
             for i, (number, role) in enumerate(zip(numbers, roles, strict=True))])
    effective = await attach_export_fonts(session, scope, doc.settings, snapshot)
    saved = deck.theme["svg"].get("styleSnapshot")
    if (deck.lifecycle_status == "published" or saved is not None) and saved != snapshot:
        raise ValueError("studio_registered_snapshot_mismatch")
    return RegisteredExport(snapshot, canvas, numbers, role_frames,
                            body_font_manifest_digest=effective.digest if effective is not None else None,
                            body_layout=body_layout)


def registered_content(export: RegisteredExport, record, page, index: int):
    """Rebuild both registered layers and the real furniture receipt from canonical bytes."""
    snapshot, canvas = export.snapshot, export.canvas
    number, count = export.numbers[index], len(export.numbers)
    svg, content = record["svg"], record["content"]
    receipt = content["svgReceipt"]
    proof = receipt["studio_frame"]
    if (page.position != index or page.number != number or record["page"]["id"] != f"source-{number}"
            or "svg_template_page" in receipt or "system_furniture" in receipt
            or "source_preservation" in receipt):
        raise ValueError("studio_frame_page_mismatch")
    context = {
        "schema_version": "studio-registered-template-page/v1",
        "page_index": index, "page_count": count, "source_number": number,
        "frame_id": proof["frame_id"], "frame_digest": proof["frame_digest"],
        "adaptation_id": proof["adaptation_id"], "adaptation_digest": proof["adaptation_digest"],
        "dynamic_values": proof["dynamic_values"], "svg_digest": proof["svg_digest"],
        "measurement_digest": proof["digest"], "selection_digest": snapshot["svg_template"]["digest"],
        "studio_binding_digest": canonical_json_digest(snapshot["studio_registered_export"]),
    }
    assigned = export.role_frames[index] if export.role_frames else None
    if (export.body_layout in SHARED_SECTION_LAYOUTS
            and page.plan.get("role") == "section" and not assigned):
        raise ValueError("studio_frame_role_mismatch")
    if assigned:
        role, frame_id = assigned
        if proof["frame_id"] != frame_id or page.plan.get("role") != role:
            raise ValueError("studio_frame_role_mismatch")
        if role == "section" and export.body_layout not in SHARED_SECTION_LAYOUTS:
            raise ValueError("studio_frame_role_unsupported")
        context["role"] = "body" if role == "section" else role
    context["digest"] = canonical_json_digest(context)
    frame = context_frame(snapshot, context)
    adaptation = template_adaptations(snapshot["svg_template"])[frame.frame_id]
    if (frame.role != context.get("role", "body") or frame.source_canvas != canvas
            or DocumentCanvasMetadata.model_validate(adaptation["target_canvas"]) != canvas):
        raise ValueError("studio_frame_canvas_mismatch")
    verified_fixed_text(svg, canvas, frame, context["dynamic_values"])
    expected = frame_evidence(
        svg, receipt["quality"], frame, adaptation, context["dynamic_values"],
        theme_digest=snapshot["studio_registered_export"]["theme_binding_sha256"],
        number=number, index=index, count=count,
        shared_section=bool(assigned and assigned[0] == "section"),
        manifest_digest=(export.body_font_manifest_digest if export.body_font_manifest_digest is not None
                         else frame.font_manifest.digest),
    )
    if proof != expected:
        raise ValueError("studio_frame_measurement_mismatch")
    # V1 compares the original furniture before rebinding it to the export manifest.
    furniture = template_furniture_receipt(
        svg, snapshot, width=canvas.width_px, height=canvas.height_px,
        index=index, count=count, page_context=context,
    )
    return {**content, "svgReceipt": {**receipt, "svg_template_page": context,
                                      "system_furniture": furniture}}
