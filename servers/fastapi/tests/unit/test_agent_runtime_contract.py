from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
import uuid

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from models.conversation import (
    AgentRunItem,
    ConversationMessageCreateRequest,
    PresentationRevision,
)
from services.agent_runtime import (
    BoundedCheckpointEventSink,
    OperationArtifactScope,
    RunContext,
    RuntimeEventFenceLost,
    TransientRunEventBroadcaster,
)
from services.chat.memory_layer import PresentationChatMemoryLayer
from services.chat.service import PresentationChatService
from services.chat_operation_timing import (
    attach_chat_timing,
    chat_operation_timing_scope,
    observe_chat_timing,
)
from services.conversation_event_contract import (
    ConversationEventType,
    EventDurability,
    build_conversation_event,
)
from services.workspace_chat_operation_handler import _default_chat_service_factory


class _PresentationSession:
    def __init__(self, generation_mode: str) -> None:
        self.presentation = SimpleNamespace(
            generation_mode=generation_mode,
            # The stored deck has to resolve a profile; the service reads it
            # before it builds anything, and a deck with no identity is one of
            # the retired React-template formats this fork no longer ships.
            mode="svg",
            version="v1-standard",
            theme={"mode": "svg"},
            deck_plan=None,
            community_design_ids=None,
            profile_driver_id=None,
            profile_schema_version=None,
        )

    async def get(self, _model, _identifier):
        return self.presentation


def test_real_default_factory_uses_db_capability_and_tool_registry(
    monkeypatch,
    tmp_path: Path,
):
    """A caller-supplied generation mode must not steer the service.

    The two-registry world this used to parametrise is gone: ``generation_mode``
    accepts one value, ``presentation_type`` is a server constant, and
    ``getSmartPresentationContext`` no longer exists. What still has to hold is
    that the stored deck, not the run context, decides what the service sees.
    """

    async def scenario() -> None:
        presentation_id = uuid.uuid4()
        conversation_id = uuid.uuid4()
        session = _PresentationSession("standard")
        monkeypatch.setattr(
            PresentationChatMemoryLayer,
            "retrieve_context",
            AsyncMock(return_value=""),
        )
        service = _default_chat_service_factory(
            sql_session=session,
            presentation_id=presentation_id,
            conversation_id=conversation_id,
            artifact_directory=str(tmp_path),
        )
        assert isinstance(service, PresentationChatService)
        service._conversation_store.retrieve_semantic_context = AsyncMock(
            return_value=""
        )
        context = RunContext(
            run_id=uuid.uuid4(),
            presentation_id=presentation_id,
            conversation_id=conversation_id,
            user_message="inspect",
            expected_revision=3,
            generation_mode="smart",  # spoofed; the stored deck wins  # type: ignore[arg-type]
            artifact_scope=OperationArtifactScope(tmp_path),
        )

        await service._prepare_turn_context(
            "inspect", canonical_history=(), run_context=context
        )

        assert service._memory is not None
        assert service._memory.presentation_type == "standard"
        assert service._memory._images_directory() == str(tmp_path)
        assert service._tools is not None
        names = {tool.name for tool in service._tools.get_tool_definitions()}
        assert "getPresentationOutline" in names
        assert "getSmartPresentationContext" not in names

    asyncio.run(scenario())


def test_event_sink_splits_live_delta_from_durable_checkpoint():
    async def scenario() -> None:
        conversation_id = uuid.uuid4()
        run_id = uuid.uuid4()
        message_id = uuid.uuid4()
        durable: list[tuple[str, dict[str, object]]] = []
        transient = TransientRunEventBroadcaster()

        async def writer(event_type: str, payload: dict[str, object]) -> bool:
            durable.append((event_type, payload))
            return True

        sink = BoundedCheckpointEventSink(
            conversation_id=conversation_id,
            run_id=run_id,
            message_id=message_id,
            durable_writer=writer,
            transient=transient,
            checkpoint_every_chars=5,
        )
        pending = asyncio.create_task(
            transient.next_event(
                conversation_id=conversation_id,
                after_checkpoint="9",
            )
        )
        await asyncio.sleep(0)
        await sink.assistant_delta("hello")
        live = await asyncio.wait_for(pending, timeout=1)
        await sink.finalize("hello")

        assert live.type == ConversationEventType.ASSISTANT_DELTA
        assert live.durability == EventDurability.TRANSIENT
        assert live.cursor is None
        assert live.data == {"delta": "hello"}
        checkpoints = [
            payload
            for event_type, payload in durable
            if event_type == ConversationEventType.ASSISTANT_CHECKPOINT.value
        ]
        assert checkpoints[-1]["assistant_text"] == "hello"
        assert checkpoints[-1]["message_id"] == str(message_id)
        assert all("provider" not in str(payload).lower() for payload in checkpoints)

    asyncio.run(scenario())


