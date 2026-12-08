"""Durability tests for benchmark artefact publication.

These cases pin the directory syncs that make replacements, rollback, and the
recovery manifest durable, including the retention of staging when a rollback
sync fails.
"""

from __future__ import annotations

import json
import typing as typ

import pytest

from benchmarks._archive_manifests import (
    write_backup_manifest as _real_write_backup_manifest,
)
from benchmarks._archive_publication import (
    RollbackIncompleteError,
)
from benchmarks._archive_publication import (
    _replace_path as _real_replace_path,
)
from benchmarks._artefact_archive import extract_artefact_archive
from cuprum.unittests._artefact_archive_support import (
    archive_limits as _limits,
)
from cuprum.unittests._artefact_archive_support import (
    zip_bytes as _zip_bytes,
)

if typ.TYPE_CHECKING:
    import collections.abc as cabc
    import pathlib as pth


def _two_member_archive() -> bytes:
    """Return an archive with two baseline members."""
    return _zip_bytes({
        "a.json": b'{"new": true}',
        "b.json": b'{"second": true}',
    })


def _failing_replace() -> cabc.Callable[[pth.Path, pth.Path], None]:
    """Return a replacement that fails the second publication."""

    def replace(source: pth.Path, destination: pth.Path) -> None:
        """Fail b.json so rollback starts."""
        if destination.name == "b.json":
            msg = "publication failed"
            raise OSError(msg)
        _real_replace_path(source, destination)

    return replace


def test_rollback_syncs_each_changed_directory(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pth.Path,
) -> None:
    """A completed rollback syncs the directory it restored."""
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    existing = output_dir / "a.json"
    existing.write_text("keep", encoding="utf-8")
    synced: list[pth.Path] = []

    def record_sync(directory: pth.Path) -> None:
        """Record the directory that would be synced."""
        synced.append(directory.resolve())

    monkeypatch.setattr(
        "benchmarks._archive_publication._sync_directory",
        record_sync,
    )
    monkeypatch.setattr(
        "benchmarks._archive_publication._replace_path",
        _failing_replace(),
    )

    with pytest.raises(OSError, match="publication failed"):
        extract_artefact_archive(
            archive_bytes=_two_member_archive(),
            output_dir=output_dir,
            limits=_limits(),
        )

    assert existing.read_text(encoding="utf-8") == "keep", (
        "the rollback must restore the original destination"
    )
    assert output_dir.resolve() in synced, (
        "rollback must sync the directory whose entries it changed"
    )


def test_rollback_sync_failure_retains_staging(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pth.Path,
) -> None:
    """A rollback sync failure retains staging and reports the output."""
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    existing = output_dir / "a.json"
    existing.write_text("keep", encoding="utf-8")

    def fail_sync(_directory: pth.Path) -> None:
        """Fail the rollback directory sync."""
        msg = "sync failed"
        raise OSError(msg)

    monkeypatch.setattr(
        "benchmarks._archive_publication._sync_directory",
        fail_sync,
    )
    monkeypatch.setattr(
        "benchmarks._archive_publication._replace_path",
        _failing_replace(),
    )

    with pytest.raises(RollbackIncompleteError, match="rollback incomplete"):
        extract_artefact_archive(
            archive_bytes=_two_member_archive(),
            output_dir=output_dir,
            limits=_limits(),
        )

    staging_dirs = list(output_dir.glob(".artefact-*"))
    assert len(staging_dirs) == 1, "the staging directory must be retained"
    unresolved = json.loads(
        (staging_dirs[0] / "backup" / "unresolved.json").read_text(encoding="utf-8")
    )
    assert unresolved["pending"] == [str(output_dir / "a.json")], (
        "the output whose rollback sync failed must be reported as pending"
    )
    assert existing.read_text(encoding="utf-8") == "keep", (
        "the content must be restored even when the sync fails"
    )


def test_backup_directories_are_synced_before_the_manifest(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pth.Path,
) -> None:
    """A backup's directory entry is durable before the manifest claims it."""
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    (output_dir / "a.json").write_text("keep", encoding="utf-8")
    events: list[tuple[str, pth.Path | None]] = []

    def record_sync(directory: pth.Path) -> None:
        """Record the directory that would be synced."""
        events.append(("sync", directory.resolve()))

    def record_manifest(
        backups: cabc.Mapping[pth.Path, pth.Path],
        *,
        staging_dir: pth.Path,
        output_root: pth.Path,
    ) -> None:
        """Record the manifest write and delegate to the real writer."""
        events.append(("manifest", None))
        _real_write_backup_manifest(
            backups,
            staging_dir=staging_dir,
            output_root=output_root,
        )

    monkeypatch.setattr(
        "benchmarks._archive_preparation._sync_directory",
        record_sync,
    )
    monkeypatch.setattr(
        "benchmarks._archive_preparation.write_backup_manifest",
        record_manifest,
    )

    extract_artefact_archive(
        archive_bytes=_two_member_archive(),
        output_dir=output_dir,
        limits=_limits(),
    )

    first_manifest = next(
        index for index, event in enumerate(events) if event[0] == "manifest"
    )
    assert ("sync", output_dir.resolve()) in events[:first_manifest], (
        "the backup directory must be synced before the manifest is written"
    )
