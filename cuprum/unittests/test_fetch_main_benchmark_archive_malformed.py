"""Regression tests for malformed benchmark artefact archives.

These cases pin the bounded reader's rejection of understated, truncated,
corrupted, encrypted, and boundary-crossing members, and the translation of
zlib failures into the documented ZIP error type.
"""

from __future__ import annotations

import dataclasses as dc
import typing as typ
import zipfile
import zlib

import pytest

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
    import collections.abc as cabc
    import pathlib as pth


def _patch_declared_size(
    archive_bytes: bytes,
    *,
    filename: bytes,
    declared_size: int,
    declared_crc: int,
) -> bytes:
    """Rewrite one member's declared size and CRC in both ZIP headers."""
    patched = bytearray(archive_bytes)
    central = patched.find(b"PK\x01\x02")
    assert central >= 0, "fixture should contain a central directory record"
    name_start = central + 46
    assert bytes(patched[name_start : name_start + len(filename)]) == filename, (
        "central record should name the member"
    )
    patched[central + 16 : central + 20] = declared_crc.to_bytes(4, "little")
    patched[central + 24 : central + 28] = declared_size.to_bytes(4, "little")
    local = int.from_bytes(patched[central + 42 : central + 46], "little")
    assert bytes(patched[local : local + 4]) == b"PK\x03\x04", (
        "local header should carry the signature"
    )
    patched[local + 14 : local + 18] = declared_crc.to_bytes(4, "little")
    patched[local + 22 : local + 26] = declared_size.to_bytes(4, "little")
    return bytes(patched)


def test_extract_rejects_an_understated_real_member(
    tmp_path: pth.Path,
) -> None:
    """A member that expands past its declaration is rejected."""
    content = b"a" * (64 * 1024)
    archive_bytes = _zip_bytes({"understated.json": content})
    assert len(archive_bytes) < 4096, "fixture should be a small archive"
    declared_size = 1024
    archive_bytes = _patch_declared_size(
        archive_bytes,
        filename=b"understated.json",
        declared_size=declared_size,
        declared_crc=zlib.crc32(content[:declared_size]),
    )

    assert_extraction_rejected(
        tmp_path,
        archive_bytes,
        limits=_limits(max_member_bytes=4096, max_total_bytes=8192),
        match="expands beyond",
        error=zipfile.BadZipFile,
    )


def _central_record(archive_bytes: bytearray) -> int:
    """Return the first central-directory record's offset."""
    central = archive_bytes.find(b"PK\x01\x02")
    assert central >= 0, "fixture should contain a central directory record"
    return central


def _truncate_deflate(archive_bytes: bytearray) -> None:
    """Shorten the declared compressed size to truncate the stream."""
    central = _central_record(archive_bytes)
    archive_bytes[central + 20 : central + 24] = (4).to_bytes(4, "little")


def _corrupt_crc(archive_bytes: bytearray) -> None:
    """Replace the member CRC with a mismatching value."""
    central = _central_record(archive_bytes)
    archive_bytes[central + 16 : central + 20] = (0).to_bytes(4, "little")
    local = int.from_bytes(archive_bytes[central + 42 : central + 46], "little")
    archive_bytes[local + 14 : local + 18] = (0).to_bytes(4, "little")


def _mismatch_stored_sizes(archive_bytes: bytearray) -> None:
    """Declare a STORED member smaller than its data."""
    central = _central_record(archive_bytes)
    archive_bytes[central + 24 : central + 28] = (1024).to_bytes(4, "little")


def _mark_encrypted(archive_bytes: bytearray) -> None:
    """Set the encryption flag in both headers."""
    central = _central_record(archive_bytes)
    archive_bytes[central + 8 : central + 10] = (1).to_bytes(2, "little")
    local = int.from_bytes(archive_bytes[central + 42 : central + 46], "little")
    archive_bytes[local + 6 : local + 8] = (1).to_bytes(2, "little")


def _corrupt_stored_payload(archive_bytes: bytearray) -> None:
    """Flip a STORED payload byte without changing the declared sizes."""
    central = _central_record(archive_bytes)
    local = int.from_bytes(archive_bytes[central + 42 : central + 46], "little")
    name_length = int.from_bytes(archive_bytes[local + 26 : local + 28], "little")
    extra_length = int.from_bytes(archive_bytes[local + 28 : local + 30], "little")
    data_start = local + 30 + name_length + extra_length
    archive_bytes[data_start] ^= 0xFF