def test_transient_conversation_events_fan_out_without_replay_buffering():
    async def scenario() -> None:
        broadcaster = TransientRunEventBroadcaster()
        conversation_id = uuid.uuid4()
        run_id = uuid.uuid4()
        event = build_conversation_event(
            event_id="live:1",
            event_type=ConversationEventType.ASSISTANT_DELTA,
            conversation_id=conversation_id,
            run_id=run_id,
            message_id=uuid.uuid4(),
            data={"delta": "live"},
        )
        first = asyncio.create_task(
            broadcaster.next_event(
                conversation_id=conversation_id, after_checkpoint="3"
            )
        )
        second = asyncio.create_task(
            broadcaster.next_event(
                conversation_id=conversation_id, after_checkpoint="3"
            )
        )
        await asyncio.sleep(0)
        await broadcaster.publish(event)
        assert await asyncio.wait_for(first, timeout=1) is event
        assert await asyncio.wait_for(second, timeout=1) is event

        # No active waiter means a transient token is dropped, not replayed to
        # a later SSE connection after its durable checkpoint recovery.
        await broadcaster.publish(event)
        stale_waiter = asyncio.create_task(
            broadcaster.next_event(
                conversation_id=conversation_id, after_checkpoint="4"
            )
        )
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(stale_waiter, timeout=0.01)
        assert conversation_id not in broadcaster._conversation_subscribers

    asyncio.run(scenario())


def test_checkpointing_continues_at_capacity_and_final_state_is_canonical():
    async def scenario() -> None:
        durable: list[tuple[str, dict[str, object]]] = []

        async def writer(event_type: str, payload: dict[str, object]) -> bool:
            durable.append((event_type, payload))
            return True

        sink = BoundedCheckpointEventSink(
            conversation_id=uuid.uuid4(),
            run_id=uuid.uuid4(),
            message_id=uuid.uuid4(),
            durable_writer=writer,
            transient=TransientRunEventBroadcaster(),
            checkpoint_every_chars=3,
            max_checkpoint_chars=5,
        )
        await sink.assistant_delta("abc")
        await sink.assistant_delta("def")
        await sink.assistant_delta("ghi")
        await sink.finalize("FINAL")

        checkpoints = [
            payload["assistant_text"]
            for event_type, payload in durable
            if event_type == ConversationEventType.ASSISTANT_CHECKPOINT.value
        ]
        assert checkpoints == ["abc", "bcdef", "efghi", "FINAL"]

    asyncio.run(scenario())


def test_event_sink_stops_when_the_durable_attempt_fence_is_lost():
    async def scenario() -> None:
        async def rejected_writer(
            _event_type: str, _payload: dict[str, object]
        ) -> bool:
            return False

        sink = BoundedCheckpointEventSink(
            conversation_id=uuid.uuid4(),
            run_id=uuid.uuid4(),
            message_id=uuid.uuid4(),
            durable_writer=rejected_writer,
            transient=TransientRunEventBroadcaster(),
        )
        with pytest.raises(RuntimeEventFenceLost, match="fence_lost"):
            await sink.status("running")

    asyncio.run(scenario())


_REQUIRED_EVENT_DATA = {
    ConversationEventType.MESSAGE_CREATED: {"role": "user", "content": "hello"},
    ConversationEventType.RUN_QUEUED: {"status": "queued"},
    ConversationEventType.RUN_STARTED: {"status": "running"},
    ConversationEventType.RUN_STATUS: {"status": "running"},
    ConversationEventType.ASSISTANT_DELTA: {"delta": "hello"},
    ConversationEventType.ASSISTANT_CHECKPOINT: {"content": "hello"},
    ConversationEventType.TOOL_STARTED: {"tool": "saveSlide", "summary": "Started."},
    ConversationEventType.TOOL_COMPLETED: {"tool": "saveSlide", "summary": "Done."},
    ConversationEventType.APPROVAL_REQUIRED: {"approval_id": "approval-1"},
    ConversationEventType.PRESENTATION_PUBLISHED: {"revision": 8},
    ConversationEventType.RUN_COMPLETED: {"status": "succeeded"},
    ConversationEventType.RUN_FAILED: {
        "status": "failed",
        "error_code": "presentation_edit_failed",
    },
}


