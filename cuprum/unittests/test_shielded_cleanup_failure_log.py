"""A cleanup failure discarded behind a cancellation is still recorded.

``_shielded_cleanup`` finishes its cleanup and re-raises the caller's
cancellation, which outranks any failure the cleanup produced. Without an
explicit record that failure would disappear with the task's unread exception,
so the module log carries it instead. A cleanup that succeeds, or one that is
merely cancelled, stays silent.
"""

from __future__ import annotations

import asyncio
import logging

import pytest

from cuprum._process_lifecycle import _shielded_cleanup
from cuprum.unittests._adapter_test_support import capturing_logger


def test_a_cancelled_caller_still_records_the_cleanup_failure() -> None:
    """The failed cleanup is logged with its class, not its message."""

    async def run_case() -> None:
        """Cancel a caller mid-cleanup, then fail that cleanup."""
        entered = asyncio.Event()
        release = asyncio.Event()

        async def cleanup() -> None:
            """Announce entry, wait to be released, then fail."""
            entered.set()
            await release.wait()
            message = "cleanup failed"
            raise RuntimeError(message)

        with capturing_logger("cuprum.lifecycle") as capture:
            task = asyncio.create_task(_shielded_cleanup(cleanup()))
            await entered.wait()
            task.cancel()
            for _ in range(8):
                await asyncio.sleep(0)
            assert not task.done(), "the caller unwound before cleanup finished"
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert len(capture.records) == 1, (
            f"one discarded failure must produce one record, got {capture.records!r}"
        )
        record = capture.records[0]
        assert record.levelno == logging.WARNING, (
            "a cleanup that failed behind a cancellation is a warning"
        )
        fields = vars(record)
        assert fields["cuprum_error_type"] == "RuntimeError", (
            "only the failure's class may be recorded"
        )
        assert "cleanup failed" not in record.getMessage(), (
            "the cleanup's message must not reach the log"
        )

    asyncio.run(run_case())


def test_a_successful_cleanup_is_silent() -> None:
    """Cleanup that produced a value logs nothing."""

    async def cleanup() -> str:
        """Yield once, then return a value as a successful cleanup does."""
        await asyncio.sleep(0)
        return "cleaned"

    with capturing_logger("cuprum.lifecycle") as capture:
        assert asyncio.run(_shielded_cleanup(cleanup())) == "cleaned", (
            "the cleanup's value must reach its caller"
        )
    assert capture.records == [], (
        f"a successful cleanup must not log, got {capture.records!r}"
    )
