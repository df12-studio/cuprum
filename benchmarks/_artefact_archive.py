"""Bounded extraction of GitHub Actions artefact archives.

The HTTP layer caps the compressed download, so this module owns the matching
expanded-size policy: only STORED and DEFLATED members are accepted, a bounded
preflight counts central-directory records before ``ZipFile`` allocates them,
and per-member, whole-archive, and member-count ceilings bound the rest.
Members are streamed into a staging directory in fixed-size chunks, and the
staged files are published only after every member has been validated, so a
rejected archive leaves existing outputs untouched.
"""

from __future__ import annotations

import dataclasses as dc
import io
import pathlib as pth
import shutil
import tempfile
import typing as typ
import zipfile

if typ.TYPE_CHECKING:
    import collections.abc as cabc

_EXTRACTION_CHUNK_BYTES = 64 * 1024
# GitHub caps the compressed artefact download at 64 MiB. A benchmark baseline
# is a handful of small JSON files, so the expanded budget stays deliberately
# modest: one member may reach the compressed cap, the whole archive may reach
# four times that, and an archive may declare at most 1024 entries.
_MAX_EXPANDED_MEMBER_BYTES = 64 * 1024 * 1024
_MAX_EXPANDED_ARCHIVE_BYTES = 4 * _MAX_EXPANDED_MEMBER_BYTES
_MAX_ARCHIVE_MEMBERS = 1024
# Only these methods have a bounded read path across supported CPython
# versions. Python 3.14's ZIP reader decompresses BZIP2 and LZMA without an
# output bound, so a member could allocate its whole expansion before the
# chunk counter runs. GitHub Actions artefact archives use DEFLATED (or
# STORED), so rejecting the rest costs no supported input.
_SUPPORTED_COMPRESSION_METHODS = frozenset({
    zipfile.ZIP_STORED,
    zipfile.ZIP_DEFLATED,
})
_EOCD_SIGNATURE = b"PK\x05\x06"
_CENTRAL_DIRECTORY_SIGNATURE = b"PK\x01\x02"
_EOCD_MIN_BYTES = 22
_EOCD_MAX_COMMENT_BYTES = 0xFFFF
_CENTRAL_DIRECTORY_RECORD_BYTES = 46
_ZIP64_SENTINEL_32 = 0xFFFFFFFF
_ZIP64_LOCATOR_SIGNATURE = b"PK\x06\x07"
_ZIP64_LOCATOR_BYTES = 20


@dc.dataclass(frozen=True, slots=True)
class ArchiveLimits:
    """Expanded-size and member-count ceilings for artefact extraction."""

    max_member_bytes: int = _MAX_EXPANDED_MEMBER_BYTES
    max_total_bytes: int = _MAX_EXPANDED_ARCHIVE_BYTES
    max_members: int = _MAX_ARCHIVE_MEMBERS


_DEFAULT_ARCHIVE_LIMITS = ArchiveLimits()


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


def _artefact_member_path(*, output_dir: pth.Path, archive_name: str) -> pth.Path:
    """Return the normalized extraction path for an archive member."""
    destination = (output_dir / archive_name).resolve()
    output_root = output_dir.resolve()
    # A member must name a file strictly inside the output directory; a name
    # that resolves to the directory itself would open it for writing.
    if output_root not in destination.parents:
        msg = f"archive member path escapes output directory: {archive_name!r}"
        raise ValueError(msg)
    return destination


def _require_archive_member_count(
    members: cabc.Sequence[zipfile.ZipInfo],
    *,
    limits: ArchiveLimits,
) -> None:
    """Reject an archive that declares more members than the ceiling."""
    if len(members) > limits.max_members:
        msg = (
            f"archive declares {len(members)} members, exceeding "
            f"the limit of {limits.max_members}"
        )
        raise ValueError(msg)


def _locate_eocd(archive_bytes: bytes) -> int:
    """Return the offset of the archive's end-of-central-directory record."""
    search_start = max(
        0,
        len(archive_bytes) - (_EOCD_MIN_BYTES + _EOCD_MAX_COMMENT_BYTES),
    )
    offset = archive_bytes.rfind(_EOCD_SIGNATURE, search_start)
    if offset < 0:
        msg = "archive has no end-of-central-directory record"
        raise zipfile.BadZipFile(msg)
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
    return offset


def _has_zip64_locator(archive_bytes: bytes, eocd_offset: int) -> bool:
    """Return whether a ZIP64 locator immediately precedes the end record."""
    locator_offset = eocd_offset - _ZIP64_LOCATOR_BYTES
    if locator_offset < 0:
        return False
    return (
        archive_bytes[locator_offset : locator_offset + 4] == _ZIP64_LOCATOR_SIGNATURE
    )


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
    if _ZIP64_SENTINEL_32 in {directory_size, directory_offset} or _has_zip64_locator(
        archive_bytes, eocd_offset
    ):
        msg = "ZIP64 archives are not supported"
        raise ValueError(msg)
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


def _directory_record_length(archive_bytes: bytes, cursor: int) -> int:
    """Return the on-disk length of the directory record at *cursor*."""
    name_length = int.from_bytes(archive_bytes[cursor + 28 : cursor + 30], "little")
    extra_length = int.from_bytes(archive_bytes[cursor + 30 : cursor + 32], "little")
    comment_length = int.from_bytes(archive_bytes[cursor + 32 : cursor + 34], "little")
    return _CENTRAL_DIRECTORY_RECORD_BYTES + name_length + extra_length + comment_length


