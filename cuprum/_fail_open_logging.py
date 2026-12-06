"""Fail-open emission for diagnostics raised beside a primary failure.

A logging handler or filter can raise. Where a diagnostic describes an error
that is already propagating, or accompanies teardown, a logging failure must
not replace that error, change bookkeeping, or abort cleanup. This helper is
the shared boundary for those cases: it builds and emits one record inside a
guard that suppresses ``Exception`` and ``CancelledError``. Other
``BaseException`` subclasses, including ``SystemExit`` and
``KeyboardInterrupt``, still propagate.
"""

from __future__ import annotations

import asyncio
import contextlib
import typing as typ

if typ.TYPE_CHECKING:
    import logging

# A log message and its lazy ``%``-style arguments.
type _Message = tuple[str, tuple[object, ...]]


def _emit_record(
    logger: logging.Logger,
    level: int,
    message: _Message,
    *,
    extra: dict[str, object],
) -> None:
    """Emit one record without letting a handler or format failure escape."""
    text, args = message
    with contextlib.suppress(Exception, asyncio.CancelledError):
        logger.log(level, text, *args, extra=extra)
