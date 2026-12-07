"""The owned-handle lifetime-budget recipe, shared by its tests.

The users' guide publishes one composition for bounding a held handle's
lifetime: sample an absolute monotonic deadline before ``start()``, arm one
named watchdog that awaits ``handle.wait(timeout=remaining)``, race the
interaction against it, leave the ownership context, then join the watchdog
through cancellation before applying the documented precedence. This module is
that composition in executable form, so the real-child, controlled-clock, and
compatibility cases all exercise the published recipe rather than a
reinterpretation of it.

The recipe adds no runtime API. Its only dependencies are the handle
guarantees stated in ADR-032: one shared settlement, per-caller deadlines,
settlement surviving a cancelled waiter, and a recorded result that stays
readable after expiry.
"""

from __future__ import annotations

import asyncio
import dataclasses as dc
import time
import typing as typ

from cuprum.sh import TimeoutExpired

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    from cuprum._process_handle.state import RunningCommand
    from cuprum.sh import CommandResult, SafeCmd
    from cuprum.sh.execution import ExecutionContext

__all__ = [
    "_Budget",
    "_Launch",
    "_LifetimeRun",
    "_bounded",
    "_join_task",
    "_reap_task",
    "_remaining_budget",
    "_run_bounded",
    "_start_launch",
]

#: The name the published recipe gives the watchdog task.
_WATCHDOG_NAME = "owned-handle-lifetime-watchdog"


@dc.dataclass(frozen=True, slots=True)
class _LifetimeRun[T]:
    """What one bounded run produced.

    ``expiry`` is the watchdog's own ``TimeoutExpired`` when the budget ended
    the run, and ``None`` otherwise. A foreground wait's expiry is not the
    watchdog's, so it is carried in ``raised`` instead. ``result`` is the
    handle's recorded outcome either way, so a case can assert what the stop
    produced as well as that it happened. A block error or any other watchdog
    failure is raised by the composition, not returned here, because the
    documented precedence decides which exception the caller is owed.
    """

    interaction: T | None
    result: CommandResult | None
    expiry: TimeoutExpired | None
    handle: RunningCommand
    raised: BaseException | None = None

    @property
    def expired(self) -> bool:
        """Whether the lifetime budget, rather than the interaction, ended it."""
        return self.expiry is not None


@dc.dataclass(frozen=True, slots=True)
class _Budget:
    """A spawn-inclusive budget and the clock it is measured against.

    Sampling the deadline from one object keeps the origin and the remaining
    arithmetic on the same clock. The clock is injectable so a controlled case
    can charge spawn time without racing the wall clock.
    """

    seconds: float
    clock: cabc.Callable[[], float] = time.monotonic

    def deadline(self) -> float:
        """Return the absolute deadline sampled at this instant.

        Returns
        -------
        float
            ``clock()`` plus the budget, before ``start()`` is awaited.
        """
        return self.clock() + self.seconds


def _remaining_budget(
    deadline: float,
    clock: cabc.Callable[[], float],
) -> float:
    """Return the watchdog's share of *deadline*, floored at zero.

    A non-positive value is meaningful rather than invalid: ``wait()`` treats it
    as an already-elapsed deadline, which is what makes a spawn that consumed
    the whole budget expire deterministically.

    Returns
    -------
    float
        The non-negative seconds left before *deadline*.
    """
    return max(0.0, deadline - clock())


def _cancellation_count() -> int:
    """Return the current task's outstanding cancellation count.

    Returns
    -------
    int
        ``Task.cancelling()`` for the running task, or ``0`` when there is no
        running task to ask.
    """
    current = asyncio.current_task()
    return 0 if current is None else current.cancelling()


