import asyncio
import json
import logging
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from fastapi import HTTPException
from utils.llm_config import get_client
from llmai.shared import (  # type: ignore[import-not-found]
    AssistantMessage,
    Message,
    SystemMessage,
    TextContentPart,
    ToolResponseMessage,
    UserMessage,
)
from sqlalchemy.ext.asyncio import AsyncSession

from models.chat import ChatAttachment
from models.sql.presentation import PresentationModel
from services.agent_runtime.contracts import (
    AgentRunResult,
    RunContext,
    RunMessage,
    ToolSummary,
    TypedMutation,
)
from services.agent_runtime.events import (
    EventSink,
    NullEventSink,
    RuntimeEventFenceLost,
)
from services.chat.conversation_store import ChatConversationStore
from services.chat.presentation_context_store import PresentationContextStore
from services.chat.prompts import build_system_prompt
from services.chat.llm_tools import build_chat_llm_tools
from services.chat.tools import ChatTools
from services.chat_operation_timing import observe_chat_timing
from models.presentation_profiles import resolve_presentation_profile
from services.workspace_operation_handler_registry import WorkspaceOperationCancelled
from utils.llm_client_error_handler import handle_llm_client_exceptions
from utils.llm_config import get_llm_config
from utils.llm_provider import get_model
from utils.llm_utils import (
    extract_text,
    get_generate_kwargs,
    stream_generate_events,
)

LOGGER = logging.getLogger(__name__)
MAX_TOOL_ROUNDS = 40


@dataclass(frozen=True)
class ChatTurnResult:
    conversation_id: uuid.UUID
    response_text: str
    tool_calls: list[str]


def _tool_call_payload(tool_result: object) -> Mapping[str, Any] | None:
    """Return the tool's own result from the tool registry's envelope.

    ``ChatToolRegistry.execute_tool_call`` never hands back what the tool
    returned: it wraps every call as ``{"ok", "tool", "result"}``, and a call
    that raised carries an ``error`` with no payload to read at all.  Anything
    reading a tool's own keys has to come through here first.
    """
    if not isinstance(tool_result, Mapping):
        return None
    if not tool_result.get("ok"):
        return None
    payload = tool_result.get("result")
    return payload if isinstance(payload, Mapping) else None


def sanitize_svg_tool_failure_diagnostic(tool_name: str, value: object) -> dict[str, object] | None:
    """Persist only closed SVG failure codes/stages and bounded integer counts."""
    try:
        if tool_name not in {"updateSvgSlideBody", "replaceSvgSlideText"} or not isinstance(value, Mapping):
            return None
        from services.svg_chat_body_edit import _QUALITY_CODES, _QUALITY_REASONS

        code = value.get("code")
        if not isinstance(code, str):
            return None
        if tool_name == "replaceSvgSlideText" and code in {
            "svg_exact_text_edit_input_invalid", "svg_exact_text_edit_source_ambiguous",
            "svg_exact_text_edit_frozen_title", "svg_exact_text_edit_svg_invalid",
            "svg_exact_text_edit_label_ambiguous", "svg_exact_text_edit_protected_label",
            "svg_exact_text_edit_native_slide_unsupported",
        }:
            return {"code": code, "stage": "exact_text", "count": 1}
        stage, counts = value.get("stage"), value.get("reason_counts")
        if (code not in _QUALITY_CODES or stage not in {"source_quality", "measured_quality"}
                or not isinstance(counts, Mapping)):
            return None
        reasons = {}
        for reason in sorted(_QUALITY_REASONS | {"other_quality_failure"}):
            count = counts.get(reason)
            if type(count) is int and count > 0:
                reasons[reason] = min(count, 999)
        return {"code": code, "stage": stage, "reason_counts": reasons} if reasons else None
    except Exception:
        # Diagnostics must not replace the tool's result or control flow.
        return None


