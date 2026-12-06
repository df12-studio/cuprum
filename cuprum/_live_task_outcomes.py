"""Publishing a live run task's outcome to its observers.

A stream consumer and the stdin writer both end on their own schedule, and a
live byte handle must learn about a failure without waiting for settlement to
start. The two callbacks here are the done-callback half of that contract: a
consumer publishes to its reader, while the writer asks for the child to be
stopped and leaves its `StdinSourceError` for settlement.

The name avoids ``_subprocess_task_outcomes``, which the subprocess
supervisor already owns for its own, different task-outcome questions.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import typing as typ

from cuprum._subprocess_rendezvous import _stdin_writer_failure

if typ.TYPE_CHECKING:
    from cuprum._stream_live import _LiveStreamSink, _StopRequest
    from cuprum._subprocess_execution import _SubprocessExecution
    from cuprum.echo_events import EchoStream

__all__ = [
    "_publish_consumer_outcome",
    "_publish_writer_failure",
    "_report_live_consumer_stop",
]

#: A live drain and its echo diagnostics share the stream logger. The record
#: carries bounded fields only: the execution id, the stream, and the
#: failure's class. Payload bytes and raw messages never travel.
_LOGGER = logging.getLogger("cuprum.stream")


def _publish_consumer_outcome(
    tap: _LiveStreamSink,
    task: asyncio.Task[typ.Any],
) -> None:
    """Publish a consumer task's failure, or confirm the end it observed.

    A failed task reports ``FAILED`` immediately, so a reader is never left
    waiting for settlement to notice it. A successful task confirms the end it
    noted during its final read, which is what keeps a finalization failure
    from following a reader-visible EOF. Cancellation is teardown's ordinary
    stop and publishes nothing.
    """
    if task.cancelled():
        return
    error = _stdin_writer_failure(task)
    if error is not None:
        if tap.on_failure is not None:
            tap.on_failure(error)
        return
    if tap.on_complete is not None:
        tap.on_complete()


def _publish_writer_failure(
    stop: _StopRequest,
    task: asyncio.Task[None],
) -> None:
    """Request a stop when the stdin writer ended with a failure.

    Cancellation is the run's own teardown and requests nothing. The writer has
    already published its error to the log settlement races, so this adds the
    held-handle half: a child blocked on a pipe the failed writer left behind.
    """
    error = _stdin_writer_failure(task)
    if error is not None:
        stop.request(error)


def _report_live_consumer_stop(
    execution: _SubprocessExecution,
    stream: EchoStream,
    error: BaseException,
) -> None:
    """Record the consumer failure that stopped a held child.

    The record fires once, from the stop itself, so it describes a child that
    was actually being stopped rather than every consumer that ever failed. It
    carries the run's correlation token, the stream, and the failure's class;
    the error message can hold caller data, so it stays out of the log.

    Parameters
    ----------
    execution : _SubprocessExecution
        The run's bundle, read for its observation's execution id.
    stream : EchoStream
        The stream whose consumer failed.
    error : BaseException
        The consumer's failure; only its class name is recorded.
    """
    error_type = type(error).__name__
    # Best-effort: a raising handler must not stop the stop's caller from
    # reconciling the run or finalizing its settlement.
    with contextlib.suppress(Exception, asyncio.CancelledError):
        _LOGGER.warning(
            "live_consumer_failed_child_stopped exec_id=%s stream=%s error=%s",
            execution.observation.exec_id,
            stream,
            error_type,
            extra={
                "cuprum_exec_id": str(execution.observation.exec_id),
                "cuprum_stream": str(stream),
                "cuprum_error_type": error_type,
            },
        )
