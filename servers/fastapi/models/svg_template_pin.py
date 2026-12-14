"""Wire identity shared by the template API and frozen Studio source jobs."""

from pydantic import BaseModel, ConfigDict, Field


class TemplatePin(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    template_id: str = Field(alias="templateId", min_length=1, max_length=255)
    revision: int = Field(ge=1)
    digest: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
