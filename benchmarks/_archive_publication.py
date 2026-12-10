"""Publication of validated benchmark artefact members.

Members are staged inside the output directory and moved into place only after
every member has been validated. On POSIX, publication anchors each destination
to a verified directory descriptor: components are created and opened relative
to their parent, symlinked components are refused, and the final replacement
uses ``rename`` with both directory descriptors. A concurrent writer can
therefore replace an ancestor with a symlink without redirecting the write.
Platforms without ``dir_fd`` support recheck containment immediately before
creating directories and immediately before replacement, and refuse a
destination that another writer has made non-regular.
"""

from __future__ import annotations

import dataclasses as dc
import errno
import os
import stat
import typing as typ
from contextlib import contextmanager, suppress

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib as pth

_ANCHORED_OPERATIONS = (os.open, os.mkdir, os.rename, os.stat)
_ANCHORED_OPERATIONS_AVAILABLE = (
    hasattr(os, "O_DIRECTORY")
    and hasattr(os, "O_NOFOLLOW")
    and all(operation in os.supports_dir_fd for operation in _ANCHORED_OPERATIONS)
)
_NOT_A_DIRECTORY_ERRORS = frozenset({errno.ELOOP, errno.ENOTDIR})


def _directory_open_flags() -> int:
    """Return flags for opening a directory without following a symlink."""
    return os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


@contextmanager
def _open_directory(path: pth.Path) -> cabc.Iterator[int]:
    """Open *path* as a directory descriptor and close it afterwards."""
    descriptor = os.open(path, _directory_open_flags())
    try:
        yield descriptor
    finally:
        os.close(descriptor)


@contextmanager
def _open_output_root(output_root: pth.Path) -> cabc.Iterator[int]:
    """Open the resolved extraction root as a directory descriptor."""
    with _open_directory(output_root) as descriptor:
        yield descriptor


def _escape_error(destination: pth.Path) -> ValueError:
    """Build the rejection for a destination that left the output root."""
    msg = f"extraction destination escapes output directory: {destination}"
    return ValueError(msg)


def _open_child_directory(
    parent_fd: int,
    name: str,
    *,
    destination: pth.Path,
    create: bool,
) -> int:
    """Open *name* below *parent_fd*, optionally creating it first."""
    if create:
        with suppress(FileExistsError):
            os.mkdir(name, dir_fd=parent_fd)
    try:
        return os.open(name, _directory_open_flags(), dir_fd=parent_fd)
    except OSError as exc:
        if exc.errno in _NOT_A_DIRECTORY_ERRORS:
            raise _escape_error(destination) from exc
        raise


@contextmanager
def _walk_directory(
    root_fd: int,
    parts: cabc.Sequence[str],
    *,
    destination: pth.Path,
    create: bool,
) -> cabc.Iterator[int]:
    """Open the directory named by *parts* below *root_fd*, creating it if asked."""
    current = os.dup(root_fd)
    try:
        for part in parts:
            child = _open_child_directory(
                current,
                part,
                destination=destination,
                create=create,
            )
            os.close(current)
            current = child
        yield current
    finally:
        os.close(current)


def _require_regular_destination(
    destination: pth.Path,
    *,
    name: str | None = None,
    dir_fd: int | None = None,
) -> None:
    """Reject an existing destination that is not a regular file.

    The check deliberately does not follow symlinks: a link written by another
    process is a non-regular destination, and a later backup would otherwise
    read through it.

    Raises
    ------
    ValueError
        If the destination exists and is not a regular file.
    """
    target = destination if name is None else name
    try:
        mode = os.stat(target, dir_fd=dir_fd, follow_symlinks=False).st_mode
    except FileNotFoundError:
        return
    if not stat.S_ISREG(mode):
        msg = f"extraction destination is not a regular file: {destination}"
        raise ValueError(msg)


def _require_contained(destination: pth.Path, *, output_root: pth.Path) -> None:
    """Reject a destination whose parent resolves outside *output_root*."""
    parent = destination.parent.resolve()
    if parent != output_root and output_root not in parent.parents:
        msg = f"extraction destination escapes output directory: {destination}"
        raise ValueError(msg)


