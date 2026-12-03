"""Regression tests for bounded DEFLATE stream reading.

These cases pin the chunk-level output cap, the accept/reject boundary for
trailing compressed data, and the translation of zlib failures.
"""

from __future__ import annotations

import typing as typ
import zipfile
import zlib

from benchmarks._artefact_archive import extract_artefact_archive
from cuprum.unittests._artefact_archive_support import (
    archive_limits as _limits,
)
from cuprum.unittests._artefact_archive_support import (
    assert_extraction_rejected,
    deflate_boundary_archive,
    high_ratio_output_boundary_archive,
    invalid_deflate_archive,
)
from cuprum.unittests._artefact_archive_support import zip_bytes as _zip_bytes

if typ.TYPE_CHECKING:
    import pathlib as pth

    import pytest


def test_extract_accepts_a_stream_ending_at_the_chunk_boundary(
    tmp_path: pth.Path,
) -> None:
    """A DEFLATE stream ending exactly on the chunk boundary is accepted."""
    extracted = extract_artefact_archive(
        archive_bytes=deflate_boundary_archive(),
        output_dir=tmp_path / "output",
        limits=_limits(max_member_bytes=70_000, max_total_bytes=70_000),
    )

    assert [path.stat().st_size for path in extracted] == [65_531], (
        "the boundary-sized member should publish its declared bytes"
    )


def test_extract_rejects_trailing_bytes_after_the_chunk_boundary(
    tmp_path: pth.Path,
) -> None:
    """Unread compressed bytes after a boundary-ending stream are rejected."""
    assert_extraction_rejected(
        tmp_path,
        deflate_boundary_archive(trailing_bytes=b"\x00"),
        limits=_limits(max_member_bytes=70_000, max_total_bytes=70_000),
        match="trailing",
        error=zipfile.BadZipFile,
    )


def test_extract_accepts_output_one_byte_over_the_chunk_boundary(
    tmp_path: pth.Path,
) -> None:
    """A member of 64 KiB plus one output byte is not truncated."""
    extracted = extract_artefact_archive(
        archive_bytes=high_ratio_output_boundary_archive(),
        output_dir=tmp_path / "output",
        limits=_limits(
            max_member_bytes=128 * 1024,
            max_total_bytes=128 * 1024,
        ),
    )

    assert [path.stat().st_size for path in extracted] == [64 * 1024 + 1], (
        "the member should publish all 64 KiB plus one output byte"
    )


def test_extract_rejects_trailing_bytes_after_a_high_ratio_stream(
    tmp_path: pth.Path,
) -> None:
    """Trailing compressed bytes after a high-ratio stream are rejected."""
    assert_extraction_rejected(
        tmp_path,
        high_ratio_output_boundary_archive(trailing_bytes=b"\x00"),
        limits=_limits(
            max_member_bytes=128 * 1024,
            max_total_bytes=128 * 1024,
        ),
        match="trailing",
        error=zipfile.BadZipFile,
    )


def test_extract_rejects_invalid_deflate_data(tmp_path: pth.Path) -> None:
    """A zlib decoding failure is translated to BadZipFile."""
    assert_extraction_rejected(
        tmp_path,
        invalid_deflate_archive(),
        limits=_limits(),
        match="invalid DEFLATE data",
        error=zipfile.BadZipFile,
    )


def test_extract_caps_each_deflate_output_chunk(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pth.Path,
) -> None:
    """Each decompression call requests at most one stream chunk."""
    content = b"a" * (1024 * 1024)
    archive_bytes = _zip_bytes({"large.json": content})
    limits: list[int] = []
    real_decompressobj = zlib.decompressobj

    class _RecordingDecompressor:
        """Forward to zlib while recording each requested output cap."""

        def __init__(self) -> None:
            self._inner = real_decompressobj(-zlib.MAX_WBITS)

        def __getattr__(self, name: str) -> object:
            """Forward attribute reads to the real decompressor."""
            return getattr(self._inner, name)

        def decompress(self, data: bytes, max_length: int = 0) -> bytes:
            """Record the cap and decompress the supplied chunk."""
            limits.append(max_length)
            return self._inner.decompress(data, max_length)

    monkeypatch.setattr(
        "benchmarks._archive_stream._new_decompressor",
        lambda *_args: _RecordingDecompressor(),
    )

    extracted = extract_artefact_archive(
        archive_bytes=archive_bytes,
        output_dir=tmp_path / "output",
        limits=_limits(
            max_member_bytes=2 * 1024 * 1024,
            max_total_bytes=2 * 1024 * 1024,
        ),
    )

    assert [path.stat().st_size for path in extracted] == [len(content)], (
        "the high-ratio member should publish its declared bytes"
    )
    assert limits, "the decompressor should have been called"
    assert all(0 < limit <= 64 * 1024 for limit in limits), (
        "each decompression call must request between 1 byte and one 64 KiB chunk"
    )
