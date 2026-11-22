from typing import List, NamedTuple, Optional
from pydantic import Field
from models.content_brief_model import BriefSection, ContentBrief
from models.presentation_outline_model import (
    PresentationOutlineModel,
    SlideOutlineModel,
)


#: Schema-enforced minimum slide-text length. A schema bound is a decoder's
#: hard limit, and neither end of it can be honest:
#:
#: - A floor above what a page honestly says leaves the model unable to close
#:   the string on its own text, so it pads -- with whitespace at a 300 floor
#:   (2026-08-19), with a "페이지: N" line and 600-700 zero-width spaces at a 150
#:   floor (2026-09-05). The floor is therefore nominal: one character, the
#:   slide must exist.
#: - A ceiling makes the decoder close the string wherever it reaches it. Six
#:   of six live decks (2026-11) had slide text cut mid-sentence at exactly the
#:   1000-character cap, once inside a token. The schema carries no upper bound;
#:   the per-slide budget is stated in the prompt and checked after the outline
#:   is collected (``outline_canvas_budget.outline_content_budget``).
OUTLINE_CONTENT_MIN_LENGTH = 1


def outline_model(n_slides: Optional[int]):
    """The outline response schema: a nominal content floor, slide count optional.

    ``n_slides`` given fixes the slide list to exactly that count. ``None``
    leaves the slide count unconstrained -- the model picks it. Slide content
    has no schema upper bound (see ``OUTLINE_CONTENT_MIN_LENGTH``).
    """

    # Class names match the pre-canvas-budget names (SlideOutlineModelWithNSlides /
    # PresentationOutlineModelWithNSlides) so ``$defs`` keys in the generated
    # JSON schema stay stable for existing callers/tests, even though ``n_slides``
    # may now be ``None``.
    class SlideOutlineModelWithNSlides(SlideOutlineModel):
        content: str = Field(
            description="Markdown content for each slide",
            min_length=OUTLINE_CONTENT_MIN_LENGTH,
        )

    if n_slides is None:
        class PresentationOutlineModelWithNSlides(PresentationOutlineModel):
            slides: List[SlideOutlineModelWithNSlides] = Field(
                description="List of slide outlines",
            )
    else:
        class PresentationOutlineModelWithNSlides(PresentationOutlineModel):
            slides: List[SlideOutlineModelWithNSlides] = Field(
                description="List of slide outlines",
                min_length=n_slides,
                max_length=n_slides,
            )

    return PresentationOutlineModelWithNSlides


def get_presentation_outline_model_with_n_slides(n_slides: int):
    return outline_model(n_slides)


class ContentBriefFloors(NamedTuple):
    """Minimum item counts of one content brief: the schema's minItems and the prompt's counts."""

    sections: int
    key_points: int
    facts_figures: int


def content_brief_floors(verbosity: Optional[str] = None) -> ContentBriefFloors:
    """The brief's richness floor for a verbosity.

    The response schema enforces it (``get_content_brief_model``) and the brief
    prompt states it (``generate_content_brief.get_system_prompt``), so the two
    cannot drift apart.
    """
    if verbosity == "concise":
        return ContentBriefFloors(sections=2, key_points=2, facts_figures=1)
    if verbosity == "text-heavy":
        return ContentBriefFloors(sections=4, key_points=3, facts_figures=2)
    return ContentBriefFloors(sections=3, key_points=3, facts_figures=1)


def get_content_brief_model(verbosity: Optional[str] = None):
    """Stage A richness floor: enforce minimum section/point counts via minItems only.

    No maxItems/maxLength caps — the brief stays uncapped; depth is the goal.
    """
    min_sections, min_points, min_facts = content_brief_floors(verbosity)

    class BriefSectionWithFloor(BriefSection):
        key_points: List[str] = Field(
            description="Substantive claims/insights, each a full sentence",
            min_length=min_points,
        )
        facts_figures: List[str] = Field(
            description="Concrete facts: stats, dates, named examples",
            min_length=min_facts,
        )

    class ContentBriefWithFloor(ContentBrief):
        sections: List[BriefSectionWithFloor] = Field(
            description="Logically ordered coverage of the topic",
            min_length=min_sections,
        )

    return ContentBriefWithFloor
