"""A diagram-language block in a model's outline becomes plain step text (2026-11-21).

The fixtures have the shape of the benchmark outlines whose Mermaid edge list reached the slides
(``D -->`` and ``E["승인"]`` as table cells), with generic step labels only.
"""

from __future__ import annotations

import json
import logging

from utils.outline_diagrams import diagram_block_text, plain_diagram_blocks, plain_outline_diagrams
from utils.outline_utils import parse_outline_response

# The shape of the leaked page: a table, a sentence about the rule, then the fenced flow.
MIGRATION_PAGE = (
    "## 이관 차수와 검증 절차\n"
    "| 차수 | 이관 대상 |\n| --- | --- |\n| 1차 | 기준정보 |\n| 2차 | 재고와 구매 |\n"
    "- 네 차수에 같은 절차를 적용하며, 검증 불일치율이 0.1%를 초과하면 정제로 돌아간다.\n"
    "```mermaid\n"
    "flowchart LR\n"
    '    A["추출"] --> B["정제"] --> C["적재"] --> D["검증"]\n'
    "    D -->|불일치율 0.1% 초과| B\n"
    '    D -->|불일치율 0.1% 이하| E["승인"]\n'
    "```\n"
    "\n### 위험과 대응\n- 차수별 검증 기준을 둔다."
)
MIGRATION_STEPS = (
    "1. 추출 → 2. 정제 → 3. 적재 → 4. 검증 — 불일치율 0.1% 이하 → 5. 승인\n"
    "- 4. 검증 — 불일치율 0.1% 초과 → 2. 정제\n"
)

PLAIN_PAGES = [
    "## 개요\n- 첫째 항목\n- 둘째 항목  ",
    "## 표\n| 단계 | 기간 |\n| --- | --- |\n| 분석 | 2027년 3월 |\n\n화살표 A --> B 는 본문 글자다.",
]


def _assert_no_diagram_syntax(text: str) -> None:
    for token in ("-->", "[", "]", "flowchart", "```", "mermaid", '"'):
        assert token not in text, token


def test_the_leaked_page_becomes_its_steps_with_every_branch_and_nothing_else_changes():
    converted = plain_diagram_blocks(MIGRATION_PAGE)

    before, after = MIGRATION_PAGE.split("```mermaid\n")[0], MIGRATION_PAGE.split("```\n", 1)[1]
    assert converted == before + MIGRATION_STEPS + after
    _assert_no_diagram_syntax(converted)
    # Every label and both edge conditions survive.
    for word in ("추출", "정제", "적재", "검증", "승인", "불일치율 0.1% 초과", "불일치율 0.1% 이하"):
        assert word in MIGRATION_STEPS


def test_a_parsed_model_answer_carries_steps_and_keeps_other_pages_byte_for_byte():
    answer = json.dumps({"title": "이관 계획", "slides": [
        {"content": PLAIN_PAGES[0]}, {"content": MIGRATION_PAGE}, {"content": PLAIN_PAGES[1]}]},
        ensure_ascii=False)

    outline = parse_outline_response(answer, 3)

    plain = parse_outline_response(json.dumps({"slides": [{"content": page} for page in PLAIN_PAGES]}), None)
    assert [slide.content for slide in plain.slides] == [page.rstrip() for page in PLAIN_PAGES]
    assert outline.title == "이관 계획"
    assert outline.slides[0].content == plain.slides[0].content
    assert outline.slides[2].content == plain.slides[1].content
    assert MIGRATION_STEPS in outline.slides[1].content + "\n"
    assert "-->" not in outline.slides[1].content and "flowchart" not in outline.slides[1].content


def test_an_outline_without_a_diagram_is_returned_as_the_same_object():
    outline = parse_outline_response(json.dumps({"slides": [{"content": page} for page in PLAIN_PAGES]}), None)
    assert plain_outline_diagrams(outline) is outline


def test_a_decision_node_separate_chains_and_numbered_labels_keep_their_own_wording():
    body = (
        "flowchart TD\n"
        '    A["1차: 기준정보"] --> B["2차: 재고"]\n'
        '    B --> C["3차: 회계"]\n'
        '    E["추출"] --> F["정제"]\n'
        '    F --> H{"검증: 불일치율이 0.1%를 초과하는가?"}\n'
        '    H -->|"예"| F\n'
        '    H -->|아니요| I["승인"]\n'
    )
    assert diagram_block_text("mermaid", body) == (
        "1차: 기준정보 → 2차: 재고 → 3차: 회계\n"
        "1. 추출 → 2. 정제 → 3. 검증: 불일치율이 0.1%를 초과하는가? — 아니요 → 4. 승인\n"
        "- 3. 검증: 불일치율이 0.1%를 초과하는가? — 예 → 2. 정제"
    )


