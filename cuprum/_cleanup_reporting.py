"""Diagnostics for a cleanup that failed while its caller was cancelled.

``_shielded_cleanup`` finishes its cleanup and then re-raises the caller's
cancellation, which outranks any failure the cleanup produced. Without an
explicit record that failure would vanish with the task's unread exception, so
this module owns the one log record that keeps it visible. The record names
only the failure's class, so no cleanup message carrying a path or command
payload reaches a log.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging

__all__ = ["_report_discarded_cleanup"]

# Its own logger name mirrors the ``cuprum.reclaim`` and ``cuprum.timeout``
# conventions: a cleanup that failed behind a cancellation is a different
# failure from a reclaim or a deadline, and an operator filters for it by name.
_LOGGER = logging.getLogger("cuprum.lifecycle")


def _report_discarded_cleanup(failure: BaseException) -> None:
    """Record a cleanup failure a cancelled caller cannot be handed.

    The caller's cancellation outranks the cleanup's failure, so the failure
    cannot be raised; without this record it would vanish with the task's
    unread exception. The record is best-effort: a misconfigured handler must
    not replace the cancellation the caller is owed.

    Parameters
    ----------
    failure : BaseException
        The cleanup task's failure. Only its class name is recorded.
    """
    with contextlib.suppress(Exception, asyncio.CancelledError):
        _LOGGER.warning(
            "shielded_cleanup_failed error_type=%s; the caller's cancellation "
            "outranks the cleanup failure, so it is recorded rather than raised",
            type(failure).__name__,
            extra={
                "cuprum_action": "shielded_cleanup_failed",
                "cuprum_error_type": type(failure).__name__,
            },
        )
