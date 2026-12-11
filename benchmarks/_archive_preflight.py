"""Bounded central-directory preflight for artefact ZIP archives.

``ZipFile`` allocates one ``ZipInfo`` per central-directory record, so a small
archive can declare an unbounded member list. This module parses the end and
central-directory records itself, walking the directory byte by byte with the
declared count and size, and rejecting the archive before ``ZipFile`` runs.

The validated :class:`ArchiveLayout` is the single source of truth for both
parser construction and the bound of every member region. Archive-level ZIP64
layouts are rejected; a member may still encode its local sizes with the ZIP64
sentinel and a local extra field.
"""

from __future__ import annotations

import dataclasses as dc
import zipfile

from benchmarks._archive_zip64 import ZIP64_SENTINEL_32

_EOCD_SIGNATURE = b"PK\x05\x06"
_CENTRAL_DIRECTORY_SIGNATURE = b"PK\x01\x02"
_ZIP64_END_SIGNATURE = b"PK\x06\x06"
ZIP64_LOCATOR_SIGNATURE = b"PK\x06\x07"
ZIP64_LOCATOR_BYTES = 20
_ZIP64_END_RECORD_BYTES = 56
_EOCD_MIN_BYTES = 22
_EOCD_MAX_COMMENT_BYTES = 0xFFFF
_CENTRAL_DIRECTORY_RECORD_BYTES = 46


@dc.dataclass(frozen=True, slots=True)
class ArchiveLayout:
    """Bounds of the archive's validated central directory.

    Attributes
    ----------
    directory_start : int
        Offset where the central directory begins.
    directory_size : int
        Length of the central directory in bytes.
    parser_comment_offset : int or None, optional
        Offset of a locator-shaped signature inside the final file comment, or
        ``None`` when the parser needs no sanitization.
    """

    directory_start: int
    directory_size: int
    parser_comment_offset: int | None = None


def _find_eocd_signature(archive_bytes: bytes) -> int:
    """Return the final end-of-central-directory signature offset."""
    search_start = max(
        0,
        len(archive_bytes) - (_EOCD_MIN_BYTES + _EOCD_MAX_COMMENT_BYTES),
    )
    offset = archive_bytes.rfind(_EOCD_SIGNATURE, search_start)
    if offset < 0:
        msg = "archive has no end-of-central-directory record"
        raise zipfile.BadZipFile(msg)
    return offset


def _require_eocd_complete(archive_bytes: bytes, offset: int) -> None:
    """Reject a truncated or ambiguous end record."""
    if offset + _EOCD_MIN_BYTES > len(archive_bytes):
        msg = "archive end-of-central-directory record is truncated"
        raise zipfile.BadZipFile(msg)
    comment_length = int.from_bytes(
        archive_bytes[offset + 20 : offset + 22],
        "little",
    )
    if offset + _EOCD_MIN_BYTES + comment_length != len(archive_bytes):
        # ZipFile follows the final signature, so falling back to an earlier
        # record would count a directory the reader never uses.
        msg = "archive end-of-central-directory records are ambiguous"
        raise zipfile.BadZipFile(msg)


def _locate_eocd(archive_bytes: bytes) -> int:
    """Return the offset of the archive's end-of-central-directory record."""
    offset = _find_eocd_signature(archive_bytes)
    _require_eocd_complete(archive_bytes, offset)
    return offset


def _next_record_end(
    archive_bytes: bytes,
    cursor: int,
    end: int,
) -> int | None:
    """Return the next record end when it fits, or ``None``."""
    if archive_bytes[cursor : cursor + 4] != _CENTRAL_DIRECTORY_SIGNATURE:
        return None
    if cursor + _CENTRAL_DIRECTORY_RECORD_BYTES > end:
        return None
    _, comment_end = _record_comment_range(archive_bytes, cursor)
    if comment_end > end:
        return None
    return comment_end


def _directory_region_is_valid(
    archive_bytes: bytes,
    start: int,
    size: int,
) -> bool:
    """Return whether the declared directory holds complete records."""
    if start < 0 or size < 0:
        return False
    end = start + size
    if end > len(archive_bytes):
        return False
    cursor = start
    while cursor < end:
        next_end = _next_record_end(archive_bytes, cursor, end)
        if next_end is None:
            return False
        cursor = next_end
    return cursor == end


