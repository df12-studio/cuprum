"""External guards for owned-child cleanup in lifetime-budget tests.

The in-suite pytest timeout bounds a whole test, but a wedged recipe can block
inside ``asyncio.run`` while the child it should have stopped keeps running.
:class:`ExternalWatchdog` is independent of the event loop: a daemon thread
kills every recorded process whose identity-safe handle was retained when the
bound expires, which unblocks the body, and the context manager then reports
the expiry. It also kills and reports any such process that survives an
otherwise successful body, so a child, descendant, reader, or writer that
outlived owned cleanup is never silent. A process recorded without a ``pidfd``
is reported but never signalled by numeric PID, which may since have named an
unrelated replacement.

The task checks complement the process check. A run that leaves a reader,
writer, or watchdog pending fails :func:`assert_owned_cleanup`, and the loop
exception recorder catches a task failure no caller retrieved. Both belong
beside the process guard because they answer the same question: did owned
cleanup actually finish?

The process guard signals only through an identity-safe ``pidfd``. A platform
without pidfds cannot stop a blocked child without risking a recycled PID, so
:class:`ExternalWatchdog` refuses to start there rather than defer a failure
to a context exit a wedged body may never reach. The cases that need the guard
skip on such a platform.

The process predicates themselves stay in :mod:`tests.helpers.timeouts`, which
owns the child fixtures and the shared ``pending_tasks`` helper.
"""

from __future__ import annotations

import asyncio
import contextlib
import gc
import os
import signal
import threading
import time
import typing as typ

from tests.helpers.live_byte_support import wait_ended
from tests.helpers.timeouts import pending_tasks, process_is_running

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import types
    from pathlib import Path


_RECLAIM_GRACE_S = 60.0
"""How long the guard waits for a parent's reclaim acknowledgement before
 treating it as a survivor. The parent is the only identity-safe route to its
 descendant, so killing it early can strand that descendant."""


class ExternalCleanupUnavailableError(RuntimeError):
    """Raised when a recorded process cannot be signalled identity-safely."""


class ReclaimUnconfirmedError(ExternalCleanupUnavailableError):
    """Raised when a parent-mediated reclaim was requested but not acknowledged.

    The parent is the only identity-safe route to the descendant. Terminating it
    before it acknowledges would remove that route, so the ownership context
    leaves it running and reports this failure instead.
    """


