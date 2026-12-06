"""Stateful checks for the lossless live byte queue.

The deterministic cases in ``test_byte_queue`` pin individual transitions; this
machine explores their interleavings. Every rule drives one queue operation to
completion on one loop, so the invariants can compare the queue's observable
state with the model after every generated step.

The machine covers the four promises the deterministic cases state one at a
time: the bound is never exceeded, the first published terminal state is final,
a failure is recorded only by ``fail`` and is never replaced, and a ``FAILED``
queue yields nothing to its consumer.
"""

from __future__ import annotations

import asyncio
import collections
import typing as typ

from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import (
    RuleBasedStateMachine,
    initialize,
    invariant,
    precondition,
    rule,
)

from cuprum._byte_stream.byte_queue import _ByteQueue
from cuprum.byte_streams import StreamClosure

if typ.TYPE_CHECKING:
    import collections.abc as cabc

#: The failure messages a generated ``fail`` step chooses between. Each step
#: constructs a fresh exception, so identity, not equality, is what the
#: invariant checks.
_FAILURE_MESSAGES = (
    "drain failed",
    "finalize failed",
    "supervisor failed",
)
#: The largest bound, and the largest chunk, an example may draw.
_MAX_CAPACITY = 8


class _ByteQueueMachine(RuleBasedStateMachine):
    """Drive one queue through live, settling, and terminal transitions."""

    def __init__(self) -> None:
        """Start with a loop and a queue the first initialize rule replaces."""
        super().__init__()
        self._loop = asyncio.new_event_loop()
        self._capacity = 4
        self._queue = _ByteQueue(self._capacity)
        self._model: collections.deque[bytes] = collections.deque()
        self._first_ending: StreamClosure | None = None
        self._first_failure: BaseException | None = None

    @initialize(capacity=st.integers(min_value=1, max_value=_MAX_CAPACITY))
    def _choose_capacity(self, *, capacity: int) -> None:
        """Choose the queue bound this example runs with."""
        self._capacity = capacity
        self._queue = _ByteQueue(capacity)

    def _drive[T](self, operation: cabc.Awaitable[T]) -> T:
        """Run one queue operation to completion on this machine's loop."""
        return self._loop.run_until_complete(operation)

    def _free(self) -> int:
        """Return the capacity a fitting chunk may use."""
        return self._capacity - self._queue.buffered_bytes

    def _observe_ending(self) -> None:
        """Record the first terminal state the queue published."""
        if self._first_ending is None:
            self._first_ending = self._queue.ending

    @precondition(lambda self: self._queue.ending is None and self._free() > 0)
    @rule(data=st.binary(min_size=1, max_size=_MAX_CAPACITY))
    def put(self, data: bytes) -> None:
        """Publish a chunk the live queue can hold without waiting.

        A drawn chunk may be larger than the free space. The rule then leaves
        the queue untouched rather than parking a producer: a blocked ``put``
        would have to be resumed by a later rule, and the deterministic cases
        already cover the waiting path directly.
        """
        if len(data) > self._free():
            return
        self._drive(self._queue.put(data))
        self._model.append(data)
        self._observe_ending()

    @precondition(
        lambda self: self._queue.buffered_bytes > 0 or self._queue.ending is not None
    )
    @rule()
    def get(self) -> None:
        """Read the next chunk and compare it with the model's next bytes."""
        expected = self._model.popleft() if self._model else None
        actual = self._drive(self._queue.get())
        assert actual == expected, (
            f"queue delivered {actual!r} where the model expected {expected!r}"
        )
        self._observe_ending()

    @rule()
    def note_eof(self) -> None:
        """Record the drain's observed end without publishing it."""
        self._queue.note_eof()
        self._observe_ending()

    @rule()
    def complete(self) -> None:
        """Publish the drain's successful end when it noted one."""
        self._queue.complete()
        self._observe_ending()

    @rule()
    def begin_settlement(self) -> None:
        """Release the queue's capacity wait."""
        self._queue.begin_settlement()
        self._observe_ending()

    @rule()
    def finalize_settlement(self) -> None:
        """Publish the terminal state settlement owes the reader."""
        self._queue.finalize_settlement()
        self._observe_ending()

    @rule(cause=st.sampled_from(_FAILURE_MESSAGES))
    def fail(self, cause: str) -> None:
        """Record a drain failure, keeping the first cause recorded."""
        error = RuntimeError(cause)
        if self._first_failure is None:
            self._first_failure = error
        clears_items = self._queue.ending is None
        self._queue.fail(error)
        if clears_items:
            self._model.clear()
        self._observe_ending()

    @rule()
    def close_reader(self) -> None:
        """Close the reader and release its queued bytes in the model too."""
        self._queue.close_reader()
        self._model.clear()
        self._observe_ending()

    @invariant()
    def model_matches_the_queued_bytes(self) -> None:
        """Keep the independent FIFO model in step with the queue's bytes."""
        modelled = sum(len(chunk) for chunk in self._model)
        assert modelled == self._queue.buffered_bytes, (
            f"the model holds {modelled} bytes but the queue holds "
            f"{self._queue.buffered_bytes}"
        )

    @invariant()
    def buffered_bytes_within_bound(self) -> None:
        """Keep the buffered payload within the queue's bound."""
        assert 0 <= self._queue.buffered_bytes <= self._capacity, (
            f"bound exceeded: {self._queue.buffered_bytes} > {self._capacity}"
        )

    @invariant()
    def first_ending_is_final(self) -> None:
        """Keep the first published terminal state final."""
        if self._first_ending is not None:
            assert self._queue.ending is self._first_ending, (
                f"terminal state changed from {self._first_ending!r} to "
                f"{self._queue.ending!r}"
            )

    @invariant()
    def failure_is_the_first_recorded_cause(self) -> None:
        """Keep exactly the first failure ``fail`` recorded."""
        assert self._queue.failure is self._first_failure, (
            "the queue must retain exactly the first failure it was given"
        )

    @invariant()
    def a_failed_queue_yields_nothing(self) -> None:
        """Answer a failed queue's ``get`` with ``None``."""
        if self._queue.ending is StreamClosure.FAILED:
            assert self._drive(self._queue.get()) is None, (
                "a failed queue must not deliver a queued item"
            )

    def teardown(self) -> None:
        """Close the loop the machine drove its queue on."""
        self._loop.close()


TestByteQueueStateMachine = _ByteQueueMachine.TestCase
TestByteQueueStateMachine.settings = settings(
    max_examples=30,
    stateful_step_count=16,
    deadline=None,
)
