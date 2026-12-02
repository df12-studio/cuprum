"""A failed start reclaims the child and releases its output transports.

The child is spawned before its start event and its stream tasks are attached.
A failure in either step leaves no handle to settle, so the startup reclaim is
the only route that can stop the child and close the parent's read pipes.
"""

from __future__ import annotations

import asyncio
import typing as typ
from types import SimpleNamespace

from cuprum._process_handle import control, tasks
from cuprum._subprocess_startup_abandon import _release_output_transports

if typ.TYPE_CHECKING:
    import asyncio as asyncio_typing

    import pytest

    from cuprum._subprocess_spawn import _SubprocessExecution


def _fake_process() -> asyncio.subprocess.Process:
    """Return the placeholder process the patched steps ignore."""
    return typ.cast("asyncio.subprocess.Process", object())


def _fake_execution() -> _SubprocessExecution:
    """Return the execution shape the reclaim reads."""
    return typ.cast(
        "_SubprocessExecution",
        SimpleNamespace(
            ctx=SimpleNamespace(cancel_grace=1.0),
            owns_process_group=False,
            observation=object(),
        ),
    )


def test_a_failed_start_releases_the_output_transports(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The reclaim terminates the child before releasing its pipes."""

    async def scenario() -> None:
        """Record the order of termination and transport release."""
        calls: list[str] = []

        async def fake_terminate(
            _process: asyncio_typing.subprocess.Process,
            _grace: float,
            *,
            owns_group: bool,
            observation: object,
        ) -> None:
            """Record the termination and its group-ownership policy."""
            await asyncio.sleep(0)
            calls.append(f"terminated:owns_group={owns_group}")

        async def fake_release(
            _process: asyncio_typing.subprocess.Process,
            _execution: _SubprocessExecution,
        ) -> None:
            """Record the transport release."""
            await asyncio.sleep(0)
            calls.append("released-transports")

        monkeypatch.setattr(control, "_terminate_shielded", fake_terminate)
        monkeypatch.setattr(
            "cuprum._subprocess_startup_abandon._release_output_transports",
            fake_release,
        )
        await tasks._reclaim_failed_start(_fake_process(), _fake_execution())
        assert calls == [
            "terminated:owns_group=False",
            "released-transports",
        ], f"the reclaim must terminate, then release, got {calls!r}"

    asyncio.run(scenario())


def test_the_transport_release_is_best_effort(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real release helper reports a close failure instead of raising."""

    async def scenario() -> None:
        """Release a fake process whose transport close raises."""
        process = SimpleNamespace(
            stdout=SimpleNamespace(close=_failing_close),
            stderr=None,
        )

        await _release_output_transports(
            typ.cast("asyncio.subprocess.Process", process),
            _fake_execution(),
        )

    asyncio.run(scenario())


def _failing_close() -> None:
    """Fail a transport close so the helper's handling is exercised."""
    message = "transport close failed"
    raise RuntimeError(message)