class ExternalWatchdog:
    """Fail a case whose owned child outlives a hard external bound.

    The in-suite pytest timeout bounds a whole test, but a wedged recipe can
    block inside ``asyncio.run`` while the child it should have stopped keeps
    running. This watchdog is independent of the event loop: a daemon thread
    kills every recorded process whose identity-safe handle was retained when
    the bound expires, which unblocks the body, and the context manager then
    reports the expiry. It also kills and reports any such process that
    survives an otherwise successful body, so a child, descendant, reader, or
    writer that outlived owned cleanup is never silent. A process recorded
    without a ``pidfd`` is reported but never signalled by numeric PID, which
    may since have named an unrelated replacement.

    Record the direct child as soon as its PID is known, and record a
    descendant as soon as its pid file reveals it. The context manager checks
    exactly the PIDs recorded — it cannot discover an unrecorded descendant.
    """

    def __init__(self, seconds: float, *, context: str) -> None:
        """Create a watchdog that expires after *seconds*."""
        self._seconds = max(0.1, seconds)
        self._context = context
        self._pids: dict[int, bool] = {}
        self._pidfds: dict[int, int] = {}
        self._reclaim_acks: dict[int, Path] = {}
        self._lock = threading.Lock()
        self._expired = threading.Event()
        self._snapshot_done = threading.Event()
        self._timer: threading.Timer | None = None

    def __enter__(self) -> ExternalWatchdog:
        """Start the timer and return this watchdog for recording.

        Returns
        -------
        ExternalWatchdog
            This watchdog, ready for recording.

        Raises
        ------
        ExternalCleanupUnavailableError
            If the platform has no identity-safe ``pidfd``. Expiry could not
            stop a blocked child without risking a recycled PID, and a refusal
            reported only at context exit would never reach a wedged body.
        """
        if not pidfds_available():
            message = (
                f"{self._context}: identity-safe pidfds are unavailable; "
                "refusing external cleanup that could signal a recycled PID"
            )
            raise ExternalCleanupUnavailableError(message)
        self._timer = threading.Timer(self._seconds, self._expire)
        self._timer.name = f"external-watchdog:{self._context}"
        self._timer.daemon = True
        self._timer.start()
        return self

    def record(self, pid: int | None, *, owned: bool = True) -> None:
        """Record a PID that must be gone when owned cleanup finishes.

        ``owned`` distinguishes the direct child, whose owner must reap it,
        from a descendant, whose zombie may be left to an inheritor. An
        identity-safe ``pidfd`` is retained where the platform provides one,
        so a recycled PID cannot be signalled in place of the recorded process.

        A non-positive PID is refused: ``os.kill(-1, SIGKILL)`` would signal
        every process the test user may signal, and PID 0 the caller's own
        process group. A PID recorded after expiry is signalled immediately
        through its retained ``pidfd``, because the expiry snapshot has already
        been taken; without one, the guard refuses to signal it rather than
        risk a recycled PID.

        Raises
        ------
        ValueError
            If *pid* is zero or negative.
        ExternalCleanupUnavailableError
            If the platform cannot supply an identity-safe handle for a
            process that has not been reported gone. The observer failure
            propagates to the ownership context, which settles the started
            child without signalling a recycled PID.
        """  # ruff: ignore[docstring-extraneous-exception] - _open_pidfd raises the instance this helper propagates
        if pid is None:
            return
        if pid <= 0:
            message = f"{self._context}: refusing non-positive PID {pid}"
            raise ValueError(message)
        pidfd = _open_pidfd(pid)
        with self._lock:
            self._pids.setdefault(pid, owned)
            if pidfd is not None:
                self._pidfds.setdefault(pid, pidfd)
            expired = self._expired.is_set()
        if expired:
            self.kill(pid)

    def expect_reclaim(self, pid: int, ack: Path) -> None:
        """Wait for *ack* before treating *pid* as a recorded survivor.

        The guard must not kill a parent that is still reclaiming its own
        descendant: doing so removes the only identity-safe route to it.
        """
        with self._lock:
            self._reclaim_acks[pid] = ack

    def _wait_for_reclaim(self, pid: int) -> bool:
        """Wait for a pending reclaim acknowledgement, reporting whether it came."""
        with self._lock:
            ack = self._reclaim_acks.get(pid)
        if ack is None:
            return False
        deadline = time.monotonic() + _RECLAIM_GRACE_S
        while time.monotonic() < deadline:
            if ack.exists():
                return True
            time.sleep(0.02)
        return ack.exists()

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: types.TracebackType | None,
    ) -> None:
        """Stop the timer, then fail on expiry or a surviving recorded PID."""
        if self._timer is not None:
            self._timer.cancel()
            # ``cancel`` only stops a callback that has not begun. Joining
            # settles one already running, so the expiry check below cannot
            # miss a callback that is about to set the flag.
            self._timer.join()
        pids = self._snapshot()
        try:
            if self._expired.is_set():
                refused = self._kill_all(pids)
                signalled = sorted(pid for pid in pids if pid not in refused)
                message = (
                    f"{self._context}: external watchdog expired after "
                    f"{self._seconds:.2f}s; killed {signalled}"
                )
                message += _refusal_note(refused)
                raise AssertionError(message) from exc
            survivors = [pid for pid in pids if not self._has_stopped(pid)]
            if survivors:
                refused = self._kill_all(survivors)
                message = (
                    f"{self._context}: recorded processes survived owned cleanup: "
                    f"{sorted(survivors)}"
                )
                message += _refusal_note(refused)
                raise AssertionError(message) from exc
        finally:
            self._close_pidfds()

    def _has_stopped(self, pid: int) -> bool:
        """Whether *pid* has stopped, allowing a descendant's zombie to remain.

        Returns
        -------
        bool
            ``True`` when a directly owned child has disappeared, or an
            orphaned descendant has ended (a zombie counts as ended).
        """
        if self._wait_for_reclaim(pid):
            return _wait_for_process_death(pid, seconds=5.0)
        with self._lock:
            owned = self._pids.get(pid, True)
        if owned:
            return _wait_for_process_death(pid, seconds=5.0)
        return wait_ended(pid, 5.0)

    def _expire(self) -> None:
        """Announce expiry and kill every recorded PID."""
        self._expired.set()
        self._kill_all(self._snapshot())
        self._snapshot_done.set()

    def _snapshot(self) -> tuple[int, ...]:
        """Return a stable copy of the recorded PIDs."""
        with self._lock:
            return tuple(self._pids)

    def kill(self, pid: int) -> bool:
        """Kill a recorded process through its retained identity-safe handle.

        Parameters
        ----------
        pid : int
            A process registered with :meth:`record`.

        Returns
        -------
        bool
            ``True`` when a ``pidfd`` was retained and the kill was attempted;
            ``False`` when it was not, because a numeric PID may have been
            recycled and signalling the replacement process is worse than
            leaving cleanup unperformed.
        """
        if self._wait_for_reclaim(pid):
            # The parent completed its own descendant reclaim. Never signal it.
            return True
        with self._lock:
            pidfd = self._pidfds.get(pid)
        if pidfd is None:
            return False
        with contextlib.suppress(OSError):
            signal.pidfd_send_signal(pidfd, signal.SIGKILL)
        return True

    def _kill_all(self, pids: cabc.Iterable[int]) -> tuple[int, ...]:
        """Kill every PID in *pids*, returning those with no safe handle."""
        return tuple(pid for pid in pids if not self.kill(pid))

    def _close_pidfds(self) -> None:
        """Release every retained process handle."""
        with self._lock:
            pidfds = tuple(self._pidfds.values())
            self._pidfds.clear()
        for pidfd in pidfds:
            with contextlib.suppress(OSError):
                os.close(pidfd)


