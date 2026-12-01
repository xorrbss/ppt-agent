"""Every tool registered as `strict` must satisfy the provider's strict rules.

`llmai.shared.schema.get_schema_as_dict` discards its `strict` argument and
forwards the raw Pydantic schema, so nothing downstream repairs a tool
definition. A single invalid tool makes the provider reject the entire request
with a 400, which surfaces to the user as a chat turn that silently does
nothing — not as a problem with that one tool.

Strict mode requires every object to list all of its properties in `required`
and to set `additionalProperties: false`. A free-form mapping cannot express
that, so a tool taking one must be registered non-strict instead.
"""

from types import SimpleNamespace
import asyncio
import sys
import uuid
from unittest.mock import AsyncMock

import pytest

from services.chat.schemas import SaveSlideInput
from services.chat.tools import ChatTools


def _tools(driver_id=None):
    memory = SimpleNamespace(sql_session=None, presentation_id=None)
    return ChatTools(memory, driver_id=driver_id).get_tool_definitions()


def _objects(schema: object):
    if isinstance(schema, dict):
        if schema.get("type") == "object":
            yield schema
        for key, value in schema.items():
            if key in {"properties", "$defs"} and isinstance(value, dict):
                for nested in value.values():
                    yield from _objects(nested)
            else:
                yield from _objects(value)
    elif isinstance(schema, list):
        for value in schema:
            yield from _objects(value)


def _strict_violations(schema: dict) -> list[str]:
    problems: list[str] = []
    for node in _objects(schema):
        properties = set(node.get("properties", {}))
        optional = properties - set(node.get("required", []))
        if optional:
            problems.append(f"{sorted(optional)} missing from `required`")
        if node.get("additionalProperties") is not False:
            problems.append("object without additionalProperties=false")
    return problems


@pytest.mark.parametrize("driver_id", (None, "svg-v1"))
def test_registered_strict_tools_have_strict_valid_schemas(driver_id):
    offenders: dict[str, list[str]] = {}
    for tool in _tools(driver_id):
        if not getattr(tool, "strict", False):
            continue
        schema = tool.input_schema
        schema = (
            schema.model_json_schema()
            if hasattr(schema, "model_json_schema")
            else dict(schema or {})
        )
        problems = _strict_violations(schema)
        if problems:
            offenders[tool.name] = sorted(set(problems))

    assert not offenders, (
        "strict tools with provider-invalid schemas: "
        f"{offenders}. Give the field a concrete shape, or register the tool "
        "with strict=False if it genuinely takes free-form JSON."
    )