class PresentationChatService:
    def __init__(
        self,
        sql_session: AsyncSession,
        presentation_id: uuid.UUID,
        conversation_id: uuid.UUID | None,
        artifact_directory: str | None = None,
    ):
        self._sql_session = sql_session
        self._presentation_id = presentation_id
        self._conversation_id = conversation_id
        self._artifact_directory = artifact_directory
        # The database row, never a client field, selects the capability/tool
        # profile when the run context is prepared.
        self._presentation_type: Literal["standard"] | None = None
        self._presentation_driver_id: str | None = None

        self._conversation_store = ChatConversationStore(sql_session)
        self._memory: PresentationContextStore | None = None
        self._tools: ChatTools | None = None

    async def execute_run(
        self,
        context: RunContext,
        event_sink: EventSink | None = None,
    ) -> AgentRunResult:
        """Execute provider/tool work without persisting or committing a turn."""

        if context.presentation_id != self._presentation_id:
            raise ValueError("agent_run_presentation_mismatch")
        if context.conversation_id != self._conversation_id:
            raise ValueError("agent_run_conversation_mismatch")
        sink = event_sink or NullEventSink()
        await context.raise_if_cancelled()
        await sink.status("running")
        conversation_id, messages = await self._prepare_turn_context(
            context.user_message,
            canonical_history=context.history,
            run_context=context,
        )
        (
            response_text,
            tool_calls,
            tool_summaries,
            mutations,
        ) = await self._run_agent_with_tools(
            messages,
            context=context,
            event_sink=sink,
        )
        await context.raise_if_cancelled()
        await sink.finalize(response_text)
        await context.raise_if_cancelled()
        return AgentRunResult(
            conversation_id=conversation_id,
            assistant_output=response_text,
            tool_calls=tuple(tool_calls),
            mutations=tuple(mutations),
            artifacts=(
                context.artifact_scope.discover()
                if context.artifact_scope is not None
                else ()
            ),
            tool_summaries=tuple(tool_summaries),
        )

    async def generate_reply(
        self,
        user_message: str,
        attachments: list[ChatAttachment] | None = None,
    ) -> ChatTurnResult:
        conversation_id, messages = await self._prepare_turn_context(
            user_message, attachments
        )
        response_text, tool_calls = await self._run_llm_with_tools(messages)
        # Compatibility facade only. Canonical conversation publication owns
        # persistence, so provider execution cannot dual-write a transcript.
        return ChatTurnResult(
            conversation_id=conversation_id,
            response_text=response_text,
            tool_calls=tool_calls,
        )


    async def _prepare_turn_context(
        self,
        user_message: str,
        attachments: list[ChatAttachment] | None = None,
        *,
        canonical_history: tuple[RunMessage, ...] | None = None,
        run_context: RunContext | None = None,
    ) -> tuple[uuid.UUID, list[Message]]:
        if not (user_message or "").strip():
            raise HTTPException(status_code=400, detail="Message is required")

        presentation = await self._sql_session.get(PresentationModel, self._presentation_id)
        if not presentation:
            raise HTTPException(status_code=404, detail="Presentation not found")
        # Called for its fail-closed effect: an unresolvable deck must not
        # reach the chat surface at all.
        profile = resolve_presentation_profile(presentation)
        self._presentation_driver_id = profile.driver_id
        # The profile remains the authority for deck access; all retained chat
        # tools use the neutral structured-content surface.
        self._presentation_type = "standard"
        self._memory = PresentationContextStore(
            self._sql_session,
            self._presentation_id,
            presentation_type=self._presentation_type,
            artifact_directory=(
                str(run_context.artifact_scope.directory)
                if run_context is not None
                and run_context.artifact_scope is not None
                else self._artifact_directory
            ),
        )
        self._tools = ChatTools(self._memory, driver_id=profile.driver_id, run_context=run_context)

        conversation_id = await self._conversation_store.ensure_conversation_id(
            self._conversation_id
        )
        history = (
            [
                {"role": item.role, "content": item.content}
                for item in canonical_history
            ]
            if canonical_history is not None
            else await self._conversation_store.load_history(
                presentation_id=self._presentation_id,
                conversation_id=conversation_id,
            )
        )
        history_messages = self._convert_history_to_messages(history)

        normalized_user_message = self._strip_ui_context_prefix(user_message)
        memory_query = normalized_user_message or user_message
        presentation_memory = await self._memory.retrieve_context(memory_query)
        chat_memory = await self._conversation_store.retrieve_semantic_context(
            presentation_id=self._presentation_id,
            conversation_id=conversation_id,
            query=memory_query,
        )
        attachment_context = self._build_attachment_context(attachments)
        runtime_context_block = self._build_runtime_context_block(
            run_context,
            generation_mode=self._presentation_type,
        )
        context_parts = [
            part for part in (attachment_context, runtime_context_block) if part
        ]
        joined_context = "\n\n".join(context_parts)
        user_content = (
            f"{joined_context}\n\n{user_message}"
            if context_parts
            else user_message
        )
        messages: list[Message] = [
            SystemMessage(
                content=build_system_prompt(
                    presentation_memory_context=presentation_memory,
                    chat_memory_context=chat_memory,
                    presentation_type=self._presentation_driver_id or self._presentation_type,
                )
            ),
            *history_messages,
            UserMessage(content=user_content),
        ]
        return conversation_id, messages

    async def _run_llm_with_tools(
        self, messages: list[Message]
    ) -> tuple[str, list[str]]:
        if self._tools is None:
            raise RuntimeError("chat_runtime_not_prepared")
        client = get_client(config=get_llm_config())
        model = get_model()
        tools = build_chat_llm_tools(self._tools.get_tool_definitions())

        called_tools: list[str] = []
        last_tool_results: list[dict[str, Any]] = []

        for _ in range(MAX_TOOL_ROUNDS):
            try:
                response = await asyncio.to_thread(
                    client.generate,
                    **get_generate_kwargs(
                        model=model,
                        messages=messages,
                        tools=tools,
                    ),
                )
            except Exception as exc:
                raise handle_llm_client_exceptions(exc)

            if not response.tool_calls:
                response_text = extract_text(response.content) or (
                    "해당 요청에 대한 응답을 생성하지 못했습니다."
                )
                return response_text, called_tools

            called_tools.extend([tool_call.name for tool_call in response.tool_calls])
            messages = list(response.messages) if response.messages else list(messages)

            last_tool_results = []
            for tool_call in response.tool_calls:
                tool_result = await self._tools.execute_tool_call(tool_call)
                last_tool_results.append(tool_result)
                tool_response_content = json.dumps(tool_result, ensure_ascii=False)
                messages.append(
                    ToolResponseMessage(
                        id=tool_call.id,
                        content=[TextContentPart(text=tool_response_content)],
                    )
                )

        LOGGER.warning("Max tool rounds reached in chat flow")
        final_response = await self._try_final_response_without_tools(
            client=client,
            model=model,
            messages=messages,
        )
        if final_response:
            return final_response, called_tools

        return (
            self._build_tool_limit_fallback(last_tool_results),
            called_tools,
        )

    async def _run_agent_with_tools(
        self,
        messages: list[Message],
        *,
        context: RunContext,
        event_sink: EventSink,
    ) -> tuple[
        str,
        list[str],
        list[ToolSummary],
        list[TypedMutation],
    ]:
        """Run the model and expose only typed, public-safe execution output."""

        if self._tools is None:
            raise RuntimeError("chat_runtime_not_prepared")
        client = get_client(config=get_llm_config())
        model = get_model()
        tools = build_chat_llm_tools(self._tools.get_tool_definitions())
        called_tools: list[str] = []
        tool_summaries: list[ToolSummary] = []
        mutations: list[TypedMutation] = []
        last_tool_results: list[dict[str, Any]] = []

        for round_index in range(MAX_TOOL_ROUNDS):
            await context.raise_if_cancelled()
            completion: Any | None = None
            content_chunks: list[str] = []
            try:
                # Provider call identity: this runs outside any provider usage
                # scope (the chat operation handler never enters
                # provider_usage_scope; only generation/quality/header handlers
                # do), so provider_call_admission sees no active scope and the
                # durable ledger keys nothing. Repeated "stream.primary" calls
                # across tool rounds are therefore safe. If a scope is ever
                # added around chat, pass semantic_slot_suffix=f".round-{n}"
                # (without double-suffixing public_logical_call_key) per round.
                with observe_chat_timing("providerRoundWallMillis"):
                    async for event in stream_generate_events(
                        client,
                        **get_generate_kwargs(
                            model=model,
                            messages=messages,
                            tools=tools,
                            stream=True,
                        ),
                    ):
                        await context.raise_if_cancelled()
                        event_type = getattr(event, "type", None)
                        if event_type == "content":
                            chunk = getattr(event, "chunk", None)
                            if isinstance(chunk, str) and chunk:
                                content_chunks.append(chunk)
                                await event_sink.assistant_delta(chunk)
                        elif event_type == "completion":
                            completion = event
                        # thinking/provider trace events are discarded.
            except (RuntimeEventFenceLost, WorkspaceOperationCancelled):
                raise
            except Exception as exc:
                # Provider exceptions can embed raw response bodies, prompts,
                # request headers, or credentials. The canonical runtime hands
                # the workspace runner only a stable public code and status;
                # it never copies or chains the provider exception into the
                # durable failure/event path.
                raw_status = getattr(exc, "status_code", None)
                status_code = (
                    raw_status
                    if isinstance(raw_status, int)
                    and not isinstance(raw_status, bool)
                    and 400 <= raw_status <= 599
                    else 500
                )
                raise HTTPException(
                    status_code=status_code,
                    detail={"code": "presentation_edit_failed"},
                ) from None

            response_tool_calls = list(
                getattr(completion, "tool_calls", []) or []
            )
            if not response_tool_calls:
                response_text = "".join(content_chunks)
                if not response_text and completion is not None:
                    response_text = extract_text(
                        getattr(completion, "content", None)
                    )
                    if response_text:
                        await event_sink.assistant_delta(response_text)
                response_text = response_text or (
                    "Unable to generate a response for this request."
                )
                return (
                    response_text,
                    called_tools,
                    tool_summaries,
                    mutations,
                )

            called_tools.extend(call.name for call in response_tool_calls)
            messages = (
                list(getattr(completion, "messages", []) or [])
                if getattr(completion, "messages", None)
                else list(messages)
            )
            last_tool_results = []
            for tool_call in response_tool_calls:
                await context.raise_if_cancelled()
                await event_sink.tool_started(
                    tool=tool_call.name,
                    summary=self._tool_start_message(tool_call.name),
                )
                with observe_chat_timing("toolWallMillis"):
                    tool_result = await self._tools.execute_tool_call(tool_call)
                await context.raise_if_cancelled()
                last_tool_results.append(tool_result)
                succeeded = self._runtime_tool_succeeded(tool_result)
                summary = self._runtime_tool_summary(tool_call.name, succeeded)
                await event_sink.tool_completed(
                    tool=tool_call.name,
                    status="completed" if succeeded else "failed",
                    summary=summary,
                )
                tool_summaries.append(
                    ToolSummary(
                        name=tool_call.name,
                        status="completed" if succeeded else "failed",
                        summary=summary,
                        round=round_index + 1,
                        diagnostic=self._runtime_tool_diagnostic(tool_call.name, tool_result) if not succeeded else None,
                    )
                )
                if succeeded:
                    mutation = self._typed_mutation(tool_call.name, tool_result)
                    if mutation is not None:
                        mutations.append(mutation)
                messages.append(
                    ToolResponseMessage(
                        id=tool_call.id,
                        content=[
                            TextContentPart(
                                text=json.dumps(tool_result, ensure_ascii=False)
                            )
                        ],
                    )
                )

            completion_text = self._single_exact_svg_edit_completion(
                context.user_message, response_tool_calls, last_tool_results,
                called_tools, mutations,
            )
            if completion_text is not None:
                await context.raise_if_cancelled()
                await event_sink.assistant_delta(completion_text)
                return completion_text, called_tools, tool_summaries, mutations

        LOGGER.warning("Max tool rounds reached in agent runtime")
        final_response = await self._try_final_response_without_tools(
            client=client,
            model=model,
            messages=messages,
            public_safe_failure=True,
        )
        response_text = final_response or self._build_tool_limit_fallback(
            last_tool_results
        )
        await event_sink.assistant_delta(response_text)
        return (
            response_text,
            called_tools,
            tool_summaries,
            mutations,
        )

    @staticmethod
    def _single_exact_svg_edit_completion(
        user_message: str, calls: list[Any], results: list[dict[str, Any]],
        called_tools: list[str], mutations: list[TypedMutation],
    ) -> str | None:
        """Finish only a fully matched, explicit single-label request.

        A successful replacement alone says nothing about compound user intent.
        Unrecognized wording continues through the ordinary model/tool loop.
        """
        read_tools = {"getPresentationOutline", "searchSlides", "getSlideAtIndex", "getSvgSlideBody"}
        if (len(calls) != 1 or calls[0].name != "replaceSvgSlideText"
                or called_tools.count("replaceSvgSlideText") != 1
                or any(name not in read_tools | {"replaceSvgSlideText"} for name in called_tools)
                or len(mutations) != 1 or len(results) != 1):
            return None
        request = PresentationChatService._strip_ui_context_prefix(user_message).strip()
        if len(request) > 600:
            return None
        old = r'''(?P<old_quote>["'])(?P<old>[^"'\r\n]{1,200})(?P=old_quote)'''
        new = r'''(?P<new_quote>["'])(?P<new>[^"'\r\n]{1,200})(?P=new_quote)'''
        patterns = (
            (rf'(?P<slide>[1-9][0-9]{{0,3}})(?:번|번째)?\s*(?:슬라이드|페이지)(?:에서|의)?\s*'
             rf'{old}(?:을|를)?\s*{new}(?:으)?로\s*'
             r'(?:바꿔|변경해|교체해|수정해)(?:\s*(?:줘|주세요|주십시오))?[.!]?', "ko"),
            (rf'(?:On\s+)?(?:slide|page)\s+(?P<slide>[1-9][0-9]{{0,3}}),?\s+'
             rf'(?:replace|change)\s+{old}\s+(?:with|to)\s+{new}[.!]?', "en"),
        )
        for pattern, language in patterns:
            match = re.fullmatch(pattern, request, flags=re.IGNORECASE)
            if match is not None:
                break
        else:
            return None
        try:
            args = json.loads(calls[0].arguments)
        except (ValueError, TypeError):
            return None
        payload = _tool_call_payload(results[0])
        index = int(match["slide"]) - 1
        if (not isinstance(args, dict) or payload is None or payload.get("saved") is not True
                or type(args.get("index")) is not int or args["index"] != index
                or type(payload.get("index")) is not int or payload["index"] != index
                or args.get("oldText") != match["old"] or args.get("newText") != match["new"]
                or mutations[0].tool != "replaceSvgSlideText" or mutations[0].slide_index != index):
            return None
        return (f"{index + 1}번 슬라이드의 텍스트를 변경했습니다." if language == "ko"
                else f"Updated the text on slide {index + 1}.")

    @staticmethod
    def _runtime_tool_diagnostic(tool_name: str, tool_result: Mapping[str, Any]) -> dict[str, object] | None:
        payload = _tool_call_payload(tool_result) or {}
        validation = payload.get("validation")
        validation = validation if isinstance(validation, Mapping) else {}
        return sanitize_svg_tool_failure_diagnostic(tool_name, {
            "code": payload.get("error_code"), "stage": validation.get("stage"),
            "reason_counts": validation.get("reason_counts"),
        })

    @staticmethod
    def _runtime_tool_succeeded(tool_result: Mapping[str, Any]) -> bool:
        if not tool_result.get("ok"):
            return False
        payload = _tool_call_payload(tool_result)
        if payload is None:
            return True
        for key in ("saved", "deleted", "updated", "success", "applied"):
            value = payload.get(key)
            if isinstance(value, bool) and not value:
                return False
        return True

    @staticmethod
    def _runtime_tool_summary(tool_name: str, succeeded: bool) -> str:
        # Never copy raw provider/tool payload or exception text into a public
        # runtime event. The typed name/status remains useful and stable.
        return f"{tool_name} {'completed' if succeeded else 'failed'}."

    @staticmethod
    def _typed_mutation(
        tool_name: str, tool_result: Mapping[str, Any]
    ) -> TypedMutation | None:
        payload = _tool_call_payload(tool_result) or {}
        mutation_kinds = {
            "saveSlide": "slide.update",
            "updateSvgSlideBody": "slide.update",
            "replaceSvgSlideText": "slide.update",
            "deleteSlide": "slide.delete",
            "setPresentationTheme": "presentation.theme.update",
            "addOutline": "outline.create",
            "updateOutline": "outline.update",
            "deleteOutline": "outline.delete",
            "moveOutline": "outline.move",
            "addNewSlide": "slide.create",
            "addNewSlideLayout": "slide.create",
            "updateSlide": "slide.ui.update",
            "addElement": "slide.element.create",
            "deleteElement": "slide.element.delete",
            "duplicateElement": "slide.element.create",
            "addComponent": "slide.component.create",
            "createComponent": "slide.component.create",
            "deleteComponent": "slide.component.delete",
        }
        kind = mutation_kinds.get(tool_name)
        if kind is None and (
            tool_name.startswith("update")
            or tool_name.startswith("move")
            or tool_name.startswith("resize")
            or tool_name.startswith("reorder")
            or tool_name in {"bringToFront", "sendToBack", "groupElements", "ungroupElement"}
        ):
            kind = "slide.element.update"
        if kind is None:
            return None
        if tool_name == "saveSlide" and payload.get("action") == "created":
            kind = "slide.create"

        raw_slide_id = payload.get("slide_id") or payload.get("deleted_slide_id")
        slide_id: uuid.UUID | None = None
        try:
            if raw_slide_id is not None:
                slide_id = uuid.UUID(str(raw_slide_id))
        except (TypeError, ValueError, AttributeError):
            slide_id = None
        raw_index = payload.get("index", payload.get("resolved_index"))
        slide_index = (
            raw_index
            if isinstance(raw_index, int)
            and not isinstance(raw_index, bool)
            and raw_index >= 0
            else None
        )
        return TypedMutation(
            kind=kind,
            tool=tool_name,
            slide_id=slide_id,
            slide_index=slide_index,
        )

    async def _try_final_response_without_tools(
        self,
        *,
        client: Any,
        model: str,
        messages: list[Message],
        public_safe_failure: bool = False,
    ) -> str | None:
        try:
            with observe_chat_timing("providerRoundWallMillis"):
                response = await asyncio.to_thread(
                    client.generate,
                    **get_generate_kwargs(
                        model=model,
                        messages=messages,
                    ),
                )
        except Exception as error:
            if public_safe_failure:
                LOGGER.warning(
                    "Final no-tool synthesis call failed (%s)",
                    type(error).__name__,
                )
            else:
                LOGGER.warning("Final no-tool synthesis call failed", exc_info=True)
            return None

        return extract_text(response.content)

    @staticmethod
    def _strip_ui_context_prefix(user_message: str) -> str:
        marker = "\nUser message:"
        if not user_message.startswith("UI context:"):
            return user_message
        marker_index = user_message.find(marker)
        if marker_index == -1:
            return user_message
        return user_message[marker_index + len(marker) :].lstrip()

    @staticmethod
    def _build_attachment_context(
        attachments: list[ChatAttachment] | None,
    ) -> str:
        """Render attached files as an LLM context block (per-turn, not persisted)."""
        if not attachments:
            return ""
        max_chars_per_file = 50000
        parts: list[str] = []
        for attachment in attachments:
            content = (attachment.content or "").strip()
            if not content:
                continue
            name = (attachment.name or "file").strip() or "file"
            if len(content) > max_chars_per_file:
                content = content[:max_chars_per_file].rstrip() + "\n...[truncated]"
            parts.append(f"--- 파일: {name} ---\n{content}")
        if not parts:
            return ""
        return (
            "[첨부 파일]\n"
            "사용자가 다음 파일을 첨부했습니다. 슬라이드 작업 시 이 내용을 참고하세요.\n\n"
            + "\n\n".join(parts)
        )

    @staticmethod
    def _build_runtime_context_block(
        context: RunContext | None,
        *,
        generation_mode: Literal["standard"],
    ) -> str:
        """Render only server-vetted structured context for the provider."""

        if context is None:
            return ""
        payload: dict[str, Any] = {
            "expected_revision": context.expected_revision,
        }
        if context.viewport is not None:
            payload["viewport"] = {
                "width": context.viewport.width,
                "height": context.viewport.height,
                "zoom": context.viewport.zoom,
                "slide_id": (
                    str(context.viewport.slide_id)
                    if context.viewport.slide_id is not None
                    else None
                ),
                "slide_index": context.viewport.slide_index,
            }
        if context.assets:
            payload["assets"] = [
                {
                    "id": str(asset.id),
                    "name": asset.name,
                    "media_type": asset.media_type,
                    "size_bytes": asset.size_bytes,
                    "sha256": asset.sha256,
                    "status": "ready",
                }
                for asset in context.assets
            ]
        if len(payload) == 1:
            return ""
        return "Runtime context (server verified):\n" + json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
        )

    @staticmethod
    def _tool_start_message(tool_name: str) -> str:
        labels = {
            "getPresentationOutline": "Reading the presentation outline",
            "searchSlides": "Searching relevant slides",
            "getSlideAtIndex": "Opening the requested slide",
            "getPresentationThemeCatalog": "Checking available themes",
            "getAvailableLayouts": "Checking available layouts",
            "getContentSchemaFromLayoutId": "Checking the layout schema",
            "generateAssets": "Generating slide assets",
            "saveSlide": "Saving the slide",
            "deleteSlide": "Deleting the slide",
            "setPresentationTheme": "Applying presentation theme",
        }
        return labels.get(tool_name, f"Running {tool_name}")

    @staticmethod
    def _build_tool_limit_fallback(last_tool_results: list[dict[str, Any]]) -> str:
        for entry in reversed(last_tool_results):
            if not isinstance(entry, dict):
                continue
            if not entry.get("ok"):
                continue
            result = entry.get("result")
            if not isinstance(result, dict):
                continue
            message = result.get("message")
            if isinstance(message, str) and message.strip():
                return message.strip()

        return (
            "여러 도구 작업을 완료했지만 도구 호출 제한 내에 응답을 마무리하지 못했습니다. "
            "후속 질문을 주시면 이어서 진행하겠습니다."
        )

    @staticmethod
    def _convert_history_to_messages(history: list[dict[str, str]]) -> list[Message]:
        messages: list[Message] = []
        for item in history:
            role = item.get("role")
            content = item.get("content")
            if not content:
                continue
            if role == "user":
                content = PresentationChatService._strip_ui_context_prefix(content)
                messages.append(UserMessage(content=content))
            elif role == "assistant":
                messages.append(AssistantMessage(content=[content]))
        return messages