def _is_new_caller_cancellation(baseline: int) -> bool:
    """Whether a caller cancellation arrived after *baseline* was sampled.

    The baseline is taken before the join. A count above it is a cancellation
    delivered during this join; a count already at or above it is history the
    caller has kept, not a fresh request. ``Task.cancelling()`` is the only
    witness when the awaited task finishes as cancelled at the same instant the
    caller's cancellation is delivered, because the surfaced ``CancelledError``
    alone cannot say which source it came from.

    Returns
    -------
    bool
        ``True`` when the running task has been cancelled since *baseline*.
    """
    return _cancellation_count() > baseline


async def _absorb_shielded[T](
    task: asyncio.Task[T],
    cancellation: asyncio.CancelledError | None,
    *,
    baseline: int | None = None,
) -> asyncio.CancelledError | None:
    """Wait for *task* through cancellation without abandoning it.

    The loop re-enters ``asyncio.shield`` after every cancellation, so a second
    request cannot leave the task unobserved while it is still unwinding. A
    caller cancellation delivered during this join is recorded even when the
    task finishes as cancelled at the same instant; a count the caller kept
    from before the join, and the task's own cancellation, are not recorded. A
    failure the task itself raised ends the loop; the caller reads it from the
    task rather than receiving it here, because the documented precedence has
    to weigh it against the block's error.

    Parameters
    ----------
    baseline : int | None, default=None
        The cancellation count sampled before the work that is being joined.
        ``None`` samples it here. A caller that may have requested its own
        cancellation before the join must pass an earlier count, or that
        request is mistaken for history.

    Returns
    -------
    asyncio.CancelledError | None
        The first caller cancellation absorbed.
    """
    if baseline is None:
        baseline = _cancellation_count()
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError as exc:
            if _is_new_caller_cancellation(baseline):
                cancellation = cancellation or exc
            if task.cancelled():
                break
        except BaseException:  # ruff: ignore[blind-except] - the task's own outcome is read by the caller
            break
    return cancellation


async def _join_task[T](
    task: asyncio.Task[T],
    cancellation: asyncio.CancelledError | None,
    *,
    baseline: int | None = None,
) -> tuple[asyncio.CancelledError | None, BaseException | None]:
    """Wait for *task* through cancellation and report its own outcome.

    A failure the task itself raised is returned rather than raised, because
    the caller has to weigh it against the block's error.

    Parameters
    ----------
    baseline : int | None, default=None
        The cancellation count sampled before the work being joined. See
        :func:`_absorb_shielded`.

    Returns
    -------
    tuple[asyncio.CancelledError | None, BaseException | None]
        The first caller cancellation absorbed, and the task's own failure, if
        it had one. A cancelled task reports a fresh ``CancelledError`` rather
        than raising from ``exception()``.
    """
    cancellation = await _absorb_shielded(task, cancellation, baseline=baseline)
    if task.cancelled():
        return cancellation, asyncio.CancelledError()
    return cancellation, task.exception()


async def _reap_task[T](
    task: asyncio.Task[T],
    cancellation: asyncio.CancelledError | None,
) -> tuple[asyncio.CancelledError | None, BaseException | None]:
    """Join an interaction the composition has already cancelled.

    The task was cancelled before the ownership context was left, and the
    context exit is what lets its cleanup finish. Cancelling it again here
    would interrupt that cleanup, so this only joins it and absorbs further
    caller cancellations. The shield-retry loop keeps a cancellation from
    abandoning the task while it is still unwinding.

    A failure raised while the task unwinds is returned rather than discarded.
    A ``finally`` block that raises during cancellation ends the task with that
    failure, and the documented precedence has to rank it as the block's error.

    Returns
    -------
    tuple[asyncio.CancelledError | None, BaseException | None]
        The first caller cancellation absorbed, and the failure the task raised
        while unwinding, if any. A task that was merely cancelled reports no
        failure.
    """
    cancellation = await _absorb_shielded(task, cancellation)
    if task.cancelled():
        return cancellation, None
    return cancellation, task.exception()


