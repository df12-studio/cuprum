"""Publication and rollback for staged benchmark artefact outputs.

Staged members are published only after every archive member has been
validated. Existing destinations are hard-linked, or copied where hard links
are unsupported, into a backup directory; publication replaces them
atomically, and a failure restores the backups. If a restore fails, the
staging directory is retained so the backups and their manifest remain
recoverable.
"""

from __future__ import annotations

import dataclasses as dc
import hashlib
import json
import os
import pathlib as pth
import shutil
import stat
import tempfile
import typing as typ
from contextlib import contextmanager, suppress

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows has no fcntl
    fcntl = None

try:
    import msvcrt
except ImportError:  # pragma: no cover - POSIX has no msvcrt
    msvcrt = None

_COPY_CHUNK_BYTES = 64 * 1024

if typ.TYPE_CHECKING:
    import collections.abc as cabc

    class _FlockModule(typ.Protocol):
        """Minimal structural type for the ``fcntl`` lock API."""

        LOCK_EX: int
        LOCK_NB: int
        LOCK_UN: int

        def flock(self, fd: int, operation: int) -> None:
            """Apply an advisory lock operation to *fd*."""

    class _MsvcrtModule(typ.Protocol):
        """Minimal structural type for the ``msvcrt`` lock API."""

        LK_NBLCK: int
        LK_UNLCK: int

        def locking(self, fd: int, mode: int, nbytes: int) -> None:
            """Lock or unlock *nbytes* from *fd*'s current position."""


class RollbackIncompleteError(RuntimeError):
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


@contextmanager
def _posix_output_lock(output_root: pth.Path) -> cabc.Iterator[None]:
    """Hold an advisory lock on the output directory itself."""
    lock_module = typ.cast("_FlockModule", fcntl)
    directory_fd = os.open(output_root, os.O_RDONLY)
    try:
        try:
            lock_module.flock(
                directory_fd,
                lock_module.LOCK_EX | lock_module.LOCK_NB,
            )
        except BlockingIOError as exc:
            msg = f"another extraction is publishing into {output_root}"
            raise ValueError(msg) from exc
        try:
            yield
        finally:
            with suppress(OSError):
                lock_module.flock(directory_fd, lock_module.LOCK_UN)
    finally:
        os.close(directory_fd)


def _windows_lock_path(output_root: pth.Path) -> pth.Path:
    """Return a stable lock path outside the output namespace."""
    digest = hashlib.sha256(str(output_root).encode("utf-8")).hexdigest()
    return pth.Path(tempfile.gettempdir()) / f"cuprum-artefact-{digest}.lock"


@contextmanager
def _windows_output_lock(output_root: pth.Path) -> cabc.Iterator[None]:
    """Hold an OS-managed byte-range lock for publication on Windows."""
    lock_module = typ.cast("_MsvcrtModule", msvcrt)
    lock_fd = os.open(_windows_lock_path(output_root), os.O_CREAT | os.O_RDWR)
    try:
        if os.fstat(lock_fd).st_size == 0:
            os.write(lock_fd, b"\0")
        os.lseek(lock_fd, 0, os.SEEK_SET)
        try:
            lock_module.locking(lock_fd, lock_module.LK_NBLCK, 1)
        except OSError as exc:
            msg = f"another extraction is publishing into {output_root}"
            raise ValueError(msg) from exc
        try:
            yield
        finally:
            with suppress(OSError):
                lock_module.locking(lock_fd, lock_module.LK_UNLCK, 1)
    finally:
        os.close(lock_fd)


@contextmanager
def exclusive_output_lock(output_root: pth.Path) -> cabc.Iterator[None]:
    """Hold an exclusive lock for publication into *output_root*.

    Parameters
    ----------
    output_root : pathlib.Path
        Resolved output directory whose publication is serialized.

    Yields
    ------
    None
        While the exclusive lock is held.

    Raises
    ------
    ValueError
        If another extraction already holds the lock.
    """  # ruff: ignore[docstring-extraneous-exception] - helper raises for the public contract.
    if fcntl is not None:
        with _posix_output_lock(output_root):
            yield
    else:  # pragma: no cover - Windows fallback
        with _windows_output_lock(output_root):
            yield


type _FileSignature = tuple[int, int, int]


@dc.dataclass(slots=True)
class _PublishProgress:
    """Track published signatures and created directories for rollback."""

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
            # The replacement never took effect, or another writer now owns
            # the path; either way this run has nothing to restore there.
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


def _publish_one_output(
    destination: pth.Path,
    staged: pth.Path,
    *,
    output_root: pth.Path,
    progress: _PublishProgress,
) -> None:
    """Publish one staged file and record what a rollback must undo."""
    progress.created.update(
        _missing_directories(destination.parent, output_root=output_root)
    )
    destination.parent.mkdir(parents=True, exist_ok=True)
    signature = _file_signature(staged)
    existing_mode = _existing_mode(destination)
    if existing_mode is not None:
        staged.chmod(existing_mode)
    progress.published[destination] = signature
    staged.replace(destination)


def _rollback_published(
    progress: _PublishProgress,
    backups: cabc.Mapping[pth.Path, pth.Path],
    *,
    staging_dir: pth.Path,
    cause: BaseException,
) -> None:
    """Undo this run, retaining staging when any destination cannot be restored."""
    try:
        failures = _rollback_outputs(progress.published, backups)
    except KeyboardInterrupt:
        raise RollbackIncompleteError(staging_dir) from cause
    _remove_created_directories(progress.created)
    if failures:
        raise RollbackIncompleteError(staging_dir) from cause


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
        Staging directory containing the payload and backup directories.
    output_root : pathlib.Path
        Resolved output directory receiving the published files.

    Raises
    ------
    OSError
        Re-raised after every published destination is rolled back.
    KeyboardInterrupt
        Re-raised after rollback completes.
    RollbackIncompleteError
        If rollback cannot restore a destination; the staging directory, its
        backups, and their manifest are retained for manual recovery.
    """  # ruff: ignore[docstring-extraneous-exception] - helpers raise these for the public contract.
    backups = _backup_existing_outputs(
        outputs,
        staging_dir=staging_dir,
        output_root=output_root,
    )
    progress = _PublishProgress()
    try:
        for destination, staged in outputs.items():
            _publish_one_output(
                destination,
                staged,
                output_root=output_root,
                progress=progress,
            )
    except (OSError, KeyboardInterrupt) as exc:
        _rollback_published(
            progress,
            backups,
            staging_dir=staging_dir,
            cause=exc,
        )
        raise
