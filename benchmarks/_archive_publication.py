"""Publication and rollback for staged benchmark artefact outputs.

Staged members are published only after every archive member has been
validated. Existing destinations are hard-linked into a backup directory,
publication replaces them atomically, and a failure restores the backups. If a
restore fails, the staging directory is retained so the backups and their
manifest remain recoverable.
"""

from __future__ import annotations

import json
import os
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib as pth


class _RollbackIncompleteError(RuntimeError):
    """Publication rollback could not restore every destination."""

    def __init__(self, staging_dir: pth.Path) -> None:
        """Record the staging directory holding the retained backups."""
        self.staging_dir = staging_dir
        manifest = staging_dir / "backup" / "manifest.json"
        super().__init__(
            f"rollback incomplete; backups and manifest retained in "
            f"{staging_dir} (see {manifest})"
        )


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
    output_root: pth.Path,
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
    manifest = {
        backup.name: str(destination.relative_to(output_root))
        for destination, backup in backups.items()
    }
    (backup_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True),
        encoding="utf-8",
    )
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


type _FileSignature = tuple[int, int, int]


def _file_signature(path: pth.Path) -> _FileSignature | None:
    """Return a stable identity for *path*, or ``None`` when it is absent."""
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    return (stat.st_ino, stat.st_size, stat.st_mtime_ns)


def _rollback_outputs(
    published: cabc.Mapping[pth.Path, _FileSignature | None],
    backups: cabc.Mapping[pth.Path, pth.Path],
) -> list[OSError]:
    """Remove this run's files, restore backups, and return any failures."""
    failures: list[OSError] = []
    for destination, signature in reversed(list(published.items())):
        try:
            current_signature = _file_signature(destination)
        except OSError as exc:
            failures.append(exc)
            continue
        if current_signature != signature:
            msg = f"{destination} changed during publication"
            failures.append(OSError(msg))
            continue
        if destination in backups:
            _restore_backup(destination, backups[destination], failures)
        else:
            _collect_unlink_failure(destination, failures)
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


def _publish_staged_outputs(
    outputs: cabc.Mapping[pth.Path, pth.Path],
    *,
    staging_dir: pth.Path,
    output_root: pth.Path,
) -> None:
    """Replace each destination, rolling back if publication fails."""
    backups = _backup_existing_outputs(
        outputs,
        staging_dir=staging_dir,
        output_root=output_root,
    )
    published: dict[pth.Path, _FileSignature | None] = {}
    created: set[pth.Path] = set()
    try:
        for destination, staged in outputs.items():
            created.update(
                _missing_directories(destination.parent, output_root=output_root)
            )
            destination.parent.mkdir(parents=True, exist_ok=True)
            signature = _file_signature(staged)
            staged.replace(destination)
            published[destination] = signature
    except OSError as exc:
        failures = _rollback_outputs(published, backups)
        _remove_created_directories(created)
        if failures:
            raise _RollbackIncompleteError(staging_dir) from exc
        raise
