"""LOCAL design review requests carry a review projection of each source unit.

The raw unit JSON stays in the review context, where it binds every review
input digest; only the request text sent to the reviewer is projected.
"""

import json
import logging
from copy import deepcopy

from services.generation_core.drivers.svg import quality as deck_quality
from services.generation_core.quality import vision_advisory_prompt as prompt
from services.generation_core.quality.source_review_projection import (
    LOCAL_SOURCE_PROJECTION_REVISION,
    LOCAL_SOURCE_PROJECTION_RULES,
    local_source_review_context,
    project_source_unit,
)

DIGEST = "sha256:" + "a" * 64
ASSET_DIGEST = "b" * 64


def _style(start, text, size=14.0):
    return dict(sizePt=size, bold=True, italic=False, color="#173A63", fontFamily="Noto Sans KR",
                sourceParagraphIndex=0, sourceRunIndex=0, sourceFlatRunIndex=0,
                textStart=start, textEnd=start + len(text))


def _paragraph(text, *, index=0, start=0, bullet=False, level=0, kind=None, char=None):
    return dict(runs=[text] if text else [], text=text, bullet=bullet, bulletKind=kind, bulletChar=char,
                bulletAutoNumType=None, bulletStartAt=None, bulletFontFamily=None, bulletFontFollowsText=False,
                bulletImageDataUri=None, bulletImageDigest=None, bulletImageRelationshipId=None, level=level,
                runStyles=[_style(start, text)] if text else [], sourceParagraphIndex=index, textStart=start,
                textEnd=start + len(text), alignment="l", marginLeftEmu=0, indentEmu=None, spaceBeforePt=None,
                spaceBeforePct=None, spaceAfterPt=None, spaceAfterPct=None, lineSpacingPct=None,
                lineSpacingPt=None)


def _geometry(block_id):
    return dict(x=1, y=2, cx=300, cy=400, source="slide", sources={key: "slide" for key in ("x", "y", "cx", "cy")},
                sourceBlockId=block_id)


_LAYOUT = dict(marginLeftEmu=0, marginRightEmu=0, marginTopEmu=0, marginBottomEmu=0, anchor="t", wrap="none",
               vertical="horz", rotationDegrees=None, upright=False, autoFit="shape", fontScalePct=None,
               lineSpaceReductionPct=None)


def _text_payload(paragraphs, block_id, **extra):
    text = "\n".join(paragraph["text"] for paragraph in paragraphs)
    runs = []
    for ordinal, paragraph in enumerate(paragraphs):
        runs.extend(paragraph["runs"])
        if ordinal < len(paragraphs) - 1:
            runs.append("\n")
    return dict(text=text, paragraphs=paragraphs, runs=runs, shapeId="3", sourceSlideIndex=0, sourceShapeIndex=1,
                shapeName="TextBox 3", geometry=_geometry(block_id),
                runStyles=[_style(0, run) for run in runs], dominantSizePt=14.0, textBody=dict(_LAYOUT),
                placeholderType=None, placeholderIdx=None, **extra)


def _cell(row, column, text, **merge):
    paragraph = _paragraph(text)
    return dict(row=row, column=column, sourceCellId=f"table:row:{row}:column:{column}", text=text,
                paragraphs=[paragraph], runs=paragraph["runs"], runStyles=paragraph["runStyles"],
                textBody=dict(_LAYOUT), gridSpan=merge.pop("gridSpan", 1), rowSpan=1,
                hMerge=merge.pop("hMerge", False), vMerge=False, **merge)


def _block(block_id, kind, role, order, payload, projection=None):
    return dict(source_block_id=block_id, kind=kind, semantic_role=role, order=order, payload=payload,
                comparison_projection=projection, content_digest=DIGEST, native_candidate=True,
                fallback_asset_id=None)


