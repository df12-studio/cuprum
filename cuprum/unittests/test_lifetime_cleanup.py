"""Guard-rail tests for the external watchdog used by the lifetime tests.

The watchdog's whole job is to make a wedged recipe fail safely. These cases
pin the ways it could instead become dangerous or miss the child it exists to
kill: signalling a non-positive PID, which addresses every process or the
caller's process group; signalling a recycled numeric PID after the recorded
process was reaped; and missing a PID registered after the expiry snapshot.
They also confirm that a live child recorded before or after expiry is still
stopped through the identity-safe handle.
"""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess  # ruff: ignore[suspicious-subprocess-import] - fixed argv starts a controlled sleeper.
import sys
import typing as typ

import pytest

from tests.helpers import lifetime_cleanup
from tests.helpers.lifetime_cleanup import ExternalWatchdog

if typ.TYPE_CHECKING:
    import collections.abc as cabc

_PIDFDS_AVAILABLE = hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal")


def _spawn_sleeper() -> subprocess.Popen[bytes]:
    """Start a child that sleeps until a signal stops it."""
    return subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


_FORKING_SCRIPT = (
    "import os, time\n"
    "pid = os.fork()\n"
    "if pid == 0:\n"
    "    os._exit(0)\n"
    "print(pid, flush=True)\n"
    "time.sleep(60)\n"
)


@contextlib.contextmanager
def _zombie_descendant() -> cabc.Iterator[tuple[subprocess.Popen[bytes], int]]:
    """Run a child that forks a descendant which exits unreaped."""
    with subprocess.Popen(  # ruff: ignore[subprocess-without-shell-equals-true] - fixed argv runs a literal script.
        [sys.executable, "-c", _FORKING_SCRIPT],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    ) as child:
        assert child.stdout is not None, "the forking child must expose its pipe"
        descendant = int(child.stdout.readline())
        child.stdout.close()
        try:
            yield child, descendant
        finally:
            if child.poll() is None:
                child.kill()


def _stop_and_reap(child: subprocess.Popen[bytes]) -> None:
    """Kill *child* if it still runs, then collect it."""
    if child.poll() is None:
        child.kill()
    child.wait(timeout=10)


def _wait_for_kill(child: subprocess.Popen[bytes]) -> None:
    """Block until the watchdog kills *child*, but not forever."""
    with contextlib.suppress(subprocess.TimeoutExpired):
        child.wait(timeout=10)


def _record_pidfd_sends(
    monkeypatch: pytest.MonkeyPatch,
    sent: list[int],
) -> None:
    """Record every pidfd signal while still delivering it."""
    real_send = signal.pidfd_send_signal

    def record_send(pidfd: int, sig: int) -> None:
        sent.append(pidfd)
        real_send(pidfd, sig)

    monkeypatch.setattr(signal, "pidfd_send_signal", record_send)


def _record_numeric_kills(
    monkeypatch: pytest.MonkeyPatch,
    killed: list[int],
) -> None:
    """Record any numeric kill, which must never happen without a pidfd."""
    monkeypatch.setattr(
        lifetime_cleanup.os,
        "kill",
        lambda pid, _sig: killed.append(pid),
    )


def _expire_and_wait(guard: ExternalWatchdog, child: subprocess.Popen[bytes]) -> None:
    """Record a live child and wait for the expiry to kill it."""
    guard.record(child.pid)
    _wait_for_kill(child)


def _record_after_expiry(
    guard: ExternalWatchdog,
    child: subprocess.Popen[bytes],
) -> None:
    """Wait for the expiry snapshot, then record a live child."""
    assert guard._snapshot_done.wait(timeout=5.0), (
        "the expiry snapshot must finish before the late record"
    )
    guard.record(child.pid)
    _wait_for_kill(child)


def _expire_without_a_pidfd(guard: ExternalWatchdog) -> None:
    """Record a PID and wait for the expiry to refuse to signal it."""
    guard.record(4321)
    assert guard._snapshot_done.wait(timeout=5.0), (
        "the expiry must signal before the refusal is asserted"
    )


def test_record_rejects_non_positive_pids() -> None:
    """A non-positive PID is refused before it can reach ``os.kill``."""
    with ExternalWatchdog(10.0, context="non-positive") as guard:
        with pytest.raises(ValueError, match="non-positive PID 0"):
            guard.record(0)
        with pytest.raises(ValueError, match="non-positive PID -1"):
            guard.record(-1)