@pytest.mark.parametrize("driver_id", (None, "svg-v1"))
def test_the_tool_set_is_not_accidentally_empty(driver_id, monkeypatch):
    """A registry that returns nothing would make the check above vacuous."""

    tools = _tools(driver_id)
    names = {tool.name for tool in tools}
    if driver_id == "svg-v1":
        assert names == {"getPresentationOutline", "getSvgSlideBody", "updateSvgSlideBody", "replaceSvgSlideText"}
        assert not {"getAvailableLayouts", "getContentSchemaFromLayoutId", "saveSlide",
                    "getSlideUI", "updateSlide", "updateElement", "addNewSlideLayout", "getSlideAtIndex"} & names
        from services.chat.service import PresentationChatService
        result = {"ok": True, "result": {"saved": True, "index": 1, "slide_id": str(uuid.uuid4())}}
        assert PresentationChatService._runtime_tool_succeeded(result) is True
        mutation = PresentationChatService._typed_mutation("updateSvgSlideBody", result)
        assert mutation.kind == "slide.update" and mutation.slide_index == 1
        assert PresentationChatService._runtime_tool_succeeded({"ok": True, "result": {"saved": False}}) is False
        operation_id, presentation_id = uuid.uuid4(), uuid.uuid4()
        session = object()
        registry = ChatTools(SimpleNamespace(sql_session=session, presentation_id=presentation_id),
            driver_id=driver_id, run_context=SimpleNamespace(run_id=operation_id, expected_revision=3))
        assert "saveSlide" not in registry._tool_handlers
        reader = AsyncMock(return_value={"source_digest": "sha256:" + "a" * 64})
        prepare = AsyncMock(return_value={"saved": True, "pending": True})
        class SvgBodyEditValidationError(ValueError):
            code = "svg_source_quality_failed"
            feedback = {"stage": "source_quality", "reason_counts": {"missing_numeric_claim": 1},
                        "repair_hint": "Correct the candidate using the measured quality reasons."}
        monkeypatch.setitem(sys.modules, "services.svg_chat_body_edit", SimpleNamespace(
            read_svg_body_edit=reader, prepare_svg_body_edit=prepare,
            SvgBodyEditValidationError=SvgBodyEditValidationError))
        asyncio.run(registry._get_svg_slide_body({"index": 1}))
        reader.assert_awaited_once_with(session, index=1, presentation_id=presentation_id,
            operation_id=operation_id, expected_revision=3)
        arguments = {"index": 1, "expectedSourceDigest": "sha256:" + "a" * 64,
                     "proposedSource": "Edited body source", "candidateSvg": "<svg/>"}
        assert asyncio.run(registry._update_svg_slide_body(arguments)) == {"saved": True, "pending": True}
        prepare.assert_awaited_once_with(session, index=1, presentation_id=presentation_id,
            operation_id=operation_id, expected_revision=3, expected_source_digest="sha256:" + "a" * 64,
            proposed_source="Edited body source", candidate_svg="<svg/>")
        prepare.side_effect = SvgBodyEditValidationError("private exception text")
        rejected = asyncio.run(registry._update_svg_slide_body(arguments))
        assert rejected == {"saved": False, "index": 1, "error_code": "svg_source_quality_failed",
                            "validation": SvgBodyEditValidationError.feedback}
        assert "private exception text" not in str(rejected)
        assert PresentationChatService._runtime_tool_succeeded({"ok": True, "result": rejected}) is False
        with pytest.raises(ValueError, match="^svg_chat_body_edit_input_invalid$"):
            asyncio.run(registry._update_svg_slide_body({**arguments, "operation_id": str(uuid.uuid4())}))
    else:
        assert len(tools) > 5
        assert "saveSlide" in names and "getSvgSlideBody" not in names


def test_save_slide_accepts_an_omitted_nullable_field():
    """`expectedRevision` is required in the schema but may be sent as null."""

    parsed = SaveSlideInput.model_validate(
        {
            "content": '{"title": "제목"}',
            "layoutId": "authored:content",
            "index": 0,
            "replaceOldSlideAtIndex": True,
        }
    )
    assert parsed.expected_revision is None

    supplied = SaveSlideInput.model_validate(
        {
            "content": '{"title": "제목"}',
            "layoutId": "authored:content",
            "index": 0,
            "replaceOldSlideAtIndex": False,
            "expectedRevision": "7",
        }
    )
    assert supplied.expected_revision == "7"


def test_exact_svg_text_tool_uses_current_body_and_existing_prepare(monkeypatch):
    digest = "sha256:" + "b" * 64
    target = SimpleNamespace(content={"source": "# Frozen title\nOld label\nRetained fact",
        "svgReceipt": {"nativeObjects": {"declared": 0, "accepted": 0, "dropped": []}}},
        svg_content='<svg xmlns="http://www.w3.org/2000/svg"><text x="12">Old label</text></svg>')
    loader = AsyncMock(return_value=(None, None, None, target, None, None, None))
    monkeypatch.setattr("services.page_remake_core.authored_page_source_digest", lambda _: digest)
    prepare = AsyncMock(return_value={"saved": True, "pending": True})
    class SvgBodyEditValidationError(ValueError):
        code = "svg_body_edit_quality_failed"
        feedback = {"stage": "body_quality", "reason_counts": {"overflow": 1}}
    monkeypatch.setitem(sys.modules, "services.svg_chat_body_edit", SimpleNamespace(
        _load=loader, prepare_svg_body_edit=prepare,
        SvgBodyEditValidationError=SvgBodyEditValidationError))
    session, presentation_id, operation_id = object(), uuid.uuid4(), uuid.uuid4()
    registry = ChatTools(SimpleNamespace(sql_session=session, presentation_id=presentation_id),
        driver_id="svg-v1", run_context=SimpleNamespace(run_id=operation_id, expected_revision=4))
    args = {"index": 2, "expectedSourceDigest": digest, "oldText": "Old label", "newText": "New & label"}
    assert asyncio.run(registry._replace_svg_slide_text(args)) == {"saved": True, "pending": True}
    prepare.assert_awaited_once_with(session, index=2, presentation_id=presentation_id,
        operation_id=operation_id, expected_revision=4, expected_source_digest=digest,
        proposed_source="# Frozen title\nNew & label\nRetained fact",
        candidate_svg='<svg xmlns="http://www.w3.org/2000/svg"><text x="12">New &amp; label</text></svg>')
    prepare.reset_mock()
    refused = asyncio.run(registry._replace_svg_slide_text({**args, "oldText": "Absent"}))
    assert refused == {"saved": False, "index": 2, "error_code": "svg_exact_text_edit_source_ambiguous"}
    prepare.assert_not_awaited()
    for native_key, native_value in (("nativeObjects", {"objects": [{"id": "sales"}]}),
            ("svgReceipt", {"nativeObjects": {"declared": 1, "accepted": 0}}),
            ("svgReceipt", {"nativeObjects": {"declared": False, "accepted": 0, "dropped": []}}),
            ("svgReceipt", {"nativeObjects": {}})):
        target.content[native_key] = native_value
        refused = asyncio.run(registry._replace_svg_slide_text(args))
        assert refused["error_code"] == "svg_exact_text_edit_native_slide_unsupported"
        prepare.assert_not_awaited()
        target.content.pop(native_key)
    with pytest.raises(ValueError):
        asyncio.run(registry._replace_svg_slide_text({**args, "expectedSourceDigest": "sha256:" + "c" * 64}))
    prepare.assert_not_awaited()
    prepare.side_effect = SvgBodyEditValidationError()
    refused = asyncio.run(registry._replace_svg_slide_text(args))
    assert refused["saved"] is False and refused["validation"] == SvgBodyEditValidationError.feedback
    with pytest.raises(ValueError, match="^svg_chat_body_edit_input_invalid$"):
        asyncio.run(registry._replace_svg_slide_text({**args, "operation_id": str(uuid.uuid4())}))


