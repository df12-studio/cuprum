"""Platform probes: the Windows rescue path and zombie-aware liveness."""

from __future__ import annotations

import os
import subprocess  # ruff: ignore[suspicious-subprocess-import] - starts a real session leader for the reclaim test.
import time
import typing as typ
from pathlib import Path

import pytest

from tests.helpers import supervised_scenario as _supervised
from tests.helpers.live_byte_support import _proc_state, has_ended, is_alive

_PORTABLE_SCENARIOS = (
    "prefix_before_input",
    "malformed_split_utf8",
    "large_simultaneous",
    "stalled_then_wait",
    "cancel_while_blocked",
    "close_one_stream",
    "cancel_context_while_output_blocked",
    "cancel_waiter_while_stdin_blocked",
    "repeated_cancellation_during_teardown",
    "stalled_then_resumed",
)

_POSIX_SCENARIOS = (
    # Windows' asyncio named-pipe transport does not surface a pipe closed by
    # a live child as EOF; a plain asyncio probe shows the same. POSIX only.
    "independent_eof",
    "terminate_releases_a_blocked_trailer",
    "descendant_own_group",
    "descendant_inherit",
    # This scenario observes the child's raw PID to prove it was reaped, and
    # the standard library offers no non-signalling liveness probe on Windows.
    "live_failure_stops_held_child",
    "stdin_failure_stops_held_child",
)


@pytest.mark.timeout(10)
def test_the_windows_rescue_kills_the_scenario_tree(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A rescued Windows scenario is terminated with its descendants."""
    calls: list[typ.Any] = []

    class _TreeProcess:
        """A process double that records its own kill and wait."""

        pid = 4242

        def kill(self) -> None:
            """Record a direct kill."""
            calls.append("killed")

        def wait(self, timeout: float | None = None) -> int:
            """Record the reap and report success."""
            calls.append(("waited", timeout))
            return 0

    def fake_run(
        argv: list[str],
        *,
        check: bool,
        capture_output: bool,
    ) -> object:
        """Record the taskkill invocation and report success."""
        calls.append(("taskkill", argv, check, capture_output))
        return object()

    monkeypatch.setattr(subprocess, "run", fake_run)
    process = typ.cast("subprocess.Popen[str]", _TreeProcess())
    _supervised._kill_session(process, platform="nt")
    assert calls == [
        ("taskkill", ["taskkill", "/T", "/F", "/PID", "4242"], False, True),
        ("waited", 10),
    ], f"the Windows rescue must terminate the tree, got {calls!r}"


@pytest.mark.timeout(10)
def test_the_windows_rescue_falls_back_to_the_direct_child(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A missing ``taskkill`` still kills and reaps the scenario process."""
    calls: list[typ.Any] = []

    class _TreeProcess:
        """A process double that records its own kill and wait."""

        pid = 4242

        def kill(self) -> None:
            """Record a direct kill."""
            calls.append("killed")

        def wait(self, timeout: float | None = None) -> int:
            """Record the reap and report success."""
            calls.append(("waited", timeout))
            return 0

    def missing_taskkill(*_args: object, **_kwargs: object) -> object:
        """Report that the Windows taskkill tool is unavailable."""
        message = "taskkill is unavailable"
        raise FileNotFoundError(message)

    monkeypatch.setattr(subprocess, "run", missing_taskkill)
    process = typ.cast("subprocess.Popen[str]", _TreeProcess())
    _supervised._kill_session(process, platform="nt")
    assert calls == ["killed", ("waited", 10)], (
        f"the fallback must kill and reap the direct child, got {calls!r}"
    )


@pytest.mark.skipif(
    not Path("/proc/self/stat").is_file(),
    reason="the zombie state probe requires procfs",
)
@pytest.mark.timeout(10)
def test_a_zombie_descendant_counts_as_ended() -> None:
    """A zombie has ended for the descendant probe but still answers signal 0."""
    pid = os.fork()
    if pid == 0:
        os._exit(0)
    try:
        deadline = time.monotonic() + 5.0
        while _proc_state(pid) != "Z":
            assert time.monotonic() < deadline, "the child must become a zombie"
            time.sleep(0.01)
        assert has_ended(pid), "a zombie must count as ended"
        assert is_alive(pid), "signal zero must still answer for a zombie"
    finally:
        os.waitpid(pid, 0)