@pytest.mark.skipif(
    not _PIDFDS_AVAILABLE, reason="identity-safe pidfds are unavailable"
)
def test_expiry_kills_a_live_child_through_its_pidfd(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Expiry stops a live recorded child through the retained pidfd."""
    sent: list[int] = []
    _record_pidfd_sends(monkeypatch, sent)
    child = _spawn_sleeper()
    try:
        with (
            pytest.raises(AssertionError, match="external watchdog expired"),
            ExternalWatchdog(0.1, context="pidfd expiry") as guard,
        ):
            _expire_and_wait(guard, child)
        assert sent, "expiry must signal through the retained pidfd"
        assert child.poll() is not None, "the pidfd signal must stop the child"
    finally:
        _stop_and_reap(child)


@pytest.mark.skipif(
    not _PIDFDS_AVAILABLE, reason="identity-safe pidfds are unavailable"
)
def test_exit_survivor_cleanup_kills_through_the_pidfd(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A child alive at exit is stopped through the retained pidfd."""
    sent: list[int] = []
    _record_pidfd_sends(monkeypatch, sent)
    child = _spawn_sleeper()
    try:
        with (
            pytest.raises(AssertionError, match="survived owned cleanup"),
            ExternalWatchdog(30.0, context="pidfd survivor") as guard,
        ):
            guard.record(child.pid)
        assert sent, "survivor cleanup must signal through the retained pidfd"
        _wait_for_kill(child)
        assert child.poll() is not None, "the pidfd signal must stop the survivor"
    finally:
        _stop_and_reap(child)


@pytest.mark.skipif(
    not _PIDFDS_AVAILABLE, reason="identity-safe pidfds are unavailable"
)
def test_a_descendant_zombie_counts_as_stopped() -> None:
    """An unreaped descendant zombie must not fail the guard."""
    with (
        _zombie_descendant() as (_child, descendant),
        ExternalWatchdog(30.0, context="descendant zombie") as guard,
    ):
        guard.record(descendant, owned=False)
        assert guard._has_stopped(descendant), (
            "an orphaned descendant's zombie must count as stopped"
        )


def test_an_unreaped_direct_child_still_fails_the_guard() -> None:
    """A direct child must disappear; its zombie is still a reaping defect."""
    with (
        subprocess.Popen([sys.executable, "-c", "pass"]) as child,
        pytest.raises(AssertionError, match="survived owned cleanup"),
        ExternalWatchdog(30.0, context="direct zombie") as guard,
    ):
        guard.record(child.pid)


def test_a_pid_recorded_after_expiry_is_killed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A late registration is stopped through its own pidfd.

    The timer expires before the PID is known. The expiry's snapshot cannot
    include it, so ``record`` has to notice the flag and signal it itself.
    """
    sent: list[int] = []
    _record_pidfd_sends(monkeypatch, sent)
    child = _spawn_sleeper()
    try:
        with (
            pytest.raises(AssertionError, match="external watchdog expired"),
            ExternalWatchdog(0.1, context="late pid") as guard,
        ):
            _record_after_expiry(guard, child)
        assert sent, "record() must signal through the late pidfd"
        assert child.poll() is not None, (
            "record() must kill a live child registered after expiry"
        )
    finally:
        _stop_and_reap(child)


def test_expiry_refuses_to_signal_without_an_identity_safe_handle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Expiry never falls back to a numeric PID that may have been recycled."""
    killed: list[int] = []
    monkeypatch.setattr(lifetime_cleanup, "_open_pidfd", lambda _pid: None)
    _record_numeric_kills(monkeypatch, killed)
    with (
        pytest.raises(AssertionError, match="identity-safe pidfd") as caught,
        ExternalWatchdog(0.1, context="no pidfd") as guard,
    ):
        _expire_without_a_pidfd(guard)
    assert "4321" in str(caught.value), "the refusal must name the recorded PID"
    assert not killed, "no numeric PID may be signalled without a safe handle"


def test_survivor_cleanup_refuses_to_signal_without_a_safe_handle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Survivor cleanup never falls back to a numeric PID either."""
    killed: list[int] = []
    monkeypatch.setattr(lifetime_cleanup, "_open_pidfd", lambda _pid: None)
    monkeypatch.setattr(
        ExternalWatchdog,
        "_has_stopped",
        lambda _guard, _pid: False,
    )
    _record_numeric_kills(monkeypatch, killed)
    with (
        pytest.raises(AssertionError, match="identity-safe pidfd") as caught,
        ExternalWatchdog(30.0, context="no pidfd survivor") as guard,
    ):
        guard.record(4321)
    assert "4321" in str(caught.value), "the refusal must name the recorded PID"
    assert not killed, "no numeric PID may be signalled without a safe handle"
