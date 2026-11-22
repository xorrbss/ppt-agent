import logging
import math
import re
from dataclasses import dataclass

import dirtyjson

from models.presentation_outline_model import PresentationOutlineModel
from utils.content_structure_policy import TABLE_REWRITE_RULE
from utils.outline_diagrams import plain_outline_diagrams

LOGGER = logging.getLogger(__name__)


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
    listed, more = _listed_pages(empty_pages)
    count = f" Return exactly {n_slides} slides." if n_slides else ""
    note = (f"The previous outline left slide(s) {listed}{more} empty.{count} Give every slide its own heading"
            " and content taken from the source. Do not write notes or explanations about the requested"
            " slide count inside a slide.")
    return f"{instructions}\n\n{note}" if instructions else note


def _listed_pages(pages: list[int]) -> tuple[str, str]:
    """One-based page numbers (at most twelve) and the count of the rest, for a retry note."""
    listed = ", ".join(str(index + 1) for index in pages[:12])
    more = "" if len(pages) <= 12 else f" and {len(pages) - 12} more"
    return listed, more


OUTLINE_PAGES_REPEATED = (
    "Failed to generate presentation outlines: most pages came back with the same text. Please try again."
)


def _page_text_key(content: str | None) -> str:
    """A page's letters and digits, case-folded: what a reader would see as its text."""
    return "".join(re.findall(r"[^\W_]+", (content or "").casefold()))


def repeated_outline_pages(outline: PresentationOutlineModel) -> list[int]:
    """Indexes of pages that repeat an earlier page's text, when such copies are half the outline or more.

    When the requested slide count conflicts with the instructions, the model has answered with a
    question about the count instead of content and then copied that question (or one filler
    line such as the deck title or a "deleted" marker) onto every other page. Two pages are copies
    only when their letters and digits are identical (Markdown marks, spacing and case aside), so
    pages that share a heading, or differ by one number, are not; and an outline is judged only
    when copies make up at least half of it, which a deck repeating an agenda or divider page
    between sections stays well below. The rule reads no words, so it holds in every language.
    """
    seen: set[str] = set()
    copies: list[int] = []
    for index, slide in enumerate(outline.slides):
        key = _page_text_key(slide.content)
        if key in seen:
            copies.append(index)
        else:
            seen.add(key)
    return copies if copies and len(copies) * 2 >= len(outline.slides) else []


def outline_repeated_pages_correction(
    instructions: str | None, repeated_pages: list[int], n_slides: int | None
) -> str:
    """Instructions for the one retry of an outline whose pages came back as copies of each other."""
    listed, more = _listed_pages(repeated_pages)
    count = f" The slide count is fixed: return exactly {n_slides} slides." if n_slides else ""
    note = (f"The previous outline repeated the text of an earlier slide on slide(s) {listed}{more} instead"
            f" of giving each slide its own content.{count} Give every slide its own heading and content"
            " taken from the source. When the instructions or the source call for a different number of"
            " slides, fit the material into the requested slides by combining or shortening the least"
            " essential parts; never write a question, a request for confirmation or a note about the"
            " slide count in place of slide content.")
    return f"{instructions}\n\n{note}" if instructions else note


OUTLINE_PAGES_ADDRESSED_TO_REQUESTER = (
    "Failed to generate presentation outlines: the outline asked about the request instead of writing"
    " slides. Check that the instructions agree with the requested slide count and try again."
)

