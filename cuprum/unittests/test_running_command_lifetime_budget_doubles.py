"""Controlled transitions for the owned-handle lifetime-budget recipe.

Real children cannot arrange a child that exits inside the drain, a stop whose
delivery fails, or a settlement that raises. The doubles here script those
transitions deterministically, so the recipe's precedence, its recorded result,
and its task cleanup are exercised rather than raced.

The process doubles come from :mod:`cuprum.unittests._running_command_support`;
the composition comes from :mod:`cuprum.unittests._lifetime_budget_support`,
so every case drives the published recipe and only the child is a double.
"""

from __future__ import annotations

import asyncio
import contextlib
import time

import pytest

from cuprum._process_handle import settlement as settlement_module
from cuprum.sh import TimeoutExpired
from cuprum.unittests._lifetime_budget_support import _bounded
from cuprum.unittests._running_command_support import (
    _EARLY_EXIT,
    _KILLED,
    _TERMINATED,
    _handle,
    _probe_of,
    _SigtermImmuneProcess,
    _StubProcess,
    _StubRunConfig,
)
from tests.helpers.lifetime_cleanup import (
    assert_owned_cleanup,
    loop_task_exception_recorder,
    pending_tasks,
)

_DEADLINE = 0.05


class _FailingStopProcess(_StubProcess):
    """Process double whose cooperative signal raises after it ends the child.

    The child still ends, so the settlement has a result to record; what fails
    is the delivery. That is the state the expiry path has to survive: a stop
    that reports nothing must not suppress the deadline the caller is owed.
    """

    def terminate(self) -> None:
        """End the child, then fail the delivery that ended it."""
        self.terminate_calls += 1
        self.exit_with(_TERMINATED)
        message = "the stop could not be delivered"
        raise OSError(message)


class _FailingReapProcess(_StubProcess):
    """Process double whose reaping wait raises instead of returning a status."""

    async def wait(self) -> int:
        """Fail the settlement rather than reporting an exit."""
        message = "the child could not be reaped"
        raise RuntimeError(message)


async def _blocked() -> None:
    """Block until the composition reaps this interaction."""
    await asyncio.Event().wait()


def test_a_natural_exit_race_returns_the_child_outcome() -> None:
    """A child that exits while the watchdog waits is not a timeout."""
    process = _StubProcess()

    async def run_case() -> None:
        """Drive the natural-exit race against the double."""
        handle = _handle(process)
        with loop_task_exception_recorder() as loop_messages:

            async def interact() -> str:
                """End the child, then report that the interaction finished first."""
                process.exit_with(_EARLY_EXIT)
                await asyncio.sleep(0)
                return "finished first"

            value = await _bounded(
                handle,
                time.monotonic() + _DEADLINE * 20,
                interact,
            )
            assert value == "finished first"
            assert handle.result is not None
            assert handle.result.exit_code == _EARLY_EXIT
            assert_owned_cleanup(loop_messages)

    asyncio.run(run_case())


def test_a_deadline_landing_during_the_drain_is_not_a_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A positive deadline after the child exited records the child's own end.

    The drain is held open past the deadline by a slow consumer. The probe
    reports that the child has already exited, so the composition must wait for
    the settlement and return the result instead of publishing a timeout.
    """
    process = _StubProcess()

    async def run_case() -> None:
        """Drive the deadline-during-drain race against the double."""
        handle = _handle(process, _StubRunConfig(drain_delay=0.2))
        with loop_task_exception_recorder() as loop_messages:

            async def interact() -> str:
                """End the child and return while the slow drain runs."""
                process.exit_with(_EARLY_EXIT)
                process.kernel_exit_code = _EARLY_EXIT
                await asyncio.sleep(0)
                return "exited first"

            await _bounded(
                handle,
                time.monotonic() + _DEADLINE,
                interact,
            )
            assert handle.result is not None
            assert handle.result.exit_code == _EARLY_EXIT
            assert_owned_cleanup(loop_messages)

    monkeypatch.setattr(
        settlement_module,
        "_observed_exit_code",
        _probe_of(process),
    )
    asyncio.run(run_case())


@pytest.mark.parametrize(
    ("stop_name", "expected"),
    [("terminate", _TERMINATED), ("kill", _KILLED)],
)
def test_an_explicit_stop_racing_the_watchdog_records_its_result(
    stop_name: str,
    expected: int,
) -> None:
    """A caller's stop settles the run before the watchdog can expire."""
    process = _StubProcess()

    async def run_case() -> None:
        """Drive the explicit-stop race against the double."""
        handle = _handle(process)
        with loop_task_exception_recorder() as loop_messages:

            async def interact() -> int:
                """Call the handle stop and return its exit code."""
                stop = getattr(handle, stop_name)
                result = await stop()
                return result.exit_code

            value = await _bounded(
                handle,
                time.monotonic() + _DEADLINE * 20,
                interact,
            )
            # The stop and the watchdog wake from one settlement; a stop that
            # loses the scheduling race is reaped, so the recorded result is
            # the assertion that holds either way.
            if value is not None:
                assert value == expected
            assert handle.result is not None
            assert handle.result.exit_code == expected
            assert_owned_cleanup(loop_messages)

    asyncio.run(run_case())


