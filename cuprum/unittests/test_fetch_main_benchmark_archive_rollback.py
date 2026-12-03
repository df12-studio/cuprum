"""Regression tests for benchmark artefact rollback and interruption.

These cases pin backup retention when a restore fails, foreign-writer
preservation, created-directory cleanup, Ctrl+C handling, and the metadata
restored from a copied backup.
"""

from __future__ import annotations

import json
import pathlib as pth
import stat
import sys

import pytest

from benchmarks._archive_publication import _file_signature as _real_file_signature
from benchmarks._artefact_archive import extract_artefact_archive
from cuprum.unittests._artefact_archive_support import (
    archive_limits as _limits,
)
from cuprum.unittests._artefact_archive_support import (
    zip_bytes as _zip_bytes,
)


def test_rollback_failure_retains_recovery_backups(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pth.Path,
) -> None:
    """A failed restore leaves the hard-linked backup recoverable in staging."""
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    existing = output_dir / "a.json"
    existing.write_text("keep", encoding="utf-8")
    archive_bytes = _zip_bytes({
        "a.json": b'{"new": true}',
        "b.json": b'{"second": true}',
    })
    real_replace = pth.Path.replace

    def flaky_replace(self: pth.Path, target: pth.Path) -> pth.Path:
        """Fail the second publication and the later backup restore."""
        if self.name == "b.json":
            msg = "publication failed"
            raise OSError(msg)
        if self.name == "backup-0":
            msg = "restore failed"
            raise OSError(msg)
        return real_replace(self, target)

    monkeypatch.setattr(pth.Path, "replace", flaky_replace)

    with pytest.raises(RuntimeError, match="rollback incomplete"):
        extract_artefact_archive(
            archive_bytes=archive_bytes,
            output_dir=output_dir,
            limits=_limits(),
        )

    staging_dirs = list(output_dir.glob(".artefact-*"))
    assert len(staging_dirs) == 1, "the staging directory must be retained"
    backup = staging_dirs[0] / "backup" / "backup-0"
    assert backup.read_text(encoding="utf-8") == "keep", (
        "the backup must remain recoverable after a failed restore"
    )
    manifest = json.loads(
        (staging_dirs[0] / "backup" / "manifest.json").read_text(encoding="utf-8")
    )
    assert manifest == {"backup-0": "a.json"}, (
        "the retained manifest must map the backup to its destination"
    )


def test_rollback_preserves_a_destination_changed_by_another_writer(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pth.Path,
) -> None:
    """Rollback must not overwrite a file another writer changed."""
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    existing = output_dir / "a.json"
    existing.write_text("keep", encoding="utf-8")
    archive_bytes = _zip_bytes({
        "a.json": b'{"new": true}',
        "b.json": b'{"second": true}',
    })
    real_replace = pth.Path.replace

    def flaky_replace(self: pth.Path, target: pth.Path) -> pth.Path:
        """Let a second writer replace a.json, then fail b.json."""
        if self.name == "b.json":
            existing.write_text("newer", encoding="utf-8")
            msg = "publication failed"
            raise OSError(msg)
        return real_replace(self, target)

    monkeypatch.setattr(pth.Path, "replace", flaky_replace)

    with pytest.raises(OSError, match="publication failed"):
        extract_artefact_archive(
            archive_bytes=archive_bytes,
            output_dir=output_dir,
            limits=_limits(),
        )

    assert existing.read_text(encoding="utf-8") == "newer", (
        "rollback must preserve a destination changed by another writer"
    )
    assert not list(output_dir.glob(".artefact-*")), (
        "rollback should complete without retaining staging"
    )


def test_publication_failure_removes_created_directories(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pth.Path,
) -> None:
    """A failed publication removes directories it created."""
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    archive_bytes = _zip_bytes({
        "nested/child.json": b'{"child": true}',
        "b.json": b'{"second": true}',
    })
    real_replace = pth.Path.replace

    def flaky_replace(self: pth.Path, target: pth.Path) -> pth.Path:
        """Fail the second publication after the first creates a directory."""
        if self.name == "b.json":
            msg = "publication failed"
            raise OSError(msg)
        return real_replace(self, target)

    monkeypatch.setattr(pth.Path, "replace", flaky_replace)

    with pytest.raises(OSError, match="publication failed"):
        extract_artefact_archive(
            archive_bytes=archive_bytes,
            output_dir=output_dir,
            limits=_limits(),
        )

    assert not (output_dir / "nested").exists(), (
        "the directory created during publication must be removed"
    )
    assert not list(output_dir.iterdir()), "no output should remain"


def test_rollback_signature_failure_retains_backups(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pth.Path,
) -> None:
    """A rollback inspection failure keeps the hard-linked backups."""
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    existing = output_dir / "a.json"
    existing.write_text("keep", encoding="utf-8")
    real_replace = pth.Path.replace

    def flaky_signature(path: pth.Path) -> tuple[int, int, int] | None:
        """Fail when inspecting the published destination during rollback."""
        if path == existing:
            msg = "signature unavailable"
            raise OSError(msg)
        return _real_file_signature(path)

    def flaky_replace(self: pth.Path, target: pth.Path) -> pth.Path:
        """Fail the second publication."""
        if self.name == "b.json":
            msg = "publication failed"
            raise OSError(msg)
        return real_replace(self, target)

    monkeypatch.setattr(
        "benchmarks._archive_publication._file_signature",
        flaky_signature,
    )
    monkeypatch.setattr(pth.Path, "replace", flaky_replace)

    with pytest.raises(RuntimeError, match="rollback incomplete"):
        extract_artefact_archive(
            archive_bytes=_zip_bytes({
                "a.json": b'{"new": true}',
                "b.json": b"{}",
            }),
            output_dir=output_dir,
            limits=_limits(),
        )

    staging_dirs = list(output_dir.glob(".artefact-*"))
    assert len(staging_dirs) == 1, "the staging directory must be retained"
    backup = staging_dirs[0] / "backup" / "backup-0"
    assert backup.read_text(encoding="utf-8") == "keep", (
        "the backup must remain recoverable after an inspection failure"
    )


