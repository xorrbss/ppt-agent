"""Product wire port from admitted worker jobs into the trusted executor.

The dispatcher owns fair scheduling and the complete immutable job/result wire
binding.  A platform transport must stage the supplied ArtifactRef, supervise
the process tree, and return stdout bytes; no direct subprocess fallback is
selected by this module.
"""

from __future__ import annotations

import asyncio
from collections import deque
from contextlib import suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
import time
from typing import Mapping, Protocol, Sequence
import uuid

from services.isolated_worker_contracts import IsolatedWorkerJob
from services.trusted_executor.contracts import (
    ExecutionIdentity,
    ResourceLimits,
    SandboxFilesystemSpec,
    SandboxLaunchSpec,
    SandboxPolicy,
)
from services.trusted_executor.product_adapter import (
    ProductExecutionResult,
    TrustedExecutorProductAdapter,
    TrustedExecutorWorkItem,
)
from services.trusted_executor.weighted_scheduler import ScheduledOperation
from utils.hashing import sha256_hex


class TrustedWorkerWireError(RuntimeError):
    def __init__(
        self,
        code: str,
        *,
        resource_metrics: Mapping[str, object] | None = None,
    ) -> None:
        self.code = code
        self.resource_metrics = dict(resource_metrics or {})
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class TrustedWorkerWireResult:
    stdout: bytes
    exit_code: int = 0
    resource_metrics: Mapping[str, object] = field(default_factory=dict)


class TrustedWorkerWireTransport(Protocol):
    async def execute(
        self,
        *,
        work_item: TrustedExecutorWorkItem,
        job: IsolatedWorkerJob,
        payload: bytes,
        environment: Mapping[str, str],
    ) -> TrustedWorkerWireResult: ...


@dataclass(slots=True)
class _PendingDispatch:
    work_item: TrustedExecutorWorkItem
    job: IsolatedWorkerJob
    payload: bytes
    environment: Mapping[str, str]
    result: asyncio.Future[TrustedWorkerWireResult]
    enqueued_monotonic: float
    runner: asyncio.Task[object] | None = None
    submitted: bool = False
    deadline_expired: asyncio.Event = field(default_factory=asyncio.Event)


# Bound by the dispatcher for the duration of one transport call.  When the
# dispatcher's clock observes the job's immutable deadline first, it sets the
# event before cancelling the transport, so the transport terminates the process
# tree as a deadline and reports its resource evidence instead of treating the
# cancellation as an arbitrary one (shutdown, caller cancel).
_DISPATCH_DEADLINE: ContextVar[asyncio.Event | None] = ContextVar(
    "trusted_worker_dispatch_deadline", default=None
)


def _transport_outcome(dispatch: _PendingDispatch) -> TrustedWorkerWireError | None:
    """The wire error a dispatched transport ended with, if it ended with one."""

    result = dispatch.result
    if not result.done() or result.cancelled():
        return None
    error = result.exception()
    return error if isinstance(error, TrustedWorkerWireError) else None


def dispatch_deadline_expired() -> bool:
    """True when the current transport call is being cancelled by the job deadline."""

    deadline = _DISPATCH_DEADLINE.get()
    return deadline is not None and deadline.is_set()


# The export role is the only place a browser and an OOXML assembler may run
# for a public request (decision `public-export.hybrid-in-isolated-lane`), so it
# carries a browser-sized budget. Every other role keeps the tighter converter
# budget. These stay hard ceilings, not opt-outs.
#
# The 2 GiB default was sized when this role only rebuilt a raster deck from
# PNGs with python-pptx. A browser-driven assembly of a 35-slide deck holds
# ~28 Chrome processes at two-way concurrency, which commits about 3 GiB
# job-wide; at that ceiling renderers are refused memory, retried, and the deck
# budget expires with half its slides demoted to raster. The job memory limit
# is a hard OS ceiling either way — it is only its size that was wrong.
_ROLE_RESOURCE_BUDGETS: dict[str, tuple[int, int, int]] = {
    "export": (8 * 1024 * 1024 * 1024, 96, 1800),
}
_DEFAULT_RESOURCE_BUDGET = (2 * 1024 * 1024 * 1024, 32, 600)


def _role_resource_limits(role: str, deadline_seconds: int) -> ResourceLimits:
    memory_bytes, process_limit, maximum_deadline = _ROLE_RESOURCE_BUDGETS.get(
        role, _DEFAULT_RESOURCE_BUDGET
    )
    return ResourceLimits(
        memory_bytes=memory_bytes,
        process_limit=process_limit,
        deadline_seconds=min(deadline_seconds, maximum_deadline),
        temporary_bytes=512 * 1024 * 1024,
    )


