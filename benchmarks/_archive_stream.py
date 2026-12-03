"""Bounded decompression of GitHub Actions artefact archive members.

Only STORED and DEFLATE members are accepted. DEFLATE is expanded with
``zlib.decompressobj`` using bounded input and output chunks, so a member that
declares a small size but expands further is rejected at the first byte beyond
its declaration rather than allocating the full expansion.
"""

from __future__ import annotations

import dataclasses as dc
import typing as typ
import zipfile
import zlib

if typ.TYPE_CHECKING:

    class _Decompressor(typ.Protocol):
        """Minimal structural type for ``zlib.decompressobj``."""

        @property
        def eof(self) -> bool:
            """Whether the compressed stream ended."""
            ...

        @property
        def unused_data(self) -> bytes:
            """Bytes following the compressed stream, if any."""
            ...

        @property
        def unconsumed_tail(self) -> bytes:
            """Input not consumed because the output buffer was capped."""
            ...

        def decompress(
            self,
            data: bytes | memoryview,
            /,
            max_length: int = 0,
        ) -> bytes:
            """Return at most *max_length* decompressed bytes."""
            ...

    class _BinarySink(typ.Protocol):
        """Minimal writable binary sink accepted by the streamer."""

        def write(self, chunk: bytes, /) -> int:
            """Write *chunk* and return the number of bytes written."""
            ...


_STREAM_CHUNK_BYTES = 64 * 1024
# GitHub caps the compressed artefact download at 64 MiB. A benchmark baseline
# is a handful of small JSON files, so the expanded budget stays deliberately
# modest: one member may reach the compressed cap, the whole archive may reach
# four times that, and an archive may declare at most 1024 entries.
_MAX_EXPANDED_MEMBER_BYTES = 64 * 1024 * 1024
_MAX_EXPANDED_ARCHIVE_BYTES = 4 * _MAX_EXPANDED_MEMBER_BYTES
_MAX_ARCHIVE_MEMBERS = 1024
_SUPPORTED_COMPRESSION_METHODS = frozenset({
    zipfile.ZIP_STORED,
    zipfile.ZIP_DEFLATED,
})
_LOCAL_HEADER_SIGNATURE = b"PK\x03\x04"
_LOCAL_HEADER_BYTES = 30
_ENCRYPTED_FLAG = 0x1
_COMPRESSED_PATCH_FLAG = 0x20
_STRONG_ENCRYPTION_FLAG = 0x40
_UNSUPPORTED_FLAGS = _ENCRYPTED_FLAG | _COMPRESSED_PATCH_FLAG | _STRONG_ENCRYPTION_FLAG
_UTF8_NAME_FLAG = 0x800
_DEFLATE_WBITS = -zlib.MAX_WBITS


def _new_decompressor(wbits: int) -> _Decompressor:
    """Create a decompressor through the extractor's own seam."""
    return zlib.decompressobj(wbits)


@dc.dataclass(frozen=True, slots=True)
class ArchiveLimits:
    """Expanded-size and member-count ceilings for artefact extraction.

    Attributes
    ----------
    max_member_bytes : int
        Largest expanded size permitted for a single archive member, in bytes.
    max_total_bytes : int
        Largest total expanded size permitted across the archive, in bytes.
    max_members : int
        Largest number of archive entries permitted.

    Examples
    --------
    >>> import io
    >>> import pathlib
    >>> import tempfile
    >>> import zipfile
    >>> from benchmarks._artefact_archive import extract_artefact_archive
    >>> buffer = io.BytesIO()
    >>> with zipfile.ZipFile(buffer, "w") as archive:
    ...     _ = archive.writestr("baseline.json", "{}")
    >>> with tempfile.TemporaryDirectory() as tmp:
    ...     extracted = extract_artefact_archive(
    ...         archive_bytes=buffer.getvalue(),
    ...         output_dir=pathlib.Path(tmp),
    ...         limits=ArchiveLimits(max_member_bytes=1024, max_members=4),
    ...     )
    >>> [path.name for path in extracted]
    ['baseline.json']
    """

    max_member_bytes: int = _MAX_EXPANDED_MEMBER_BYTES
    max_total_bytes: int = _MAX_EXPANDED_ARCHIVE_BYTES
    max_members: int = _MAX_ARCHIVE_MEMBERS


@dc.dataclass(slots=True)
class _ExpansionBudget:
    """Track observed expansion against the configured ceilings."""

    limits: ArchiveLimits
    total_bytes: int = 0

    def consume(
        self,
        *,
        member_name: str,
        member_bytes: int,
        chunk_bytes: int,
    ) -> None:
        """Charge one chunk, raising on a per-member or aggregate overrun."""
        if member_bytes > self.limits.max_member_bytes:
            msg = (
                f"archive member {member_name!r} exceeds "
                f"{self.limits.max_member_bytes} expanded bytes"
            )
            raise ValueError(msg)
        if self.total_bytes + chunk_bytes > self.limits.max_total_bytes:
            msg = f"archive expanded size exceeds {self.limits.max_total_bytes} bytes"
            raise ValueError(msg)
        self.total_bytes += chunk_bytes