@dc.dataclass(frozen=True, slots=True)
class _RaceOutcome[T]:
    """What racing one interaction against its watchdog produced."""

    value: T | None
    cancellation: asyncio.CancelledError | None
    block_error: BaseException | None


def _interaction_error_outranks(
    block_error: BaseException | None,
    cancellation: asyncio.CancelledError | None,
) -> bool:
    """Whether a reaped interaction error should replace the block error.

    Returns
    -------
    bool
        ``True`` when no block error exists, or when the only block error is a
        teardown ``CancelledError`` and no owner cancellation was recorded.
    """
    if block_error is None:
        return True
    return cancellation is None and isinstance(block_error, asyncio.CancelledError)


async def _reap_interaction[T](
    interaction: asyncio.Task[T] | None,
    cancellation: asyncio.CancelledError | None,
    block_error: BaseException | None,
) -> tuple[asyncio.CancelledError | None, BaseException | None, T | None]:
    """Join the interaction and rank any failure it raised.

    Returns
    -------
    tuple[asyncio.CancelledError | None, BaseException | None, T | None]
        The first cancellation absorbed, the block error (which the
        interaction's unwinding failure supplies only when nothing else did),
        and the interaction's successful value when it produced one.
    """
    if interaction is None:
        return cancellation, block_error, None
    cancellation, reaped = await _reap_task(interaction, cancellation)
    if reaped is not None and _interaction_error_outranks(block_error, cancellation):
        # An interaction error outranks a teardown ``CancelledError`` that the
        # context exit reported in its place. A recorded owner cancellation is
        # untouched and still takes precedence.
        block_error = reaped
    return cancellation, block_error, _completed_value(interaction)


def _watchdog_completed(watchdog: asyncio.Task[CommandResult]) -> bool:
    """Whether *watchdog* completed with a result rather than an expiry.

    Returns
    -------
    bool
        ``True`` when the watchdog is done, was not cancelled, and raised no
        failure. A lifetime expiry is a failure, so it returns ``False``.
    """
    return watchdog.done() and not watchdog.cancelled() and watchdog.exception() is None


def _cancel_pending(interaction: asyncio.Task[typ.Any] | None) -> None:
    """Cancel *interaction* when it is still pending."""
    if interaction is not None and not interaction.done():
        interaction.cancel()


def _should_cancel(
    interaction: asyncio.Task[typ.Any] | None,
    *,
    keep: bool,
) -> bool:
    """Whether the scope should request cancellation of *interaction*."""
    if keep or interaction is None:
        return False
    if interaction.done():
        return False
    return interaction.cancelling() == 0


def _cancel_unless_already(
    interaction: asyncio.Task[typ.Any] | None,
    *,
    cancelled: bool,
) -> bool:
    """Cancel *interaction* only when it has no cancellation pending.

    An interaction that cancelled itself and is unwinding its ``finally`` is
    still pending, but a second request would interrupt that cleanup or
    discard the error it was about to raise. ``cancelling()`` distinguishes
    the two cases without assuming anything about elapsed time.

    Returns
    -------
    bool
        ``True`` when this call requested the cancellation, not merely when
        the task was pending.
    """
    if cancelled:
        return False
    if interaction is None or interaction.done():
        return False
    if interaction.cancelling() != 0:
        return False
    interaction.cancel()
    return True


def _ended_cancelled(interaction: asyncio.Task[typ.Any] | None) -> bool:
    """Whether *interaction* finished as cancelled.

    Returns
    -------
    bool
        ``True`` when the task exists and reports a cancellation.
    """
    return interaction is not None and interaction.cancelled()


@dc.dataclass(frozen=True, slots=True)
class _ScopeOutcome[T]:
    """What the owned scope produced when its race resolved."""

    value: T | None
    cancellation: asyncio.CancelledError | None
    block_error: BaseException | None
    interaction: asyncio.Task[T] | None
    keep_interaction: bool
    interaction_cancelled: bool