@pytest.mark.parametrize("event_type", tuple(ConversationEventType))
def test_public_event_contract_enforces_every_required_data_field(event_type):
    conversation_id = uuid.uuid4()
    run_id = uuid.uuid4()
    message_id = uuid.uuid4()
    kwargs = {
        "event_id": f"event:{event_type.value}",
        "event_type": event_type,
        "conversation_id": conversation_id,
        "run_id": run_id,
        "message_id": message_id,
        "presentation_id": uuid.uuid4(),
        "cursor": None
        if event_type == ConversationEventType.ASSISTANT_DELTA
        else "1",
    }
    required = _REQUIRED_EVENT_DATA[event_type]
    build_conversation_event(data=required, **kwargs)
    for key in required:
        with pytest.raises(ValidationError, match=f"data.{key}"):
            build_conversation_event(
                data={name: value for name, value in required.items() if name != key},
                **kwargs,
            )


@pytest.mark.parametrize(
    "private_key",
    (
        "rawProviderResponse",
        "chain-of-thought",
        "systemPrompt",
        "authorization_header",
        "apiKey",
        "client-secret",
        "credentials",
        "stackTrace",
    ),
)
def test_public_event_contract_rejects_private_key_spelling_variants(private_key):
    with pytest.raises(ValidationError, match="server-private"):
        build_conversation_event(
            event_id="private",
            event_type=ConversationEventType.RUN_STATUS,
            conversation_id=uuid.uuid4(),
            cursor="1",
            data={"status": "running", "nested": {private_key: "secret"}},
        )


def test_conversation_models_enforce_state_revision_and_typed_command_rules():
    request = ConversationMessageCreateRequest(
        content="Export this deck",
        idempotency_key="export-1",
        command_type="export.pdf",
        operation_context={"quality": "print"},
    )
    assert request.command_type == "export.pdf"
    assert request.operation_context == {"quality": "print"}
    assert (
        ConversationMessageCreateRequest(
            content="Answer a question", idempotency_key="default-1"
        ).command_type
        == "presentation.edit"
    )
    with pytest.raises(ValidationError, match="unsupported conversation command_type"):
        ConversationMessageCreateRequest(
            content="Unsafe callback",
            idempotency_key="unsafe-1",
            command_type="callback.invoke",
        )
    with pytest.raises(ValidationError, match="must not precede"):
        PresentationRevision(
            presentation_id=uuid.uuid4(),
            source_revision=4,
            result_revision=3,
            published=False,
        )
    with pytest.raises(ValidationError):
        AgentRunItem(
            id=uuid.uuid4(),
            position=1,
            run_type="presentation.edit",
            status="mystery",
            version=0,
            revision=PresentationRevision(
                presentation_id=uuid.uuid4(), source_revision=0
            ),
        )


