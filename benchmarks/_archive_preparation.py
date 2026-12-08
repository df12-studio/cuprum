"""Destination-local preparation for benchmark artefact publication.

Payloads and backups are prepared beside each destination so a later atomic
rename stays on the destination's filesystem. Preparation records every
temporary and created directory before a failure can strand it, which lets
the publication transaction clean up without guessing.
"""

from __future__ import annotations

import os
import secrets
import shutil
import stat
import typing as typ
from contextlib import suppress

from benchmarks._archive_cleanup import missing_directories
from benchmarks._archive_manifests import write_backup_manifest
from benchmarks._archive_state import (
    _existing_mode,
    _file_signature,
    _PublishProgress,
)

_COPY_CHUNK_BYTES = 64 * 1024
_TEMP_ATTEMPTS = 8

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib as pth


def _require_file_destination(destination: pth.Path) -> None:
    """Reject an existing destination that is not a regular file."""
    try:
        mode = destination.stat().st_mode
    except FileNotFoundError:
        return
    if not stat.S_ISREG(mode):
        msg = f"extraction destination is not a regular file: {destination}"
        raise ValueError(msg)


def _open_exclusive(path: pth.Path) -> typ.IO[bytes]:
    """Create *path* exclusively with owner-only permissions.

    A failure after creation removes the file, so a caller never has to
    record a partial temporary before the sink is usable.

    Returns
    -------
    typing.IO[bytes]
        The binary sink for the newly created file.
    """
    descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        return os.fdopen(descriptor, "wb")
    except BaseException:
        with suppress(OSError):
            os.close(descriptor)
        with suppress(OSError):
            path.unlink(missing_ok=True)
        raise


def _copy_destination(destination: pth.Path, backup: pth.Path) -> None:
    """Copy *destination* to *backup* with bounded memory and metadata."""
    try:
        with _open_exclusive(backup) as sink, destination.open("rb") as source:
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
    # TODO(#787): reject a destination whose parent now resolves outside root.
    progress.expected[destination] = _file_signature(destination)
    temporary = _sibling_path(destination, ".payload")
    try:
        # A new destination keeps the staged payload's umask-derived mode; an
        # existing destination keeps the permissions it already had.
        mode = _existing_mode(destination)
        if mode is None:
            mode = stat.S_IMODE(staged.stat().st_mode)
        # Record the temporary only once it exists; `_open_exclusive` removes
        # its own partial file if the binary sink cannot be opened.
        sink = _open_exclusive(temporary)
        progress.prepared[destination] = temporary
        with sink, staged.open("rb") as source:
            shutil.copyfileobj(source, sink, length=_COPY_CHUNK_BYTES)
            sink.flush()
            os.fsync(sink.fileno())
        temporary.chmod(mode)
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
