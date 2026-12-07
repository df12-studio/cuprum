"""Real-child proof of the owned-handle lifetime-budget recipe.

The published composition is exercised against actual POSIX children: one that
announces itself and blocks, one that ignores ``SIGTERM`` so only the
escalation can end it, and pipe-holding descendants under both ownership
policies. The cases assert the watchdog's ``TimeoutExpired``, the partial
output it carries, the recorded terminal outcome, and that no reader, writer,
or watchdog task survives the owned cleanup.

The compatibility cases at the end pin the contract this recipe must not
change: ``start(timeout=T)`` remains a default for later waits, not a bound on
a held child, and an explicit wait timeout still replaces that default.

POSIX signals and process groups are required, so the module is skipped on
Windows, as the handle's other signal tests are. It is also skipped where
identity-safe ``pidfd`` handles are unavailable, because the external guard
cannot stop a blocked child there without risking a recycled PID.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import os
import signal
import sys
import time
import typing as typ

import pytest

from cuprum import (
    ExecutionContext,
    ProcessGroupPolicy,
    Program,
    ProgramCatalogue,
    TimeoutExpired,
    observe,
    sh,
)
from cuprum.events import ExecEvent, TerminalOutcome
from cuprum.unittests._lifetime_budget_support import (
    _bounded,
    _Budget,
    _Launch,
    _remaining_budget,
    _run_bounded,
    _start_launch,
)
from tests.helpers.lifetime_cleanup import (
    ExternalCleanupUnavailableError,
    ExternalWatchdog,
    assert_owned_cleanup,
    loop_task_exception_recorder,
    pending_tasks,
    pidfds_available,
)
from tests.helpers.timeouts import (
    pipe_holding_child_argv,
    process_is_running,
    stubborn_child_argv,
    wait_for_pid_file,
    wait_for_process_death,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    from pathlib import Path

    from cuprum._process_handle.state import RunningCommand
    from cuprum.sh import CommandResult, SafeCmd
    from cuprum.unittests._lifetime_budget_support import _LifetimeRun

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

_BUDGET_S = 0.3
_GRACE_S = 1.0
_EXTERNAL_BOUND_S = 10.0
_READY = "ready\n"

#: A cooperative stop reports -15; a loaded host that cannot schedule the child
#: in time forces the escalation and reports -9. Both are real stops; the exact
#: cooperative signal is pinned deterministically by the settlement doubles.
_STOPPED = (-15, -9)
_SHORT_CHILD = "; ".join((
    "import pathlib, sys, time",
    "sys.stdout.write('ready' + chr(10))",
    "sys.stdout.flush()",
    "pathlib.Path(sys.argv[1]).write_text('ready')",
    "time.sleep(60)",
))
_EARLY_EXIT_CHILD = "; ".join((
    "import pathlib, sys",
    "sys.stdout.write('ready' + chr(10))",
    "pathlib.Path(sys.argv[1]).write_text('ready')",
))

_CATALOGUE = ProgramCatalogue.from_programs(sys.executable, name="lifetime-budget")
_PYTHON = sh.make(Program(sys.executable), catalogue=_CATALOGUE)


def _child(source: str, marker: Path) -> SafeCmd:
    """Return a catalogued ``-c`` command carrying *marker* as its argument."""
    return _PYTHON("-c", source, str(marker))


async def _wait_for_marker(marker: Path, *, seconds: float = 10.0) -> None:
    """Wait until the child writes *marker*, failing rather than hanging."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        # ASYNC240: the child writes this file, so no asyncio primitive sees it.
        if marker.exists():  # ruff: ignore[blocking-path-method-in-async-function]
            return
        await asyncio.sleep(0.01)
    pytest.fail(f"the child did not write {marker}")


async def _blocked_interaction(
    marker: Path,
    cancelled: list[bool] | None = None,
) -> None:
    """Become ready, then block on the handshake that never arrives."""
    await _wait_for_marker(marker)
    try:
        await asyncio.Event().wait()
    except asyncio.CancelledError:
        if cancelled is not None:
            cancelled.append(True)
        raise


