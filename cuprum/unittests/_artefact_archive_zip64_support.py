"""Archive builders for ZIP64 and descriptor extraction tests.

These fixtures construct complete archives: streamed members with signed or
unsigned descriptors, member-level ZIP64 local sizes, a genuine archive-level
ZIP64 layout, and a central comment that mimics a locator.
"""

from __future__ import annotations

import dataclasses as dc
import io
import struct
import zipfile
import zlib

from cuprum.unittests._artefact_archive_header_support import (
    _central_record,
    _descriptor_start,
    _eocd,
    _local_extra,
)
from cuprum.unittests._artefact_archive_support import (
    _local_header_offset,
    _UnseekableSink,
)
from cuprum.unittests._artefact_archive_support import zip_bytes as _zip_bytes

_DESCRIPTOR_SIGNATURE = b"PK\x07\x08"
_DESCRIPTOR_FLAG = 0x8
_ZIP64_END_SIGNATURE = 0x06064B50
_ZIP64_END_RECORD_BYTES = 56
_ZIP64_LOCATOR_SIGNATURE = 0x07064B50
_ZIP64_LOCATOR_BYTES = 20
_ZIP64_SENTINEL = 0xFFFFFFFF
_EXTRA_FIELD_HEADER_BYTES = 4
_ZIP64_VALUE_BYTES = 8


def _assert_local_sizes(
    archive_bytes: bytes, *, compressed: int, uncompressed: int
) -> None:
    """Assert the local size fields carry the supplied values."""
    central = _central_record(archive_bytes)
    local = _local_header_offset(archive_bytes, central)
    assert (
        int.from_bytes(archive_bytes[local + 18 : local + 22], "little") == compressed
    ), "fixture local compressed size should match the expected sentinel"
    assert (
        int.from_bytes(archive_bytes[local + 22 : local + 26], "little") == uncompressed
    ), "fixture local uncompressed size should match the expected sentinel"


def _assert_signed_descriptor(archive_bytes: bytes, *, width: int) -> None:
    """Assert the member carries one signed descriptor of *width* bytes."""
    start = _descriptor_start(archive_bytes)
    assert archive_bytes[start : start + 4] == _DESCRIPTOR_SIGNATURE, (
        "fixture descriptor should carry the optional signature"
    )
    assert _central_record(archive_bytes) - start == 4 + 4 + 2 * width, (
        "fixture descriptor should fill the gap before the central directory"
    )


def zip64_descriptor_archive(
    *,
    name: str = "streamed-zip64.json",
    data: bytes = b'{"zip64": true}',
) -> bytes:
    """Build a streamed archive whose member uses ZIP64 descriptor sizes.

    Parameters
    ----------
    name : str
        Member name recorded in the archive.
    data : bytes
        Uncompressed member contents.

    Returns
    -------
    bytes
        A complete ZIP archive whose local sizes are ``0xFFFFFFFF`` and whose
        data descriptor uses eight-byte sizes.
    """
    sink = _UnseekableSink()
    with (
        zipfile.ZipFile(sink, "w", compression=zipfile.ZIP_DEFLATED) as archive,
        archive.open(name, "w", force_zip64=True) as member,
    ):
        member.write(data)
    archive_bytes = sink.getvalue()
    _assert_local_sizes(
        archive_bytes,
        compressed=_ZIP64_SENTINEL,
        uncompressed=_ZIP64_SENTINEL,
    )
    _assert_signed_descriptor(archive_bytes, width=_ZIP64_VALUE_BYTES)
    return archive_bytes


def zip64_local_header_archive(
    *,
    name: str = "local-zip64.json",
    data: bytes = b'{"local": true}',
) -> bytes:
    """Build a seekable archive whose local sizes use the ZIP64 extra field.

    Parameters
    ----------
    name : str
        Member name recorded in the archive.
    data : bytes
        Uncompressed member contents.

    Returns
    -------
    bytes
        A complete ZIP archive with ``0xFFFFFFFF`` local size fields and a
        local ZIP64 extra field holding the real sizes.
    """
    buffer = io.BytesIO()
    with (
        zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive,
        archive.open(name, "w", force_zip64=True) as member,
    ):
        member.write(data)
    archive_bytes = buffer.getvalue()
    _assert_local_sizes(
        archive_bytes,
        compressed=_ZIP64_SENTINEL,
        uncompressed=_ZIP64_SENTINEL,
    )
    central = _central_record(archive_bytes)
    flags = int.from_bytes(archive_bytes[central + 8 : central + 10], "little")
    assert not flags & _DESCRIPTOR_FLAG, (
        "the seekable fixture should carry no data descriptor"
    )
    _, extra = _local_extra(archive_bytes)
    assert extra[:_EXTRA_FIELD_HEADER_BYTES] == b"\x01\x00\x10\x00", (
        "fixture should carry a 16-byte ZIP64 extra field"
    )
    return archive_bytes


