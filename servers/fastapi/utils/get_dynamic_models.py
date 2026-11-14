from typing import List, Optional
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


def get_content_brief_model(verbosity: Optional[str] = None):
    """Stage A richness floor: enforce minimum section/point counts via minItems only.

    No maxItems/maxLength caps — the brief stays uncapped; depth is the goal.
    """
    if verbosity == "concise":
        min_sections, min_points, min_facts = 2, 2, 1
    elif verbosity == "text-heavy":
        min_sections, min_points, min_facts = 4, 3, 2
    else:
        min_sections, min_points, min_facts = 3, 3, 1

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
