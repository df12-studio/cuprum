"""Bounded extraction of GitHub Actions artefact archives.

The HTTP layer caps the compressed download, so this module owns the matching
expanded-size policy: a per-member byte ceiling, a whole-archive byte ceiling,
and a member-count ceiling. Members are streamed to disk in fixed-size chunks so
resident memory stays bounded even when a member expands far beyond its
compressed size. Any output written before a ceiling is exceeded is removed.
"""

from __future__ import annotations

import dataclasses as dc
import io
import typing as typ
import zipfile

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib as pth

_EXTRACTION_CHUNK_BYTES = 64 * 1024
# GitHub caps the compressed artefact download at 64 MiB. A benchmark baseline
# is a handful of small JSON files, so the expanded budget stays deliberately
# modest: one member may reach the compressed cap, the whole archive may reach
# four times that, and an archive may declare at most 1024 entries.
_MAX_EXPANDED_MEMBER_BYTES = 64 * 1024 * 1024
_MAX_EXPANDED_ARCHIVE_BYTES = 4 * _MAX_EXPANDED_MEMBER_BYTES
_MAX_ARCHIVE_MEMBERS = 1024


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


def _prune_empty_directories(directory: pth.Path, *, output_root: pth.Path) -> None:
    """Remove *directory* and its empty ancestors up to *output_root*."""
    while directory != output_root and output_root in directory.parents:
        try:
            directory.rmdir()
        except OSError:
            return
        directory = directory.parent


def _remove_partial_outputs(
    extracted_paths: cabc.Sequence[pth.Path],
    *,
    output_root: pth.Path,
) -> None:
    """Remove files written by a failed extraction and their empty directories."""
    # Callers register a path only after it opens for writing, so every entry
    # names a file; a directory that blocked an open was never registered.
    for path in reversed(extracted_paths):
        path.unlink(missing_ok=True)
    for directory in {path.parent for path in extracted_paths}:
        _prune_empty_directories(directory, output_root=output_root)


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
        member-count or expanded-byte ceiling. No partial outputs are left
        behind.
    zipfile.BadZipFile
        If *archive_bytes* is not a valid ZIP archive. No partial outputs are
        left behind.
    """  # ruff: ignore[docstring-extraneous-exception] - helpers raise these for the public contract.
    output_dir.mkdir(parents=True, exist_ok=True)
    output_root = output_dir.resolve()
    extracted_paths: list[pth.Path] = []
    cleanup_required = True
    try:
        with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
            members = archive.infolist()
            _require_archive_member_count(members, limits=limits)
            file_members = _file_members(members)
            _require_declared_expanded_size(file_members, limits=limits)
            budget = _ExpansionBudget(limits=limits)
            for member in file_members:
                destination = _artefact_member_path(
                    output_dir=output_dir,
                    archive_name=member.filename,
                )
                destination.parent.mkdir(parents=True, exist_ok=True)
                # Register only once the file is open for writing: a failed
                # open must not delete a pre-existing file it never touched.
                with destination.open("wb") as sink:
                    extracted_paths.append(destination)
                    _stream_member_to_disk(
                        archive,
                        member,
                        sink,
                        budget=budget,
                    )
        cleanup_required = False
    finally:
        if cleanup_required:
            _remove_partial_outputs(extracted_paths, output_root=output_root)
    return tuple(extracted_paths)
