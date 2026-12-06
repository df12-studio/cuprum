"""Publication and rollback for staged benchmark artefact outputs.

Payloads and backups are prepared beside each destination, so replacements
stay atomic on the destination's filesystem; a failure restores the backups.
If rollback cannot establish ownership, staging retains a manifest and
records unresolved outputs.
"""

from __future__ import annotations

import dataclasses as dc
import logging
import os
import pathlib as pth
import secrets
import shutil
import stat
import typing as typ
from contextlib import suppress

from benchmarks._archive_cleanup import (
    discard_backups,
    missing_directories,
    remove_created_directories,
    remove_prepared_temps,
)
from benchmarks._archive_manifests import (
    existing_backups,
    update_backup_manifest,
    write_backup_manifest,
    write_unresolved_manifest,
)

_COPY_CHUNK_BYTES = 64 * 1024
_TEMP_ATTEMPTS = 8

_LOGGER = logging.getLogger(__name__)

if typ.TYPE_CHECKING:
    import collections.abc as cabc


class RollbackIncompleteError(RuntimeError):
    """Publication rollback could not restore every destination.

    Attributes
    ----------
    staging_dir : pathlib.Path
        Staging directory retaining the recovery manifests.
    unresolved : tuple[pathlib.Path, ...]
        Outputs whose removal or ownership could not be settled; these are
        distinct from the backups listed in the recovery manifest.
    """

    def __init__(
        self,
        staging_dir: pth.Path,
        *,
        unresolved: cabc.Iterable[pth.Path] = (),
    ) -> None:
        """Record the staging directory and any unresolved outputs."""
        self.staging_dir = staging_dir
        self.unresolved = tuple(unresolved)
        manifest = staging_dir / "backup" / "manifest.json"
        pending = ", ".join(sorted(str(path) for path in self.unresolved))
        detail = f"; unresolved: {pending}" if pending else ""
        super().__init__(
            f"rollback incomplete; recovery manifest retained in "
            f"{staging_dir} (see {manifest}){detail}"
        )


def _require_file_destination(destination: pth.Path) -> None:
    """Reject an existing destination that is not a regular file."""
    try:
        mode = destination.stat().st_mode
    except FileNotFoundError:
        return
    if not stat.S_ISREG(mode):
        msg = f"extraction destination is not a regular file: {destination}"
        raise ValueError(msg)


def _copy_destination(destination: pth.Path, backup: pth.Path) -> None:
    """Copy *destination* to *backup* with bounded memory and metadata."""
    try:
        with destination.open("rb") as source, backup.open("wb") as sink:
            shutil.copyfileobj(source, sink, length=_COPY_CHUNK_BYTES)
        shutil.copystat(destination, backup)
    except OSError as exc:
        msg = f"cannot preserve existing destination {destination}: copy failed"
        raise ValueError(msg) from exc


def _link_destination(destination: pth.Path, backup: pth.Path) -> None:
    """Hard-link *destination* to *backup*, or copy where unsupported."""
    try:
        os.link(destination, backup)
    except OSError:
        _copy_destination(destination, backup)


type _FileSignature = tuple[int, int, int]


@dc.dataclass(slots=True)
class _PublishProgress:
    """Track prepared temporaries, backups, and created directories."""

    prepared: dict[pth.Path, pth.Path] = dc.field(default_factory=dict)
    backups: dict[pth.Path, pth.Path] = dc.field(default_factory=dict)
    expected: dict[pth.Path, _FileSignature | None] = dc.field(
        default_factory=dict,
    )
    previous: dict[pth.Path, _FileSignature | None] = dc.field(
        default_factory=dict,
    )
    published: dict[pth.Path, _FileSignature | None] = dc.field(
        default_factory=dict,
    )
    created: set[pth.Path] = dc.field(default_factory=set)


@dc.dataclass(slots=True)
class _RollbackState:
    """Collect the outcomes of a rollback attempt."""

    failures: list[OSError] = dc.field(default_factory=list)
    removals: set[pth.Path] = dc.field(default_factory=set)
    unknown: set[pth.Path] = dc.field(default_factory=set)
    resolved: set[pth.Path] = dc.field(default_factory=set)