def _require_directory_entry_count(archive_bytes: bytes, *, max_members: int) -> None:
    """Reject an oversized central directory before ZipFile allocates it."""
    eocd_offset = _locate_eocd(archive_bytes)
    directory_size, cursor = _directory_bounds(archive_bytes, eocd_offset)
    end = cursor + directory_size
    count = 0
    while cursor < end:
        _require_directory_record(archive_bytes, cursor, end)
        count += 1
        if count > max_members:
            msg = (
                f"archive declares {count} members, exceeding "
                f"the limit of {max_members}"
            )
            raise ValueError(msg)
        cursor += _directory_record_length(archive_bytes, cursor)
    if cursor != end:
        msg = "archive central directory is malformed"
        raise zipfile.BadZipFile(msg)


def _file_members(
    members: cabc.Sequence[zipfile.ZipInfo],
) -> list[zipfile.ZipInfo]:
    """Return the archive members that name files rather than directories."""
    return [member for member in members if not member.is_dir()]


def _require_supported_compression(member: zipfile.ZipInfo) -> None:
    """Reject a member whose compression method lacks a bounded read path."""
    if member.compress_type not in _SUPPORTED_COMPRESSION_METHODS:
        msg = (
            f"archive member {member.filename!r} uses unsupported compression "
            f"method {member.compress_type}"
        )
        raise ValueError(msg)


def _require_declared_expanded_size(
    members: cabc.Sequence[zipfile.ZipInfo],
    *,
    limits: ArchiveLimits,
) -> None:
    """Reject members whose declared expanded sizes exceed the ceilings."""
    # The central directory is advisory: a crafted archive can understate these
    # sizes. This pass rejects cheaply when the declaration is already too
    # large, and _ExpansionBudget rejects an understated expansion while
    # streaming.
    declared_total = 0
    for member in members:
        _require_supported_compression(member)
        if member.file_size > limits.max_member_bytes:
            msg = (
                f"archive member {member.filename!r} declares "
                f"{member.file_size} expanded bytes, exceeding the limit of "
                f"{limits.max_member_bytes}"
            )
            raise ValueError(msg)
        declared_total += member.file_size
    if declared_total > limits.max_total_bytes:
        msg = (
            f"archive declares {declared_total} expanded bytes, exceeding "
            f"the limit of {limits.max_total_bytes}"
        )
        raise ValueError(msg)


def _stream_member_to_disk(
    archive: zipfile.ZipFile,
    member: zipfile.ZipInfo,
    sink: typ.IO[bytes],
    *,
    budget: _ExpansionBudget,
) -> None:
    """Stream *member* into *sink*, charging each chunk to *budget*."""
    member_bytes = 0
    with archive.open(member, mode="r") as source:
        while chunk := source.read(_EXTRACTION_CHUNK_BYTES):
            member_bytes += len(chunk)
            budget.consume(
                member_name=member.filename,
                member_bytes=member_bytes,
                chunk_bytes=len(chunk),
            )
            sink.write(chunk)


def _stage_artefact_members(
    archive_bytes: bytes,
    *,
    staging_dir: pth.Path,
    output_root: pth.Path,
    limits: ArchiveLimits,
) -> dict[pth.Path, pth.Path]:
    """Extract every member into *staging_dir*, keyed by final destination."""
    outputs: dict[pth.Path, pth.Path] = {}
    with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
        members = archive.infolist()
        _require_archive_member_count(members, limits=limits)
        file_members = _file_members(members)
        _require_declared_expanded_size(file_members, limits=limits)
        budget = _ExpansionBudget(limits=limits)
        for member in file_members:
            destination = _artefact_member_path(
                output_dir=output_root,
                archive_name=member.filename,
            )
            staged = staging_dir / destination.relative_to(output_root)
            staged.parent.mkdir(parents=True, exist_ok=True)
            with staged.open("wb") as sink:
                _stream_member_to_disk(archive, member, sink, budget=budget)
            outputs[destination] = staged
    return outputs


def _publish_staged_outputs(outputs: cabc.Mapping[pth.Path, pth.Path]) -> None:
    """Replace each destination with its fully extracted staged file."""
    for destination, staged in outputs.items():
        destination.parent.mkdir(parents=True, exist_ok=True)
        staged.replace(destination)


def extract_artefact_archive(
    *,
    archive_bytes: bytes,
    output_dir: pth.Path,
    limits: ArchiveLimits = _DEFAULT_ARCHIVE_LIMITS,
) -> tuple[pth.Path, ...]:
    """Extract a downloaded artefact zip into *output_dir* safely.

    Parameters
    ----------
    archive_bytes : bytes
        Raw bytes of the downloaded artefact ZIP archive.
    output_dir : pathlib.Path
        Destination directory into which archive members are extracted.
    limits : ArchiveLimits
        Expanded-size and member-count ceilings enforced during extraction.

    Returns
    -------
    tuple[pathlib.Path, ...]
        The paths of the files written during extraction.

    Raises
    ------
    ValueError
        If a member path escapes *output_dir*, or the archive exceeds a
        member-count or expanded-byte ceiling. Nothing is published until
        every member has been extracted and validated.
    zipfile.BadZipFile
        If *archive_bytes* is not a valid ZIP archive. Nothing is published.
    """  # ruff: ignore[docstring-extraneous-exception] - helpers raise these for the public contract.
    _require_directory_entry_count(archive_bytes, max_members=limits.max_members)
    output_dir.mkdir(parents=True, exist_ok=True)
    output_root = output_dir.resolve()
    staging_dir = pth.Path(tempfile.mkdtemp(dir=output_dir, prefix=".artefact-"))
    outputs: dict[pth.Path, pth.Path] = {}
    try:
        outputs = _stage_artefact_members(
            archive_bytes,
            staging_dir=staging_dir,
            output_root=output_root,
            limits=limits,
        )
        _publish_staged_outputs(outputs)
    finally:
        shutil.rmtree(staging_dir, ignore_errors=True)
    return tuple(outputs)
