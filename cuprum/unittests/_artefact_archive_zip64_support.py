"""Archive builders for ZIP64 layout and locator classification tests.

These fixtures construct genuine ZIP64 layouts, prefixed layouts whose legacy
reading overlaps them, and central file comments that mimic a locator or a
ZIP64 end record.
"""

from __future__ import annotations

import dataclasses as dc
import io
import struct
import zipfile

from cuprum.unittests._artefact_archive_header_support import (
    _central_record,
    _eocd,
)
from cuprum.unittests._artefact_archive_support import zip_bytes as _zip_bytes

_ZIP64_END_SIGNATURE = 0x06064B50
_ZIP64_END_RECORD_BYTES = 56
_ZIP64_LOCATOR_SIGNATURE = 0x07064B50
_ZIP64_LOCATOR_BYTES = 20


def _zip64_end_record(
    directory_size: int,
    directory_offset: int,
    *,
    extensible: bytes = b"",
) -> bytes:
    """Build a ZIP64 end-of-central-directory record."""
    return (
        struct.pack(
            "<IQHHIIQQQQ",
            _ZIP64_END_SIGNATURE,
            44 + len(extensible),
            45,
            45,
            0,
            0,
            1,
            1,
            directory_size,
            directory_offset,
        )
        + extensible
    )


def _zip64_locator(record_offset: int) -> bytes:
    """Build a single-disk ZIP64 locator."""
    return struct.pack("<IIQI", _ZIP64_LOCATOR_SIGNATURE, 0, record_offset, 1)


def zip64_layout_archive() -> bytes:
    """Build a non-sentinel archive carrying a genuine ZIP64 end record.

    Returns
    -------
    bytes
        A complete ZIP archive whose end record is followed by a ZIP64 end
        record and a ZIP64 locator.
    """
    archive_bytes = bytearray(_zip_bytes({"baseline.json": b"{}"}))
    eocd = _eocd(archive_bytes)
    central_size = int.from_bytes(archive_bytes[eocd + 12 : eocd + 16], "little")
    central_offset = int.from_bytes(archive_bytes[eocd + 16 : eocd + 20], "little")
    record = _zip64_end_record(central_size, central_offset)
    locator = _zip64_locator(eocd)
    assert len(record) == _ZIP64_END_RECORD_BYTES, "fixture record should be 56 bytes"
    assert len(locator) == _ZIP64_LOCATOR_BYTES, "fixture locator should be 20 bytes"
    return bytes(archive_bytes[:eocd]) + record + locator + bytes(archive_bytes[eocd:])


def fake_zip64_record_comment_archive() -> bytes:
    """Build a comment containing a fake ZIP64 end record and locator.

    Returns
    -------
    bytes
        A complete non-ZIP64 archive whose final file comment contains a
        self-consistent but forged ZIP64 end record and locator.
    """
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_STORED) as archive:
        info = zipfile.ZipInfo("fake-record.json")
        info.comment = b"\x00" * 76
        archive.writestr(info, b"A")
    archive_bytes = bytearray(buffer.getvalue())
    eocd = _eocd(archive_bytes)
    central = _central_record(archive_bytes)
    comment_start = central + 46 + len(b"fake-record.json")
    locator = eocd - 20
    archive_bytes[comment_start:locator] = _zip64_end_record(
        comment_start - central,
        central,
    )
    archive_bytes[locator:eocd] = _zip64_locator(comment_start)
    return bytes(archive_bytes)


def _decoy_directory() -> bytes:
    """Return a complete decoy central directory."""
    decoy = io.BytesIO()
    with zipfile.ZipFile(decoy, "w") as archive:
        archive.writestr("decoy.json", b"decoy")
    decoy_bytes = decoy.getvalue()
    decoy_eocd = _eocd(decoy_bytes)
    decoy_central = int.from_bytes(
        decoy_bytes[decoy_eocd + 16 : decoy_eocd + 20],
        "little",
    )
    return decoy_bytes[decoy_central:decoy_eocd]