def _file_signature(
    path: pth.Path,
    *,
    follow_symlinks: bool = True,
) -> _FileSignature | None:
    """Return *path*'s identity, optionally following a symlink."""
    try:
        file_stat = path.stat() if follow_symlinks else path.lstat()
    except FileNotFoundError:
        return None
    return (file_stat.st_ino, file_stat.st_size, file_stat.st_mtime_ns)


def _existing_mode(path: pth.Path) -> int | None:
    """Return the existing destination's permission bits, if it exists."""
    try:
        return stat.S_IMODE(path.stat().st_mode)
    except FileNotFoundError:
        return None


def _sibling_path(destination: pth.Path, suffix: str) -> pth.Path:
    """Return an unused temporary path beside *destination*."""
    for _ in range(_TEMP_ATTEMPTS):
        candidate = destination.parent / (f".cuprum-{secrets.token_hex(8)}{suffix}")
        if not candidate.exists():
            return candidate
    msg = f"cannot create a temporary path beside {destination}"
    raise ValueError(msg)


def _prepare_payload(
    destination: pth.Path,
    staged: pth.Path,
    *,
    output_root: pth.Path,
    progress: _PublishProgress,
) -> None:
    """Copy *staged* to a temporary file on the destination filesystem."""
    progress.created.update(
        missing_directories(destination.parent, output_root=output_root)
    )
    destination.parent.mkdir(parents=True, exist_ok=True)
    progress.expected[destination] = _file_signature(destination)
    temporary = _sibling_path(destination, ".payload")
    existing_mode = _existing_mode(destination)
    try:
        descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        progress.prepared[destination] = temporary
        with os.fdopen(descriptor, "wb") as sink, staged.open("rb") as source:
            shutil.copyfileobj(source, sink, length=_COPY_CHUNK_BYTES)
        if existing_mode is not None:
            temporary.chmod(existing_mode)
    except OSError as exc:
        msg = f"cannot prepare the payload for {destination}"
        raise ValueError(msg) from exc


def _prepare_backup(destination: pth.Path, *, progress: _PublishProgress) -> None:
    """Create a destination-local backup of *destination* when it exists."""
    if not destination.exists():
        return
    backup = _sibling_path(destination, ".backup")
    progress.backups[destination] = backup
    _link_destination(destination, backup)


def _collect_unlink_failure(destination: pth.Path, state: _RollbackState) -> None:
    """Unlink *destination*, recording a failure and the pending removal."""
    try:
        destination.unlink(missing_ok=True)
    except OSError as exc:
        state.failures.append(exc)
        state.removals.add(destination)


def _replace_path(source: pth.Path, destination: pth.Path) -> None:
    """Replace *destination* with *source* atomically."""
    pth.Path.replace(source, destination)


def _restore_backup(
    destination: pth.Path,
    backup: pth.Path,
    state: _RollbackState,
) -> None:
    """Restore *backup* to *destination*, recording a failure instead of raising."""
    try:
        _replace_path(backup, destination)
    except OSError as exc:
        state.failures.append(exc)


def _undo_owned_output(
    destination: pth.Path,
    backups: cabc.Mapping[pth.Path, pth.Path],
    state: _RollbackState,
) -> None:
    """Restore the backup or remove a published file this run still owns."""
    backup = backups.get(destination)
    if backup is None:
        _collect_unlink_failure(destination, state)
    else:
        _restore_backup(destination, backup, state)


def _rollback_outputs(
    published: cabc.Mapping[pth.Path, _FileSignature | None],
    previous: cabc.Mapping[pth.Path, _FileSignature | None],
    backups: cabc.Mapping[pth.Path, pth.Path],
    state: _RollbackState,
) -> None:
    """Restore or remove this run's files, recording any failures."""
    for destination, signature in reversed(list(published.items())):
        try:
            current_signature = _file_signature(destination, follow_symlinks=False)
        except OSError as exc:
            state.failures.append(exc)
            state.unknown.add(destination)
        else:
            if current_signature == signature:
                _undo_owned_output(destination, backups, state)
            elif current_signature == previous.get(destination):
                # The replacement never took effect, so there is nothing to undo.
                pass
            elif destination in backups:
                # Another writer owns the path; keep the backup and report it.
                msg = f"cannot establish ownership of {destination}; backup retained"
                state.failures.append(OSError(msg))
        state.resolved.add(destination)