def _context() -> ExecutionContext:
    """Return the context every case in this module uses."""
    return ExecutionContext(cancel_grace=_GRACE_S)


def _recorded(
    run: _LifetimeRun[object],
    *,
    code: int | tuple[int, ...],
) -> CommandResult:
    """Return the result the case expects, asserting it was recorded.

    Returns
    -------
    CommandResult
        The recorded outcome, once its exit code has been checked.
    """
    assert run.result is not None, "the stopped child must be recorded"
    expected = (code,) if isinstance(code, int) else code
    assert run.result.exit_code in expected, (
        f"the stop must report one of {expected}, got {run.result.exit_code}"
    )
    return run.result


async def _arm_after_ready(
    launch: _Launch,
    ready: cabc.Callable[[], cabc.Coroutine[typ.Any, typ.Any, None]],
    interact: cabc.Callable[[], cabc.Coroutine[typ.Any, typ.Any, None]],
    *,
    budget: float,
) -> tuple[RunningCommand, TimeoutExpired | None]:
    """Start the child, wait for readiness, then arm the lifetime budget.

    Scenarios whose assertions depend on the child having announced itself
    sample the deadline after readiness. Spawn-inclusive sampling is proved
    separately with a controlled clock, so this does not weaken that contract.

    Returns
    -------
    tuple[RunningCommand, TimeoutExpired | None]
        The handle, and the watchdog's expiry when the budget ended the run.
    """
    handle = await _start_launch(launch)
    try:
        await ready()
    except BaseException:
        # A readiness failure must not leave the child running with no owner.
        await handle.terminate()
        raise
    try:
        await _bounded(handle, time.monotonic() + budget, interact)
    except TimeoutExpired as expiry:
        return handle, expiry
    return handle, None


def test_expiry_stops_a_child_with_no_foreground_wait(tmp_path: Path) -> None:
    """The watchdog alone stops a child the caller never waited on.

    The interaction is blocked on a handshake, so no foreground ``wait()`` ever
    starts. Expiry has to open the owned teardown itself, and the recorded
    result and the watchdog's error have to agree on what happened.
    """
    marker = tmp_path / "ready"
    events: list[ExecEvent] = []
    with ExternalWatchdog(_EXTERNAL_BOUND_S, context="no foreground wait") as guard:

        async def run_case() -> None:
            """Exercise the no-foreground-wait expiry on its own loop."""
            with loop_task_exception_recorder() as loop_messages:
                with observe(events.append):
                    handle, expiry = await _arm_after_ready(
                        _Launch(
                            _child(_SHORT_CHILD, marker),
                            _context(),
                            lambda handle: guard.record(handle.pid),
                        ),
                        lambda: _wait_for_marker(marker),
                        lambda: _blocked_interaction(marker),
                        budget=_BUDGET_S,
                    )
                assert expiry is not None, "the lifetime budget must expire"
                assert expiry.output == _READY, (
                    f"the expiry must carry the partial output, got {expiry.output!r}"
                )
                recorded = handle.result
                assert recorded is not None, "the stopped child must be recorded"
                assert recorded.exit_code in _STOPPED
                assert recorded.stdout == _READY
                assert (await handle.wait()) is recorded, (
                    "a late wait must read the recorded result"
                )
                if recorded.pid is not None:
                    wait_for_process_death(recorded.pid)
                assert_owned_cleanup(loop_messages)

        asyncio.run(run_case())

    phases = [event.phase for event in events]
    assert "timeout" not in phases, (
        f"the handle path emits no ancillary timeout event; got {phases!r}"
    )
    assert "exit" in phases, "the reaped child's exit event is retained"
    assert events[-1].phase == "settled", f"the run must settle, got {events[-1]!r}"
    assert events[-1].terminal_outcome is TerminalOutcome.TIMEOUT, (
        f"the settlement reports the deadline, got {events[-1].terminal_outcome}"
    )