def _refusal_note(refused: cabc.Iterable[int]) -> str:
    """Describe PIDs the guard declined to signal without a safe handle."""
    pids = sorted(refused)
    if not pids:
        return ""
    return f"; refused to signal {pids} without an identity-safe pidfd"


def pidfds_available() -> bool:
    """Whether the platform supplies identity-safe process handles."""
    return hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal")


def _open_pidfd(pid: int) -> int | None:
    """Return an identity-safe handle for *pid*, or ``None`` if it has gone.

    Returns
    -------
    int | None
        The descriptor, or ``None`` when the process has already gone and no
        cleanup can be needed.

    Raises
    ------
    ExternalCleanupUnavailableError
        If the platform or the process refuses a handle for a process that has
        not been reported gone. Continuing without one would leave a blocked
        body with no independent cleanup.
    """
    if not pidfds_available():
        message = "identity-safe pidfds are unavailable"
        raise ExternalCleanupUnavailableError(message)
    try:
        return int(os.pidfd_open(pid))
    except ProcessLookupError:
        return None
    except OSError as exc:
        message = f"cannot open an identity-safe pidfd: {exc}"
        raise ExternalCleanupUnavailableError(message) from exc


def _wait_for_process_death(pid: int, *, seconds: float) -> bool:
    """Wait for *pid* to disappear, reporting whether it did."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not process_is_running(pid):
            return True
        time.sleep(0.05)
    return not process_is_running(pid)


@contextlib.contextmanager
def loop_task_exception_recorder() -> cabc.Iterator[list[str]]:
    """Record the running loop's task-exception reports for one scope.

    ``Task.__del__`` reports a never-retrieved exception through the loop's
    exception handler rather than to a caller, so a dropped task failure is
    invisible unless the handler is captured. The list is yielded for
    :func:`assert_owned_cleanup` to inspect after a forced collection.

    Yields
    ------
    list[str]
        The messages the loop handler reports while the scope is active.
    """
    loop = asyncio.get_running_loop()
    messages: list[str] = []
    previous = loop.get_exception_handler()

    def record_message(
        _loop: asyncio.AbstractEventLoop,
        context: dict[str, object],
    ) -> None:
        """Keep the bounded message, never the task's exception payload."""
        messages.append(str(context.get("message", "")))

    loop.set_exception_handler(record_message)
    try:
        yield messages
    finally:
        loop.set_exception_handler(previous)


def assert_owned_cleanup(loop_messages: cabc.Sequence[str]) -> None:
    """Fail if owned cleanup left running tasks or unobserved task failures.

    The pending-task check catches a reader, writer, or watchdog that was never
    reaped. The forced collection lets ``Task.__del__`` report an exception no
    caller retrieved; only the bounded message is asserted, never an exception
    payload.

    Raises
    ------
    AssertionError
        If a task is still running, or a task's exception was never retrieved.
    """
    pending = pending_tasks()
    if pending:
        message = f"owned cleanup left tasks running: {pending!r}"
        raise AssertionError(message)
    gc.collect()
    never_retrieved = [
        message for message in loop_messages if "never retrieved" in message
    ]
    if never_retrieved:
        message = f"owned cleanup left task exceptions unobserved: {never_retrieved!r}"
        raise AssertionError(message)