def test_a_zero_budget_stops_the_child_once() -> None:
    """An already-elapsed budget expires without waiting for the child."""
    process = _StubProcess()

    async def run_case() -> None:
        """Expire a zero budget against a live double."""
        with loop_task_exception_recorder() as loop_messages:
            handle = _handle(process)
            with pytest.raises(TimeoutExpired) as raised:
                await _bounded(handle, time.monotonic(), _blocked)
            assert raised.value.timeout == pytest.approx(0.0)
            assert process.terminate_calls == 1, (
                f"the child must be stopped once, got {process.terminate_calls}"
            )
            assert handle.result is not None
            assert handle.result.exit_code == _TERMINATED
            assert_owned_cleanup(loop_messages)

    asyncio.run(run_case())


def test_a_stop_failure_does_not_suppress_the_expiry() -> None:
    """A delivery that fails still leaves the caller its deadline.

    The child ends while the signal is being attempted, so the settlement has a
    result. The raising delivery is reported through the existing teardown
    channel; it must not replace the ``TimeoutExpired`` the watchdog owes.
    """
    process = _FailingStopProcess()

    async def run_case() -> None:
        """Expire a run whose graceful delivery raises."""
        with loop_task_exception_recorder() as loop_messages:
            handle = _handle(process)
            with pytest.raises(TimeoutExpired):
                await _bounded(handle, time.monotonic(), _blocked)
            assert process.terminate_calls == 1
            assert handle.result is not None
            assert handle.result.exit_code == _TERMINATED
            assert not pending_tasks(), "the failing stop must not leave tasks"
            assert_owned_cleanup(loop_messages)

    asyncio.run(run_case())


def test_a_settlement_failure_is_ranked_below_the_block_error() -> None:
    """A non-expiry watchdog failure never displaces the block's own error.

    The settlement's reap raises, so the watchdog fails with that error. The
    interaction fails first with its own; ADR-032 ranks the block error above
    any watchdog failure that is not the lifetime expiry.
    """
    process = _FailingReapProcess()

    async def run_case() -> None:
        """Check that a failed settlement defers to the block error."""
        with loop_task_exception_recorder() as loop_messages:
            handle = _handle(process)

            async def failing_interaction() -> None:
                """Fail the interaction before the watchdog settles."""
                await asyncio.sleep(0)
                message = "the interaction failed first"
                raise ValueError(message)

            with pytest.raises(ValueError, match="the interaction failed first"):
                await _bounded(
                    handle,
                    time.monotonic() + _DEADLINE * 20,
                    failing_interaction,
                )
            assert handle.result is None, "a failed settlement records nothing"
            assert_owned_cleanup(loop_messages)

    asyncio.run(run_case())


def test_a_failure_raised_while_reaping_is_chained_to_the_expiry() -> None:
    """A cleanup failure during cancellation is the block error, not a discard.

    The interaction is cancelled by the watchdog. Its ``finally`` raises while
    unwinding, so the task ends with that failure rather than as cancelled. It
    must become the cause the lifetime expiry is raised from.
    """
    process = _StubProcess()

    async def run_case() -> None:
        """Expire a run whose interaction raises while being reaped."""
        with loop_task_exception_recorder() as loop_messages:
            handle = _handle(process)

            async def interact() -> None:
                """Raise from the cancellation cleanup."""
                try:
                    await asyncio.Event().wait()
                finally:
                    message = "interaction cleanup failed"
                    raise RuntimeError(message)

            with pytest.raises(TimeoutExpired) as raised:
                await _bounded(handle, time.monotonic(), interact)
            cause = raised.value.__cause__
            assert isinstance(cause, RuntimeError), (
                f"the cleanup failure must be chained, got {cause!r}"
            )
            assert str(cause) == "interaction cleanup failed"
            assert handle.result is not None
            assert handle.result.exit_code == _TERMINATED
            assert_owned_cleanup(loop_messages)

    asyncio.run(run_case())