def test_a_raising_start_observer_settles_the_child(tmp_path: Path) -> None:
    """A failing start observer does not leave the spawned child running.

    ``_start_launch`` runs the observer after ``start()`` returns. If it
    raises, the handle's own context is the only owner, so it must settle the
    child before the observer error propagates.
    """
    marker = tmp_path / "ready"
    observed: list[RunningCommand] = []
    with ExternalWatchdog(_EXTERNAL_BOUND_S, context="start observer") as guard:

        def observer(handle: RunningCommand) -> None:
            """Record the handle, then fail."""
            observed.append(handle)
            guard.record(handle.pid)
            message = "observer failed"
            raise RuntimeError(message)

        async def run_case() -> None:
            """Fail the observer and inspect the settled child."""
            with loop_task_exception_recorder() as loop_messages:
                with pytest.raises(RuntimeError, match="observer failed"):
                    await _run_bounded(
                        _Launch(
                            _child(_SHORT_CHILD, marker),
                            _context(),
                            observer,
                        ),
                        lambda _handle: _blocked_interaction(marker),
                        budget=_Budget(_BUDGET_S),
                    )
                assert observed, "the observer must have run"
                recorded = observed[0].result
                assert recorded is not None, (
                    "the observer failure must settle the child"
                )
                if recorded.pid is not None:
                    wait_for_process_death(recorded.pid)
                assert_owned_cleanup(loop_messages)

        asyncio.run(run_case())