def _mismatch_local_name(archive_bytes: bytearray) -> None:
    """Change the local filename without touching the central directory."""
    central = _central_record(archive_bytes)
    local = int.from_bytes(archive_bytes[central + 42 : central + 46], "little")
    archive_bytes[local + 30] = ord("b")


def _clear_local_utf8_flag(archive_bytes: bytearray) -> None:
    """Clear the UTF-8 filename flag in the local header only."""
    central = _central_record(archive_bytes)
    local = int.from_bytes(archive_bytes[central + 42 : central + 46], "little")
    archive_bytes[local + 6 : local + 8] = (0).to_bytes(2, "little")


def _set_compressed_patch_flag(archive_bytes: bytearray) -> None:
    """Set the compressed-patched-data flag in both headers."""
    central = _central_record(archive_bytes)
    local = int.from_bytes(archive_bytes[central + 42 : central + 46], "little")
    for offset in (central + 8, local + 6):
        flags = int.from_bytes(archive_bytes[offset : offset + 2], "little")
        archive_bytes[offset : offset + 2] = (flags | 0x20).to_bytes(2, "little")


def _mismatch_local_method(archive_bytes: bytearray) -> None:
    """Declare a different compression method in the local header."""
    central = _central_record(archive_bytes)
    local = int.from_bytes(archive_bytes[central + 42 : central + 46], "little")
    archive_bytes[local + 8 : local + 10] = (0).to_bytes(2, "little")


def _set_local_patch_flag(archive_bytes: bytearray) -> None:
    """Set the compressed-patched-data flag in the local header only."""
    central = _central_record(archive_bytes)
    local = int.from_bytes(archive_bytes[central + 42 : central + 46], "little")
    flags = int.from_bytes(archive_bytes[local + 6 : local + 8], "little")
    archive_bytes[local + 6 : local + 8] = (flags | 0x20).to_bytes(2, "little")


def _corrupt_central_name_encoding(archive_bytes: bytearray) -> None:
    """Mark the central name as UTF-8 and make it undecodable."""
    central = _central_record(archive_bytes)
    flags = int.from_bytes(archive_bytes[central + 8 : central + 10], "little")
    archive_bytes[central + 8 : central + 10] = (flags | 0x800).to_bytes(2, "little")
    archive_bytes[central + 46] = 0xFF


@dc.dataclass(frozen=True, slots=True)
class _MalformedMember:
    """Describe one malformed-member fixture and its expected rejection."""

    compression: int
    mutate: cabc.Callable[[bytearray], None]
    match: str
    error: type[Exception]
    name: str = "member.json"