def test_owner_cancellation_does_not_wait_for_a_long_budget() -> None:
    """A cleanup that awaits settlement cannot delay the stop to the deadline.

    The interaction is cancelled by the owner, not by the watchdog. Its
    ``finally`` awaits the child. The context exit must stop the child before
    the cleanup is joined, so a 30-second budget cannot keep the cancellation
    waiting for its deadline.
    """
    process = _StubProcess()

    async def run_case() -> None:
        """Cancel an owner whose interaction cleanup awaits settlement."""
        with loop_task_exception_recorder() as loop_messages:
            handle = _handle(process, _StubRunConfig(grace=0.1))
            interacting = asyncio.Event()
            cleanup_finished = asyncio.Event()

            async def interact() -> None:
                """Block until cancelled, then await the child's settlement."""
                interacting.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    await handle.wait()
                    cleanup_finished.set()

            task = asyncio.create_task(
                _bounded(handle, time.monotonic() + 30.0, interact)
            )
            await interacting.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=2.0)
            assert cleanup_finished.is_set(), (
                "the context exit must stop the child before the cleanup is joined"
            )
            assert handle.result is not None
            assert handle.result.exit_code == _TERMINATED
            assert_owned_cleanup(loop_messages)

    asyncio.run(run_case())


def test_a_foreground_wait_timeout_is_the_block_error() -> None:
    """A wait timeout that expires first is the interaction's error.

    A foreground ``wait(timeout=...)`` is an interaction operation. Its expiry
    stops the child and raises to its own caller; the watchdog then completes
    with the recorded result, so the expiry is ranked as the block error rather
    than replaced by a second timeout.
    """
    process = _StubProcess()

    async def run_case() -> None:
        """Expire a foreground wait under a generous watchdog budget."""
        with loop_task_exception_recorder() as loop_messages:
            handle = _handle(process)

            async def interact() -> None:
                """Wait with an already-elapsed deadline."""
                await handle.wait(timeout=0)

            with pytest.raises(TimeoutExpired) as raised:
                await _bounded(handle, time.monotonic() + 30.0, interact)
            assert raised.value.timeout == pytest.approx(0.0)
            assert handle.result is not None
            assert handle.result.exit_code == _TERMINATED
            assert_owned_cleanup(loop_messages)

    asyncio.run(run_case())


def test_caller_cancellation_coinciding_with_the_interaction_is_recorded() -> None:
    """A caller cancellation survives a coincident interaction cancellation.

    The watchdog expires and the composition cancels the interaction. The
    interaction's cleanup then cancels the composition at the instant it
    finishes as cancelled, so both cancellations surface together. The caller's
    cancellation must still be recorded and raised instead of the expiry.
    """
    process = _StubProcess()

    async def run_case() -> None:
        """Cancel the caller from the interaction's final cleanup step."""
        with loop_task_exception_recorder() as loop_messages:
            handle = _handle(process, _StubRunConfig(grace=0.1))
            interacting = asyncio.Event()
            release = asyncio.Event()
            owner: list[asyncio.Task[None]] = []

            async def interact() -> None:
                """Block, then cancel the owner as the interaction finishes."""
                interacting.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    await release.wait()
                    owner[0].cancel()

            task = asyncio.create_task(
                _bounded(handle, time.monotonic() + 0.01, interact)
            )
            owner.append(task)
            await interacting.wait()
            await asyncio.sleep(0.05)
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert handle.result is not None
            assert handle.result.exit_code == _TERMINATED
            assert_owned_cleanup(loop_messages)

    asyncio.run(run_case())


def test_a_kept_interaction_cancelled_independently_is_not_success() -> None:
    """An interaction that cancels itself after settlement is not a success.

    The watchdog returns the recorded result while the interaction is still
    running, so the composition keeps and joins it. The interaction then ends
    on its own as cancelled. That outcome must reach the caller rather than
    being reported as a ``None`` success.
    """
    process = _StubProcess()

    async def run_case() -> None:
        """Cancel the interaction itself after the watchdog completes."""
        with loop_task_exception_recorder() as loop_messages:
            handle = _handle(process, _StubRunConfig(grace=0.1))
            interacting = asyncio.Event()
            release = asyncio.Event()

            async def interact() -> None:
                """Block until released, then cancel this task."""
                interacting.set()
                await release.wait()
                current = asyncio.current_task()
                assert current is not None
                current.cancel()
                await asyncio.Event().wait()

            task = asyncio.create_task(
                _bounded(handle, time.monotonic() + 30.0, interact)
            )
            await interacting.wait()
            await handle.terminate()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=2.0)
            assert handle.result is not None
            assert handle.result.exit_code == _TERMINATED
            assert_owned_cleanup(loop_messages)

    asyncio.run(run_case())