@pytest.mark.parametrize("with_tool", [
    False, True, "quality_failure", "exact_failure", "exception",
    "single_ko", "single_en", "compound", "other_slide", "other_label",
    "two_edits", "prior_mutation", "read_then_exact", "cancel", "missing_saved",
])
def test_production_runtime_forwards_stream_chunks_to_event_sink(
    monkeypatch, tmp_path: Path, with_tool: bool | str
):
    async def scenario() -> None:
        cancelled = False
        exact_cases = {"single_ko", "single_en", "compound", "other_slide", "other_label",
                       "two_edits", "prior_mutation", "read_then_exact", "cancel", "missing_saved"}
        request_cases = exact_cases | {"quality_failure", "exact_failure", "exception"}
        single_request = '3번 슬라이드에서 "Old label"를 "New label"로 바꿔줘.'

        class Tools:
            def get_tool_definitions(self):
                return []

            async def execute_tool_call(self, _call):
                nonlocal cancelled
                if with_tool == "cancel":
                    cancelled = True
                if _call.name == "getSvgSlideBody":
                    return {"ok": True, "result": {"index": 2}}
                if with_tool == "missing_saved":
                    return {"ok": True, "result": {"index": 2}}
                if with_tool == "quality_failure":
                    return {"ok": True, "result": {"saved": False,
                        "error_code": "svg_body_edit_quality_failed", "validation": {
                            "stage": "measured_quality", "reason_counts": {"text_overlap": 2},
                            "repair_hint": "private-diagnostic-marker", "source": "private-diagnostic-marker"}}}
                if with_tool == "exact_failure":
                    return {"ok": True, "result": {"saved": False,
                        "error_code": "svg_exact_text_edit_label_ambiguous", "candidateSvg": "private-diagnostic-marker"}}
                if with_tool == "exception":
                    return {"ok": False, "error": "private-diagnostic-marker"}
                return {"ok": True, "result": {"saved": True, "index": 2}}

        class Sink:
            def __init__(self):
                self.deltas: list[str] = []

            async def status(self, status):
                return None

            async def assistant_delta(self, delta):
                self.deltas.append(delta)

            async def tool_started(self, **_kwargs):
                return None

            async def tool_completed(self, **_kwargs):
                return None

            async def finalize(self, assistant_output):
                return None

        rounds = 0

        async def events(_client, **_kwargs):
            nonlocal rounds
            rounds += 1
            if with_tool in {"prior_mutation", "read_then_exact"} and rounds == 1:
                name = "saveSlide" if with_tool == "prior_mutation" else "getSvgSlideBody"
                yield SimpleNamespace(type="completion", content=[], messages=[], tool_calls=[
                    SimpleNamespace(id="read-1", name=name, arguments="{}")])
                return
            edit_round = 2 if with_tool in {"prior_mutation", "read_then_exact"} else 1
            if with_tool and rounds == edit_round:
                args = json.dumps({"index": 2, "oldText": "Old label", "newText": "New label"})
                calls = [SimpleNamespace(id="call-1", name="replaceSvgSlideText",
                                         arguments=args if with_tool in request_cases else "{}")]
                if with_tool == "two_edits":
                    calls.append(SimpleNamespace(id="call-2", name="replaceSvgSlideText", arguments=args))
                yield SimpleNamespace(type="completion", content=[], messages=[], tool_calls=calls)
                return
            yield SimpleNamespace(type="content", chunk="Hel")
            yield SimpleNamespace(type="content", chunk="lo")
            yield SimpleNamespace(
                type="completion",
                tool_calls=[],
                content=["Hello"],
                messages=[],
            )

        service = PresentationChatService.__new__(PresentationChatService)
        service._tools = Tools()
        monkeypatch.setattr(
            "services.chat.service.stream_generate_events", events
        )
        monkeypatch.setattr(
            "services.chat.service.get_client", lambda **_kwargs: object()
        )
        monkeypatch.setattr("services.chat.service.get_model", lambda: "model")
        monkeypatch.setattr(
            "services.chat.service.get_llm_config", lambda: None
        )
        monkeypatch.setattr(
            "services.chat.service.build_chat_llm_tools", lambda _tools: []
        )
        monkeypatch.setattr(
            "services.chat.service.get_generate_kwargs", lambda **kwargs: kwargs
        )
        request = single_request if with_tool in request_cases else "hello"
        if with_tool == "single_en":
            request = 'On slide 3, replace "Old label" with "New label".'
        elif with_tool == "compound":
            request += " 그리고 제목도 수정해줘."
        elif with_tool == "other_slide":
            request = request.replace("3번", "4번")
        elif with_tool == "other_label":
            request = request.replace("New label", "Different label")

        async def check_cancelled():
            if cancelled:
                from services.workspace_operation_handler_registry import WorkspaceOperationCancelled
                raise WorkspaceOperationCancelled()

        context = RunContext(
            run_id=uuid.uuid4(),
            presentation_id=uuid.uuid4(),
            conversation_id=uuid.uuid4(),
            user_message=request,
            expected_revision=1,
            generation_mode="standard",
            artifact_scope=OperationArtifactScope(tmp_path),
            cancellation_check=check_cancelled,
        )
        sink = Sink()

        payload = {}
        with chat_operation_timing_scope():
            if with_tool == "cancel":
                from services.workspace_operation_handler_registry import WorkspaceOperationCancelled
                with pytest.raises(WorkspaceOperationCancelled):
                    await service._run_agent_with_tools([], context=context, event_sink=sink)
                assert rounds == 1
                assert sink.deltas == []
                return
            result = await service._run_agent_with_tools(
                [], context=context, event_sink=sink
            )
            attach_chat_timing(payload)

        finished_exactly = with_tool in {"single_ko", "single_en", "read_then_exact"}
        expected_text = ("Updated the text on slide 3." if with_tool == "single_en"
                         else "3번 슬라이드의 텍스트를 변경했습니다.") if finished_exactly else "Hello"
        assert result[0] == expected_text
        assert sink.deltas == ([expected_text] if finished_exactly else ["Hel", "lo"])
        stages = payload["metrics"]["chatTiming"]["stages"]
        expected_rounds = (2 if with_tool else 1) - int(finished_exactly)
        if with_tool in {"prior_mutation", "read_then_exact"}:
            expected_rounds += 1
        assert stages["providerRoundWallMillis"]["count"] == expected_rounds
        assert ("toolWallMillis" in stages) == bool(with_tool)
        if with_tool:
            expected_calls = 2 if with_tool in {"two_edits", "prior_mutation", "read_then_exact"} else 1
            assert stages["toolWallMillis"]["count"] == expected_calls
        if with_tool is True or with_tool in exact_cases:
            mutation = result[3][-1]
            assert mutation.kind == "slide.update"
            assert mutation.tool == "replaceSvgSlideText"
            assert mutation.slide_index == 2
            assert result[2][0].diagnostic is None
        elif with_tool:
            from services.agent_runtime import AgentRunResult
            from services.workspace_chat_operation_handler import chat_turn_result_payload
            assert result[3] == []
            assert result[2][0].status == "failed"
            durable = chat_turn_result_payload(AgentRunResult(
                conversation_id=context.conversation_id, assistant_output=result[0],
                tool_summaries=tuple(result[2])), {})
            saved = durable["tool_summaries"][0]
            if with_tool == "quality_failure":
                assert saved["diagnostic"] == {"code": "svg_body_edit_quality_failed",
                    "stage": "measured_quality", "reason_counts": {"text_overlap": 2}}
            elif with_tool == "exact_failure":
                assert saved["diagnostic"] == {"code": "svg_exact_text_edit_label_ambiguous",
                    "stage": "exact_text", "count": 1}
            else:
                assert "diagnostic" not in saved
            assert "private-diagnostic-marker" not in str(durable)

    asyncio.run(scenario())


