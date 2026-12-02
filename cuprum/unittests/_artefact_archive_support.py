"""Shared archive fixtures for benchmark artefact extraction tests."""

from __future__ import annotations

import io
import struct
import typing as typ
import zipfile
import zlib

from benchmarks._artefact_archive import ArchiveLimits

if typ.TYPE_CHECKING:
    import collections.abc as cabc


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


_BOUNDARY_PAYLOAD_BYTES = 65_531
_BOUNDARY_COMPRESSED_BYTES = 65_536


def deflate_boundary_archive(*, trailing_bytes: bytes = b"") -> bytes:
    """Build a ZIP whose DEFLATE stream ends exactly on a 64 KiB boundary."""
    content = b"a" * _BOUNDARY_PAYLOAD_BYTES
    stored_block = (
        b"\x01" + struct.pack("<HH", len(content), 0xFFFF ^ len(content)) + content
    )
    assert len(stored_block) == _BOUNDARY_COMPRESSED_BYTES, "boundary fixture"
    name = b"boundary.json"
    compressed = stored_block + trailing_bytes
    checksum = zlib.crc32(content)
    local = (
        struct.pack(
            "<IHHHHHIIIHH",
            0x04034B50,
            20,
            0,
            8,
            0,
            0,
            checksum,
            len(compressed),
            len(content),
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
            8,
            0,
            0,
            checksum,
            len(compressed),
            len(content),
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
