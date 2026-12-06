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

    def transition(self, event: _Transition) -> None:
        """Record one lease state transition."""

    def failed(self, event: _Failure) -> None:
        """Record one lease failure."""


class _LoggingLeaseObserver:
    """Emit lease events through the sink's logger at their natural levels."""

    @staticmethod
    def transition(event: _Transition) -> None:
        """Record one lease transition at debug level."""
        _emit_record(
            _LOGGER,
            logging.DEBUG,
            ("github actions lease %s", (event.operation,)),
            extra={
                "event": "cuprum.github_actions_lease_transition",
                "operation": event.operation,
                "holders": event.holders,
                "pending_annotations": event.pending,
                "destination_type": event.destination_type,
            },
        )

    @staticmethod
    def failed(event: _Failure) -> None:
        """Record one lease failure as a warning."""
        _emit_record(
            _LOGGER,
            logging.WARNING,
            ("github actions lease %s failed", (event.operation,)),
            extra={
                "event": "cuprum.github_actions_lease_failed",
                "operation": event.operation,
                "error_category": type(event.error).__name__,
                "holders": event.holders,
                "dropped_annotations": event.dropped,
                "destination_type": event.destination_type,
            },
        )


_LOGGING_OBSERVER: LeaseObserver = _LoggingLeaseObserver()