def _zip64_record_bounds(
    archive_bytes: bytes,
    offset: int,
    *,
    locator_offset: int,
) -> tuple[int, int] | None:
    """Return a ZIP64 record's directory size and offset when it fits."""
    if offset < 0 or offset + _ZIP64_END_RECORD_BYTES > locator_offset:
        return None
    fixed = archive_bytes[offset : offset + _ZIP64_END_RECORD_BYTES]
    if fixed[:4] != _ZIP64_END_SIGNATURE:
        return None
    record_size = int.from_bytes(fixed[4:12], "little")
    if offset + 12 + record_size != locator_offset:
        return None
    directory_size = int.from_bytes(fixed[40:48], "little")
    directory_offset = int.from_bytes(fixed[48:56], "little")
    return directory_size, directory_offset


@dc.dataclass(frozen=True, slots=True)
class _ClassicDirectory:
    """Declared central-directory end and size from the classic EOCD."""

    end: int
    size: int


def _zip64_record_matches(
    archive_bytes: bytes,
    offset: int,
    *,
    locator_offset: int,
    classic: _ClassicDirectory,
) -> bool:
    """Return whether *offset* holds a genuine ZIP64 end record."""
    bounds = _zip64_record_bounds(
        archive_bytes,
        offset,
        locator_offset=locator_offset,
    )
    if bounds is None:
        return False
    directory_size, directory_offset = bounds
    if directory_offset + directory_size != classic.end:
        return False
    if directory_offset != classic.end - classic.size:
        return False
    # Prepended data shifts the record and its directory by a non-negative
    # prefix. A negative shift means the record sits inside the classic
    # directory, which is only possible for comment content.
    shift = offset - classic.end
    if shift < 0:
        return False
    return _directory_region_is_valid(
        archive_bytes,
        directory_offset + shift,
        directory_size,
    )


def _has_zip64_locator(archive_bytes: bytes, eocd_offset: int) -> bool:
    """Return whether a genuine ZIP64 locator precedes the end record."""
    locator_offset = eocd_offset - ZIP64_LOCATOR_BYTES
    if locator_offset < 0:
        return False
    if archive_bytes[locator_offset : locator_offset + 4] != ZIP64_LOCATOR_SIGNATURE:
        return False
    record_offset = int.from_bytes(
        archive_bytes[locator_offset + 8 : locator_offset + 16],
        "little",
    )
    directory_size = int.from_bytes(
        archive_bytes[eocd_offset + 12 : eocd_offset + 16],
        "little",
    )
    directory_offset = int.from_bytes(
        archive_bytes[eocd_offset + 16 : eocd_offset + 20],
        "little",
    )
    classic = _ClassicDirectory(
        end=directory_offset + directory_size,
        size=directory_size,
    )
    # A genuine record's declared directory ends where the classic directory
    # ends. A forged record inside a file comment cannot satisfy this without
    # moving out of the comment.
    if record_offset != classic.end:
        return False
    if _zip64_record_matches(
        archive_bytes,
        record_offset,
        locator_offset=locator_offset,
        classic=classic,
    ):
        return True
    # Prepended data shifts the record's position while its internal
    # directory coordinates still use the declared offset.
    return _zip64_record_matches(
        archive_bytes,
        locator_offset - _ZIP64_END_RECORD_BYTES,
        locator_offset=locator_offset,
        classic=classic,
    )


def _require_supported_directory_layout(
    archive_bytes: bytes,
    eocd_offset: int,
    *,
    directory_size: int,
    directory_offset: int,
) -> None:
    """Reject an archive-level ZIP64 directory layout."""
    if ZIP64_SENTINEL_32 in {directory_size, directory_offset} or _has_zip64_locator(
        archive_bytes, eocd_offset
    ):
        msg = "ZIP64 archives are not supported"
        raise ValueError(msg)


def _directory_bounds(archive_bytes: bytes, eocd_offset: int) -> tuple[int, int]:
    """Return the central directory's size and effective start offset."""
    directory_size = int.from_bytes(
        archive_bytes[eocd_offset + 12 : eocd_offset + 16],
        "little",
    )
    directory_offset = int.from_bytes(
        archive_bytes[eocd_offset + 16 : eocd_offset + 20],
        "little",
    )
    _require_supported_directory_layout(
        archive_bytes,
        eocd_offset,
        directory_size=directory_size,
        directory_offset=directory_offset,
    )
    # ZipFile tolerates data prepended before an otherwise valid archive by
    # shifting the recorded directory offset; mirror that layout adjustment.
    concat = eocd_offset - directory_size - directory_offset
    if concat < 0:
        msg = "archive central directory extends past its end record"
        raise zipfile.BadZipFile(msg)
    return directory_size, directory_offset + concat