def test_a_failed_child_registration_settles_the_started_child(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A pidfd failure at registration must not leave the started child live."""
    marker = tmp_path / "ready"

    real_open = os.pidfd_open

    def refusing_open(pid: int, *flags: int) -> int:
        """Refuse registration handles while letting asyncio's probe through."""
        if flags:
            return int(real_open(pid, *flags))
        raise OSError(errno.EMFILE, "too many open files")

    monkeypatch.setattr(os, "pidfd_open", refusing_open)
    started: list[int] = []
    with ExternalWatchdog(_EXTERNAL_BOUND_S, context="failed registration") as guard:

        def observer(handle: RunningCommand) -> None:
            """Remember the child, then fail to register it."""
            assert handle.pid is not None, "the child must report a PID"
            started.append(handle.pid)
            guard.record(handle.pid)

        async def run_case() -> None:
            """Fail registration and inspect the settled child."""
            with loop_task_exception_recorder() as loop_messages:
                with pytest.raises(
                    ExternalCleanupUnavailableError, match="cannot open"
                ):
                    await _start_launch(
                        _Launch(
                            _child(_SHORT_CHILD, marker),
                            _context(),
                            observer,
                        )
                    )
                assert started, "the observer must have seen the child"
                wait_for_process_death(started[0])
                assert_owned_cleanup(loop_messages)

        asyncio.run(run_case())


def test_a_failed_descendant_registration_settles_the_owned_group(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A pidfd failure for a descendant still settles the owned group."""
    pid_file = tmp_path / "grandchild.pid"
    real_open = os.pidfd_open
    opened: list[int] = []

    def first_only(pid: int, *flags: int) -> int:
        """Admit one registration handle, then refuse the next."""
        if flags:
            return int(real_open(pid, *flags))
        if opened:
            raise OSError(errno.EMFILE, "too many open files")
        descriptor = int(real_open(pid))
        opened.append(pid)
        return descriptor

    monkeypatch.setattr(os, "pidfd_open", first_only)
    started: list[int] = []
    context = ExecutionContext(
        cancel_grace=_GRACE_S,
        process_group=ProcessGroupPolicy.OWN_GROUP,
    )
    with ExternalWatchdog(_EXTERNAL_BOUND_S, context="failed descendant") as guard:

        def observer(handle: RunningCommand) -> None:
            """Remember and register the direct child."""
            assert handle.pid is not None, "the child must report a PID"
            started.append(handle.pid)
            guard.record(handle.pid)

        async def run_case() -> None:
            """Fail descendant registration and inspect the settled group."""
            with loop_task_exception_recorder() as loop_messages:
                with pytest.raises(
                    ExternalCleanupUnavailableError, match="cannot open"
                ):
                    await _arm_after_ready(
                        _Launch(
                            _PYTHON(*pipe_holding_child_argv(pid_file)),
                            context,
                            observer,
                        ),
                        _record_descendant(pid_file, guard, "OWN_GROUP"),
                        _wait_for_descendant,
                        budget=_BUDGET_S,
                    )
                descendant = wait_for_pid_file(pid_file, seconds=5, context="OWN_GROUP")
                assert started, "the direct child must have been registered"
                wait_for_process_death(started[0])
                wait_for_process_death(descendant, context="owned-group teardown")
                assert_owned_cleanup(loop_messages)

        asyncio.run(run_case())


def test_expiry_cancels_a_blocked_handshake_and_stops_the_child(
    tmp_path: Path,
) -> None:
    """A caller waiting on an interaction, not on process completion, is freed.

    The interaction announces that it was cancelled, which is what
    distinguishes a recipe that stops the child from one that only stops
    waiting for it.
    """
    marker = tmp_path / "ready"
    cancelled: list[bool] = []
    with ExternalWatchdog(_EXTERNAL_BOUND_S, context="blocked handshake") as guard:

        async def run_case() -> None:
            """Drive the blocked-handshake expiry and record its cancellation."""
            with loop_task_exception_recorder() as loop_messages:
                handle, expiry = await _arm_after_ready(
                    _Launch(
                        _child(_SHORT_CHILD, marker),
                        _context(),
                        lambda child: guard.record(child.pid),
                    ),
                    lambda: _wait_for_marker(marker),
                    lambda: _blocked_interaction(marker, cancelled),
                    budget=_BUDGET_S,
                )
                assert expiry is not None, "the lifetime budget must expire"
                assert cancelled == [True], (
                    "the blocked interaction must be cancelled, not abandoned"
                )
                recorded = handle.result
                assert recorded is not None, "the stopped child must be recorded"
                assert recorded.exit_code in _STOPPED
                if recorded.pid is not None:
                    wait_for_process_death(recorded.pid)
                assert not pending_tasks(), "the interaction task must be reaped"
                assert_owned_cleanup(loop_messages)

        asyncio.run(run_case())


def test_a_concurrent_unbounded_wait_receives_the_recorded_result(
    tmp_path: Path,
) -> None:
    """The watchdog's expiry belongs to the watchdog, not to every waiter.

    An unbounded foreground wait is issued before the budget expires. It must
    return the recorded result rather than the watchdog's ``TimeoutExpired``,
    which is the compatibility promise the composition relies on.
    """
    marker = tmp_path / "ready"
    with ExternalWatchdog(_EXTERNAL_BOUND_S, context="concurrent wait") as guard:

        async def run_case() -> None:
            """Race the watchdog against a concurrent unbounded waiter."""
            with loop_task_exception_recorder() as loop_messages:
                # A SIGTERM-immune child keeps teardown in its grace window,
                # so the second cancellation lands while cleanup is pending.
                handle = await _start_launch(
                    _Launch(
                        _PYTHON(*stubborn_child_argv(marker)),
                        _context(),
                        lambda child: guard.record(child.pid),
                    )
                )
                foreground = asyncio.create_task(handle.wait())
                with pytest.raises(TimeoutExpired):
                    await _bounded(
                        handle,
                        time.monotonic() + _BUDGET_S,
                        lambda: _blocked_interaction(marker),
                    )
                result = await foreground
                assert result is handle.result, (
                    "the unbounded waiter must read the one recorded result"
                )
                assert result.exit_code in _STOPPED
                if handle.pid is not None:
                    wait_for_process_death(handle.pid)
                assert_owned_cleanup(loop_messages)

        asyncio.run(run_case())


def test_a_stubborn_child_is_escalated_and_reported_as_killed(
    tmp_path: Path,
) -> None:
    """A SIGTERM-immune child is killed after the grace, and the cost shows.

    The child ignores ``SIGTERM`` and announces readiness only after installing
    the handler, so the elapsed time must include the grace window and the exit
    code must be the escalation's.
    """
    marker = tmp_path / "ready"
    with ExternalWatchdog(_EXTERNAL_BOUND_S, context="stubborn child") as guard:

        async def run_case() -> None:
            """Measure the escalation of a child that ignores SIGTERM."""
            with loop_task_exception_recorder() as loop_messages:
                handle = await _start_launch(
                    _Launch(
                        _PYTHON(*stubborn_child_argv(marker)),
                        _context(),
                        lambda child: guard.record(child.pid),
                    )
                )
                await _wait_for_marker(marker)
                armed_at = time.monotonic()
                with pytest.raises(TimeoutExpired) as raised:
                    await _bounded(
                        handle,
                        armed_at + _BUDGET_S,
                        lambda: _blocked_interaction(marker),
                    )
                completed_at = time.monotonic()
                elapsed = completed_at - armed_at
                expiry = raised.value
                assert _BUDGET_S - 0.05 <= expiry.timeout <= _BUDGET_S, (
                    f"the watchdog names its remaining budget, got {expiry.timeout}"
                )
                recorded = handle.result
                assert recorded is not None, "the stopped child must be recorded"
                assert recorded.exit_code == -9
                stamped = marker.with_name(marker.name + ".sigterm")
                assert stamped.exists(), (
                    "the child must observe SIGTERM before the escalation"
                )
                grace_elapsed = completed_at - float(stamped.read_text())
                assert grace_elapsed >= _GRACE_S * 0.75, (
                    "the escalation cannot precede the grace window; grace "
                    f"{grace_elapsed:.2f}s"
                )
                assert elapsed < _EXTERNAL_BOUND_S
                if recorded.pid is not None:
                    wait_for_process_death(recorded.pid)
                assert_owned_cleanup(loop_messages)

        asyncio.run(run_case())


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
                handle, expiry = await _arm_after_ready(
                    _Launch(
                        _PYTHON(*pipe_holding_child_argv(pid_file)),
                        _context(),
                        lambda handle: guard.record(handle.pid),
                    ),
                    _record_descendant(pid_file, guard, "INHERIT"),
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
                _kill_descendant(descendant)
                wait_for_process_death(descendant)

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
                handle, expiry = await _arm_after_ready(
                    _Launch(
                        _PYTHON(*pipe_holding_child_argv(pid_file)),
                        context,
                        lambda handle: guard.record(handle.pid),
                    ),
                    _record_descendant(pid_file, guard, "OWN_GROUP"),
                    _wait_for_descendant,
                    budget=_BUDGET_S,
                )
                descendant = wait_for_pid_file(pid_file, seconds=5, context="OWN_GROUP")
                assert expiry is not None
                recorded = handle.result
                assert recorded is not None, "the stopped child must be recorded"
                assert recorded.exit_code in _STOPPED
                wait_for_process_death(descendant, context="owned-group teardown")
                assert_owned_cleanup(loop_messages)

        asyncio.run(run_case())


def test_a_zero_budget_expires_deterministically(tmp_path: Path) -> None:
    """An already-elapsed budget stops the child without waiting for readiness."""
    marker = tmp_path / "ready"
    with ExternalWatchdog(_EXTERNAL_BOUND_S, context="zero budget") as guard:

        async def run_case() -> None:
            """Expire an already-elapsed budget and inspect the recorded stop."""
            with loop_task_exception_recorder() as loop_messages:
                run = await _run_bounded(
                    _Launch(
                        _child(_SHORT_CHILD, marker),
                        _context(),
                        lambda handle: guard.record(handle.pid),
                    ),
                    lambda _handle: _blocked_interaction(marker),
                    budget=_Budget(0.0),
                )
                assert run.expired
                assert run.expiry is not None
                assert run.expiry.timeout == pytest.approx(0.0), (
                    "a zero budget must report the deadline it expired on"
                )
                recorded = _recorded(run, code=_STOPPED)
                if recorded.pid is not None:
                    wait_for_process_death(recorded.pid)
                assert_owned_cleanup(loop_messages)

        asyncio.run(run_case())


def test_natural_exit_before_the_budget_reports_the_child_outcome(
    tmp_path: Path,
) -> None:
    """A child that exits first is not misreported as a timeout.

    The interaction is a foreground wait, so the child's own exit resolves it.
    The watchdog then completes with the same result and raises nothing.
    """
    marker = tmp_path / "ready"
    with ExternalWatchdog(_EXTERNAL_BOUND_S, context="natural exit") as guard:

        async def run_case() -> None:
            """Resolve the interaction with the child's own early exit."""
            with loop_task_exception_recorder() as loop_messages:
                run = await _run_bounded(
                    _Launch(
                        _child(_EARLY_EXIT_CHILD, marker),
                        _context(),
                        lambda handle: guard.record(handle.pid),
                    ),
                    lambda handle: handle.wait(),
                    budget=_Budget(5.0),
                )
                assert not run.expired, "the child exited before its budget"
                assert run.interaction is not None
                assert run.interaction.exit_code == 0
                recorded = _recorded(run, code=0)
                assert recorded.stdout == _READY
                assert_owned_cleanup(loop_messages)

        asyncio.run(run_case())


def test_explicit_termination_racing_the_watchdog_is_not_an_expiry(
    tmp_path: Path,
) -> None:
    """A caller's own stop settles the run before the budget can expire."""
    marker = tmp_path / "ready"
    with ExternalWatchdog(_EXTERNAL_BOUND_S, context="terminate race") as guard:

        async def run_case() -> None:
            """Race the caller's stop against the watchdog deadline."""
            with loop_task_exception_recorder() as loop_messages:
                # A SIGTERM-immune child keeps teardown in its grace window,
                # so the second cancellation lands while cleanup is pending.
                handle = await _start_launch(
                    _Launch(
                        _PYTHON(*stubborn_child_argv(marker)),
                        _context(),
                        lambda child: guard.record(child.pid),
                    )
                )

                async def stop_after_ready() -> CommandResult:
                    """Become ready, then stop the child through the handle."""
                    await _wait_for_marker(marker)
                    return await handle.terminate()

                value = await _bounded(
                    handle,
                    time.monotonic() + 5.0,
                    stop_after_ready,
                )
                assert value is not None, (
                    "the kept interaction must deliver its stop result"
                )
                assert value.exit_code in _STOPPED
                assert handle.result is not None
                assert handle.result.exit_code in _STOPPED
                if handle.pid is not None:
                    wait_for_process_death(handle.pid)
                assert_owned_cleanup(loop_messages)

        asyncio.run(run_case())


def test_repeated_cancellation_joins_the_watchdog(tmp_path: Path) -> None:
    """A second cancellation cannot abandon the watchdog mid-join.

    The caller is cancelled twice while the composition is unwinding. The child
    must still be stopped, the watchdog completed, and the cancellation itself
    must reach the caller.
    """
    marker = tmp_path / "ready"
    cancelled: list[bool] = []
    with ExternalWatchdog(_EXTERNAL_BOUND_S, context="repeated cancellation") as guard:

        async def run_case() -> None:
            """Cancel the owner twice while its teardown is unwinding."""
            with loop_task_exception_recorder() as loop_messages:
                # A SIGTERM-immune child keeps teardown in its grace window,
                # so the second cancellation lands while cleanup is pending.
                handle = await _start_launch(
                    _Launch(
                        _PYTHON(*stubborn_child_argv(marker)),
                        _context(),
                        lambda child: guard.record(child.pid),
                    )
                )

                interacting = asyncio.Event()

                async def interact() -> None:
                    """Announce that the interaction is live, then block."""
                    await _wait_for_marker(marker)
                    interacting.set()
                    try:
                        await asyncio.Event().wait()
                    except asyncio.CancelledError:
                        cancelled.append(True)
                        raise

                task = asyncio.create_task(
                    _bounded(handle, time.monotonic() + 5.0, interact)
                )
                await interacting.wait()
                task.cancel()
                await asyncio.sleep(0.05)
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
                assert cancelled == [True], "the interaction must be cancelled once"
                assert handle.result is not None, "the cancelled owner still settles"
                assert handle.result.exit_code == -9, (
                    "the escalation must complete despite the second cancellation"
                )
                if handle.pid is not None:
                    wait_for_process_death(handle.pid)
                assert not pending_tasks(), "the watchdog must not outlive the join"
                assert_owned_cleanup(loop_messages)

        asyncio.run(run_case())


def test_start_timeout_does_not_bound_a_held_child(tmp_path: Path) -> None:
    """``start(timeout=T)`` stays a default for waits, not a lifetime bound.

    The handle is held for longer than its default timeout without waiting.
    The child must still be running, and only the explicit stop may end it.
    """
    marker = tmp_path / "ready"
    with ExternalWatchdog(_EXTERNAL_BOUND_S, context="start timeout") as guard:

        async def run_case() -> None:
            """Hold the handle past its default wait timeout without waiting."""
            handle = await _start_launch(
                _Launch(
                    _child(_SHORT_CHILD, marker),
                    _context(),
                    lambda child: guard.record(child.pid),
                    start_timeout=_GRACE_S,
                )
            )
            await _wait_for_marker(marker)
            await asyncio.sleep(_GRACE_S + 0.2)
            assert handle.result is None, (
                "a held handle must not enforce its wait default as a lifetime bound"
            )
            assert handle.pid is not None, "the child must report a PID"
            assert process_is_running(handle.pid), (
                "the default wait timeout must not stop a merely held child"
            )
            result = await handle.terminate()
            assert result.exit_code in _STOPPED
            if handle.pid is not None:
                wait_for_process_death(handle.pid)

        asyncio.run(run_case())


def test_an_explicit_wait_timeout_replaces_a_zero_default(tmp_path: Path) -> None:
    """A generous wait deadline must override an already-elapsed default.

    ``start(timeout=0)`` makes every wait with no argument expire. The explicit
    wait here names its own deadline, so it waits for the stop instead of
    inheriting the zero.
    """
    marker = tmp_path / "ready"
    with ExternalWatchdog(_EXTERNAL_BOUND_S, context="wait override") as guard:

        async def run_case() -> None:
            """Prove an explicit wait deadline overrides an elapsed default."""
            handle = await _start_launch(
                _Launch(
                    _child(_SHORT_CHILD, marker),
                    _context(),
                    lambda child: guard.record(child.pid),
                    start_timeout=0,
                )
            )
            waiter = asyncio.create_task(handle.wait(timeout=5.0))
            await _wait_for_marker(marker)
            stopped = await handle.terminate()
            assert stopped.exit_code in _STOPPED
            assert await waiter is stopped, (
                "the explicit deadline must govern this wait, not start()'s zero"
            )
            if handle.pid is not None:
                wait_for_process_death(handle.pid)

        asyncio.run(run_case())


def _record_descendant(
    pid_file: Path,
    guard: ExternalWatchdog,
    context: str,
) -> cabc.Callable[[], cabc.Coroutine[typ.Any, typ.Any, None]]:
    """Return a readiness step that records the descendant with the guard."""

    def read_and_record() -> None:
        """Read the descendant's pid file and register it in this worker."""
        descendant = wait_for_pid_file(
            pid_file,
            seconds=10,
            context=f"{context} descendant",
        )
        guard.record(descendant, owned=False)

    async def ready() -> None:
        """Wait for the descendant to be recorded by the worker."""
        await asyncio.to_thread(read_and_record)

    return ready


async def _wait_for_descendant() -> None:
    """Block until the composition cancels this interaction."""
    await asyncio.Event().wait()


def _kill_descendant(pid: int) -> None:
    """Kill a descendant the documented containment limit leaves behind."""
    with contextlib.suppress(ProcessLookupError):
        os.kill(pid, signal.SIGKILL)


def test_remaining_budget_floors_at_zero() -> None:
    """The watchdog never receives a negative timeout from the composition."""
    assert _remaining_budget(1.0, lambda: 2.0) == pytest.approx(0.0)
    assert _remaining_budget(2.0, lambda: 1.5) == pytest.approx(0.5)
