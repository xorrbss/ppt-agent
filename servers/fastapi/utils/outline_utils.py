import math
import re

import dirtyjson

from models.presentation_outline_model import PresentationOutlineModel
from utils.content_structure_policy import TABLE_REWRITE_RULE


HEADING_PATTERN = re.compile(r"^\s{0,3}#+\s*(.+)$", re.MULTILINE)


def explicit_outline_title(content: str) -> str | None:
    """Reuse a single meaningful Markdown headline, never a body excerpt."""
    headings = HEADING_PATTERN.findall(content or "")
    if not headings:
        return None
    # Subheadings are body structure. Multiple headings at the first heading's
    # level leave several possible display titles, so do not choose one.
    matches = list(re.finditer(r"^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$", content or "", re.MULTILINE))
    if not matches:
        return None
    level = len(matches[0].group(1))
    candidates = [match.group(2).strip() for match in matches if len(match.group(1)) <= level]
    if len(candidates) != 1:
        return None
    title = candidates[0]
    if re.fullmatch(r"(?:(?:slide|page|슬라이드|페이지)\s*)?\d+[\s.:)\-]*", title, re.IGNORECASE):
        return None
    if re.fullmatch(
        r"(?:원본|original|source)\s*(?:(?:page|slide|페이지|슬라이드)\s*)?"
        r"\d+(?:\s*/\s*\d+)?\s*(?:page|slide|페이지|슬라이드)?[\s.:)\-]*",
        title,
        re.IGNORECASE,
    ):
        return None
    if not re.search(r"[A-Za-z가-힣\u3400-\u9fff]", title):
        return None
    return title


def clean_deck_title(value: object) -> str | None:
    """A deck title as one plain line of at most 80 characters, or None."""
    if not isinstance(value, str):
        return None
    text = " ".join(value.replace("#", " ").split())
    return text[:80].strip() or None


def get_presentation_title_from_presentation_outline(
    presentation_outline: PresentationOutlineModel,
) -> str:
    if not presentation_outline.slides:
        return "Untitled Presentation"

    first_content = presentation_outline.slides[0].content or ""

    if re.match(r"^\s*#{1,6}\s*Page\s+\d+\b", first_content):
        first_content = re.sub(
            r"^\s*#{1,6}\s*Page\s+\d+\b[\s,:\-]*",
            "",
            first_content,
            count=1,
        )

    return (
        first_content[:100]
        .replace("#", "")
        .replace("/", "")
        .replace("\\", "")
        .replace("\n", " ")
    )


def get_no_of_outlines_to_generate_for_n_slides(
    *,
    n_slides: int,
    toc: bool,
    title_slide: bool,
) -> int:
    if toc:
        n_toc_1 = math.ceil(((n_slides - 1) if title_slide else n_slides) / 10)
        n_toc_2 = math.ceil((n_slides - n_toc_1) / 10)

        return n_slides - n_toc_2

    else:
        return n_slides



OUTLINE_PARSE_FAILED = "Failed to generate presentation outlines. Please try again."
OUTLINE_SLIDE_COUNT_SHORT = (
    "Failed to generate presentation outlines with requested "
    "number of slides. Please try again."
)


OUTLINE_PAGES_EMPTY = (
    "Failed to generate presentation outlines: some pages came back without any text. Please try again."
)


def empty_outline_pages(outline: PresentationOutlineModel) -> list[int]:
    """Indexes of outline pages that hold no text at all (only heading marks and blanks).

    A page like ``##`` is not a short or odd page but a collapsed model answer; the template
    preflight would only notice it later as a page without a title, after the deck was set up.
    """
    return [index for index, slide in enumerate(outline.slides)
            if not re.search(r"[^\W_]", slide.content or "")]


def outline_empty_pages_correction(instructions: str | None, empty_pages: list[int], n_slides: int | None) -> str:
    """Instructions for the one retry of an outline with pages that came back empty."""
    listed = ", ".join(str(index + 1) for index in empty_pages[:12])
    more = "" if len(empty_pages) <= 12 else f" and {len(empty_pages) - 12} more"
    count = f" Return exactly {n_slides} slides." if n_slides else ""
    note = (f"The previous outline left slide(s) {listed}{more} empty.{count} Give every slide its own heading"
            " and content taken from the source. Do not write notes or explanations about the requested"
            " slide count inside a slide.")
    return f"{instructions}\n\n{note}" if instructions else note


class OutlineResponseError(ValueError):
    """The outline model's streamed answer could not become the requested outline.

    ``detail`` is the user-facing message; ``cause`` is the parse error, if any.
    """

    def __init__(self, detail: str, cause: Exception | None = None) -> None:
        super().__init__(detail)
        self.detail = detail
        self.cause = cause


def outline_count_correction(instructions: str | None, n_slides: int | None, previous: str) -> str:
    """Instructions for the one retry of an outline that came back short."""
    try:
        returned = len(dict(dirtyjson.loads(previous)).get("slides") or ())
    except Exception:
        returned = 0
    note = (f"The previous outline returned {returned} slides. Return exactly {n_slides} slides: keep every"
            " topic the content lists and give each its own slide; do not merge or drop topics.")
    return f"{instructions}\n\n{note}" if instructions else note


def outline_budget_correction(
    instructions: str | None, overages: list[dict[str, int]], budget: int
) -> str:
    """Instructions for the one retry of an outline with a slide over its content budget.

    ``overages`` is ``outline_density.content_budget_overages``: each slide
    that went over, with its usable characters and the excess, so the model is
    told exactly which slides to shorten and by how much.
    """
    listed = "; ".join(
        f"slide {entry['index'] + 1} has {entry['chars']} characters ({entry['over']} over)"
        for entry in overages
    )
    note = (f"The previous outline went over the limit of {budget} characters per slide: {listed}."
            f" Return the whole outline again with every slide at most {budget} characters: shorten"
            " those slides by dropping their least load-bearing bullets, keep the facts of every"
            f" other slide, and never stop a bullet mid-sentence. {TABLE_REWRITE_RULE}")
    return f"{instructions}\n\n{note}" if instructions else note


def parse_outline_response(
    text: str, n_slides_to_generate: int | None
) -> PresentationOutlineModel:
    """Parse a streamed outline answer and fit it to the requested slide count.

    Shared by the SSE outline endpoint and the generation pipeline. Only
    undershooting is fatal: overshooting by a slide or two is common and
    recoverable, so the first ``n_slides_to_generate`` slides are kept.
    """
    try:
        payload = dict(dirtyjson.loads(text))
    except Exception as error:
        raise OutlineResponseError(OUTLINE_PARSE_FAILED, error) from error
    outline = PresentationOutlineModel(**payload)
    if n_slides_to_generate is not None:
        if len(outline.slides) < n_slides_to_generate:
            raise OutlineResponseError(OUTLINE_SLIDE_COUNT_SHORT)
        outline.slides = outline.slides[:n_slides_to_generate]
    return outline