def fake_complete_directory_comment_archive() -> bytes:
    """Build a comment holding a complete fake directory, record, and locator.

    Returns
    -------
    bytes
        A complete non-ZIP64 archive whose final file comment carries a
        well-formed decoy central directory followed by a forged ZIP64 end
        record and locator.
    """
    fake_directory = _decoy_directory()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        info = zipfile.ZipInfo("baseline.json")
        info.comment = bytes(len(fake_directory) + 76)
        archive.writestr(info, b"{}")
    archive_bytes = bytearray(buffer.getvalue())
    eocd = _eocd(archive_bytes)
    central = _central_record(archive_bytes)
    comment_start = central + 46 + len(b"baseline.json")
    record = comment_start + len(fake_directory)
    locator = eocd - 20
    assert record + 56 == locator, "fake directory and ZIP64 record should fit"
    archive_bytes[comment_start:record] = fake_directory
    archive_bytes[record:locator] = _zip64_end_record(
        len(fake_directory),
        comment_start,
    )
    archive_bytes[locator:eocd] = _zip64_locator(record)
    return bytes(archive_bytes)


def fake_decoy_start_comment_archive() -> bytes:
    """Build a comment whose forged record declares a decoy directory start.

    Returns
    -------
    bytes
        A valid legacy archive whose final comment holds a decoy directory, a
        forged ZIP64 record at ``eocd - 76``, and a forged locator whose record
        offset equals the end-record offset. The forged directory start differs
        from the classic directory start, so the start check rejects it.
    """
    fake_directory = _decoy_directory()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        info = zipfile.ZipInfo("baseline.json")
        info.comment = bytes(len(fake_directory) + 76)
        archive.writestr(info, b"{}")
    archive_bytes = bytearray(buffer.getvalue())
    eocd = _eocd(archive_bytes)
    central = _central_record(archive_bytes)
    comment_start = central + 46 + len(b"baseline.json")
    record = eocd - 76
    locator = eocd - 20
    assert comment_start + len(fake_directory) == record, (
        "decoy directory should fill the comment before the forged record"
    )
    archive_bytes[comment_start:record] = fake_directory
    archive_bytes[record:locator] = _zip64_end_record(
        len(fake_directory),
        eocd - len(fake_directory),
    )
    archive_bytes[locator:eocd] = _zip64_locator(eocd)
    return bytes(archive_bytes)


def prepended_zip64_layout_archive() -> bytes:
    """Build a genuine ZIP64 layout behind prepended data.

    Returns
    -------
    bytes
        A complete ZIP archive with a valid ZIP64 end record and locator,
        shifted by a prepended data prefix.
    """
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("baseline.json", b"{}")
    archive_bytes = bytearray(buffer.getvalue())
    eocd = _eocd(archive_bytes)
    directory_size = int.from_bytes(archive_bytes[eocd + 12 : eocd + 16], "little")
    directory_offset = int.from_bytes(archive_bytes[eocd + 16 : eocd + 20], "little")
    record = _zip64_end_record(directory_size, directory_offset)
    locator = _zip64_locator(eocd)
    archive_bytes[eocd:eocd] = record + locator
    return b"prefix-data-" + bytes(archive_bytes)


def locator_outside_comment_archive() -> bytes:
    """Build an archive with a locator signature outside any file comment.

    Returns
    -------
    bytes
        A complete legacy archive whose final record has no comment, with a
        locator signature planted in the bytes before the end record.
    """
    archive_bytes = bytearray(_zip_bytes({"baseline.json": b"{}"}))
    eocd = _eocd(archive_bytes)
    archive_bytes[eocd - _ZIP64_LOCATOR_BYTES : eocd - 16] = b"PK\x06\x07"
    return bytes(archive_bytes)


def _forged_comment_decoy_payload(directory_size: int) -> bytes:
    """Return member bytes holding a decoy central record."""
    decoy_header = struct.pack(
        "<IHHHHHHIIIHHHHHII",
        0x02014B50,
        20,
        20,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        directory_size - 46,
        0,
        0,
        0,
        0,
    )
    return b"A" * 40 + decoy_header + b"B" * 30