# Pages addressed to the requester (2026-11-21). With ``n_slides=9`` and instructions asking for one
# slide per chapter of a 10-chapter source, 34 stored outlines of one request were the model talking
# to the requester: a question about the count on the cover ("요청하신 9장과 충돌합니다 ... 11장으로
# 작성해도 될까요?"), and on the other pages promises ("확인 후 ... 작성하겠습니다"), requests ("제외할
# 2개 장을 지정해 주세요") or remarks about the request. Many of those pages differ from each other, so
# ``repeated_outline_pages`` misses them. Each pattern below names one way such a page shows who it
# is addressed to; no single class decides anything, because each also occurs in real slide text
# (a rhetorical "왜 지금 바꿔야 할까요?", a proposal's "요청하신 보고서", a plan's "확정 후 작성").
_REQUESTER_PAGE_MARKERS: dict[str, tuple[str, ...]] = {
    # Asks the reader to reply, choose or confirm.
    "ask": (
        r"(알려|지정해|선택해|확인해|결정해|승인해|회신해|말씀해|답변해|정해)\s*주(세요|십시오|시면|시겠|실\s*수|시기\s*바랍)",
        r"(할|될|드릴|갈|볼|둘)까요\s*\?",
        r"원하시(면|는지|나요)",
        r"\bplease\s+(confirm|let\s+(me|us)\s+know|choose|select|specify|clarify|advise|indicate|decide)\b",
        r"\bcould\s+you\s+(confirm|clarify|choose|specify|let\s+me\s+know)\b",
        r"\blet\s+me\s+know\b",
        r"\b(would|do)\s+you\s+(like|want|prefer)\b",
        r"\b(should|shall)\s+I\b",
    ),
    # Refers to the person who made the request, or to their request.
    "requester": (
        r"요청(하신|해\s*주신|하셨)",
        r"(말씀|지시|지정)하신",
        r"주신\s*(자료|지시|조건|내용|원문|요청)",
        r"\byou\s+(requested|asked\s+for|specified)\b",
        r"\byour\s+(request|instructions?|brief|prompt)\b",
    ),
    # Talks about producing this deck: its slide count, or what the writer will write.
    "deck": (
        r"슬라이드\s*(수|개수|매수|구성|장수)",
        r"표지\s*(포함|를\s*포함해)\s*\d+\s*장",
        r"\d+\s*장(으로|을|만)\s*(작성|구성|진행|유지|만들)",
        r"(작성|구성)(할지|\s*대기|\s*보류)",
        r"(작성|구성|정리|반영|추가|포함|압축|담)(하|드리|으)?겠습니다",
        r"\b(slide\s+count|number\s+of\s+slides)\b",
        r"\b(this|the)\s+(deck|outline)\s+(will|would|can(not)?|should)\b",
        r"\bI\s*(will|would|can(not)?|'ll)\s+(write|draft|prepare|include|create|add|keep|fill)\b",
    ),
    # Withholds the content until the requester settles something.
    "deferred": (
        r"(확인|확정|승인|지정|결정|회신)\s*(후|되면|된\s*후|하시면|해\s*주시면|되는\s*대로)[^.\n]{0,40}"
        r"(작성|채우|채워|반영|구성)(하겠|할\s*예정|합니다|됩니다|드리)",
        r"(확인|확정|승인|결정)\s*(후|되면)\s*작성\s*[.。]?\s*$",
        r"작성\s*(대기|보류|예정입니다)",
        r"\b(to\s+be|will\s+be)\s+(written|completed|added|filled\s+in|provided)\s+(after|once|when)\b",
        r"\b(pending|awaiting)\s+(your\s+)?(confirmation|decision|input|approval|reply)\b",
        r"\bonce\s+you\s+(confirm|decide|choose|approve|reply)\b",
    ),
}
_REQUESTER_PAGE_PATTERNS = {
    name: tuple(re.compile(pattern, re.IGNORECASE | re.MULTILINE) for pattern in patterns)
    for name, patterns in _REQUESTER_PAGE_MARKERS.items()
}


def requester_page_markers(content: str | None) -> frozenset[str]:
    """The marker classes (``ask``, ``requester``, ``deck``, ``deferred``) a page's text shows."""
    text = content or ""
    return frozenset(name for name, patterns in _REQUESTER_PAGE_PATTERNS.items()
                     if any(pattern.search(text) for pattern in patterns))


def requester_addressed_pages(outline: PresentationOutlineModel) -> list[int]:
    """Indexes of pages written to the requester rather than the audience, when the outline is judged.

    A page is addressed to the requester when it shows at least two different marker classes
    (:data:`_REQUESTER_PAGE_MARKERS`): one class alone is ordinary slide text often enough. The
    outline is judged by structure:

    * one such page that also asks something (``ask``) is enough: a question to the requester about
      the request or the deck is never slide content, and it was the cover page of these decks;
    * otherwise such pages must make up at least half of the outline, the shape of an outline that
      discusses the request page after page; one plan page that promises a document "after the
      requirements are fixed" stays below that.

    Over the 659 non-empty outlines stored in the local database on 2026-11-21 this judged exactly
    the 34 outlines of the conflicting request (14 of them not caught as copies) and no other; no
    page of any other outline showed two classes. A broader requester class ("사용자 승인") was
    dropped because it is everyday text in software proposals.
    """
    marks = [requester_page_markers(slide.content) for slide in outline.slides]
    addressed = [index for index, mark in enumerate(marks) if len(mark) >= 2]
    if not addressed:
        return []
    asks = any("ask" in marks[index] for index in addressed)
    return addressed if asks or len(addressed) * 2 >= len(outline.slides) else []