def _interaction_outcome[T](
    interaction: asyncio.Task[T],
    done: set[asyncio.Task[typ.Any]],
) -> tuple[T | None, BaseException | None]:
    """Read a completed interaction's value or its error before the exit runs.

    A context exit that raises can replace the interaction's error, so the
    error is captured while the scope body still holds it.

    Returns
    -------
    tuple[T | None, BaseException | None]
        The interaction's value, or the error it raised.
    """
    if interaction not in done:
        return None, None
    try:
        return interaction.result(), None
    except BaseException as exc:  # ruff: ignore[blind-except] - ranked by the caller
        return None, exc


def _scope_cancellation(
    exc: asyncio.CancelledError,
    baseline: int,
    block_error: BaseException | None,
) -> tuple[asyncio.CancelledError | None, BaseException | None]:
    """Classify a ``CancelledError`` escaping the owned scope.

    Only a cancellation requested after *baseline* is the caller's. A
    ``CancelledError`` raised by the context exit is a teardown outcome, and it
    never displaces an interaction error captured before the exit ran.

    Returns
    -------
    tuple[asyncio.CancelledError | None, BaseException | None]
        The caller cancellation, if this was one, and the block error.
    """
    if _is_new_caller_cancellation(baseline):
        return exc, block_error
    return None, block_error if block_error is not None else exc


