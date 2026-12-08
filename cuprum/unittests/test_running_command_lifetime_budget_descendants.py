"""Descendant ownership and reclaim for the lifetime-budget recipe.

``INHERIT`` documents its containment limit: expiry stops the direct child and
leaves a pipe-holding descendant behind, which the case asserts and then kills.
``OWN_GROUP`` reaches that descendant through the child's group. The readiness
step records a descendant with the external guard; if no identity-safe handle
can be retained, the direct child is asked to reclaim its own descendant and
acknowledge the reap before the ownership context terminates it.
"""

from __future__ import annotations

import asyncio
import contextlib
import signal
import sys
import time
import typing as typ

import pytest

from cuprum import ExecutionContext, ProcessGroupPolicy
from cuprum.sh import SignalAfterExitError
from cuprum.unittests._lifetime_budget_launch_support import _Launch
from cuprum.unittests.test_running_command_lifetime_budget import (
    _BUDGET_S,
    _EXTERNAL_BOUND_S,
    _GRACE_S,
    _PYTHON,
    _STOPPED,
    _arm_after_ready,
    _context,
)
from tests.helpers.lifetime_cleanup import (
    ExternalCleanupUnavailableError,
    ExternalWatchdog,
    assert_owned_cleanup,
    loop_task_exception_recorder,
    pidfds_available,
)
from tests.helpers.live_byte_support import wait_ended
from tests.helpers.timeouts import (
    pipe_holding_child_argv,
    process_is_running,
    wait_for_pid_file,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

    from cuprum._process_handle.state import RunningCommand

pytestmark = [
    pytest.mark.skipif(
        sys.platform == "win32",
        reason="the lifetime recipe's real-child cases need POSIX signals",
    ),
    pytest.mark.skipif(
        not pidfds_available(),
        reason="ExternalWatchdog requires identity-safe pidfds",
    ),
]


def test_inherit_expiry_leaves_a_pipe_holding_descendant(tmp_path: Path) -> None:
    """``INHERIT`` stops the direct child and leaves its descendant behind.

    That is the documented containment limit rather than a leak the recipe can
    fix: no process group is signalled, so a descendant holding the inherited
    pipes survives. The case asserts the survivor explicitly and then kills it,
    so the external watchdog and the leak check can still insist the direct
    child and the run's own tasks are gone.
    """
    pid_file = tmp_path / "grandchild.pid"
    with ExternalWatchdog(_EXTERNAL_BOUND_S, context="INHERIT descendant") as guard:

        async def run_case() -> None:
            """Expire an INHERIT run and inspect the surviving descendant."""
            with loop_task_exception_recorder() as loop_messages:
                handles: list[RunningCommand] = []
                handle, expiry = await _arm_after_ready(
                    _Launch(
                        _PYTHON(*pipe_holding_child_argv(pid_file)),
                        _context(),
                        _recording_observer(guard, handles),
                    ),
                    _record_descendant(
                        _DescendantWatch(
                            pid_file=pid_file,
                            guard=guard,
                            context="INHERIT",
                            handles=handles,
                            reclaim=True,
                        )
                    ),
                    _wait_for_descendant,
                    budget=_BUDGET_S,
                )
                descendant = wait_for_pid_file(pid_file, seconds=5, context="INHERIT")
                assert expiry is not None
                recorded = handle.result
                assert recorded is not None, "the stopped child must be recorded"
                assert recorded.exit_code in _STOPPED
                assert process_is_running(descendant), (
                    "INHERIT signals no group, so the pipe-holding descendant "
                    "survives; this is the documented limit, not a clean teardown"
                )
                assert_owned_cleanup(loop_messages)
                _kill_descendant(guard, descendant)
                assert wait_ended(descendant, 5.0), (
                    "the killed descendant must count as ended even if its "
                    "adopter has not reaped the zombie yet"
                )

        asyncio.run(run_case())


def test_own_group_expiry_reclaims_a_pipe_holding_descendant(
    tmp_path: Path,
) -> None:
    """``OWN_GROUP`` reaches a descendant that stayed in the child's group.

    The same child as the ``INHERIT`` case is spawned as a group leader, so the
    expiry's escalation reaches the descendant and the drain does not have to
    wait out the pipe.
    """
    pid_file = tmp_path / "grandchild.pid"
    with ExternalWatchdog(_EXTERNAL_BOUND_S, context="OWN_GROUP descendant") as guard:

        async def run_case() -> None:
            """Expire an OWN_GROUP run and inspect the reclaimed descendant."""
            with loop_task_exception_recorder() as loop_messages:
                context = ExecutionContext(
                    cancel_grace=_GRACE_S,
                    process_group=ProcessGroupPolicy.OWN_GROUP,
                )
                handles: list[RunningCommand] = []
                handle, expiry = await _arm_after_ready(
                    _Launch(
                        _PYTHON(*pipe_holding_child_argv(pid_file)),
                        context,
                        _recording_observer(guard, handles),
                    ),
                    _record_descendant(
                        _DescendantWatch(
                            pid_file=pid_file,
                            guard=guard,
                            context="OWN_GROUP",
                            handles=handles,
                            reclaim=False,
                        )
                    ),
                    _wait_for_descendant,
                    budget=_BUDGET_S,
                )
                descendant = wait_for_pid_file(pid_file, seconds=5, context="OWN_GROUP")
                assert expiry is not None
                recorded = handle.result
                assert recorded is not None, "the stopped child must be recorded"
                assert recorded.exit_code in _STOPPED
                assert wait_ended(descendant, 5.0), (
                    "the owned group's descendant must end, allowing a zombie "
                    "left to an adopter that has not reaped it yet"
                )
                assert_owned_cleanup(loop_messages)

        asyncio.run(run_case())


class _DescendantWatch(typ.NamedTuple):
    """What one readiness step needs to register a descendant."""

    pid_file: Path
    guard: ExternalWatchdog
    context: str
    handles: list[RunningCommand]
    reclaim: bool


def _record_descendant(
    watch: _DescendantWatch,
) -> cabc.Callable[[], cabc.Coroutine[typ.Any, typ.Any, None]]:
    """Return a readiness step that records the descendant with the guard.

    If no identity-safe handle can be retained for the descendant, a
    ``reclaim`` step asks the direct child to kill and reap its own descendant
    before the failure propagates. Group ownership does not need that route:
    the ownership context's group teardown is the cleanup under test.

    Returns
    -------
    cabc.Callable[[], cabc.Coroutine[typ.Any, typ.Any, None]]
        The readiness coroutine that records the descendant.
    """

    def read_and_record() -> None:
        """Read the descendant's pid file and register it in this worker."""
        descendant = wait_for_pid_file(
            watch.pid_file,
            seconds=10,
            context=f"{watch.context} descendant",
        )
        watch.guard.record(descendant, owned=False)

    async def ready() -> None:
        """Wait for the descendant to be recorded by the worker."""
        try:
            await asyncio.to_thread(read_and_record)
        except ExternalCleanupUnavailableError:
            if watch.reclaim:
                await _reclaim_descendant(watch.handles, watch.pid_file)
            raise

    return ready


def _reclaim_marker(pid_file: Path) -> Path:
    """Return the acknowledgement the pipe-holding child writes after a reap."""
    return pid_file.with_name(pid_file.name + ".reclaimed")


def _wait_for_marker(marker: Path, *, seconds: float) -> bool:
    """Wait up to *seconds* for *marker*, reporting whether it appeared."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if marker.exists():
            return True
        time.sleep(0.02)
    return marker.exists()


async def _reclaim_descendant(
    handles: list[RunningCommand],
    pid_file: Path,
) -> None:
    """Ask the direct child to kill and reap its descendant via ``SIGUSR1``.

    The child is the descendant's own parent, so the kill inside it cannot
    address a recycled PID. The handler writes an acknowledgement only after
    the reap, and this waits for it before the readiness error lets the
    ownership context terminate the parent. A child that has already exited
    has no descendant left to reclaim through this route.
    """
    if not handles:
        return
    with contextlib.suppress(SignalAfterExitError):
        await handles[0].signal(signal.SIGUSR1)
    ack = _reclaim_marker(pid_file)
    acknowledged = await asyncio.to_thread(_wait_for_marker, ack, seconds=5.0)
    assert acknowledged, (
        f"the direct child did not acknowledge the reclaim at {ack}; "
        "the parent may have been terminated before it reaped the descendant"
    )


def _recording_observer(
    guard: ExternalWatchdog,
    handles: list[RunningCommand],
) -> cabc.Callable[[RunningCommand], None]:
    """Return an observer that records the direct child and keeps its handle."""

    def observe(handle: RunningCommand) -> None:
        """Keep the handle and record its child with the guard."""
        handles.append(handle)
        guard.record(handle.pid)

    return observe


async def _wait_for_descendant() -> None:
    """Block until the composition cancels this interaction."""
    await asyncio.Event().wait()


def _kill_descendant(guard: ExternalWatchdog, pid: int) -> None:
    """Kill a descendant through the guard's retained identity-safe handle."""
    assert guard.kill(pid), "the descendant must have a retained pidfd"
