"""Regression tests for benchmark artefact publication recovery.

These cases pin the manifests retained when rollback cannot remove or inspect
a published output, the failure behaviour of the unresolved manifest, the
reporting of leftover backups, and the manifest refreshed after a partial
restore.
"""

from __future__ import annotations

import json
import logging
import pathlib as pth

import pytest

from benchmarks._archive_publication import (
    RollbackIncompleteError,
)
from benchmarks._archive_publication import (
    _file_signature as _real_file_signature,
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


def test_unremovable_new_output_is_recorded(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pth.Path,
) -> None:
    """A published file that rollback cannot unlink is recorded for removal."""
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    archive_bytes = _zip_bytes({
        "a.json": b'{"new": true}',
        "b.json": b'{"second": true}',
    })
    real_unlink = pth.Path.unlink

    def fail_unlink(self: pth.Path, *, missing_ok: bool = False) -> None:
        """Refuse to remove the published new output."""
        if self.name == "a.json":
            msg = "cannot remove"
            raise OSError(msg)
        real_unlink(self, missing_ok=missing_ok)

    def flaky_replace(source: pth.Path, destination: pth.Path) -> None:
        """Fail the second publication so rollback starts."""
        if destination.name == "b.json":
            msg = "publication failed"
            raise OSError(msg)
        _real_replace_path(source, destination)

    monkeypatch.setattr(pth.Path, "unlink", fail_unlink)
    monkeypatch.setattr(
        "benchmarks._archive_publication._replace_path",
        flaky_replace,
    )

    with pytest.raises(RollbackIncompleteError, match="rollback incomplete"):
        extract_artefact_archive(
            archive_bytes=archive_bytes,
            output_dir=output_dir,
            limits=_limits(),
        )

    staging_dirs = list(output_dir.glob(".artefact-*"))
    assert len(staging_dirs) == 1, "the staging directory must be retained"
    unresolved = json.loads(
        (staging_dirs[0] / "backup" / "unresolved.json").read_text(encoding="utf-8")
    )
    assert unresolved == {
        "removals": [str(output_dir / "a.json")],
        "unknown": [],
    }, "the manifest must name the published file that still needs removal"
    assert (output_dir / "a.json").exists(), "the unremovable output must remain"


def test_unresolved_manifest_failure_still_retains_staging(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pth.Path,
) -> None:
    """A manifest write failure still raises the incomplete-rollback error."""
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    archive_bytes = _zip_bytes({
        "a.json": b'{"new": true}',
        "b.json": b'{"second": true}',
    })
    real_unlink = pth.Path.unlink

    def fail_unlink(self: pth.Path, *, missing_ok: bool = False) -> None:
        """Refuse to remove the published new output."""
        if self.name == "a.json":
            msg = "cannot remove"
            raise OSError(msg)
        real_unlink(self, missing_ok=missing_ok)

    def flaky_replace(source: pth.Path, destination: pth.Path) -> None:
        """Fail the second publication so rollback starts."""
        if destination.name == "b.json":
            msg = "publication failed"
            raise OSError(msg)
        _real_replace_path(source, destination)

    def fail_manifest(*_args: object, **_kwargs: object) -> None:
        """Fail the unresolved manifest write."""
        msg = "no space left"
        raise OSError(msg)

    monkeypatch.setattr(pth.Path, "unlink", fail_unlink)
    monkeypatch.setattr(
        "benchmarks._archive_publication._replace_path",
        flaky_replace,
    )
    monkeypatch.setattr(
        "benchmarks._archive_publication.write_unresolved_manifest",
        fail_manifest,
    )

    with pytest.raises(RollbackIncompleteError, match="rollback incomplete"):
        extract_artefact_archive(
            archive_bytes=archive_bytes,
            output_dir=output_dir,
            limits=_limits(),
        )

    staging_dirs = list(output_dir.glob(".artefact-*"))
    assert len(staging_dirs) == 1, "the staging directory must be retained"
    assert (staging_dirs[0] / "backup" / "manifest.json").exists(), (
        "the backup manifest must survive a removals-manifest failure"
    )


def test_unknown_destination_ownership_is_recorded(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pth.Path,
) -> None:
    """A destination that cannot be inspected is recorded for the operator."""
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    archive_bytes = _zip_bytes({
        "a.json": b'{"new": true}',
        "b.json": b'{"second": true}',
    })
    state = {"rollback": False}
    published = output_dir / "a.json"

    def flaky_signature(
        path: pth.Path,
        *,
        follow_symlinks: bool = True,
    ) -> tuple[int, int, int] | None:
        """Fail when inspecting the published output during rollback."""
        if path == published and state["rollback"]:
            msg = "signature unavailable"
            raise OSError(msg)
        return _real_file_signature(path, follow_symlinks=follow_symlinks)

    def flaky_replace(source: pth.Path, destination: pth.Path) -> None:
        """Fail the second publication so rollback starts."""
        if destination.name == "b.json":
            state["rollback"] = True
            msg = "publication failed"
            raise OSError(msg)
        _real_replace_path(source, destination)

    monkeypatch.setattr(
        "benchmarks._archive_publication._file_signature",
        flaky_signature,
    )
    monkeypatch.setattr(
        "benchmarks._archive_publication._replace_path",
        flaky_replace,
    )

    with pytest.raises(RollbackIncompleteError, match="rollback incomplete"):
        extract_artefact_archive(
            archive_bytes=archive_bytes,
            output_dir=output_dir,
            limits=_limits(),
        )

    staging_dirs = list(output_dir.glob(".artefact-*"))
    assert len(staging_dirs) == 1, "the staging directory must be retained"
    unresolved = json.loads(
        (staging_dirs[0] / "backup" / "unresolved.json").read_text(encoding="utf-8")
    )
    assert unresolved == {"removals": [], "unknown": [str(published)]}, (
        "the manifest must record the uninspectable destination"
    )


def test_leftover_backup_is_reported(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pth.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A backup that cannot be removed after publication is reported."""
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    existing = output_dir / "a.json"
    existing.write_text("keep", encoding="utf-8")
    real_unlink = pth.Path.unlink

    def fail_backup_unlink(self: pth.Path, *, missing_ok: bool = False) -> None:
        """Refuse to remove a recovery backup."""
        if ".backup" in self.name:
            msg = "busy"
            raise OSError(msg)
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(pth.Path, "unlink", fail_backup_unlink)

    with caplog.at_level(logging.WARNING):
        extract_artefact_archive(
            archive_bytes=_zip_bytes({"a.json": b'{"new": true}'}),
            output_dir=output_dir,
            limits=_limits(),
        )

    assert existing.read_text(encoding="utf-8") == '{"new": true}', (
        "publication should succeed despite the leftover backup"
    )
    assert any(
        "cannot remove recovery backup" in record.message for record in caplog.records
    ), "the leftover backup should be reported"


def test_partial_restore_manifest_lists_only_remaining_backups(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pth.Path,
) -> None:
    """A consumed backup is removed from the retained manifest."""
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    for name in ("a.json", "b.json", "c.json"):
        (output_dir / name).write_text("keep", encoding="utf-8")
    archive_bytes = _zip_bytes({
        "a.json": b'{"a": true}',
        "b.json": b'{"b": true}',
        "c.json": b'{"c": true}',
    })

    def flaky_replace(source: pth.Path, destination: pth.Path) -> None:
        """Fail c.json publication and the a.json backup restore."""
        if destination.name == "c.json":
            msg = "publication failed"
            raise OSError(msg)
        if ".backup" in source.name and destination.name == "a.json":
            msg = "restore failed"
            raise OSError(msg)
        _real_replace_path(source, destination)

    monkeypatch.setattr(
        "benchmarks._archive_publication._replace_path",
        flaky_replace,
    )

    with pytest.raises(RollbackIncompleteError, match="rollback incomplete"):
        extract_artefact_archive(
            archive_bytes=archive_bytes,
            output_dir=output_dir,
            limits=_limits(),
        )

    staging_dirs = list(output_dir.glob(".artefact-*"))
    assert len(staging_dirs) == 1, "the staging directory must be retained"
    manifest = json.loads(
        (staging_dirs[0] / "backup" / "manifest.json").read_text(encoding="utf-8")
    )
    destinations = set(manifest.values())
    assert "a.json" in destinations, "the failed restore's backup must remain"
    assert "b.json" not in destinations, "the consumed backup must be removed"