@dc.dataclass(frozen=True, slots=True)
class _AnchoredPublisher:
    """Replace staged files through descriptors rooted in verified trees."""

    output_root: pth.Path
    staging_root: pth.Path
    output_fd: int
    staging_fd: int

    def publish(self, outputs: cabc.Mapping[pth.Path, pth.Path]) -> None:
        """Replace every staged destination in mapping order."""
        for destination, staged in outputs.items():
            self._publish_one(destination, staged)

    def _publish_one(self, destination: pth.Path, staged: pth.Path) -> None:
        """Replace one destination through its verified parent descriptor."""
        relative = destination.relative_to(self.output_root)
        source = staged.relative_to(self.staging_root)
        try:
            with (
                _walk_directory(
                    self.staging_fd,
                    source.parts[:-1],
                    destination=destination,
                    create=False,
                ) as source_fd,
                _walk_directory(
                    self.output_fd,
                    relative.parts[:-1],
                    destination=destination,
                    create=True,
                ) as destination_fd,
            ):
                _require_regular_destination(
                    destination,
                    name=relative.parts[-1],
                    dir_fd=destination_fd,
                )
                os.rename(
                    source.parts[-1],
                    relative.parts[-1],
                    src_dir_fd=source_fd,
                    dst_dir_fd=destination_fd,
                )
        except OSError as exc:
            exc.add_note(f"while publishing {destination}")
            raise


def _publish_anchored(
    outputs: cabc.Mapping[pth.Path, pth.Path],
    *,
    output_root: pth.Path,
    staging_root: pth.Path,
) -> None:
    """Publish members using directory descriptors for both rename sides."""
    with (
        _open_output_root(output_root) as output_fd,
        _open_directory(staging_root) as staging_fd,
    ):
        _AnchoredPublisher(
            output_root=output_root,
            staging_root=staging_root,
            output_fd=output_fd,
            staging_fd=staging_fd,
        ).publish(outputs)


def _create_parent_directory(destination: pth.Path) -> None:
    """Create the destination's parent directory."""
    destination.parent.mkdir(parents=True, exist_ok=True)


def _publish_with_path_checks(
    outputs: cabc.Mapping[pth.Path, pth.Path],
    *,
    output_root: pth.Path,
) -> None:
    """Publish members where directory descriptors are unavailable."""
    for destination, staged in outputs.items():
        _require_contained(destination, output_root=output_root)
        _create_parent_directory(destination)
        _require_contained(destination, output_root=output_root)
        _require_regular_destination(destination)
        try:
            staged.replace(destination)
        except OSError as exc:
            exc.add_note(f"while publishing {destination}")
            raise


def publish_staged_outputs(
    outputs: cabc.Mapping[pth.Path, pth.Path],
    *,
    output_root: pth.Path,
    staging_root: pth.Path,
) -> None:
    """Move validated staged members to their destinations.

    Existing regular destinations are replaced. A destination that another
    process has made a symlink, FIFO, socket, device, or directory is rejected
    before any backup or replacement could read through it. A failure while
    moving can leave a mixed output set; transactional publication is tracked
    in issue #785.

    Parameters
    ----------
    outputs : collections.abc.Mapping[pathlib.Path, pathlib.Path]
        Staged payload paths keyed by their final destinations.
    output_root : pathlib.Path
        Resolved extraction root that bounds every destination.
    staging_root : pathlib.Path
        Directory holding the staged payload paths.

    Raises
    ------
    ValueError
        If a destination escapes *output_root* or is not a regular file.
    OSError
        If a directory or the final replacement cannot be created. The
        affected destination is attached as a note.
    """  # ruff: ignore[docstring-extraneous-exception] - callers surface these errors.
    if _ANCHORED_OPERATIONS_AVAILABLE:
        _publish_anchored(
            outputs,
            output_root=output_root,
            staging_root=staging_root,
        )
        return
    _publish_with_path_checks(outputs, output_root=output_root)