def _require_supported_compression(member: zipfile.ZipInfo) -> None:
    """Reject encrypted or patched members and methods without a bounded reader."""
    if member.flag_bits & _UNSUPPORTED_FLAGS:
        msg = (
            f"archive member {member.filename!r} is encrypted or uses an "
            "unsupported patched-data flag"
        )
        raise ValueError(msg)
    if member.compress_type not in _SUPPORTED_COMPRESSION_METHODS:
        msg = (
            f"archive member {member.filename!r} uses unsupported compression "
            f"method {member.compress_type}"
        )
        raise ValueError(msg)


@dc.dataclass(slots=True)
class _MemberWrite:
    """Write a member's decompressed bytes while enforcing its declaration."""

    member: zipfile.ZipInfo
    sink: _BinarySink
    budget: _ExpansionBudget
    written: int = 0
    crc: int = 0

    def write(self, chunk: bytes) -> None:
        """Charge and write one chunk, rejecting growth past the declaration."""
        new_size = self.written + len(chunk)
        if new_size > self.member.file_size:
            msg = (
                f"archive member {self.member.filename!r} expands beyond its "
                f"declared {self.member.file_size} bytes"
            )
            raise zipfile.BadZipFile(msg)
        self.budget.consume(
            member_name=self.member.filename,
            member_bytes=new_size,
            chunk_bytes=len(chunk),
        )
        self.sink.write(chunk)
        self.written = new_size
        self.crc = zlib.crc32(chunk, self.crc)

    def finish(self) -> None:
        """Reject a member whose observed size or CRC misses its declaration."""
        if self.written != self.member.file_size:
            msg = (
                f"archive member {self.member.filename!r} expands to "
                f"{self.written} bytes, not its declared "
                f"{self.member.file_size}"
            )
            raise zipfile.BadZipFile(msg)
        if self.crc != self.member.CRC:
            msg = f"archive member {self.member.filename!r} has a bad CRC"
            raise zipfile.BadZipFile(msg)

    def max_next_chunk(self) -> int:
        """Return the largest output that can still be accepted, plus one."""
        remaining = min(
            self.member.file_size - self.written,
            self.budget.limits.max_member_bytes - self.written,
            self.budget.limits.max_total_bytes - self.budget.total_bytes,
        )
        return min(max(remaining, 0) + 1, _STREAM_CHUNK_BYTES)


def _decode_local_name(data: bytes, flags: int) -> str:
    """Decode a local-header name with the ZIP general-purpose rules."""
    encoding = "utf-8" if flags & _UTF8_NAME_FLAG else "cp437"
    try:
        return data.decode(encoding)
    except UnicodeDecodeError as exc:
        msg = "archive member has an undecodable local name"
        raise zipfile.BadZipFile(msg) from exc


def _require_matching_local_name(
    archive_bytes: bytes,
    member: zipfile.ZipInfo,
    *,
    name_length: int,
) -> None:
    """Reject a local header whose name differs from the central directory."""
    name_start = member.header_offset + _LOCAL_HEADER_BYTES
    local_name = archive_bytes[name_start : name_start + name_length]
    local_flags = int.from_bytes(
        archive_bytes[member.header_offset + 6 : member.header_offset + 8],
        "little",
    )
    if _decode_local_name(local_name, local_flags) != member.orig_filename:
        msg = f"archive member {member.filename!r} has a mismatched local name"
        raise zipfile.BadZipFile(msg)


def _require_matching_local_method(
    archive_bytes: bytes,
    member: zipfile.ZipInfo,
) -> None:
    """Reject unsupported local flags or a mismatched local method."""
    local_flags = int.from_bytes(
        archive_bytes[member.header_offset + 6 : member.header_offset + 8],
        "little",
    )
    if local_flags & _UNSUPPORTED_FLAGS:
        msg = (
            f"archive member {member.filename!r} has an unsupported flag in its "
            "local header"
        )
        raise ValueError(msg)
    local_method = int.from_bytes(
        archive_bytes[member.header_offset + 8 : member.header_offset + 10],
        "little",
    )
    if local_method != member.compress_type:
        msg = f"archive member {member.filename!r} has mismatched compression methods"
        raise zipfile.BadZipFile(msg)


