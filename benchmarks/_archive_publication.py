"""Publication and rollback for staged benchmark artefact outputs.

Payloads and backups are prepared beside each destination, so replacements
stay atomic on the destination's filesystem; a failure restores the backups.
If rollback cannot establish ownership, staging retains a manifest and
records unremovable outputs for the operator.
"""

from __future__ import annotations

import dataclasses as dc
import json
import os
import pathlib as pth
import secrets
import shutil
import stat
import typing as typ
from contextlib import suppress

_COPY_CHUNK_BYTES = 64 * 1024
_TEMP_ATTEMPTS = 8

if typ.TYPE_CHECKING:
    import collections.abc as cabc


class RollbackIncompleteError(RuntimeError):
    """Publication rollback could not restore every destination."""

    def __init__(self, staging_dir: pth.Path) -> None:
        """Record the staging directory holding the recovery manifest."""
        self.staging_dir = staging_dir
        manifest = staging_dir / "backup" / "manifest.json"
        super().__init__(
            f"rollback incomplete; recovery manifest retained in "
            f"{staging_dir} (see {manifest})"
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
    previous: dict[pth.Path, _FileSignature | None] = dc.field(
        default_factory=dict,
    )
    published: dict[pth.Path, _FileSignature | None] = dc.field(
        default_factory=dict,
    )
    created: set[pth.Path] = dc.field(default_factory=set)


def _file_signature(path: pth.Path) -> _FileSignature | None:
    """Return a stable identity for *path*, or ``None`` when it is absent."""
    try:
        file_stat = path.stat()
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
        _missing_directories(destination.parent, output_root=output_root)
    )
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = _sibling_path(destination, ".payload")
    progress.prepared[destination] = temporary
    existing_mode = _existing_mode(destination)
    try:
        with staged.open("rb") as source, temporary.open("wb") as sink:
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


def _write_backup_manifest(
    backups: cabc.Mapping[pth.Path, pth.Path],
    *,
    staging_dir: pth.Path,
    output_root: pth.Path,
) -> None:
    """Record where each recovery backup lives beside its destination."""
    backup_dir = staging_dir / "backup"
    backup_dir.mkdir()
    manifest = {
        str(backup): str(destination.relative_to(output_root))
        for destination, backup in backups.items()
    }
    (backup_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True),
        encoding="utf-8",
    )


def _write_unresolved_manifest(
    staging_dir: pth.Path,
    removals: cabc.Iterable[pth.Path],
) -> None:
    """Record published files that rollback could not remove."""
    manifest = {"removals": sorted(str(destination) for destination in removals)}
    (staging_dir / "backup" / "unresolved.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True),
        encoding="utf-8",
    )


def _remove_prepared_temps(prepared: cabc.Mapping[pth.Path, pth.Path]) -> None:
    """Remove payload temporaries that were not published."""
    for temporary in prepared.values():
        with suppress(OSError):
            temporary.chmod(stat.S_IWRITE | stat.S_IREAD)
        with suppress(OSError):
            temporary.unlink(missing_ok=True)


def _discard_backups(backups: cabc.Mapping[pth.Path, pth.Path]) -> None:
    """Remove recovery backups a completed publication no longer needs."""
    for backup in backups.values():
        with suppress(OSError):
            backup.unlink(missing_ok=True)


def _collect_unlink_failure(
    destination: pth.Path,
    failures: list[OSError],
    removals: set[pth.Path],
) -> None:
    """Unlink *destination*, recording a failure and the pending removal."""
    try:
        destination.unlink(missing_ok=True)
    except OSError as exc:
        failures.append(exc)
        removals.add(destination)


def _replace_path(source: pth.Path, destination: pth.Path) -> None:
    """Replace *destination* with *source* atomically."""
    pth.Path.replace(source, destination)


def _restore_backup(
    destination: pth.Path,
    backup: pth.Path,
    failures: list[OSError],
) -> None:
    """Restore *backup* to *destination*, recording a failure instead of raising."""
    try:
        _replace_path(backup, destination)
    except OSError as exc:
        failures.append(exc)


def _undo_owned_output(
    destination: pth.Path,
    backups: cabc.Mapping[pth.Path, pth.Path],
    failures: list[OSError],
    removals: set[pth.Path],
) -> None:
    """Restore the backup or remove a published file this run still owns."""
    backup = backups.get(destination)
    if backup is None:
        _collect_unlink_failure(destination, failures, removals)
    else:
        _restore_backup(destination, backup, failures)


def _rollback_outputs(
    published: cabc.Mapping[pth.Path, _FileSignature | None],
    previous: cabc.Mapping[pth.Path, _FileSignature | None],
    backups: cabc.Mapping[pth.Path, pth.Path],
    removals: set[pth.Path],
) -> list[OSError]:
    """Restore or remove this run's files, recording any failures."""
    failures: list[OSError] = []
    for destination, signature in reversed(list(published.items())):
        try:
            current_signature = _file_signature(destination)
        except OSError as exc:
            failures.append(exc)
            continue
        if current_signature == signature:
            _undo_owned_output(destination, backups, failures, removals)
        elif current_signature == previous.get(destination):
            # The replacement never took effect, so there is nothing to undo.
            continue
        elif destination in backups:
            # Another writer owns the path; keep the backup and report it.
            msg = f"cannot establish ownership of {destination}; its backup is retained"
            failures.append(OSError(msg))
    return failures


def _missing_directories(
    directory: pth.Path,
    *,
    output_root: pth.Path,
) -> set[pth.Path]:
    """Return the ancestors of *directory* that do not exist yet."""
    missing: set[pth.Path] = set()
    current = directory
    while current != output_root and not current.exists():
        missing.add(current)
        current = current.parent
    return missing


def _remove_created_directories(directories: cabc.Iterable[pth.Path]) -> None:
    """Remove *directories*, deepest first, when they are empty."""
    for directory in sorted(
        directories,
        key=lambda path: len(path.parts),
        reverse=True,
    ):
        try:
            directory.rmdir()
        except OSError:
            continue


def _recover_publication(
    progress: _PublishProgress,
    *,
    staging_dir: pth.Path,
    cause: BaseException,
) -> None:
    """Roll back publication, retaining staging when recovery is incomplete."""
    removals: set[pth.Path] = set()
    try:
        failures = _rollback_outputs(
            progress.published,
            progress.previous,
            progress.backups,
            removals,
        )
    except BaseException:  # ruff: ignore[blind-except] - interruptions must retain staging.
        raise RollbackIncompleteError(staging_dir) from cause
    _remove_prepared_temps(progress.prepared)
    if failures:
        if removals:
            with suppress(OSError):
                _write_unresolved_manifest(staging_dir, removals)
        raise RollbackIncompleteError(staging_dir) from cause
    _discard_backups(progress.backups)
    _remove_created_directories(progress.created)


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
    _write_backup_manifest(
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
    temporary = progress.prepared[destination]
    progress.previous[destination] = _file_signature(destination)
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
        _recover_publication(progress, staging_dir=staging_dir, cause=exc)
        raise
    _discard_backups(progress.backups)
