"""CPython incremental-decoder oracle for the UTF-8 replacement boundary.

The native extension is judged against whole-payload ``errors="replace"``
decoding. This module pins the premise that CPython's incremental decoder
produces the same text for every one-split partition of the named replacement
categories: valid scalars, lone continuations, overlongs, surrogates,
above-maximum scalars, truncated leads, and BOMs. :func:`incremental_decode_chunks`
extends the same oracle to generated multi-chunk partitions.

``tests/helpers/consume_boundary_oracle.py`` calls :func:`expected_text`, so a
named payload is judged against the partition-checked oracle rather than a
second copy of itself. Keeping this oracle separate holds the comparison module
under the repository's 400-line ceiling and lets tests import the named cases
without reaching through the boundary-comparison machinery.
"""

from __future__ import annotations

import codecs
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc

#: Named byte sequences whose every one-split partition is checked against
#: CPython's incremental decoder.
_INCREMENTAL_NAMED_CASES: tuple[tuple[str, bytes], ...] = (
    ("valid_two_byte", b"na\xc3\xafve"),
    ("valid_three_byte", b"snow \xe2\x98\x83"),
    ("valid_four_byte", b"grin \xf0\x9f\x98\x80"),
    ("lone_continuation_run", b"\x80\x80\x80"),
    ("c2_7f", b"\xc2\x7f"),
    ("overlong_two_byte", b"\xc0\x80"),
    ("overlong_three_byte", b"\xe0\x80\x80"),
    ("overlong_four_byte", b"\xf0\x80\x80\x80"),
    ("surrogate_ed_a0_80", b"\xed\xa0\x80"),
    ("surrogate_ed_bf_bf", b"\xed\xbf\xbf"),
    ("above_max_scalar", b"\xf4\x90\x80\x80"),
    ("truncated_two_byte_eof", b"ok\xc2"),
    ("truncated_three_byte_lead_eof", b"ok\xe2"),
    ("truncated_three_byte_eof", b"ok\xe2\x82"),
    ("truncated_four_byte_eof", b"ok\xf0\x9f\x98"),
    ("leading_bom", b"\xef\xbb\xbfhello"),
    ("midstream_bom", b"abc\xef\xbb\xbfdef"),
    ("split_bom", b"\xef\xbb\xbf"),
)

_NAMED_INCREMENTAL_PAYLOADS = frozenset(
    payload for _label, payload in _INCREMENTAL_NAMED_CASES
)


class IncrementalOracleError(RuntimeError):
    """Report a divergence between CPython's two UTF-8 decoding shapes."""

    def __init__(self, label: str, split: int, whole: str, chunked: str) -> None:
        """Keep the case label, split, and both decoded texts."""
        self.label = label
        self.split = split
        self.whole = whole
        self.chunked = chunked
        super().__init__(self._message())

    def _message(self) -> str:
        """Render the first code-point difference, including a length boundary."""
        index = next(
            (
                position
                for position, (whole_char, chunked_char) in enumerate(
                    zip(self.whole, self.chunked, strict=False)
                )
                if whole_char != chunked_char
            ),
            min(len(self.whole), len(self.chunked)),
        )
        whole_char = self.whole[index] if index < len(self.whole) else "<EOF>"
        chunked_char = self.chunked[index] if index < len(self.chunked) else "<EOF>"
        return (
            f"{self.label}: CPython incremental decode diverged from "
            f"whole-payload decode at split {self.split}, "
            f"first_mismatch_char={index} "
            f"expected={whole_char} actual={chunked_char}"
        )


def incremental_decode(payload: bytes, split: int) -> str:
    """Decode a payload through CPython's incremental decoder at one split."""
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    return (
        decoder.decode(payload[:split], final=False)
        + decoder.decode(payload[split:], final=False)
        + decoder.decode(b"", final=True)
    )


def incremental_decode_chunks(
    payload: bytes,
    boundaries: cabc.Iterable[int],
) -> str:
    """Decode ``payload`` through CPython's incremental decoder in chunks.

    Boundaries are clamped to the payload and sorted, so generated or
    out-of-order partitions exercise the same decoder state machine without
    duplicating bytes.

    Returns
    -------
    str
        The decoded text after the final flush.
    """
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    pieces: list[str] = []
    start = 0
    for boundary in sorted(
        min(max(boundary, 0), len(payload)) for boundary in boundaries
    ):
        pieces.append(decoder.decode(payload[start:boundary], final=False))
        start = boundary
    pieces.extend((
        decoder.decode(payload[start:], final=False),
        decoder.decode(b"", final=True),
    ))
    return "".join(pieces)


def incremental_expected(
    payload: bytes,
    label: str = "incremental named case",
) -> str:
    """Check every one-split partition and return the whole-payload oracle text."""
    whole = payload.decode("utf-8", errors="replace")
    for split in range(len(payload) + 1):
        chunked = incremental_decode(payload, split)
        if chunked != whole:
            raise IncrementalOracleError(label, split, whole, chunked)
    return whole


def named_case_label(payload: bytes) -> str:
    """Return the registered label for ``payload``, or a generic one."""
    return next(
        (
            label
            for label, candidate in _INCREMENTAL_NAMED_CASES
            if candidate == payload
        ),
        "incremental named case",
    )


def expected_text(payload: bytes) -> str:
    """Return the expected text, cross-checking named incremental cases."""
    if payload in _NAMED_INCREMENTAL_PAYLOADS:
        return incremental_expected(payload, named_case_label(payload))
    return payload.decode("utf-8", errors="replace")
