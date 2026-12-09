"""Optional versioned design material of an owner-reviewed template."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class SvgTemplateAuthoringProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["svg-template-authoring-profile/v1"] = "svg-template-authoring-profile/v1"
    instruction: str = Field(min_length=1, max_length=262144)
    governing: Literal["original-only", "grounded-body"] = "original-only"