def test_a_previous_cancellation_count_is_not_a_new_cancellation() -> None:
    """A kept cancellation count is not read as a fresh caller cancellation.

    The rule is the baseline comparison, so it is exercised directly: a count
    that is already at the baseline is history the caller kept, and only a
    count above it is a cancellation delivered during this join.
    """
    from cuprum.unittests._lifetime_budget_support import (
        _cancellation_count,
        _is_new_caller_cancellation,
    )

    async def run_case() -> None:
        """Compare the running count against baselines on either side of it."""
        current = asyncio.current_task()
        assert current is not None
        current.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.sleep(0)
        kept = _cancellation_count()
        assert kept > 0, "the test must keep a cancellation count"
        assert not _is_new_caller_cancellation(kept), (
            "a count already at the baseline is kept history, not a new request"
        )
        assert _is_new_caller_cancellation(kept - 1), (
            "a count above the baseline is a cancellation delivered during the join"
        )

    asyncio.run(run_case())


def test_a_caller_cancellation_does_not_cancel_twice() -> None:
    """Cleanup pending after settlement is not interrupted a second time.

    The caller's cancellation makes the composition cancel the interaction once
    before the context exit. The cleanup then awaits the child's settlement and
    a further barrier. The outer cancellation handler must not cancel it again
    while that barrier is held.
    """
    process = _StubProcess()

    async def run_case() -> None:
        """Hold cleanup after settlement while the caller's cancel unwinds."""
        with loop_task_exception_recorder() as loop_messages:
            handle = _handle(process, _StubRunConfig(grace=0.1))
            interacting = asyncio.Event()
            settled = asyncio.Event()
            release = asyncio.Event()
            finished = asyncio.Event()

            async def interact() -> None:
                """Block, then await settlement and a held cleanup barrier."""
                interacting.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    await handle.wait()
                    settled.set()
                    await release.wait()
                    finished.set()
                    message = "cleanup failed after settlement"
                    raise RuntimeError(message)

            task = asyncio.create_task(
                _bounded(handle, time.monotonic() + 30.0, interact)
            )
            await interacting.wait()
            task.cancel()
            await settled.wait()
            assert not finished.is_set(), (
                "the cleanup must still be held at the barrier"
            )
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=2.0)
            assert finished.is_set(), (
                "the caller cancellation must not cancel the cleanup a second time"
            )
            assert handle.result is not None
            assert handle.result.exit_code == _TERMINATED
            assert_owned_cleanup(loop_messages)

    asyncio.run(run_case())


def test_an_awaited_cleanup_failure_survives_the_join() -> None:
    """The join must not cancel a cleanup that is still unwinding.

    The interaction is cancelled once, before the context exit. Its cleanup
    awaits the child's settlement and only then raises. A second cancellation
    at the join would interrupt that await and discard the failure, so the
    cleanup's completion is the witness.
    """
    process = _StubProcess()

    async def run_case() -> None:
        """Cancel an owner whose interaction awaits settlement before failing."""
        with loop_task_exception_recorder() as loop_messages:
            handle = _handle(process, _StubRunConfig(grace=0.1))
            interacting = asyncio.Event()
            cleanup_finished = asyncio.Event()

            async def interact() -> None:
                """Block, then await settlement and fail from the cleanup."""
                interacting.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    await handle.wait()
                    cleanup_finished.set()
                    message = "awaited cleanup failed"
                    raise RuntimeError(message)

            task = asyncio.create_task(
                _bounded(handle, time.monotonic() + 30.0, interact)
            )
            await interacting.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=2.0)
            assert cleanup_finished.is_set(), (
                "the join must not cancel the interaction a second time"
            )
            assert handle.result is not None
            assert handle.result.exit_code == _TERMINATED
            assert_owned_cleanup(loop_messages)

    asyncio.run(run_case())


