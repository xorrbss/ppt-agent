from typing import List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field

from templates.native_ui.constants import LEGACY_PRESENTATION_VERSION


class PresentationGenerationSettings(BaseModel):
    generation_quality: Literal["fast", "premium"] = "premium"
    n_slides: int
    language: str
    tone: Optional[str] = None
    verbosity: Optional[str] = None
    instructions: Optional[str] = None
    include_table_of_contents: bool = False
    include_title_slide: bool = True
    web_search: bool = False
    mode: Optional[str] = None
    version: str = LEGACY_PRESENTATION_VERSION
    svg_design_skill_pin: Optional[dict] = Field(default=None, exclude_if=lambda v: v is None)


class PresentationGenerationInfo(BaseModel):
    prompt: str
    attachment_file_names: List[str]
    settings: PresentationGenerationSettings
    conversation_id: Optional[UUID] = None
    operation_id: Optional[UUID] = None
    first_user_message_id: Optional[UUID] = None
    previous_presentation_id: Optional[UUID] = None
    next_presentation_ids: List[UUID] = Field(default_factory=list)
    can_start_new_attempt: bool = False
