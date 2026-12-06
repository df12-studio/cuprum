"""Recovery manifests for staged benchmark artefact publication.

The backup manifest maps each destination-local backup to its output-relative
destination. When rollback is incomplete, an unresolved manifest records the
published files that could not be removed and the destinations whose
ownership could not be inspected.
"""

from __future__ import annotations

import json
import typing as typ

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib as pth


def write_backup_manifest(
    backups: cabc.Mapping[pth.Path, pth.Path],
    *,
    staging_dir: pth.Path,
    output_root: pth.Path,
) -> None:
    """Record where each recovery backup lives beside its destination.

    Parameters
    ----------
    backups : collections.abc.Mapping[pathlib.Path, pathlib.Path]
        Destination paths mapped to their destination-local backups.
    staging_dir : pathlib.Path
        Staging directory that receives ``backup/manifest.json``.
    output_root : pathlib.Path
        Resolved output directory; destinations are recorded relative to it.

    Raises
    ------
    OSError
        If the backup directory or manifest cannot be written.
    """  # ruff: ignore[docstring-extraneous-exception] - write_text raises OSError.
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


def update_backup_manifest(
    backups: cabc.Mapping[pth.Path, pth.Path],
    *,
    staging_dir: pth.Path,
    output_root: pth.Path,
) -> None:
    """Rewrite the backup manifest to list only the backups that remain."""
    manifest = {
        str(backup): str(destination.relative_to(output_root))
        for destination, backup in backups.items()
    }
    (staging_dir / "backup" / "manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True),
        encoding="utf-8",
    )


def write_unresolved_manifest(
    staging_dir: pth.Path,
    *,
    removals: cabc.Iterable[pth.Path],
    unknown: cabc.Iterable[pth.Path],
) -> None:
    """Record published files rollback could not remove or inspect.

    Parameters
    ----------
    staging_dir : pathlib.Path
        Staging directory whose ``backup`` directory must already exist.
    removals : collections.abc.Iterable[pathlib.Path]
        Published files that could not be removed.
    unknown : collections.abc.Iterable[pathlib.Path]
        Destinations whose ownership could not be inspected.

    Raises
    ------
    OSError
        If the manifest cannot be written.
    """  # ruff: ignore[docstring-extraneous-exception] - write_text raises OSError.
    manifest = {
        "removals": sorted(str(destination) for destination in removals),
        "unknown": sorted(str(destination) for destination in unknown),
    }
    (staging_dir / "backup" / "unresolved.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True),
        encoding="utf-8",
    )