def _prefixed_archive_bytes(
    payload: bytes,
    *,
    name: str,
    comment_length: int,
) -> bytes:
    """Return a one-member legacy archive with the supplied comment length."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_STORED) as archive:
        info = zipfile.ZipInfo(name)
        info.comment = bytes(comment_length)
        archive.writestr(info, payload)
    return buffer.getvalue()


def ambiguous_prefixed_locator_comment_archive() -> tuple[bytes, bytes]:
    """Build a prefixed legacy archive with a forged locator in its comment.

    The decoy central record starts in member data and ends where the real
    directory ends, so its shifted bounds satisfy the locator arithmetic while
    the forged end record and locator remain inside the final file comment.

    Returns
    -------
    tuple[bytes, bytes]
        The prefixed archive and the payload stored in its member.
    """
    name = b"baseline.json"
    comment_length = 76
    directory_size = 46 + len(name) + comment_length
    payload = _forged_comment_decoy_payload(directory_size)
    archive_bytes = bytearray(
        _prefixed_archive_bytes(
            payload,
            name=name.decode(),
            comment_length=comment_length,
        )
    )
    eocd = _eocd(archive_bytes)
    size = int.from_bytes(archive_bytes[eocd + 12 : eocd + 16], "little")
    offset = int.from_bytes(archive_bytes[eocd + 16 : eocd + 20], "little")
    assert size == directory_size, "fixture directory should hold one record"
    record = eocd - 76
    locator = eocd - 20
    archive_bytes[record:locator] = _zip64_end_record(size, offset)
    archive_bytes[locator:eocd] = _zip64_locator(eocd)
    return b"P" * 128 + bytes(archive_bytes), payload


def _zip64_prefixed_bytes(
    base: bytes,
    *,
    prefix: bytes,
    extensible: bytes = b"",
) -> bytearray:
    """Return a prefixed archive with a ZIP64 end record and locator."""
    eocd = _eocd(base)
    size = int.from_bytes(base[eocd + 12 : eocd + 16], "little")
    offset = int.from_bytes(base[eocd + 16 : eocd + 20], "little")
    extended = (
        base[:eocd]
        + _zip64_end_record(size, offset, extensible=extensible)
        + _zip64_locator(eocd)
        + base[eocd:]
    )
    return bytearray(prefix + extended)


def _write_overlapping_decoy(
    archive_bytes: bytearray,
    *,
    record_length: int,
) -> None:
    """Write a decoy directory over the legacy reading of the archive."""
    eocd = _eocd(archive_bytes)
    size = int.from_bytes(archive_bytes[eocd + 12 : eocd + 16], "little")
    walk_start = eocd - size
    decoy_name = b"decoy.json"
    comment_length = eocd - (walk_start + 46 + len(decoy_name))
    archive_bytes[walk_start : walk_start + 46] = struct.pack(
        "<IHHHHHHIIIHHHHHII",
        0x02014B50,
        20,
        20,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        len(decoy_name),
        0,
        comment_length,
        0,
        0,
        0,
        0,
    )
    name_start = walk_start + 46
    archive_bytes[name_start : name_start + len(decoy_name)] = decoy_name
    comment_start = name_start + len(decoy_name)
    record_start = eocd - _ZIP64_LOCATOR_BYTES - record_length
    archive_bytes[comment_start:record_start] = bytes(record_start - comment_start)


def overlapping_zip64_prefix_archive(
    *,
    extensible: bytes = b"",
    classic_offset_shift: int = 0,
) -> bytes:
    """Build a genuine ZIP64 layout whose legacy reading overlaps it.

    The classic end-record coordinates place the legacy walk 76 bytes into the
    genuine directory. A decoy record there parses to the end record, and its
    final comment covers the genuine locator, so only the genuine ZIP64
    interpretation distinguishes the archive from a legacy comment.

    Parameters
    ----------
    extensible : bytes
        Extensible data sector appended to the ZIP64 end record.
    classic_offset_shift : int
        Amount added to the classic end record's directory offset, leaving the
        ZIP64 record and locator coordinates unchanged.

    Returns
    -------
    bytes
        A prefixed archive that the standard reader opens as ZIP64.
    """
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        info = zipfile.ZipInfo("baseline.json")
        info.comment = bytes(200)
        archive.writestr(info, b"{}")
    archive_bytes = _zip64_prefixed_bytes(
        buffer.getvalue(),
        prefix=b"P" * 128,
        extensible=extensible,
    )
    _write_overlapping_decoy(
        archive_bytes,
        record_length=_ZIP64_END_RECORD_BYTES + len(extensible),
    )
    if classic_offset_shift:
        eocd = _eocd(archive_bytes)
        offset = int.from_bytes(archive_bytes[eocd + 16 : eocd + 20], "little")
        archive_bytes[eocd + 16 : eocd + 20] = (offset + classic_offset_shift).to_bytes(
            4, "little"
        )
    return bytes(archive_bytes)


def _empty_central_record() -> bytes:
    """Return a zero-length central-directory record."""
    return struct.pack(
        "<IHHHHHHIIIHHHHHII",
        0x02014B50,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
    )


def _archive_with_comment(name: bytes, comment_length: int) -> bytearray:
    """Return a one-member archive with a zero-filled final comment."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        info = zipfile.ZipInfo(name.decode())
        info.comment = bytes(comment_length)
        archive.writestr(info, b"{}")
    return bytearray(buffer.getvalue())


