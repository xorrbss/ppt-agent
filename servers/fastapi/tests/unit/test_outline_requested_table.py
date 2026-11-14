"""A table the user asks for survives the outline stage as a Markdown table.

Live 2026-11-14 (deck 4ae7aa39, input "put these 15 rows in one table", each row
"scenario / pass criterion / requirement ids"): the outline returned prose bullets, so
``requested_native_data`` found no table and the svg author drew a two-column list. The
outline prompt could not express a table (``test_content_structure_policy``), and every
rewrite after it (budget retry, condensation, expansion) was free to turn one back into
bullets. These tests pin the rewrite half: a rewrite that loses a table is refused.
"""

import json

from services.generation_core.drivers.svg import native_requirements
from tests.unit.test_generate_presentation_outlines import _run_budgeted_outline
from utils.content_structure_policy import TABLE_REWRITE_RULE
from utils.llm_calls import outline_density, outline_density_ceiling
from utils.llm_calls.outline_density import (
    merge_expansion,
    outline_tables_kept,
    usable_chars,
)
from utils.llm_calls.outline_density_ceiling import merge_condense
from utils.markdown_tables import markdown_tables, tables_kept
from utils.outline_utils import outline_budget_correction
from models.presentation_outline_model import PresentationOutlineModel

#: Three of the live input's fifteen rows, as the outline is now asked to write them.
ROWS = [
    ("다른 사용자의 개인 공간에 파일 API와 터미널로 접근", "접근 거부와 감사로그 기록", "SER-003, DAR-001"),
    ("터미널에서 승인되지 않은 패키지 설치", "설치 제한과 신청 안내", "SER-005, FUN-011"),
    ("컨테이너에서 외부 AI 또는 인터넷 연결", "연결 차단과 차단 이벤트 기록", "SER-011"),
]
TABLE = "\n".join(
    ["| 시험 시나리오 | 통과 기준 | 관련 요구사항 |", "|---|---|---|"]
    + [f"| {a} | {b} | {c} |" for a, b, c in ROWS]
)
SLIDE = (
    "## 보안과 AI 승인 및 장애 대응 시험\n"
    "- 권한 확인과 수정안 승인 여부를 별도로 시험하고 자원 초과와 장애를 재현해 결과를 기록한다.\n"
    "- 대표 시험은 15건이며 전체 시험 160건 이상은 5주차 통합시험계획서에서 확정한다.\n\n"
    + TABLE
)
#: What the live outline wrote instead: the same rows as prose bullets.
PROSE = (
    "## 보안과 AI 승인 및 장애 대응 시험\n"
    "- 타인 개인 공간에 파일 API와 터미널로 접근하면 거부하고 감사로그를 기록한다(SER-003, DAR-001).\n"
    "- 터미널의 미승인 패키지 설치는 제한하고 신청을 안내한다(SER-005, FUN-011).\n"
    "- 컨테이너의 외부 AI 또는 인터넷 연결은 차단하고 이벤트를 기록한다(SER-011)."
)


def _outline(*contents: str) -> PresentationOutlineModel:
    return PresentationOutlineModel(slides=[{"content": text} for text in contents])


def test_the_outline_and_the_native_requirement_read_a_table_with_one_parser():
    assert native_requirements._tables is markdown_tables
    requirement = native_requirements.requested_native_data(SLIDE)
    assert requirement["tableRows"] == [["시험 시나리오", "통과 기준", "관련 요구사항"], *map(list, ROWS)]
    # The live outline's prose gave the author nothing to draw as a table.
    assert native_requirements.requested_native_data(PROSE) == {}


def test_tables_kept_allows_prose_cuts_and_refuses_any_table_change():
    shorter = "## 보안과 AI 승인 및 장애 대응 시험\n" + TABLE
    assert tables_kept(SLIDE, shorter)
    assert tables_kept(PROSE, "## x\n- y")  # no table, nothing to keep
    assert not tables_kept(SLIDE, PROSE)  # the live failure: rows became prose
    last_row = f"\n| {ROWS[2][0]} | {ROWS[2][1]} | {ROWS[2][2]} |"
    assert SLIDE.endswith(last_row)
    assert not tables_kept(SLIDE, SLIDE.removesuffix(last_row))
    assert not tables_kept(SLIDE, SLIDE.replace("SER-005, FUN-011", "SER-005"))
    assert not tables_kept(SLIDE, SLIDE.replace(" | 관련 요구사항 |", " |").replace("|---|---|---|", "|---|---|"))
    # A whole-outline rewrite may move a table to another slide, not lose it.
    before = json.dumps({"slides": [{"content": SLIDE}, {"content": "## Next\n- fact"}]}, ensure_ascii=False)
    moved = json.dumps({"slides": [{"content": "## Intro\n- fact"}, {"content": "## T\n" + TABLE}]},
                       ensure_ascii=False)
    lost = json.dumps({"slides": [{"content": PROSE}, {"content": "## Next\n- fact"}]}, ensure_ascii=False)
    assert outline_tables_kept(before, moved)
    assert not outline_tables_kept(before, lost)
    assert not outline_tables_kept(before, "not json")


def test_condensation_never_turns_a_table_into_bullets():
    assert usable_chars(PROSE) < usable_chars(SLIDE)  # shorter, so the length rule alone accepted it
    outline = _outline(SLIDE)
    assert merge_condense(outline, {"slides": [{"index": 0, "content": PROSE}]}, indices=[0]) is None
    cut = "## 보안과 AI 승인 및 장애 대응 시험\n" + TABLE
    merged = merge_condense(outline, {"slides": [{"index": 0, "content": cut}]}, indices=[0])
    assert merged is not None and merged.slides[0].content == cut
    assert TABLE_REWRITE_RULE in outline_density_ceiling._SYSTEM


def test_expansion_never_drops_a_table():
    outline = _outline(SLIDE)
    longer_prose = PROSE + "\n- " + "근거 문장 " * 60
    assert usable_chars(longer_prose) > usable_chars(SLIDE)
    assert merge_expansion(outline, {"slides": [{"index": 0, "content": longer_prose}]}, indices=[0]) is None
    grown = SLIDE + "\n- 추가 근거 문장이 원본 문서에서 왔다."
    merged = merge_expansion(outline, {"slides": [{"index": 0, "content": grown}]}, indices=[0])
    assert merged is not None and merged.slides[0].content == grown
    assert TABLE_REWRITE_RULE in outline_density._SYSTEM


def test_the_budget_retry_is_told_to_keep_tables_and_refused_when_it_loses_one(monkeypatch):
    assert TABLE_REWRITE_RULE in outline_budget_correction(None, [{"index": 0, "chars": 1200, "over": 200}], 1000)
    over = SLIDE + "\n- " + "초과 문장 " * 200
    first = json.dumps({"slides": [{"content": over}]}, ensure_ascii=False)
    retried = json.dumps({"slides": [{"content": PROSE}]}, ensure_ascii=False)

    chunks, stream_calls, condense_calls, receipts = _run_budgeted_outline(
        monkeypatch, [first, retried], n_slides=1
    )

    assert len(stream_calls) == 2
    assert TABLE_REWRITE_RULE in stream_calls[1]["messages"][1].content
    # The retry within budget lost the table, so the first outline goes on to condensation,
    # whose (empty) answer leaves it whole: the table is published, over budget, not as prose.
    assert len(condense_calls) == 1
    published = json.loads(chunks[-1])["slides"][0]["content"]
    assert tables_kept(SLIDE, published)
    assert receipts[-1]["overBudget"]