@pytest.mark.parametrize("tool_name", ["updateSvgSlideBody", "replaceSvgSlideText"])
def test_svg_tool_failure_diagnostic_is_bounded_and_resanitized(tool_name):
    from services.agent_runtime import AgentRunResult
    from services.agent_runtime.contracts import ToolSummary
    from services.chat.service import sanitize_svg_tool_failure_diagnostic
    from services.workspace_chat_operation_handler import chat_turn_result_payload

    supplied = {"code": "svg_source_quality_failed", "stage": "source_quality",
        "reason_counts": {"text_overlap": 99999, "font_unresolved": 2,
            "required_text_missing": True, "text_hidden": -1, "private-diagnostic-marker": 1},
        "source": "private-diagnostic-marker", "candidateSvg": "private-diagnostic-marker",
        "repair_hint": "private-diagnostic-marker", "exception": "private-diagnostic-marker"}
    expected = {"code": "svg_source_quality_failed", "stage": "source_quality",
        "reason_counts": {"font_unresolved": 2, "text_overlap": 999}}
    assert sanitize_svg_tool_failure_diagnostic(tool_name, supplied) == expected
    for status in ("failed", "completed"):
        turn = AgentRunResult(conversation_id=uuid.uuid4(), assistant_output="Done",
            tool_summaries=(ToolSummary(name=tool_name, status=status,
                summary="Tool status", round=1, diagnostic=supplied),))
        payload = chat_turn_result_payload(turn, {})
        if status == "failed":
            assert payload["tool_summaries"][0]["diagnostic"] == expected
        else:
            assert "diagnostic" not in payload["tool_summaries"][0]
        assert "private-diagnostic-marker" not in str(payload)
    assert sanitize_svg_tool_failure_diagnostic("saveSlide", supplied) is None