@pytest.mark.parametrize(
    "case",
    [
        pytest.param(
            _MalformedMember(
                compression=zipfile.ZIP_DEFLATED,
                mutate=_truncate_deflate,
                match="truncated",
                error=zipfile.BadZipFile,
            ),
            id="truncated-deflate",
        ),
        pytest.param(
            _MalformedMember(
                compression=zipfile.ZIP_DEFLATED,
                mutate=_corrupt_crc,
                match="bad CRC",
                error=zipfile.BadZipFile,
            ),
            id="bad-crc",
        ),
        pytest.param(
            _MalformedMember(
                compression=zipfile.ZIP_STORED,
                mutate=_mismatch_stored_sizes,
                match="inconsistent STORED",
                error=zipfile.BadZipFile,
            ),
            id="stored-size-mismatch",
        ),
        pytest.param(
            _MalformedMember(
                compression=zipfile.ZIP_STORED,
                mutate=_corrupt_stored_payload,
                match="bad CRC",
                error=zipfile.BadZipFile,
            ),
            id="stored-corrupt-payload",
        ),
        pytest.param(
            _MalformedMember(
                compression=zipfile.ZIP_DEFLATED,
                mutate=_mismatch_local_name,
                match="mismatched local name",
                error=zipfile.BadZipFile,
            ),
            id="local-name-mismatch",
        ),
        pytest.param(
            _MalformedMember(
                compression=zipfile.ZIP_DEFLATED,
                mutate=_clear_local_utf8_flag,
                match="mismatched local name",
                error=zipfile.BadZipFile,
                name="café.json",
            ),
            id="local-name-encoding-mismatch",
        ),
        pytest.param(
            _MalformedMember(
                compression=zipfile.ZIP_DEFLATED,
                mutate=_mismatch_local_method,
                match="mismatched compression methods",
                error=zipfile.BadZipFile,
            ),
            id="local-method-mismatch",
        ),
        pytest.param(
            _MalformedMember(
                compression=zipfile.ZIP_DEFLATED,
                mutate=_set_compressed_patch_flag,
                match="encrypted or uses",
                error=ValueError,
            ),
            id="compressed-patch-flag",
        ),
        pytest.param(
            _MalformedMember(
                compression=zipfile.ZIP_DEFLATED,
                mutate=_set_local_patch_flag,
                match="local header",
                error=ValueError,
            ),
            id="local-patch-flag",
        ),
        pytest.param(
            _MalformedMember(
                compression=zipfile.ZIP_DEFLATED,
                mutate=_corrupt_central_name_encoding,
                match="undecodable name",
                error=zipfile.BadZipFile,
            ),
            id="undecodable-central-name",
        ),
        pytest.param(
            _MalformedMember(
                compression=zipfile.ZIP_DEFLATED,
                mutate=_mark_encrypted,
                match="encrypted",
                error=ValueError,
            ),
            id="encrypted",
        ),
    ],
)
def test_extract_rejects_malformed_members(
    tmp_path: pth.Path,
    case: _MalformedMember,
) -> None:
    """A structurally invalid member is rejected before publication."""
    archive_bytes = bytearray(
        _zip_bytes({case.name: b"a" * 4096}, compression=case.compression)
    )
    case.mutate(archive_bytes)

    assert_extraction_rejected(
        tmp_path,
        bytes(archive_bytes),
        limits=_limits(max_member_bytes=8192, max_total_bytes=8192),
        match=case.match,
        error=case.error,
    )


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


def test_extract_validates_directory_entries_before_publishing(
    tmp_path: pth.Path,
) -> None:
    """An invalid directory entry rejects the archive before any publication."""
    archive_bytes = bytearray(_zip_bytes({"dir/": b"", "file.json": b"{}"}))
    central = _central_record(archive_bytes)
    local = int.from_bytes(archive_bytes[central + 42 : central + 46], "little")
    archive_bytes[local : local + 4] = b"BAD!"

    assert_extraction_rejected(
        tmp_path,
        bytes(archive_bytes),
        limits=_limits(),
        match="malformed local header",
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


def test_extract_rejects_member_data_extending_into_the_directory(
    tmp_path: pth.Path,
) -> None:
    """A member range that crosses into the central directory is rejected."""
    archive_bytes = bytearray(_zip_bytes({"a.json": b"{}"}))
    central = _central_record(archive_bytes)
    archive_bytes[central + 20 : central + 24] = central.to_bytes(4, "little")

    assert_extraction_rejected(
        tmp_path,
        bytes(archive_bytes),
        limits=_limits(),
        match="member region",
        error=zipfile.BadZipFile,
    )


def test_extract_rejects_member_data_overlapping_the_next_member(
    tmp_path: pth.Path,
) -> None:
    """A member range that crosses the next local header is rejected."""
    archive_bytes = bytearray(_zip_bytes({"a.json": b"aaaa", "b.json": b"bbbb"}))
    first_central = _central_record(archive_bytes)
    first_local = int.from_bytes(
        archive_bytes[first_central + 42 : first_central + 46],
        "little",
    )
    second_local = archive_bytes.find(b"PK\x03\x04", first_local + 4)
    assert second_local > first_local, "fixture should hold two local headers"
    name_length = int.from_bytes(
        archive_bytes[first_local + 26 : first_local + 28],
        "little",
    )
    extra_length = int.from_bytes(
        archive_bytes[first_local + 28 : first_local + 30],
        "little",
    )
    data_start = first_local + 30 + name_length + extra_length
    overlap = second_local - data_start + 1
    archive_bytes[first_central + 20 : first_central + 24] = overlap.to_bytes(
        4,
        "little",
    )

    assert_extraction_rejected(
        tmp_path,
        bytes(archive_bytes),
        limits=_limits(),
        match="member region",
        error=zipfile.BadZipFile,
    )
