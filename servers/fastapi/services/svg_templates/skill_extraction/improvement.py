"""Bind a one-shot design improvement to a scoped, immutable publication."""
from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from models.sql.svg_template import SvgTemplateVersion
from services.svg_templates.catalog import scoped
from services.svg_templates.storage import load_material
from utils.hashing import canonical_json_digest


class AiImprove(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    level: Literal["tidy", "enhance", "redesign"]
    guidance: str = Field(default="", max_length=500)


def _frame_identity(package):
    # A new PDF capture has its own operation receipt. Compare all underlying
    # furniture, geometry, dynamic bindings and fonts independently of it.
    frames = [{k: v for k, v in frame.items() if k not in {"digest", "fixed_glyph_preview"}}
              for frame in package["frames"]]
    return canonical_json_digest([package["source_digest"], package.get("shared_body_frame_id"), frames])


async def improvement_profile(session, *, payload, template, package):
    """Re-use the frozen style, allowing only the instruction field to change."""
    conflict = "svg_template_design_improvement_conflict"
    if (not package or template.head_revision != 0 or template.kind != "framed"
            or payload.get("expected_head_revision") != 0 or "extract_design_skill" in payload
            or payload.get("design_instructions") is not None):
        raise ValueError(conflict)
    try:
        AiImprove.model_validate(payload["ai_improve"])
        pin = payload["improvement_source"]
        source_id = UUID(pin["template_id"])
        if (source_id == template.id or type(pin["revision"]) is not int or pin["revision"] < 1
                or not isinstance(pin["digest"], str) or not pin["digest"]):
            raise ValueError(conflict)
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise ValueError(conflict) from error
    version = await session.scalar(select(SvgTemplateVersion).where(
        SvgTemplateVersion.template_id == source_id, SvgTemplateVersion.revision == pin["revision"],
        SvgTemplateVersion.kind == "framed", SvgTemplateVersion.digest == pin["digest"],
        SvgTemplateVersion.source_snapshot_id == UUID(payload["source_snapshot_id"]),
        *scoped(SvgTemplateVersion)))
    if version is None:
        raise ValueError("svg_template_design_improvement_source_unavailable")
    material = await load_material(session, version)
    if _frame_identity(material["package"]) != _frame_identity(package):
        raise ValueError("svg_template_design_improvement_frame_mismatch")
    return material["style_projection"]