def _recover_publication(
    progress: _PublishProgress,
    *,
    staging_dir: pth.Path,
    output_root: pth.Path,
    cause: BaseException,
) -> None:
    """Roll back publication, retaining staging when recovery is incomplete."""
    state = _RollbackState()
    try:
        _rollback_outputs(
            progress.published,
            progress.previous,
            progress.backups,
            state,
        )
    except BaseException:  # ruff: ignore[blind-except] - interruptions must retain staging.
        pending = set(progress.published) - state.resolved
        raise RollbackIncompleteError(staging_dir, unresolved=pending) from cause
    if state.failures:
        with suppress(BaseException):
            remove_prepared_temps(progress.prepared)
        pending = set(progress.published) - state.resolved
        unresolved = state.removals | state.unknown | pending
        with suppress(BaseException):
            update_backup_manifest(
                existing_backups(progress.backups),
                staging_dir=staging_dir,
                output_root=output_root,
            )
        if unresolved:
            with suppress(BaseException):
                write_unresolved_manifest(
                    staging_dir,
                    removals=state.removals,
                    unknown=state.unknown,
                )
        raise RollbackIncompleteError(staging_dir, unresolved=unresolved) from cause
    remove_prepared_temps(progress.prepared)
    discard_backups(progress.backups)
    remove_created_directories(progress.created)


def _prepare_outputs(
    outputs: cabc.Mapping[pth.Path, pth.Path],
    *,
    staging_dir: pth.Path,
    output_root: pth.Path,
    progress: _PublishProgress,
) -> None:
    """Prepare destination-local payloads and backups before publishing."""
    for destination, staged in outputs.items():
        _require_file_destination(destination)
        _prepare_payload(
            destination,
            staged,
            output_root=output_root,
            progress=progress,
        )
        _prepare_backup(destination, progress=progress)
    write_backup_manifest(
        progress.backups,
        staging_dir=staging_dir,
        output_root=output_root,
    )


def _replace_prepared_output(
    destination: pth.Path,
    *,
    progress: _PublishProgress,
) -> None:
    """Atomically replace one destination with its prepared payload."""
    expected = progress.expected.get(destination)
    if expected is not None and destination not in progress.backups:
        msg = f"backup missing for {destination}"
        raise ValueError(msg)
    if _file_signature(destination) != expected:
        msg = f"destination changed after preparation: {destination}"
        raise ValueError(msg)
    temporary = progress.prepared[destination]
    progress.previous[destination] = expected
    progress.published[destination] = _file_signature(temporary)
    _replace_path(temporary, destination)


def _replace_prepared_outputs(progress: _PublishProgress) -> None:
    """Replace every destination with its prepared payload."""
    for destination in progress.prepared:
        _replace_prepared_output(destination, progress=progress)


def publish_staged_outputs(
    outputs: cabc.Mapping[pth.Path, pth.Path],
    *,
    staging_dir: pth.Path,
    output_root: pth.Path,
) -> None:
    """Replace each destination, rolling back if publication fails.

    Parameters
    ----------
    outputs : collections.abc.Mapping[pathlib.Path, pathlib.Path]
        Staged payload paths keyed by their final destinations.
    staging_dir : pathlib.Path
        Staging directory containing the payload and recovery manifest.
    output_root : pathlib.Path
        Resolved output directory receiving the published files.

    Raises
    ------
    BaseException
        Re-raised after every published destination is rolled back.
    RollbackIncompleteError
        If rollback cannot restore a destination; staging, its manifest, and
        the backups remain for manual recovery.
    """  # ruff: ignore[docstring-extraneous-exception] - helpers raise these for the public contract.
    progress = _PublishProgress()
    try:
        _prepare_outputs(
            outputs,
            staging_dir=staging_dir,
            output_root=output_root,
            progress=progress,
        )
        _replace_prepared_outputs(progress)
    except BaseException as exc:
        _recover_publication(
            progress,
            staging_dir=staging_dir,
            output_root=output_root,
            cause=exc,
        )
        raise
    discard_backups(progress.backups)
