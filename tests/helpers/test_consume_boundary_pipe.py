"""Differential pipe tests for arbitrary native read boundaries.

The file-backed oracle can only request a fixed read size, so its CPython
schedule is an expected schedule rather than an observed read trace. These
tests write one chunk at a time to a pipe and wait for the native consumer to
drain it before writing the next. That forces the decoder to observe exactly
the generated boundaries, and CPython's incremental decoder is evaluated on
the same sequence for comparison.
"""

from __future__ import annotations

import os
import random
import sys
import threading
import time

import pytest

from cuprum import _rust_backend, _streams_rs
from tests.helpers.consume_boundary_incremental import (
    _INCREMENTAL_NAMED_CASES,
    incremental_decode_chunks,
)

if sys.platform != "win32":
    import fcntl
    import struct
    import termios

pytestmark = pytest.mark.skipif(
    sys.platform == "win32",
    reason="pipe read-boundary control is POSIX-only",
)

_DRAIN_TIMEOUT_SECONDS = 5.0
_JOIN_TIMEOUT_SECONDS = 10.0


@pytest.fixture(autouse=True)
def _require_native_extension() -> None:
    if not _rust_backend.is_available():
        pytest.skip("Rust extension is not installed")


def _fionread(fd: int) -> int:
    """Return how many unread bytes the pipe currently holds."""
    request = struct.pack("i", 0)
    return struct.unpack("i", fcntl.ioctl(fd, termios.FIONREAD, request))[0]


def _wait_for_drain(fd: int) -> None:
    """Wait until the consumer has removed the last written chunk from the pipe."""
    deadline = time.monotonic() + _DRAIN_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        if _fionread(fd) == 0:
            return
        time.sleep(0.001)
    pytest.fail("native consumer did not drain the pipe")


def _write_all(fd: int, chunk: bytes) -> None:
    """Write one chunk, coping with a partial pipe write."""
    view = memoryview(chunk)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            pytest.fail("pipe write made no progress")
        view = view[written:]


def _write_chunks(
    write_fd: int,
    read_fd: int,
    payload: bytes,
    boundaries: list[int],
) -> None:
    """Write one chunk, wait for the native read, then write the next."""
    start = 0
    for boundary in [*boundaries, len(payload)]:
        stop = min(max(boundary, start), len(payload))
        if stop > start:
            _write_all(write_fd, payload[start:stop])
            _wait_for_drain(read_fd)
            start = stop


def _consume_via_pipe(payload: bytes, boundaries: list[int]) -> str:
    """Consume ``payload`` so each chunk is one native read, then return the text."""
    read_fd, write_fd = os.pipe()
    results: list[str] = []
    errors: list[BaseException] = []
    write_open = True

    def consume() -> None:
        try:
            results.append(
                _streams_rs.rust_consume_stream(
                    read_fd,
                    buffer_size=max(len(payload), 1),
                )
            )
        except BaseException as error:  # ruff: ignore[blind-except] - re-raised below.
            errors.append(error)

    thread = threading.Thread(target=consume)
    thread.start()
    try:
        _write_chunks(write_fd, read_fd, payload, boundaries)
        os.close(write_fd)
        write_open = False
        thread.join(timeout=_JOIN_TIMEOUT_SECONDS)
    finally:
        if write_open:
            os.close(write_fd)
        os.close(read_fd)

    if thread.is_alive():
        pytest.fail("native consumer did not finish")
    if errors:
        raise errors[0]
    if not results:
        pytest.fail("native consumer returned no text")
    return results[0]


@pytest.mark.parametrize(("label", "payload"), _INCREMENTAL_NAMED_CASES)
def test_native_pipe_matches_cpython_incremental_for_named_witnesses(
    label: str,
    payload: bytes,
) -> None:
    """Named replacement witnesses must agree on independently chosen boundaries."""
    boundaries = [1, 2, 3, max(1, len(payload) - 1), len(payload)]
    expected = incremental_decode_chunks(payload, boundaries)
    actual = _consume_via_pipe(payload, boundaries)
    assert actual == expected, f"{label}: pipe chunking diverged"


def test_native_pipe_matches_cpython_incremental_for_seeded_boundaries() -> None:
    """A generated payload and boundary sequence must agree on both decoders."""
    # Deterministic test data; cryptographic randomness is irrelevant here.
    rng = random.Random(0x758)  # ruff: ignore[suspicious-non-cryptographic-random-usage]
    payload = bytes(rng.randrange(0, 256) for _ in range(64))
    boundaries = sorted(rng.randrange(0, len(payload) + 1) for _ in range(8))
    expected = incremental_decode_chunks(payload, boundaries)
    actual = _consume_via_pipe(payload, boundaries)
    assert actual == expected, (
        f"pipe chunking diverged for {payload!r} at {boundaries!r}"
    )
