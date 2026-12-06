"""Cleanup helpers for staged benchmark artefact publication.

These helpers remove payload temporaries, destination-local backups, and the
directories that publication created when a run fails or completes.
"""

from __future__ import annotations

import logging
import typing as typ
from contextlib import suppress

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib as pth

_LOGGER = logging.getLogger(__name__)


def remove_prepared_temps(prepared: cabc.Mapping[pth.Path, pth.Path]) -> None:
    """Remove payload temporaries that were not published.

    Parameters
    ----------
    prepared : collections.abc.Mapping[pathlib.Path, pathlib.Path]
        Destinations mapped to their prepared payload temporaries. Removal
        failures are ignored.
    """
    for temporary in prepared.values():
        with suppress(OSError):
            temporary.chmod(0o600)
        with suppress(OSError):
            temporary.unlink(missing_ok=True)


def _remove_backup(backup: pth.Path) -> bool:
    """Remove *backup*, clearing a read-only copy but never a hard link."""
    try:
        backup.unlink(missing_ok=True)
    except OSError:
        try:
            if backup.stat().st_nlink > 1:
                return False
            backup.chmod(0o600)
            backup.unlink(missing_ok=True)
        except OSError:
            return False
    return True


def discard_backups(backups: cabc.Mapping[pth.Path, pth.Path]) -> None:
    """Remove recovery backups, reporting any that remain.

    Parameters
    ----------
    backups : collections.abc.Mapping[pathlib.Path, pathlib.Path]
        Destinations mapped to their recovery backups. A backup that cannot
        be removed is reported through the module logger.
    """
    for backup in backups.values():
        if not _remove_backup(backup):
            _LOGGER.warning("cannot remove recovery backup %s", backup)


def missing_directories(
    directory: pth.Path,
    *,
    output_root: pth.Path,
) -> set[pth.Path]:
    """Return the ancestors of *directory* that do not exist yet.

    Parameters
    ----------
    directory : pathlib.Path
        Deepest directory whose ancestors are checked.
    output_root : pathlib.Path
        Resolved root that bounds the ancestor search.

    Returns
    -------
    set[pathlib.Path]
        Missing ancestor directories.
    """
    missing: set[pth.Path] = set()
    current = directory
    while current != output_root and not current.exists():
        missing.add(current)
        current = current.parent
    return missing


def remove_created_directories(directories: cabc.Iterable[pth.Path]) -> None:
    """Remove *directories*, deepest first, when they are empty.

    Parameters
    ----------
    directories : collections.abc.Iterable[pathlib.Path]
        Directories created by publication. Non-empty or unremovable
        directories are ignored.
    """
    for directory in sorted(
        directories,
        key=lambda path: len(path.parts),
        reverse=True,
    ):
        with suppress(OSError):
            directory.rmdir()