def _write_long_candidate(
    archive_bytes: bytearray,
    *,
    name: bytes,
    chain_records: int,
) -> None:
    """Write the record chain, forged candidate, and locator into a comment."""
    eocd = _eocd(archive_bytes)
    central = _central_record(archive_bytes)
    comment_start = central + 46 + len(name)
    chain_length = 46 * chain_records
    candidate_start = comment_start + chain_length + 1
    assert candidate_start + _ZIP64_END_RECORD_BYTES == eocd - _ZIP64_LOCATOR_BYTES, (
        "fixture candidate should end at the locator"
    )
    archive_bytes[comment_start : comment_start + chain_length] = (
        _empty_central_record() * chain_records
    )
    archive_bytes[candidate_start:eocd] = _zip64_end_record(
        chain_length + 1,
        comment_start,
    ) + _zip64_locator(candidate_start)


def long_candidate_prefix_archive(*, chain_records: int = 100) -> bytes:
    """Build an archive whose candidate walk sees a long shared directory.

    Parameters
    ----------
    chain_records : int
        Number of record-shaped entries before the forged candidate.

    Returns
    -------
    bytes
        A legacy archive whose final comment holds a long central-record
        chain, a forged ZIP64 candidate, and a locator. The candidate's
        declared region covers the chain plus one trailing byte, so a full
        walk would visit every chain record before failing.
    """
    name = b"baseline.json"
    chain_length = 46 * chain_records
    comment_length = chain_length + 1 + _ZIP64_END_RECORD_BYTES + _ZIP64_LOCATOR_BYTES
    archive_bytes = _archive_with_comment(name, comment_length)
    _write_long_candidate(
        archive_bytes,
        name=name,
        chain_records=chain_records,
    )
    return bytes(archive_bytes)


def _candidate_record(
    directory_size: int,
    directory_offset: int,
    record_size: int,
) -> bytes:
    """Return a fixed ZIP64 end record with an explicit record size."""
    return struct.pack(
        "<IQHHIIQQQQ",
        _ZIP64_END_SIGNATURE,
        record_size,
        45,
        45,
        0,
        0,
        1,
        1,
        directory_size,
        directory_offset,
    )


@dc.dataclass(frozen=True, slots=True)
class _SharedBudgetLayout:
    """Layout of the multi-candidate shared-budget fixture."""

    candidates: int
    records_per_candidate: int
    region_length: int
    segment_length: int
    comment_length: int


