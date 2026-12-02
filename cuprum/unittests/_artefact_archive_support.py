"""Shared archive fixtures for benchmark artefact extraction tests."""

from __future__ import annotations

import io
import typing as typ
import zipfile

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