class TrustedWorkerDispatcher:
    """Serialize scheduler bookkeeping while allowing cap-safe wire concurrency."""

    def __init__(
        self,
        *,
        adapter: TrustedExecutorProductAdapter,
        transport: TrustedWorkerWireTransport,
        staging_root: Path,
        node_id: str,
    ) -> None:
        root = Path(staging_root)
        if not root.is_absolute() or not node_id.strip():
            raise ValueError("trusted worker dispatcher configuration is invalid")
        self._adapter = adapter
        self._transport = transport
        self._staging_root = root
        self._node_id = node_id.strip()
        self._dispatch_lock = asyncio.Lock()
        self._pending: dict[str, deque[_PendingDispatch]] = {}

    async def execute(
        self,
        *,
        job: IsolatedWorkerJob,
        presentation_id: uuid.UUID,
        payload: bytes,
        command: Sequence[str],
        environment: Mapping[str, str],
    ) -> TrustedWorkerWireResult:
        if not command or not Path(command[0]).is_absolute():
            raise TrustedWorkerWireError("trusted worker executable must be absolute")
        attempt_scope = sha256_hex(job.attempt_token.encode("utf-8"))[:16]
        dispatch_scope = sha256_hex((
                f"{job.operation_id}:{job.role}:{job.fencing_token}:"
                f"{attempt_scope}:{job.input_artifact.artifact_id}:"
                f"{job.input_digest}"
            ).encode("utf-8"))[:24]
        operation_root = (
            self._staging_root
            / str(job.operation_id)
            / job.role
            / f"fence-{job.fencing_token}-{attempt_scope}-{dispatch_scope}"
        )
        input_root = operation_root / "input"
        temporary_root = operation_root / "tmp"
        staged_input = input_root.joinpath(*job.input_artifact.storage_key.split("/"))
        remaining_seconds = job.deadline_epoch_seconds - time.time()
        if remaining_seconds <= 0:
            raise TrustedWorkerWireError("deadline_exceeded")
        deadline_seconds = max(1, int(remaining_seconds))
        executable = Path(command[0])
        arguments = tuple(command[1:])
        launch_spec = SandboxLaunchSpec(
            identity=ExecutionIdentity(
                operation_id=job.operation_id,
                tenant_id=job.input_artifact.tenant_id,
                owner_id=job.input_artifact.owner_id,
                presentation_id=presentation_id,
            ),
            role=job.role,
            executable=executable,
            arguments=arguments,
            limits=_role_resource_limits(job.role, deadline_seconds),
            policy=SandboxPolicy(),
            filesystem=SandboxFilesystemSpec(
                sandbox_root=operation_root,
                input_root=input_root,
                temporary_root=temporary_root,
                staged_inputs=(staged_input,),
            ),
        )
        work_item = TrustedExecutorWorkItem(
            scheduling=ScheduledOperation(
                operation_id=str(job.operation_id),
                node_id=self._node_id,
                tenant_id=job.input_artifact.tenant_id,
                owner_id=str(job.input_artifact.owner_id),
                presentation_id=str(presentation_id),
                dispatch_id=f"{job.operation_id}:{dispatch_scope}",
            ),
            launch_spec=launch_spec,
        )
        scheduling_key = work_item.scheduling.scheduling_key
        dispatch = _PendingDispatch(
            work_item=work_item,
            job=job,
            payload=payload,
            environment=dict(environment),
            result=asyncio.get_running_loop().create_future(),
            enqueued_monotonic=time.monotonic(),
        )
        async with self._dispatch_lock:
            queue = self._pending.setdefault(scheduling_key, deque())
            queue.append(dispatch)
            if len(queue) == 1:
                self._submit_locked(dispatch)
        try:
            # Queue time belongs to the immutable job deadline too.  A blocked
            # reservation must expire without waiting for another job to finish.
            async with asyncio.timeout(remaining_seconds):
                await asyncio.shield(self._pump())
                return await asyncio.shield(dispatch.result)
        except TimeoutError as error:
            # Tell a running transport that this cancellation is the deadline,
            # so it ends with the supervisor's termination evidence.
            dispatch.deadline_expired.set()
            try:
                await self._cancel(scheduling_key, dispatch)
            except TrustedWorkerWireError:
                if _transport_outcome(dispatch) is None:
                    raise
            terminated = _transport_outcome(dispatch)
            if terminated is not None:
                # Keep the transport's own cause (the supervisor's verdict).
                raise terminated from terminated.__cause__
            # Still queued, or cancelled before supervision began: nothing ran,
            # so there is no process evidence to report.
            raise TrustedWorkerWireError("deadline_exceeded") from error
        except asyncio.CancelledError:
            await self._cancel(scheduling_key, dispatch)
            raise

    async def _pump(self) -> None:
        """Reserve every eligible item under the lock, then start transports outside it."""

        gates: list[asyncio.Event] = []
        async with self._dispatch_lock:
            while gate := await self._reserve_one_locked():
                gates.append(gate)
        for gate in gates:
            gate.set()

    async def _reserve_one_locked(self) -> asyncio.Event | None:
        """Make one adapter reservation while ``_dispatch_lock`` is held."""

        selected = asyncio.get_running_loop().create_future()
        transport_gate = asyncio.Event()
        release_lock_owned = False
        selected_dispatch: _PendingDispatch | None = None
        selected_wire_result: TrustedWorkerWireResult | None = None

        async def run(work_item: TrustedExecutorWorkItem) -> ProductExecutionResult:
            nonlocal release_lock_owned, selected_dispatch, selected_wire_result
            scheduling_key = work_item.scheduling.scheduling_key
            queue = self._pending.get(scheduling_key)
            selected_dispatch = queue[0] if queue else None
            if selected_dispatch is None or selected_dispatch.work_item is not work_item:
                raise TrustedWorkerWireError("trusted worker dispatch identity mismatch")
            selected.set_result(selected_dispatch)
            await transport_gate.wait()
            deadline_binding = _DISPATCH_DEADLINE.set(selected_dispatch.deadline_expired)
            try:
                # Stop this clock before staging, execution, teardown and upload.
                # Measuring after transport mislabeled all worker time as queueing.
                queue_wait_ms = round(
                    max(0.0, time.monotonic() - selected_dispatch.enqueued_monotonic)
                    * 1000,
                    3,
                )
                wire_result = await self._transport.execute(
                    work_item=work_item,
                    job=selected_dispatch.job,
                    payload=selected_dispatch.payload,
                    environment=selected_dispatch.environment,
                )
                selected_wire_result = TrustedWorkerWireResult(
                    stdout=wire_result.stdout,
                    exit_code=wire_result.exit_code,
                    resource_metrics={
                        **wire_result.resource_metrics,
                        "trustedDispatchId": work_item.scheduling.scheduling_key,
                        "trustedSchedulerQueueWaitMs": queue_wait_ms,
                    },
                )
                return ProductExecutionResult(
                    status="completed",
                    exit_code=selected_wire_result.exit_code,
                )
            finally:
                _DISPATCH_DEADLINE.reset(deadline_binding)
                # The adapter releases its generation-fenced reservation immediately
                # after this callback returns.  Reacquire the bookkeeping lock so the
                # release and the next fair selection cannot interleave.
                await self._dispatch_lock.acquire()
                release_lock_owned = True

        async def execute_reserved() -> object:
            try:
                executed = await self._adapter.execute_next(run)
                if executed is not None and executed.result.status != "completed":
                    raise TrustedWorkerWireError("trusted worker execution failed")
                if executed is not None:
                    if selected_dispatch is None or selected_wire_result is None:
                        raise TrustedWorkerWireError("trusted worker was not dispatched")
                    if not selected_dispatch.result.done():
                        selected_dispatch.result.set_result(selected_wire_result)
                return executed
            except BaseException as error:
                if selected_dispatch is not None and not selected_dispatch.result.done():
                    if isinstance(error, asyncio.CancelledError):
                        selected_dispatch.result.cancel()
                    else:
                        selected_dispatch.result.set_exception(error)
                raise
            finally:
                if release_lock_owned:
                    if selected_dispatch is not None:
                        scheduling_key = (
                            selected_dispatch.work_item.scheduling.scheduling_key
                        )
                        queue = self._pending.get(scheduling_key)
                        if queue and queue[0] is selected_dispatch:
                            queue.popleft()
                            if queue:
                                self._submit_locked(queue[0])
                            else:
                                self._pending.pop(scheduling_key, None)
                    self._dispatch_lock.release()
                    await self._pump()

        runner = asyncio.create_task(execute_reserved())
        runner.add_done_callback(
            lambda task: None if task.cancelled() else task.exception()
        )
        selection_waiter = asyncio.ensure_future(asyncio.shield(selected))
        done, _ = await asyncio.wait(
            {runner, selection_waiter},
            return_when=asyncio.FIRST_COMPLETED,
        )
        if runner in done:
            selection_waiter.cancel()
            with suppress(asyncio.CancelledError):
                await selection_waiter
            executed = await runner
            if executed is not None:
                raise TrustedWorkerWireError("trusted worker selection was not observed")
            return None

        dispatch = await selection_waiter
        dispatch.runner = runner
        return transport_gate

    async def _cancel(
        self,
        scheduling_key: str,
        dispatch: _PendingDispatch,
    ) -> None:
        runner: asyncio.Task[object] | None = None
        async with self._dispatch_lock:
            queue = self._pending.get(scheduling_key)
            if queue is None or dispatch not in queue:
                return
            runner = dispatch.runner
            if runner is None:
                if dispatch.submitted:
                    if not self._adapter.cancel_pending(scheduling_key):
                        raise TrustedWorkerWireError(
                            "trusted worker pending cancellation failed"
                        )
                    if queue[0] is not dispatch:
                        raise TrustedWorkerWireError(
                            "trusted worker pending order mismatch"
                        )
                    queue.popleft()
                    if queue:
                        self._submit_locked(queue[0])
                else:
                    queue.remove(dispatch)
                if not queue:
                    self._pending.pop(scheduling_key, None)
                dispatch.result.cancel()
            else:
                runner.cancel()
        if runner is not None:
            with suppress(asyncio.CancelledError):
                await asyncio.shield(runner)
        await self._pump()

    def _submit_locked(self, dispatch: _PendingDispatch) -> None:
        self._adapter.submit(dispatch.work_item)
        dispatch.submitted = True


__all__ = [
    "TrustedWorkerDispatcher",
    "TrustedWorkerWireError",
    "TrustedWorkerWireResult",
    "TrustedWorkerWireTransport",
    "dispatch_deadline_expired",
]