def _shared_budget_layout(
    candidates: int,
    records_per_candidate: int,
) -> _SharedBudgetLayout:
    """Return the layout of the multi-candidate shared-budget fixture."""
    chain_length = 46 * records_per_candidate
    region_length = chain_length + 1
    segment_length = region_length + _ZIP64_END_RECORD_BYTES
    return _SharedBudgetLayout(
        candidates=candidates,
        records_per_candidate=records_per_candidate,
        region_length=region_length,
        segment_length=segment_length,
        comment_length=candidates * segment_length + 20,
    )


def _write_shared_segments(
    archive_bytes: bytearray,
    *,
    comment_start: int,
    layout: _SharedBudgetLayout,
) -> None:
    """Write the candidate segments and the final locator."""
    eocd = _eocd(archive_bytes)
    locator_offset = eocd - _ZIP64_LOCATOR_BYTES
    chain_length = layout.region_length - 1
    for index in range(layout.candidates):
        chain_start = comment_start + index * layout.segment_length
        candidate_start = chain_start + layout.region_length
        archive_bytes[chain_start : chain_start + chain_length] = (
            _empty_central_record() * layout.records_per_candidate
        )
        record_size = locator_offset - candidate_start - 12
        archive_bytes[candidate_start : candidate_start + _ZIP64_END_RECORD_BYTES] = (
            _candidate_record(layout.region_length, 0, record_size)
        )
    archive_bytes[locator_offset:eocd] = _zip64_locator(layout.region_length)


def shared_budget_archive(
    *,
    candidates: int = 3,
    records_per_candidate: int = 4,
) -> bytes:
    """Build an archive with several invalid long candidate walks.

    Each candidate's declared region holds its own record chain plus one
    invalid trailing byte, so every walk visits all chain records and fails.
    The walks are designed to fit an individual budget but exceed a shared one.

    Parameters
    ----------
    candidates : int
        Number of forged candidate records.
    records_per_candidate : int
        Number of record-shaped entries in each candidate's region.

    Returns
    -------
    bytes
        A legacy archive whose final comment holds the candidate segments and
        a locator.
    """
    layout = _shared_budget_layout(candidates, records_per_candidate)
    name = b"baseline.json"
    archive_bytes = _archive_with_comment(name, layout.comment_length)
    central = _central_record(archive_bytes)
    comment_start = central + 46 + len(name)
    _write_shared_segments(
        archive_bytes,
        comment_start=comment_start,
        layout=layout,
    )
    return bytes(archive_bytes)


def many_zip64_signatures_archive(signature_count: int) -> bytes:
    """Build a legacy archive whose comment holds many ZIP64 signatures.

    Parameters
    ----------
    signature_count : int
        Number of ZIP64 end-record signatures in the final file comment.

    Returns
    -------
    bytes
        A valid legacy archive whose final comment ends with a locator.
    """
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        info = zipfile.ZipInfo("baseline.json")
        info.comment = b"PK\x06\x06" * signature_count + _zip64_locator(0)
        archive.writestr(info, b"{}")
    archive_bytes = buffer.getvalue()
    assert archive_bytes.count(b"PK\x06\x06") == signature_count, (
        "fixture should hold exactly the requested candidate count"
    )
    return archive_bytes


def locator_like_comment_archive() -> bytes:
    """Build an archive whose central file comment ends with a locator.

    Returns
    -------
    bytes
        A complete non-ZIP64 archive whose 20 bytes before the end record are
        a locator signature followed by a zero disk number, a zero record
        offset, and a single-disk count.
    """
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        info = zipfile.ZipInfo("baseline.json")
        info.comment = _zip64_locator(0)
        archive.writestr(info, b"{}")
    archive_bytes = buffer.getvalue()
    eocd = _eocd(archive_bytes)
    assert archive_bytes[eocd - _ZIP64_LOCATOR_BYTES : eocd - 16] == b"PK\x06\x07", (
        "fixture comment should end with the locator signature"
    )
    return archive_bytes