def member_data(
    archive_bytes: bytes,
    member: zipfile.ZipInfo,
    *,
    data_end: int,
) -> memoryview:
    """Return a bounded view of *member*'s compressed data.

    Parameters
    ----------
    archive_bytes : bytes
        Raw archive bytes holding the local header and member data.
    member : zipfile.ZipInfo
        Central-directory entry whose local header must agree.
    data_end : int
        Exclusive upper bound for the member's compressed data; it is the
        next local header or the central directory, whichever comes first.

    Returns
    -------
    memoryview
        A read-only view of the member's compressed bytes.

    Raises
    ------
    ValueError
        If the local header carries an unsupported flag.
    zipfile.BadZipFile
        If the local header, name, method, or member range is inconsistent.
    """  # ruff: ignore[docstring-extraneous-exception] - helpers preserve these errors.
    header = member.header_offset
    if archive_bytes[header : header + 4] != _LOCAL_HEADER_SIGNATURE:
        msg = f"archive member {member.filename!r} has a malformed local header"
        raise zipfile.BadZipFile(msg)
    _require_matching_local_method(archive_bytes, member)
    name_length = int.from_bytes(archive_bytes[header + 26 : header + 28], "little")
    extra_length = int.from_bytes(archive_bytes[header + 28 : header + 30], "little")
    _require_matching_local_name(archive_bytes, member, name_length=name_length)
    start = header + _LOCAL_HEADER_BYTES + name_length + extra_length
    end = start + member.compress_size
    if end > data_end:
        msg = f"archive member {member.filename!r} extends past its member region"
        raise zipfile.BadZipFile(msg)
    return memoryview(archive_bytes)[start:end]


def _stream_stored_member(compressed: memoryview, write: _MemberWrite) -> None:
    """Stream a STORED member in bounded chunks."""
    if len(compressed) != write.member.file_size:
        msg = f"archive member {write.member.filename!r} has inconsistent STORED sizes"
        raise zipfile.BadZipFile(msg)
    for offset in range(0, len(compressed), _STREAM_CHUNK_BYTES):
        write.write(bytes(compressed[offset : offset + _STREAM_CHUNK_BYTES]))


def _decompress(
    decompressor: _Decompressor,
    data: bytes | memoryview,
    limit: int,
    member: zipfile.ZipInfo,
) -> bytes:
    """Decompress one bounded step, translating zlib failures."""
    try:
        return decompressor.decompress(data, limit)
    except zlib.error as exc:
        msg = f"archive member {member.filename!r} has invalid DEFLATE data"
        raise zipfile.BadZipFile(msg) from exc


def _drain_deflate(
    decompressor: _Decompressor,
    pending: bytes | memoryview,
    write: _MemberWrite,
) -> None:
    """Drain one bounded input chunk, including buffered output."""
    while pending and not decompressor.eof:
        limit = write.max_next_chunk()
        output = _decompress(decompressor, pending, limit, write.member)
        pending = decompressor.unconsumed_tail
        write.write(output)
        while len(output) == limit and not decompressor.eof:
            limit = write.max_next_chunk()
            output = _decompress(decompressor, pending, limit, write.member)
            pending = decompressor.unconsumed_tail
            write.write(output)


def _require_deflate_complete(
    decompressor: _Decompressor,
    member: zipfile.ZipInfo,
    *,
    unread_bytes: int,
) -> None:
    """Reject a truncated stream or one with unread compressed data."""
    has_trailing = bool(unread_bytes or decompressor.unused_data)
    if has_trailing or not decompressor.eof:
        msg = (
            f"archive member {member.filename!r} has a truncated or trailing "
            "DEFLATE stream"
        )
        raise zipfile.BadZipFile(msg)


def _stream_deflate_member(compressed: memoryview, write: _MemberWrite) -> None:
    """Decompress a DEFLATE member with bounded input and output chunks."""
    decompressor = _new_decompressor(_DEFLATE_WBITS)
    cursor = 0
    while cursor < len(compressed) and not decompressor.eof:
        chunk = compressed[cursor : cursor + _STREAM_CHUNK_BYTES]
        cursor += len(chunk)
        _drain_deflate(decompressor, chunk, write)
    _require_deflate_complete(
        decompressor,
        write.member,
        unread_bytes=len(compressed) - cursor,
    )


def stream_member_to_disk(
    compressed: memoryview,
    member: zipfile.ZipInfo,
    sink: _BinarySink,
    budget: _ExpansionBudget,
) -> None:
    """Stream one archive member's compressed data into *sink*.

    The member's compression method and flags must already have passed
    :func:`_require_supported_compression`, and *compressed* must be the
    bounded view returned by :func:`member_data`. A failure may leave bytes
    written so far in *sink*; the caller owns cleanup of that partial output.
    """
    write = _MemberWrite(member=member, sink=sink, budget=budget)
    if member.compress_type == zipfile.ZIP_STORED:
        _stream_stored_member(compressed, write)
    else:
        _stream_deflate_member(compressed, write)
    write.finish()
