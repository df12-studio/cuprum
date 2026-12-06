"""Result assembly is pure; publishing the exit event is a separate step.

The handle's settled result and its ``exit`` event must agree about the
child's measurements, and the event must be emitted exactly once per run. The
two properties are easiest to state separately: assembly takes an already
measured value and performs no probe or emission, while the publish step is the
one place the measurement is taken and the event is emitted.
"""

from __future__ import annotations

import asyncio
import dataclasses as dc
import typing as typ

import pytest

from cuprum import _wait4_spawn
from cuprum._pipeline_types import _EventDetails
from cuprum._process_handle import coordinator, results
from cuprum._rusage import ChildResourceUsage
from cuprum.unittests._running_command_support import (
    _handle,
    _observe,
    _StubProcess,
)
from cuprum.unittests._stream_drain_support import captured

if typ.TYPE_CHECKING:
    from cuprum.sh import CommandResult

_USAGE = ChildResourceUsage(
    max_rss_bytes=7,
    user_cpu_seconds=0.5,
    system_cpu_seconds=0.25,
)


def _outcome() -> results._HandleOutcome:
    """Return a settled outcome carrying one payload per stream."""
    return results._handle_outcome(
        0,
        2.0,
        (captured("out"), captured("err")),
    )


def test_assembly_performs_no_measurement_or_publication(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The assembler uses the supplied usage and probes nothing itself."""

    async def build_run() -> results._HandleRun:  # ruff: ignore[unused-async] - asyncio.run needs a coroutine to give the helper its loop.
        """Build the run inside a loop, as the handle helper requires."""
        return _handle(_StubProcess())._run

    run = asyncio.run(build_run())

    def fail(*_args: object, **_kwargs: object) -> object:
        """Fail if assembly measures or publishes anything."""
        message = "assembly must not measure or publish"
        raise AssertionError(message)

    monkeypatch.setattr(_wait4_spawn, "resource_usage_for", fail)
    monkeypatch.setattr(results, "_emit_run_exit_event", fail)
    result = results._assemble_handle_result(
        run,
        _outcome(),
        _USAGE,
        capture_bytes=False,
    )
    assert result.max_rss_bytes == 7, (
        "the assembler must report the supplied measurement"
    )
    assert result.user_cpu_seconds == pytest.approx(0.5), (
        "the assembler must not substitute its own measurement"
    )
    assert result.system_cpu_seconds == pytest.approx(0.25), (
        "the assembler must report every supplied figure"
    )
    assert result.stdout == "out", f"assembly changed stdout: {result.stdout!r}"
    assert result.stderr == "err", f"assembly changed stderr: {result.stderr!r}"


def test_the_publish_step_emits_one_exit_event() -> None:
    """The publish step measures and emits the run's exit event once."""
    events, observer = _observe()

    async def publish() -> None:  # ruff: ignore[unused-async] - asyncio.run needs a coroutine to give the helper its loop.
        """Publish one run's exit event from inside its loop."""
        process = _StubProcess()
        run = _handle(process)._run
        observation = run.execution.observation
        observation.hooks = dc.replace(
            observation.hooks,
            observe_hooks=(observer,),
        )
        observation.emit("plan", _EventDetails(pid=process.pid))
        results._publish_handle_exit(run, _outcome())

    asyncio.run(publish())
    exits = [event for event in events if event.phase == "exit"]
    assert len(exits) == 1, (
        f"the publish step must emit exactly one exit event, got {exits!r}"
    )
    assert exits[0].exit_code == 0, (
        f"the exit event must carry the settled code, got {exits[0].exit_code}"
    )


def test_settlement_publishes_the_exit_event_once_per_run() -> None:
    """A driven text settlement assembles after exactly one emission."""
    events, observer = _observe()

    async def settle() -> CommandResult:
        """Drive one settlement from inside its loop."""
        process = _StubProcess()
        handle = _handle(process)
        observation = handle._run.execution.observation
        observation.hooks = dc.replace(
            observation.hooks,
            observe_hooks=(observer,),
        )
        observation.emit("plan", _EventDetails(pid=process.pid))
        process.exit_with(0)
        return await coordinator._settle_handle_run(handle._run)

    result = asyncio.run(settle())
    exits = [event for event in events if event.phase == "exit"]
    assert len(exits) == 1, f"one run must publish one exit event, got {exits!r}"
    assert result.exit_code == 0, (
        f"the settled result must report the child's code, got {result.exit_code}"
    )
