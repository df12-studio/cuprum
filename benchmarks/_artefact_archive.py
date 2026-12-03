"""Bounded extraction of GitHub Actions artefact archives.

The HTTP layer caps the compressed download, so this module owns the matching
expanded-size policy: only STORED and DEFLATED members are accepted, a bounded
preflight counts central-directory records before ``ZipFile`` allocates them,
and per-member, whole-archive, and member-count ceilings bound the rest.
Members are streamed into a staging directory with bounded zlib output chunks,
and the staged files are published only after every member has been validated,
so a rejected archive leaves existing outputs untouched.
"""

from __future__ import annotations

import io
import os
import pathlib as pth
import shutil
import tempfile
import typing as typ
import zipfile

from benchmarks._archive_stream import (
    ArchiveLimits,
    _ExpansionBudget,
    _require_supported_compression,
    _stream_member_to_disk,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc

_EOCD_SIGNATURE = b"PK\x05\x06"
_CENTRAL_DIRECTORY_SIGNATURE = b"PK\x01\x02"
_EOCD_MIN_BYTES = 22
_EOCD_MAX_COMMENT_BYTES = 0xFFFF
_CENTRAL_DIRECTORY_RECORD_BYTES = 46
_ZIP64_SENTINEL_32 = 0xFFFFFFFF
_ZIP64_LOCATOR_SIGNATURE = b"PK\x06\x07"
_ZIP64_LOCATOR_BYTES = 20

_DEFAULT_ARCHIVE_LIMITS = ArchiveLimits()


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


def _stage_artefact_members(
    archive_bytes: bytes,
    *,
    staging_dir: pth.Path,
    output_root: pth.Path,
    limits: ArchiveLimits,
) -> dict[pth.Path, pth.Path]:
    """Extract every member into *staging_dir*, keyed by final destination."""
    payload_dir = staging_dir / "payload"
    payload_dir.mkdir()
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
            staged = payload_dir / destination.relative_to(output_root)
            staged.parent.mkdir(parents=True, exist_ok=True)
            with staged.open("wb") as sink:
                _stream_member_to_disk(archive_bytes, member, sink, budget)
            outputs[destination] = staged
    return outputs


class _RollbackIncompleteError(RuntimeError):
    """Publication rollback could not restore every destination."""

    def __init__(self, staging_dir: pth.Path) -> None:
        """Record the staging directory holding the retained backups."""
        self.staging_dir = staging_dir
        super().__init__(f"rollback incomplete; backups retained in {staging_dir}")


def _require_file_destination(destination: pth.Path) -> None:
    """Reject a destination that is an existing directory."""
    if destination.is_dir():
        msg = f"extraction destination is a directory: {destination}"
        raise ValueError(msg)


def _link_destination(destination: pth.Path, backup: pth.Path) -> None:
    """Hard-link *destination* to *backup*, rejecting an unlinkable target."""
    try:
        os.link(destination, backup)
    except OSError as exc:
        msg = f"cannot preserve existing destination {destination}: hard link failed"
        raise ValueError(msg) from exc


def _backup_existing_outputs(
    outputs: cabc.Mapping[pth.Path, pth.Path],
    *,
    staging_dir: pth.Path,
) -> dict[pth.Path, pth.Path]:
    """Hard-link existing destinations into staging; reject directory targets."""
    backup_dir = staging_dir / "backup"
    backup_dir.mkdir()
    backups: dict[pth.Path, pth.Path] = {}
    for index, destination in enumerate(outputs):
        _require_file_destination(destination)
        if destination.exists():
            backup = backup_dir / f"backup-{index}"
            _link_destination(destination, backup)
            backups[destination] = backup
    return backups


def _collect_unlink_failure(destination: pth.Path, failures: list[OSError]) -> None:
    """Unlink *destination*, recording a failure instead of raising."""
    try:
        destination.unlink(missing_ok=True)
    except OSError as exc:
        failures.append(exc)


def _restore_backup(
    destination: pth.Path,
    backup: pth.Path,
    failures: list[OSError],
) -> None:
    """Restore *backup* to *destination*, recording a failure instead of raising."""
    try:
        backup.replace(destination)
    except OSError as exc:
        failures.append(exc)


def _rollback_outputs(
    published: cabc.Sequence[pth.Path],
    backups: cabc.Mapping[pth.Path, pth.Path],
) -> list[OSError]:
    """Remove published files, restore backups, and return any failures."""
    failures: list[OSError] = []
    for destination in reversed(published):
        _collect_unlink_failure(destination, failures)
    for destination, backup in backups.items():
        _restore_backup(destination, backup, failures)
    return failures


def _publish_staged_outputs(
    outputs: cabc.Mapping[pth.Path, pth.Path],
    *,
    staging_dir: pth.Path,
) -> None:
    """Replace each destination, rolling back if publication fails."""
    backups = _backup_existing_outputs(outputs, staging_dir=staging_dir)
    published: list[pth.Path] = []
    try:
        for destination, staged in outputs.items():
            destination.parent.mkdir(parents=True, exist_ok=True)
            staged.replace(destination)
            published.append(destination)
    except OSError as exc:
        if _rollback_outputs(published, backups):
            raise _RollbackIncompleteError(staging_dir) from exc
        raise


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
    _RollbackIncompleteError
        If publication rollback cannot restore an existing destination. The
        staging directory retains recoverable backups.
    """  # ruff: ignore[docstring-extraneous-exception] - helpers raise these for the public contract.
    _require_directory_entry_count(archive_bytes, max_members=limits.max_members)
    output_dir.mkdir(parents=True, exist_ok=True)
    output_root = output_dir.resolve()
    staging_dir = pth.Path(tempfile.mkdtemp(dir=output_dir, prefix=".artefact-"))
    outputs: dict[pth.Path, pth.Path] = {}
    preserve_staging = False
    try:
        outputs = _stage_artefact_members(
            archive_bytes,
            staging_dir=staging_dir,
            output_root=output_root,
            limits=limits,
        )
        _publish_staged_outputs(outputs, staging_dir=staging_dir)
    except _RollbackIncompleteError:
        preserve_staging = True
        raise
    finally:
        if not preserve_staging:
            shutil.rmtree(staging_dir, ignore_errors=True)
    return tuple(outputs)
