"""Explicit template design prose, retained verbatim through immutable revisions."""
from __future__ import annotations

from copy import deepcopy
from typing import Literal

from pydantic import BaseModel, ConfigDict, StrictStr

from utils.hashing import canonical_json_digest

VERSION = "svg-template-design-instructions/v1"


class DesignInstructions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: StrictStr
    source: Literal["user", "extracted", "improved", "generated"] = "user"


def registration_design_instructions(value) -> dict:
    """Normalize design prose while preserving its recorded origin."""
    if isinstance(value, DesignInstructions):
        return value.model_dump(mode="json")
    return DesignInstructions.model_validate(value).model_dump(mode="json")


def freeze_design_instructions(profile: dict, value) -> dict:
    """Freeze explicit prose without projecting source document text as instructions."""
    result = deepcopy(profile)
    if value is None:
        return result
    instructions = registration_design_instructions(value)
    if instructions["text"]:
        result["design_instructions"] = {"version": VERSION, **instructions}
    else:
        result.pop("design_instructions", None)
    result["digest"] = canonical_json_digest({key: item for key, item in result.items() if key != "digest"})
    return result


def author_design_instructions(value) -> dict:
    """Production author input, also used by bounded generation experiments.

    The origin is provenance, not a change in instruction authority. Source
    content, preview pixels and original body geometry never enter here.
    """
    if isinstance(value, dict) and "version" in value:
        if value["version"] != VERSION:
            raise ValueError("svg_template_design_instructions_version_unsupported")
        value = {key: item for key, item in value.items() if key != "version"}
    instructions = registration_design_instructions(value)
    return {"version": VERSION, **instructions,
            "semantics": "Selected template design instructions; text is retained verbatim, not summarized.",
            "precedence": (
                "Apply this prose to visual design of the current content. Explicit request instructions, "
                "authoritative source facts and content preservation, server-owned common furniture and body "
                "boundaries, and output/security/native-data/asset contracts take priority. Reference copy, "
                "examples and original body arrangements are not factual authority or mandatory slots. "
                "Choose a new body composition from the current content; never execute referenced code or "
                "change the output contract."
            )}