def test_a_value_returned_after_the_watchdog_is_kept() -> None:
    """A successful interaction value survives a watchdog that finished first.

    The interaction stops the child, then finishes shortly after the watchdog
    returns the recorded result. The join must keep its value instead of
    returning ``None``.
    """
    process = _StubProcess()

    async def run_case() -> None:
        """Stop the child, then return a value after the watchdog completes."""
        with loop_task_exception_recorder() as loop_messages:
            handle = _handle(process, _StubRunConfig(grace=0.1))

            async def interact() -> str:
                """Stop the child, pause, and return a value."""
                await asyncio.sleep(0.02)
                await handle.terminate()
                await asyncio.sleep(0.05)
                return "late value"

            value = await _bounded(handle, time.monotonic() + 30.0, interact)
            assert value == "late value"
            assert handle.result is not None
            assert handle.result.exit_code == _TERMINATED
            assert_owned_cleanup(loop_messages)

    asyncio.run(run_case())


def test_a_foreground_expiry_survives_a_long_unwind() -> None:
    """A foreground expiry is preserved however long its cleanup takes.

    The foreground wait expires, then holds its unwinding past any fixed
    window before re-raising the original exception. The composition joins it
    rather than cancelling it, so the original ``TimeoutExpired`` is delivered.
    """
    process = _StubProcess()

    async def run_case() -> None:
        """Hold the foreground cleanup past any scheduling window."""
        with loop_task_exception_recorder() as loop_messages:
            handle = _handle(process)
            original: list[TimeoutExpired] = []
            unwound = asyncio.Event()

            async def interact() -> None:
                """Expire, hold the cleanup, then re-raise the original error."""
                try:
                    await handle.wait(timeout=0)
                except TimeoutExpired as expired:
                    original.append(expired)
                    raise
                finally:
                    await asyncio.sleep(0.4)
                    unwound.set()

            with pytest.raises(TimeoutExpired) as raised:
                await _bounded(handle, time.monotonic() + 30.0, interact)
            assert original, "the foreground wait must have expired"
            assert raised.value is original[0], (
                "the original foreground expiry must be the one raised"
            )
            assert unwound.is_set(), "the composition must wait for the cleanup"
            assert handle.result is not None
            assert handle.result.exit_code == _TERMINATED
            assert_owned_cleanup(loop_messages)

    asyncio.run(run_case())


def test_a_foreground_expiry_is_delivered_before_the_join() -> None:
    """A foreground expiry unwinding beside the watchdog is not discarded.

    The foreground wait stops the child and raises, but its cleanup is still
    unwinding when the watchdog returns the recorded result. The composition
    joins it, so the expiry is delivered as the block error.
    """
    process = _StubProcess()

    async def run_case() -> None:
        """Expire a foreground wait, then delay its unwinding past the watchdog."""
        with loop_task_exception_recorder() as loop_messages:
            handle = _handle(process)

            async def interact() -> None:
                """Expire, then take long enough for the watchdog to finish first."""
                try:
                    await handle.wait(timeout=0)
                finally:
                    await asyncio.sleep(0.05)
                    raise TimeoutExpired(
                        cmd=("foreground",),
                        timeout=0.0,
                        output="",
                        stderr="",
                    )

            with pytest.raises(TimeoutExpired) as raised:
                await _bounded(handle, time.monotonic() + 30.0, interact)
            assert raised.value.timeout == pytest.approx(0.0)
            assert handle.result is not None
            assert handle.result.exit_code == _TERMINATED
            assert_owned_cleanup(loop_messages)

    asyncio.run(run_case())


def test_cancellation_during_the_grace_still_escalates() -> None:
    """Cancelling the owner while the expiry's grace runs keeps the teardown.

    The watchdog has already expired and is inside the graceful stop when the
    caller is cancelled. The shield must finish the escalation, and the caller
    must still see its cancellation.
    """
    process = _SigtermImmuneProcess()

    async def run_case() -> None:
        """Cancel the owner while the expiry grace is running."""
        with loop_task_exception_recorder() as loop_messages:
            handle = _handle(process, _StubRunConfig(grace=0.5))
            task = asyncio.create_task(_bounded(handle, time.monotonic(), _blocked))
            await process.signalled.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert process.terminate_calls == 1, "the child was asked to stop once"
            assert process.kill_calls == 1, "the escalation completed before the cancel"
            assert handle.result is not None
            assert handle.result.exit_code == _KILLED
            assert not pending_tasks(), "the cancelled owner must leave no task behind"
            assert_owned_cleanup(loop_messages)

    asyncio.run(run_case())