def _streamed_local_header(name: bytes, flags: int) -> bytes:
    """Build a local header and name for a streamed member."""
    return (
        struct.pack(
            "<IHHHHHIIIHH",
            0x04034B50,
            20,
            flags,
            zipfile.ZIP_DEFLATED,
            0,
            0,
            0,
            0,
            0,
            len(name),
            0,
        )
        + name
    )


@dc.dataclass(frozen=True, slots=True)
class _StreamedCentral:
    """Fields of a hand-built central record for a streamed member."""

    name: bytes
    flags: int
    checksum: int
    compressed_size: int
    content_size: int


def _streamed_central_record(record: _StreamedCentral) -> bytes:
    """Build a central record for a streamed member."""
    return (
        struct.pack(
            "<IHHHHHHIIIHHHHHII",
            0x02014B50,
            20,
            20,
            record.flags,
            zipfile.ZIP_DEFLATED,
            0,
            0,
            record.checksum,
            record.compressed_size,
            record.content_size,
            len(record.name),
            0,
            0,
            0,
            0,
            0,
            0,
        )
        + record.name
    )


def _single_member_eocd(central_size: int, central_offset: int) -> bytes:
    """Build an end record for a single-member archive."""
    return struct.pack(
        "<IHHHHIIH",
        0x06054B50,
        0,
        0,
        1,
        1,
        central_size,
        central_offset,
        0,
    )


def unsigned_descriptor_archive(
    *,
    name: bytes = b"unsigned.json",
    content: bytes = b'{"unsigned": true}',
) -> bytes:
    """Build a streamed member whose data descriptor omits the signature.

    Parameters
    ----------
    name : bytes
        Encoded member name.
    content : bytes
        Uncompressed member contents.

    Returns
    -------
    bytes
        A complete ZIP archive with a four-byte, unsigned descriptor.
    """
    compressor = zlib.compressobj(9, zlib.DEFLATED, -zlib.MAX_WBITS)
    compressed = compressor.compress(content) + compressor.flush()
    checksum = zlib.crc32(content)
    flags = _DESCRIPTOR_FLAG
    local = _streamed_local_header(name, flags)
    descriptor = struct.pack("<III", checksum, len(compressed), len(content))
    central = _streamed_central_record(
        _StreamedCentral(
            name=name,
            flags=flags,
            checksum=checksum,
            compressed_size=len(compressed),
            content_size=len(content),
        )
    )
    eocd = _single_member_eocd(
        len(central),
        len(local) + len(compressed) + len(descriptor),
    )
    return local + compressed + descriptor + central + eocd


def streamed_stored_archive(
    *,
    name: str = "stored.json",
    data: bytes = b'{"stored": true}',
) -> bytes:
    """Build a STORED member written with a data descriptor.

    Parameters
    ----------
    name : str
        Member name recorded in the archive.
    data : bytes
        Uncompressed member contents.

    Returns
    -------
    bytes
        A complete ZIP archive whose STORED member carries a four-byte
        descriptor.
    """
    sink = _UnseekableSink()
    with zipfile.ZipFile(sink, "w", compression=zipfile.ZIP_STORED) as archive:
        archive.writestr(name, data)
    return sink.getvalue()


def streamed_directory_archive() -> bytes:
    """Build a streamed directory entry with a data descriptor.

    Returns
    -------
    bytes
        A complete ZIP archive containing one directory entry.
    """
    sink = _UnseekableSink()
    with zipfile.ZipFile(sink, "w", compression=zipfile.ZIP_STORED) as archive:
        archive.writestr("dir/", b"")
    return sink.getvalue()


def _zip64_end_record(directory_size: int, directory_offset: int) -> bytes:
    """Build a ZIP64 end-of-central-directory record."""
    return struct.pack(
        "<IQHHIIQQQQ",
        _ZIP64_END_SIGNATURE,
        44,
        45,
        45,
        0,
        0,
        1,
        1,
        directory_size,
        directory_offset,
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


_SIGNATURE_CRC_CONTENT = b"\xac\x0a\x7a\xd5"


def signature_crc_descriptor_archive() -> bytes:
    """Build an unsigned descriptor whose CRC equals the signature value.

    Returns
    -------
    bytes
        A complete ZIP archive whose unsigned descriptor's first four bytes
        are both the CRC-32 and the optional signature value ``0x08074B50``.
    """
    assert zlib.crc32(_SIGNATURE_CRC_CONTENT) == 0x08074B50, (
        "fixture content must carry the descriptor signature as its CRC"
    )
    return unsigned_descriptor_archive(
        name=b"collision.bin",
        content=_SIGNATURE_CRC_CONTENT,
    )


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


def prefixed_forged_comment_archive() -> tuple[bytes, bytes]:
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