def test_keyboard_interrupt_rolls_back_publication(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pth.Path,
) -> None:
    """A Ctrl+C during publication restores the earlier destinations."""
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    existing = output_dir / "a.json"
    existing.write_text("keep", encoding="utf-8")
    archive_bytes = _zip_bytes({
        "a.json": b'{"new": true}',
        "b.json": b'{"second": true}',
    })
    real_replace = pth.Path.replace

    def interrupted_replace(self: pth.Path, target: pth.Path) -> pth.Path:
        """Interrupt the second publication."""
        if self.name == "b.json":
            raise KeyboardInterrupt
        return real_replace(self, target)

    monkeypatch.setattr(pth.Path, "replace", interrupted_replace)

    with pytest.raises(KeyboardInterrupt):
        extract_artefact_archive(
            archive_bytes=archive_bytes,
            output_dir=output_dir,
            limits=_limits(),
        )

    assert existing.read_text(encoding="utf-8") == "keep", (
        "the interrupted publication should restore the earlier destination"
    )
    assert not list(output_dir.glob(".artefact-*")), (
        "a completed rollback should remove the staging directory"
    )


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="Windows does not preserve POSIX permission bits",
)
def test_copy_fallback_restores_original_file_metadata(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pth.Path,
) -> None:
    """A copied backup restores the destination's permissions and mtime."""
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    existing = output_dir / "a.json"
    existing.write_text("keep", encoding="utf-8")
    existing.chmod(0o640)
    original = existing.stat()
    archive_bytes = _zip_bytes({
        "a.json": b'{"new": true}',
        "b.json": b'{"second": true}',
    })
    real_replace = pth.Path.replace

    def fail_link(*_args: object, **_kwargs: object) -> None:
        """Report that hard links are unsupported."""
        msg = "hard links unsupported"
        raise OSError(msg)

    def flaky_replace(self: pth.Path, target: pth.Path) -> pth.Path:
        """Fail the second publication so the first is rolled back."""
        if self.name == "b.json":
            msg = "publication failed"
            raise OSError(msg)
        return real_replace(self, target)

    monkeypatch.setattr("benchmarks._archive_publication.os.link", fail_link)
    monkeypatch.setattr(pth.Path, "replace", flaky_replace)

    with pytest.raises(OSError, match="publication failed"):
        extract_artefact_archive(
            archive_bytes=archive_bytes,
            output_dir=output_dir,
            limits=_limits(),
        )

    restored = existing.stat()
    assert existing.read_text(encoding="utf-8") == "keep", (
        "rollback should restore the copied backup"
    )
    assert stat.S_IMODE(restored.st_mode) == 0o640, (
        "the copied backup should preserve the original permissions"
    )
    assert restored.st_mtime_ns == original.st_mtime_ns, (
        "the copied backup should preserve the original mtime"
    )


def _assert_interrupted_rollback_retains_backups(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pth.Path,
    *,
    interruption: BaseException,
) -> None:
    """Assert an interrupted rollback keeps the staging backups."""
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    existing = output_dir / "a.json"
    existing.write_text("keep", encoding="utf-8")
    archive_bytes = _zip_bytes({
        "a.json": b'{"new": true}',
        "b.json": b'{"second": true}',
    })
    real_replace = pth.Path.replace

    def flaky_replace(self: pth.Path, target: pth.Path) -> pth.Path:
        """Fail the second publication so rollback starts."""
        if self.name == "b.json":
            msg = "publication failed"
            raise OSError(msg)
        return real_replace(self, target)

    def interrupt_rollback(*_args: object, **_kwargs: object) -> list[OSError]:
        """Interrupt the rollback attempt."""
        raise interruption

    monkeypatch.setattr(pth.Path, "replace", flaky_replace)
    monkeypatch.setattr(
        "benchmarks._archive_publication._rollback_outputs",
        interrupt_rollback,
    )

    with pytest.raises(RuntimeError, match="rollback incomplete"):
        extract_artefact_archive(
            archive_bytes=archive_bytes,
            output_dir=output_dir,
            limits=_limits(),
        )

    staging_dirs = list(output_dir.glob(".artefact-*"))
    assert len(staging_dirs) == 1, "the staging directory must be retained"
    backup = staging_dirs[0] / "backup" / "backup-0"
    assert backup.read_text(encoding="utf-8") == "keep", (
        "the backup must remain recoverable after an interrupted rollback"
    )


@pytest.mark.parametrize(
    "interruption",
    [
        pytest.param(KeyboardInterrupt(), id="keyboard-interrupt"),
        pytest.param(SystemExit(1), id="system-exit"),
    ],
)
def test_interrupted_rollback_retains_recovery_backups(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pth.Path,
    interruption: BaseException,
) -> None:
    """Any interruption during rollback keeps the staging backups."""
    _assert_interrupted_rollback_retains_backups(
        monkeypatch,
        tmp_path,
        interruption=interruption,
    )