def test_other_mermaid_edge_forms_subgraphs_and_bare_ids_are_read():
    body = (
        "graph LR;\n"
        "  %% a comment\n"
        "  subgraph prep [Preparation]\n"
        "    Collect([Collect data]) -- cleaned --> Clean[(Clean store)]\n"
        "  end\n"
        "  Clean -.-> Review & Archive\n"
        "  Review ==> Publish((Publish<br/>report))\n"
        "  classDef hot fill:#f00\n"
        "  style Publish fill:#0f0\n"
    )
    text = diagram_block_text("mermaid", body)
    # Steps follow the edges, not the order the lines were written in.
    assert text == (
        "1. Collect data — cleaned → 2. Clean store → 3. Review → 4. Publish report\n"
        "5. Archive\n"
        "- 2. Clean store → 5. Archive\n"
        "- Preparation: Collect data, Clean store"
    )
    _assert_no_diagram_syntax(text)


def test_steps_written_out_of_order_still_read_from_the_start():
    body = 'flowchart LR\n  B["Build"] --> C["Ship"]\n  A["Plan"] --> B\n'
    assert diagram_block_text("mermaid", body) == "1. Plan → 2. Build → 3. Ship"


def test_a_diagram_this_parser_does_not_read_keeps_its_text_without_syntax():
    sequence = (
        "sequenceDiagram\n"
        "    participant Client\n"
        "    Client->>Server: 요청 전송\n"
        "    Server-->>Client: 응답 반환\n"
    )
    assert diagram_block_text("mermaid", sequence) == (
        "- Client\n- Client → Server: 요청 전송\n- Server → Client: 응답 반환")
    dot = "digraph G {\n  rankdir=LR;\n  a -> b [label=\"승인\", color=red];\n}\n"
    assert diagram_block_text("dot", dot) == "- a → b 승인"
    broken = 'flowchart LR\n    A["추출"] --> B("정제\n'
    text = diagram_block_text("mermaid", broken)
    assert "추출" in text and "정제" in text
    _assert_no_diagram_syntax(text)


def test_an_unlabelled_or_unclosed_fence_is_judged_by_its_first_line():
    unlabelled = 'Intro\n```\ngraph TD\n  A["Plan"] --> B["Build"]\n```\nOutro'
    assert plain_diagram_blocks(unlabelled) == "Intro\n1. Plan → 2. Build\nOutro"
    unclosed = 'Intro\n```mermaid\nflowchart LR\n  A["Plan"] --> B["Build"]'
    assert plain_diagram_blocks(unclosed) == "Intro\n1. Plan → 2. Build"
    indented = '- Steps:\n  ```mermaid\n  flowchart LR\n    A["Plan"] --> B["Build"]\n  ```\n'
    assert plain_diagram_blocks(indented) == "- Steps:\n1. Plan → 2. Build\n"


def test_code_blocks_are_kept_as_written_and_only_reported(caplog):
    code_page = '## 응답 형식\n```json\n{"status": "ok", "items": [1, 2]}\n```\n\n```python\nprint("a --> b")\n```'
    text_fence = "## 메모\n```text\n그냥 글자 --> 화살표\n```"
    answer = json.dumps({"slides": [{"content": code_page}, {"content": text_fence}]}, ensure_ascii=False)

    with caplog.at_level(logging.WARNING, logger="utils.outline_diagrams"):
        outline = parse_outline_response(answer, None)

    assert [slide.content for slide in outline.slides] == [code_page, text_fence]
    assert "2 of 2 page(s) carry a fenced code block" in caplog.text


def test_the_outline_prompt_says_once_that_flows_are_written_as_steps():
    from utils.llm_calls import generate_presentation_outlines as outline_module

    rule = outline_module._PLAIN_CONTENT_RULE
    for n_slides in (None, 9):
        system = outline_module.get_messages("Source", n_slides, "Korean", verbosity="standard",
                                             instructions="흐름도와 표로 정리")[0].content
        assert system.count(rule) == 1
        assert f"branding/styling information.\n{rule}Title slide" in system
    assert "Mermaid" in rule and "numbered steps" in rule and "branch" in rule
