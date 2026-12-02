"""Bounded, content-free elapsed times for one canonical chat operation.

These are wall times around existing calls, including their local/event work,
not SDK latency. Publication preparation ends before the fenced CAS and commit.
No provider usage/admission scope or generation receipt identity is involved.
"""

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
import math
import time

_STAGES = frozenset({
    "providerRoundWallMillis", "toolWallMillis", "runtimeWallMillis",
    "publicationPreparationWallMillis",
})
_MAX_OBSERVATIONS = 4096
_MAX_MILLIS = 30 * 24 * 60 * 60 * 1000
_ACTIVE: ContextVar["ChatOperationTiming | None"] = ContextVar("chat_operation_timing", default=None)


class ChatOperationTiming:
    def __init__(self) -> None:
        self._stages: dict[str, dict[str, int]] = {}
        self._truncated = False

    def record(self, stage: str, elapsed: float) -> None:
        if stage not in _STAGES or not math.isfinite(elapsed):
            return
        values = self._stages.setdefault(stage, {"count": 0, "sum": 0, "max": 0})
        if values["count"] >= _MAX_OBSERVATIONS:
            self._truncated = True
            return
        raw_millis = max(0, round(elapsed * 1000))
        millis = min(_MAX_MILLIS, raw_millis)
        self._truncated |= raw_millis > _MAX_MILLIS or values["sum"] + millis > _MAX_MILLIS
        values["count"] += 1
        values["sum"] = min(_MAX_MILLIS, values["sum"] + millis)
        values["max"] = max(values["max"], millis)

    def snapshot(self) -> dict[str, object] | None:
        if not self._stages:
            return None
        return {"schemaVersion": "chat-operation-timing/v1", "truncated": self._truncated, "stages": {
            stage: dict(values) for stage, values in sorted(self._stages.items())}}


@contextmanager
def chat_operation_timing_scope() -> Iterator[None]:
    """Keep concurrent operations isolated; diagnostics cannot reject a turn."""
    try:
        token = _ACTIVE.set(ChatOperationTiming())
    except Exception:
        yield
        return
    try:
        yield
    finally:
        try:
            _ACTIVE.reset(token)
        except Exception:
            pass


@contextmanager
def observe_chat_timing(stage: str) -> Iterator[None]:
    recorder = None
    started = None
    try:
        recorder = _ACTIVE.get()
        if recorder is not None and stage in _STAGES:
            started = time.monotonic()
    except Exception:
        pass
    try:
        yield
    finally:
        if recorder is not None and started is not None:
            try:
                recorder.record(stage, time.monotonic() - started)
            except Exception:
                pass


def attach_chat_timing(payload: dict) -> None:
    """Add a snapshot before publication without replacing existing metrics."""
    try:
        recorder = _ACTIVE.get()
        snapshot = recorder.snapshot() if recorder is not None else None
        if snapshot is None:
            return
        existing = payload.get("metrics")
        if existing is not None and not isinstance(existing, Mapping):
            return
        metrics = dict(existing) if existing is not None else {}
        if "chatTiming" in metrics:
            return
        metrics["chatTiming"] = snapshot
        payload["metrics"] = metrics
    except Exception:
        pass


def chat_timing_result_projection(payload: Mapping) -> dict[str, object]:
    """Allow only fixed numeric timing fields into operation results/events."""
    try:
        metrics = payload.get("metrics")
        timing = metrics.get("chatTiming") if isinstance(metrics, Mapping) else None
        if (not isinstance(timing, Mapping)
                or timing.get("schemaVersion") != "chat-operation-timing/v1"
                or not isinstance(timing.get("truncated"), bool)):
            return {}
        stages = timing.get("stages")
        if (not isinstance(stages, Mapping) or not stages or not set(stages) <= _STAGES):
            return {}
        projected = {}
        for stage, values in stages.items():
            if not isinstance(values, Mapping) or set(values) != {"count", "sum", "max"}:
                return {}
            if any(not isinstance(value, int) or isinstance(value, bool) or value < 0
                   for value in values.values()):
                return {}
            if (not 1 <= values["count"] <= _MAX_OBSERVATIONS
                    or not values["max"] <= values["sum"] <= _MAX_MILLIS):
                return {}
            projected[stage] = {key: values[key] for key in ("count", "sum", "max")}
        return {"metrics": {"chatTiming": {
            "schemaVersion": "chat-operation-timing/v1", "truncated": timing["truncated"],
            "stages": projected}}}
    except Exception:
        return {}
