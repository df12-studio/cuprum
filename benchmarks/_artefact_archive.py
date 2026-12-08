"""Bounded extraction of GitHub Actions artefact archives.

The HTTP layer caps the compressed download, so this module owns the matching
expanded-size policy: only STORED and DEFLATED members are accepted, a bounded
preflight counts central-directory records before ``ZipFile`` allocates them,
and per-member, whole-archive, and member-count ceilings bound the rest.
Members are streamed into staging with bounded zlib chunks, and published only
after every member validates, so a rejected archive leaves outputs untouched.

Central-directory parsing lives in :mod:`benchmarks._archive_preflight` and
member-name policy in :mod:`benchmarks._archive_layout`; this module is the
single orchestration point that composes them with staging and publication.
"""

from __future__ import annotations

import dataclasses as dc
import io
import pathlib as pth
import shutil
import tempfile
import typing as typ
import zipfile
from contextlib import contextmanager

from benchmarks._archive_layout import plan_member_destinations
from benchmarks._archive_limits import ArchiveLimits, ExpansionBudget
from benchmarks._archive_members import member_data, require_supported_compression
from benchmarks._archive_preflight import (
    central_directory_start,
    require_directory_entry_count,
)
from benchmarks._archive_publication import publish_staged_outputs
from benchmarks._archive_stream import stream_member_to_disk

if typ.TYPE_CHECKING:
    import collections.abc as cabc


def _open_zip(source: typ.IO[bytes]) -> zipfile.ZipFile:
    """Open an archive through the extractor's own construction seam."""
    return zipfile.ZipFile(source)


_DEFAULT_ARCHIVE_LIMITS = ArchiveLimits()
_PAYLOAD_DIRECTORY_NAME = "payload"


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


def _require_declared_expanded_size(
    members: cabc.Sequence[zipfile.ZipInfo],
    *,
    limits: ArchiveLimits,
) -> None:
    """Reject members whose declared expanded sizes exceed the ceilings."""
    # The central directory is advisory: a crafted archive can understate these
    # sizes. This pass rejects cheaply when the declaration is already too
    # large, and ExpansionBudget rejects an understated expansion while
    # streaming.
    declared_total = 0
    for member in members:
        require_supported_compression(member)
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


def _make_staging_directory(output_root: pth.Path) -> pth.Path:
    """Create the staging directory through the extractor's filesystem seam."""
    return pth.Path(tempfile.mkdtemp(dir=output_root, prefix=".artefact-"))


def _remove_staging_directory(staging_dir: pth.Path) -> None:
    """Remove the staging directory through the extractor's filesystem seam."""
    shutil.rmtree(staging_dir)


@contextmanager
def _staging_directory(output_root: pth.Path) -> cabc.Iterator[pth.Path]:
    """Create a staging directory and remove it after use.

    A removal failure is always reported. When extraction already failed, the
    extraction error is preserved as the cleanup failure's cause so both
    problems remain diagnosable.

    Yields
    ------
    pathlib.Path
        The staging directory, removed when the context exits.

    Raises
    ------
    OSError
        If removing the staging directory fails.
    """
    staging_dir = _make_staging_directory(output_root)
    try:
        yield staging_dir
    except BaseException as extraction_error:
        try:
            _remove_staging_directory(staging_dir)
        except OSError as cleanup_error:
            cleanup_error.add_note(
                f"staging directory {staging_dir} could not be removed after "
                "extraction failed"
            )
            raise cleanup_error from extraction_error
        raise
    _remove_staging_directory(staging_dir)


def _member_data_end(
    members: cabc.Sequence[zipfile.ZipInfo],
    member: zipfile.ZipInfo,
    *,
    directory_start: int,
) -> int:
    """Return the earliest offset where *member*'s data must stop."""
    later_offsets = [
        other.header_offset
        for other in members
        if other.header_offset > member.header_offset
    ]
    return min((directory_start, *later_offsets))