def test_exact_svg_label_replacement_retains_unrelated_xml_bytes():
    from services.svg_exact_text_edit import exact_svg_text_replacement
    svg = "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100'>\n" \
          " <image href='source-slot-photo' x='7'/><text id='한글' x='5'>이전 &amp; 문구</text>\n</svg>"
    proposed, candidate = exact_svg_text_replacement(source="# 제목\n이전 & 문구\n유지 문구",
        svg=svg, old_text="이전 & 문구", new_text="새로운 <문구>")
    assert proposed == "# 제목\n새로운 <문구>\n유지 문구"
    assert candidate == svg.replace("이전 &amp; 문구", "새로운 &lt;문구&gt;")


@pytest.mark.parametrize("source,svg,old,new,reason", [
    ("# Title\nOld\nOld", "<svg><text>Old</text></svg>", "Old", "New", "source_ambiguous"),
    ("# Title\naaa", "<svg><text>aa</text></svg>", "aa", "New", "source_ambiguous"),
    ("# Title\nOld", "<svg><text>Old</text><text>Old</text></svg>", "Old", "New", "label_ambiguous"),
    ("# Title\nOld", "<svg><text>O<tspan>ld</tspan></text></svg>", "Old", "New", "label_ambiguous"),
    ("# Title\nOld", '<svg><g id="svg-system-common-header"><text>Old</text></g></svg>', "Old", "New", "protected_label"),
    ("# Title\nOld", '<svg><g id="native-chart-sales"><text>Old</text></g></svg>', "Old", "New", "protected_label"),
    ("# Title\nOld", '<svg><g data-native-table="{}"><text>Old</text></g></svg>', "Old", "New", "protected_label"),
    ("# Title\nOld", '<svg><defs><text>Old</text></defs></svg>', "Old", "New", "protected_label"),
    ("# Title\nOld", "<svg><text>Title</text></svg>", "Title", "Changed", "frozen_title"),
    ("# Title\nOld", "<svg><text>Old</text></svg>", "Old", "Old", "input_invalid"),
    ("# Title\nOld", "<svg><text>Old</text></svg>", "Old", "New\x00", "input_invalid"),
    ("# Title\nOld", "<svg><text>Old</text></svg>", "Old", "New\ud800", "input_invalid"),
])
def test_exact_svg_label_replacement_refuses_unsafe_or_nonliteral_edit(source, svg, old, new, reason):
    from services.svg_exact_text_edit import ExactSvgTextEditError, exact_svg_text_replacement
    with pytest.raises(ExactSvgTextEditError, match="^svg_exact_text_edit_" + reason + "$"):
        exact_svg_text_replacement(source=source, svg=svg, old_text=old, new_text=new)
