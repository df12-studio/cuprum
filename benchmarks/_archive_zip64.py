"""Resolve ZIP64 local sizes and classify archive-level ZIP64 layouts.

A member may encode its local sizes with the ZIP64 sentinel inside an
otherwise legacy archive. Extraction accepts that encoding within the existing
size limits and resolves both values through the local ZIP64 extra field.

This module also owns the central-record walking used to classify a ZIP64 end
record and locator. It distinguishes a genuine archive-level layout from a
forged record and locator inside a central-directory file comment, so preflight
can reject only the former and neutralize the latter for ``ZipFile``.
"""

from __future__ import annotations

import dataclasses as dc
import zipfile

ZIP64_SENTINEL_32 = 0xFFFFFFFF
ZIP64_VALUE_BYTES = 8
CENTRAL_DIRECTORY_SIGNATURE = b"PK\x01\x02"
CENTRAL_DIRECTORY_RECORD_BYTES = 46
_ZIP64_EXTRA_FIELD_ID = 0x0001
_EXTRA_FIELD_HEADER_BYTES = 4


@dc.dataclass(frozen=True, slots=True)
class LocalSizeFields:
    """A member's on-disk local size fields and extra-field range.

    Attributes
    ----------
    compressed : int
        Local compressed-size field, possibly the ZIP64 sentinel.
    uncompressed : int
        Local uncompressed-size field, possibly the ZIP64 sentinel.
    extra_start : int
        Offset where the member's local extra field begins.
    extra_end : int
        Offset immediately after the local extra field.
    """

    compressed: int
    uncompressed: int
    extra_start: int
    extra_end: int


def _read_value(field: bytes, cursor: int, member: zipfile.ZipInfo) -> int:
    """Return one eight-byte ZIP64 value or reject a truncated field."""
    if cursor + ZIP64_VALUE_BYTES > len(field):
        msg = f"archive member {member.filename!r} has a truncated ZIP64 extra field"
        raise zipfile.BadZipFile(msg)
    return int.from_bytes(field[cursor : cursor + ZIP64_VALUE_BYTES], "little")


def _parse_values(field: bytes, member: zipfile.ZipInfo) -> tuple[int, int]:
    """Parse the local ZIP64 original and compressed sizes in order."""
    uncompressed = _read_value(field, 0, member)
    compressed = _read_value(field, ZIP64_VALUE_BYTES, member)
    return uncompressed, compressed


def _field_end(extra: bytes, cursor: int) -> int:
    """Return the end offset of the extra field at *cursor*."""
    field_size = int.from_bytes(extra[cursor + 2 : cursor + 4], "little")
    return cursor + _EXTRA_FIELD_HEADER_BYTES + field_size


def _find_zip64_field(extra: bytes, member: zipfile.ZipInfo) -> bytes:
    """Return the local ZIP64 extra payload or reject its absence."""
    cursor = 0
    while cursor + _EXTRA_FIELD_HEADER_BYTES <= len(extra):
        field_id = int.from_bytes(extra[cursor : cursor + 2], "little")
        field_end = _field_end(extra, cursor)
        if field_end > len(extra):
            msg = (
                f"archive member {member.filename!r} has a truncated local extra field"
            )
            raise zipfile.BadZipFile(msg)
        if field_id == _ZIP64_EXTRA_FIELD_ID:
            return extra[cursor + _EXTRA_FIELD_HEADER_BYTES : field_end]
        cursor = field_end
    if cursor != len(extra):
        msg = f"archive member {member.filename!r} has a malformed local extra field"
        raise zipfile.BadZipFile(msg)
    msg = (
        f"archive member {member.filename!r} declares ZIP64 sizes without a "
        "ZIP64 extra field"
    )
    raise zipfile.BadZipFile(msg)


def resolve_local_sizes(
    archive_bytes: bytes,
    member: zipfile.ZipInfo,
    fields: LocalSizeFields,
) -> tuple[int, int]:
    """Return the local compressed and uncompressed sizes.

    Parameters
    ----------
    archive_bytes : bytes
        Raw archive bytes holding the local extra field.
    member : zipfile.ZipInfo
        Central-directory record used in rejection messages.
    fields : LocalSizeFields
        Local size fields and extra-field range.

    Returns
    -------
    tuple[int, int]
        The compressed and uncompressed sizes.

    Raises
    ------
    zipfile.BadZipFile
        If a ZIP64 sentinel lacks a valid local ZIP64 extra field.
    """  # ruff: ignore[docstring-extraneous-exception] - helpers propagate this error.
    needs_compressed = fields.compressed == ZIP64_SENTINEL_32
    needs_uncompressed = fields.uncompressed == ZIP64_SENTINEL_32
    if not (needs_compressed or needs_uncompressed):
        return fields.compressed, fields.uncompressed
    field = _find_zip64_field(
        archive_bytes[fields.extra_start : fields.extra_end],
        member,
    )
    uncompressed, compressed = _parse_values(field, member)
    return (
        compressed if needs_compressed else fields.compressed,
        uncompressed if needs_uncompressed else fields.uncompressed,
    )


def require_local_zip64_field(
    archive_bytes: bytes,
    member: zipfile.ZipInfo,
    fields: LocalSizeFields,
) -> None:
    """Require a well-formed local ZIP64 extra field for sentinel sizes.

    Parameters
    ----------
    archive_bytes : bytes
        Raw archive bytes holding the local extra field.
    member : zipfile.ZipInfo
        Central-directory record used in rejection messages.
    fields : LocalSizeFields
        Local size fields and extra-field range.

    Raises
    ------
    zipfile.BadZipFile
        If a sentinel is present without a well-formed ZIP64 extra field.
    """  # ruff: ignore[docstring-extraneous-exception] - helpers propagate this error.
    if ZIP64_SENTINEL_32 not in {fields.compressed, fields.uncompressed}:
        return
    field = _find_zip64_field(
        archive_bytes[fields.extra_start : fields.extra_end],
        member,
    )
    _parse_values(field, member)