def outline_requester_addressed_correction(
    instructions: str | None, addressed_pages: list[int], n_slides: int | None
) -> str:
    """Instructions for the one retry of an outline whose pages talk to the requester."""
    listed, more = _listed_pages(addressed_pages)
    count = (f" The slide count is fixed at {n_slides} and outranks any instruction about how sections map"
             " to slides: merge sections or split one across slides to fit." if n_slides else "")
    note = (f"The previous outline wrote to the requester instead of the audience on slide(s) {listed}{more}:"
            " questions, requests for confirmation, promises of what will be written later or remarks about"
            f" the request.{count} Nobody can answer a question here. Settle any conflict between the"
            " instructions yourself, without mentioning it, and give every slide presentation content taken"
            " from the source.")
    return f"{instructions}\n\n{note}" if instructions else note


# Absence statements (2026-11-21): the outline prompt's grounding rule ("do not go beyond the
# source") reached slides as an analyst's remark about the source on most pages of some decks
# ("... 제안서에 명시되지 않았다", "판단할 수 없다"). The prompt now says to leave such items out; this
# small pattern set only reports pages that still state an absence. It is advisory and never fails
# a deck: a source can itself say that something is undecided.
_ABSENCE_STATEMENT_PATTERNS = tuple(re.compile(pattern, re.IGNORECASE) for pattern in (
    r"(명시|제시|언급|기재)되지\s*않(았|는다|아|습)",
    r"(판단|확인|산정|추정)할\s*수\s*없",
    r"\b(is|are|was|were)\s+not\s+(stated|specified|mentioned|disclosed)\b",
    r"\b(source|document|proposal|brief)\s+does\s+not\s+(state|specify|say|mention)\b",
    r"\bcannot\s+be\s+(determined|assessed|judged)\b",
))


def outline_absence_statement_pages(outline: PresentationOutlineModel) -> list[int]:
    """Indexes of pages that state that the source lacks something (advisory only)."""
    return [index for index, slide in enumerate(outline.slides)
            if any(pattern.search(slide.content or "") for pattern in _ABSENCE_STATEMENT_PATTERNS)]


@dataclass(frozen=True)
class OutlineCollapse:
    """A freshly generated outline that came back without usable pages.

    ``correction`` is the instructions for the one retry the pipeline makes in the
    ``.outline-retry`` slot; ``detail`` is the failure when that retry collapses too.
    """

    detail: str
    correction: str


def outline_collapse(
    outline: PresentationOutlineModel, instructions: str | None, n_slides: int | None
) -> OutlineCollapse | None:
    """Why a freshly generated outline cannot become a deck, or None when its pages are usable.

    Only a model answer is judged: a stored, resumed or user-submitted outline never reaches
    this check. Empty pages are named first, since a page with no text also repeats any other;
    copies before pages addressed to the requester, since a copied question is both. An outline
    that passes is still checked for absence statements, which are only logged.
    """
    empty_pages = empty_outline_pages(outline)
    if empty_pages:
        return OutlineCollapse(
            OUTLINE_PAGES_EMPTY, outline_empty_pages_correction(instructions, empty_pages, n_slides))
    repeated_pages = repeated_outline_pages(outline)
    if repeated_pages:
        return OutlineCollapse(
            OUTLINE_PAGES_REPEATED,
            outline_repeated_pages_correction(instructions, repeated_pages, n_slides))
    addressed_pages = requester_addressed_pages(outline)
    if addressed_pages:
        return OutlineCollapse(
            OUTLINE_PAGES_ADDRESSED_TO_REQUESTER,
            outline_requester_addressed_correction(instructions, addressed_pages, n_slides))
    absence_pages = outline_absence_statement_pages(outline)
    if absence_pages:
        LOGGER.warning(
            "outline advisory: %d of %d page(s) state that the source lacks something (pages %s)",
            len(absence_pages), len(outline.slides), ", ".join(str(index + 1) for index in absence_pages))
    return None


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

    Every model answer passes here, so a diagram-language block the model
    wrote despite the prompt (``utils.outline_diagrams``) is rewritten as
    plain step text here, before the outline is judged, shown or stored;
    an outline without one is returned exactly as parsed.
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
    return plain_outline_diagrams(outline)
