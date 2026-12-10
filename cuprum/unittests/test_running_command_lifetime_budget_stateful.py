"""Stateful checks for the lifetime-budget composition's orderings.

``_bounded`` arms one watchdog, races the interaction against it, leaves the
ownership context, and joins before ranking the outcome. The rules draw when
the interaction completes, fails, or cancels itself, when the watchdog
expires, and when the caller cancels. The invariants check a single ranked
outcome, at most one composition cancellation, a joined watchdog, a settled
child, and no pending tasks.
"""

from __future__ import annotations

import asyncio
import time
import typing as typ

from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import (
    RuleBasedStateMachine,
    invariant,
    precondition,
    rule,
)

from cuprum import TimeoutExpired
from cuprum.unittests._lifetime_budget_support import _bounded
from cuprum.unittests._running_command_support import (
    _handle,
    _StubProcess,
    _StubRunConfig,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from cuprum._process_handle.state import RunningCommand

_STEP_PATIENCE = 5.0
_BUDGET = 0.15
_EXPIRY_SLEEP = _BUDGET + 0.05
_SETTLE_SLEEP = 0.02


class _CompositionMachine(RuleBasedStateMachine):
    """Draw the orderings the composition's race and join must survive."""

    def __init__(self) -> None:
        """Install a fresh loop, one live double, and the drawn state."""
        super().__init__()
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self.process = _StubProcess()
        self.handle: RunningCommand = _handle(
            self.process,
            _StubRunConfig(grace=0.05),
        )
        self.release = asyncio.Event()
        self.task: asyncio.Task[object] | None = None
        self.interaction_kind = "return"
        self.caller_cancelled = False
        self.interaction_returns = 0
        self.interaction_failed = False
        self.interaction_self_cancelled = False
        self.composition_cancellations = 0
        self.outcome: BaseException | None = None
        self.completed = False

    def teardown(self) -> None:
        """Cancel an unfinished composition, then close the loop."""
        try:
            if self.task is not None and not self.task.done():
                self.task.cancel()
                self._drive(asyncio.gather(self.task, return_exceptions=True))
            self._drive(asyncio.sleep(0))
            pending = [task for task in asyncio.all_tasks(self.loop) if not task.done()]
            assert not pending, f"the composition left tasks pending: {pending!r}"
        finally:
            asyncio.set_event_loop(None)
            self.loop.close()

    def _drive[T](self, awaitable: cabc.Awaitable[T]) -> T:
        """Run one awaitable to completion on this machine's own loop."""
        bounded = asyncio.wait_for(awaitable, _STEP_PATIENCE)
        return self.loop.run_until_complete(
            typ.cast("cabc.Coroutine[object, object, T]", bounded)
        )

    def _running(self) -> bool:
        """Whether the composition is armed and has not completed."""
        return self.task is not None and not self.task.done()

    def _settle(self) -> None:
        """Fold a completed composition into the recorded outcome."""
        if self.task is None or self.completed:
            return
        if not self.task.done():
            return
        self.completed = True
        if self.task.cancelled():
            self.outcome = asyncio.CancelledError()
        else:
            self.outcome = self.task.exception()

    def _record_composition_cancellation(self) -> None:
        """Record that the composition, not the interaction, cancelled it."""
        current = asyncio.current_task()
        if current is not None and current.cancelling() > 0:
            self.composition_cancellations += 1

    def _draw_interaction_outcome(self) -> str:
        """Raise or return the outcome this step drew for the interaction."""
        if self.interaction_kind == "cancel":
            self.interaction_self_cancelled = True
            raise asyncio.CancelledError
        if self.interaction_kind == "fail":
            self.interaction_failed = True
            message = "the interaction failed"
            raise RuntimeError(message)
        self.interaction_returns += 1
        return "interaction"

    async def _interact(self) -> str:
        """Wait for the drawn outcome and record how this interaction ended."""
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self._record_composition_cancellation()
            raise
        return self._draw_interaction_outcome()

    @precondition(lambda self: self.task is None)
    @rule()
    def arm_the_composition(self) -> None:
        """Arm one watchdog and race the interaction against it."""
        self.task = self.loop.create_task(
            _bounded(
                self.handle,
                time.monotonic() + _BUDGET,
                self._interact,
            )
        )
        self._drive(asyncio.sleep(0))
        self._settle()

    @precondition(lambda self: self._running())
    @rule(kind=st.sampled_from(("return", "fail", "cancel")))
    def finish_the_interaction(self, kind: str) -> None:
        """Complete, fail, or self-cancel the interaction, then let it settle."""
        self.interaction_kind = kind
        self.release.set()
        self._drive(asyncio.sleep(_SETTLE_SLEEP))
        self._settle()

    @precondition(lambda self: self._running())
    @rule()
    def expire_the_watchdog(self) -> None:
        """Let the lifetime budget elapse and the watchdog expire."""
        self._drive(asyncio.sleep(_EXPIRY_SLEEP))
        self._settle()

    @precondition(lambda self: self._running())
    @rule()
    def cancel_the_caller(self) -> None:
        """Cancel the caller and join the composition's own cancellation."""
        self.caller_cancelled = True
        assert self.task is not None, "the composition must be armed"
        self.task.cancel()
        self._drive(asyncio.gather(self.task, return_exceptions=True))
        self._settle()

    @precondition(lambda self: self.task is not None and self.task.done())
    @rule()
    def acknowledge_completion(self) -> None:
        """Fold a completed composition so the machine can make progress."""
        self._settle()

    @invariant()
    def the_ranked_outcome_matches_the_orderings(self) -> None:
        """Check ADR-033's precedence over the outcomes this run drew."""
        if not self.completed:
            return
        if self.caller_cancelled:
            assert isinstance(self.outcome, asyncio.CancelledError), (
                "a caller cancellation must outrank every other outcome"
            )
            return
        if isinstance(self.outcome, TimeoutExpired):
            return
        if self.interaction_self_cancelled:
            assert isinstance(self.outcome, asyncio.CancelledError), (
                "an interaction that ended cancelled is the block error"
            )
        elif self.interaction_failed:
            assert isinstance(self.outcome, RuntimeError), (
                "an interaction failure is the block error without an expiry"
            )
        elif self.interaction_returns:
            assert self.outcome is None, (
                "a completed interaction is the successful outcome"
            )

    @invariant()
    def a_composition_cancellation_is_requested_at_most_once(self) -> None:
        """Check the composition never interrupts interaction cleanup twice."""
        assert self.composition_cancellations <= 1, (
            "the composition must request interaction cancellation at most once"
        )

    @invariant()
    def a_finished_run_joins_its_tasks(self) -> None:
        """Check a completed composition leaves no task live."""
        if not self.completed:
            return
        pending = [task for task in asyncio.all_tasks(self.loop) if not task.done()]
        assert not pending, f"a completed composition left tasks pending: {pending!r}"

    @invariant()
    def a_finished_run_settles_the_child(self) -> None:
        """Check the ownership context stops the child on every path."""
        if self.completed:
            assert self.process.returncode is not None, (
                "a completed composition must have settled the child"
            )


TestRunningCommandLifetimeBudgetComposition = _CompositionMachine.TestCase
TestRunningCommandLifetimeBudgetComposition.settings = settings(
    max_examples=25,
    stateful_step_count=12,
    deadline=None,
)