def _require_directory_record(archive_bytes: bytes, cursor: int, end: int) -> None:
    """Reject a truncated or malformed central-directory record."""
    if archive_bytes[cursor : cursor + 4] != _CENTRAL_DIRECTORY_SIGNATURE:
        msg = "archive central directory is malformed"
        raise zipfile.BadZipFile(msg)
    if cursor + _CENTRAL_DIRECTORY_RECORD_BYTES > end:
        msg = "archive central directory is truncated"
        raise zipfile.BadZipFile(msg)


def _require_member_count(count: int, *, max_members: int) -> None:
    """Reject a directory whose member count exceeds the ceiling."""
    if count > max_members:
        msg = f"archive declares {count} members, exceeding the limit of {max_members}"
        raise ValueError(msg)


def _record_comment_range(
    archive_bytes: bytes,
    cursor: int,
) -> tuple[int, int]:
    """Return the comment start and end of the central record at *cursor*."""
    name_length = int.from_bytes(archive_bytes[cursor + 28 : cursor + 30], "little")
    extra_length = int.from_bytes(archive_bytes[cursor + 30 : cursor + 32], "little")
    comment_length = int.from_bytes(archive_bytes[cursor + 32 : cursor + 34], "little")
    start = cursor + _CENTRAL_DIRECTORY_RECORD_BYTES + name_length + extra_length
    return start, start + comment_length


def _require_directory_entry_count(
    archive_bytes: bytes,
    layout: ArchiveLayout,
    *,
    max_members: int,
) -> tuple[int, int]:
    """Reject an oversized directory and return its final comment range."""
    end = layout.directory_start + layout.directory_size
    cursor = layout.directory_start
    comment_start = cursor
    comment_end = cursor
    count = 0
    while cursor < end:
        _require_directory_record(archive_bytes, cursor, end)
        count += 1
        _require_member_count(count, max_members=max_members)
        comment_start, comment_end = _record_comment_range(archive_bytes, cursor)
        cursor = comment_end
    if cursor != end:
        msg = "archive central directory is malformed"
        raise zipfile.BadZipFile(msg)
    return comment_start, comment_end


def _in_comment(
    offset: int,
    *,
    comment_range: tuple[int, int],
    length: int,
) -> bool:
    """Return whether *length* bytes at *offset* lie inside the comment."""
    comment_start, comment_end = comment_range
    return offset >= comment_start and offset + length <= comment_end


def _locator_comment_offset(
    archive_bytes: bytes,
    eocd_offset: int,
    comment_range: tuple[int, int],
) -> int | None:
    """Return a locator-shaped signature offset that lies inside a comment."""
    locator_offset = eocd_offset - ZIP64_LOCATOR_BYTES
    if locator_offset < 0:
        return None
    if archive_bytes[locator_offset : locator_offset + 4] != ZIP64_LOCATOR_SIGNATURE:
        return None
    if _in_comment(
        locator_offset,
        comment_range=comment_range,
        length=ZIP64_LOCATOR_BYTES,
    ):
        return locator_offset
    return None


def preflight_archive(archive_bytes: bytes, *, max_members: int) -> ArchiveLayout:
    """Return the central-directory bounds after ZIP64 and count checks.

    Parameters
    ----------
    archive_bytes : bytes
        Raw bytes of the downloaded ZIP archive.
    max_members : int
        Maximum number of central-directory records accepted.

    Returns
    -------
    ArchiveLayout
        The validated central-directory start and size.

    Raises
    ------
    ValueError
        If the archive uses an unsupported ZIP64 layout or declares more than
        *max_members* records.
    zipfile.BadZipFile
        If the end record or central directory is missing, truncated, or
        malformed.
    """  # ruff: ignore[docstring-extraneous-exception] - helpers propagate these errors.
    eocd_offset = _locate_eocd(archive_bytes)
    directory_size, directory_start = _directory_bounds(archive_bytes, eocd_offset)
    layout = ArchiveLayout(
        directory_start=directory_start,
        directory_size=directory_size,
    )
    comment_range = _require_directory_entry_count(
        archive_bytes,
        layout,
        max_members=max_members,
    )
    parser_comment_offset = _locator_comment_offset(
        archive_bytes,
        eocd_offset,
        comment_range,
    )
    return dc.replace(layout, parser_comment_offset=parser_comment_offset)