def _unit():
    plain = [_paragraph("04 · DevAX 를 써야 하는 이유")]
    bullets = [_paragraph("개발이 쉽고 빠르다"),
               _paragraph("모듈을 임포트해 결합합니다.", index=1, start=11, bullet=True, level=1, kind="char", char="•")]
    rows = [[_cell(0, 0, "구분", gridSpan=2, mergeOrigin=dict(row=0, column=0)),
             _cell(0, 1, "", hMerge=True, mergeOrigin=dict(row=0, column=0), mergeCovered=True)],
            [_cell(1, 0, "합계"), _cell(1, 1, "17.50억원")]]
    nfc = {"unicodeForm": "NFC", "lineEnding": "LF"}
    return dict(source_unit_id="source-slide:4", source_index=3, blocks=[
        _block("source-slide:4:shape:2", "shape", "shape", 0, dict(shapeId="2", sourceSlideIndex=3,
            sourceShapeIndex=0, shapeName="Rectangle 2", preset="rect", geometry=_geometry("s2"))),
        _block("source-slide:4:text:3", "text", "title", 1, _text_payload(plain, "t3"), nfc),
        _block("source-slide:4:text:4", "text", "body", 2, _text_payload(bullets, "t4"), nfc),
        _block("source-slide:4:table:5", "table", "table", 3, dict(rows=rows,
            cells=[[cell["text"] for cell in row] for row in rows],
            mergedCells=[dict(row=0, column=0, rowSpan=1, columnSpan=2)], columnWidthsEmu=[100, 200],
            rowHeightsEmu=[30, 40], shapeId="5", sourceSlideIndex=3, sourceShapeIndex=3,
            geometry=_geometry("t5"))),
        _block("source-slide:4:chart:6", "chart", "chart", 4, dict(values=["2025", "9.25"], formulas=["Sheet1!$A$2"],
            sourcePart="ppt/charts/chart1.xml", categories=["2025", "2026"],
            series=[dict(name="실적", values=[9.25, 17.5])], chartType="column",
            nativeSource=dict(version="pptx-native-chart-facts/v1", chartDigest=DIGEST, title="연도별 매출",
                grouping="clustered", axes=[dict(kind="valAx", title="억원", id="1", crossAxisId="2",
                    orientation=None, minimum=None, maximum="20", majorUnit=None, minorUnit=None, crosses=None,
                    crossesAt=None, logBase=None, displayUnits=None, customUnits=None, numberFormat="0.0")],
                seriesIdentity=[dict(index="0", order="0")], workbook=None, unsupported=[]),
            shapeId="6", sourceSlideIndex=3, sourceShapeIndex=4, geometry=_geometry("c6"))),
        _block("source-slide:4:image:7", "image", "image", 5, dict(shapeId="7", sourceSlideIndex=3,
            sourceShapeIndex=5, assetId="scma_" + ASSET_DIGEST, contentDigest="sha256:" + ASSET_DIGEST,
            sizeBytes=2020, occurrence=2, geometry=_geometry("i7"),
            crop=dict(left=0.0, top=0.0, right=0.0, bottom=0.0), colorTransforms=[], altText="공정 사진",
            placeholderType=None, placeholderIdx=None)),
        _block("source-slide:4:shape:8", "shape", "connector", 6, dict(shapeId="8", sourceSlideIndex=3,
            sourceShapeIndex=6, stCxn={"id": "3", "idx": "1"}, endCxn={"id": "5", "idx": "3"},
            tailEnd={"type": "triangle"}, shapeName="Connector 8", preset="straightConnector1",
            geometry=_geometry("s8"))),
        _block("source-slide:4:shape:9", "shape", "shape", 7, dict(shapeId="9", sourceSlideIndex=3,
            sourceShapeIndex=7, shapeName="Freeform 9", preset=None,
            customGeometry={"commands": [["M", 0, 0], ["L", 1, 1]]}, geometry=_geometry("s9"))),
        _block("source-slide:4:source_note:3", "source_note", "body", 0, {
            **_text_payload([_paragraph("발표 노트: VAT 포함")], "n3"), "geometry": {}}, nfc),
    ])


def _content():
    return json.dumps(_unit(), ensure_ascii=False)