def _planned_destinations(
    members: cabc.Sequence[zipfile.ZipInfo],
    *,
    output_root: pth.Path,
) -> dict[str, pth.Path]:
    """Return planned file destinations keyed by archive member name."""
    # The layout is settled for the whole archive before any member is
    # written, so an ambiguous later record cannot overwrite staged output.
    return {
        planned.archive_name: planned.destination
        for planned in plan_member_destinations(
            output_dir=output_root,
            member_names=(member.filename for member in members),
        )
    }


@dc.dataclass(slots=True)
class _MemberStager:
    """Stream one archive member into its planned staging path."""

    archive_bytes: bytes
    members: cabc.Sequence[zipfile.ZipInfo]
    directory_start: int
    payload_dir: pth.Path
    output_root: pth.Path
    destinations: cabc.Mapping[str, pth.Path]
    budget: ExpansionBudget

    def stage(self, member: zipfile.ZipInfo) -> tuple[pth.Path, pth.Path] | None:
        """Stage a file member, or return ``None`` for a directory record."""
        compressed = member_data(
            self.archive_bytes,
            member,
            data_end=_member_data_end(
                self.members,
                member,
                directory_start=self.directory_start,
            ),
        )
        if member.is_dir():
            # TODO(#788): validate directory payloads and descriptors.
            return None
        destination = self.destinations[member.filename]
        staged = self.payload_dir / destination.relative_to(self.output_root)
        staged.parent.mkdir(parents=True, exist_ok=True)
        with staged.open("wb") as sink:
            stream_member_to_disk(compressed, member, sink, self.budget)
        return destination, staged


def _stage_artefact_members(
    archive_bytes: bytes,
    *,
    staging_dir: pth.Path,
    output_root: pth.Path,
    limits: ArchiveLimits,
) -> dict[pth.Path, pth.Path]:
    """Extract every member into *staging_dir*, keyed by final destination."""
    payload_dir = staging_dir / _PAYLOAD_DIRECTORY_NAME
    payload_dir.mkdir()
    directory_start = central_directory_start(archive_bytes)
    outputs: dict[pth.Path, pth.Path] = {}
    try:
        archive = _open_zip(io.BytesIO(archive_bytes))
    except UnicodeDecodeError as exc:
        msg = "archive central directory contains an undecodable name"
        raise zipfile.BadZipFile(msg) from exc
    with archive:
        members = archive.infolist()
        _require_archive_member_count(members, limits=limits)
        _require_declared_expanded_size(members, limits=limits)
        destinations = _planned_destinations(members, output_root=output_root)
        stager = _MemberStager(
            archive_bytes=archive_bytes,
            members=members,
            directory_start=directory_start,
            payload_dir=payload_dir,
            output_root=output_root,
            destinations=destinations,
            budget=ExpansionBudget(limits=limits),
        )
        for member in members:
            staged = stager.stage(member)
            if staged is not None:
                outputs[staged[0]] = staged[1]
    return outputs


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
        If a member path escapes *output_dir*, collides with another member,
        or the archive exceeds a member-count or expanded-byte ceiling.
        Nothing is published until every member has been extracted and
        validated.
    zipfile.BadZipFile
        If *archive_bytes* is not a valid ZIP archive. Nothing is published.
    """  # ruff: ignore[docstring-extraneous-exception] - helpers raise these for the public contract.
    require_directory_entry_count(archive_bytes, max_members=limits.max_members)
    output_dir.mkdir(parents=True, exist_ok=True)
    output_root = output_dir.resolve()
    # TODO(#786): serialize publication with an output-directory lock.
    with _staging_directory(output_root) as staging_dir:
        payload_dir = staging_dir / _PAYLOAD_DIRECTORY_NAME
        outputs = _stage_artefact_members(
            archive_bytes,
            staging_dir=staging_dir,
            output_root=output_root,
            limits=limits,
        )
        publish_staged_outputs(
            outputs,
            output_root=output_root,
            staging_root=payload_dir,
        )
    return tuple(outputs)