@pytest.mark.parametrize("value", [None, "private-diagnostic-marker",
    {"code": "private-diagnostic-marker", "stage": "source_quality", "reason_counts": {"text_overlap": 1}},
    {"code": "svg_body_edit_quality_failed", "stage": "private-diagnostic-marker", "reason_counts": {"text_overlap": 1}},
    {"code": "svg_body_edit_quality_failed", "stage": "measured_quality", "reason_counts": {"text_overlap": True}},
    {"code": "svg_body_edit_quality_failed", "stage": "measured_quality", "reason_counts": {"text_overlap": 1.2}},
    {"code": "svg_body_edit_quality_failed", "stage": [], "reason_counts": {"text_overlap": 1}}])
def test_svg_tool_failure_diagnostic_drops_unknown_or_malformed_fields(value):
    from services.chat.service import sanitize_svg_tool_failure_diagnostic
    assert sanitize_svg_tool_failure_diagnostic("updateSvgSlideBody", value) is None


def test_production_runtime_drops_thinking_and_sanitizes_provider_failures(
    monkeypatch, tmp_path: Path
):
    async def scenario() -> None:
        class Tools:
            def get_tool_definitions(self):
                return []

        class Sink:
            async def status(self, _status):
                return None

            async def assistant_delta(self, _delta):
                pytest.fail("provider failure must not publish a delta")

            async def tool_started(self, **_kwargs):
                return None

            async def tool_completed(self, **_kwargs):
                return None

            async def finalize(self, _assistant_output):
                return None

        class RawProviderFailure(RuntimeError):
            status_code = 503

        async def events(_client, **_kwargs):
            yield SimpleNamespace(type="thinking", chunk="private reasoning")
            raise RawProviderFailure("rawProviderResponse=secret-api-key")

        service = PresentationChatService.__new__(PresentationChatService)
        service._tools = Tools()
        monkeypatch.setattr("services.chat.service.stream_generate_events", events)
        monkeypatch.setattr("services.chat.service.get_client", lambda **_kwargs: object())
        monkeypatch.setattr("services.chat.service.get_model", lambda: "model")
        monkeypatch.setattr("services.chat.service.get_llm_config", lambda: None)
        monkeypatch.setattr("services.chat.service.build_chat_llm_tools", lambda _tools: [])
        monkeypatch.setattr(
            "services.chat.service.get_generate_kwargs", lambda **kwargs: kwargs
        )
        context = RunContext(
            run_id=uuid.uuid4(),
            presentation_id=uuid.uuid4(),
            conversation_id=uuid.uuid4(),
            user_message="hello",
            expected_revision=1,
            generation_mode="standard",
            artifact_scope=OperationArtifactScope(tmp_path),
        )

        payload = {}
        with chat_operation_timing_scope():
            with pytest.raises(HTTPException) as caught:
                await service._run_agent_with_tools(
                    [], context=context, event_sink=Sink()
                )
            attach_chat_timing(payload)
        assert caught.value.status_code == 503
        assert caught.value.detail == {"code": "presentation_edit_failed"}
        assert "secret" not in str(caught.value).lower()
        assert payload["metrics"]["chatTiming"]["stages"]["providerRoundWallMillis"]["count"] == 1
        assert "secret" not in str(payload)

    asyncio.run(scenario())


def test_chat_timing_isolated_and_reset_on_cancel():
    async def scenario():
        async def operation(stage):
            payload = {}
            with chat_operation_timing_scope():
                with observe_chat_timing(stage):
                    await asyncio.sleep(0)
                attach_chat_timing(payload)
            return payload

        first, second = await asyncio.gather(
            operation("providerRoundWallMillis"), operation("toolWallMillis"))
        assert set(first["metrics"]["chatTiming"]["stages"]) == {"providerRoundWallMillis"}
        assert set(second["metrics"]["chatTiming"]["stages"]) == {"toolWallMillis"}
        with pytest.raises(asyncio.CancelledError):
            with chat_operation_timing_scope(), observe_chat_timing("runtimeWallMillis"):
                raise asyncio.CancelledError()
        outside = {}
        attach_chat_timing(outside)
        assert outside == {}

    asyncio.run(scenario())