def test_the_projection_keeps_every_source_fact_and_relation():
    raw = _content()
    unit = project_source_unit(raw)
    blocks = unit["blocks"]
    assert unit["source_unit_id"] == "source-slide:4" and unit["source_index"] == 3
    assert [(block["source_block_id"], block["kind"], block["semantic_role"], block["order"]) for block in blocks] == [
        (block["source_block_id"], block["kind"], block["semantic_role"], block["order"])
        for block in _unit()["blocks"]]
    assert blocks[0]["payload"] == {"preset": "rect"}
    assert blocks[1]["payload"] == {"text": "04 · DevAX 를 써야 하는 이유"}
    assert blocks[2]["payload"] == {"paragraphs": [
        {"text": "개발이 쉽고 빠르다"},
        {"text": "모듈을 임포트해 결합합니다.", "bullet": True, "bulletKind": "char", "bulletChar": "•", "level": 1}]}
    table = blocks[3]["payload"]
    assert table["cells"] == [["구분", ""], ["합계", "17.50억원"]]
    assert table["mergedCells"] == [dict(row=0, column=0, rowSpan=1, columnSpan=2)]
    assert table["cellDetails"] == [
        {"row": 0, "column": 0, "gridSpan": 2},
        {"row": 0, "column": 1, "hMerge": True, "mergeOrigin": {"row": 0, "column": 0}, "mergeCovered": True}]
    chart = blocks[4]["payload"]
    assert chart == {"categories": ["2025", "2026"], "series": [{"name": "실적", "values": [9.25, 17.5]}],
        "chartType": "column", "nativeSource": {"title": "연도별 매출", "grouping": "clustered",
            "axes": [{"kind": "valAx", "title": "억원", "maximum": "20", "numberFormat": "0.0"}]}}
    assert blocks[5]["payload"] == {"assetId": "scma_" + ASSET_DIGEST, "occurrence": 2, "altText": "공정 사진"}
    assert blocks[6]["payload"] == {"stCxn": {"id": "3", "idx": "1"}, "endCxn": {"id": "5", "idx": "3"},
                                    "tailEnd": {"type": "triangle"}, "preset": "straightConnector1"}
    assert blocks[7]["payload"] == {"customGeometry": True}
    assert blocks[8]["payload"] == {"text": "발표 노트: VAT 포함"}
    # Producer hashes, flags and the trivial text normalization descriptor go.
    assert all(set(block) == {"source_block_id", "kind", "semantic_role", "order", "payload"} for block in blocks)
    sent = json.dumps(unit, ensure_ascii=False)
    for noise in ("runStyles", "textBody", "geometry", "fontFamily", "Emu", "shapeName", "textStart",
                  "sourceCellId", "content_digest", "formulas", "sizeBytes", "crop", '"runs"'):
        assert noise not in sent
    assert len(sent) * 4 < len(raw)


def test_the_projection_is_deterministic_and_never_mutates_its_input():
    raw = _content()
    before = deepcopy(raw)
    first, second = project_source_unit(raw), project_source_unit(raw)
    assert raw == before and first == second
    assert json.dumps(first, ensure_ascii=False) == json.dumps(second, ensure_ascii=False)


def test_unknown_fields_and_unknown_shapes_are_kept_verbatim():
    unit = _unit()
    unit["blocks"][1]["payload"]["futureSemanticFact"] = {"dependsOn": "source-slide:4:chart:6"}
    unit["blocks"][1]["payload"]["geometry"] = {"semantic": "not the producer's frame"}
    unit["blocks"][1]["payload"]["runStyles"] = [{"semanticEmphasis": "keep"}]
    unit["blocks"][3]["payload"]["columnWidthsEmu"] = "source relationship"
    unit["blocks"][5]["payload"]["placeholderType"] = "pic"
    unit["blocks"][2]["comparison_projection"] = {"relation": "parallel", "with": "source-slide:4:text:3"}
    projected = project_source_unit(json.dumps(unit, ensure_ascii=False))
    text = projected["blocks"][1]["payload"]
    assert text["futureSemanticFact"] == {"dependsOn": "source-slide:4:chart:6"}
    assert text["geometry"] == {"semantic": "not the producer's frame"}
    assert text["runStyles"] == [{"semanticEmphasis": "keep"}]
    assert projected["blocks"][3]["payload"]["columnWidthsEmu"] == "source relationship"
    assert projected["blocks"][5]["payload"]["placeholderType"] == "pic"
    assert projected["blocks"][2]["comparison_projection"] == {"relation": "parallel", "with": "source-slide:4:text:3"}


def test_content_that_is_not_a_source_unit_is_returned_unchanged():
    unknown_kind = _unit()
    unknown_kind["blocks"][0]["kind"] = "future-kind"
    for content in ("# 슬라이드 제목\n- 요점", "{not json", json.dumps({"blocks": "x"}),
                    json.dumps(unknown_kind, ensure_ascii=False), None, {"blocks": []}):
        assert project_source_unit(content) is content