ZIP64_END_SIGNATURE = b"PK\x06\x06"
ZIP64_LOCATOR_SIGNATURE = b"PK\x06\x07"
ZIP64_LOCATOR_BYTES = 20
ZIP64_END_RECORD_BYTES = 56
_MAX_ZIP64_RECORD_CANDIDATES = 1024


@dc.dataclass(frozen=True, slots=True)
class ClassicDirectory:
    """Declared central-directory end and size from the classic EOCD."""

    end: int
    size: int


def central_record_comment_range(
    archive_bytes: bytes,
    cursor: int,
) -> tuple[int, int]:
    """Return the comment start and end of the central record at *cursor*."""
    name_length = int.from_bytes(archive_bytes[cursor + 28 : cursor + 30], "little")
    extra_length = int.from_bytes(archive_bytes[cursor + 30 : cursor + 32], "little")
    comment_length = int.from_bytes(archive_bytes[cursor + 32 : cursor + 34], "little")
    start = cursor + CENTRAL_DIRECTORY_RECORD_BYTES + name_length + extra_length
    return start, start + comment_length


def _next_record_end(
    archive_bytes: bytes,
    cursor: int,
    end: int,
) -> int | None:
    """Return the next central record's end when it fits, or ``None``."""
    if archive_bytes[cursor : cursor + 4] != CENTRAL_DIRECTORY_SIGNATURE:
        return None
    if cursor + CENTRAL_DIRECTORY_RECORD_BYTES > end:
        return None
    _, record_end = central_record_comment_range(archive_bytes, cursor)
    return record_end if record_end <= end else None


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
    if offset < 0 or offset + ZIP64_END_RECORD_BYTES > locator_offset:
        return None
    fixed = archive_bytes[offset : offset + ZIP64_END_RECORD_BYTES]
    if fixed[:4] != ZIP64_END_SIGNATURE:
        return None
    record_size = int.from_bytes(fixed[4:12], "little")
    if offset + 12 + record_size != locator_offset:
        return None
    directory_size = int.from_bytes(fixed[40:48], "little")
    directory_offset = int.from_bytes(fixed[48:56], "little")
    return directory_size, directory_offset


def _zip64_record_matches(
    archive_bytes: bytes,
    offset: int,
    *,
    locator_offset: int,
    classic: ClassicDirectory,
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


def _find_zip64_record(
    archive_bytes: bytes,
    *,
    locator_offset: int,
    record_offset: int,
    classic: ClassicDirectory,
) -> bool:
    """Return whether the locator refers to a valid ZIP64 end record.

    A prefixed record may carry an extensible data sector, so it does not
    start at a fixed distance before the locator. Candidate signatures are
    checked against the locator's accumulated record length; an archive with
    too many candidates to classify is treated as ZIP64 so the caller fails
    closed.

    Returns
    -------
    bool
        Whether a structurally valid ZIP64 end record was found.
    """
    if _zip64_record_matches(
        archive_bytes,
        record_offset,
        locator_offset=locator_offset,
        classic=classic,
    ):
        return True
    search_end = locator_offset
    for _ in range(_MAX_ZIP64_RECORD_CANDIDATES):
        start = archive_bytes.rfind(ZIP64_END_SIGNATURE, 0, search_end)
        if start < 0:
            return False
        search_end = start
        if _zip64_record_matches(
            archive_bytes,
            start,
            locator_offset=locator_offset,
            classic=classic,
        ):
            return True
    return True


def has_locator(archive_bytes: bytes, eocd_offset: int) -> bool:
    """Return whether a genuine ZIP64 locator precedes the end record.

    Returns
    -------
    bool
        Whether the locator refers to a structurally valid ZIP64 end record.
    """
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
    classic = ClassicDirectory(
        end=directory_offset + directory_size,
        size=directory_size,
    )
    # A genuine record's declared directory ends where the classic directory
    # ends. A forged record inside a file comment cannot satisfy this without
    # moving out of the comment.
    if record_offset != classic.end:
        return False
    # Prepended data shifts the record's position while its internal directory
    # coordinates still use the declared offset. The record may be longer than
    # its fixed part, so search for a record whose declared length ends
    # exactly at the locator.
    return _find_zip64_record(
        archive_bytes,
        locator_offset=locator_offset,
        record_offset=record_offset,
        classic=classic,
    )


def locator_comment_offset(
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
    comment_start, comment_end = comment_range
    if (
        locator_offset >= comment_start
        and locator_offset + ZIP64_LOCATOR_BYTES <= comment_end
    ):
        return locator_offset
    return None


def require_locator_classified(
    archive_bytes: bytes,
    eocd_offset: int,
    parser_comment_offset: int | None,
) -> None:
    """Reject a locator signature that lies outside the final file comment."""
    locator_offset = eocd_offset - ZIP64_LOCATOR_BYTES
    if locator_offset < 0:
        return
    if archive_bytes[locator_offset : locator_offset + 4] != ZIP64_LOCATOR_SIGNATURE:
        return
    if parser_comment_offset is None:
        msg = "archive ZIP64 locator lies outside the final file comment"
        raise zipfile.BadZipFile(msg)