async def _race_scope[T](
    handle: RunningCommand,
    watchdog: asyncio.Task[CommandResult],
    interact: cabc.Callable[[], cabc.Coroutine[typ.Any, typ.Any, T]],
    *,
    baseline: int | None = None,
) -> _ScopeOutcome[T]:
    """Run the interaction inside the owned scope and resolve the race.

    The interaction is cancelled before the context is left when the watchdog
    expires or the caller cancels, and joined after it.

    Parameters
    ----------
    baseline : int | None, default=None
        The cancellation count sampled before any start observer ran. ``None``
        samples it here, which is correct only when no earlier callback could
        have requested the caller's cancellation.

    Returns
    -------
    _ScopeOutcome[T]
        The value an interaction delivered first, the cancellation and block
        error the scope absorbed, and whether the interaction was kept or
        cancelled.
    """
    if baseline is None:
        baseline = _cancellation_count()
    cancellation: asyncio.CancelledError | None = None
    block_error: BaseException | None = None
    interaction: asyncio.Task[T] | None = None
    value: T | None = None
    keep_interaction = False
    interaction_cancelled = False
    try:
        async with handle:
            interaction = asyncio.create_task(interact())
            try:
                done, _ = await asyncio.wait(
                    {interaction, watchdog},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if interaction in done:
                    value, block_error = _interaction_outcome(interaction, done)
                elif _watchdog_completed(watchdog):
                    # The child settled without the watchdog expiring. The
                    # interaction must deliver its own outcome: a foreground
                    # wait may be about to raise its expiry, so it is joined
                    # rather than reaped on a fixed window.
                    keep_interaction = True
            finally:
                if _should_cancel(interaction, keep=keep_interaction):
                    interaction.cancel()
                    interaction_cancelled = True
    except asyncio.CancelledError as exc:
        cancellation, block_error = _scope_cancellation(exc, baseline, block_error)
        interaction_cancelled = _cancel_unless_already(
            interaction, cancelled=interaction_cancelled
        )
    except BaseException as exc:  # ruff: ignore[blind-except] - ranked by the caller
        # A teardown failure outranks an interaction that ended as cancelled,
        # in either ordering. A caller cancellation is recorded separately and
        # still takes precedence over both.
        if block_error is None or _ended_cancelled(interaction):
            block_error = exc
        interaction_cancelled = _cancel_unless_already(
            interaction, cancelled=interaction_cancelled
        )
    return _ScopeOutcome(
        value,
        cancellation,
        block_error,
        interaction,
        keep_interaction,
        interaction_cancelled,
    )


async def _race_interaction[T](
    handle: RunningCommand,
    watchdog: asyncio.Task[CommandResult],
    interact: cabc.Callable[[], cabc.Coroutine[typ.Any, typ.Any, T]],
    *,
    baseline: int | None = None,
) -> _RaceOutcome[T]:
    """Race the interaction against the watchdog and settle the context.

    Returns
    -------
    _RaceOutcome[T]
        The interaction's value when it completed first, the cancellation the
        composition absorbed, and the block error it ranked.
    """
    scope = await _race_scope(handle, watchdog, interact, baseline=baseline)
    cancellation, block_error, reaped = await _reap_interaction(
        scope.interaction,
        scope.cancellation,
        scope.block_error,
    )
    # The composition did not cancel it: the interaction ended on its own as
    # cancelled. That is an outcome, not a successful value, so it becomes the
    # block error and is ranked by the documented precedence. It never
    # displaces a recorded caller cancellation or a context-exit failure.
    independent_cancel = (
        scope.keep_interaction
        and not scope.interaction_cancelled
        and _ended_cancelled(scope.interaction)
    )
    if independent_cancel and block_error is None:
        block_error = asyncio.CancelledError()
    value = scope.value
    if value is None:
        value = reaped
    return _RaceOutcome(value, cancellation, block_error)


async def _wait_within_budget(
    handle: RunningCommand,
    deadline: float,
    clock: cabc.Callable[[], float],
) -> CommandResult:
    """Wait with the budget that remains when the watchdog coroutine starts.

    Returns
    -------
    CommandResult
        The handle's recorded outcome.
    """
    return await handle.wait(timeout=_remaining_budget(deadline, clock))


def _start_watchdog(
    handle: RunningCommand,
    deadline: float,
    clock: cabc.Callable[[], float],
) -> asyncio.Task[CommandResult]:
    """Arm the one named watchdog wait for *handle*.

    Returns
    -------
    asyncio.Task[CommandResult]
        The watchdog task, already scheduled.
    """
    return asyncio.create_task(
        _wait_within_budget(handle, deadline, clock),
        name=_WATCHDOG_NAME,
    )


def _completed_value[T](interaction: asyncio.Task[T] | None) -> T | None:
    """Return an interaction's successful value if it has one.

    Returns
    -------
    T | None
        The value when the task completed without cancellation or failure,
        otherwise ``None``. A failure is read by the join, not here.
    """
    if interaction is None or not interaction.done():
        return None
    if interaction.cancelled() or interaction.exception() is not None:
        return None
    return interaction.result()


async def _run_watchdog[T](
    handle: RunningCommand,
    watchdog: asyncio.Task[CommandResult],
    interact: cabc.Callable[[], cabc.Coroutine[typ.Any, typ.Any, T]],
    *,
    baseline: int | None = None,
) -> T:
    """Run the race, join the watchdog, and apply the documented precedence."""
    outcome = await _race_interaction(handle, watchdog, interact, baseline=baseline)
    cancellation, expiry = await _join_task(watchdog, outcome.cancellation)
    _raise_for_outcome(cancellation, outcome.block_error, expiry)
    return typ.cast("T", outcome.value)


async def _bounded[T](
    handle: RunningCommand,
    deadline: float,
    interact: cabc.Callable[[], cabc.Coroutine[typ.Any, typ.Any, T]],
    *,
    clock: cabc.Callable[[], float] = time.monotonic,
    baseline: int | None = None,
) -> T:
    """Run *interact* under the lifetime budget ending at *deadline*.

    The composition is the one the users' guide publishes. The watchdog owns
    the expiry; the interaction owns the caller's work. Leaving the handle
    context settles a child that is still live, so an interaction that finishes
    first still ends the child rather than leaving it to the watchdog.

    The interaction is cancelled before the context is left when the watchdog
    expires or the caller cancels, and joined after it. Neither the context exit
    nor the outer cancellation handler cancels it a second time. A cleanup that awaits
    the child's settlement therefore cannot keep the child alive until the
    deadline. When the watchdog completes successfully, the child has already
    settled, so the interaction is joined instead of cancelled; its own outcome
    is delivered to the caller.

    Parameters
    ----------
    handle : RunningCommand
        The owned handle. Its context is entered here and left on every path.
    deadline : float
        The absolute monotonic deadline, sampled before ``start()``.
    interact : cabc.Callable[[], cabc.Coroutine]
        A factory for the interaction coroutine. It is created as a task only
        after the watchdog exists.
    clock : cabc.Callable[[], float], default=time.monotonic
        The clock the remaining budget is measured against. Injectable so a
        case can script spawn time without racing the wall clock.
    baseline : int | None, default=None
        The cancellation count sampled before any start observer ran. ``None``
        samples it when the scope starts.

    Returns
    -------
    T
        The interaction's own result when it completed first.

    Raises
    ------
    asyncio.CancelledError
        If the caller was cancelled; the watchdog is joined first.
    TimeoutExpired
        If the watchdog's budget expired, chaining a concurrent block error.
    BaseException
        The block's error, or a non-expiry watchdog failure, in the documented
        precedence order.
    """  # ruff: ignore[docstring-extraneous-exception] - the precedence is the contract
    watchdog = _start_watchdog(handle, deadline, clock)
    return await _run_watchdog(handle, watchdog, interact, baseline=baseline)


def _raise_for_outcome(
    cancellation: asyncio.CancelledError | None,
    block_error: BaseException | None,
    watchdog_failure: BaseException | None,
) -> None:
    """Apply ADR-032's precedence to a finished bounded run.

    A cancellation always wins because it is a request that the task stop, not
    a result to report. The lifetime expiry outranks the block's own error so a
    caller is told the child's budget ended, with that block error chained as
    the cause. A non-expiry watchdog failure is last, because it describes the
    observer rather than the interaction.

    The public API reports a settlement ``after`` hook's ``TimeoutExpired``
    exactly as it reports the watchdog's own deadline. This composition cannot
    tell the two apart, so any ``TimeoutExpired`` from the watchdog receives
    lifetime-expiry precedence; a hook used here that needs its failure read as
    something other than an expiry must raise a distinct error.

    Raises
    ------
    asyncio.CancelledError
        If a caller cancellation was absorbed.
    BaseException
        The expiry, block error, or other watchdog failure the precedence
        selects.
    """  # ruff: ignore[docstring-extraneous-exception] - every branch raises one of the three
    if cancellation is not None:
        raise cancellation
    if isinstance(watchdog_failure, TimeoutExpired):
        _raise_expiry(watchdog_failure, block_error)
    if block_error is not None:
        raise block_error
    if watchdog_failure is not None:
        raise watchdog_failure


def _raise_expiry(
    expiry: TimeoutExpired,
    block_error: BaseException | None,
) -> typ.NoReturn:
    """Raise the lifetime expiry, chaining a concurrent block error.

    Raises
    ------
    TimeoutExpired
        Always, with *block_error* as its cause when one exists.
    """  # ruff: ignore[docstring-extraneous-exception] - the instance is the expiry this helper raises
    if block_error is not None:
        raise expiry from block_error
    raise expiry


@dc.dataclass(frozen=True, slots=True)
class _Launch:
    """What a bounded run needs to start a child and observe its PID.

    ``on_started`` is called as soon as ``start()`` returns, before any wait.
    An external watchdog can then record the child immediately, so a recipe
    that wedges before the first wait is still externally bound. A registration
    failure in that observer settles the started handle through the ownership
    context. ``start_timeout`` is the default wait deadline passed to
    ``start()``, never a lifetime bound.
    """

    command: SafeCmd
    context: ExecutionContext
    on_started: cabc.Callable[[RunningCommand], None] | None = None
    start_timeout: float | None = None


async def _settle_observer_failure(
    handle: RunningCommand,
    *,
    baseline: int,
) -> None:
    """Settle *handle* after its observer failed, preserving cancellation.

    Parameters
    ----------
    baseline : int
        The cancellation count sampled before the observer ran. An observer
        that requests its own task's cancellation and then raises would
        otherwise have that request mistaken for history.

    Raises
    ------
    asyncio.CancelledError
        If a caller cancellation arrived while the teardown was unwinding.
        It outranks the observer's earlier failure.
    """  # ruff: ignore[docstring-extraneous-exception] - the instance is the cancellation this helper raises
    teardown = asyncio.ensure_future(handle.__aexit__(None, None, None))
    cancellation, _failure = await _join_task(teardown, None, baseline=baseline)
    if cancellation is not None:
        raise cancellation


async def _start_launch_with_baseline(
    launch: _Launch,
) -> tuple[RunningCommand, int]:
    """Start *launch* and sample the caller cancellation count before its observer.

    Returns
    -------
    tuple[RunningCommand, int]
        The owned handle and the cancellation count sampled before
        ``on_started`` ran, for the composition to classify later requests.
    """
    handle = await launch.command.start(
        context=launch.context,
        timeout=launch.start_timeout,
    )
    baseline = _cancellation_count()
    if launch.on_started is not None:
        try:
            launch.on_started(handle)
        except BaseException:
            # The child is live and nobody else holds it yet. The ownership
            # context is the same settlement a normal exit applies.
            await _settle_observer_failure(handle, baseline=baseline)
            raise
    return handle, baseline


async def _start_launch(launch: _Launch) -> RunningCommand:
    """Start *launch*'s command and announce the handle to its observer.

    Returns
    -------
    RunningCommand
        The owned handle, before any wait begins.
    """
    handle, _baseline = await _start_launch_with_baseline(launch)
    return handle


async def _run_bounded[T](
    launch: _Launch,
    interact: cabc.Callable[[RunningCommand], cabc.Coroutine[typ.Any, typ.Any, T]],
    *,
    budget: _Budget,
) -> _LifetimeRun[T]:
    """Sample the deadline before ``start()``, then run ``_bounded``.

    The sampling order is the contract: the budget includes admission, spawn,
    the ``start`` event, and task attachment. A ``start()`` slower than the
    budget leaves a zero remaining budget, and the composition expires
    deterministically rather than granting a fresh window.

    A ``TimeoutExpired`` raised by the watchdog is recorded as the expiry
    whatever produced it: the handle API reports a settlement ``after`` hook's
    ``TimeoutExpired`` exactly as it reports the watchdog's deadline, so this
    helper cannot distinguish them either. A hook used here must raise a
    distinct error if the caller has to tell its failure from an expiry.

    Returns
    -------
    _LifetimeRun[T]
        The interaction's value and the recorded outcome, plus the expiry when
        the watchdog ended the run. Block errors and non-expiry watchdog
        failures propagate, because ``_bounded`` has already ranked them.
    """
    deadline = budget.deadline()
    handle, baseline = await _start_launch_with_baseline(launch)
    watchdog = _start_watchdog(handle, deadline, budget.clock)
    try:
        value = await _run_watchdog(
            handle,
            watchdog,
            lambda: interact(handle),
            baseline=baseline,
        )
    except TimeoutExpired as raised:
        watchdog_expiry = None
        if watchdog.done() and not watchdog.cancelled():
            failure = watchdog.exception()
            if isinstance(failure, TimeoutExpired):
                watchdog_expiry = failure
        return _LifetimeRun(
            interaction=None,
            result=handle.result,
            expiry=watchdog_expiry,
            handle=handle,
            raised=raised,
        )
    return _LifetimeRun(
        interaction=value,
        result=handle.result,
        expiry=None,
        handle=handle,
    )