def _local_context(**extra):
    pages = [dict(index=index, content=_content(), sourceNativeRequirements=None, referenceRoles=["content"],
                  preservation={"contract_version": "svg-source-preservation/v1"}, visualIntent={"page_role": "x"})
             for index in range(2)]
    return {**dict(policy={"version": 2}, reviewScope="local", style={"style_id": "s"}, examples=[],
                   exampleDigests=[], priorCandidates={}, pages=pages, roles=["content", "content"],
                   globalPageIndices=[0, 1], deckComplete=False, composition={}, mandatoryEvidence=[True, True]),
            **extra}


def _sent(messages):
    return json.loads(messages[1].content[0].text)


def test_a_local_baseline_request_sends_the_projection_and_says_what_was_omitted():
    context = _local_context()
    before = deepcopy(context)
    messages = prompt.build_advisory_messages(b"", slide_count=2, required=True, pngs=[b"png"] * 2,
                                              design_context=context)
    sent = _sent(messages)
    assert context == before  # The digest-bound context keeps its raw units.
    assert [page["content"] for page in sent["pages"]] == [project_source_unit(_content())] * 2
    assert sent["sourceContentProjection"] == LOCAL_SOURCE_PROJECTION_REVISION
    assert LOCAL_SOURCE_PROJECTION_RULES in messages[0].content
    # Connector attachment IDs survive the request's own metadata filter.
    assert sent["pages"][0]["content"]["blocks"][6]["payload"]["stCxn"] == {"id": "3", "idx": "1"}
    assert sent["pages"][0]["preservation"] == context["pages"][0]["preservation"]


def test_a_local_request_before_the_baseline_policy_is_projected_too():
    context = _local_context(policy=None)
    messages = prompt.build_advisory_messages(b"", slide_count=2, required=True, pngs=[b"png"] * 2,
                                              design_context=context)
    sent = json.loads(messages[1].content[0].text.removeprefix("Chosen design and source context: "))
    assert [page["content"] for page in sent["pages"]] == [project_source_unit(_content())] * 2
    assert LOCAL_SOURCE_PROJECTION_RULES in messages[0].content


def test_full_global_and_edited_scopes_keep_their_existing_content():
    for scope in ("full", "global", "edited"):
        context = _local_context(reviewScope=scope)
        assert local_source_review_context(context) is context
    full = _local_context(reviewScope="full")
    messages = prompt.build_advisory_messages(b"", slide_count=2, required=True, pngs=[b"png"] * 2,
                                              design_context=full)
    assert [page["content"] for page in _sent(messages)["pages"]] == [_content()] * 2
    assert LOCAL_SOURCE_PROJECTION_RULES not in messages[0].content
    # An edited review's embedded local part is not a standalone LOCAL request.
    embedded = prompt._design_review_messages(slide_count=2, pngs=[b"png"] * 2,
        design_context=_local_context(policy=None), standalone_local=False)
    text = embedded[1].content[0].text.removeprefix("Chosen design and source context: ")
    assert [page["content"] for page in json.loads(text)["pages"]] == [_content()] * 2


def test_local_groups_and_their_input_digests_keep_the_raw_units():
    context = _local_context()
    group = deck_quality._local_group_context(context, [1], False)
    assert group["pages"][0]["content"] == _content() and "sourceContentProjection" not in group
    digest = deck_quality._group_review_input_digest(group, [b"png"], 0, 0, [1])
    assert digest == deck_quality._group_review_input_digest(deepcopy(group), [b"png"], 0, 0, [1])
    raw_changed = deepcopy(group)
    raw_changed["pages"][0]["content"] = raw_changed["pages"][0]["content"].replace('"sizePt": 14.0',
                                                                                     '"sizePt": 15.0')
    assert raw_changed["pages"][0]["content"] != group["pages"][0]["content"]
    assert digest != deck_quality._group_review_input_digest(raw_changed, [b"png"], 0, 0, [1])


def test_the_size_log_reports_the_projected_local_content(caplog):
    context = _local_context()
    messages = prompt.build_advisory_messages(b"", slide_count=2, required=True, pngs=[b"png"] * 2,
                                              design_context=context)
    with caplog.at_level(logging.INFO, logger=prompt.LOGGER.name):
        prompt._log_review_request(messages, context)
    line = next(record.getMessage() for record in caplog.records if "review_request" in record.getMessage())
    projected_pages = len(json.dumps(_sent(messages)["pages"], ensure_ascii=False, separators=(",", ":")))
    assert f"'pages': {projected_pages}" in line
