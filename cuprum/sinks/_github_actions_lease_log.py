"""Structured log records for the GitHub Actions stop-command lease.

One lease is shared by every session writing to the same destination, so a
failure inside it damages sessions that never raised. These records let an
operator correlate a shielded destination with the session that caused it.
They deliberately omit the stop-commands token, the annotation text, and every
frame body: the token is the shield, and annotation titles may carry caller
data. Only the failure category (the exception type) is reported, never the
exception message, which can embed paths or other variable content.

The coordinator captures an immutable event while it holds its locks and
passes it to an observer after releasing them, so a logging handler can never
re-enter the lease while it waits on a non-reentrant lock. The default observer
writes through the ``cuprum.sinks.github_actions`` logger; the library installs
no handler or subscriber.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses as dc
import logging
import typing as typ

from cuprum._fail_open_logging import _emit_record

_LOGGER = logging.getLogger("cuprum.sinks.github_actions")


@dc.dataclass(frozen=True, slots=True)
class _Transition:
    """An immutable lease transition captured while the lease locks were held."""

    operation: str
    holders: int
    pending: int
    destination_type: str


@dc.dataclass(frozen=True, slots=True)
class _Failure:
    """An immutable lease failure captured while the lease locks were held."""

    operation: str
    error: BaseException
    holders: int
    dropped: int
    destination_type: str


def _retired(failure: _Failure) -> _Transition:
    """Build the retire transition for a captured failure."""
    return _Transition(
        operation="retire",
        holders=failure.holders,
        pending=failure.dropped,
        destination_type=failure.destination_type,
    )


class LeaseObserver(typ.Protocol):
    """Receive lease events after the coordinator releases its locks."""

    def record(self, event: _Transition | _Failure) -> None:
        """Record one lease transition or failure."""
        ...


class _LoggingLeaseObserver:
    """Emit lease events through the sink's logger at their natural levels."""

    @staticmethod
    def record(event: _Transition | _Failure) -> None:
        """Record one lease transition at debug, or one failure as a warning."""
        extra: dict[str, object]
        if isinstance(event, _Failure):
            level = logging.WARNING
            message = f"github actions lease {event.operation} failed"
            extra = {
                "event": "cuprum.github_actions_lease_failed",
                "operation": event.operation,
                "error_category": type(event.error).__name__,
                "holders": event.holders,
                "dropped_annotations": event.dropped,
                "destination_type": event.destination_type,
            }
        else:
            level = logging.DEBUG
            message = f"github actions lease {event.operation}"
            extra = {
                "event": "cuprum.github_actions_lease_transition",
                "operation": event.operation,
                "holders": event.holders,
                "pending_annotations": event.pending,
                "destination_type": event.destination_type,
            }
        _emit_record(_LOGGER, level, (message, ()), extra=extra)


class _FailOpenObserver:
    """Guard an injected observer so its failures never change lease state."""

    def __init__(self, observer: LeaseObserver) -> None:
        """Wrap *observer* with the fail-open boundary."""
        self._observer = observer

    def record(self, event: _Transition | _Failure) -> None:
        """Forward an event without letting the observer raise."""
        with contextlib.suppress(Exception, asyncio.CancelledError):
            self._observer.record(event)


_LOGGING_OBSERVER: LeaseObserver = _LoggingLeaseObserver()
