"""Content-free lifecycle wall spans in the existing application log.

Spans are inclusive: parent and child durations must never be added. Publication
includes its refresh and commit; render validation includes semaphore wait.
There is no operation-queue estimate, provider timing, or durable state write.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
import json
import logging
import math
import time
import uuid

LOGGER = logging.getLogger(__name__)
_STAGES = frozenset({"pagePrepareWallMillis", "renderValidationWallMillis",
                     "renderQueueWaitMillis", "publicationWallMillis"})
_LIMIT = 4096
_MAX_MILLIS = 30 * 24 * 60 * 60 * 1000
_ACTIVE = ContextVar("svg_lifecycle_timing", default=None)
_FRAME = ContextVar("svg_lifecycle_timing_frame", default=None)
_PHASE = ContextVar("svg_lifecycle_timing_phase", default="prepare")
_PAGE = ContextVar("svg_lifecycle_timing_page", default=None)


def lifecycle_clock():
    try:
        return time.monotonic() if _ACTIVE.get() is not None else None
    except Exception:
        return None


def _frame(stage):
    state = _ACTIVE.get()
    if state is None or stage not in _STAGES or state["count"] >= _LIMIT:
        return None
    state["count"] += 1
    parent = _FRAME.get()
    return {"operationId": state["operationId"], "attempt": state["attempt"],
            "span": state["count"], "parentSpan": parent["span"] if parent else None,
            "page": _PAGE.get(), "phase": _PHASE.get(), "stage": stage, "reused": 0}


def _emit(frame, started, completed):
    if frame is None or started is None:
        return
    elapsed = time.monotonic() - started
    if not math.isfinite(elapsed):
        return
    millis = max(0, round(elapsed * 1000))
    payload = {"schemaVersion": "svg-lifecycle-timing/v1", **frame,
               "wallMillis": min(_MAX_MILLIS, millis), "completed": int(completed),
               "clamped": int(millis > _MAX_MILLIS), "inclusive": 1}
    LOGGER.info("svg_lifecycle_timing %s", json.dumps(payload, separators=(",", ":")))


def record_lifecycle_elapsed(stage, started):
    """Record an actual completed boundary, such as entering the render semaphore."""
    try:
        if started is not None:
            _emit(_frame(stage), started, True)
    except Exception:
        pass


def mark_lifecycle_page_reused():
    try:
        frame = _FRAME.get()
        if frame is not None and frame["stage"] == "pagePrepareWallMillis":
            frame["reused"] = 1
    except Exception:
        pass


@contextmanager
def lifecycle_timing_scope(claim):
    tokens = []
    try:
        # Even an unavailable diagnostic identity must not inherit a parent's run.
        tokens.append((_ACTIVE, _ACTIVE.set(None)))
        tokens.append((_FRAME, _FRAME.set(None)))
        tokens.append((_PAGE, _PAGE.set(None)))
        tokens.append((_PHASE, _PHASE.set("prepare")))
        operation_id = str(uuid.UUID(str(claim.operation_id)))
        attempt = claim.attempt_number
        if type(attempt) is int and 1 <= attempt <= 1_000_000:
            tokens.append((_ACTIVE, _ACTIVE.set({"operationId": operation_id,
                                                 "attempt": attempt, "count": 0})))
    except Exception:
        pass
    try:
        yield
    finally:
        for variable, token in reversed(tokens):
            try:
                variable.reset(token)
            except Exception:
                pass


@contextmanager
def observe_lifecycle_stage(stage, *, phase=None, page=None):
    tokens = []
    frame = started = None
    completed = False
    try:
        if phase in {"prepare", "publication"}:
            tokens.append((_PHASE, _PHASE.set(phase)))
        if type(page) is int and 0 <= page <= 1000:
            tokens.append((_PAGE, _PAGE.set(page)))
        started = lifecycle_clock()
        frame = _frame(stage)
        if frame is not None:
            tokens.append((_FRAME, _FRAME.set(frame)))
    except Exception:
        pass
    try:
        yield
        completed = True
    finally:
        try:
            _emit(frame, started, completed)
        except Exception:
            pass
        finally:
            for variable, token in reversed(tokens):
                try:
                    variable.reset(token)
                except Exception:
                    pass


def lifecycle_operation_timing(function):
    @wraps(function)
    async def wrapped(self, context, *args, **kwargs):
        with lifecycle_timing_scope(getattr(context, "claim", None)):
            return await function(self, context, *args, **kwargs)
    return wrapped


def lifecycle_page_timing(function):
    @wraps(function)
    async def wrapped(*args, **kwargs):
        with observe_lifecycle_stage("pagePrepareWallMillis", page=kwargs.get("index")):
            return await function(*args, **kwargs)
    return wrapped
