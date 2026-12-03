"""Shared archive fixtures for benchmark artefact extraction tests."""

from __future__ import annotations

import io
import struct
import typing as typ
import zipfile
import zlib

import pytest

from benchmarks._artefact_archive import ArchiveLimits, extract_artefact_archive

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib as pth


def zip_bytes(
    members: cabc.Mapping[str, bytes],
    *,
    compression: int = zipfile.ZIP_DEFLATED,
) -> bytes:
    """Build a compressed in-memory ZIP archive from member contents."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(
        buffer,
        mode="w",
        compression=compression,
    ) as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def archive_limits(
    *,
    max_member_bytes: int = 1024,
    max_total_bytes: int = 4096,
    max_members: int = 10,
) -> ArchiveLimits:
    """Build extraction limits for a test case."""
    return ArchiveLimits(
        max_member_bytes=max_member_bytes,
        max_total_bytes=max_total_bytes,
        max_members=max_members,
    )


def assert_extraction_rejected(
    tmp_path: pth.Path,
    archive_bytes: bytes,
    *,
    limits: ArchiveLimits,
    match: str,
    error: type[Exception] = ValueError,
) -> None:
    """Assert extraction rejects the archive and publishes nothing."""
    output_dir = tmp_path / "output"
    with pytest.raises(error, match=match):
        extract_artefact_archive(
            archive_bytes=archive_bytes,
            output_dir=output_dir,
            limits=limits,
        )
    assert not output_dir.exists() or not list(output_dir.iterdir()), (
        "no output should be published"
    )


_BOUNDARY_PAYLOAD_BYTES = 65_531
_BOUNDARY_COMPRESSED_BYTES = 65_536


def deflate_member_archive(
    *,
    name: bytes,
    compressed: bytes,
    content_size: int,
    checksum: int,
) -> bytes:
    """Build a single-member DEFLATE ZIP with exactly the supplied bytes."""
    method = zipfile.ZIP_DEFLATED
    local = (
        struct.pack(
            "<IHHHHHIIIHH",
            0x04034B50,
            20,
            0,
            method,
            0,
            0,
            checksum,
            len(compressed),
            content_size,
            len(name),
            0,
        )
        + name
    )
    central = (
        struct.pack(
            "<IHHHHHHIIIHHHHHII",
            0x02014B50,
            20,
            20,
            0,
            method,
            0,
            0,
            checksum,
            len(compressed),
            content_size,
            len(name),
            0,
            0,
            0,
            0,
            0,
            0,
        )
        + name
    )
    eocd = struct.pack(
        "<IHHHHIIH",
        0x06054B50,
        0,
        0,
        1,
        1,
        len(central),
        len(local) + len(compressed),
        0,
    )
    return local + compressed + central + eocd


def deflate_boundary_archive(*, trailing_bytes: bytes = b"") -> bytes:
    """Build a ZIP whose DEFLATE stream ends exactly on a 64 KiB boundary."""
    content = b"a" * _BOUNDARY_PAYLOAD_BYTES
    stored_block = (
        b"\x01" + struct.pack("<HH", len(content), 0xFFFF ^ len(content)) + content
    )
    assert len(stored_block) == _BOUNDARY_COMPRESSED_BYTES, "boundary fixture"
    return deflate_member_archive(
        name=b"boundary.json",
        compressed=stored_block + trailing_bytes,
        content_size=len(content),
        checksum=zlib.crc32(content),
    )


def invalid_deflate_archive() -> bytes:
    """Build a ZIP whose DEFLATE payload is not a valid stream."""
    return deflate_member_archive(
        name=b"invalid.json",
        compressed=b"\xff\xff\xff\xff",
        content_size=4,
        checksum=0,
    )


def high_ratio_output_boundary_archive(*, trailing_bytes: bytes = b"") -> bytes:
    """Build a high-ratio ZIP expanding to 64 KiB plus one output byte."""
    content = b"a" * (64 * 1024 + 1)
    compressor = zlib.compressobj(9, zlib.DEFLATED, -zlib.MAX_WBITS)
    compressed = compressor.compress(content) + compressor.flush()
    return deflate_member_archive(
        name=b"output-boundary.json",
        compressed=compressed + trailing_bytes,
        content_size=len(content),
        checksum=zlib.crc32(content),
    )
