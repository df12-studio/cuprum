"""Reclaiming a child whose start failed before a handle existed.

The child is spawned before its start event and its stream tasks are attached.
A failure in either step leaves no handle to settle, so this reclaim is the only
route that can stop the child and close the parent's read pipes. Keeping it
beside the spawn record rather than inside it gives the reclaim diagnostics
their own home and leaves both files inside the repository's size limit.
"""

from __future__ import annotations

import typing as typ

if typ.TYPE_CHECKING:
    import asyncio

    from cuprum._subprocess_spawn import _SubprocessExecution

__all__ = ["_reclaim_failed_start"]


async def _reclaim_failed_start(
    process: asyncio.subprocess.Process,
    execution: _SubprocessExecution,
    startup_error: BaseException,
    *,
    operation_name: str,
) -> None:
    """Terminate and reap a child whose announcement or attachment failed.

    The imports are local so this module and the control and abandon modules
    do not import each other at module scope. Termination is transactional with
    attachment: whatever it managed to start before failing has already
    reclaimed itself, so the child is the only thing left to own here. Its
    output transports are released in a ``finally`` because a descendant that
    inherited a pipe could otherwise keep the parent's read descriptor open
    for the life of the process; no handle exists to settle that run.

    The whole sequence is shielded, so a cancellation arrives only after the
    child is stopped and the pipes are released. An ordinary reclaim failure is
    attached to *startup_error* rather than replacing it, and it is reported on
    the reclaim channel: a child or descriptor that survived a failed start is
    exactly the kind of state an operator must still be able to see. Only the
    stage that failed is named, because the object is published in two events
    and a metric label would otherwise grow by one series per step.

    *operation_name* names the public start operation being reclaimed
    (``start`` or ``start_bytes``); it is a bounded literal at both call sites.

    Parameters
    ----------
    process : asyncio.subprocess.Process
        The child the failed start had already spawned.
    execution : _SubprocessExecution
        The run's bundle, read for the observation that carries the execution
        id and receives the ``teardown_error`` event.
    startup_error : BaseException
        The error the start is already raising; reclaim failures are notes on
        it rather than replacements.
    operation_name : str
        The bounded public operation name for the log record.
    """
    from cuprum._process_handle.control import _terminate_shielded
    from cuprum._process_lifecycle import _shielded_cleanup
    from cuprum._reclaim_reporting import _report_reclaim_failure
    from cuprum._subprocess_startup_abandon import _release_output_transports

    def report_step(
        operation: typ.Literal["terminate", "transport_close"],
        error: BaseException,
    ) -> None:
        """Note and report one failed reclaim step without raising it."""
        startup_error.add_note(f"failed-start reclaim raised {error!r}")
        _report_reclaim_failure(
            process,
            execution,
            operation=operation,
            error=error,
            start_operation=operation_name,
        )

    async def reclaim() -> None:
        try:
            try:
                await _terminate_shielded(
                    process,
                    execution.ctx.cancel_grace,
                    owns_group=execution.owns_process_group,
                    observation=execution.observation,
                )
            except Exception as error:  # ruff: ignore[blind-except] - reported and noted; the startup error is the outcome
                report_step("terminate", error)
        finally:
            try:
                await _release_output_transports(process, execution)
            except Exception as error:  # ruff: ignore[blind-except] - reported and noted; the startup error is the outcome
                report_step("transport_close", error)

    try:
        await _shielded_cleanup(reclaim())
    except Exception as reclaim_error:  # ruff: ignore[blind-except] - any cleanup failure is noted; the startup error is the outcome
        startup_error.add_note(f"failed-start reclaim raised {reclaim_error!r}")