@pytest.mark.parametrize("failure", ["start", "finish", "create", "snapshot"])
def test_chat_timing_diagnostic_failures_preserve_results(monkeypatch, failure):
    from services import chat_operation_timing as timing

    def fail():
        raise RuntimeError("diagnostic failure")

    if failure == "create":
        monkeypatch.setattr(timing, "ChatOperationTiming", fail)
    elif failure == "snapshot":
        monkeypatch.setattr(timing.ChatOperationTiming, "snapshot", lambda _self: fail())
    else:
        clocks = iter([10.0])
        clock = fail if failure == "start" else lambda: next(clocks)
        monkeypatch.setattr(timing, "time", SimpleNamespace(monotonic=clock))
    payload = {"summary": "unchanged", "metrics": {"existing": 7}}
    with chat_operation_timing_scope():
        with observe_chat_timing("toolWallMillis"):
            result = "done"
        attach_chat_timing(payload)
    assert result == "done"
    assert payload == {"summary": "unchanged", "metrics": {"existing": 7}}


def test_chat_timing_projection_preserves_existing_result_policy(monkeypatch):
    from services import chat_operation_timing as timing
    from services.workspace_operation_runner import sanitize_workspace_event_payload

    ticks = iter([10.0, 10.25])
    monkeypatch.setattr(timing, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
    original = {"conversation_id": "conversation", "summary": "private answer",
                "tool_calls": ["replaceSvgSlideText"], "mutations": ["slide.update"],
                "tool_summaries": [], "assistant_message_id": "message"}
    payload = {**original, "metrics": {"existing": 7}}
    with chat_operation_timing_scope():
        with observe_chat_timing("toolWallMillis"):
            pass
        attach_chat_timing(payload)
    assert payload["metrics"]["existing"] == 7
    expected = {"schemaVersion": "chat-operation-timing/v1", "truncated": False,
                "stages": {"toolWallMillis": {"count": 1, "sum": 250, "max": 250}}}
    assert payload["metrics"]["chatTiming"] == expected
    assert sanitize_workspace_event_payload(payload, operation_kind="presentation.edit") == {
        **sanitize_workspace_event_payload(original), "metrics": {"chatTiming": expected}}
    assert sanitize_workspace_event_payload(payload, operation_kind="export.pptx") == (
        sanitize_workspace_event_payload(original, operation_kind="export.pptx"))
    for bad in (float("nan"), float("inf"), -1, True, "private text"):
        payload["metrics"]["chatTiming"]["stages"]["toolWallMillis"]["sum"] = bad
        assert "metrics" not in sanitize_workspace_event_payload(
            payload, operation_kind="presentation.edit")


def test_chat_timing_handler_persists_snapshot_and_terminal_event(tmp_path, monkeypatch):
    from sqlalchemy import select
    from models.sql.workspace import WorkspaceOperation, WorkspaceOperationEvent
    from services.workspace_chat_operation_handler import PresentationChatOperationHandler
    from services.workspace_operation_runner import sanitize_workspace_event_payload
    from tests.unit.test_workspace_chat_operation_handler import _database, _seed, _Context
    from tests.unit.test_chat_question_turn_revision import _service_factory

    # Reuse the transaction fixture; its retired deck's admission is outside
    # this test of the unchanged publication/CAS/result persistence boundary.
    monkeypatch.setattr(
        "services.workspace_chat_operation_handler.require_svg_mutation_evidence", AsyncMock())

    async def scenario():
        engine, maker = await _database(tmp_path / "chat-timing.db")
        try:
            _deck, operation_id, claim = await _seed(maker, presentation_revision=5, expected_revision=5)
            handler = PresentationChatOperationHandler(
                session_factory=maker, service_factory=_service_factory(edits=False))
            result = await handler.execute(_Context(claim))
            assert result.result_revision == 5
            expected = result.payload["metrics"]["chatTiming"]
            assert set(expected["stages"]) == {"runtimeWallMillis", "publicationPreparationWallMillis"}
            assert all(value["count"] == 1 for value in expected["stages"].values())
            async with maker() as session:
                operation = await session.get(WorkspaceOperation, operation_id)
                terminal = (await session.scalars(select(WorkspaceOperationEvent).where(
                    WorkspaceOperationEvent.operation_id == operation_id,
                    WorkspaceOperationEvent.event_type == "operation.result"))).one()
                assert operation.state == "succeeded"
                assert operation.result["metrics"]["chatTiming"] == expected
                assert terminal.payload["metrics"]["chatTiming"] == expected
                assert sanitize_workspace_event_payload(result.payload, operation_kind=claim.kind)["metrics"] == {
                    "chatTiming": expected}
            outside = {}
            attach_chat_timing(outside)
            assert outside == {}
        finally:
            await engine.dispose()

    asyncio.run(scenario())
